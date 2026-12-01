# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/cache/l2_bank.sv for tb/unit/test_l2_bank.py and the coherence tester (see scripts/mutate.py)

The mutants of plan 4.2 change only what several real L1Ds can see; those of plan 4.3 the way masks, the requests
without allocation, the I/O-coherent agents and one reservation per agent across banks.
"""

RTL = "rtl/cache/l2_bank.sv"
TEST = ["tb/unit/test_l2_bank.py", "tb/unit/test_io_port.py", "tb/unit/test_coherence.py"]

MUTANTS = [
    ("a memory request while the last answer waits to be written",
     "if (act == A_NONE && !mem_busy_q && !fill_pend_q)\n\t\t\t\t\tfor (int k = TT - 1; k >= 0; k--) begin",
     "if (act == A_NONE && !mem_busy_q)\n\t\t\t\t\tfor (int k = TT - 1; k >= 0; k--) begin"),
    ("the memory taken in a fixed order (round-robin pointer does not move)",
     "mptr_q <= (int'(act_e_i) == TT - 1) ? '0 : act_e_i + TW'(1);", "mptr_q <= mptr_q;"),
    ("owner not recalled on GetM",
     "\t\t\tsoc_pkg::REQ_GETM: if (st_q[dx] == D_M && own_q[dx] != dsrc) begin\n\t\t\t\td_send = onehot(own_q[dx]);",
     "\t\t\tsoc_pkg::REQ_GETM: if (st_q[dx] == D_M && own_q[dx] != dsrc) begin\n\t\t\t\td_send = '0;"),
    ("owner not downgraded on GetS",
     "soc_pkg::REQ_READ_ONCE: if (st_q[dx] == D_M && own_q[dx] != dsrc) begin\n\t\t\t\td_send = onehot(own_q[dx]);",
     "soc_pkg::REQ_READ_ONCE: if (st_q[dx] == D_M && own_q[dx] != dsrc) begin\n\t\t\t\td_send = '0;"),
    ("other sharers not invalidated on GetM",
     "d_send = sh_q[dx] & ~onehot(dsrc); d_snp = soc_pkg::SNP_INV;",
     "d_send = '0; d_snp = soc_pkg::SNP_INV;"),
    ("sharer bit not cleared on GetS from M",
     "sh_q[x]  <= ((st_q[x] == D_M) ? onehot(own_q[x]) : sh_q[x]) | onehot(src);",
     "sh_q[x]  <= sh_q[x] | onehot(src);"),
    ("reservation not cleared by a write",
     "resv_l_q[a] == t_line_q[(ctl_q == C_USE_EXEC) ? ue : act_e_i]) resv_v_q[a] <= 1'b0;",
     "resv_l_q[a] == t_line_q[(ctl_q == C_USE_EXEC) ? ue : act_e_i]) resv_v_q[a] <= resv_v_q[a];"),
    ("strobe merge inverted",
     "s_be = (t_op_q[act_e_i] == soc_pkg::REQ_PUTM) ? '1 : t_strb_q[act_e_i];",
     "s_be = (t_op_q[act_e_i] == soc_pkg::REQ_PUTM) ? '1 : ~t_strb_q[act_e_i];"),
    ("victim with a transaction allowed", "r_vic_ok = ~r_busyw[r_vic] & ~r_out[r_vic];", "r_vic_ok = ~r_out[r_vic];"),
    ("upgrade sends data",
     "soc_pkg::REQ_GETM:       need_rd[i] = ~(st_q[t_idx_q[i]] == D_S && sh_q[t_idx_q[i]][ai(t_src_q[i])]);",
     "soc_pkg::REQ_GETM:       need_rd[i] = 1'b1;"),
    ("busy line not waited for", "\t\t\t\tr_lbusy = 1'b1;", "\t\t\t\tr_lbusy = 1'b0;"),
    ("dirty snoop data dropped",
     "assign rsp_wr = rsp_valid_i & rsp_hit & (rsp_i.op == soc_pkg::RSP_SNP_DATA) & rsp_i.dirty;",
     "assign rsp_wr = 1'b0;"),
    ("dirty victim not written back", "end else if (v_q[r_vidx] && d_q[r_vidx]) begin",
     "end else if (1'b0) begin"),
    ("shared victim not invalidated", "end else if (v_q[r_vidx] && st_q[r_vidx] == D_S && sh_q[r_vidx] != '0) begin",
     "end else if (1'b0) begin"),
    ("AMO .W compares unsigned", "a_sa = WORD'($signed(a_a[31:0]));", "a_sa = WORD'(a_a[31:0]);"),
    ("SC ignores the reservation", "d_scok = resv_v_q[ai(dsrc)] && resv_l_q[ai(dsrc)] == t_line_q[act_e_i];",
     "d_scok = 1'b1;"),
    ("LR sets no reservation", "resv_v_q[ai(src)] <= 1'b1;\n\t\t\t\t\t\t\tresv_l_q[ai(src)] <= t_line_q[ue];",
     "resv_v_q[ai(src)] <= 1'b0;\n\t\t\t\t\t\t\tresv_l_q[ai(src)] <= t_line_q[ue];"),
    ("stale PutM written",
     "need_wr[i] = t_hasway_q[i] && st_q[t_idx_q[i]] == D_M && own_q[t_idx_q[i]] == t_src_q[i];",
     "need_wr[i] = t_hasway_q[i];"),
    ("fill not counted as one read", "perf_q.mem_reads <= perf_q.mem_reads + 64'd1;",
     "perf_q.mem_reads <= perf_q.mem_reads + 64'd2;"),
    # several agents (plan 4.2)
    ("PutS clears the sharer bit of the wrong agent",
     "gnt_q.op <= soc_pkg::GNT_PUT_ACK;\n\t\t\t\t\t\t\t\tif (t_hasway_q[act_e_i]) begin\n\t\t\t\t\t\t\t\t\tsh_q[x] <= sh_q[x] & ~onehot(src);",
     "gnt_q.op <= soc_pkg::GNT_PUT_ACK;\n\t\t\t\t\t\t\t\tif (t_hasway_q[act_e_i]) begin\n\t\t\t\t\t\t\t\t\tsh_q[x] <= sh_q[x] & ~onehot(src ^ 1);"),
    ("GetM recall sent to the requester instead of the owner",
     "soc_pkg::REQ_GETM: if (st_q[dx] == D_M && own_q[dx] != dsrc) begin\n\t\t\t\td_send = onehot(own_q[dx]);",
     "soc_pkg::REQ_GETM: if (st_q[dx] == D_M && own_q[dx] != dsrc) begin\n\t\t\t\td_send = onehot(dsrc);"),
    # way masks, no allocation, I/O agents, banks (plan 4.3)
    ("WriteOnce does not invalidate a sharer",
     "\t\t\t\t\td_send = sh_q[dx]; d_snp = soc_pkg::SNP_INV;",
     "\t\t\t\t\td_send = '0; d_snp = soc_pkg::SNP_INV;"),
    ("ReadOnce records a sharer",
     "gnt_q.op <= soc_pkg::GNT_READ_DATA;\n\t\t\t\t\t\tif (st_q[x] == D_M) begin\n\t\t\t\t\t\t\tst_q[x] <= D_S;\n\t\t\t\t\t\t\tsh_q[x] <= onehot(own_q[x]);",
     "gnt_q.op <= soc_pkg::GNT_READ_DATA;\n\t\t\t\t\t\tif (st_q[x] == D_M) begin\n\t\t\t\t\t\t\tst_q[x] <= D_S;\n\t\t\t\t\t\t\tsh_q[x] <= onehot(own_q[x]) | onehot(src);"),
    ("way mask ignored", "assign r_out = (r_mask == '0) ? '0 : ~r_mask;", "assign r_out = '0;"),
    ("alloc hint ignored", "!r_hit && (!req_i.alloc || r_mask == '0);", "!r_hit && (r_mask == '0);"),
    ("a fill without allocation writes the sram", "A_FILL: begin s_en = ~t_na_q[act_e_i];",
     "A_FILL: begin s_en = 1'b1;"),
    ("WriteOnce without allocation not merged with the line",
     "gnt_q.op <= soc_pkg::GNT_WRITE_ACK;\n\t\t\t\t\t\t\tt_data_q[act_e_i] <= merge(fill_q, t_data_q[act_e_i], t_strb_q[act_e_i]);",
     "gnt_q.op <= soc_pkg::GNT_WRITE_ACK;\n\t\t\t\t\t\t\tt_data_q[act_e_i] <= t_data_q[act_e_i];"),
    ("an SC without allocation succeeds after its reservation was lost",
     "\t\t\t\t\t\t\t\tif (sc_now[act_e_i]) begin\n\t\t\t\t\t\t\t\t\tgnt_q.data <= '0;",
     "\t\t\t\t\t\t\t\tif (t_scok_q[act_e_i]) begin\n\t\t\t\t\t\t\t\t\tgnt_q.data <= '0;"),
    ("SC success decided before it takes effect",
     "sc_now[i] = t_scok_q[i] && resv_v_q[ai(t_src_q[i])] && resv_l_q[ai(t_src_q[i])] == t_line_q[i] &&",
     "sc_now[i] = t_scok_q[i] &&"),
    ("an LR does not drop the reservation in the other banks",
     "\t\t\t\t\t\t\tresv_l_q[ai(src)] <= t_line_q[ue];\n\t\t\t\t\t\t\tresv_drop_q[ai(src)] <= 1'b1;",
     "\t\t\t\t\t\t\tresv_l_q[ai(src)] <= t_line_q[ue];"),
    ("the other banks' kill ignored", "resv_v_q    <= resv_v_q & ~resv_kill_i;", "resv_v_q    <= resv_v_q;"),
    # plan 6: the idle bank's clock stops
    # (the other terms idle_o once had were redundant: each state belongs to a valid entry, a check in the RTL)
    ("idle while a grant waits", "assign idle_o          = t_valid_q == '0 && !gnt_valid_q;",
     "assign idle_o          = t_valid_q == '0;"),
    ("idle with transactions in flight", "assign idle_o          = t_valid_q == '0 && !gnt_valid_q;",
     "assign idle_o          = !gnt_valid_q;"),
    ("Offline keeps the reservation", "resv_v_q[ai(src)] <= 1'b0;\n\t\t\t\t\t\t\t\tresv_drop_q[ai(src)] <= 1'b1;\n\t\t\t\t\t\t\t\toff_q[ai(src)] <= 1'b1;",
     "resv_drop_q[ai(src)] <= 1'b1;\n\t\t\t\t\t\t\t\toff_q[ai(src)] <= 1'b1;"),
]

EQUIVALENT = {
    "Offline keeps the reservation": "the home keeps reservations only for agents without a cache (the I/O ports: "
    "an L1D runs LR/SC itself, ADR 026), and those never go offline; the L1D drops its own reservation when it "
    "flushes (killed in the l1d list). Needed once a GPU core with a power domain uses LR/SC in the home",
}
