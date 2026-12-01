// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// The L2 control block (plan 4.3, docs/design/caches-power.md "Counters"): registers on the uncached path
// (the SoC maps it at 0x0300_1000), 64 bits each:
//
//   0x000 + 8 a             way mask of agent a: the L2 ways it may allocate in (reset: all ways). Bits
//                           above WAYS read 0. A cache (agent < NCPU: its GetS/GetM must allocate) cannot
//                           get a zero mask: such a write is ignored. An I/O agent with a zero mask
//                           allocates nothing (l2_bank)
//   0x400 + 8 (16 b + k)    counter k of bank b, in the order of soc_pkg::l2_perf_t (hits, misses, upgrades,
//                           recalls, invs, back_invs, atomics, mem_reads, mem_writes); read only
//   0x800                   NBANKS in bits 15:0, WAYS in 31:16, NAGENTS in 47:32; read only
//
// Register port: the data-port protocol of the cores (valid/ready request, always ready, one response one
// cycle later), as the CLINT. A read returns the value of the cycle the request is taken. XLEN = 32 reaches
// a register as two halves (software reads a counter's high half, the low half, then the high half again).
// Other addresses read 0 and ignore writes. Only addr_i[11:0] is decoded.
module l2_ctrl #(
	parameter int NAGENTS = 2,
	parameter int NCPU    = 2,
	parameter int WAYS    = 8,
	parameter int NBANKS  = 1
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

	input  logic [NBANKS*9*64-1:0]        perf_i,         // bank b's l2_perf_t in [b*576 +: 576]
	output logic [NAGENTS*WAYS-1:0]       way_mask_o      // agent a's mask in [a*WAYS +: WAYS]
);

	localparam int X  = riscv_pkg::XLEN;
	localparam int S  = X / 8;
	localparam int SB = $clog2(S);
	localparam int PB = 9 * 64;

	initial begin
		if (WAYS < 1 || WAYS > 64) $error("l2_ctrl: WAYS (%0d) must be 1..64", WAYS);
		if (NAGENTS < 1 || NAGENTS > 128) $error("l2_ctrl: NAGENTS (%0d) must be 1..128", NAGENTS);
		if (NBANKS < 1 || NBANKS > 64) $error("l2_ctrl: NBANKS (%0d) must be 1..64", NBANKS);
	end

	logic [WAYS-1:0] mask_q [NAGENTS];
	logic            rsp_valid_q;
	logic [X-1:0]    rsp_data_q;

	assign req_ready_o = 1'b1;
	assign rsp_valid_o = rsp_valid_q;
	assign rsp_data_o  = rsp_data_q;

	for (genvar a = 0; a < NAGENTS; a++) begin : g_mask
		assign way_mask_o[a*WAYS +: WAYS] = mask_q[a];
	end

	// the 64-bit register at the 8-byte word of the request (0 for nothing)
	logic [8:0]  word;                                     // byte address / 8
	logic [63:0] reg64;
	assign word = req_addr_i[11:3];
	always_comb begin
		reg64 = '0;
		if (word < 9'h080) begin                           // 0x000 .. 0x3F8: masks
			for (int a = 0; a < NAGENTS; a++)
				if (int'(word) == a) reg64 = 64'(mask_q[a]);
		end else if (word < 9'h100) begin                  // 0x400 .. 0x7F8: counters
			for (int b = 0; b < NBANKS; b++)
				for (int k = 0; k < 9; k++)
					if (int'(word) == 128 + 16 * b + k) reg64 = perf_i[b*PB + (8 - k)*64 +: 64];
		end else if (word == 9'h100) begin                 // 0x800: geometry
			reg64 = {16'd0, 16'(NAGENTS), 16'(WAYS), 16'(NBANKS)};
		end
	end

	// the port word of that register, and a write merged into it by strobe
	logic [X-1:0]  rword;
	/* verilator lint_off UNUSEDSIGNAL */   // only the WAYS bits of a mask are kept
	logic [63:0]   wr64;
	/* verilator lint_on UNUSEDSIGNAL */
	logic [SB-1:0] unused_low;
	assign unused_low = req_addr_i[SB-1:0];                // aligned by the protocol
	always_comb begin
		wr64 = reg64;
		if (X == 64) begin
			rword = X'(reg64);
			for (int b = 0; b < S; b++)
				if (req_wstrb_i[b]) wr64[8*b +: 8] = req_wdata_i[8*b +: 8];
		end else begin
			rword = req_addr_i[2] ? X'(reg64 >> 32) : X'(reg64);
			for (int b = 0; b < S; b++)
				if (req_wstrb_i[b]) wr64[(req_addr_i[2] ? 32 : 0) + 8*b +: 8] = req_wdata_i[8*b +: 8];
		end
	end

	always_ff @(posedge clk_i) begin
		if (!rst_ni) begin
			for (int a = 0; a < NAGENTS; a++) mask_q[a] <= '1;
			rsp_valid_q <= 1'b0;
		end else begin
			rsp_valid_q <= req_valid_i;
			if (req_valid_i) begin
				rsp_data_q <= rword;
				if (req_we_i && word < 9'h080)
					for (int a = 0; a < NAGENTS; a++)
						if (int'(word) == a && !(a < NCPU && wr64[WAYS-1:0] == '0)) mask_q[a] <= wr64[WAYS-1:0];
			end
		end
	end

endmodule : l2_ctrl
