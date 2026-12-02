// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// One bank of the shared L2 and the home node of its lines (ADR 022, docs/design/caches-power.md).
//
// Per line: valid, tag, dirty (against memory) and the directory: state I/S/M, a sharer vector of NAGENTS
// bits, the owner. The L2 is inclusive of every L1D: a victim that an agent holds is invalidated or recalled
// first (a back-invalidation). The data live in one sram, one line per entry.
//
// A transaction table of TT entries holds the lines in flight, one transaction per line; a request to a
// line in flight (or to a line being evicted) waits at the head of REQ. Each entry moves through phases:
//
//   VSNP  back-invalidating the victim of its way      WB, WBW  writing the dirty victim back to memory
//   FILL, FILLW  reading the line from memory            DIR  deciding the snoops of the request
//   SNP   sending the snoops and collecting RSP          EXEC  the data operation and the grant
//
// One controller does one action per cycle (fill, DIR, EXEC, write-back, memory read, or taking a new
// request); snoops are sent by their own small sender, RSP is always accepted (rule 2 of the design) and
// its dirty data are written to the sram at once, so the controller waits for the sram in that cycle.
// Memory: one request in flight.
//
//   GetS       M elsewhere: Downgrade the owner; grant DATA_S; sharers += requester (and the old owner)
//   GetM       M elsewhere: Recall; S: Inv the other sharers; a sharer gets GRANT_M (an upgrade), else DATA_M
//   PutS/PutM  drop the sharer / write back the owner's line; a PutM from a non-owner (it lost a race with a
//              Recall and already gave its data) is only acknowledged
//   ReadOnce   M: Downgrade the owner; READ_DATA; the reader is not recorded
//   WriteOnce  M: Recall, S: Inv all; merge by strb; line I
//   Atomic     as WriteOnce, also the requester's own copy; read-modify-write in the sram; old line back.
//              LR: as ReadOnce, sets the reservation. SC: with the reservation as WriteOnce and answers 0,
//              else nothing and answers 1 at the byte of offset
//   Offline    drops the agent's reservation and marks the agent offline (plan 6: its L1D has given up every
//              line first, so it is in no sharer vector and owns nothing); Online marks it online again.
//              Both only answer. In simulation it is an error if an offline agent is snooped or sends anything
//              but Online, or if an Offline finds the agent still in the directory.
// Reservations (LR/SC): one per agent, a line; cleared for the other agents by GetM, WriteOnce, a successful
// SC and an atomic to that line; the agent's own accesses never clear it, its SC and Offline do. With several
// banks an agent still has one reservation: when this bank sets one by an LR or ends one by an SC or Offline
// it says so on resv_drop_o (one cycle later), and every other bank drops that agent's reservation on
// resv_kill_i (an SC in the cycle the kill arrives fails).
//
// Way masks (plan 4.3): an agent allocates only in the ways of its mask (way_mask_i, from the L2 control
// block). A ReadOnce, WriteOnce or Atomic that misses with alloc = 0, or from an agent whose mask is zero,
// allocates nothing (no line of the L2 holds it, so by inclusion no L1 does and no snoop is needed): the line
// is read from memory into the entry (FILL), the answer is sent from there, and a write (WriteOnce, an AMO,
// a successful SC) is merged into it and written back (NAW); a whole-line WriteOnce is written without the
// read. The answer goes before the write; the entry holds the line until memory has the write, so every
// later request to the line sees it. A GetS or GetM from an agent with a zero mask (the control block does
// not allow it for a cache) may use every way.
module l2_bank #(
	parameter int BANK_ID = 0,
	parameter int NBANKS  = 1,
	parameter int NAGENTS = 2,
	parameter int BYTES   = 256 * 1024,
	parameter int WAYS    = 8,
	parameter int TT      = 4
) (
	input  logic                 clk_i,
	input  logic                 rst_ni,

	input  logic                 req_valid_i,
	output logic                 req_ready_o,
	input  soc_pkg::req_t                 req_i,
	output logic                 snp_valid_o,
	input  logic                 snp_ready_i,
	output soc_pkg::snp_t                 snp_o,
	input  logic                 rsp_valid_i,
	output logic                 rsp_ready_o,
	input  soc_pkg::rsp_t                 rsp_i,
	output logic                 gnt_valid_o,
	input  logic                 gnt_ready_i,
	output soc_pkg::gnt_t                 gnt_o,

	output logic                 mem_req_valid_o,
	input  logic                 mem_req_ready_i,
	output logic                 mem_req_we_o,
	output logic [soc_pkg::LA_W-1:0]      mem_req_line_o,
	output logic [soc_pkg::LINE_BITS-1:0] mem_req_data_o,
	input  logic                 mem_rsp_valid_i,
	input  logic [soc_pkg::LINE_BITS-1:0] mem_rsp_data_i,

	// the ways each agent may allocate in: agent a's mask in [a*WAYS +: WAYS]
	input  logic [NAGENTS*WAYS-1:0]       way_mask_i,
	// one reservation per agent across the banks: this bank's LR/SC/Offline of agent a (registered), and the
	// same from the other banks
	output logic [NAGENTS-1:0]            resv_drop_o,
	input  logic [NAGENTS-1:0]            resv_kill_i,

	output soc_pkg::l2_perf_t             perf_o,
	// plan 6: nothing in flight and nothing to send; with no request, response, memory answer or reservation
	// kill arriving, a clock edge would change no register (the SoC stops the bank's clock then)
	output logic                          idle_o
);

	localparam int SETS   = BYTES / (soc_pkg::LINE_BYTES * WAYS);
	localparam int SET_W  = $clog2(SETS);
	localparam int WAY_W  = $clog2(WAYS);
	localparam int NL     = SETS * WAYS;                      // lines in the bank
	localparam int IDX_W  = SET_W + WAY_W;
	localparam int BANK_B = (NBANKS > 1) ? $clog2(NBANKS) : 0;
	localparam int TAG_W  = soc_pkg::LA_W - BANK_B - SET_W;
	localparam int TW     = (TT > 1) ? $clog2(TT) : 1;
	localparam int WORD   = 64;                               // the word of an atomic (.D), whatever XLEN
	localparam int AI_W   = (NAGENTS > 1) ? $clog2(NAGENTS) : 1;   // index of an agent in the vectors

	initial begin
		if (SETS < 2 || (1 << SET_W) != SETS) $error("l2_bank: BYTES / (64 * WAYS) = %0d must be a power of two >= 2", SETS);
		if (WAYS < 2 || (1 << WAY_W) != WAYS) $error("l2_bank: WAYS (%0d) must be a power of two >= 2", WAYS);
		if (NAGENTS < 1 || NAGENTS > (1 << soc_pkg::AGENT_W)) $error("l2_bank: NAGENTS (%0d) out of range", NAGENTS);
		if (NBANKS > 1 && (1 << BANK_B) != NBANKS) $error("l2_bank: NBANKS (%0d) must be a power of two", NBANKS);
	end

	typedef enum logic [1:0] { D_I, D_S, D_M } dstate_e;
	typedef enum logic [3:0] { PH_VSNP, PH_WB, PH_WBW, PH_FILL, PH_FILLW, PH_DIR, PH_SNP, PH_EXEC, PH_NAW } phase_e;
	typedef enum logic [1:0] { C_IDLE, C_USE_EXEC, C_USE_WB } ctl_e;

	// ---------------------------------------------------------------- address split
	function automatic logic [SET_W-1:0] set_of(input logic [soc_pkg::LA_W-1:0] la);
		set_of = SET_W'(la >> BANK_B);
	endfunction
	function automatic logic [TAG_W-1:0] tag_of(input logic [soc_pkg::LA_W-1:0] la);
		tag_of = TAG_W'(la >> (BANK_B + SET_W));
	endfunction
	function automatic logic [soc_pkg::LA_W-1:0] la_of(input logic [TAG_W-1:0] tag, input logic [SET_W-1:0] set);
		la_of = (soc_pkg::LA_W'({tag, set}) << BANK_B) | soc_pkg::LA_W'(BANK_ID);
	endfunction
	/* verilator lint_off UNUSEDSIGNAL */   // agent ids are below NAGENTS: the high bits are zero
	function automatic logic [AI_W-1:0] ai(input logic [soc_pkg::AGENT_W-1:0] a);
		ai = AI_W'(a);
	endfunction
	/* verilator lint_on UNUSEDSIGNAL */
	function automatic logic [NAGENTS-1:0] onehot(input logic [soc_pkg::AGENT_W-1:0] a);
		onehot = NAGENTS'(1) << a;
	endfunction
	// the bytes of `nw` selected by strb over `old`
	function automatic logic [soc_pkg::LINE_BITS-1:0] merge(input logic [soc_pkg::LINE_BITS-1:0] old,
	                                                        input logic [soc_pkg::LINE_BITS-1:0] nw,
	                                                        input logic [soc_pkg::LINE_BYTES-1:0] strb);
		for (int b = 0; b < soc_pkg::LINE_BYTES; b++)
			merge[8*b +: 8] = strb[b] ? nw[8*b +: 8] : old[8*b +: 8];
	endfunction

	// ---------------------------------------------------------------- tags, directory, replacement
	logic [NL-1:0]           v_q;                             // line valid
	logic [NL-1:0]           d_q;                             // line differs from memory
	dstate_e                 st_q  [NL];
	logic [TAG_W-1:0]        tag_q [NL];
	logic [NAGENTS-1:0]      sh_q  [NL];
	logic [soc_pkg::AGENT_W-1:0]      own_q [NL];
	logic [WAYS-2:0]         plru_q [SETS];

	logic [NAGENTS-1:0]      resv_v_q;
	logic [NAGENTS-1:0]      off_q;                       // offline agents (plan 6)
	logic [NAGENTS-1:0]      resv_drop_q;
	logic [soc_pkg::LA_W-1:0]         resv_l_q [NAGENTS];

	// tree pseudo-LRU: node n has children 2n+1 (bit 0) and 2n+2 (bit 1); a bit points to the older half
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

	// ---------------------------------------------------------------- transaction table (one array per field)
	logic [TT-1:0]           t_valid_q;
	phase_e                  t_ph_q    [TT];
	soc_pkg::req_op_e                 t_op_q    [TT];
	logic [soc_pkg::AGENT_W-1:0]      t_src_q   [TT];
	logic [soc_pkg::TXN_W-1:0]        t_txn_q   [TT];
	logic [soc_pkg::LA_W-1:0]         t_line_q  [TT];
	logic [soc_pkg::LA_W-1:0]         t_vline_q [TT];                  // the victim being evicted from the way
	logic [soc_pkg::OFF_W-1:0]        t_off_q   [TT];
	logic [4:0]              t_atop_q  [TT];
	logic [soc_pkg::LINE_BYTES-1:0]   t_strb_q  [TT];
	logic [soc_pkg::LINE_BITS-1:0]    t_data_q  [TT];
	logic [IDX_W-1:0]        t_idx_q   [TT];                  // set and way
	logic [TT-1:0]           t_hasway_q;                      // the entry holds a way of the bank
	logic [TT-1:0]           t_scok_q;
	logic [TT-1:0]           t_na_q;                          // no allocation: the line lives in the entry
	logic [TT-1:0]           t_owe_q;                         // NAW: the answer is still to be sent
	soc_pkg::snp_op_e                 t_snp_q   [TT];
	logic [NAGENTS-1:0]      t_send_q  [TT];
	logic [NAGENTS-1:0]      t_wait_q  [TT];

	// ---------------------------------------------------------------- registers of the outputs
	logic                    snp_valid_q, gnt_valid_q, mem_valid_q, mem_busy_q, fill_pend_q;
	soc_pkg::snp_t                    snp_q;
	soc_pkg::gnt_t                    gnt_q;
	logic                    mem_we_q;
	logic [soc_pkg::LA_W-1:0]         mem_line_q;
	logic [soc_pkg::LINE_BITS-1:0]    mem_data_q, fill_q;
	logic [TW-1:0]           mem_e_q;
	logic [TW-1:0]           mptr_q;                          // the entry first in line for the memory
	ctl_e                    ctl_q;
	logic [TW-1:0]           ctl_e_q;
	soc_pkg::l2_perf_t                perf_q;

	assign snp_valid_o     = snp_valid_q;
	assign snp_o           = snp_q;
	assign gnt_valid_o     = gnt_valid_q;
	assign gnt_o           = gnt_q;
	assign mem_req_valid_o = mem_valid_q;
	assign mem_req_we_o    = mem_we_q;
	assign mem_req_line_o  = mem_line_q;
	assign mem_req_data_o  = mem_data_q;
	assign perf_o          = perf_q;
	assign rsp_ready_o     = 1'b1;
	assign resv_drop_o     = resv_drop_q;
	// Everything else in flight belongs to a valid entry: a snoop to send (the entry waits for its responses), a
	// memory request or answer (an entry in WBW or FILLW; a NAW entry ends with the memory's answer), a fill (an
	// entry in FILLW), the controller's second cycle (USE_WB: an entry in WB; USE_EXEC ends its entry in the same
	// edge); resv_drop_q is raised only with a grant. The checks below hold this in every simulation
	assign idle_o          = t_valid_q == '0 && !gnt_valid_q;

	logic gnt_free, snp_free;
	assign gnt_free = ~gnt_valid_q | gnt_ready_i;
	assign snp_free = ~snp_valid_q | snp_ready_i;

	// ---------------------------------------------------------------- RSP: the entry it answers
	logic          rsp_hit, rsp_wr;
	logic [TW-1:0] rsp_e;
	always_comb begin
		rsp_hit = 1'b0;
		rsp_e   = '0;
		for (int i = TT - 1; i >= 0; i--)
			if (t_valid_q[i] && t_wait_q[i][ai(rsp_i.src)] &&
			    (((t_ph_q[i] == PH_VSNP) ? t_vline_q[i] : t_line_q[i]) == rsp_i.line)) begin
				rsp_hit = 1'b1;
				rsp_e   = TW'(i);
			end
	end
	assign rsp_wr = rsp_valid_i & rsp_hit & (rsp_i.op == soc_pkg::RSP_SNP_DATA) & rsp_i.dirty;

	// ---------------------------------------------------------------- the request at the head of REQ
	logic [SET_W-1:0]  r_set;
	logic [TAG_W-1:0]  r_tag;
	logic [WAYS-1:0]   r_hitv, r_busyw;
	logic              r_hit, r_lbusy, r_line_op, r_free, r_vic_ok, r_na, r_scok;
	logic [WAYS-1:0]   r_mask, r_out;
	logic [WAY_W-1:0]  r_hitway, r_vic;
	logic [TW-1:0]     r_slot;
	logic [IDX_W-1:0]  r_vidx;

	assign r_set     = set_of(req_i.line);
	assign r_tag     = tag_of(req_i.line);
	assign r_line_op = ~((req_i.op == soc_pkg::REQ_OFFLINE || req_i.op == soc_pkg::REQ_ONLINE));
	assign r_mask    = way_mask_i[ai(req_i.src)*WAYS +: WAYS];
	// a miss of an I/O request without allocation; ways outside the requester's mask are never victims
	assign r_na  = (req_i.op == soc_pkg::REQ_READ_ONCE || req_i.op == soc_pkg::REQ_WRITE_ONCE ||
	                req_i.op == soc_pkg::REQ_ATOMIC) && !r_hit && (!req_i.alloc || r_mask == '0);
	assign r_out = (r_mask == '0) ? '0 : ~r_mask;
	assign r_scok = resv_v_q[ai(req_i.src)] && resv_l_q[ai(req_i.src)] == req_i.line;

	always_comb begin
		r_hitv   = '0;
		r_busyw  = '0;
		r_hit    = 1'b0;
		r_hitway = '0;
		for (int w = 0; w < WAYS; w++) begin
			r_hitv[w] = v_q[{r_set, WAY_W'(w)}] && tag_q[{r_set, WAY_W'(w)}] == r_tag;
			for (int i = 0; i < TT; i++)
				if (t_valid_q[i] && t_hasway_q[i] && t_idx_q[i] == {r_set, WAY_W'(w)}) r_busyw[w] = 1'b1;
		end
		for (int w = WAYS - 1; w >= 0; w--)
			if (r_hitv[w]) begin
				r_hit    = 1'b1;
				r_hitway = WAY_W'(w);
			end
		r_lbusy = 1'b0;
		for (int i = 0; i < TT; i++)
			if (t_valid_q[i] && r_line_op &&
			    (t_line_q[i] == req_i.line ||
			     (!t_na_q[i] && (t_ph_q[i] == PH_VSNP || t_ph_q[i] == PH_WB || t_ph_q[i] == PH_WBW) &&
			      t_vline_q[i] == req_i.line)))
				r_lbusy = 1'b1;
		r_free = 1'b0;
		r_slot = '0;
		for (int i = TT - 1; i >= 0; i--)
			if (!t_valid_q[i]) begin
				r_free = 1'b1;
				r_slot = TW'(i);
			end
		// victim, among the requester's ways: an invalid way, else the pseudo-LRU way, else any way without a
		// transaction
		r_vic    = plru_victim(plru_q[r_set]);
		r_vic_ok = ~r_busyw[r_vic] & ~r_out[r_vic];
		for (int w = WAYS - 1; w >= 0; w--)
			if (!r_busyw[w] && !r_out[w] && !r_vic_ok) begin
				r_vic    = WAY_W'(w);
				r_vic_ok = 1'b1;
			end
		for (int w = WAYS - 1; w >= 0; w--)
			if (!r_busyw[w] && !r_out[w] && !v_q[{r_set, WAY_W'(w)}]) begin
				r_vic    = WAY_W'(w);
				r_vic_ok = 1'b1;
			end
	end
	assign r_vidx = {r_set, r_vic};

	// ---------------------------------------------------------------- controller: which action this cycle
	// an SC succeeds only if its agent still holds the reservation when the SC takes effect: an agent with
	// several requests in flight (an I/O port) may have moved it to another line by an LR since DIR
	logic [TT-1:0] sc_now;
	always_comb
		for (int i = 0; i < TT; i++)
			sc_now[i] = t_scok_q[i] && resv_v_q[ai(t_src_q[i])] && resv_l_q[ai(t_src_q[i])] == t_line_q[i] &&
			            !resv_kill_i[ai(t_src_q[i])];

	logic          need_rd [TT];                              // EXEC of this entry reads the line first
	logic          need_wr [TT];                              // EXEC of this entry writes the sram at once
	always_comb begin
		for (int i = 0; i < TT; i++) begin
			need_rd[i] = 1'b0;
			need_wr[i] = 1'b0;
			unique case (t_op_q[i])
				soc_pkg::REQ_GETS, soc_pkg::REQ_READ_ONCE: need_rd[i] = 1'b1;
				soc_pkg::REQ_GETM:       need_rd[i] = ~(st_q[t_idx_q[i]] == D_S && sh_q[t_idx_q[i]][ai(t_src_q[i])]);
				soc_pkg::REQ_ATOMIC:     begin
					need_rd[i] = t_atop_q[i] != riscv_pkg::AMO_SC;
					need_wr[i] = t_atop_q[i] == riscv_pkg::AMO_SC && sc_now[i];
				end
				soc_pkg::REQ_WRITE_ONCE: need_wr[i] = 1'b1;
				soc_pkg::REQ_PUTM:       need_wr[i] = t_hasway_q[i] && st_q[t_idx_q[i]] == D_M && own_q[t_idx_q[i]] == t_src_q[i];
				default: begin end
			endcase
		end
	end

	typedef enum logic [2:0] { A_NONE, A_FILL, A_DIR, A_EXEC, A_WB, A_MEMRD, A_ACCEPT, A_NAWR } act_e;
	act_e          act;
	logic [TW-1:0] act_e_i;
	logic          sram_free;
	assign sram_free = ~rsp_wr;

	int            mi;                                        // an entry index in the round robin below
	always_comb begin
		act     = A_NONE;
		act_e_i = '0;
		mi      = 0;
		if (ctl_q == C_IDLE) begin
			// a fill without allocation answers from fill_q instead of writing the sram
			if (fill_pend_q && (t_na_q[mem_e_q] ? gnt_free : sram_free)) begin
				act     = A_FILL;
				act_e_i = mem_e_q;
			end else begin
				for (int i = TT - 1; i >= 0; i--)
					if (t_valid_q[i] && t_ph_q[i] == PH_DIR) begin act = A_DIR; act_e_i = TW'(i); end
				if (act == A_NONE)
					for (int i = TT - 1; i >= 0; i--)
						if (t_valid_q[i] && t_ph_q[i] == PH_EXEC && gnt_free && (sram_free || (!need_rd[i] && !need_wr[i]))) begin
							act = A_EXEC; act_e_i = TW'(i);
						end
				// the memory is free only when its last answer has also been written (fill_pend_q): mem_e_q
				// still names that entry until then
				// the memory: a victim's write-back, a write without allocation or a fill, round robin over the
				// entries from mptr_q (a fixed order let a busy low entry starve a high one: measured 1264 cycles)
				if (act == A_NONE && !mem_busy_q && !fill_pend_q)
					for (int k = TT - 1; k >= 0; k--) begin
						mi = int'(mptr_q) + k;
						if (mi >= TT) mi = mi - TT;
						if (t_valid_q[mi] && t_ph_q[mi] == PH_WB && sram_free) begin
							act = A_WB; act_e_i = TW'(mi);
						end else if (t_valid_q[mi] && t_ph_q[mi] == PH_NAW && (!t_owe_q[mi] || gnt_free)) begin
							act = A_NAWR; act_e_i = TW'(mi);
						end else if (t_valid_q[mi] && t_ph_q[mi] == PH_FILL) begin
							act = A_MEMRD; act_e_i = TW'(mi);
						end
					end
				if (act == A_NONE && req_valid_i && r_free && !r_lbusy &&
				    (!r_line_op || r_hit || (req_i.op == soc_pkg::REQ_PUTS || req_i.op == soc_pkg::REQ_PUTM) || r_vic_ok || r_na))
					act = A_ACCEPT;
			end
		end
	end
	assign req_ready_o = (act == A_ACCEPT);

	// ---------------------------------------------------------------- the directory decision (A_DIR)
	logic [IDX_W-1:0]   dx;
	logic [soc_pkg::AGENT_W-1:0] dsrc;
	logic [NAGENTS-1:0] d_send;
	soc_pkg::snp_op_e            d_snp;
	logic               d_scok;
	always_comb begin
		dx     = t_idx_q[act_e_i];
		dsrc   = t_src_q[act_e_i];
		d_send = '0;
		d_snp  = soc_pkg::SNP_INV;
		d_scok = resv_v_q[ai(dsrc)] && resv_l_q[ai(dsrc)] == t_line_q[act_e_i];
		unique case (t_op_q[act_e_i])
			soc_pkg::REQ_GETS, soc_pkg::REQ_READ_ONCE: if (st_q[dx] == D_M && own_q[dx] != dsrc) begin
				d_send = onehot(own_q[dx]); d_snp = soc_pkg::SNP_DOWNGRADE;
			end
			soc_pkg::REQ_GETM: if (st_q[dx] == D_M && own_q[dx] != dsrc) begin
				d_send = onehot(own_q[dx]); d_snp = soc_pkg::SNP_RECALL;
			end else if (st_q[dx] == D_S) begin
				d_send = sh_q[dx] & ~onehot(dsrc); d_snp = soc_pkg::SNP_INV;
			end
			soc_pkg::REQ_WRITE_ONCE, soc_pkg::REQ_ATOMIC: begin
				if (t_op_q[act_e_i] == soc_pkg::REQ_ATOMIC && t_atop_q[act_e_i] == riscv_pkg::AMO_LR) begin
					if (st_q[dx] == D_M) begin d_send = onehot(own_q[dx]); d_snp = soc_pkg::SNP_DOWNGRADE; end
				end else if (t_op_q[act_e_i] == soc_pkg::REQ_ATOMIC && t_atop_q[act_e_i] == riscv_pkg::AMO_SC && !d_scok) begin
					d_send = '0;
				end else if (st_q[dx] == D_M) begin
					d_send = onehot(own_q[dx]); d_snp = soc_pkg::SNP_RECALL;
				end else if (st_q[dx] == D_S) begin
					d_send = sh_q[dx]; d_snp = soc_pkg::SNP_INV;
				end
			end
			default: begin end
		endcase
	end

	// ---------------------------------------------------------------- the data sram
	logic                  s_en, s_we;
	logic [soc_pkg::LINE_BYTES-1:0] s_be;
	logic [IDX_W-1:0]      s_addr;
	logic [soc_pkg::LINE_BITS-1:0]  s_wdata, s_rdata;

	sram #(.DEPTH(NL), .WIDTH(soc_pkg::LINE_BITS), .BE(soc_pkg::LINE_BYTES)) u_data (
		.clk_i, .en_i(s_en), .we_i(s_we), .be_i(s_be), .addr_i(s_addr), .wdata_i(s_wdata), .rdata_o(s_rdata)
	);

	// the atomic of the entry in C_USE_EXEC on the line just read
	logic [TW-1:0]         ue;
	logic [soc_pkg::LINE_BITS-1:0] a_line;                   // the line the atomic reads
	logic [2:0]            a_wi;
	logic [2:0]            a_lane;
	logic                  a_w;
	logic [WORD-1:0]       a_old, a_opd, a_a, a_b, a_sa, a_sb, a_r;
	// the second cycle of an EXEC that read the sram, or a fill without allocation (only in C_IDLE)
	assign ue     = (ctl_q == C_USE_EXEC) ? ctl_e_q : mem_e_q;
	assign a_line = (ctl_q == C_USE_EXEC) ? s_rdata : fill_q;
	assign a_wi   = t_off_q[ue][5:3];
	assign a_lane = t_off_q[ue][2:0];
	assign a_w    = (riscv_pkg::XLEN == 32) || a_lane[2] || !t_strb_q[ue][{a_wi, 3'd4}];
	always_comb begin
		a_old = a_line[a_wi * WORD +: WORD];
		a_opd = t_data_q[ue][a_wi * WORD +: WORD];
		a_a   = a_old >> (8 * a_lane);
		a_b   = a_opd >> (8 * a_lane);
		if (a_w) begin
			a_sa = WORD'($signed(a_a[31:0]));
			a_sb = WORD'($signed(a_b[31:0]));
			a_a  = WORD'(a_a[31:0]);
			a_b  = WORD'(a_b[31:0]);
		end else begin
			a_sa = a_a;
			a_sb = a_b;
		end
		unique case (t_atop_q[ue])
			riscv_pkg::AMO_SWAP: a_r = a_b;
			riscv_pkg::AMO_XOR:  a_r = a_a ^ a_b;
			riscv_pkg::AMO_OR:   a_r = a_a | a_b;
			riscv_pkg::AMO_AND:  a_r = a_a & a_b;
			riscv_pkg::AMO_MIN:  a_r = ($signed(a_sa) < $signed(a_sb)) ? a_a : a_b;
			riscv_pkg::AMO_MAX:  a_r = ($signed(a_sa) > $signed(a_sb)) ? a_a : a_b;
			riscv_pkg::AMO_MINU: a_r = (a_a < a_b) ? a_a : a_b;
			riscv_pkg::AMO_MAXU: a_r = (a_a > a_b) ? a_a : a_b;
			default:             a_r = a_a + a_b;
		endcase
	end
	logic [soc_pkg::LINE_BITS-1:0] a_wline;                  // the result at its word, for a merge
	always_comb begin
		a_wline = '0;
		a_wline[a_wi * WORD +: WORD] = a_r << (8 * a_lane);
	end
	logic is_amo_use;
	assign is_amo_use = t_op_q[ue] == soc_pkg::REQ_ATOMIC && t_atop_q[ue] != riscv_pkg::AMO_LR;

	always_comb begin
		s_en    = 1'b0;
		s_we    = 1'b0;
		s_be    = '1;
		s_addr  = t_idx_q[act_e_i];
		s_wdata = t_data_q[act_e_i];
		if (rsp_wr) begin
			s_en    = 1'b1;
			s_we    = 1'b1;
			s_addr  = t_idx_q[rsp_e];
			s_wdata = rsp_i.data;
		end else if (ctl_q == C_USE_EXEC && is_amo_use) begin
			s_en    = 1'b1;
			s_we    = 1'b1;
			s_be    = t_strb_q[ue];
			s_addr  = t_idx_q[ue];
			s_wdata = a_wline;
		end else begin
			unique case (act)
				A_FILL: begin s_en = ~t_na_q[act_e_i]; s_we = 1'b1; s_wdata = fill_q; end
				A_WB:   s_en = 1'b1;
				A_EXEC: begin
					s_en = need_rd[act_e_i] | need_wr[act_e_i];
					s_we = need_wr[act_e_i];
					s_be = (t_op_q[act_e_i] == soc_pkg::REQ_PUTM) ? '1 : t_strb_q[act_e_i];
				end
				default: begin end
			endcase
		end
	end

	// ---------------------------------------------------------------- state
	always_ff @(posedge clk_i) begin : state
		logic [NAGENTS-1:0] clr_resv;                         // reservations cleared by this cycle's write
		clr_resv = '0;
		if (!rst_ni) begin
			v_q         <= '0;
			d_q         <= '0;
			for (int k = 0; k < NL; k++) st_q[k] <= D_I;
			for (int s = 0; s < SETS; s++) plru_q[s] <= '0;
			resv_v_q    <= '0;
			resv_drop_q <= '0;
			off_q       <= '0;
			t_valid_q   <= '0;
			snp_valid_q <= 1'b0;
			gnt_valid_q <= 1'b0;
			mem_valid_q <= 1'b0;
			mem_busy_q  <= 1'b0;
			fill_pend_q <= 1'b0;
			mptr_q      <= '0;
			ctl_q       <= C_IDLE;
			perf_q      <= '0;
		end else begin
			if (gnt_valid_q && gnt_ready_i) gnt_valid_q <= 1'b0;
			if (snp_valid_q && snp_ready_i) snp_valid_q <= 1'b0;
			// another bank's LR, SC or Offline of an agent ended its reservation here; an LR of this bank in this
			// cycle comes later and sets it again (below)
			resv_v_q    <= resv_v_q & ~resv_kill_i;
			resv_drop_q <= '0;

			// RSP: the agent has answered; dirty data are in the sram this cycle
			if (rsp_valid_i && rsp_hit) begin
				t_wait_q[rsp_e][ai(rsp_i.src)] <= 1'b0;
				if (rsp_wr) d_q[t_idx_q[rsp_e]] <= 1'b1;
			end

			// snoop sender: the first entry with a snoop to send, its lowest agent
			if (snp_free) begin : sender
				logic found;
				found = 1'b0;
				for (int i = 0; i < TT; i++)
					for (int a = 0; a < NAGENTS; a++)
						if (!found && t_valid_q[i] && (t_ph_q[i] == PH_VSNP || t_ph_q[i] == PH_SNP) && t_send_q[i][a]) begin
							found              = 1'b1;
							snp_valid_q        <= 1'b1;
							snp_q.op           <= t_snp_q[i];
							snp_q.dst          <= soc_pkg::AGENT_W'(a);
							snp_q.line         <= (t_ph_q[i] == PH_VSNP) ? t_vline_q[i] : t_line_q[i];
							t_send_q[i][a]     <= 1'b0;
						end
			end

			// entries whose snoops are all answered move on
			for (int i = 0; i < TT; i++)
				if (t_valid_q[i] && t_send_q[i] == '0 && t_wait_q[i] == '0) begin
					if (t_ph_q[i] == PH_SNP) t_ph_q[i] <= PH_EXEC;
					if (t_ph_q[i] == PH_VSNP) t_ph_q[i] <= d_q[t_idx_q[i]] ? PH_WB : PH_FILL;
				end

			// memory
			if (mem_valid_q && mem_req_ready_i) mem_valid_q <= 1'b0;
			if (mem_rsp_valid_i && mem_busy_q) begin
				mem_busy_q <= 1'b0;
				if (t_ph_q[mem_e_q] == PH_WBW && t_na_q[mem_e_q]) t_valid_q[mem_e_q] <= 1'b0;   // NAW done
				else if (t_ph_q[mem_e_q] == PH_WBW) t_ph_q[mem_e_q] <= PH_FILL;
				else begin
					fill_q      <= mem_rsp_data_i;
					fill_pend_q <= 1'b1;
				end
			end

			if (act == A_WB || act == A_NAWR || act == A_MEMRD)
				mptr_q <= (int'(act_e_i) == TT - 1) ? '0 : act_e_i + TW'(1);

			unique case (act)
				A_FILL: if (t_na_q[act_e_i]) begin : fill_na
					// no allocation: answer from the line read; a write is merged into it and goes to NAW
					logic [soc_pkg::AGENT_W-1:0] src;
					src = t_src_q[act_e_i];
					fill_pend_q  <= 1'b0;
					gnt_valid_q  <= 1'b1;
					gnt_q.dst    <= src;
					gnt_q.txn    <= t_txn_q[act_e_i];
					gnt_q.err    <= 1'b0;
					gnt_q.data   <= fill_q;
					t_ph_q[act_e_i] <= PH_NAW;
					t_owe_q[act_e_i] <= 1'b0;
					unique case (t_op_q[act_e_i])
						soc_pkg::REQ_READ_ONCE: begin
							gnt_q.op <= soc_pkg::GNT_READ_DATA;
							t_valid_q[act_e_i] <= 1'b0;
						end
						soc_pkg::REQ_WRITE_ONCE: begin
							gnt_q.op <= soc_pkg::GNT_WRITE_ACK;
							t_data_q[act_e_i] <= merge(fill_q, t_data_q[act_e_i], t_strb_q[act_e_i]);
							clr_resv = ~onehot(src);
						end
						default: begin                                    // REQ_ATOMIC
							gnt_q.op <= soc_pkg::GNT_ATOMIC_RESP;
							perf_q.atomics <= perf_q.atomics + 64'd1;
							resv_drop_q[ai(src)] <= t_atop_q[act_e_i] == riscv_pkg::AMO_LR ||
							                        t_atop_q[act_e_i] == riscv_pkg::AMO_SC;
							if (t_atop_q[act_e_i] == riscv_pkg::AMO_LR) begin
								resv_v_q[ai(src)] <= 1'b1;
								resv_l_q[ai(src)] <= t_line_q[act_e_i];
								t_valid_q[act_e_i] <= 1'b0;
							end else if (t_atop_q[act_e_i] == riscv_pkg::AMO_SC) begin
								resv_v_q[ai(src)] <= 1'b0;
								if (sc_now[act_e_i]) begin
									gnt_q.data <= '0;
									t_data_q[act_e_i] <= merge(fill_q, t_data_q[act_e_i], t_strb_q[act_e_i]);
									clr_resv = ~onehot(src);
								end else begin                            // lost since it was taken: no write
									gnt_q.data <= soc_pkg::LINE_BITS'(1) << (8 * t_off_q[act_e_i]);
									t_valid_q[act_e_i] <= 1'b0;
								end
							end else begin
								t_data_q[act_e_i] <= merge(fill_q, a_wline, t_strb_q[act_e_i]);
								clr_resv = ~onehot(src);
							end
						end
					endcase
				end else begin
					v_q[t_idx_q[act_e_i]]   <= 1'b1;
					d_q[t_idx_q[act_e_i]]   <= 1'b0;
					st_q[t_idx_q[act_e_i]]  <= D_I;
					tag_q[t_idx_q[act_e_i]] <= tag_of(t_line_q[act_e_i]);
					sh_q[t_idx_q[act_e_i]]  <= '0;
					own_q[t_idx_q[act_e_i]] <= '0;
					t_ph_q[act_e_i]         <= PH_DIR;
					fill_pend_q             <= 1'b0;
				end
				A_DIR: begin
					t_send_q[act_e_i] <= d_send;
					t_wait_q[act_e_i] <= d_send;
					t_snp_q[act_e_i]  <= d_snp;
					t_scok_q[act_e_i] <= d_scok;
					t_ph_q[act_e_i]   <= (d_send != '0) ? PH_SNP : PH_EXEC;
					if (d_snp == soc_pkg::SNP_RECALL)    perf_q.recalls <= perf_q.recalls + 64'(d_send != '0);
					else if (d_snp == soc_pkg::SNP_INV)  perf_q.invs    <= perf_q.invs + 64'($countones(d_send));
				end
				A_WB: begin
					ctl_q   <= C_USE_WB;
					ctl_e_q <= act_e_i;
				end
				A_MEMRD: begin
					mem_valid_q     <= 1'b1;
					mem_busy_q      <= 1'b1;
					mem_we_q        <= 1'b0;
					mem_line_q      <= t_line_q[act_e_i];
					mem_e_q         <= act_e_i;
					t_ph_q[act_e_i] <= PH_FILLW;
					perf_q.mem_reads <= perf_q.mem_reads + 64'd1;
				end
				A_EXEC: begin : exec
					logic [IDX_W-1:0]   x;
					logic [soc_pkg::AGENT_W-1:0] src;
					x   = t_idx_q[act_e_i];
					src = t_src_q[act_e_i];
					if (need_rd[act_e_i]) begin
						ctl_q   <= C_USE_EXEC;
						ctl_e_q <= act_e_i;
					end else begin
						gnt_valid_q <= 1'b1;
						gnt_q.dst   <= src;
						gnt_q.txn   <= t_txn_q[act_e_i];
						gnt_q.err   <= 1'b0;
						gnt_q.data  <= '0;
						t_valid_q[act_e_i] <= 1'b0;
						unique case (t_op_q[act_e_i])
							soc_pkg::REQ_GETM: begin                       // an upgrade: the requester is a sharer
								gnt_q.op   <= soc_pkg::GNT_GRANT_M;
								st_q[x]    <= D_M;
								own_q[x]   <= src;
								sh_q[x]    <= '0;
								clr_resv   = ~onehot(src);
								perf_q.upgrades <= perf_q.upgrades + 64'd1;
								plru_q[x[IDX_W-1:WAY_W]] <= plru_touch(plru_q[x[IDX_W-1:WAY_W]], x[WAY_W-1:0]);
							end
							soc_pkg::REQ_PUTS: begin
								gnt_q.op <= soc_pkg::GNT_PUT_ACK;
								if (t_hasway_q[act_e_i]) begin
									sh_q[x] <= sh_q[x] & ~onehot(src);
									if (st_q[x] == D_S && (sh_q[x] & ~onehot(src)) == '0) st_q[x] <= D_I;
								end
							end
							soc_pkg::REQ_PUTM: begin
								gnt_q.op <= soc_pkg::GNT_PUT_ACK;
								if (need_wr[act_e_i]) begin
									st_q[x] <= D_I;
									d_q[x]  <= 1'b1;
								end else if (t_hasway_q[act_e_i]) begin
									sh_q[x] <= sh_q[x] & ~onehot(src);
									if (st_q[x] == D_S && (sh_q[x] & ~onehot(src)) == '0) st_q[x] <= D_I;
								end
							end
							soc_pkg::REQ_WRITE_ONCE: begin
								gnt_q.op <= soc_pkg::GNT_WRITE_ACK;
								st_q[x]  <= D_I;
								sh_q[x]  <= '0;
								d_q[x]   <= 1'b1;
								clr_resv = ~onehot(src);
							end
							soc_pkg::REQ_ATOMIC: begin                     // SC (the only atomic without a read)
								gnt_q.op   <= soc_pkg::GNT_ATOMIC_RESP;
								gnt_q.data <= sc_now[act_e_i] ? '0 : soc_pkg::LINE_BITS'(1) << (8 * t_off_q[act_e_i]);
								resv_v_q[ai(src)] <= 1'b0;
								resv_drop_q[ai(src)] <= 1'b1;
								perf_q.atomics <= perf_q.atomics + 64'd1;
								// the snoops of DIR (sent when the reservation was held) took every copy, also when
								// the SC fails now (its reservation was lost since): the directory says so
								if (t_scok_q[act_e_i] && t_hasway_q[act_e_i]) begin
									st_q[x]  <= D_I;
									sh_q[x]  <= '0;
								end
								if (sc_now[act_e_i]) begin
									d_q[x]   <= 1'b1;
									clr_resv = ~onehot(src);
								end
							end
							soc_pkg::REQ_OFFLINE: begin
								gnt_q.op      <= soc_pkg::GNT_OFFLINE_ACK;
								resv_v_q[ai(src)] <= 1'b0;
								resv_drop_q[ai(src)] <= 1'b1;
								off_q[ai(src)] <= 1'b1;
							end
							default: begin                                 // REQ_ONLINE
								gnt_q.op       <= soc_pkg::GNT_ONLINE_ACK;
								off_q[ai(src)] <= 1'b0;
							end
						endcase
					end
				end
				A_NAWR: begin
					// the merged line (or a whole-line WriteOnce) to memory; the entry ends with its answer
					mem_valid_q     <= 1'b1;
					mem_busy_q      <= 1'b1;
					mem_we_q        <= 1'b1;
					mem_line_q      <= t_line_q[act_e_i];
					mem_data_q      <= t_data_q[act_e_i];
					mem_e_q         <= act_e_i;
					t_ph_q[act_e_i] <= PH_WBW;
					perf_q.mem_writes <= perf_q.mem_writes + 64'd1;
					if (t_owe_q[act_e_i]) begin
						gnt_valid_q <= 1'b1;
						gnt_q.op    <= soc_pkg::GNT_WRITE_ACK;
						gnt_q.dst   <= t_src_q[act_e_i];
						gnt_q.txn   <= t_txn_q[act_e_i];
						gnt_q.err   <= 1'b0;
						gnt_q.data  <= '0;
						t_owe_q[act_e_i] <= 1'b0;
						clr_resv = ~onehot(t_src_q[act_e_i]);
					end
				end
				A_ACCEPT: begin
					t_valid_q[r_slot]  <= 1'b1;
					t_op_q[r_slot]     <= req_i.op;
					t_src_q[r_slot]    <= req_i.src;
					t_txn_q[r_slot]    <= req_i.txn;
					t_line_q[r_slot]   <= req_i.line;
					t_off_q[r_slot]    <= req_i.offset;
					t_atop_q[r_slot]   <= req_i.atop;
					t_strb_q[r_slot]   <= req_i.strb;
					t_data_q[r_slot]   <= req_i.data;
					t_send_q[r_slot]   <= '0;
					t_wait_q[r_slot]   <= '0;
					t_scok_q[r_slot]   <= 1'b0;
					t_na_q[r_slot]     <= r_na;
					t_owe_q[r_slot]    <= 1'b0;
					t_hasway_q[r_slot] <= r_line_op & ~r_na & (r_hit | ~((req_i.op == soc_pkg::REQ_PUTS || req_i.op == soc_pkg::REQ_PUTM)));
					t_idx_q[r_slot]    <= r_hit ? {r_set, r_hitway} : r_vidx;
					t_vline_q[r_slot]  <= la_of(tag_q[r_vidx], r_set);
					if (!r_line_op || (req_i.op == soc_pkg::REQ_PUTS || req_i.op == soc_pkg::REQ_PUTM)) begin
						t_ph_q[r_slot] <= PH_EXEC;
					end else if (r_hit) begin
						t_ph_q[r_slot] <= PH_DIR;
						perf_q.hits    <= perf_q.hits + 64'd1;
					end else if (r_na) begin
						// no allocation: a whole-line WriteOnce is written at once, an SC without its
						// reservation fails in EXEC, everything else reads the line first
						perf_q.misses <= perf_q.misses + 64'd1;
						t_scok_q[r_slot] <= r_scok;
						if (req_i.op == soc_pkg::REQ_WRITE_ONCE && req_i.strb == '1) begin
							t_ph_q[r_slot]  <= PH_NAW;
							t_owe_q[r_slot] <= 1'b1;
						end else if (req_i.op == soc_pkg::REQ_ATOMIC && req_i.atop == riscv_pkg::AMO_SC && !r_scok)
							t_ph_q[r_slot] <= PH_EXEC;
						else
							t_ph_q[r_slot] <= PH_FILL;
					end else begin
						perf_q.misses <= perf_q.misses + 64'd1;
						// the victim leaves now: no request can hit it, a request to it waits (r_lbusy)
						v_q[r_vidx] <= 1'b0;
						if (v_q[r_vidx] && st_q[r_vidx] == D_M) begin
							t_send_q[r_slot] <= onehot(own_q[r_vidx]);
							t_wait_q[r_slot] <= onehot(own_q[r_vidx]);
							t_snp_q[r_slot]  <= soc_pkg::SNP_RECALL;
							t_ph_q[r_slot]   <= PH_VSNP;
							perf_q.back_invs <= perf_q.back_invs + 64'd1;
						end else if (v_q[r_vidx] && st_q[r_vidx] == D_S && sh_q[r_vidx] != '0) begin
							t_send_q[r_slot] <= sh_q[r_vidx];
							t_wait_q[r_slot] <= sh_q[r_vidx];
							t_snp_q[r_slot]  <= soc_pkg::SNP_INV;
							t_ph_q[r_slot]   <= PH_VSNP;
							perf_q.back_invs <= perf_q.back_invs + 64'd1;
						end else if (v_q[r_vidx] && d_q[r_vidx]) begin
							t_ph_q[r_slot] <= PH_WB;
						end else begin
							t_ph_q[r_slot] <= PH_FILL;
						end
					end
				end
				default: begin end
			endcase

			// the second cycle of an action that read the sram
			if (ctl_q == C_USE_WB) begin
				mem_valid_q       <= 1'b1;
				mem_busy_q        <= 1'b1;
				mem_we_q          <= 1'b1;
				mem_line_q        <= t_vline_q[ctl_e_q];
				mem_data_q        <= s_rdata;
				mem_e_q           <= ctl_e_q;
				d_q[t_idx_q[ctl_e_q]] <= 1'b0;
				t_ph_q[ctl_e_q]   <= PH_WBW;
				ctl_q             <= C_IDLE;
				perf_q.mem_writes <= perf_q.mem_writes + 64'd1;
			end
			if (ctl_q == C_USE_EXEC && gnt_free && !(is_amo_use && rsp_wr)) begin : use_exec
				logic [IDX_W-1:0]   x;
				logic [soc_pkg::AGENT_W-1:0] src;
				x   = t_idx_q[ue];
				src = t_src_q[ue];
				ctl_q          <= C_IDLE;
				t_valid_q[ue]  <= 1'b0;
				gnt_valid_q    <= 1'b1;
				gnt_q.dst      <= src;
				gnt_q.txn      <= t_txn_q[ue];
				gnt_q.err      <= 1'b0;
				gnt_q.data     <= s_rdata;
				plru_q[x[IDX_W-1:WAY_W]] <= plru_touch(plru_q[x[IDX_W-1:WAY_W]], x[WAY_W-1:0]);
				unique case (t_op_q[ue])
					soc_pkg::REQ_GETS: begin
						gnt_q.op <= soc_pkg::GNT_DATA_S;
						sh_q[x]  <= ((st_q[x] == D_M) ? onehot(own_q[x]) : sh_q[x]) | onehot(src);
						st_q[x]  <= D_S;
					end
					soc_pkg::REQ_GETM: begin
						gnt_q.op <= soc_pkg::GNT_DATA_M;
						st_q[x]  <= D_M;
						own_q[x] <= src;
						sh_q[x]  <= '0;
						clr_resv = ~onehot(src);
					end
					soc_pkg::REQ_READ_ONCE: begin
						gnt_q.op <= soc_pkg::GNT_READ_DATA;
						if (st_q[x] == D_M) begin
							st_q[x] <= D_S;
							sh_q[x] <= onehot(own_q[x]);
						end
					end
					default: begin                                // REQ_ATOMIC: LR or an AMO
						gnt_q.op <= soc_pkg::GNT_ATOMIC_RESP;
						perf_q.atomics <= perf_q.atomics + 64'd1;
						if (t_atop_q[ue] == riscv_pkg::AMO_LR) begin
							resv_v_q[ai(src)] <= 1'b1;
							resv_l_q[ai(src)] <= t_line_q[ue];
							resv_drop_q[ai(src)] <= 1'b1;
							if (st_q[x] == D_M) begin
								st_q[x] <= D_S;
								sh_q[x] <= onehot(own_q[x]);
							end
						end else begin
							st_q[x]  <= D_I;
							sh_q[x]  <= '0;
							d_q[x]   <= 1'b1;
							clr_resv = ~onehot(src);
						end
					end
				endcase
			end

			// a write by one agent clears the reservations of the others on that line
			for (int a = 0; a < NAGENTS; a++)
				if (clr_resv[a] && resv_l_q[a] == t_line_q[(ctl_q == C_USE_EXEC) ? ue : act_e_i]) resv_v_q[a] <= 1'b0;
		end
	end

`ifndef SYNTHESIS
	// plan 6: an offline agent is not in the directory, is never snooped and sends only Online; idle_o is complete
	logic reset_seen;
	initial reset_seen = 1'b0;
	always @(posedge clk_i) if (!rst_ni) reset_seen <= 1'b1;
	always @(posedge clk_i) if (reset_seen && rst_ni) begin
		if (req_valid_i && req_ready_o && off_q[ai(req_i.src)] && req_i.op != soc_pkg::REQ_ONLINE)
			$error("l2_bank %0d: request %0d from offline agent %0d", BANK_ID, req_i.op, req_i.src);
		if (snp_valid_o && snp_ready_i && off_q[ai(snp_o.dst)])
			$error("l2_bank %0d: snoop to offline agent %0d, line %h", BANK_ID, snp_o.dst, snp_o.line);
		// every RSP answers a snoop of a waiting entry; the bank always takes RSP, so one that matches nothing
		// would be dropped without a trace
		if (rsp_valid_i && !rsp_hit)
			$error("l2_bank %0d: response %0d from agent %0d for line %h matches no waiting entry", BANK_ID,
			       rsp_i.op, rsp_i.src, rsp_i.line);
		if (t_valid_q == '0 && (snp_valid_q || mem_valid_q || mem_busy_q || fill_pend_q || ctl_q != C_IDLE ||
		                        (resv_drop_q != '0 && !gnt_valid_q)))
			$error("l2_bank %0d: work in flight without a transaction (idle_o would stop the clock)", BANK_ID);
		if (gnt_valid_o && gnt_ready_i && gnt_o.op == soc_pkg::GNT_OFFLINE_ACK)
			for (int k = 0; k < NL; k++)
				if ((st_q[k] == D_S && sh_q[k][ai(gnt_o.dst)]) || (st_q[k] == D_M && own_q[k] == gnt_o.dst))
					$error("l2_bank %0d: agent %0d went offline still holding entry %0d", BANK_ID, gnt_o.dst, k);
	end
`endif

endmodule
