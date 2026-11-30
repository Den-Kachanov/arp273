# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/cache/l1d.sv for tb/unit/test_l1d.py (see scripts/mutate.py)"""

RTL = "rtl/cache/l1d.sv"
TEST = "tb/unit/test_l1d.py"
KEXPR = "64"

MUTANTS = [
    ("upgrade answers a Recall before its grant", "(st_q[{q_set, pend_way_q}] == L_I || snp_i.op != soc_pkg::SNP_INV);",
     "(st_q[{q_set, pend_way_q}] == L_I);"),
    ("filled line not dirty (DATA_M as S)", "(gnt_i.op == soc_pkg::GNT_DATA_S) ? L_S : L_M;", "L_S;"),
    ("wrong strobe lane", "assign q_lstrb = LBYTES'(q_wstrb) << (NB * q_wi);", "assign q_lstrb = LBYTES'(q_wstrb);"),
    ("snoop ignored during own miss", "m_q != M_LOOK && m_q != M_REREAD &&", "m_q != M_LOOK && m_q != M_REREAD && m_q != M_WAIT &&"),
    ("no upgrade from S", "&& q_we && hit && hst == L_M;", "&& q_we && hit;"),
    ("victim not written back", "(vst == L_M) ? soc_pkg::REQ_PUTM", "(1'b0) ? soc_pkg::REQ_PUTM"),
    ("io response not waited for", "M_IOW:  if (io_rsp_valid_i) m_q <= M_IDLE;", "M_IOW:  m_q <= M_IDLE;"),
    ("atomic keeps the line", "if (hit) begin\n\t\t\t\t\t\t\tst_q[{q_set, hw}] <= L_I;",
     "if (1'b0) begin\n\t\t\t\t\t\t\tst_q[{q_set, hw}] <= L_I;"),
    ("snoop data from way 0", "rsp_q.data  <= d_rdata[s_hw];", "rsp_q.data  <= d_rdata[0];"),
    ("downgrade keeps M", "(snp_i.op == soc_pkg::SNP_DOWNGRADE) ? L_S : L_I;", "(snp_i.op == soc_pkg::SNP_DOWNGRADE) ? L_M : L_I;"),
    ("write-back buffer not snooped", "assign s_wb     = wb_valid_q && wb_line_q == snp_i.line;", "assign s_wb     = 1'b0;"),
    ("state bits not reset", "for (int k = 0; k < NL; k++) st_q[k] <= L_I;", "begin end"),
    ("load hit data from way 0", "core_rsp_data_o  = d_rdata[hw][X * q_wi +: X];", "core_rsp_data_o  = d_rdata[0][X * q_wi +: X];"),
    ("upgrade store not written", "d_be             = q_lstrb;\n\t\t\t\td_wdata          = q_ldata;",
     "d_be             = '0;\n\t\t\t\td_wdata          = q_ldata;"),
    ("miss store not merged into the fill", "if (gnt_i.op == soc_pkg::GNT_DATA_M && q_we && !q_amo)", "if (1'b0)"),
    # the store buffer (ADR 025)
    ("load ignores the store buffer", "\t\t\tif (sb_word)\n", "\t\t\tif (1'b0)\n"),
    ("eviction uses data read with a buffered word", "assign d_ok        = q_dread_q || (q_rd_q && !(sb_valid_q && sb_set_q == q_set));",
     "assign d_ok        = q_dread_q || q_rd_q;"),
    ("buffer written while a load reads", "assign sb_drain = sb_valid_q && !s_start && !acc_rd &&",
     "assign sb_drain = sb_valid_q && !s_start &&"),
    ("buffered word written with the store's data", "d_wdata        = {(LBITS / X){sb_data_q}};",
     "d_wdata        = {(LBITS / X){q_wdata}};"),
    ("buffered word in the wrong lane", "d_be           = LBYTES'(sb_strb_q) << (NB * sb_wi_q);",
     "d_be           = LBYTES'(sb_strb_q);"),
    ("buffered bytes all written", "d_be           = LBYTES'(sb_strb_q) << (NB * sb_wi_q);",
     "d_be           = LBYTES'({NB{1'b1}}) << (NB * sb_wi_q);"),
    ("store taken while a load reads is lost", "assign st_buf    = look_store_hit && acc_rd;", "assign st_buf    = 1'b0;"),
    ("re-read does not mark the data as read", "q_dread_q <= 1'b1;", "q_dread_q <= 1'b0;"),
    ("buffer holds the wrong way", "sb_way_q   <= hw;", "sb_way_q   <= '0;"),
]
