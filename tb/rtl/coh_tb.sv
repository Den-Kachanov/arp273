// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// Test-only top of the random coherence tester (plan 4.2, tb/unit/test_coherence.py): NA L1Ds, the crossbar
// and one L2 bank, the bank's line port outside. The core ports of the L1Ds are flattened (agent a in bits
// [a*W +: W]).
//
// Besides the ports it watches the hierarchy (simulation only):
//   pf_kind_o / pf_data_o  per agent, the cycle a request takes effect in its L1D (when it holds the line):
//                          1 a load (pf_data = the word), 2 a store, 3 an atomic, run in the L1D on its line
//                          in M or in the home (pf_data = the old word, or the SC result in its lane); 0
//                          nothing. The tests
//                          apply stores and check loads against a shadow memory in this order.
//   swmr_err_o             sticky: some cycle had a line in M in one L1D and valid in another, or one line in
//                          two ways of an L1D
//   dir_err_o              sticky: in a cycle with dir_check_i, the directory disagreed with the L1Ds (the test
//                          raises it only when nothing is in flight), or an L1D held a line the L2 does not
//   wb_snoops_o            snoops answered from the write-back buffer of an L1D (a PutM crossing a snoop)
module coh_tb #(
	parameter int NA       = 2,
	parameter int L1_BYTES = 512,
	parameter int L1_WAYS  = 2,
	parameter int L2_BYTES = 2048,
	parameter int L2_WAYS  = 4,
	parameter int TT       = 4
) (
	input  logic                                clk_i,
	input  logic                                rst_ni,

	input  logic [NA-1:0]                       core_req_valid_i,
	output logic [NA-1:0]                       core_req_ready_o,
	input  logic [NA*riscv_pkg::XLEN-1:0]       core_req_addr_i,
	input  logic [NA-1:0]                       core_req_we_i,
	input  logic [NA*riscv_pkg::XLEN/8-1:0]     core_req_wstrb_i,
	input  logic [NA*riscv_pkg::XLEN-1:0]       core_req_wdata_i,
	input  logic [NA-1:0]                       core_req_amo_i,
	input  logic [NA*5-1:0]                     core_req_atop_i,
	output logic [NA-1:0]                       core_rsp_valid_o,
	output logic [NA*riscv_pkg::XLEN-1:0]       core_rsp_data_o,

	output logic                                mem_req_valid_o,
	input  logic                                mem_req_ready_i,
	output logic                                mem_req_we_o,
	output logic [soc_pkg::LA_W-1:0]            mem_req_line_o,
	output logic [soc_pkg::LINE_BITS-1:0]       mem_req_data_o,
	input  logic                                mem_rsp_valid_i,
	input  logic [soc_pkg::LINE_BITS-1:0]       mem_rsp_data_i,

	output logic [NA*2-1:0]                     pf_kind_o,
	output logic [NA*riscv_pkg::XLEN-1:0]       pf_data_o,
	input  logic                                dir_check_i,
	output logic                                swmr_err_o,
	output logic                                dir_err_o,
	output logic [31:0]                         wb_snoops_o      // snoops answered from a write-back buffer
);

	localparam int X     = riscv_pkg::XLEN;
	localparam int S     = X / 8;
	localparam int WQ    = soc_pkg::REQ_W;
	localparam int WS    = soc_pkg::SNP_W;
	localparam int WR    = soc_pkg::RSP_W;
	localparam int WG    = soc_pkg::GNT_W;
	localparam int LA    = soc_pkg::LA_W;
	localparam int OFF   = soc_pkg::OFF_W;
	// L1D geometry (as in l1d.sv)
	localparam int SETS1 = L1_BYTES / (soc_pkg::LINE_BYTES * L1_WAYS);
	localparam int SW1   = $clog2(SETS1);
	localparam int WW1   = $clog2(L1_WAYS);
	localparam int TW1   = X - OFF - SW1;
	localparam int NL1   = SETS1 * L1_WAYS;
	// L2 geometry (as in l2_bank.sv, one bank)
	localparam int SETS2 = L2_BYTES / (soc_pkg::LINE_BYTES * L2_WAYS);
	localparam int SW2   = $clog2(SETS2);
	localparam int NL2   = SETS2 * L2_WAYS;

	logic [NA-1:0]    a_req_valid, a_req_ready, a_snp_valid, a_snp_ready;
	logic [NA-1:0]    a_rsp_valid, a_rsp_ready, a_gnt_valid, a_gnt_ready;
	logic [NA*WQ-1:0] a_req;
	logic [NA*WS-1:0] a_snp;
	logic [NA*WR-1:0] a_rsp;
	logic [NA*WG-1:0] a_gnt;

	// what every L1D holds: state (0 I, 1 S, 2 M) and line address per entry {set, way}
	logic [1:0]       l1_st   [NA][NL1];
	logic [LA-1:0]    l1_line [NA][NL1];

	for (genvar a = 0; a < NA; a++) begin : g_a
		soc_pkg::gnt_t g;
		logic          io_unused;
		soc_pkg::l1_perf_t perf;
		logic [X-1:0]  io_addr, io_wdata;
		logic          io_we;
		logic [S-1:0]  io_wstrb;

		l1d #(.AGENT_ID(a), .BYTES(L1_BYTES), .WAYS(L1_WAYS)) u_l1d (
			.clk_i            (clk_i),
			.rst_ni           (rst_ni),
			.core_req_valid_i (core_req_valid_i[a]),
			.core_req_ready_o (core_req_ready_o[a]),
			.core_req_addr_i  (core_req_addr_i[a*X +: X]),
			.core_req_we_i    (core_req_we_i[a]),
			.core_req_wstrb_i (core_req_wstrb_i[a*S +: S]),
			.core_req_wdata_i (core_req_wdata_i[a*X +: X]),
			.core_req_amo_i   (core_req_amo_i[a]),
			.core_req_atop_i  (core_req_atop_i[a*5 +: 5]),
			.core_rsp_valid_o (core_rsp_valid_o[a]),
			.core_rsp_data_o  (core_rsp_data_o[a*X +: X]),
			.req_valid_o      (a_req_valid[a]),
			.req_ready_i      (a_req_ready[a]),
			.req_o            (a_req[a*WQ +: WQ]),
			.snp_valid_i      (a_snp_valid[a]),
			.snp_ready_o      (a_snp_ready[a]),
			.snp_i            (a_snp[a*WS +: WS]),
			.rsp_valid_o      (a_rsp_valid[a]),
			.rsp_ready_i      (a_rsp_ready[a]),
			.rsp_o            (a_rsp[a*WR +: WR]),
			.gnt_valid_i      (a_gnt_valid[a]),
			.gnt_ready_o      (a_gnt_ready[a]),
			.gnt_i            (a_gnt[a*WG +: WG]),
			.io_req_valid_o   (io_unused),
			.io_req_ready_i   (1'b0),
			.io_req_addr_o    (io_addr),
			.io_req_we_o      (io_we),
			.io_req_wstrb_o   (io_wstrb),
			.io_req_wdata_o   (io_wdata),
			.io_rsp_valid_i   (1'b0),
			.io_rsp_data_i    ('0),
			.perf_o           (perf)
		);

		// the cycle a request takes effect: a hit in M_LOOK, or the grant of its miss, upgrade or atomic
		assign g = a_gnt[a*WG +: WG];
		always_comb begin
			pf_kind_o[a*2 +: 2] = 2'd0;
			pf_data_o[a*X +: X] = u_l1d.core_rsp_data_o;
			if (u_l1d.look_load_hit) begin
				pf_kind_o[a*2 +: 2] = 2'd1;
			end else if (u_l1d.look_store_hit) begin
				pf_kind_o[a*2 +: 2] = 2'd2;
			end else if (u_l1d.amo_exec) begin
				// an atomic runs in the L1D on its line in M (ADR 026)
				pf_kind_o[a*2 +: 2] = 2'd3;
				pf_data_o[a*X +: X] = u_l1d.is_sc ? '0 : u_l1d.a_old;
			end else if (u_l1d.sc_fail) begin
				pf_kind_o[a*2 +: 2] = 2'd3;
				pf_data_o[a*X +: X] = X'(1) << (8 * u_l1d.q_lane);
			end else if (a_gnt_valid[a] && g.op == soc_pkg::GNT_ATOMIC_RESP) begin
				// an AMO to a line not in M ran in the home (a far atomic): no L1D holds the line then
				pf_data_o[a*X +: X] = g.data[X * u_l1d.q_wi +: X];
				pf_kind_o[a*2 +: 2] = 2'd3;
			end else if (a_gnt_valid[a] && g.op != soc_pkg::GNT_PUT_ACK && !u_l1d.q_amo) begin
				pf_data_o[a*X +: X] = g.data[X * u_l1d.q_wi +: X];
				pf_kind_o[a*2 +: 2] = u_l1d.q_we ? 2'd2 : 2'd1;
			end
		end

		for (genvar k = 0; k < NL1; k++) begin : g_k
			// entry k = {set, way}; the tags sram holds a lane per way
			assign l1_st[a][k]   = 2'(u_l1d.st_q[k]);
			assign l1_line[a][k] = LA'({u_l1d.u_tag.mem[k / L1_WAYS][(k % L1_WAYS) * TW1 +: TW1], SW1'(k / L1_WAYS)});
		end
	end

	soc_pkg::req_t b_req;
	soc_pkg::snp_t b_snp;
	soc_pkg::rsp_t b_rsp;
	soc_pkg::gnt_t b_gnt;
	logic          b_req_valid, b_req_ready, b_snp_valid, b_snp_ready;
	logic          b_rsp_valid, b_rsp_ready, b_gnt_valid, b_gnt_ready;
	soc_pkg::l2_perf_t l2_perf;

	xbar #(.NAGENTS(NA), .NBANKS(1)) u_xbar (
		.clk_i         (clk_i),
		.rst_ni        (rst_ni),
		.a_req_valid_i (a_req_valid), .a_req_ready_o (a_req_ready), .a_req_i (a_req),
		.a_snp_valid_o (a_snp_valid), .a_snp_ready_i (a_snp_ready), .a_snp_o (a_snp),
		.a_rsp_valid_i (a_rsp_valid), .a_rsp_ready_o (a_rsp_ready), .a_rsp_i (a_rsp),
		.a_gnt_valid_o (a_gnt_valid), .a_gnt_ready_i (a_gnt_ready), .a_gnt_o (a_gnt),
		.b_req_valid_o (b_req_valid), .b_req_ready_i (b_req_ready), .b_req_o (b_req),
		.b_snp_valid_i (b_snp_valid), .b_snp_ready_o (b_snp_ready), .b_snp_i (b_snp),
		.b_rsp_valid_o (b_rsp_valid), .b_rsp_ready_i (b_rsp_ready), .b_rsp_o (b_rsp),
		.b_gnt_valid_i (b_gnt_valid), .b_gnt_ready_o (b_gnt_ready), .b_gnt_i (b_gnt)
	);

	l2_bank #(.BANK_ID(0), .NBANKS(1), .NAGENTS(NA), .BYTES(L2_BYTES), .WAYS(L2_WAYS), .TT(TT)) u_l2 (
		.clk_i           (clk_i),
		.rst_ni          (rst_ni),
		.req_valid_i     (b_req_valid), .req_ready_o (b_req_ready), .req_i (b_req),
		.snp_valid_o     (b_snp_valid), .snp_ready_i (b_snp_ready), .snp_o (b_snp),
		.rsp_valid_i     (b_rsp_valid), .rsp_ready_o (b_rsp_ready), .rsp_i (b_rsp),
		.gnt_valid_o     (b_gnt_valid), .gnt_ready_i (b_gnt_ready), .gnt_o (b_gnt),
		.mem_req_valid_o (mem_req_valid_o),
		.mem_req_ready_i (mem_req_ready_i),
		.mem_req_we_o    (mem_req_we_o),
		.mem_req_line_o  (mem_req_line_o),
		.mem_req_data_o  (mem_req_data_o),
		.mem_rsp_valid_i (mem_rsp_valid_i),
		.mem_rsp_data_i  (mem_rsp_data_i),
		.perf_o          (l2_perf)
	);

	// ---------------------------------------------------------------- checks (the state is random before the reset)
	logic reset_seen;
	initial reset_seen = 1'b0;
	always @(posedge clk_i) if (!rst_ni) reset_seen <= 1'b1;

	logic swmr_bad, dir_bad;
	always_comb begin
		swmr_bad = 1'b0;
		for (int a = 0; a < NA; a++)
			for (int k = 0; k < NL1; k++)
				if (l1_st[a][k] != 2'd0)
					for (int b = 0; b < NA; b++)
						for (int j = 0; j < NL1; j++)
							if (l1_st[b][j] != 2'd0 && l1_line[b][j] == l1_line[a][k] &&
							    (a != b ? (l1_st[a][k] == 2'd2) : (j != k)))
								swmr_bad = 1'b1;
	end

	// the directory against the L1Ds: an L2 entry k = {set, way} holds line {tag, set}
	always_comb begin
		logic [LA-1:0] ln;
		logic [1:0]    want;
		logic [1:0]    has;
		logic          found;
		dir_bad = 1'b0;
		ln      = '0;
		want    = 2'd0;
		has     = 2'd0;
		found   = 1'b0;
		for (int k = 0; k < NL2; k++) begin
			ln = LA'({u_l2.tag_q[k], SW2'(k / L2_WAYS)});
			for (int a = 0; a < NA; a++) begin
				want = 2'd0;
				if (u_l2.v_q[k]) begin
					if (2'(u_l2.st_q[k]) == 2'd2 && int'(u_l2.own_q[k]) == a)        want = 2'd2;
					else if (2'(u_l2.st_q[k]) == 2'd1 && u_l2.sh_q[k][a])           want = 2'd1;
				end
				has = 2'd0;
				for (int j = 0; j < NL1; j++)
					if (l1_st[a][j] != 2'd0 && l1_line[a][j] == ln) has = l1_st[a][j];
				if (u_l2.v_q[k] && has != want) dir_bad = 1'b1;
			end
		end
		// inclusion: every line an L1D holds is valid in the L2
		for (int a = 0; a < NA; a++)
			for (int j = 0; j < NL1; j++)
				if (l1_st[a][j] != 2'd0) begin
					found = 1'b0;
					for (int k = 0; k < NL2; k++)
						if (u_l2.v_q[k] && LA'({u_l2.tag_q[k], SW2'(k / L2_WAYS)}) == l1_line[a][j]) found = 1'b1;
					if (!found) dir_bad = 1'b1;
				end
	end

	logic [NA-1:0] wb_snp;
	for (genvar a = 0; a < NA; a++) begin : g_wbs
		assign wb_snp[a] = g_a[a].u_l1d.s_answer_wb;
	end

	always_ff @(posedge clk_i) begin
		if (!rst_ni) begin
			swmr_err_o  <= 1'b0;
			dir_err_o   <= 1'b0;
			wb_snoops_o <= '0;
		end else if (reset_seen) begin
			wb_snoops_o <= wb_snoops_o + 32'($countones(wb_snp));
			if (swmr_bad) swmr_err_o <= 1'b1;
			if (dir_check_i && dir_bad) dir_err_o <= 1'b1;
		end
	end

	/* verilator lint_off UNUSEDSIGNAL */
	logic unused;
	assign unused = ^{l2_perf};
	/* verilator lint_on UNUSEDSIGNAL */

endmodule
