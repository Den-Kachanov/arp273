# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/soc/soc_top.sv for tb/unit/test_soc_cached.py (see scripts/mutate.py)"""

RTL = "rtl/soc/soc_top.sv"
TEST = "tb/unit/test_soc_cached.py"
KEXPR = "64"

MUTANTS = [
    ("L1I with the L1D's agent id", "l1i #(.AGENT_ID(2 * h + 1)", "l1i #(.AGENT_ID(2 * h)"),
    ("FENCE.I not connected", ".fence_i_i        (fence_i | daccept),", ".fence_i_i        (daccept),"),
    ("CLINT never selected", "assign to_clint = (u_addr[X-1:16] == CLINT_BASE[X-1:16]);", "assign to_clint = 1'b0;"),
    ("io answered from the CLINT", "assign u_rsp_v = clint_q ? c_rsp_v : l2c_q ? l_rsp_v : pmu_q ? pm_rsp_v : io_rsp_valid_i;",
     "assign u_rsp_v = c_rsp_v;"),
    ("mtime does not count", ".tick_i      (tick_i),", ".tick_i      (1'b0),"),
    # plan 4.3: the L2 control block on the uncached path, the I/O-coherent port
    ("L2 control block never selected", "assign to_l2c   = (u_addr[X-1:12] == L2C_BASE[X-1:12]);",
     "assign to_l2c   = 1'b0;"),
    ("way masks not connected", ".way_mask_i      (way_mask),", ".way_mask_i      ('1),"),
    ("I/O port grant ready not connected", "assign a_gnt_ready[NC+d]        = dma_gnt_ready_i[d];",
     "assign a_gnt_ready[NC+d]        = 1'b0;"),
    # plan 5: the core's clock gated in WFI
    ("the core's clock never stopped", "else            sleep_q <= GATE_WFI & sleep;", "else            sleep_q <= 1'b0;"),
    ("an interrupt line does not open the gate", "assign wake_now = |({irq_meip_i[h], mtip[h], msip[h]} & wake_en);",
     "assign wake_now = 1'b0;"),
    ("the enabled lines ignored: any line opens the gate", "assign wake_now = |({irq_meip_i[h], mtip[h], msip[h]} & wake_en);",
     "assign wake_now = |{irq_meip_i[h], mtip[h], msip[h]};"),
]
