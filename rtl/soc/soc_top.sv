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
//                0x0300_0000 .. 0x0300_0FFF  the power controller (rtl/soc/pmu.sv): a domain per hart
//                0x0300_1000 .. 0x0300_1FFF  the L2 control block (rtl/cache/l2_ctrl.sv): way masks, counters
//                anything else               out as io_* (UART, tohost of riscv-tests on the uncached path)
//   interrupts MSIP and MTIP of every hart from the CLINT; MEIP from outside
//   clocks     a hart's core runs on its own gated clock (rtl/common/clk_gate.sv, plan 5): stopped while
//              the core waits in WFI with nothing in flight (sleep_o), opened again by an interrupt line
//              enabled in its mie (the core's mip cannot see a line without a clock) or by the reset. Its L1I
//              and L1D run on the domain's L1 clock, which runs in RUN and CLOCK_GATED (a hart asleep in WFI
//              still answers snoops) and stops only in RETENTION and OFF, after the L1D has left the directory.
//              The interrupt lines are synchronous to clk_i (MEIP from a source on clk_i): one opens a clock gate
//              in the cycle it rises. GATE_WFI = 0 keeps every core on
//              clk_i. mcycle counts the core's clock, so it stops while the core sleeps; mtime does not
//   power      plan 6, ADR 023: each hart (core, L1I, L1D) is a power domain of the pmu. RETENTION and OFF: the
//              pmu asks (pwr_req), the domain flushes its L1D out of the directory and accepts, or denies when an
//              interrupt enabled in its mie comes first; then every output of the domain passes poison (random
//              values in simulation) and an iso cell (clamped to 0), its L1 clock stops, and in OFF the domain
//              is held in reset. The core clock is the step 5 gate AND the pmu's core_en, from one clk_gate.
//              START_OFF (a bit per hart) leaves harts in OFF after the reset until hart_start
//
// Simulation checks: no grant or snoop for an isolated hart. TEST_ISO_BYPASS (tests only) leaves the outputs
// of the last hart without isolation, to show that the poison makes a missing iso cell fail the tests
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
	parameter bit GATE_L2   = 1'b1,                              // stop an idle L2 bank's clock (plan 6)
	parameter int START_OFF = 0,                                 // bit h: hart h leaves the reset in OFF
	parameter bit TEST_ISO_BYPASS = 1'b0,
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
	localparam logic [X-1:0] PMU_BASE   = X'(32'h0300_0000);

	initial begin
		if (TEST_ISO_BYPASS) $warning("soc_top: TEST_ISO_BYPASS set: the last hart's outputs are not isolated (a test build)");
	end

	// the power controller's controls, a bit per hart
	logic [NHARTS-1:0]       p_sleep, p_req, p_accept, p_deny, p_online_req, p_online_done;
	logic [NHARTS-1:0]       p_clk_en, p_core_en, p_rst_n, p_core_rst_n, p_iso;
	logic [3*NHARTS-1:0]     p_wake;

`ifndef SYNTHESIS
	logic reset_seen;                                         // the checks start after the first reset
	initial reset_seen = 1'b0;
	always @(posedge clk_i) if (!rst_ni) reset_seen <= 1'b1;
`endif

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
		// the domain's outputs before isolation
		logic         r_trap, r_cvalid, r_cwe, r_cmre, r_cmwe;
		logic [X-1:0] r_cpc, r_cdata, r_cmaddr, r_cmwdata;
		logic [31:0]  r_cinst;
		logic [4:0]   r_crd;
		logic [S-1:0] r_cmwstrb;
		logic [63:0]  r_pcyc, r_pins;
		logic         r_ireq_valid, r_ignt_ready, r_dreq_valid, r_snp_ready, r_rsp_valid, r_dgnt_ready, r_oreq_valid;
		soc_pkg::req_t r_ireq, r_dreq;
		soc_pkg::rsp_t r_rsp;
		soc_pkg::l1_perf_t r_perf_l1i, r_perf_l1d;
		logic         core_clk, l1_clk, sleep, sleep_q, dom_rst_n, core_rst_n, wake_now;
		logic [2:0]   wake_en;
		logic         fl_done, fl_aborted, fl_abort, onl_done;

		// the domain's clocks and resets (plan 6): the L1 clock runs except in RETENTION and OFF; the reset of
		// the domain and of its core come from the pmu too. During the SoC reset every clock runs
		clk_gate u_l1_cg (
			.clk_i     (clk_i),
			.en_i      (p_clk_en[h] | ~rst_ni),
			.test_en_i (1'b0),
			.gclk_o    (l1_clk)
		);
		assign dom_rst_n  = rst_ni & p_rst_n[h];
		assign core_rst_n = rst_ni & p_core_rst_n[h];

		// the core's clock: stopped from the cycle after it reported sleep until an enabled interrupt line
		// rises (combinationally: the latch of clk_gate takes the enable in the low phase before the edge), and
		// whenever the pmu stops it
		assign wake_now = |({irq_meip_i[h], mtip[h], msip[h]} & wake_en);
		always_ff @(posedge l1_clk) begin
			if (!dom_rst_n) sleep_q <= 1'b0;
			else            sleep_q <= GATE_WFI & sleep;
		end
		clk_gate u_core_cg (
			.clk_i     (clk_i),
			.en_i      (~rst_ni | (p_core_en[h] & (~sleep_q | wake_now))),
			.test_en_i (1'b0),
			.gclk_o    (core_clk)
		);

		// the domain's answer to the pmu: its L1D leaves the directory while the core sleeps; an enabled
		// interrupt (or the core leaving WFI) aborts the flush and the domain denies
		logic dsleep, daccept, ddeny, donl;
		assign fl_abort = ~sleep_q | wake_now;
		assign dsleep   = sleep_q;
		assign daccept  = p_req[h] & fl_done & ~fl_abort;
		assign ddeny    = p_req[h] & fl_aborted;
		assign donl     = onl_done;

		core_pipe #(
			.RESET_PC (RESET_PC),
			.HART_ID  (h),
			.DEBUG    (DEBUG),
			.MUL_BITS (MUL_BITS),
			.BP       (BP)
		) u_core (
			.clk_i              (core_clk),
			.rst_ni             (core_rst_n),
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
			.trap_o             (r_trap),
			.fence_i_o          (fence_i),
			.commit_valid_o     (r_cvalid),
			.commit_pc_o        (r_cpc),
			.commit_inst_o      (r_cinst),
			.commit_we_o        (r_cwe),
			.commit_rd_o        (r_crd),
			.commit_data_o      (r_cdata),
			.commit_mem_re_o    (r_cmre),
			.commit_mem_we_o    (r_cmwe),
			.commit_mem_addr_o  (r_cmaddr),
			.commit_mem_wdata_o (r_cmwdata),
			.commit_mem_wstrb_o (r_cmwstrb),
			.perf_cycles_o      (r_pcyc),
			.perf_instret_o     (r_pins),
			.perf_stalls_o      (stalls),
			.perf_flushes_o     (flushes)
		);

		l1i #(.AGENT_ID(2 * h + 1), .BYTES(L1I_BYTES), .WAYS(L1_WAYS)) u_l1i (
			.clk_i            (l1_clk),
			.rst_ni           (dom_rst_n),
			.core_req_valid_i (i_req_valid),
			.core_req_ready_o (i_req_ready),
			.core_req_addr_i  (i_req_addr),
			.core_rsp_valid_o (i_rsp_valid),
			.core_rsp_data_o  (i_rsp_data),
			.fence_i_i        (fence_i | daccept),                     // RETENTION / OFF: nothing kept
			.req_valid_o      (r_ireq_valid),
			.req_ready_i      (a_req_ready[2*h+1]),
			.req_o            (r_ireq),
			.gnt_valid_i      (a_gnt_valid[2*h+1]),
			.gnt_ready_o      (r_ignt_ready),
			.gnt_i            (a_gnt[(2*h+1)*WG +: WG]),
			.perf_o           (r_perf_l1i)
		);
		// the L1I is not tracked by the directory: it gets no snoops and sends no responses
		assign a_snp_ready[2*h+1] = 1'b1;
		assign a_rsp_valid[2*h+1] = 1'b0;
		assign a_rsp[(2*h+1)*WR +: WR]       = '0;

		l1d #(.AGENT_ID(2 * h), .BYTES(L1D_BYTES), .WAYS(L1_WAYS), .NBANKS(NBANKS)) u_l1d (
			.clk_i            (l1_clk),
			.rst_ni           (dom_rst_n),
			.flush_req_i      (p_req[h]),
			.flush_abort_i    (fl_abort),
			.flush_done_o     (fl_done),
			.flush_aborted_o  (fl_aborted),
			.online_req_i     (p_online_req[h]),
			.online_done_o    (onl_done),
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
			.req_valid_o      (r_dreq_valid),
			.req_ready_i      (a_req_ready[2*h]),
			.req_o            (r_dreq),
			.snp_valid_i      (a_snp_valid[2*h]),
			.snp_ready_o      (r_snp_ready),
			.snp_i            (a_snp[(2*h)*WS +: WS]),
			.rsp_valid_o      (r_rsp_valid),
			.rsp_ready_i      (a_rsp_ready[2*h]),
			.rsp_o            (r_rsp),
			.gnt_valid_i      (a_gnt_valid[2*h]),
			.gnt_ready_o      (r_dgnt_ready),
			.gnt_i            (a_gnt[(2*h)*WG +: WG]),
			.io_req_valid_o   (r_oreq_valid),
			.io_req_ready_i   (o_req_ready[h]),
			.io_req_addr_o    (o_addr),
			.io_req_we_o      (o_we),
			.io_req_wstrb_o   (o_wstrb),
			.io_req_wdata_o   (o_wdata),
			.io_rsp_valid_i   (o_rsp_valid[h]),
			.io_rsp_data_i    (o_rsp_data),
			.perf_o           (r_perf_l1d)
		);

		// every output of the domain: poison (simulation) and isolation while the pmu says so; one dom_out per
		// signal or bus
		localparam int TW = 1 + 1 + X + 32 + 1 + 5 + X + 1 + 1 + X + X + S + 64 + 64;   // the core's trace
		logic bp;
		assign bp = TEST_ISO_BYPASS && h == NHARTS - 1;
		dom_out #(.W(TW)) u_o_trace (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp),
			.d_i({r_trap, r_cvalid, r_cpc, r_cinst, r_cwe, r_crd, r_cdata, r_cmre, r_cmwe, r_cmaddr, r_cmwdata,
			      r_cmwstrb, r_pcyc, r_pins}),
			.q_o({trap_o[h], commit_valid_o[h], commit_pc_o[h*X +: X], commit_inst_o[h*32 +: 32], commit_we_o[h],
			      commit_rd_o[h*5 +: 5], commit_data_o[h*X +: X], commit_mem_re_o[h], commit_mem_we_o[h],
			      commit_mem_addr_o[h*X +: X], commit_mem_wdata_o[h*X +: X], commit_mem_wstrb_o[h*S +: S],
			      perf_cycles_o[h*64 +: 64], perf_instret_o[h*64 +: 64]}));
		dom_out #(.W(1))   u_o_ireqv (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_ireq_valid), .q_o(a_req_valid[2*h+1]));
		dom_out #(.W(WQ))  u_o_ireq  (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_ireq),       .q_o(a_req[(2*h+1)*WQ +: WQ]));
		dom_out #(.W(1))   u_o_ignt  (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_ignt_ready), .q_o(a_gnt_ready[2*h+1]));
		dom_out #(.W(320)) u_o_pl1i  (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_perf_l1i),   .q_o(perf_l1i_o[h*320 +: 320]));
		dom_out #(.W(1))   u_o_dreqv (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_dreq_valid), .q_o(a_req_valid[2*h]));
		dom_out #(.W(WQ))  u_o_dreq  (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_dreq),       .q_o(a_req[(2*h)*WQ +: WQ]));
		dom_out #(.W(1))   u_o_snpr  (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_snp_ready),  .q_o(a_snp_ready[2*h]));
		dom_out #(.W(1))   u_o_rspv  (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_rsp_valid),  .q_o(a_rsp_valid[2*h]));
		dom_out #(.W(WR))  u_o_rsp   (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_rsp),        .q_o(a_rsp[(2*h)*WR +: WR]));
		dom_out #(.W(1))   u_o_dgnt  (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_dgnt_ready), .q_o(a_gnt_ready[2*h]));
		dom_out #(.W(1))   u_o_oreqv (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_oreq_valid), .q_o(o_req_valid[h]));
		dom_out #(.W(OW))  u_o_oreq  (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i({o_addr, o_we, o_wstrb, o_wdata}),
		                              .q_o(o_req[h*OW +: OW]));
		dom_out #(.W(320)) u_o_pl1d  (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i(r_perf_l1d),   .q_o(perf_l1d_o[h*320 +: 320]));
		dom_out #(.W(4))   u_o_pmu   (.clk_i, .iso_i(p_iso[h]), .bypass_i(bp), .d_i({dsleep, daccept, ddeny, donl}),
		                              .q_o({p_sleep[h], p_accept[h], p_deny[h], p_online_done[h]}));
		assign p_wake[3*h +: 3] = {irq_meip_i[h], mtip[h], msip[h]};

`ifndef SYNTHESIS
		// nothing may be sent to an isolated hart: its L1s do not see it (checked after the first reset)
		always @(posedge clk_i) if (rst_ni && reset_seen && p_iso[h]) begin
			if (a_gnt_valid[2*h] || a_gnt_valid[2*h+1]) $error("soc_top: a grant for isolated hart %0d", h);
			if (a_snp_valid[2*h])                      $error("soc_top: a snoop for isolated hart %0d", h);
			if (o_rsp_valid[h])                        $error("soc_top: an uncached response for isolated hart %0d", h);
		end
`endif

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
		logic              idle, bank_clk;
		always_comb begin
			kill = '0;
			for (int o = 0; o < NBANKS; o++)
				if (o != b) kill = kill | resv_drop[o];
		end
		// plan 6: an idle bank's clock stops; anything arriving opens it in the same cycle (the gate's latch
		// takes the enable in the low phase before the edge)
		clk_gate u_bank_cg (
			.clk_i     (clk_i),
			.en_i      (~GATE_L2 | ~rst_ni | ~idle | b_req_valid[b] | b_rsp_valid[b] | m_rsp_valid[b] | (|kill)),
			.test_en_i (1'b0),
			.gclk_o    (bank_clk)
		);
		l2_bank #(.BANK_ID(b), .NBANKS(NBANKS), .NAGENTS(NA), .BYTES(L2_BYTES / NBANKS), .WAYS(L2_WAYS)) u_l2 (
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
			.mem_req_data_o  (m_data[b*LB +: LB]),
			.mem_rsp_valid_i (m_rsp_valid[b]),
			.mem_rsp_data_i  (m_rsp_data),
			.way_mask_i      (way_mask),
			.resv_drop_o     (resv_drop[b]),
			.resv_kill_i     (kill),
			.perf_o          (perf),
			.idle_o          (idle)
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
	logic to_clint, to_l2c, to_pmu, clint_q, l2c_q, pmu_q;
	assign to_clint = (u_addr[X-1:16] == CLINT_BASE[X-1:16]);
	assign to_l2c   = (u_addr[X-1:12] == L2C_BASE[X-1:12]);
	assign to_pmu   = (u_addr[X-1:12] == PMU_BASE[X-1:12]);
	always_ff @(posedge clk_i) begin
		if (!rst_ni) begin
			clint_q <= 1'b0;
			l2c_q   <= 1'b0;
			pmu_q   <= 1'b0;
		end else if (u_valid && u_ready) begin
			clint_q <= to_clint;
			l2c_q   <= to_l2c;
			pmu_q   <= to_pmu;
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

	logic         pm_ready, pm_rsp_v;
	logic [X-1:0] pm_rsp_d;
	pmu #(.NDOM(NHARTS), .START_OFF(NHARTS'(START_OFF))) u_pmu (
		.clk_i         (clk_i),
		.rst_ni        (rst_ni),
		.req_valid_i   (u_valid & to_pmu),
		.req_ready_o   (pm_ready),
		.req_addr_i    (u_addr[11:0]),
		.req_we_i      (u_we),
		.req_wstrb_i   (u_wstrb),
		.req_wdata_i   (u_wdata),
		.rsp_valid_o   (pm_rsp_v),
		.rsp_data_o    (pm_rsp_d),
		.sleep_i       (p_sleep),
		.wake_i        (p_wake),
		.pwr_req_o     (p_req),
		.pwr_accept_i  (p_accept),
		.pwr_deny_i    (p_deny),
		.online_req_o  (p_online_req),
		.online_done_i (p_online_done),
		.clk_en_o      (p_clk_en),
		.core_en_o     (p_core_en),
		.rst_no        (p_rst_n),
		.core_rst_no   (p_core_rst_n),
		.iso_o         (p_iso)
	);

	assign io_req_valid_o = u_valid & ~to_clint & ~to_l2c & ~to_pmu;
	assign io_req_addr_o  = u_addr;
	assign io_req_we_o    = u_we;
	assign io_req_wstrb_o = u_wstrb;
	assign io_req_wdata_o = u_wdata;

	assign u_ready = to_clint ? c_ready : to_l2c ? l_ready : to_pmu ? pm_ready : io_req_ready_i;
	assign u_rsp_v = clint_q ? c_rsp_v : l2c_q ? l_rsp_v : pmu_q ? pm_rsp_v : io_rsp_valid_i;
	assign u_rsp_d = clint_q ? c_rsp_d : l2c_q ? l_rsp_d : pmu_q ? pm_rsp_d : io_rsp_data_i;

	/* verilator lint_off UNUSEDSIGNAL */
	logic [IW-1:0] unused_id;
	assign unused_id = u_id;
	/* verilator lint_on UNUSEDSIGNAL */

endmodule : soc_top
