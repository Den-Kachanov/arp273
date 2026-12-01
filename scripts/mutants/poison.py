# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/common/poison.sv for tb/unit/test_iso.py (see scripts/mutate.py)"""

RTL = "rtl/common/poison.sv"
TEST = "tb/unit/test_iso.py"

MUTANTS = [
    ("poison never on", "assign q_o = en_i ? rnd_q[W-1:0] : d_i;", "assign q_o = d_i;"),
    ("poison constant", "for (int k = 0; k < NW; k++) rnd_q[32*k +: 32] <= $urandom;",
     "for (int k = 0; k < NW; k++) rnd_q[32*k +: 32] <= 32'h5555_5555;"),
    ("poison only the low word", "for (int k = 0; k < NW; k++) rnd_q[32*k +: 32] <= $urandom;",
     "rnd_q <= {{(32*NW-32){1'b0}}, $urandom};"),
]
