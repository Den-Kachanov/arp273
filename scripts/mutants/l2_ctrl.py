# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/cache/l2_ctrl.sv for tb/unit/test_l2_ctrl.py (see scripts/mutate.py)"""

RTL = "rtl/cache/l2_ctrl.sv"
TEST = "tb/unit/test_l2_ctrl.py"

MUTANTS = [
    ("a cache's zero mask accepted", "if (int'(word) == a && !(a < NCPU && wr64[WAYS-1:0] == '0))",
     "if (int'(word) == a)"),
    ("masks reset to zero", "for (int a = 0; a < NAGENTS; a++) mask_q[a] <= '1;",
     "for (int a = 0; a < NAGENTS; a++) mask_q[a] <= '0;"),
    ("counters in reverse field order", "reg64 = perf_i[b*PB + (8 - k)*64 +: 64];", "reg64 = perf_i[b*PB + k*64 +: 64];"),
    ("banks 9 registers apart", "if (int'(word) == 128 + 16 * b + k)", "if (int'(word) == 128 + 9 * b + k)"),
    ("strobes ignored", "if (req_wstrb_i[b]) wr64[8*b +: 8] = req_wdata_i[8*b +: 8];",
     "wr64[8*b +: 8] = req_wdata_i[8*b +: 8];"),
    ("ways and banks swapped", "reg64 = {16'd0, 16'(NAGENTS), 16'(WAYS), 16'(NBANKS)};",
     "reg64 = {16'd0, 16'(NAGENTS), 16'(NBANKS), 16'(WAYS)};"),
    ("a read writes the mask", "if (req_we_i && word < 9'h080)", "if (word < 9'h080)"),
    ("high half not selected", "rword = req_addr_i[2] ? X'(reg64 >> 32) : X'(reg64);", "rword = X'(reg64);"),
]
