#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
Throughput of the I/O-coherent port (plan 4.3 Task 4): tb/unit/test_io_port.py::test_throughput on the coherence
tester's bench (tb/rtl/coh_tb.sv: 4 L1Ds of 4 sets x 2 ways, 32 L2 lines in all, a memory answering 1-3 cycles
after a request, one request in flight per bank) for NDMA 1 and 2 x NBANKS 1 and 2 x 0 and 4 L1Ds with random
background traffic. Prints JSON: lines per cycle and request latency per pattern and configuration, and the
lines two L1Ds read again from memory while port 0 streams with and without allocation.

Usage: scripts/io_throughput.py [--ops N] [--xlen 64]   (run one at a time: it builds 4 simulations)
"""

import argparse
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tb" / "unit"))

import common  # noqa: E402
from test_coherence import sources  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ops", type=int, default=256, help="requests per port and pattern (default 256)")
    ap.add_argument("--xlen", type=int, default=64)
    args = ap.parse_args()
    na = 4
    out = {}
    with tempfile.TemporaryDirectory(prefix="io_tp_") as tmp:
        for nd in (1, 2):
            for nb in (1, 2):
                for bg in (0, na):
                    key = f"ndma{nd}_nbanks{nb}_bg{bg}"
                    res = Path(tmp) / f"{key}.json"
                    res2 = Path(tmp) / f"{key}_cpu.json"
                    common.run("coh_tb", str(REPO / "tb" / "unit" / "test_io_port.py"), args.xlen,
                               extra_sources=sources(), build_args=[f"-GNA={na}", f"-GNB={nb}", f"-GND={nd}"],
                               extra_env={"NA": str(na), "NB": str(nb), "ND": str(nd), "IO_OPS": str(args.ops),
                                          "IO_BG": str(bg), "IO_OUT": str(res), "IO_OUT2": str(res2),
                                          "COCOTB_TEST_FILTER": "test_throughput|test_streaming_cost_to_the_cpus"})
                    out[key] = json.loads(res.read_text())
                    if bg == 0:
                        out[key]["streaming_cost_to_the_cpus"] = json.loads(res2.read_text())
                    print(key, out[key], file=sys.stderr)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
