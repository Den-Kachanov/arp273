# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/common/iso.sv for tb/unit/test_iso.py (see scripts/mutate.py)"""

RTL = "rtl/common/iso.sv"
TEST = "tb/unit/test_iso.py"

MUTANTS = [
    ("iso passes the data when isolated", "assign q_o = iso_en_i ? CLAMP : d_i;", "assign q_o = d_i;"),
    ("iso clamps to zero, not CLAMP", "assign q_o = iso_en_i ? CLAMP : d_i;", "assign q_o = iso_en_i ? '0 : d_i;"),
    ("iso inverted", "assign q_o = iso_en_i ? CLAMP : d_i;", "assign q_o = iso_en_i ? d_i : CLAMP;"),
]
