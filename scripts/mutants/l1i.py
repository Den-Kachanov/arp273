# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/cache/l1i.sv for tb/unit/test_l1i.py (see scripts/mutate.py)"""

RTL = "rtl/cache/l1i.sv"
TEST = "tb/unit/test_l1i.py"
KEXPR = "64"

MUTANTS = [
    ("FENCE.I ignored", "\t\t\tif (fence_i_i) begin\n\t\t\t\tv_q <= '0;", "\t\t\tif (1'b0) begin\n\t\t\t\tv_q <= '0;"),
    ("line filled during FENCE.I kept", "v_q[{q_set, way_q}] <= ~kill_q & ~fence_i_i;", "v_q[{q_set, way_q}] <= 1'b1;"),
    ("valid bits not reset", "\t\t\tv_q         <= '0;\n", "\t\t\tv_q         <= v_q;\n"),
    ("hit ignores the tag", "if (v_q[{q_set, WAY_W'(w)}] && t_rdata[w*TAG_W +: TAG_W] == q_tag) begin",
     "if (v_q[{q_set, WAY_W'(w)}]) begin"),
    ("wrong word of the line", "core_rsp_data_o  = d_rdata[hw][32 * q_wi +: 32];", "core_rsp_data_o  = d_rdata[hw][31:0];"),
    ("victim not an invalid way", "if (!v_q[{q_set, WAY_W'(w)}]) vic = WAY_W'(w);", "if (1'b0) vic = WAY_W'(w);"),
    ("uncached fetch goes to the home", "s_q <= soc_pkg::cacheable(core_req_addr_i) ? I_LOOK : I_NC;", "s_q <= I_LOOK;"),
    ("tag not written on a fill", "\t\t\tt_we        = 1'b1;\n", "\t\t\tt_we        = 1'b0;\n"),
]

EQUIVALENT = {
    "victim not an invalid way": "in the L1I every way becomes invalid at once (reset, FENCE.I) and each fill touches its "
                                 "way, so the tree pseudo-LRU walk reaches the invalid ways first anyway; the rule is "
                                 "kept for clarity and for a later partial invalidation",
}
