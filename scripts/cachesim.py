#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""Trace-driven L1 cache model: hit rates of L1I and L1D sizes from Spike commit logs (plan 4.1, Task 1).

A set-associative cache with true LRU per set, write-back and write-allocate, one instance for
instructions and one for data. It ignores timing and coherence: it only says how many accesses of a
program miss for a given size and associativity, so that the default L1 sizes are chosen by data.

    cachesim.py --log build/coremark/spike.log ... --sizes 4096 8192 16384 32768 --ways 1 2 4 8 [--json out]
"""

import argparse
import json
import re
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

# a commit line: "core   0: <priv> 0x<pc> (0x<insn>) [x<rd> 0x<val>] [mem 0x<addr> [0x<val>]]..."
COMMIT = re.compile(r"core\s+\d+:\s+\d\s+0x([0-9a-fA-F]+)\s+\(0x[0-9a-fA-F]+\)(.*)")
MEM = re.compile(r"mem\s+0x([0-9a-fA-F]+)(\s+0x[0-9a-fA-F]+)?")


def parse_line(line: str) -> Iterator[tuple[str, int]]:
    """The accesses of one commit-log line: ("i", pc), then ("r"|"w", addr) per data address.

    A `mem` address followed by a value is a store, without one a load. An AMO shows a load and a
    store of the same address and counts as one write.
    """
    m = COMMIT.match(line.strip())
    if not m:
        return
    yield ("i", int(m.group(1), 16))
    data: dict[int, str] = {}
    for addr, val in MEM.findall(m.group(2)):
        a = int(addr, 16)
        data[a] = "w" if (val or data.get(a) == "w") else data.get(a, "r")
    yield from ((kind, a) for a, kind in data.items())


def simulate(trace: Iterable[tuple[str, int]], l1_bytes: int, l1_ways: int, line: int = 64) -> dict:
    """Run `trace` through one cache; returns accesses, hits, misses, writebacks."""
    sets = l1_bytes // (line * l1_ways)
    if sets < 1 or sets * line * l1_ways != l1_bytes or sets & (sets - 1):
        raise ValueError(f"{l1_bytes} B / {l1_ways} ways / {line} B lines is not a power-of-two set count")
    # per set: tags in LRU order (most recent last), and the dirty tags
    order: list[list[int]] = [[] for _ in range(sets)]
    dirty: list[set[int]] = [set() for _ in range(sets)]
    hits = misses = writebacks = accesses = 0
    for kind, addr in trace:
        accesses += 1
        blk = addr // line
        s, tag = blk % sets, blk // sets
        ways = order[s]
        if tag in ways:
            hits += 1
            ways.remove(tag)
        else:
            misses += 1
            if len(ways) == l1_ways:
                victim = ways.pop(0)
                if victim in dirty[s]:
                    dirty[s].discard(victim)
                    writebacks += 1
        ways.append(tag)
        if kind == "w":
            dirty[s].add(tag)
    return {"accesses": accesses, "hits": hits, "misses": misses, "writebacks": writebacks}


def load_trace(path: Path) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    with open(path, errors="replace") as f:
        for ln in f:
            out.extend(parse_line(ln))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", nargs="+", required=True, help="Spike --log-commits files, one per program")
    ap.add_argument("--sizes", nargs="+", type=int, default=[4096, 8192, 16384, 32768])
    ap.add_argument("--ways", nargs="+", type=int, default=[1, 2, 4, 8])
    ap.add_argument("--line", type=int, default=64)
    ap.add_argument("--json", type=Path, help="write the results here")
    ap.add_argument("--meta", nargs="*", default=[], help="key=value pairs stored in the JSON (date, commit)")
    a = ap.parse_args()

    results: dict = {"meta": dict(kv.split("=", 1) for kv in a.meta), "line": a.line, "programs": {}}
    for log in map(Path, a.log):
        trace = load_trace(log)
        itrace = [t for t in trace if t[0] == "i"]
        dtrace = [t for t in trace if t[0] != "i"]
        prog = log.parent.name if log.name.startswith("spike") else log.stem
        rows = []
        for size in a.sizes:
            for ways in a.ways:
                ri = simulate(itrace, size, ways, a.line)
                rd = simulate(dtrace, size, ways, a.line)
                rows.append({"bytes": size, "ways": ways, "i": ri, "d": rd})
        results["programs"][prog] = {"instructions": len(itrace), "data_accesses": len(dtrace), "configs": rows}
        print(f"\n{prog}: {len(itrace)} instructions, {len(dtrace)} data accesses")
        print(f"{'size':>7} {'ways':>4} {'L1I miss %':>11} {'L1D miss %':>11} {'L1D wb':>7}")
        for r in rows:
            mi = 100 * r["i"]["misses"] / max(1, r["i"]["accesses"])
            md = 100 * r["d"]["misses"] / max(1, r["d"]["accesses"])
            print(f"{r['bytes'] // 1024:>5}Ki {r['ways']:>4} {mi:>11.3f} {md:>11.3f} {r['d']['writebacks']:>7}")
    if a.json:
        a.json.parent.mkdir(parents=True, exist_ok=True)
        a.json.write_text(json.dumps(results, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
