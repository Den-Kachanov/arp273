// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// The L1 data cache of Sol (ADR 022, docs/design/caches-power.md): blocking (one miss in flight),
// write-back, write-allocate, MSI, physically indexed and tagged, tree pseudo-LRU.
//
// Core side: the data port of core_pipe unchanged (valid/ready, one request in flight, one response per
// request at least a cycle later). The tags (one sram, a lane per way) and the data (one sram per way)
// are read in parallel when a load or an atomic is taken, so a load hit answers in the next cycle and
// loads can follow each other every cycle. A store reads only the tags. A store hit answers in the next
// cycle and writes its word into the data sram then, unless that cycle takes a load (which reads the data
// srams): then the word waits in a one-word store buffer (ADR 025) and is written in the first cycle that
// does not take a load. So the buffer is full only in M_LOOK, across back-to-back load hits: a load hit to
// its word takes the bytes from it, a snoop cannot start then anyway, and an eviction or an atomic that
// needs the data of that set reads the set again (M_REREAD, one cycle) after the buffer is written. A store
// hit followed by anything costs no extra cycle (before: two cycles per store hit).
//
// Misses: the victim (an invalid way, else the pseudo-LRU way) leaves through a one-line write-back
// buffer (PutM with its data, or PutS) while GetS/GetM for the new line is sent right after it. A store to
// a line in S sends GetM (an upgrade).
//
// Atomics (ADR 026): an AMO to a line held in M runs here: the L1D reads the word, computes the AMO, writes
// the result in the next cycle (M_AMOW) and answers the old word. An AMO to a line not in M runs in the home
// (a far atomic: a line in S is given up first with PutS, then REQ_ATOMIC), so a contended word does not
// move between the L1Ds on every AMO. LR and SC always run here: a line in S or missing is first fetched
// with GetM (as for a store), the set is read again (M_REREAD) and the lookup runs once more. LR sets a reservation (the line) and holds the line for LR_HOLD cycles: a snoop to it waits until
// the SC, so two harts in LR/SC loops cannot keep taking the line from each other (forward progress). Only
// the first LR since the line came (or since the last SC) holds it, so a hart spinning with LRs on a taken
// lock cannot keep the line from the hart that frees the lock. The
// reservation is lost with the line (Inv, Recall, eviction; a Downgrade keeps it) and at every SC; an SC
// without it answers 1 at once and sends nothing.
// Addresses below 0x8000_0000 (soc_pkg::cacheable) go to the io port, in order, as plain accesses.
//
// Leaving the directory (plan 6, ADR 023): a flush request (flush_req_i, held by the power domain while the
// core sleeps in WFI) is taken in M_IDLE and closes the core port. The engine walks the sets: a set with no
// valid way costs a cycle (the state bits are flip-flops); otherwise the set is read, and in the next cycle
// (M_FREAD) its first valid way leaves through the write-back buffer as PutM (with data) or PutS; the engine waits
// for the PutAck (M_FWAIT, snoops are answered meanwhile, from the buffer as for an eviction) before it reads
// the set again. The reservation and an LR hold end at the start. Then Offline goes to every bank, one at a
// time (M_FOFF, the line field names the bank); with every ack the L1D is empty and out of the directory
// (M_DOWN, flush_done_o) until online_req_i: Online to every bank (M_FON), online_done_o with the last ack,
// and the core port opens again. online_req_i is also taken in M_IDLE (after the reset of a power-off).
// flush_abort_i (an interrupt came) is taken between lines: before Offline the walk stops (flush_aborted_o,
// M_IDLE, the lines already gone stay gone); once Offline went out the L1D sends Online after it and then
// reports flush_aborted_o, so a denied power-down always leaves the L1D in the directory.
//
// Snoops are answered in every state. A snoop to the line in the write-back buffer is answered from it;
// any other snoop reads the tag and data srams when the core side does not use them. Two exceptions: a snoop
// to the line of the L1's own pending request waits until the grant arrives (the home snoops an agent for a
// line only after granting it, so the grant is on its way), except an Inv to a line still held in S while
// its upgrade waits: that one is answered at once; and a snoop to the reserved line waits during the hold
// of an LR (at most LR_HOLD cycles).
module l1d #(
	parameter int AGENT_ID = 0,
	parameter int BYTES    = 16384,
	parameter int WAYS     = 4,
	parameter int LR_HOLD  = 64,                                    // cycles an LR holds its line (ADR 026)
	parameter int NBANKS   = 1                                      // the L2 banks: Offline and Online go to each
) (
	input  logic                             clk_i,
	input  logic                             rst_ni,

	// the power domain (plan 6): leave the directory and come back
	input  logic                             flush_req_i,
	input  logic                             flush_abort_i,
	output logic                             flush_done_o,
	output logic                             flush_aborted_o,
	input  logic                             online_req_i,
	output logic                             online_done_o,

	input  logic                             core_req_valid_i,
	output logic                             core_req_ready_o,
	input  logic [riscv_pkg::XLEN-1:0]       core_req_addr_i,
	input  logic                             core_req_we_i,
	input  logic [riscv_pkg::XLEN/8-1:0]     core_req_wstrb_i,
	input  logic [riscv_pkg::XLEN-1:0]       core_req_wdata_i,
	input  logic                             core_req_amo_i,
	input  logic [4:0]                       core_req_atop_i,
	output logic                             core_rsp_valid_o,
	output logic [riscv_pkg::XLEN-1:0]       core_rsp_data_o,

	output logic                             req_valid_o,
	input  logic                             req_ready_i,
	output soc_pkg::req_t                    req_o,
	input  logic                             snp_valid_i,
	output logic                             snp_ready_o,
	input  soc_pkg::snp_t                    snp_i,
	output logic                             rsp_valid_o,
	input  logic                             rsp_ready_i,
	output soc_pkg::rsp_t                    rsp_o,
	input  logic                             gnt_valid_i,
	output logic                             gnt_ready_o,
	input  soc_pkg::gnt_t                    gnt_i,

	output logic                             io_req_valid_o,
	input  logic                             io_req_ready_i,
	output logic [riscv_pkg::XLEN-1:0]       io_req_addr_o,
	output logic                             io_req_we_o,
	output logic [riscv_pkg::XLEN/8-1:0]     io_req_wstrb_o,
	output logic [riscv_pkg::XLEN-1:0]       io_req_wdata_o,
	input  logic                             io_rsp_valid_i,
	input  logic [riscv_pkg::XLEN-1:0]       io_rsp_data_i,

	output soc_pkg::l1_perf_t                perf_o
);

	localparam int X      = riscv_pkg::XLEN;
	localparam int NB     = X / 8;                                  // bytes in a core word
	localparam int WB     = $clog2(NB);
	localparam int LBYTES = soc_pkg::LINE_BYTES;
	localparam int LBITS  = soc_pkg::LINE_BITS;
	localparam int OFF    = soc_pkg::OFF_W;
	localparam int LA     = soc_pkg::LA_W;
	localparam int WI_W   = OFF - WB;                               // word index in a line
	localparam int SETS   = BYTES / (LBYTES * WAYS);
	localparam int SET_W  = $clog2(SETS);
	localparam int WAY_W  = $clog2(WAYS);
	localparam int TAG_W  = X - OFF - SET_W;
	localparam int NL     = SETS * WAYS;

	initial begin
		if (BYTES / WAYS > 4096) $error("l1d: BYTES / WAYS = %0d > 4096: a future VIPT L1 needs <= 4 KiB per way", BYTES / WAYS);
		if (SETS < 2 || (1 << SET_W) != SETS) $error("l1d: BYTES / (64 * WAYS) = %0d must be a power of two >= 2", SETS);
		if (WAYS < 2 || (1 << WAY_W) != WAYS) $error("l1d: WAYS (%0d) must be a power of two >= 2", WAYS);
		if (NBANKS < 1 || NBANKS > (1 << soc_pkg::BANK_W)) $error("l1d: NBANKS (%0d) must be 1..%0d", NBANKS, 1 << soc_pkg::BANK_W);
	end

	typedef enum logic [1:0] { L_I, L_S, L_M } lstate_e;
	typedef enum logic [3:0] {
		M_IDLE, M_LOOK, M_WAIT, M_IO, M_IOW, M_REREAD, M_AMOW,
		M_FSCAN, M_FREAD, M_FWAIT, M_FOFF, M_DOWN, M_FON                  // the flush engine and Online
	} main_e;
	typedef enum logic       { SN_IDLE, SN_LOOK } snoop_e;

	// ---------------------------------------------------------------- state bits and replacement
	lstate_e          st_q   [NL];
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
	// a byte mask of a line as a bit mask
	function automatic logic [LBITS-1:0] bitmask(input logic [LBYTES-1:0] be);
		for (int b = 0; b < LBYTES; b++) bitmask[b*8 +: 8] = {8{be[b]}};
	endfunction
	// the same for a core word
	function automatic logic [X-1:0] wordmask(input logic [NB-1:0] be);
		for (int b = 0; b < NB; b++) wordmask[b*8 +: 8] = {8{be[b]}};
	endfunction

	// ---------------------------------------------------------------- srams: tags (a lane per way), data (one per way)
	logic                    t_en, t_we;
	logic [WAYS-1:0]         t_be;
	logic [SET_W-1:0]        t_addr, d_addr;
	logic [WAYS*TAG_W-1:0]   t_wdata, t_rdata;
	logic [WAYS-1:0]         d_en, d_we;
	logic [LBYTES-1:0]       d_be;
	logic [LBITS-1:0]        d_wdata;
	logic [LBITS-1:0]        d_rdata [WAYS];

	sram #(.DEPTH(SETS), .WIDTH(WAYS * TAG_W), .BE(WAYS)) u_tag (
		.clk_i, .en_i(t_en), .we_i(t_we), .be_i(t_be), .addr_i(t_addr), .wdata_i(t_wdata), .rdata_o(t_rdata)
	);
	for (genvar w = 0; w < WAYS; w++) begin : g_data
		sram #(.DEPTH(SETS), .WIDTH(LBITS), .BE(LBYTES)) u_data (
			.clk_i, .en_i(d_en[w]), .we_i(d_we[w]), .be_i(d_be), .addr_i(d_addr), .wdata_i(d_wdata),
			.rdata_o(d_rdata[w])
		);
	end

	// ---------------------------------------------------------------- the request being served
	main_e                   m_q;
	logic [X-1:0]            q_addr, q_wdata;
	logic                    q_we, q_amo;
	logic [NB-1:0]           q_wstrb;
	logic [4:0]              q_atop;
	logic [WAY_W-1:0]        pend_way_q;                            // the way the pending miss fills
	logic                    q_rd_q;                                // the data srams were read when it was taken
	logic                    q_dread_q;                             // ... or read again in M_REREAD
	logic                    gnt_done_q;
	logic [X-1:0]            rdata_q;                               // the word for the core after a grant

	logic [SET_W-1:0]        q_set;
	logic [TAG_W-1:0]        q_tag;
	logic [WI_W-1:0]         q_wi;
	logic [LA-1:0]           q_la;
	logic [LBYTES-1:0]       q_lstrb;
	logic [LBITS-1:0]        q_ldata;
	logic [WB-1:0]           q_lane;
	assign q_set   = q_addr[OFF +: SET_W];
	assign q_tag   = q_addr[X-1 -: TAG_W];
	assign q_wi    = q_addr[OFF-1:WB];
	assign q_la    = q_addr[X-1:OFF];
	assign q_lstrb = LBYTES'(q_wstrb) << (NB * q_wi);
	assign q_ldata = LBITS'(q_wdata) << (X * q_wi);
	always_comb begin
		q_lane = '0;
		for (int b = NB - 1; b >= 0; b--)
			if (q_wstrb[b]) q_lane = WB'(b);
	end

	// ---------------------------------------------------------------- the flush engine (plan 6)
	localparam int BK_W = (NBANKS > 1) ? $clog2(NBANKS) : 1;
	logic [SET_W-1:0]  fl_set_q;                                    // the set being flushed
	logic [BK_W-1:0]   fl_bank_q;                                   // the bank of the next Offline / Online
	logic              fl_sent_q;                                   // its request went out, the ack is awaited
	logic              fl_abort_q;                                  // an abort came during the flush
	logic              fl_any;                                      // the set has a valid way
	logic [WAY_W-1:0]  fl_way;                                      // its first valid way
	logic              fl_last_set, fl_last_bank, fl_ack, fl_abort;
	always_comb begin
		fl_any = 1'b0;
		fl_way = '0;
		for (int w = WAYS - 1; w >= 0; w--)
			if (st_q[{fl_set_q, WAY_W'(w)}] != L_I) begin fl_any = 1'b1; fl_way = WAY_W'(w); end
	end
	assign fl_last_set  = fl_set_q == SET_W'(SETS - 1);
	assign fl_last_bank = int'(fl_bank_q) == NBANKS - 1;
	assign fl_abort     = fl_abort_q || flush_abort_i;
	assign fl_ack       = gnt_valid_i && ((m_q == M_FOFF && gnt_i.op == soc_pkg::GNT_OFFLINE_ACK) ||
	                                      (m_q == M_FON  && gnt_i.op == soc_pkg::GNT_ONLINE_ACK));
	assign flush_done_o    = m_q == M_DOWN;
	assign online_done_o   = m_q == M_FON && fl_ack && fl_last_bank && !fl_abort_q;
	assign flush_aborted_o = (m_q == M_FSCAN && fl_abort) || (m_q == M_FON && fl_ack && fl_last_bank && fl_abort_q);

	// lookup in M_LOOK: the srams were read with q_set in the cycle the request was taken
	logic [WAYS-1:0]  hitv;
	logic             hit;
	logic [WAY_W-1:0] hw, vic;
	lstate_e          hst;
	always_comb begin
		hit = 1'b0;
		hw  = '0;
		for (int w = 0; w < WAYS; w++)
			hitv[w] = st_q[{q_set, WAY_W'(w)}] != L_I && t_rdata[w*TAG_W +: TAG_W] == q_tag;
		for (int w = WAYS - 1; w >= 0; w--)
			if (hitv[w]) begin hit = 1'b1; hw = WAY_W'(w); end
		hst = st_q[{q_set, hw}];
		vic = plru_victim(plru_q[q_set]);
		for (int w = WAYS - 1; w >= 0; w--)
			if (st_q[{q_set, WAY_W'(w)}] == L_I) vic = WAY_W'(w);
	end
	lstate_e vst;
	assign vst = st_q[{q_set, vic}];

	logic look_load_hit, look_store_hit;
	assign look_load_hit  = (m_q == M_LOOK) && !q_amo && !q_we && hit;
	assign look_store_hit = (m_q == M_LOOK) && !q_amo && q_we && hit && hst == L_M;

	// ---------------------------------------------------------------- store buffer (one word, ADR 025)
	logic                    sb_valid_q;
	logic [SET_W-1:0]        sb_set_q;
	logic [WAY_W-1:0]        sb_way_q;
	logic [WI_W-1:0]         sb_wi_q;
	logic [NB-1:0]           sb_strb_q;
	logic [X-1:0]            sb_data_q;
	logic                    acc_rd;                                // a load or an atomic is taken: data srams read
	logic                    sb_word;                               // the buffer holds q's word (set, way, word)
	logic                    st_direct, st_buf, sb_drain;
	assign sb_word   = sb_valid_q && sb_set_q == q_set && sb_way_q == hw && sb_wi_q == q_wi;
	// the buffer is empty at a store hit: it is written in the cycle that takes the store (a store does not
	// read the data srams, and nothing else uses them in that cycle), so stores never meet in it
	assign st_buf    = look_store_hit && acc_rd;                    // a load is taken: the store waits
	assign st_direct = look_store_hit && !acc_rd;                   // the data srams are free: write now

	// the line's data, as read, is usable for an eviction or an atomic: read with no buffered word of the set
	// (or read again after the buffer was written)
	logic d_ok, need_data, need_reread;
	assign d_ok        = q_dread_q || (q_rd_q && !(sb_valid_q && sb_set_q == q_set));
	assign need_data   = (q_amo && hit && hst == L_M) || (!hit && vst != L_I);
	assign need_reread = (m_q == M_LOOK) && need_data && !d_ok;

	// ---------------------------------------------------------------- atomics in M (ADR 026)
	localparam int HOLD_W = $clog2(LR_HOLD + 1);
	logic                    resv_v_q;                              // the LR reservation: a line
	logic [LA-1:0]           resv_la_q;
	logic [HOLD_W-1:0]       hold_q;                                // cycles left of the LR's hold
	logic                    held_q;                                // an LR has held the line since it came
	logic [WAY_W-1:0]        amo_way_q;
	logic                    amo_wr_q;
	logic [X-1:0]            amo_new_q, amo_rsp_q;
	logic                    again_q;                               // the second lookup after a GetM: not counted
	logic                    is_lr, is_sc, resv_ok, sc_fail, amo_exec;
	logic [X-1:0]            a_old, a_a, a_b, a_sa, a_sb, a_r, a_new;
	logic                    a_w;
	assign is_lr    = q_atop == riscv_pkg::AMO_LR;
	assign is_sc    = q_atop == riscv_pkg::AMO_SC;
	assign resv_ok  = resv_v_q && resv_la_q == q_la;
	assign sc_fail  = (m_q == M_LOOK) && q_amo && is_sc && !resv_ok && !need_reread;
	assign amo_exec = (m_q == M_LOOK) && q_amo && hit && hst == L_M && !sc_fail && !need_reread;
	logic far, far_q;                                               // an AMO not in M: run in the home
	assign far      = q_amo && !is_lr && !is_sc && !(hit && hst == L_M);
	// the operation on the lanes of the word (.W: 4 bytes, sign-extended for MIN/MAX; .D: the whole word)
	assign a_w = (X == 32) || (q_wstrb != '1);
	always_comb begin
		a_old = d_rdata[hw][X * q_wi +: X];
		a_a   = a_old >> (8 * q_lane);
		a_b   = q_wdata >> (8 * q_lane);
		if (a_w) begin
			a_sa = X'($signed(a_a[31:0]));
			a_sb = X'($signed(a_b[31:0]));
			a_a  = X'(a_a[31:0]);
			a_b  = X'(a_b[31:0]);
		end else begin
			a_sa = a_a;
			a_sb = a_b;
		end
		unique case (q_atop)
			riscv_pkg::AMO_SWAP, riscv_pkg::AMO_SC: a_r = a_b;
			riscv_pkg::AMO_XOR:  a_r = a_a ^ a_b;
			riscv_pkg::AMO_OR:   a_r = a_a | a_b;
			riscv_pkg::AMO_AND:  a_r = a_a & a_b;
			riscv_pkg::AMO_MIN:  a_r = ($signed(a_sa) < $signed(a_sb)) ? a_a : a_b;
			riscv_pkg::AMO_MAX:  a_r = ($signed(a_sa) > $signed(a_sb)) ? a_a : a_b;
			riscv_pkg::AMO_MINU: a_r = (a_a < a_b) ? a_a : a_b;
			riscv_pkg::AMO_MAXU: a_r = (a_a > a_b) ? a_a : a_b;
			default:             a_r = a_a + a_b;
		endcase
		a_new = (a_old & ~wordmask(q_wstrb)) | ((a_r << (8 * q_lane)) & wordmask(q_wstrb));
	end

	// ---------------------------------------------------------------- REQ: the register and the one behind it
	logic                    req_valid_q, nxt_valid_q;
	soc_pkg::req_t           req_q, nxt_q;
	assign req_valid_o = req_valid_q;
	assign req_o       = req_q;

	// (a concatenation in field order: the Yosys 0.66 front end cannot assign fields of a returned struct)
	function automatic soc_pkg::req_t mkreq(input soc_pkg::req_op_e op, input logic [LA-1:0] la,
	                                        input logic [OFF-1:0] offset, input logic [4:0] atop,
	                                        input logic [LBYTES-1:0] strb, input logic [LBITS-1:0] data);
		mkreq = {op, soc_pkg::AGENT_W'(AGENT_ID), soc_pkg::TXN_W'(0), la, offset, atop, 1'b1, strb, data};
	endfunction

	// ---------------------------------------------------------------- write-back buffer
	logic                    wb_valid_q, wb_dirty_q;
	logic [LA-1:0]           wb_line_q;
	logic [LBITS-1:0]        wb_data_q;

	// ---------------------------------------------------------------- snoops
	snoop_e                  sn_q;
	logic                    rsp_valid_q;
	soc_pkg::rsp_t           rsp_q;
	assign rsp_valid_o = rsp_valid_q;
	assign rsp_o       = rsp_q;

	logic                    rsp_free, s_wb, s_defer, s_start, s_answer_wb;
	logic [SET_W-1:0]        s_set;
	logic [TAG_W-1:0]        s_tag;
	logic [WAYS-1:0]         s_hitv;
	logic                    s_hit;
	logic [WAY_W-1:0]        s_hw;
	assign rsp_free = ~rsp_valid_q | rsp_ready_i;
	assign s_set    = snp_i.line[SET_W-1:0];
	assign s_tag    = TAG_W'(snp_i.line >> SET_W);
	assign s_wb     = wb_valid_q && wb_line_q == snp_i.line;
	// a snoop to the line of the own pending request waits for the grant, except an Inv to a line held in S
	// (its upgrade waits behind another agent's GetM, which needs this InvAck): a Recall or Downgrade can only
	// meet the pending line if the grant was sent before it, so the grant arrives
	logic s_hold;                                                   // the reserved line during an LR's hold
	assign s_hold   = (hold_q != '0) && resv_v_q && snp_i.line == resv_la_q;
	// (a far AMO's line is not here: a snoop to it meets the write-back buffer or nothing)
	assign s_defer  = (m_q == M_WAIT) && snp_i.line == q_la &&
	                  (st_q[{q_set, pend_way_q}] == L_I || snp_i.op != soc_pkg::SNP_INV);
	assign s_answer_wb = (sn_q == SN_IDLE) && snp_valid_i && rsp_free && s_wb;
	assign s_start  = (sn_q == SN_IDLE) && snp_valid_i && rsp_free && !s_wb && !s_defer && !s_hold &&
	                  m_q != M_LOOK && m_q != M_REREAD && m_q != M_AMOW && m_q != M_FREAD &&
	                  !(m_q == M_FSCAN && fl_any) && !gnt_valid_i;
	always_comb begin
		s_hit = 1'b0;
		s_hw  = '0;
		for (int w = 0; w < WAYS; w++)
			s_hitv[w] = st_q[{s_set, WAY_W'(w)}] != L_I && t_rdata[w*TAG_W +: TAG_W] == s_tag;
		for (int w = WAYS - 1; w >= 0; w--)
			if (s_hitv[w]) begin s_hit = 1'b1; s_hw = WAY_W'(w); end
	end
	lstate_e sst;
	assign sst = st_q[{s_set, s_hw}];
	assign snp_ready_o = s_answer_wb || (sn_q == SN_LOOK);

	// the interconnect routes by dst; txn is 0 (one request in flight); err is not reported to the core yet
	/* verilator lint_off UNUSEDSIGNAL */
	logic unused_fields;
	assign unused_fields = ^{snp_i.dst, gnt_i.dst, gnt_i.txn, gnt_i.err};
	/* verilator lint_on UNUSEDSIGNAL */

	// ---------------------------------------------------------------- core side
	logic accept, wait_done;
	// a snoop goes first, unless it waits for the hold of an LR (the SC must get through)
	// (closed while the flush engine runs or the L1D is out of the directory; a flush or an Online is taken
	// in M_IDLE before a core request)
	assign core_req_ready_o = !(snp_valid_i && !s_hold) && ((m_q == M_IDLE && !flush_req_i && !online_req_i) ||
	                          look_load_hit || look_store_hit);
	assign accept           = core_req_valid_i && core_req_ready_o;
	// (an uncached access reads no sram: a store hit next to it is written at once, never buffered, so the
	// buffer lives only in M_LOOK; before plan 6 an uncached load counted here and left the word buffered in
	// M_IO, where a snoop could read the line without it)
	assign acc_rd           = accept && (!core_req_we_i || core_req_amo_i) && soc_pkg::cacheable(core_req_addr_i);
	assign wait_done        = (m_q == M_WAIT) && gnt_done_q && !req_valid_q && !nxt_valid_q && !wb_valid_q;

	always_comb begin
		core_rsp_valid_o = 1'b0;
		core_rsp_data_o  = rdata_q;
		if (look_load_hit) begin
			core_rsp_valid_o = 1'b1;
			core_rsp_data_o  = d_rdata[hw][X * q_wi +: X];
			if (sb_word)
				core_rsp_data_o = (core_rsp_data_o & ~wordmask(sb_strb_q)) | (sb_data_q & wordmask(sb_strb_q));
		end else if (look_store_hit || (wait_done && (!q_amo || far_q))) begin
			core_rsp_valid_o = 1'b1;
		end else if (m_q == M_AMOW) begin
			core_rsp_valid_o = 1'b1;
			core_rsp_data_o  = amo_rsp_q;
		end else if (m_q == M_IOW && io_rsp_valid_i) begin
			core_rsp_valid_o = 1'b1;
			core_rsp_data_o  = io_rsp_data_i;
		end
	end

	assign io_req_valid_o = (m_q == M_IO);
	assign io_req_addr_o  = q_addr;
	assign io_req_we_o    = q_we;
	assign io_req_wstrb_o = q_wstrb;
	assign io_req_wdata_o = q_wdata;

	// GNT: always taken (a snoop never starts in a cycle with a grant arriving)
	assign gnt_ready_o = 1'b1;
	logic g_fill;                                                   // DATA_S or DATA_M fills pend_way
	assign g_fill = gnt_valid_i && (gnt_i.op == soc_pkg::GNT_DATA_S || gnt_i.op == soc_pkg::GNT_DATA_M);
	logic [LBITS-1:0] g_line;                                        // the line written by a fill
	always_comb begin
		g_line = gnt_i.data;
		if (gnt_i.op == soc_pkg::GNT_DATA_M && q_we && !q_amo)
			g_line = (gnt_i.data & ~bitmask(q_lstrb)) | (q_ldata & bitmask(q_lstrb));
	end

	// ---------------------------------------------------------------- sram control
	// data srams, one user per cycle: a snoop or a taken load reads; a re-read; a grant writes; a store hit
	// writes; the store buffer writes when nothing else uses them
	assign sb_drain = sb_valid_q && !s_start && !acc_rd && !(m_q == M_WAIT && gnt_valid_i) && !st_direct;
	always_comb begin
		t_en    = 1'b0;
		t_we    = 1'b0;
		t_be    = '1;
		t_addr  = core_req_addr_i[OFF +: SET_W];
		t_wdata = {WAYS{q_tag}};
		d_en    = '0;
		d_we    = '0;
		d_be    = '1;
		d_addr  = core_req_addr_i[OFF +: SET_W];
		d_wdata = g_line;
		// tags
		if (s_start) begin
			t_en = 1'b1; t_addr = s_set;
		end else if (accept) begin
			t_en = 1'b1;
		end else if (m_q == M_REREAD) begin
			t_en = 1'b1; t_addr = q_set;
		end else if (m_q == M_FSCAN && fl_any) begin
			t_en = 1'b1; t_addr = fl_set_q;
		end else if (m_q == M_WAIT && g_fill) begin
			t_en   = 1'b1;
			t_we   = 1'b1;
			t_addr = q_set;
			t_be   = WAYS'(1) << pend_way_q;
		end
		// data
		if (s_start) begin
			d_en = '1; d_addr = s_set;
		end else if (acc_rd) begin
			d_en = '1;
		end else if (m_q == M_REREAD) begin
			d_en = '1; d_addr = q_set;
		end else if (m_q == M_FSCAN && fl_any) begin
			d_en = '1; d_addr = fl_set_q;
		end else if (m_q == M_WAIT && gnt_valid_i) begin
			d_addr = q_set;
			if (g_fill) begin
				d_en[pend_way_q] = 1'b1;
				d_we[pend_way_q] = 1'b1;
			end else if (gnt_i.op == soc_pkg::GNT_GRANT_M && !q_amo) begin
				d_en[pend_way_q] = 1'b1;
				d_we[pend_way_q] = 1'b1;
				d_be             = q_lstrb;
				d_wdata          = q_ldata;
			end
		end else if (m_q == M_AMOW) begin
			d_addr              = q_set;
			d_en[amo_way_q]     = amo_wr_q;
			d_we[amo_way_q]     = amo_wr_q;
			d_be                = q_lstrb;
			d_wdata             = LBITS'(amo_new_q) << (X * q_wi);
		end else if (st_direct) begin
			d_addr   = q_set;
			d_en[hw] = 1'b1;
			d_we[hw] = 1'b1;
			d_be     = q_lstrb;
			d_wdata  = q_ldata;
		end else if (sb_drain) begin
			d_addr         = sb_set_q;
			d_en[sb_way_q] = 1'b1;
			d_we[sb_way_q] = 1'b1;
			d_be           = LBYTES'(sb_strb_q) << (NB * sb_wi_q);
			d_wdata        = {(LBITS / X){sb_data_q}};                // d_be picks the word's lane
		end
	end

	// ---------------------------------------------------------------- state
`ifndef SYNTHESIS
	logic reset_seen;                                               // for the checks of the store buffer
	initial reset_seen = 1'b0;
	always @(posedge clk_i) if (!rst_ni) reset_seen <= 1'b1;
`endif
	soc_pkg::l1_perf_t perf_q;
	assign perf_o = perf_q;

	always_ff @(posedge clk_i) begin
		if (!rst_ni) begin
			for (int k = 0; k < NL; k++) st_q[k] <= L_I;
			for (int s = 0; s < SETS; s++) plru_q[s] <= '0;
			m_q         <= M_IDLE;
			sn_q        <= SN_IDLE;
			req_valid_q <= 1'b0;
			nxt_valid_q <= 1'b0;
			rsp_valid_q <= 1'b0;
			wb_valid_q  <= 1'b0;
			sb_valid_q  <= 1'b0;
			gnt_done_q  <= 1'b0;
			resv_v_q    <= 1'b0;
			hold_q      <= '0;
			held_q      <= 1'b0;
			fl_set_q    <= '0;
			fl_bank_q   <= '0;
			fl_sent_q   <= 1'b0;
			fl_abort_q  <= 1'b0;
			perf_q      <= '0;
		end else begin
			if (req_valid_q && req_ready_i) req_valid_q <= 1'b0;
			if (rsp_valid_q && rsp_ready_i) rsp_valid_q <= 1'b0;
			// the request behind the first one leaves when the first has gone (the home takes an agent's
			// requests in order and serializes a line, so a far atomic after its PutS needs no PutAck first)
			if ((!req_valid_q || req_ready_i) && nxt_valid_q) begin
				req_valid_q <= 1'b1;
				req_q       <= nxt_q;
				nxt_valid_q <= 1'b0;
			end

			// ------------------------------------------------ snoops
			if (s_answer_wb) begin
				rsp_valid_q    <= 1'b1;
				rsp_q          <= '0;
				rsp_q.src      <= soc_pkg::AGENT_W'(AGENT_ID);
				rsp_q.line     <= snp_i.line;
				perf_q.snoops  <= perf_q.snoops + 64'd1;
				if (snp_i.op != soc_pkg::SNP_INV && wb_dirty_q) begin
					rsp_q.op    <= soc_pkg::RSP_SNP_DATA;
					rsp_q.dirty <= 1'b1;
					rsp_q.data  <= wb_data_q;
					wb_dirty_q  <= 1'b0;                        // the PutM that follows is stale
				end else begin
					rsp_q.op    <= (snp_i.op == soc_pkg::SNP_INV) ? soc_pkg::RSP_INV_ACK : soc_pkg::RSP_SNP_ACK;
				end
			end
			if (s_start) sn_q <= SN_LOOK;
			if (sn_q == SN_LOOK) begin
				sn_q           <= SN_IDLE;
				rsp_valid_q    <= 1'b1;
				rsp_q          <= '0;
				rsp_q.src      <= soc_pkg::AGENT_W'(AGENT_ID);
				rsp_q.line     <= snp_i.line;
				perf_q.snoops  <= perf_q.snoops + 64'd1;
				unique case (snp_i.op)
					soc_pkg::SNP_INV: begin
						rsp_q.op <= soc_pkg::RSP_INV_ACK;
						if (s_hit) st_q[{s_set, s_hw}] <= L_I;
						if (s_hit && snp_i.line == resv_la_q) begin resv_v_q <= 1'b0; held_q <= 1'b0; end
					end
					soc_pkg::SNP_DOWNGRADE, soc_pkg::SNP_RECALL: begin
						if (s_hit && sst == L_M) begin
							rsp_q.op    <= soc_pkg::RSP_SNP_DATA;
							rsp_q.dirty <= 1'b1;
							rsp_q.data  <= d_rdata[s_hw];
						end else begin
							rsp_q.op    <= soc_pkg::RSP_SNP_ACK;
						end
						if (s_hit) st_q[{s_set, s_hw}] <= (snp_i.op == soc_pkg::SNP_DOWNGRADE) ? L_S : L_I;
						if (s_hit && snp_i.line == resv_la_q && snp_i.op == soc_pkg::SNP_RECALL) begin
							resv_v_q <= 1'b0;
							held_q   <= 1'b0;
						end
					end
					default: rsp_q.op <= soc_pkg::RSP_SNP_ACK;
				endcase
			end

			// ------------------------------------------------ grants
			if (gnt_valid_i && m_q == M_WAIT) begin
				unique case (gnt_i.op)
					soc_pkg::GNT_PUT_ACK: wb_valid_q <= 1'b0;
					soc_pkg::GNT_DATA_S, soc_pkg::GNT_DATA_M: begin
						st_q[{q_set, pend_way_q}] <= (gnt_i.op == soc_pkg::GNT_DATA_S) ? L_S : L_M;
						plru_q[q_set]             <= plru_touch(plru_q[q_set], pend_way_q);
						rdata_q                   <= gnt_i.data[X * q_wi +: X];
						gnt_done_q                <= 1'b1;
					end
					soc_pkg::GNT_GRANT_M: begin
						st_q[{q_set, pend_way_q}] <= L_M;
						plru_q[q_set]             <= plru_touch(plru_q[q_set], pend_way_q);
						gnt_done_q                <= 1'b1;
					end
					default: begin                              // ATOMIC_RESP
						rdata_q    <= gnt_i.data[X * q_wi +: X];
						gnt_done_q <= 1'b1;
					end
				endcase
			end

			// the flush engine waits for the PutAck of the line it gave up
			if (gnt_valid_i && m_q == M_FWAIT && gnt_i.op == soc_pkg::GNT_PUT_ACK) wb_valid_q <= 1'b0;

			// ------------------------------------------------ store buffer
			if (sb_drain) sb_valid_q <= 1'b0;
			if (st_buf) begin
				sb_valid_q <= 1'b1;
				sb_set_q   <= q_set;
				sb_way_q   <= hw;
				sb_wi_q    <= q_wi;
				sb_strb_q  <= q_wstrb;
				sb_data_q  <= q_wdata;
			end
`ifndef SYNTHESIS
			// the state is defined only after the first reset (the simulations start from random values)
			if (reset_seen && look_store_hit && sb_valid_q) $error("l1d: a store hit found the store buffer full");
			if (reset_seen && sb_valid_q && m_q != M_LOOK) $error("l1d: the store buffer is full outside M_LOOK");
			// plan 6: a grant comes only for what this L1D waits for; out of the directory it holds no line
			if (reset_seen && gnt_valid_i && !(m_q == M_WAIT || fl_ack ||
			                                   (m_q == M_FWAIT && gnt_i.op == soc_pkg::GNT_PUT_ACK)))
				$error("l1d %0d: grant %0d in state %0d", AGENT_ID, gnt_i.op, m_q);
			if (reset_seen && m_q == M_DOWN)
				for (int k = 0; k < NL; k++)
					if (st_q[k] != L_I) $error("l1d %0d: out of the directory with line %0d valid", AGENT_ID, k);
`endif

			// ------------------------------------------------ the core's request
			if (hold_q != '0) hold_q <= hold_q - HOLD_W'(1);
			if (accept) begin
				again_q   <= 1'b0;
				far_q     <= 1'b0;
				q_rd_q    <= !core_req_we_i || core_req_amo_i;
				q_dread_q <= 1'b0;
				q_addr  <= core_req_addr_i;
				q_we    <= core_req_we_i;
				q_wstrb <= core_req_wstrb_i;
				q_wdata <= core_req_wdata_i;
				q_amo   <= core_req_amo_i;
				q_atop  <= core_req_atop_i;
			end
			unique case (m_q)
				M_IDLE: if (flush_req_i) begin
					m_q        <= M_FSCAN;
					fl_set_q   <= '0;
					fl_bank_q  <= '0;
					fl_sent_q  <= 1'b0;
					fl_abort_q <= 1'b0;
					resv_v_q   <= 1'b0;                     // the reservation ends with the power-down
					held_q     <= 1'b0;
					hold_q     <= '0;
				end else if (online_req_i) begin
					m_q        <= M_FON;
					fl_bank_q  <= '0;
					fl_sent_q  <= 1'b0;
					fl_abort_q <= 1'b0;
				end else if (accept) m_q <= soc_pkg::cacheable(core_req_addr_i) ? M_LOOK : M_IO;
				// ---- the flush engine
				M_FSCAN: if (fl_abort) begin
					m_q <= M_IDLE;                          // flush_aborted_o now
				end else if (fl_any) begin
					m_q <= M_FREAD;                         // the set is being read
				end else if (fl_last_set) begin
					m_q <= M_FOFF;
				end else begin
					fl_set_q <= fl_set_q + SET_W'(1);
				end
				M_FREAD: if (!fl_any) begin
					m_q <= M_FSCAN;                         // a snoop took the line meanwhile
				end else begin
					// the set as read: its first valid way leaves through the write-back buffer
					st_q[{fl_set_q, fl_way}] <= L_I;
					wb_valid_q  <= 1'b1;
					wb_line_q   <= {t_rdata[fl_way*TAG_W +: TAG_W], fl_set_q};
					wb_data_q   <= d_rdata[fl_way];
					wb_dirty_q  <= st_q[{fl_set_q, fl_way}] == L_M;
					req_valid_q <= 1'b1;
					req_q       <= mkreq((st_q[{fl_set_q, fl_way}] == L_M) ? soc_pkg::REQ_PUTM : soc_pkg::REQ_PUTS,
					                     {t_rdata[fl_way*TAG_W +: TAG_W], fl_set_q}, '0, '0, '1, d_rdata[fl_way]);
					if (st_q[{fl_set_q, fl_way}] == L_M) perf_q.writebacks <= perf_q.writebacks + 64'd1;
					m_q         <= M_FWAIT;
				end
				M_FWAIT: if (!wb_valid_q && !req_valid_q) m_q <= M_FSCAN;
				M_FOFF, M_FON: begin
					if (!fl_sent_q && !req_valid_q) begin
						req_valid_q <= 1'b1;
						req_q       <= mkreq((m_q == M_FOFF) ? soc_pkg::REQ_OFFLINE : soc_pkg::REQ_ONLINE,
						                     LA'(fl_bank_q), '0, '0, '0, '0);
						fl_sent_q   <= 1'b1;
					end
					if (fl_ack) begin
						fl_sent_q <= 1'b0;
						if (!fl_last_bank) fl_bank_q <= fl_bank_q + BK_W'(1);
						else if (m_q == M_FON) m_q <= M_IDLE;                 // online_done_o or flush_aborted_o now
						else begin
							fl_bank_q <= '0;
							m_q       <= fl_abort ? M_FON : M_DOWN;          // an abort after Offline: rejoin at once
						end
					end
				end
				M_DOWN: if (online_req_i) begin
					m_q       <= M_FON;
					fl_bank_q <= '0;
				end else if (flush_req_i && flush_abort_i) begin
					m_q        <= M_FON;                    // not yet accepted: rejoin and deny
					fl_bank_q  <= '0;
					fl_abort_q <= 1'b1;
				end
				M_REREAD: begin
					// the buffered word was written in the M_LOOK before, or an atomic got its line: read the set
					// again, look it up once more
					q_dread_q <= 1'b1;
					m_q       <= M_LOOK;
				end
				M_AMOW: m_q <= M_IDLE;
				M_LOOK: if (need_reread) begin
					m_q <= M_REREAD;
				end else begin
					if (!again_q) perf_q.accesses <= perf_q.accesses + 64'd1;
					gnt_done_q      <= 1'b0;
					if (sc_fail) begin
						// no reservation: answer 1 at once, send nothing
						amo_wr_q  <= 1'b0;
						amo_rsp_q <= X'(1) << (8 * q_lane);
						resv_v_q  <= 1'b0;
						hold_q    <= '0;
						m_q       <= M_AMOW;
					end else if (amo_exec) begin
						if (!again_q) perf_q.hits <= perf_q.hits + 64'd1;
						plru_q[q_set] <= plru_touch(plru_q[q_set], hw);
						amo_way_q     <= hw;
						amo_wr_q      <= !is_lr;
						amo_new_q     <= is_sc ? ((a_old & ~wordmask(q_wstrb)) | (q_wdata & wordmask(q_wstrb))) : a_new;
						amo_rsp_q     <= is_sc ? '0 : a_old;
						if (is_lr) begin
							resv_v_q  <= 1'b1;
							resv_la_q <= q_la;
							// only the first LR since the line came or since the last SC holds it: LRs spinning on a
							// taken lock cannot keep the line from the hart that frees it
							if (!held_q) begin
								hold_q <= HOLD_W'(LR_HOLD);
								held_q <= 1'b1;
							end
						end else if (is_sc) begin
							resv_v_q  <= 1'b0;
							hold_q    <= '0;
							held_q    <= 1'b0;
						end
						m_q <= M_AMOW;
					end else if (far) begin
						// an AMO to a line not held in M runs in the home; a line in S is given up first
						perf_q.misses <= perf_q.misses + 64'd1;
						far_q         <= 1'b1;
						m_q           <= M_WAIT;
						if (hit) begin
							st_q[{q_set, hw}] <= L_I;
							wb_valid_q        <= 1'b1;
							wb_line_q         <= q_la;
							wb_data_q         <= d_rdata[hw];
							wb_dirty_q        <= 1'b0;
							req_valid_q       <= 1'b1;
							req_q             <= mkreq(soc_pkg::REQ_PUTS, q_la, '0, '0, '1, d_rdata[hw]);
							nxt_valid_q       <= 1'b1;
							nxt_q             <= mkreq(soc_pkg::REQ_ATOMIC, q_la, {q_wi, q_lane}, q_atop, q_lstrb, q_ldata);
							if (q_la == resv_la_q) begin resv_v_q <= 1'b0; held_q <= 1'b0; end
						end else begin
							req_valid_q       <= 1'b1;
							req_q             <= mkreq(soc_pkg::REQ_ATOMIC, q_la, {q_wi, q_lane}, q_atop, q_lstrb, q_ldata);
						end
					end else if (look_load_hit) begin
						perf_q.hits   <= perf_q.hits + 64'd1;
						plru_q[q_set] <= plru_touch(plru_q[q_set], hw);
						m_q           <= accept ? (soc_pkg::cacheable(core_req_addr_i) ? M_LOOK : M_IO) : M_IDLE;
					end else if (look_store_hit) begin
						perf_q.hits   <= perf_q.hits + 64'd1;
						plru_q[q_set] <= plru_touch(plru_q[q_set], hw);
						m_q           <= accept ? (soc_pkg::cacheable(core_req_addr_i) ? M_LOOK : M_IO) : M_IDLE;
					end else if ((q_we || q_amo) && hit) begin
						// a store or an atomic to a line in S: upgrade
						perf_q.misses <= perf_q.misses + 64'd1;
						pend_way_q    <= hw;
						req_valid_q   <= 1'b1;
						req_q         <= mkreq(soc_pkg::REQ_GETM, q_la, '0, '0, '0, '0);
						m_q           <= M_WAIT;
					end else begin
						// a miss: the victim leaves through the write-back buffer, then the request
						perf_q.misses <= perf_q.misses + 64'd1;
						pend_way_q    <= vic;
						m_q           <= M_WAIT;
						if (vst != L_I) begin
							st_q[{q_set, vic}] <= L_I;
							wb_valid_q         <= 1'b1;
							wb_line_q          <= {t_rdata[vic*TAG_W +: TAG_W], q_set};
							wb_data_q          <= d_rdata[vic];
							wb_dirty_q         <= vst == L_M;
							req_valid_q        <= 1'b1;
							req_q              <= mkreq((vst == L_M) ? soc_pkg::REQ_PUTM : soc_pkg::REQ_PUTS,
							                            {t_rdata[vic*TAG_W +: TAG_W], q_set}, '0, '0, '1, d_rdata[vic]);
							nxt_valid_q        <= 1'b1;
							nxt_q              <= mkreq((q_we || q_amo) ? soc_pkg::REQ_GETM : soc_pkg::REQ_GETS, q_la, '0, '0, '0, '0);
							if ({t_rdata[vic*TAG_W +: TAG_W], q_set} == resv_la_q) begin resv_v_q <= 1'b0; held_q <= 1'b0; end
							if (vst == L_M) perf_q.writebacks <= perf_q.writebacks + 64'd1;
						end else begin
							req_valid_q <= 1'b1;
							req_q       <= mkreq((q_we || q_amo) ? soc_pkg::REQ_GETM : soc_pkg::REQ_GETS, q_la, '0, '0, '0, '0);
						end
					end
				end
				// an atomic looks its line up again once it is in M
				M_WAIT: if (wait_done) begin
					m_q     <= (q_amo && !far_q) ? M_REREAD : M_IDLE;
					again_q <= q_amo && !far_q;
				end
				M_IO:   if (io_req_ready_i) m_q <= M_IOW;
				M_IOW:  if (io_rsp_valid_i) m_q <= M_IDLE;
				default: m_q <= M_IDLE;
			endcase
			if (m_q >= M_FSCAN && m_q <= M_FOFF && flush_abort_i) fl_abort_q <= 1'b1;
		end
	end

endmodule
