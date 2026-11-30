# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/cache/xbar.sv for tb/unit/test_xbar.py (see scripts/mutate.py)"""

RTL = "rtl/cache/xbar.sv"
TEST = "tb/unit/test_xbar.py"
KEXPR = "64"

MUTANTS = [
    ("REQ always to bank 0", "req_bank[a*BW +: BW] = BW'(q.line);", "req_bank[a*BW +: BW] = '0;"),
    ("RSP always to bank 0", "rsp_bank[a*BW +: BW] = BW'(r.line);", "rsp_bank[a*BW +: BW] = '0;"),
    ("SNP always to agent 0", "snp_agent[b*AW +: AW] = AW'(n.dst);", "snp_agent[b*AW +: AW] = '0;"),
    ("GNT always to agent 0", "gnt_agent[b*AW +: AW] = AW'(g.dst);", "gnt_agent[b*AW +: AW] = '0;"),
]
