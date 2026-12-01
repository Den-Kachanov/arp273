# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/soc/dom_out.sv for tb/unit/test_pmu_soc.py (see scripts/mutate.py)"""

RTL = "rtl/soc/dom_out.sv"
TEST = "tb/unit/test_pmu_soc.py"
KEXPR = "runner and (64 or poison)"

MUTANTS = [
    ("isolation never on", "u_iso    (.iso_en_i(iso_i & ~bypass_i)", "u_iso    (.iso_en_i(1'b0)"),
    ("the test bypass ignored", "u_iso    (.iso_en_i(iso_i & ~bypass_i)", "u_iso    (.iso_en_i(iso_i)"),
    ("poison never on", "u_poison (.clk_i, .en_i(iso_i)", "u_poison (.clk_i, .en_i(1'b0)"),
]
