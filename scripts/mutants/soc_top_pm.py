# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of the power domains in rtl/soc/soc_top.sv (plan 6) for tb/unit/test_pmu_soc.py (see scripts/mutate.py)"""

RTL = "rtl/soc/soc_top.sv"
TEST = "tb/unit/test_pmu_soc.py"
KEXPR = "runner and (64 or poison)"

MUTANTS = [
    ("an interrupt does not abort the flush", "assign fl_abort = ~sleep_q | wake_now;", "assign fl_abort = 1'b0;"),
    ("accept before the flush is done", "assign daccept  = p_req[h] & fl_done & ~fl_abort;",
     "assign daccept  = p_req[h] & ~fl_abort;"),
    ("the deny is lost", "assign ddeny    = p_req[h] & fl_aborted;", "assign ddeny    = 1'b0;"),
    ("the L1I keeps its lines into a deep state", ".fence_i_i        (fence_i | daccept),",
     ".fence_i_i        (fence_i),"),
    ("the L1 clock never stops", ".en_i      (p_clk_en[h] | ~rst_ni),", ".en_i      (1'b1),"),
    ("the core clock ignores the pmu", ".en_i      (~rst_ni | (p_core_en[h] & (~sleep_q | wake_now))),",
     ".en_i      (~rst_ni | (~sleep_q | wake_now)),"),
    ("the domain reset ignored", "assign dom_rst_n  = rst_ni & p_rst_n[h];", "assign dom_rst_n  = rst_ni;"),
    ("the core reset ignored", "assign core_rst_n = rst_ni & p_core_rst_n[h];", "assign core_rst_n = rst_ni;"),
    ("the pmu never selected", "assign to_pmu   = (u_addr[X-1:12] == PMU_BASE[X-1:12]);", "assign to_pmu   = 1'b0;"),
    ("Online never asked for", ".online_req_i     (p_online_req[h]),", ".online_req_i     (1'b0),"),
    ("wake lines swapped", "assign p_wake[3*h +: 3] = {irq_meip_i[h], mtip[h], msip[h]};",
     "assign p_wake[3*h +: 3] = {irq_meip_i[h], msip[h], mtip[h]};"),
]
