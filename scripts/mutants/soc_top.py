# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/soc/soc_top.sv for tb/unit/test_soc_cached.py (see scripts/mutate.py)"""

RTL = "rtl/soc/soc_top.sv"
TEST = "tb/unit/test_soc_cached.py"
KEXPR = "64"

MUTANTS = [
    ("L1I with the L1D's agent id", "l1i #(.AGENT_ID(2 * h + 1)", "l1i #(.AGENT_ID(2 * h)"),
    ("FENCE.I not connected", ".fence_i_i        (fence_i),", ".fence_i_i        (1'b0),"),
    ("CLINT never selected", "assign to_clint = (u_addr[X-1:16] == CLINT_BASE[X-1:16]);", "assign to_clint = 1'b0;"),
    ("io answered from the CLINT", "assign u_rsp_v = clint_q ? c_rsp_v : io_rsp_valid_i;", "assign u_rsp_v = c_rsp_v;"),
    ("mtime does not count", ".tick_i      (tick_i),", ".tick_i      (1'b0),"),
]
