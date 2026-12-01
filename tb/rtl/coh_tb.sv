// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// Test-only top of the random coherence tester (plan 4.2, tb/unit/test_coherence.py): NA L1Ds, the crossbar
// and NB L2 banks (L2_BYTES in all, line % NB picks the bank), the banks' line ports merged by a line_arb
// into one port outside; ND I/O-coherent ports (agents NA .. NA + ND - 1, REQ and GNT only, as in soc_top). The core ports of the L1Ds are flattened (agent a in bits
// [a*W +: W]).
//
// Besides the ports it watches the hierarchy (simulation only):
//   pf_kind_o / pf_data_o  per agent, the cycle a request takes effect in its L1D (when it holds the line):
//                          1 a load (pf_data = the word), 2 a store, 3 an atomic run in the L1D on its line
//                          in M (pf_data = the old word, or the SC result in its lane); 0 nothing. An AMO
//                          that runs in the home (a far atomic) takes effect at hx_*. The tests
//                          apply stores and check loads against a shadow memory in this order.
//   swmr_err_o             sticky: some cycle had a line in M in one L1D and valid in another, or one line in
//                          two ways of an L1D
//   dir_err_o              sticky: in a cycle with dir_check_i, the directory disagreed with the L1Ds (the test
//                          raises it only when nothing is in flight), or an L1D held a line the L2 does not
//   wb_snoops_o            snoops answered from the write-back buffer of an L1D (a PutM crossing a snoop)
//   flush_* / online_*     per agent, the power-domain ports of its L1D (plan 6): the tests send agents out of
//                          the directory and back while the others run
//   hx_*                   per bank, the cycle a ReadOnce, WriteOnce or Atomic takes effect in the home (the
//                          sram read or write of its EXEC, or its line in the entry without allocation): src,
//                          txn, the line before it (hx_old) and whether an SC had its reservation. No L1 holds
//                          a line the home writes then, and the line is busy in the home until the answer is
//                          sent, so this cycle is the request's place in the coherence order
module coh_tb #(
	parameter int NA       = 2,
	parameter int L1_BYTES = 512,
	parameter int L1_WAYS  = 2,
	parameter int L2_BYTES = 2048,
	parameter int L2_WAYS  = 4,
	parameter int TT       = 4,
	parameter int NB       = 1,
	parameter int ND       = 0,
	parameter bit GATE     = 1'b1,                          // stop an idle bank's clock, as soc_top (plan 6)
	localparam int NDW     = (ND > 0) ? ND : 1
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

	input  logic [NA-1:0]                       flush_req_i,
	input  logic [NA-1:0]                       flush_abort_i,
	output logic [NA-1:0]                       flush_done_o,
	output logic [NA-1:0]                       flush_aborted_o,
	input  logic [NA-1:0]                       online_req_i,
	output logic [NA-1:0]                       online_done_o,

	output logic                                mem_req_valid_o,
	input  logic                                mem_req_ready_i,
	output logic                                mem_req_we_o,
	output logic [soc_pkg::LA_W-1:0]            mem_req_line_o,
	output logic [soc_pkg::LINE_BITS-1:0]       mem_req_data_o,
	input  logic                                mem_rsp_valid_i,
	input  logic [soc_pkg::LINE_BITS-1:0]       mem_rsp_data_i,

	input  logic [NDW-1:0]                      dma_req_valid_i,
	output logic [NDW-1:0]                      dma_req_ready_o,
	input  logic [NDW*soc_pkg::REQ_W-1:0]       dma_req_i,
	output logic [NDW-1:0]                      dma_gnt_valid_o,
	input  logic [NDW-1:0]                      dma_gnt_ready_i,
	output logic [NDW*soc_pkg::GNT_W-1:0]       dma_gnt_o,

	output logic [NB-1:0]                       hx_valid_o,
	output logic [NB*soc_pkg::AGENT_W-1:0]      hx_src_o,
	output logic [NB*soc_pkg::TXN_W-1:0]        hx_txn_o,
	output logic [NB*soc_pkg::LINE_BITS-1:0]    hx_old_o,
	output logic [NB-1:0]                       hx_scok_o,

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
	// L2 geometry of one bank (as in l2_bank.sv)
	localparam int SETS2 = L2_BYTES / NB / (soc_pkg::LINE_BYTES * L2_WAYS);
	localparam int SW2   = $clog2(SETS2);
	localparam int NL2   = SETS2 * L2_WAYS;
	localparam int BB    = (NB > 1) ? $clog2(NB) : 0;

	localparam int NT = NA + ND;                           // every agent on the crossbar
	logic [NT-1:0]    a_req_valid, a_req_ready, a_snp_valid, a_snp_ready;
	logic [NT-1:0]    a_rsp_valid, a_rsp_ready, a_gnt_valid, a_gnt_ready;
	logic [NT*WQ-1:0] a_req;
	logic [NT*WS-1:0] a_snp;
	logic [NT*WR-1:0] a_rsp;
	logic [NT*WG-1:0] a_gnt;

	for (genvar d = 0; d < ND; d++) begin : g_dma
		soc_pkg::req_t r;
		always_comb begin
			r     = soc_pkg::req_t'(dma_req_i[d*WQ +: WQ]);
			r.src = soc_pkg::AGENT_W'(NA + d);
		end
		assign a_req_valid[NA+d]      = dma_req_valid_i[d];
		assign dma_req_ready_o[d]     = a_req_ready[NA+d];
		assign a_req[(NA+d)*WQ +: WQ] = r;
		assign dma_gnt_valid_o[d]     = a_gnt_valid[NA+d];
		assign a_gnt_ready[NA+d]      = dma_gnt_ready_i[d];
		assign dma_gnt_o[d*WG +: WG]  = a_gnt[(NA+d)*WG +: WG];
		assign a_snp_ready[NA+d]      = 1'b1;
		assign a_rsp_valid[NA+d]      = 1'b0;
		assign a_rsp[(NA+d)*WR +: WR] = '0;
	end
	if (ND == 0) begin : g_no_dma
		assign dma_req_ready_o = '0;
		assign dma_gnt_valid_o = '0;
		assign dma_gnt_o       = '0;
	end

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

		l1d #(.AGENT_ID(a), .BYTES(L1_BYTES), .WAYS(L1_WAYS), .NBANKS(NB)) u_l1d (
			.clk_i            (clk_i),
			.rst_ni           (rst_ni),
			.flush_req_i      (flush_req_i[a]),
			.flush_abort_i    (flush_abort_i[a]),
			.flush_done_o     (flush_done_o[a]),
			.flush_aborted_o  (flush_aborted_o[a]),
			.online_req_i     (online_req_i[a]),
			.online_done_o    (online_done_o[a]),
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
			end else if (a_gnt_valid[a] && 4'(u_l1d.m_q) == 4'd2 &&   // M_WAIT
			             g.op != soc_pkg::GNT_PUT_ACK && !u_l1d.q_amo) begin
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

	logic [NB-1:0]    b_req_valid, b_req_ready, b_snp_valid, b_snp_ready;
	logic [NB-1:0]    b_rsp_valid, b_rsp_ready, b_gnt_valid, b_gnt_ready;
	logic [NB*WQ-1:0] b_req;
	logic [NB*WS-1:0] b_snp;
	logic [NB*WR-1:0] b_rsp;
	logic [NB*WG-1:0] b_gnt;

	xbar #(.NAGENTS(NT), .NBANKS(NB)) u_xbar (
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

	logic [NB-1:0]                      m_valid, m_ready, m_we, m_rsp_valid;
	logic [NB*LA-1:0]                   m_line;
	logic [NB*soc_pkg::LINE_BITS-1:0]   m_data;
	logic [soc_pkg::LINE_BITS-1:0]      m_rsp_data;

	// the directory of every bank, flattened (entry k = {set, way} of bank b holds line {tag, set, b})
	logic             l2_v    [NB][NL2];
	logic [1:0]       l2_st   [NB][NL2];
	logic [LA-1:0]    l2_line [NB][NL2];
	logic [NT-1:0]    l2_sh   [NB][NL2];
	logic [soc_pkg::AGENT_W-1:0] l2_own [NB][NL2];

	logic [NT-1:0]    resv_drop [NB];

	for (genvar b = 0; b < NB; b++) begin : g_b
		soc_pkg::l2_perf_t perf;
		logic [NT-1:0]     kill;
		always_comb begin
			kill = '0;
			for (int o = 0; o < NB; o++)
				if (o != b) kill = kill | resv_drop[o];
		end
		soc_pkg::snp_t     snp;
		soc_pkg::gnt_t     gnt;
		logic              idle, bank_clk;
		clk_gate u_bank_cg (
			.clk_i     (clk_i),
			.en_i      (~GATE | ~rst_ni | ~idle | b_req_valid[b] | b_rsp_valid[b] | m_rsp_valid[b] | (|kill)),
			.test_en_i (1'b0),
			.gclk_o    (bank_clk)
		);
		l2_bank #(.BANK_ID(b), .NBANKS(NB), .NAGENTS(NT), .BYTES(L2_BYTES / NB), .WAYS(L2_WAYS), .TT(TT)) u_l2 (
			.clk_i           (bank_clk),
			.rst_ni          (rst_ni),
			.req_valid_i     (b_req_valid[b]), .req_ready_o (b_req_ready[b]), .req_i (soc_pkg::req_t'(b_req[b*WQ +: WQ])),
			.snp_valid_o     (b_snp_valid[b]), .snp_ready_i (b_snp_ready[b]), .snp_o (snp),
			.rsp_valid_i     (b_rsp_valid[b]), .rsp_ready_o (b_rsp_ready[b]), .rsp_i (soc_pkg::rsp_t'(b_rsp[b*WR +: WR])),
			.gnt_valid_o     (b_gnt_valid[b]), .gnt_ready_i (b_gnt_ready[b]), .gnt_o (gnt),
			.mem_req_valid_o (m_valid[b]),
			.mem_req_ready_i (m_ready[b]),
			.mem_req_we_o    (m_we[b]),
			.mem_req_line_o  (m_line[b*LA +: LA]),
			.mem_req_data_o  (m_data[b*soc_pkg::LINE_BITS +: soc_pkg::LINE_BITS]),
			.mem_rsp_valid_i (m_rsp_valid[b]),
			.mem_rsp_data_i  (m_rsp_data),
			.way_mask_i      ('1),
			.resv_drop_o     (resv_drop[b]),
			.resv_kill_i     (kill),
			.perf_o          (perf),
			.idle_o          (idle)
		);
		assign b_snp[b*WS +: WS] = snp;
		assign b_gnt[b*WG +: WG] = gnt;
		for (genvar k = 0; k < NL2; k++) begin : g_k
			assign l2_v[b][k]    = u_l2.v_q[k];
			assign l2_st[b][k]   = 2'(u_l2.st_q[k]);
			assign l2_line[b][k] = (LA'({u_l2.tag_q[k], SW2'(k / L2_WAYS)}) << BB) | LA'(b);
			assign l2_sh[b][k]   = u_l2.sh_q[k];
			assign l2_own[b][k]  = u_l2.own_q[k];
		end
		/* verilator lint_off UNUSEDSIGNAL */
		logic unused;
		assign unused = ^{perf};
		/* verilator lint_on UNUSEDSIGNAL */

		// where a ReadOnce, WriteOnce or Atomic takes effect in this bank (the codes of l2_bank's enums:
		// act A_EXEC 3, A_FILL 1, A_NAWR 7; ctl_q C_USE_EXEC 1; req_op READ_ONCE 4, WRITE_ONCE 5, ATOMIC 6)
		logic         use_fire, exec_fire, na_fire, naw_fire;
		logic [$clog2(TT > 1 ? TT : 2)-1:0] e;
		logic [3:0]   op_e, op_u;
		assign op_u      = 4'(u_l2.t_op_q[u_l2.ctl_e_q]);
		assign op_e      = 4'(u_l2.t_op_q[u_l2.act_e_i]);
		assign use_fire  = 2'(u_l2.ctl_q) == 2'd1 && u_l2.gnt_free && !(u_l2.is_amo_use && u_l2.rsp_wr) &&
		                   (op_u == 4'd4 || op_u == 4'd6);
		assign exec_fire = 3'(u_l2.act) == 3'd3 && !u_l2.need_rd[u_l2.act_e_i] && (op_e == 4'd5 || op_e == 4'd6);
		assign na_fire   = 3'(u_l2.act) == 3'd1 && u_l2.t_na_q[u_l2.act_e_i];
		assign naw_fire  = 3'(u_l2.act) == 3'd7 && u_l2.t_owe_q[u_l2.act_e_i];
		assign e         = use_fire ? u_l2.ctl_e_q : u_l2.act_e_i;
		assign hx_valid_o[b]                                          = use_fire | exec_fire | na_fire | naw_fire;
		assign hx_src_o[b*soc_pkg::AGENT_W +: soc_pkg::AGENT_W]       = u_l2.t_src_q[e];
		assign hx_txn_o[b*soc_pkg::TXN_W +: soc_pkg::TXN_W]           = u_l2.t_txn_q[e];
		assign hx_old_o[b*soc_pkg::LINE_BITS +: soc_pkg::LINE_BITS]   = use_fire ? u_l2.s_rdata : u_l2.fill_q;
		assign hx_scok_o[b]                                           = u_l2.sc_now[e];
	end

	line_arb #(.N(NB), .DEPTH(4)) u_line_arb (
		.clk_i           (clk_i),
		.rst_ni          (rst_ni),
		.in_req_valid_i  (m_valid),
		.in_req_ready_o  (m_ready),
		.in_req_we_i     (m_we),
		.in_req_line_i   (m_line),
		.in_req_data_i   (m_data),
		.in_rsp_valid_o  (m_rsp_valid),
		.in_rsp_data_o   (m_rsp_data),
		.out_req_valid_o (mem_req_valid_o),
		.out_req_ready_i (mem_req_ready_i),
		.out_req_we_o    (mem_req_we_o),
		.out_req_line_o  (mem_req_line_o),
		.out_req_data_o  (mem_req_data_o),
		.out_rsp_valid_i (mem_rsp_valid_i),
		.out_rsp_data_i  (mem_rsp_data_i)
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

	// the directory against the L1Ds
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
		for (int b = 0; b < NB; b++)
			for (int k = 0; k < NL2; k++) begin
				ln = l2_line[b][k];
				for (int a = 0; a < NA; a++) begin
					want = 2'd0;
					if (l2_v[b][k]) begin
						if (l2_st[b][k] == 2'd2 && int'(l2_own[b][k]) == a)  want = 2'd2;
						else if (l2_st[b][k] == 2'd1 && l2_sh[b][k][a])      want = 2'd1;
					end
					has = 2'd0;
					for (int j = 0; j < NL1; j++)
						if (l1_st[a][j] != 2'd0 && l1_line[a][j] == ln) has = l1_st[a][j];
					if (l2_v[b][k] && has != want) dir_bad = 1'b1;
				end
			end
		// inclusion: every line an L1D holds is valid in the L2
		for (int a = 0; a < NA; a++)
			for (int j = 0; j < NL1; j++)
				if (l1_st[a][j] != 2'd0) begin
					found = 1'b0;
					for (int b = 0; b < NB; b++)
						for (int k = 0; k < NL2; k++)
							if (l2_v[b][k] && l2_line[b][k] == l1_line[a][j]) found = 1'b1;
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

endmodule
