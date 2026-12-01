# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/common/perf_counters.sv for tb/unit/test_perf_counters.py (see scripts/mutate.py)"""

RTL = "rtl/common/perf_counters.sv"
TEST = "tb/unit/test_perf_counters.py"

MUTANTS = [
    ("cycles count by 2", "wdata_i : cycles_q + 64'd1;", "wdata_i : cycles_q + 64'd2;"),
    ("instret counts every cycle", "if (!rst_ni || wr_i[1] || commit_i) instret_q", "if (1'b1) instret_q"),
    ("stalls count commits", "if (!rst_ni || stall_i) stalls_q", "if (!rst_ni || commit_i) stalls_q"),
    ("flushes count stalls", "if (!rst_ni || flush_i) flushes_q", "if (!rst_ni || stall_i) flushes_q"),
    ("mcycle write ignored", "cycles_q <= wr_i[0] ? wdata_i : cycles_q + 64'd1;", "cycles_q <= cycles_q + 64'd1;"),
    ("minstret write ignored", "(wr_i[1] ? wdata_i : instret_q + 64'd1)", "(instret_q + 64'd1)"),
    ("minstret write plus the increment", "(wr_i[1] ? wdata_i : instret_q + 64'd1)",
     "((wr_i[1] ? wdata_i : instret_q) + 64'd1)"),
    ("minstret written by the mcycle bit", "(wr_i[1] ? wdata_i : instret_q", "(wr_i[0] ? wdata_i : instret_q"),
    ("cycles not reset", "if (!rst_ni) cycles_q <= '0;", "if (!rst_ni) cycles_q <= cycles_q;"),
    ("instret not reset", "instret_q <= !rst_ni ? '0 :", "instret_q <= !rst_ni ? instret_q :"),
    ("stalls not reset", "stalls_q <= !rst_ni ? '0 :", "stalls_q <= !rst_ni ? stalls_q :"),
    ("flushes not reset", "flushes_q <= !rst_ni ? '0 :", "flushes_q <= !rst_ni ? flushes_q :"),
    # plan 5: the enables that let a clock gate hold the counters
    ("minstret written without a commit or a write", "if (!rst_ni || wr_i[1] || commit_i) instret_q",
     "if (!rst_ni || commit_i) instret_q"),
]

EQUIVALENT = {}
