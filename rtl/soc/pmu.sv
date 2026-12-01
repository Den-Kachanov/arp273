// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// The power controller (plan 6, ADR 023, docs/design/caches-power.md Part 2): always on, mapped at
// 0x0300_0000. It moves every domain (a CPU core with its L1s) between RUN and the deep states RETENTION and
// OFF; CLOCK_GATED is the hart's own WFI gate (ADR 028), seen here on sleep_i and counted.
//
// Registers (64 bits; XLEN = 32 reaches the high word at +4), domain d at 0x80 d:
//   0x00 target       write 2 (RETENTION) or 3 (OFF), the codes of soc_pkg::pwr_state_e: entered at the
//                     domain's next WFI; refused (status.deny
//                     = 2, target stays 0) when it would leave no domain able to wake: wake_mask 0 and no
//                     other domain running, unless system suspend is allowed. Write 0: a sleeping domain
//                     wakes (hart_start); one entering wakes as soon as it is asleep; a running one forgets
//                     its pending target. Other values are ignored
//   0x08 status       [1:0] state (soc_pkg::pwr_state_e), [2] busy (not in RUN: entering, asleep or waking),
//                     [4:3] the last deny (0 none, 1 the domain: an interrupt came, 2 the last-hart rule),
//                     [5] warm (woke from OFF), [6] waking (WAKE or ONLINE: SBI HSM's START/RESUME_PENDING)
//   0x10 wake_mask    bits 3, 7, 11 (MSIP, MTIP, MEIP, as in mie): lines that wake the domain from a deep state
//   0x18 resume_addr, 0x20 opaque   for software (the warm boot)
//   0x28 .. 0x40      cycles in RUN, CLOCK_GATED, RETENTION, OFF (a transition counts as RUN); read only
//   0x48              deep entries; 0x50 the last entry latency (request to accept); 0x58 the last exit
//                     latency (wake to RUN); read only
//   0xF00             system control: bit 0, system suspend allowed (lifts the last-hart rule)
//   0xF08             NDOM, read only
// Register port: as l2_ctrl (always ready, the response one cycle later). Other addresses read 0.
//
// A domain's sequence (one FSM each):
//   RUN     target deep and the hart sleeps in WFI: ENTER
//   ENTER   pwr_req_o: the domain flushes its L1D and leaves the directory, then pulses pwr_accept_i (ISO) or
//           pwr_deny_i (an interrupt came: back to RUN)
//   ISO     isolation on, clocks still running (one cycle)
//   SLEEP   clocks stopped; OFF: the domain is held in reset. An enabled line of wake_mask, a target write of
//           0 or a wake asked for during ENTER: WAKE
//   WAKE    clocks on, isolation still on; OFF: reset for 2 cycles, RETENTION: 1 cycle
//   ONLINE  isolation off, online_req_o until online_done_i (the L1D has rejoined every bank); the core is
//           still stopped (RETENTION) or held in reset (OFF); then RUN
module pmu #(
	parameter int            NDOM      = 2,
	parameter logic [NDOM-1:0] START_OFF = '0                 // domains that leave the reset in OFF
) (
	input  logic                          clk_i,
	input  logic                          rst_ni,

	input  logic                          req_valid_i,
	output logic                          req_ready_o,
	input  logic [11:0]                   req_addr_i,
	input  logic                          req_we_i,
	input  logic [riscv_pkg::XLEN/8-1:0]  req_wstrb_i,
	input  logic [riscv_pkg::XLEN-1:0]    req_wdata_i,
	output logic                          rsp_valid_o,
	output logic [riscv_pkg::XLEN-1:0]    rsp_data_o,

	// per domain d: bit d (wake_i: [3d +: 3] = MEIP, MTIP, MSIP)
	input  logic [NDOM-1:0]               sleep_i,
	input  logic [3*NDOM-1:0]             wake_i,
	output logic [NDOM-1:0]               pwr_req_o,
	input  logic [NDOM-1:0]               pwr_accept_i,
	input  logic [NDOM-1:0]               pwr_deny_i,
	output logic [NDOM-1:0]               online_req_o,
	input  logic [NDOM-1:0]               online_done_i,
	output logic [NDOM-1:0]               clk_en_o,         // the domain's L1 clock
	output logic [NDOM-1:0]               core_en_o,        // its core clock (ANDed with the WFI gate)
	output logic [NDOM-1:0]               rst_no,           // the domain's reset (L1s)
	output logic [NDOM-1:0]               core_rst_no,      // its core's reset
	output logic [NDOM-1:0]               iso_o
);

	localparam int X  = riscv_pkg::XLEN;
	localparam int S  = X / 8;
	localparam int SB = $clog2(S);

	initial begin
		if (NDOM < 1 || NDOM > 30) $error("pmu: NDOM (%0d) must be 1..30 (0x80 per domain below 0xF00)", NDOM);
	end

	typedef enum logic [2:0] { S_RUN, S_ENTER, S_ISO, S_SLEEP, S_WAKE, S_ONLINE } fsm_e;

	fsm_e        st_q      [NDOM];
	logic [1:0]  target_q  [NDOM];                         // 0, PWR_RETENTION or PWR_OFF
	logic        off_q     [NDOM];                         // the deep state is OFF
	logic        wpend_q   [NDOM];                         // a wake asked for while entering
	logic [1:0]  deny_q    [NDOM];
	logic        warm_q    [NDOM];
	logic [1:0]  wcnt_q    [NDOM];
	logic [2:0]  mask_q    [NDOM];                         // MEIP, MTIP, MSIP
	logic [63:0] resume_q  [NDOM];
	logic [63:0] opaque_q  [NDOM];
	// cycles in RUN, CLOCK_GATED, RETENTION, OFF (one array each: Yosys 0.66 takes no 2-D unpacked arrays)
	logic [63:0] cyc_run_q [NDOM];
	logic [63:0] cyc_cg_q  [NDOM];
	logic [63:0] cyc_ret_q [NDOM];
	logic [63:0] cyc_off_q [NDOM];
	logic [63:0] entries_q [NDOM];
	logic [63:0] elat_q    [NDOM];                         // the entry running
	logic [63:0] lent_q    [NDOM];
	logic [63:0] lexit_q   [NDOM];
	logic        sys_q;
	logic        rsp_valid_q;
	logic [X-1:0] rsp_data_q;

	assign req_ready_o = 1'b1;
	assign rsp_valid_o = rsp_valid_q;
	assign rsp_data_o  = rsp_data_q;

	// ---------------------------------------------------------------- outputs
	for (genvar d = 0; d < NDOM; d++) begin : g_out
		assign pwr_req_o[d]    = st_q[d] == S_ENTER;
		assign online_req_o[d] = st_q[d] == S_ONLINE;
		assign iso_o[d]        = st_q[d] == S_ISO || st_q[d] == S_SLEEP || st_q[d] == S_WAKE;
		assign clk_en_o[d]     = st_q[d] != S_SLEEP;
		assign rst_no[d]       = !(off_q[d] && (st_q[d] == S_SLEEP || st_q[d] == S_WAKE));
		assign core_rst_no[d]  = !(off_q[d] && (st_q[d] == S_SLEEP || st_q[d] == S_WAKE || st_q[d] == S_ONLINE));
		// RETENTION: the core stays stopped until RUN; OFF: its clock runs while it is held in reset
		assign core_en_o[d]    = st_q[d] == S_RUN || st_q[d] == S_ENTER ||
		                         (off_q[d] && (st_q[d] == S_WAKE || st_q[d] == S_ONLINE));
	end

	// a domain that counts as able to wake the others: running with no deep state pending, or waking
	logic [NDOM-1:0] running;
	always_comb begin
		for (int d = 0; d < NDOM; d++)
			running[d] = (st_q[d] == S_RUN && target_q[d] == 2'd0) || st_q[d] == S_WAKE || st_q[d] == S_ONLINE;
	end

	// (logic [1:0], the codes of soc_pkg::pwr_state_e: Yosys 0.66 cannot return a package type from a function)
	function automatic logic [1:0] state_of(input fsm_e s, input logic off, input logic sleep);
		unique case (s)
			S_RUN:            state_of = sleep ? soc_pkg::PWR_CLOCK_GATED : soc_pkg::PWR_RUN;
			S_ENTER, S_ISO:   state_of = soc_pkg::PWR_RUN;
			default:          state_of = off ? soc_pkg::PWR_OFF : soc_pkg::PWR_RETENTION;
		endcase
	endfunction

	// ---------------------------------------------------------------- the register read
	logic [4:0]  rdom;                                     // the domain of the address
	logic [3:0]  rword;                                    // the 8-byte word in the domain's 0x80
	logic        is_sys;
	logic [63:0] reg64;
	assign rdom   = req_addr_i[11:7];
	assign rword  = req_addr_i[6:3];
	assign is_sys = req_addr_i[11:8] == 4'hF;
	always_comb begin
		reg64 = '0;
		if (is_sys) begin
			if (req_addr_i[7:3] == 5'd0)      reg64 = 64'(sys_q);
			else if (req_addr_i[7:3] == 5'd1) reg64 = 64'(NDOM);
		end else begin
			for (int d = 0; d < NDOM; d++)
				if (int'(rdom) == d) begin
					unique case (rword)
						4'd0:  reg64 = 64'(target_q[d]);
						4'd1:  reg64 = 64'({st_q[d] == S_WAKE || st_q[d] == S_ONLINE, warm_q[d], deny_q[d],
						                    st_q[d] != S_RUN, state_of(st_q[d], off_q[d], sleep_i[d])});
						4'd2:  reg64 = 64'({mask_q[d][2], 3'd0, mask_q[d][1], 3'd0, mask_q[d][0], 3'd0});
						4'd3:  reg64 = resume_q[d];
						4'd4:  reg64 = opaque_q[d];
						4'd5:  reg64 = cyc_run_q[d];
						4'd6:  reg64 = cyc_cg_q[d];
						4'd7:  reg64 = cyc_ret_q[d];
						4'd8:  reg64 = cyc_off_q[d];
						4'd9:  reg64 = entries_q[d];
						4'd10: reg64 = lent_q[d];
						4'd11: reg64 = lexit_q[d];
						default: reg64 = '0;
					endcase
				end
		end
	end

	// the port word, and a write merged into the register by strobe
	logic [X-1:0]  rdata;
	logic [63:0]   wr64;
	logic          wlow;                                   // the write reaches bits 31:0 (where target lives)
	logic [SB-1:0] unused_low;
	assign unused_low = req_addr_i[SB-1:0];                // aligned by the protocol
	always_comb begin
		wr64 = reg64;
		if (X == 64) begin
			rdata = X'(reg64);
			wlow  = |req_wstrb_i[S/2-1:0];
			for (int b = 0; b < S; b++)
				if (req_wstrb_i[b]) wr64[8*b +: 8] = req_wdata_i[8*b +: 8];
		end else begin
			rdata = req_addr_i[2] ? X'(reg64 >> 32) : X'(reg64);
			wlow  = !req_addr_i[2] && |req_wstrb_i;
			for (int b = 0; b < S; b++)
				if (req_wstrb_i[b]) wr64[(req_addr_i[2] ? 32 : 0) + 8*b +: 8] = req_wdata_i[8*b +: 8];
		end
	end

	logic wr;
	assign wr = req_valid_i && req_we_i;

	// ---------------------------------------------------------------- state
	always_ff @(posedge clk_i) begin
		if (!rst_ni) begin
			for (int d = 0; d < NDOM; d++) begin
				st_q[d]      <= START_OFF[d] ? S_SLEEP : S_RUN;
				off_q[d]     <= START_OFF[d];
				target_q[d]  <= '0;
				wpend_q[d]   <= 1'b0;
				deny_q[d]    <= '0;
				warm_q[d]    <= 1'b0;
				wcnt_q[d]    <= '0;
				mask_q[d]    <= '0;
				resume_q[d]  <= '0;
				opaque_q[d]  <= '0;
				cyc_run_q[d] <= '0;
				cyc_cg_q[d]  <= '0;
				cyc_ret_q[d] <= '0;
				cyc_off_q[d] <= '0;
				entries_q[d] <= '0;
				elat_q[d]    <= '0;
				lent_q[d]    <= '0;
				lexit_q[d]   <= '0;
			end
			sys_q       <= 1'b0;
			rsp_valid_q <= 1'b0;
		end else begin
			rsp_valid_q <= req_valid_i;
			if (req_valid_i) rsp_data_q <= rdata;
			if (wr && is_sys && req_addr_i[7:3] == 5'd0) sys_q <= wr64[0];

			for (int d = 0; d < NDOM; d++) begin
				logic mine, wake;
				mine = wr && !is_sys && int'(rdom) == d;
				wake = |(wake_i[3*d +: 3] & mask_q[d]);

				// cycles per state (a transition counts as RUN)
				unique case (state_of(st_q[d], off_q[d], sleep_i[d]))
					soc_pkg::PWR_RUN:         cyc_run_q[d] <= cyc_run_q[d] + 64'd1;
					soc_pkg::PWR_CLOCK_GATED: cyc_cg_q[d]  <= cyc_cg_q[d] + 64'd1;
					soc_pkg::PWR_RETENTION:   cyc_ret_q[d] <= cyc_ret_q[d] + 64'd1;
					default:                  cyc_off_q[d] <= cyc_off_q[d] + 64'd1;
				endcase

				// the plain registers
				if (mine && rword == 4'd2) mask_q[d]   <= {wr64[11], wr64[7], wr64[3]};
				if (mine && rword == 4'd3) resume_q[d] <= wr64;
				if (mine && rword == 4'd4) opaque_q[d] <= wr64;

				// a target write
				if (mine && rword == 4'd0 && wlow) begin
					if (wr64[1:0] == 2'd0) begin
						if (st_q[d] == S_RUN) target_q[d] <= '0;
						else if (st_q[d] == S_ENTER || st_q[d] == S_ISO || st_q[d] == S_SLEEP) wpend_q[d] <= 1'b1;
					end else if ((wr64[1:0] == soc_pkg::PWR_RETENTION || wr64[1:0] == soc_pkg::PWR_OFF) &&
					             st_q[d] == S_RUN) begin
						if (sys_q || mask_q[d] != '0 || |(running & ~(NDOM'(1) << d))) begin
							target_q[d] <= wr64[1:0];
							deny_q[d]   <= 2'd0;
						end else begin
							deny_q[d]   <= 2'd2;
						end
					end
				end

				unique case (st_q[d])
					S_RUN: if (target_q[d] != 2'd0 && sleep_i[d]) begin
						st_q[d]   <= S_ENTER;
						elat_q[d] <= 64'd1;
					end
					S_ENTER: begin
						elat_q[d] <= elat_q[d] + 64'd1;
						if (pwr_accept_i[d]) begin
							st_q[d]      <= S_ISO;
							off_q[d]     <= target_q[d] == soc_pkg::PWR_OFF;
							target_q[d]  <= '0;
							warm_q[d]    <= 1'b0;
							deny_q[d]    <= 2'd0;
							entries_q[d] <= entries_q[d] + 64'd1;
							lent_q[d]    <= elat_q[d];
						end else if (pwr_deny_i[d]) begin
							st_q[d]      <= S_RUN;
							target_q[d]  <= '0;
							wpend_q[d]   <= 1'b0;
							deny_q[d]    <= 2'd1;
						end
					end
					S_ISO: st_q[d] <= S_SLEEP;
					S_SLEEP: if (wake || wpend_q[d] || (mine && rword == 4'd0 && wlow && wr64[1:0] == 2'd0)) begin
						st_q[d]    <= S_WAKE;
						wpend_q[d] <= 1'b0;
						wcnt_q[d]  <= off_q[d] ? 2'd1 : 2'd0;
						elat_q[d]  <= 64'd1;
					end
					S_WAKE: begin
						elat_q[d] <= elat_q[d] + 64'd1;
						if (wcnt_q[d] == 2'd0) st_q[d] <= S_ONLINE;
						else                   wcnt_q[d] <= wcnt_q[d] - 2'd1;
					end
					S_ONLINE: begin
						elat_q[d] <= elat_q[d] + 64'd1;
						if (online_done_i[d]) begin
							st_q[d]    <= S_RUN;
							warm_q[d]  <= off_q[d];
							off_q[d]   <= 1'b0;
							lexit_q[d] <= elat_q[d];
						end
					end
					default: st_q[d] <= S_RUN;
				endcase
			end
		end
	end

`ifndef SYNTHESIS
	// the order of a domain's controls (checked after the first reset; the simulations start from random values)
	logic reset_seen;
	initial reset_seen = 1'b0;
	always @(posedge clk_i) if (!rst_ni) reset_seen <= 1'b1;
	always @(posedge clk_i) if (reset_seen && rst_ni) begin
		for (int d = 0; d < NDOM; d++) begin
			if (!clk_en_o[d] && !iso_o[d])    $error("pmu: domain %0d has its clock stopped without isolation", d);
			if (!rst_no[d] && !iso_o[d])      $error("pmu: domain %0d is in reset without isolation", d);
			if (core_en_o[d] && !clk_en_o[d]) $error("pmu: domain %0d has a core clock without its L1 clock", d);
			if (pwr_accept_i[d] && pwr_deny_i[d]) $error("pmu: domain %0d accepts and denies at once", d);
			if ((pwr_accept_i[d] || pwr_deny_i[d]) && st_q[d] != S_ENTER)
				$error("pmu: domain %0d answered a request that was not made", d);
		end
	end
`endif

endmodule : pmu
