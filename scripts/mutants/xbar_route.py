# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/cache/xbar_route.sv for tb/unit/test_xbar.py (see scripts/mutate.py)"""

RTL = "rtl/cache/xbar_route.sv"
TEST = "tb/unit/test_xbar.py"
KEXPR = "64"

MUTANTS = [
    ("offered message not held", "\t\t\tif (lock_q[o]) begin\n", "\t\t\tif (1'b0) begin\n"),
    ("pointer never moves", "ptr_q[o] <= (int'(sel[o]) == NI - 1) ? '0 : sel[o] + IW'(1);", "ptr_q[o] <= ptr_q[o];"),
    ("pointer stays on the served input", "? '0 : sel[o] + IW'(1);", "? '0 : sel[o];"),
    ("destination ignored", "(NO == 1 || in_dest_i[i*DW +: DW] == DW'(o))", "(1'b1)"),
    ("ready without the output's ready", "in_ready_o[sel[o]] = out_ready_i[o];", "in_ready_o[sel[o]] = 1'b1;"),
    ("data of input 0", "out_data_o[o*W +: W] = in_data_i[sel[o]*W +: W];", "out_data_o[o*W +: W] = in_data_i[0 +: W];"),
]
