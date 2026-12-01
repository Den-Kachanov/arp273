# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/common/clk_gate.sv for tb/unit/test_clk_gate.py (see scripts/mutate.py)"""

RTL = "rtl/common/clk_gate.sv"
TEST = "tb/unit/test_clk_gate.py"

MUTANTS = [
    ("latch transparent while the clock is high", "if (!clk_i) en_l = en_i | test_en_i;", "if (clk_i) en_l = en_i | test_en_i;"),
    ("no latch: the enable gates the clock directly", "assign gclk_o = clk_i & en_l;",
     "assign gclk_o = clk_i & (en_i | test_en_i);"),
    ("test enable ignored", "if (!clk_i) en_l = en_i | test_en_i;", "if (!clk_i) en_l = en_i;"),
    ("clock passed whatever the enable", "assign gclk_o = clk_i & en_l;", "assign gclk_o = clk_i;"),
]
