// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// The L1 instruction cache of Sol (ADR 022, docs/design/caches-power.md). It is not tracked by the
// directory: a miss reads the line with ReadOnce (the home recalls a dirty copy from any L1D first, so the
// newest stores are seen), and FENCE.I (the core's fence_i_o pulse) invalidates every line. Between FENCE.I
// instructions stale code may be fetched, as the specification allows; another hart's code changes need its
// own FENCE.I (an IPI, as Linux does).
//
// Core side: the instruction port of core_pipe (valid/ready, one fetch in flight, a 32-bit response at least
// a cycle later). Tags (one sram, a lane per way) and data (one sram per way) are read in parallel, so a hit
// answers in the next cycle and fetches can follow each other every cycle. One miss in flight; a FENCE.I
// during a miss lets the line reach the waiting fetch but does not keep it.
//
// A fetch below 0x8000_0000 answers 0 (an illegal instruction) until step 7 adds the uncached fetch path.
module l1i #(
	parameter int AGENT_ID = 0,
	parameter int BYTES    = 16384,
	parameter int WAYS     = 4
) (
	input  logic                        clk_i,
	input  logic                        rst_ni,

	input  logic                        core_req_valid_i,
	output logic                        core_req_ready_o,
	input  logic [riscv_pkg::XLEN-1:0]  core_req_addr_i,
	output logic                        core_rsp_valid_o,
	output logic [31:0]                 core_rsp_data_o,
	input  logic                        fence_i_i,

	output logic                        req_valid_o,
	input  logic                        req_ready_i,
	output soc_pkg::req_t               req_o,
	input  logic                        gnt_valid_i,
	output logic                        gnt_ready_o,
	input  soc_pkg::gnt_t               gnt_i,

	output soc_pkg::l1_perf_t           perf_o
);

	localparam int X      = riscv_pkg::XLEN;
	localparam int LBYTES = soc_pkg::LINE_BYTES;
	localparam int LBITS  = soc_pkg::LINE_BITS;
	localparam int OFF    = soc_pkg::OFF_W;
	localparam int LA     = soc_pkg::LA_W;
	localparam int SETS   = BYTES / (LBYTES * WAYS);
	localparam int SET_W  = $clog2(SETS);
	localparam int WAY_W  = $clog2(WAYS);
	localparam int TAG_W  = X - OFF - SET_W;
	localparam int NL     = SETS * WAYS;

	initial begin
		if (BYTES / WAYS > 4096) $error("l1i: BYTES / WAYS = %0d > 4096: a future VIPT L1 needs <= 4 KiB per way", BYTES / WAYS);
		if (SETS < 2 || (1 << SET_W) != SETS) $error("l1i: BYTES / (64 * WAYS) = %0d must be a power of two >= 2", SETS);
		if (WAYS < 2 || (1 << WAY_W) != WAYS) $error("l1i: WAYS (%0d) must be a power of two >= 2", WAYS);
	end

	typedef enum logic [1:0] { I_IDLE, I_LOOK, I_WAIT, I_NC } state_e;

	logic [NL-1:0]    v_q;
	logic [WAYS-2:0]  plru_q [SETS];

	function automatic logic [WAY_W-1:0] plru_victim(input logic [WAYS-2:0] b);
		int n;
		n = 0;
		for (int l = 0; l < WAY_W; l++) n = 2 * n + 1 + int'(b[n]);
		plru_victim = WAY_W'(n - (WAYS - 1));
	endfunction
	function automatic logic [WAYS-2:0] plru_touch(input logic [WAYS-2:0] b, input logic [WAY_W-1:0] w);
		int n;
		logic d;
		n = 0;
		plru_touch = b;
		for (int l = 0; l < WAY_W; l++) begin
			d = w[WAY_W-1-l];
			plru_touch[n] = ~d;
			n = 2 * n + 1 + int'(d);
		end
	endfunction

	// srams: tags (a lane per way), data (one per way)
	logic                  t_en, t_we;
	logic [WAYS-1:0]       t_be, d_en, d_we;
	logic [SET_W-1:0]      s_addr;
	logic [WAYS*TAG_W-1:0] t_wdata, t_rdata;
	logic [LBITS-1:0]      d_rdata [WAYS];

	sram #(.DEPTH(SETS), .WIDTH(WAYS * TAG_W), .BE(WAYS)) u_tag (
		.clk_i, .en_i(t_en), .we_i(t_we), .be_i(t_be), .addr_i(s_addr), .wdata_i(t_wdata), .rdata_o(t_rdata)
	);
	for (genvar w = 0; w < WAYS; w++) begin : g_data
		sram #(.DEPTH(SETS), .WIDTH(LBITS), .BE(LBYTES)) u_data (
			.clk_i, .en_i(d_en[w]), .we_i(d_we[w]), .be_i('1), .addr_i(s_addr), .wdata_i(gnt_i.data),
			.rdata_o(d_rdata[w])
		);
	end

	state_e            s_q;
	logic [X-1:0]      q_addr;
	logic [WAY_W-1:0]  way_q;
	logic              kill_q;                                   // FENCE.I during the miss: do not keep the line
	logic              req_valid_q;
	soc_pkg::req_t     req_q;
	soc_pkg::l1_perf_t perf_q;

	logic [SET_W-1:0]  q_set;
	logic [TAG_W-1:0]  q_tag;
	logic [OFF-3:0]    q_wi;
	assign q_set = q_addr[OFF +: SET_W];
	assign q_tag = q_addr[X-1 -: TAG_W];
	assign q_wi  = q_addr[OFF-1:2];

	logic             hit;
	logic [WAY_W-1:0] hw, vic;
	always_comb begin
		hit = 1'b0;
		hw  = '0;
		for (int w = WAYS - 1; w >= 0; w--)
			if (v_q[{q_set, WAY_W'(w)}] && t_rdata[w*TAG_W +: TAG_W] == q_tag) begin
				hit = 1'b1;
				hw  = WAY_W'(w);
			end
		vic = plru_victim(plru_q[q_set]);
		for (int w = WAYS - 1; w >= 0; w--)
			if (!v_q[{q_set, WAY_W'(w)}]) vic = WAY_W'(w);
	end

	logic look_hit, accept, fill;
	assign look_hit         = (s_q == I_LOOK) && hit;
	assign core_req_ready_o = (s_q == I_IDLE) || look_hit;
	assign accept           = core_req_valid_i && core_req_ready_o;
	assign fill             = (s_q == I_WAIT) && gnt_valid_i;
	assign gnt_ready_o      = 1'b1;
	assign req_valid_o      = req_valid_q;
	assign req_o            = req_q;
	assign perf_o           = perf_q;

	always_comb begin
		core_rsp_valid_o = 1'b0;
		core_rsp_data_o  = '0;
		if (look_hit) begin
			core_rsp_valid_o = 1'b1;
			core_rsp_data_o  = d_rdata[hw][32 * q_wi +: 32];
		end else if (fill) begin
			core_rsp_valid_o = 1'b1;
			core_rsp_data_o  = gnt_i.data[32 * q_wi +: 32];
		end else if (s_q == I_NC) begin
			core_rsp_valid_o = 1'b1;
		end
	end

	always_comb begin
		t_en    = accept;
		t_we    = 1'b0;
		t_be    = '1;
		t_wdata = {WAYS{q_tag}};
		d_en    = {WAYS{accept}};
		d_we    = '0;
		s_addr  = core_req_addr_i[OFF +: SET_W];
		if (fill) begin
			s_addr      = q_set;
			t_en        = 1'b1;
			t_we        = 1'b1;
			t_be        = WAYS'(1) << way_q;
			d_en[way_q] = 1'b1;
			d_we[way_q] = 1'b1;
		end
	end

	// the interconnect routes by dst; txn is 0 (one miss in flight); err is not reported to the core yet
	/* verilator lint_off UNUSEDSIGNAL */
	logic unused_fields;
	assign unused_fields = ^{gnt_i.op, gnt_i.dst, gnt_i.txn, gnt_i.err};
	/* verilator lint_on UNUSEDSIGNAL */

	always_ff @(posedge clk_i) begin
		if (!rst_ni) begin
			v_q         <= '0;
			for (int s = 0; s < SETS; s++) plru_q[s] <= '0;
			s_q         <= I_IDLE;
			req_valid_q <= 1'b0;
			kill_q      <= 1'b0;
			perf_q      <= '0;
		end else begin
			if (req_valid_q && req_ready_i) req_valid_q <= 1'b0;
			if (accept) q_addr <= core_req_addr_i;
			unique case (s_q)
				I_IDLE: if (accept) s_q <= soc_pkg::cacheable(core_req_addr_i) ? I_LOOK : I_NC;
				I_LOOK: begin
					perf_q.accesses <= perf_q.accesses + 64'd1;
					if (hit) begin
						perf_q.hits   <= perf_q.hits + 64'd1;
						plru_q[q_set] <= plru_touch(plru_q[q_set], hw);
						s_q           <= accept ? (soc_pkg::cacheable(core_req_addr_i) ? I_LOOK : I_NC) : I_IDLE;
					end else begin
						perf_q.misses <= perf_q.misses + 64'd1;
						way_q         <= vic;
						kill_q        <= 1'b0;
						v_q[{q_set, vic}] <= 1'b0;
						req_valid_q   <= 1'b1;
						req_q         <= {soc_pkg::REQ_READ_ONCE, soc_pkg::AGENT_W'(AGENT_ID), soc_pkg::TXN_W'(0),
						                  LA'(q_addr >> OFF), soc_pkg::OFF_W'(0), 5'd0, 1'b1, LBYTES'(0), LBITS'(0)};
						s_q           <= I_WAIT;
					end
				end
				I_WAIT: if (fill) begin
					v_q[{q_set, way_q}] <= ~kill_q & ~fence_i_i;
					plru_q[q_set]       <= plru_touch(plru_q[q_set], way_q);
					s_q                 <= I_IDLE;
				end
				default: begin                                    // I_NC: answered 0 in this cycle
`ifndef SYNTHESIS
					$info("l1i: fetch from non-cacheable %h answers 0 (no uncached fetch path before step 7)", q_addr);
`endif
					s_q <= I_IDLE;
				end
			endcase
			// FENCE.I: every line invalid; a miss in flight delivers its line but does not keep it
			if (fence_i_i) begin
				v_q <= '0;
				if (s_q == I_WAIT && !fill) kill_q <= 1'b1;
			end
		end
	end

endmodule
