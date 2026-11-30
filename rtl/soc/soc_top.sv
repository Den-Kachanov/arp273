// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// The SoC with caches (stage 2 step 4, ADR 022, docs/design/caches-power.md). The cacheless SoC of ADR 021
// stays as rtl/soc/soc_flat.sv, the reference for the same programs.
//
//   cores      core_pipe with HART_ID = 0 .. NHARTS-1, all starting at RESET_PC
//   L1         per hart an L1I (agent 2h + 1: ReadOnce, FENCE.I) and an L1D (agent 2h: MSI, write-back)
//   coherence  the crossbar (rtl/cache/xbar.sv) between the agents and one L2 bank, the home of every line
//   memory     the L2 bank's line port goes out as mem_l_* (one line per request)
//   uncached   addresses below 0x8000_0000 leave the L1Ds on their io ports, in order; one round-robin arbiter;
//                0x0200_0000 .. 0x0200_FFFF  the CLINT: timers and software interrupts
//                anything else               out as io_* (UART, tohost of riscv-tests on the uncached path)
//   interrupts MSIP and MTIP of every hart from the CLINT; MEIP from outside
//
// The commit trace and the counters of every hart come out side by side: hart h in bits [h*W +: W]
module soc_top #(
	parameter int NHARTS    = 1,
	parameter logic [riscv_pkg::XLEN-1:0] RESET_PC = riscv_pkg::XLEN'(64'h8000_0000),
	parameter bit DEBUG     = 1'b1,
	parameter int MUL_BITS  = 4,
	parameter bit BP        = 1'b0,
	parameter int L1I_BYTES = 16384,
	parameter int L1D_BYTES = 16384,
	parameter int L1_WAYS   = 4,
	parameter int L2_BYTES  = 256 * 1024,
	parameter int L2_WAYS   = 8
) (
	input  logic                                 clk_i,
	input  logic                                 rst_ni,
	input  logic                                 tick_i,         // mtime increment

	// memory: whole lines
	output logic                                 mem_l_req_valid_o,
	input  logic                                 mem_l_req_ready_i,
	output logic                                 mem_l_req_we_o,
	output logic [soc_pkg::LA_W-1:0]             mem_l_req_line_o,
	output logic [soc_pkg::LINE_BITS-1:0]        mem_l_req_data_o,
	input  logic                                 mem_l_rsp_valid_i,
	input  logic [soc_pkg::LINE_BITS-1:0]        mem_l_rsp_data_i,

	// the devices outside: plain loads and stores
	output logic                                 io_req_valid_o,
	input  logic                                 io_req_ready_i,
	output logic [riscv_pkg::XLEN-1:0]           io_req_addr_o,
	output logic                                 io_req_we_o,
	output logic [riscv_pkg::XLEN/8-1:0]         io_req_wstrb_o,
	output logic [riscv_pkg::XLEN-1:0]           io_req_wdata_o,
	input  logic                                 io_rsp_valid_i,
	input  logic [riscv_pkg::XLEN-1:0]           io_rsp_data_i,

	input  logic [NHARTS-1:0]                    irq_meip_i,

	// per hart
	output logic [NHARTS-1:0]                    trap_o,
	output logic [NHARTS-1:0]                    commit_valid_o,
	output logic [NHARTS*riscv_pkg::XLEN-1:0]    commit_pc_o,
	output logic [NHARTS*32-1:0]                 commit_inst_o,
	output logic [NHARTS-1:0]                    commit_we_o,
	output logic [NHARTS*5-1:0]                  commit_rd_o,
	output logic [NHARTS*riscv_pkg::XLEN-1:0]    commit_data_o,
	output logic [NHARTS-1:0]                    commit_mem_re_o,
	output logic [NHARTS-1:0]                    commit_mem_we_o,
	output logic [NHARTS*riscv_pkg::XLEN-1:0]    commit_mem_addr_o,
	output logic [NHARTS*riscv_pkg::XLEN-1:0]    commit_mem_wdata_o,
	output logic [NHARTS*riscv_pkg::XLEN/8-1:0]  commit_mem_wstrb_o,
	output logic [NHARTS*64-1:0]                 perf_cycles_o,
	output logic [NHARTS*64-1:0]                 perf_instret_o,
	// the cache counters: hart h's l1_perf_t in [h*320 +: 320], the L2 bank's l2_perf_t
	output logic [NHARTS*320-1:0]                perf_l1i_o,
	output logic [NHARTS*320-1:0]                perf_l1d_o,
	output soc_pkg::l2_perf_t                    perf_l2_o
);

	localparam int X   = riscv_pkg::XLEN;
	localparam int S   = X / 8;
	localparam int NA  = 2 * NHARTS;                          // agents: an L1D and an L1I per hart
	localparam int IW  = (NHARTS > 1) ? $clog2(NHARTS) : 1;
	localparam int OW  = X + 1 + S + X;                       // an uncached request: addr, we, wstrb, wdata
	localparam logic [X-1:0] CLINT_BASE = X'(32'h0200_0000);

	// ------------------------------------------------------------------ the agents' channels
	logic [NA-1:0]           a_req_valid, a_req_ready, a_snp_valid, a_snp_ready;
	logic [NA-1:0]           a_rsp_valid, a_rsp_ready, a_gnt_valid, a_gnt_ready;
	localparam int WQ = soc_pkg::REQ_W;
	localparam int WS = soc_pkg::SNP_W;
	localparam int WR = soc_pkg::RSP_W;
	localparam int WG = soc_pkg::GNT_W;
	logic [NA*WQ-1:0]        a_req;
	logic [NA*WS-1:0]        a_snp;
	logic [NA*WR-1:0]        a_rsp;
	logic [NA*WG-1:0]        a_gnt;

	logic [NHARTS-1:0]       o_req_valid, o_req_ready, o_rsp_valid;
	logic [NHARTS*OW-1:0]    o_req;
	logic [X-1:0]            o_rsp_data;
	logic [NHARTS-1:0]       msip, mtip;

	for (genvar h = 0; h < NHARTS; h++) begin : g_hart
		logic         i_req_valid, i_req_ready, i_rsp_valid, fence_i;
		logic [X-1:0] i_req_addr;
		logic [31:0]  i_rsp_data;
		logic         d_req_valid, d_req_ready, d_rsp_valid, d_we, d_amo;
		logic [X-1:0] d_addr, d_wdata, d_rsp_data;
		logic [S-1:0] d_wstrb;
		logic [4:0]   d_atop;
		logic [X-1:0] o_addr, o_wdata;
		logic         o_we;
		logic [S-1:0] o_wstrb;
		logic [63:0]  stalls, flushes;
		logic         unused;

		core_pipe #(
			.RESET_PC (RESET_PC),
			.HART_ID  (h),
			.DEBUG    (DEBUG),
			.MUL_BITS (MUL_BITS),
			.BP       (BP)
		) u_core (
			.clk_i              (clk_i),
			.rst_ni             (rst_ni),
			.imem_req_valid_o   (i_req_valid),
			.imem_req_ready_i   (i_req_ready),
			.imem_req_addr_o    (i_req_addr),
			.imem_rsp_valid_i   (i_rsp_valid),
			.imem_rsp_data_i    (i_rsp_data),
			.dmem_req_valid_o   (d_req_valid),
			.dmem_req_ready_i   (d_req_ready),
			.dmem_req_addr_o    (d_addr),
			.dmem_req_we_o      (d_we),
			.dmem_req_wstrb_o   (d_wstrb),
			.dmem_req_wdata_o   (d_wdata),
			.dmem_req_amo_o     (d_amo),
			.dmem_req_atop_o    (d_atop),
			.dmem_rsp_valid_i   (d_rsp_valid),
			.dmem_rsp_data_i    (d_rsp_data),
			.irq_msip_i         (msip[h]),
			.irq_mtip_i         (mtip[h]),
			.irq_meip_i         (irq_meip_i[h]),
			.trap_o             (trap_o[h]),
			.fence_i_o          (fence_i),
			.commit_valid_o     (commit_valid_o[h]),
			.commit_pc_o        (commit_pc_o[h*X +: X]),
			.commit_inst_o      (commit_inst_o[h*32 +: 32]),
			.commit_we_o        (commit_we_o[h]),
			.commit_rd_o        (commit_rd_o[h*5 +: 5]),
			.commit_data_o      (commit_data_o[h*X +: X]),
			.commit_mem_re_o    (commit_mem_re_o[h]),
			.commit_mem_we_o    (commit_mem_we_o[h]),
			.commit_mem_addr_o  (commit_mem_addr_o[h*X +: X]),
			.commit_mem_wdata_o (commit_mem_wdata_o[h*X +: X]),
			.commit_mem_wstrb_o (commit_mem_wstrb_o[h*S +: S]),
			.perf_cycles_o      (perf_cycles_o[h*64 +: 64]),
			.perf_instret_o     (perf_instret_o[h*64 +: 64]),
			.perf_stalls_o      (stalls),
			.perf_flushes_o     (flushes)
		);

		l1i #(.AGENT_ID(2 * h + 1), .BYTES(L1I_BYTES), .WAYS(L1_WAYS)) u_l1i (
			.clk_i            (clk_i),
			.rst_ni           (rst_ni),
			.core_req_valid_i (i_req_valid),
			.core_req_ready_o (i_req_ready),
			.core_req_addr_i  (i_req_addr),
			.core_rsp_valid_o (i_rsp_valid),
			.core_rsp_data_o  (i_rsp_data),
			.fence_i_i        (fence_i),
			.req_valid_o      (a_req_valid[2*h+1]),
			.req_ready_i      (a_req_ready[2*h+1]),
			.req_o            (a_req[(2*h+1)*WQ +: WQ]),
			.gnt_valid_i      (a_gnt_valid[2*h+1]),
			.gnt_ready_o      (a_gnt_ready[2*h+1]),
			.gnt_i            (a_gnt[(2*h+1)*WG +: WG]),
			.perf_o           (perf_l1i_o[h*320 +: 320])
		);
		// the L1I is not tracked by the directory: it gets no snoops and sends no responses
		assign a_snp_ready[2*h+1] = 1'b1;
		assign a_rsp_valid[2*h+1] = 1'b0;
		assign a_rsp[(2*h+1)*WR +: WR]       = '0;

		l1d #(.AGENT_ID(2 * h), .BYTES(L1D_BYTES), .WAYS(L1_WAYS)) u_l1d (
			.clk_i            (clk_i),
			.rst_ni           (rst_ni),
			.core_req_valid_i (d_req_valid),
			.core_req_ready_o (d_req_ready),
			.core_req_addr_i  (d_addr),
			.core_req_we_i    (d_we),
			.core_req_wstrb_i (d_wstrb),
			.core_req_wdata_i (d_wdata),
			.core_req_amo_i   (d_amo),
			.core_req_atop_i  (d_atop),
			.core_rsp_valid_o (d_rsp_valid),
			.core_rsp_data_o  (d_rsp_data),
			.req_valid_o      (a_req_valid[2*h]),
			.req_ready_i      (a_req_ready[2*h]),
			.req_o            (a_req[(2*h)*WQ +: WQ]),
			.snp_valid_i      (a_snp_valid[2*h]),
			.snp_ready_o      (a_snp_ready[2*h]),
			.snp_i            (a_snp[(2*h)*WS +: WS]),
			.rsp_valid_o      (a_rsp_valid[2*h]),
			.rsp_ready_i      (a_rsp_ready[2*h]),
			.rsp_o            (a_rsp[(2*h)*WR +: WR]),
			.gnt_valid_i      (a_gnt_valid[2*h]),
			.gnt_ready_o      (a_gnt_ready[2*h]),
			.gnt_i            (a_gnt[(2*h)*WG +: WG]),
			.io_req_valid_o   (o_req_valid[h]),
			.io_req_ready_i   (o_req_ready[h]),
			.io_req_addr_o    (o_addr),
			.io_req_we_o      (o_we),
			.io_req_wstrb_o   (o_wstrb),
			.io_req_wdata_o   (o_wdata),
			.io_rsp_valid_i   (o_rsp_valid[h]),
			.io_rsp_data_i    (o_rsp_data),
			.perf_o           (perf_l1d_o[h*320 +: 320])
		);
		assign o_req[h*OW +: OW] = {o_addr, o_we, o_wstrb, o_wdata};

		// the stall and flush counters exist in the core only (as in soc_flat)
		assign unused = ^{stalls, flushes, a_snp_valid[2*h+1], a_snp[(2*h+1)*WS +: WS], a_rsp_ready[2*h+1]};
	end

	// ------------------------------------------------------------------ crossbar and the L2 bank
	logic                  b_req_valid, b_req_ready, b_snp_valid, b_snp_ready;
	logic                  b_rsp_valid, b_rsp_ready, b_gnt_valid, b_gnt_ready;
	soc_pkg::req_t         b_req;
	soc_pkg::snp_t         b_snp;
	soc_pkg::rsp_t         b_rsp;
	soc_pkg::gnt_t         b_gnt;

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

	l2_bank #(.BANK_ID(0), .NBANKS(1), .NAGENTS(NA), .BYTES(L2_BYTES), .WAYS(L2_WAYS)) u_l2 (
		.clk_i           (clk_i),
		.rst_ni          (rst_ni),
		.req_valid_i     (b_req_valid), .req_ready_o (b_req_ready), .req_i (b_req),
		.snp_valid_o     (b_snp_valid), .snp_ready_i (b_snp_ready), .snp_o (b_snp),
		.rsp_valid_i     (b_rsp_valid), .rsp_ready_o (b_rsp_ready), .rsp_i (b_rsp),
		.gnt_valid_o     (b_gnt_valid), .gnt_ready_i (b_gnt_ready), .gnt_o (b_gnt),
		.mem_req_valid_o (mem_l_req_valid_o),
		.mem_req_ready_i (mem_l_req_ready_i),
		.mem_req_we_o    (mem_l_req_we_o),
		.mem_req_line_o  (mem_l_req_line_o),
		.mem_req_data_o  (mem_l_req_data_o),
		.mem_rsp_valid_i (mem_l_rsp_valid_i),
		.mem_rsp_data_i  (mem_l_rsp_data_i),
		.perf_o          (perf_l2_o)
	);

	// ------------------------------------------------------------------ uncached: arbiter, decode
	logic          u_valid, u_ready, u_rsp_v;
	logic [OW-1:0] u_bus;
	logic [IW-1:0] u_id;
	logic [X-1:0]  u_rsp_d, u_addr, u_wdata;
	logic          u_we;
	logic [S-1:0]  u_wstrb;

	rr_arbiter #(.N(NHARTS), .W(OW), .RW(X)) u_arb_io (
		.clk_i       (clk_i),
		.rst_ni      (rst_ni),
		.req_valid_i (o_req_valid),
		.req_ready_o (o_req_ready),
		.req_data_i  (o_req),
		.rsp_valid_o (o_rsp_valid),
		.rsp_data_o  (o_rsp_data),
		.req_valid_o (u_valid),
		.req_ready_i (u_ready),
		.req_data_o  (u_bus),
		.req_id_o    (u_id),
		.rsp_valid_i (u_rsp_v),
		.rsp_data_i  (u_rsp_d)
	);
	assign {u_addr, u_we, u_wstrb, u_wdata} = u_bus;

	logic to_clint, clint_q;
	assign to_clint = (u_addr[X-1:16] == CLINT_BASE[X-1:16]);
	always_ff @(posedge clk_i) begin
		if (!rst_ni)                 clint_q <= 1'b0;
		else if (u_valid && u_ready) clint_q <= to_clint;
	end

	logic         c_ready, c_rsp_v;
	logic [X-1:0] c_rsp_d;
	clint #(.NHARTS(NHARTS)) u_clint (
		.clk_i       (clk_i),
		.rst_ni      (rst_ni),
		.tick_i      (tick_i),
		.req_valid_i (u_valid & to_clint),
		.req_ready_o (c_ready),
		.req_addr_i  (u_addr[15:0]),
		.req_we_i    (u_we),
		.req_wstrb_i (u_wstrb),
		.req_wdata_i (u_wdata),
		.rsp_valid_o (c_rsp_v),
		.rsp_data_o  (c_rsp_d),
		.mtip_o      (mtip),
		.msip_o      (msip)
	);

	assign io_req_valid_o = u_valid & ~to_clint;
	assign io_req_addr_o  = u_addr;
	assign io_req_we_o    = u_we;
	assign io_req_wstrb_o = u_wstrb;
	assign io_req_wdata_o = u_wdata;

	assign u_ready = to_clint ? c_ready : io_req_ready_i;
	assign u_rsp_v = clint_q ? c_rsp_v : io_rsp_valid_i;
	assign u_rsp_d = clint_q ? c_rsp_d : io_rsp_data_i;

	/* verilator lint_off UNUSEDSIGNAL */
	logic [IW-1:0] unused_id;
	assign unused_id = u_id;
	/* verilator lint_on UNUSEDSIGNAL */

endmodule : soc_top
