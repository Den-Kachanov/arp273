# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""The trace-driven L1 model of scripts/cachesim.py (plan 4.1, Task 1); no simulation"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import cachesim  # noqa: E402


def test_cold_misses_then_hits():
    r = cachesim.simulate([("r", 0x80000000), ("r", 0x80000008), ("r", 0x80000040)], 1024, 1)
    assert (r["hits"], r["misses"]) == (1, 2)
    assert r["accesses"] == 3


def test_lru_evicts_oldest_and_counts_writeback():
    a, b, c = 0x80000000, 0x80000000 + 1024, 0x80000000 + 2048  # same set, 2 ways
    r = cachesim.simulate([("w", a), ("r", b), ("r", c), ("r", a)], 2048, 2)
    assert r["misses"] == 4 and r["writebacks"] == 1


def test_lru_keeps_recently_used_line():
    a, b, c = 0x80000000, 0x80000000 + 1024, 0x80000000 + 2048  # same set, 2 ways
    r = cachesim.simulate([("r", a), ("r", b), ("r", a), ("r", c), ("r", a)], 2048, 2)
    assert (r["hits"], r["misses"]) == (2, 3)  # c evicts b, not the recently used a


def test_parse_spike_line():
    line = "core   0: 3 0x0000000080000010 (0x00b52023) mem 0x0000000080001000 0x0000000000000005"
    assert list(cachesim.parse_line(line)) == [("i", 0x80000010), ("w", 0x80001000)]


def test_parse_load_and_amo():
    load = "core   0: 3 0x0000000080000014 (0x00053583) x11 0x0000000000000005 mem 0x0000000080001000"
    assert list(cachesim.parse_line(load)) == [("i", 0x80000014), ("r", 0x80001000)]
    amo = ("core   0: 3 0x0000000080000018 (0x00b5262f) x12 0x0000000000000005 "
           "mem 0x0000000080001000 mem 0x0000000080001000 0x0000000000000006")
    assert list(cachesim.parse_line(amo)) == [("i", 0x80000018), ("w", 0x80001000)]


def test_parse_ignores_other_lines():
    assert list(cachesim.parse_line("core   0: 0x0000000000001000 (0x00000297) auipc   t0, 0x0")) == []
