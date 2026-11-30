# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/cache/sram.sv for tb/unit/test_sram.py (see scripts/mutate.py)"""

RTL = "rtl/cache/sram.sv"
TEST = "tb/unit/test_sram.py"
KEXPR = "64"

MUTANTS = [
    ("byte enables ignored", "if (be_i[b]) mem[addr_i]", "if (1'b1) mem[addr_i]"),
    ("write on a read", "if (we_i) begin", "if (1'b1) begin"),
    ("read also on a write", "end else begin\n\t\t\t\trdata_o <= mem[addr_i];\n\t\t\tend",
     "end\n\t\t\t\trdata_o <= mem[addr_i];\n\t\t\tbegin end"),
    ("read without en", "\t\tif (en_i) begin\n\t\t\tif (we_i)", "\t\tif (1'b1) begin\n\t\t\tif (we_i)"),
    ("wrong lane", "<= wdata_i[b*LANE +: LANE];", "<= wdata_i[0 +: LANE];"),
    ("last lane not written", "for (int b = 0; b < BE; b++)", "for (int b = 0; b < BE - 1; b++)"),
]
