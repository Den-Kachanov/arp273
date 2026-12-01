# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Mutants of rtl/cache/line_arb.sv for tb/unit/test_line_arb.py (see scripts/mutate.py)"""

RTL = "rtl/cache/line_arb.sv"
TEST = "tb/unit/test_line_arb.py"

MUTANTS = [
    ("response to the input being granted, not the one at the FIFO head",
     "in_rsp_valid_o[fifo_q[rd_q]] = out_rsp_valid_i;", "in_rsp_valid_o[sel] = out_rsp_valid_i;"),
    ("offered request not held until taken", "if (lock_q) begin", "if (1'b0) begin"),
    ("more than DEPTH in flight", "assign out_req_valid_o = any & ~full;", "assign out_req_valid_o = any;"),
    ("round-robin pointer does not move", "ptr_q        <= (int'(sel) == N - 1) ? '0 : sel + IW'(1);",
     "ptr_q        <= ptr_q;"),
    ("FIFO head does not move", "if (pop) rd_q <= rd_q + PW'(1);", "if (pop) rd_q <= rd_q;"),
    ("write flag of input 0", "assign out_req_we_o    = in_req_we_i[sel];", "assign out_req_we_o    = in_req_we_i[0];"),
    ("ready without a valid", "in_req_ready_o[sel] = out_req_valid_o & out_req_ready_i;",
     "in_req_ready_o[sel] = out_req_ready_i;"),
]
