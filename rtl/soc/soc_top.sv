// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// The SoC with caches (stage 2 step 4, ADR 022, docs/design/caches-power.md). The cacheless SoC of ADR 021
// stays as rtl/soc/soc_flat.sv, the reference for the same programs.
//
//   cores      core_pipe with HART_ID = 0 .. NHARTS-1, all starting at RESET_PC
//   L1         per hart an L1I (agent 2h + 1: ReadOnce, FENCE.I) and an L1D (agent 2h: MSI, write-back)
//   I/O ports  NDMA I/O-coherent ports (agents 2 NHARTS .. 2 NHARTS + NDMA - 1) for the GPU and DMA: REQ and
//              GNT only (ReadOnce, WriteOnce, Atomic; no line is ever held, so no snoop); the src field of a
//              request is set here to the port's agent id. A WriteAck means the write is visible to every
//              later request of every agent
//   coherence  the crossbar (rtl/cache/xbar.sv) between the agents and NBANKS L2 banks; line % NBANKS picks
//              the bank, the home of the line; L2_BYTES is the size of all banks together
//   memory     the banks' line ports, merged by a round-robin line_arb, go out as mem_l_* (one line per
//              request, answered in order)
//   uncached   addresses below 0x8000_0000 leave the L1Ds on their io ports, in order; one round-robin arbiter;
//                0x0200_0000 .. 0x0200_FFFF  the CLINT: timers and software interrupts
//                0x0300_1000 .. 0x0300_1FFF  the L2 control block (rtl/cache/l2_ctrl.sv): way masks, counters
//                anything else               out as io_* (UART, tohost of riscv-tests on the uncached path)
//   interrupts MSIP and MTIP of every hart from the CLINT; MEIP from outside
//   clocks     a hart's core runs on its own gated clock (rtl/common/clk_gate.sv, plan 5): stopped while
//              the core waits in WFI with nothing in flight (sleep_o), opened again by an interrupt line
//              enabled in its mie (the core's mip cannot see a line without a clock) or by the reset. Its L1I
//              and L1D stay on clk_i: a sleeping hart's L1D answers snoops. GATE_WFI = 0 keeps every core on
//              clk_i. mcycle counts the core's clock, so it stops while the core sleeps; mtime does not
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
	parameter int L2_WAYS   = 8,
	parameter int NBANKS    = 1,
	parameter int NDMA      = 0,
	parameter bit GATE_WFI  = 1'b1,
	localparam int ND       = (NDMA > 0) ? NDMA : 1             // port widths (one unused port when NDMA = 0)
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

	// the I/O-coherent ports: port d's soc_pkg::req_t / gnt_t in [d*REQ_W +: REQ_W] / [d*GNT_W +: GNT_W]
	input  logic [ND-1:0]                        dma_req_valid_i,
	output logic [ND-1:0]                        dma_req_ready_o,
	input  logic [ND*soc_pkg::REQ_W-1:0]         dma_req_i,
	output logic [ND-1:0]                        dma_gnt_valid_o,
	input  logic [ND-1:0]                        dma_gnt_ready_i,
	output logic [ND*soc_pkg::GNT_W-1:0]         dma_gnt_o,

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
	// the cache counters: hart h's l1_perf_t in [h*320 +: 320]; the L2's l2_perf_t, every field the sum
	// over the banks
	output logic [NHARTS*320-1:0]                perf_l1i_o,
	output logic [NHARTS*320-1:0]                perf_l1d_o,
	output soc_pkg::l2_perf_t                    perf_l2_o
);

	localparam int X   = riscv_pkg::XLEN;
	localparam int S   = X / 8;
	localparam int NC  = 2 * NHARTS;                          // cache agents: an L1D and an L1I per hart
	localparam int NA  = NC + NDMA;                           // and the I/O-coherent ports
	localparam int IW  = (NHARTS > 1) ? $clog2(NHARTS) : 1;
	localparam int OW  = X + 1 + S + X;                       // an uncached request: addr, we, wstrb, wdata
	localparam logic [X-1:0] CLINT_BASE = X'(32'h0200_0000);
	localparam logic [X-1:0] L2C_BASE   = X'(32'h0300_1000);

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
		logic         core_clk, sleep, sleep_q;
		logic [2:0]   wake_en;

		// the core's clock: stopped from the cycle after it reported sleep until an enabled interrupt line
		// rises (combinationally: the latch of clk_gate takes the enable in the low phase before the edge)
		always_ff @(posedge clk_i) begin
			if (!rst_ni) sleep_q <= 1'b0;
			else         sleep_q <= GATE_WFI & sleep;
		end
		clk_gate u_core_cg (
			.clk_i     (clk_i),
			.en_i      (~sleep_q | ~rst_ni | (|({irq_meip_i[h], mtip[h], msip[h]} & wake_en))),
			.test_en_i (1'b0),
			.gclk_o    (core_clk)
		);

		core_pipe #(
			.RESET_PC (RESET_PC),
			.HART_ID  (h),
			.DEBUG    (DEBUG),
			.MUL_BITS (MUL_BITS),
			.BP       (BP)
		) u_core (
			.clk_i              (core_clk),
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
			.sleep_o            (sleep),
			.wake_en_o          (wake_en),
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

	// ------------------------------------------------------------------ the I/O-coherent ports
	for (genvar d = 0; d < NDMA; d++) begin : g_dma
		soc_pkg::req_t r;
		always_comb begin
			r     = soc_pkg::req_t'(dma_req_i[d*WQ +: WQ]);
			r.src = soc_pkg::AGENT_W'(NC + d);
		end
		assign a_req_valid[NC+d]        = dma_req_valid_i[d];
		assign dma_req_ready_o[d]       = a_req_ready[NC+d];
		assign a_req[(NC+d)*WQ +: WQ]   = r;
		assign dma_gnt_valid_o[d]       = a_gnt_valid[NC+d];
		assign a_gnt_ready[NC+d]        = dma_gnt_ready_i[d];
		assign dma_gnt_o[d*WG +: WG]    = a_gnt[(NC+d)*WG +: WG];
		// no snoops (nothing is held) and no responses
		assign a_snp_ready[NC+d]        = 1'b1;
		assign a_rsp_valid[NC+d]        = 1'b0;
		assign a_rsp[(NC+d)*WR +: WR]   = '0;
		/* verilator lint_off UNUSEDSIGNAL */
		logic unused;
		assign unused = ^{a_snp_valid[NC+d], a_snp[(NC+d)*WS +: WS], a_rsp_ready[NC+d]};
		/* verilator lint_on UNUSEDSIGNAL */
	end
	if (NDMA == 0) begin : g_no_dma
		assign dma_req_ready_o = '0;
		assign dma_gnt_valid_o = '0;
		assign dma_gnt_o       = '0;
		/* verilator lint_off UNUSEDSIGNAL */
		logic unused;
		assign unused = ^{dma_req_valid_i, dma_req_i, dma_gnt_ready_i};
		/* verilator lint_on UNUSEDSIGNAL */
	end

	// ------------------------------------------------------------------ crossbar and the L2 banks
	logic [NBANKS-1:0]     b_req_valid, b_req_ready, b_snp_valid, b_snp_ready;
	logic [NBANKS-1:0]     b_rsp_valid, b_rsp_ready, b_gnt_valid, b_gnt_ready;
	logic [NBANKS*WQ-1:0]  b_req;
	logic [NBANKS*WS-1:0]  b_snp;
	logic [NBANKS*WR-1:0]  b_rsp;
	logic [NBANKS*WG-1:0]  b_gnt;

	xbar #(.NAGENTS(NA), .NBANKS(NBANKS)) u_xbar (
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

	localparam int LA = soc_pkg::LA_W;
	localparam int LB = soc_pkg::LINE_BITS;
	localparam int PB = 9 * 64;                              // one l2_perf_t
	logic [NBANKS-1:0]     m_valid, m_ready, m_we, m_rsp_valid;
	logic [NBANKS*LA-1:0]  m_line;
	logic [NBANKS*LB-1:0]  m_data;
	logic [LB-1:0]         m_rsp_data;
	logic [NBANKS*PB-1:0]  perf_banks;                       // bank b's l2_perf_t in [b*PB +: PB]

	logic [NA*L2_WAYS-1:0] way_mask;                         // from the L2 control block
	logic [NA-1:0]         resv_drop [NBANKS];               // one reservation per agent across the banks

	for (genvar b = 0; b < NBANKS; b++) begin : g_bank
		soc_pkg::snp_t     snp;
		soc_pkg::gnt_t     gnt;
		soc_pkg::l2_perf_t perf;
		logic [NA-1:0]     kill;                             // the other banks' LR/SC/Offline
		always_comb begin
			kill = '0;
			for (int o = 0; o < NBANKS; o++)
				if (o != b) kill = kill | resv_drop[o];
		end
		l2_bank #(.BANK_ID(b), .NBANKS(NBANKS), .NAGENTS(NA), .BYTES(L2_BYTES / NBANKS), .WAYS(L2_WAYS)) u_l2 (
			.clk_i           (clk_i),
			.rst_ni          (rst_ni),
			.req_valid_i     (b_req_valid[b]), .req_ready_o (b_req_ready[b]), .req_i (soc_pkg::req_t'(b_req[b*WQ +: WQ])),
			.snp_valid_o     (b_snp_valid[b]), .snp_ready_i (b_snp_ready[b]), .snp_o (snp),
			.rsp_valid_i     (b_rsp_valid[b]), .rsp_ready_o (b_rsp_ready[b]), .rsp_i (soc_pkg::rsp_t'(b_rsp[b*WR +: WR])),
			.gnt_valid_o     (b_gnt_valid[b]), .gnt_ready_i (b_gnt_ready[b]), .gnt_o (gnt),
			.mem_req_valid_o (m_valid[b]),
			.mem_req_ready_i (m_ready[b]),
			.mem_req_we_o    (m_we[b]),
			.mem_req_line_o  (m_line[b*LA +: LA]),
			.mem_req_data_o  (m_data[b*LB +: LB]),
			.mem_rsp_valid_i (m_rsp_valid[b]),
			.mem_rsp_data_i  (m_rsp_data),
			.way_mask_i      (way_mask),
			.resv_drop_o     (resv_drop[b]),
			.resv_kill_i     (kill),
			.perf_o          (perf)
		);
		assign b_snp[b*WS +: WS]      = snp;
		assign b_gnt[b*WG +: WG]      = gnt;
		assign perf_banks[b*PB +: PB] = perf;
	end

	// the L2 counters of all banks added up, field by field
	always_comb begin
		logic [PB-1:0] sum;
		sum = '0;
		for (int b = 0; b < NBANKS; b++)
			for (int f = 0; f < 9; f++)
				sum[f*64 +: 64] = sum[f*64 +: 64] + perf_banks[b*PB + f*64 +: 64];
		perf_l2_o = sum;
	end

	line_arb #(.N(NBANKS), .DEPTH(4)) u_line_arb (
		.clk_i           (clk_i),
		.rst_ni          (rst_ni),
		.in_req_valid_i  (m_valid),
		.in_req_ready_o  (m_ready),
		.in_req_we_i     (m_we),
		.in_req_line_i   (m_line),
		.in_req_data_i   (m_data),
		.in_rsp_valid_o  (m_rsp_valid),
		.in_rsp_data_o   (m_rsp_data),
		.out_req_valid_o (mem_l_req_valid_o),
		.out_req_ready_i (mem_l_req_ready_i),
		.out_req_we_o    (mem_l_req_we_o),
		.out_req_line_o  (mem_l_req_line_o),
		.out_req_data_o  (mem_l_req_data_o),
		.out_rsp_valid_i (mem_l_rsp_valid_i),
		.out_rsp_data_i  (mem_l_rsp_data_i)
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

	// which device answers the request in flight (one at a time: the arbiter waits for the response)
	logic to_clint, to_l2c, clint_q, l2c_q;
	assign to_clint = (u_addr[X-1:16] == CLINT_BASE[X-1:16]);
	assign to_l2c   = (u_addr[X-1:12] == L2C_BASE[X-1:12]);
	always_ff @(posedge clk_i) begin
		if (!rst_ni) begin
			clint_q <= 1'b0;
			l2c_q   <= 1'b0;
		end else if (u_valid && u_ready) begin
			clint_q <= to_clint;
			l2c_q   <= to_l2c;
		end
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

	logic         l_ready, l_rsp_v;
	logic [X-1:0] l_rsp_d;
	l2_ctrl #(.NAGENTS(NA), .NCPU(NC), .WAYS(L2_WAYS), .NBANKS(NBANKS)) u_l2_ctrl (
		.clk_i       (clk_i),
		.rst_ni      (rst_ni),
		.req_valid_i (u_valid & to_l2c),
		.req_ready_o (l_ready),
		.req_addr_i  (u_addr[11:0]),
		.req_we_i    (u_we),
		.req_wstrb_i (u_wstrb),
		.req_wdata_i (u_wdata),
		.rsp_valid_o (l_rsp_v),
		.rsp_data_o  (l_rsp_d),
		.perf_i      (perf_banks),
		.way_mask_o  (way_mask)
	);

	assign io_req_valid_o = u_valid & ~to_clint & ~to_l2c;
	assign io_req_addr_o  = u_addr;
	assign io_req_we_o    = u_we;
	assign io_req_wstrb_o = u_wstrb;
	assign io_req_wdata_o = u_wdata;

	assign u_ready = to_clint ? c_ready : to_l2c ? l_ready : io_req_ready_i;
	assign u_rsp_v = clint_q ? c_rsp_v : l2c_q ? l_rsp_v : io_rsp_valid_i;
	assign u_rsp_d = clint_q ? c_rsp_d : l2c_q ? l_rsp_d : io_rsp_data_i;

	/* verilator lint_off UNUSEDSIGNAL */
	logic [IW-1:0] unused_id;
	assign unused_id = u_id;
	/* verilator lint_on UNUSEDSIGNAL */

endmodule : soc_top
