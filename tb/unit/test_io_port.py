# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
The I/O-coherent port (plan 4.3 Task 3): directed races of I/O agents (tb/unit/io_agent.py) against real L1Ds,
on the coherence tester's bench (tb/rtl/coh_tb.sv, the shadow checker of test_coherence.py checks every request
in the cycle it takes effect, the directory at the end). The traffic of I/O agents mixed with random L1D
traffic runs in test_coherence.py.
"""

import json
import os
import random

import cocotb
import coh
import common
import io_agent
import pytest
from cocotb.triggers import RisingEdge
from test_coherence import RAM, Tester, sources

LINE0 = RAM >> coh.OFF_W


def na_of():
    return int(os.environ["NA"])


async def delay(dut, n):
    for _ in range(n):
        await RisingEdge(dut.clk_i)


@cocotb.test()
async def test_write_once_merges_with_dirty_owner(dut):
    """An L1D holds a line in M with dirty bytes; an I/O WriteOnce of other bytes recalls it: both survive"""
    t = Tester(dut, na_of(), 0.0)
    await t.reset()
    for k, alloc in enumerate((1, 0)):
        ln = 3 + k
        await t.access(0, t.store(ln, 0, 4, 0x1111_0000 + k))
        await t.io_access(0, io_agent.write(LINE0 + ln, 0xFF << 8, 0xAB << 64 | 0xCD << 120, alloc))
        lo = await t.access(1, t.load(ln, 0)) & 0xFFFF_FFFF
        assert lo == 0x1111_0000 + k, f"alloc {alloc}: the owner's dirty bytes were lost: {lo:#x}"
        hi = await t.access(1, t.load(ln, 8))
        assert hi & 0xFF == 0xAB and (t.xlen == 32 or hi >> 56 == 0xCD), f"alloc {alloc}: WriteOnce bytes {hi:#x}"
    await t.check_directory()


@cocotb.test()
async def test_read_once_during_upgrade(dut):
    """Two L1Ds share a line; one stores 4 bytes (S -> M in flight) while an I/O agent reads the line, delays
    -6..6 both ways: the read sees the store's bytes all old or all new"""
    t = Tester(dut, na_of(), 0.0)
    await t.reset()
    ln = 5
    seen = set()
    for k, d in enumerate(range(-6, 7)):
        old = await t.access(0, t.load(ln, 0)) & 0xFFFF_FFFF
        await t.access(1, t.load(ln, 0))
        new = 0x5A5A_0000 + k
        rd = io_agent.read(LINE0 + ln, alloc=k & 1)
        if d >= 0:
            st = t.submit(0, t.store(ln, 0, 4, new))
            await delay(dut, d)
            t.io[0].queue.append(rd)
        else:
            t.io[0].queue.append(rd)
            await delay(dut, -d)
            st = t.submit(0, t.store(ln, 0, 4, new))
        await rd.done.wait()
        await st.done.wait()
        w = coh.word(rd.rsp, 0, 4)
        assert w in (old, new), f"delay {d}: the I/O read saw {w:#x}, neither old {old:#x} nor new {new:#x}"
        seen.add(w == new)
    assert seen == {False, True}, "the delays never let the read land on both sides of the store"
    await t.check_directory()


@cocotb.test()
async def test_io_atomic_contended_with_cpus(dut):
    """Every L1D and every I/O agent adds 1 to one counter many times (AMO; the I/O agents with and without
    allocation): the sum is exact"""
    t = Tester(dut, na_of(), 0.3)
    await t.reset()
    ln, iters = 6, 40
    await t.access(0, t.store(ln, 8, 4, 0))
    for a in range(t.na):
        for _ in range(iters):
            t.submit(a, t.atomic("add", ln, 8, 4, 1))
    for p in t.io:
        p.queue.extend(io_agent.atomic("add", LINE0 + ln, 8, 4, 1, alloc=k & 1) for k in range(iters))
    await t.idle()
    got = await t.access(0, t.load(ln, 8)) & 0xFFFF_FFFF
    assert got == (t.na + len(t.io)) * iters, f"counter {got}"
    await t.check_directory()


@cocotb.test()
async def test_sc_after_lr_elsewhere_fails(dut):
    """An I/O agent with several requests in flight: LR A, then SC A and LR B back to back. B is in the L2 and A
    is not (no allocation) and waits for the memory, so LR B takes effect first and moves the reservation: SC A
    must fail"""
    t = Tester(dut, na_of(), 0.0)
    await t.reset()
    a_line, b_line = LINE0 + 20, LINE0 + 21
    await t.access(0, t.load(21, 0))                          # B in the L2 (and the L1D)
    await t.io_access(0, io_agent.atomic("lr", a_line, 0, 4, 0, alloc=0))
    sc = io_agent.atomic("sc", a_line, 0, 4, 0x77, alloc=0)
    lr = io_agent.atomic("lr", b_line, 0, 4, 0, alloc=1)
    # two whole-line writes without allocation keep the bank's memory busy, so SC A's read of A waits
    busy = [io_agent.write(LINE0 + 22 + k, io_agent.FULL, k, alloc=0) for k in range(2)]
    t.io[0].queue += busy + [sc, lr]
    await sc.done.wait()
    await lr.done.wait()
    assert lr.granted < sc.granted, "the test needs LR B to finish first"
    assert coh.word(sc.rsp, 0, 4) == 1, "SC A succeeded after the reservation moved to B"
    assert coh.word(await t.io_access(0, io_agent.read(a_line, alloc=0)), 0, 4) != 0x77
    await t.check_directory()


@cocotb.test()
async def test_no_allocate_keeps_the_l2(dut):
    """Lines the L1Ds use stay in the L2 while an I/O agent streams 64 lines without allocation; the L2 counts
    those as misses and allocates none of them"""
    t = Tester(dut, na_of(), 0.0)
    await t.reset()
    for ln in (0, 1, 4, 5):
        await t.access(0, t.load(ln, 0))
    rng = random.Random(5)
    ops = [io_agent.read(LINE0 + 100 + k, alloc=0) if k % 2 else
           io_agent.write(LINE0 + 100 + k, rng.getrandbits(64), rng.getrandbits(512), alloc=0) for k in range(64)]
    t.io[0].queue += ops
    await t.idle()
    for op in ops[1::2]:
        assert op.rsp is not None
    reads = t.mem.reads
    for ln in (0, 1, 4, 5):
        await t.access(1, t.load(ln, 0))
    assert t.mem.reads == reads, "a line of the L1Ds was evicted by I/O traffic without allocation"
    await t.check_directory()


@cocotb.test()
async def test_throughput(dut):
    """Every I/O port streams back to back (several requests in flight): ReadOnce of lines the L2 holds,
    ReadOnce and whole-line WriteOnce without allocation (memory), partial WriteOnce into the L2; optionally
    while IO_BG L1Ds run random traffic. Lines per cycle and the latency of a request (taken to answered).
    IO_OPS requests per port and pattern; IO_OUT names a JSON file for the numbers (scripts/io_throughput.py)"""
    n = int(os.environ.get("IO_OPS", "64"))
    bg = int(os.environ.get("IO_BG", "0"))
    t = Tester(dut, na_of(), 0.0)
    await t.reset()
    rng = random.Random(9)
    nd = len(t.io)
    held = [LINE0 + 64 + k for k in range(8)]                  # 8 lines kept in the L2 (8 of its 32)
    for ln in held:
        await t.io_access(0, io_agent.read(ln, alloc=1))
    patterns = {
        "read_l2": lambda d, k: io_agent.read(held[(k + d) % len(held)], alloc=1),
        "read_mem": lambda d, k: io_agent.read(LINE0 + 1000 + 97 * d + k, alloc=0),
        "write_mem": lambda d, k: io_agent.write(LINE0 + 3000 + 97 * d + k, io_agent.FULL, rng.getrandbits(512), 0),
        "write_l2": lambda d, k: io_agent.write(held[(k + 3 * d) % len(held)], 0xFF << (8 * (k % 8)),
                                                rng.getrandbits(512), alloc=1),
    }
    out = {}
    for name, make in patterns.items():
        for a in range(min(bg, t.na)):
            for op in t.random_ops(rng, 4 * n):
                t.submit(a, op)
        start = t.cycle
        for d in range(nd):
            t.io[d].done.clear()
            t.io[d].queue += [make(d, k) for k in range(n)]
        while any(p.busy() for p in t.io):
            await RisingEdge(dut.clk_i)
        cycles = t.cycle - start
        lat = [op.granted - op.sent for p in t.io for op in p.done]
        out[name] = {"lines_per_cycle": round(n * nd / cycles, 3), "cycles": cycles,
                     "latency_mean": round(sum(lat) / len(lat), 2), "latency_max": max(lat)}
        dut._log.info(f"throughput {name}: {out[name]}")
        assert out[name]["lines_per_cycle"] > 0.05, f"{name}: {out[name]}"
        # the bank's memory is shared round robin by its transactions: no request waits behind a stream of
        # younger ones (with a fixed order one waited 1264 cycles, measured 2026-12-01)
        if not bg:
            assert out[name]["latency_max"] <= 100, f"{name}: a request waited {out[name]['latency_max']} cycles"
        await t.idle()
    if os.environ.get("IO_OUT"):
        with open(os.environ["IO_OUT"], "w") as f:
            json.dump(out, f, indent=1)
    await t.check_directory()


@cocotb.test()
async def test_streaming_cost_to_the_cpus(dut):
    """Two L1Ds keep loading 12 lines (more than an L1D holds, so their misses reach the L2, where all 12 fit)
    while I/O port 0 streams ReadOnce over 64 new lines, with allocation and without (as a zero way mask). The
    lines the L1Ds had to read again from memory: some with allocation, none without. IO_OUT2 names a JSON
    file for the numbers"""
    t = Tester(dut, na_of(), 0.0)
    ws = list(range(12))
    out = {}
    for alloc in (1, 0):
        await t.reset()
        for k, ln in enumerate(ws):
            await t.access(k % 2, t.load(ln))
        reads = t.mem.reads
        t.io[0].queue += [io_agent.read(LINE0 + 200 + k, alloc=alloc) for k in range(64)]
        for _ in range(4):
            for a in (0, 1):
                for ln in ws:
                    t.submit(a, t.load(ln, 8 * a))
        await t.idle()
        cpu = t.mem.reads - reads - 64                          # every streamed line is one memory read
        out[f"alloc{alloc}"] = {"cpu_line_reads_from_memory": cpu, "cycles": t.cycle}
        dut._log.info(f"streaming with alloc {alloc}: the L1Ds read {cpu} lines again from memory")
    assert out["alloc0"]["cpu_line_reads_from_memory"] == 0, out
    assert out["alloc1"]["cpu_line_reads_from_memory"] > 0, out
    if os.environ.get("IO_OUT2"):
        with open(os.environ["IO_OUT2"], "w") as f:
            json.dump(out, f, indent=1)
    await t.check_directory()


@common.skip_when(lambda: int(os.environ["NB"]) < 2, "needs two banks")
@cocotb.test()
async def test_lr_sc_after_an_idle_bank(dut):
    """An I/O agent's LR in bank 0 ends its reservation in the other banks (bank 0 raises resv_drop for one
    cycle); bank 0 then goes idle and its clock stops (plan 6). A later LR and SC of the agent in bank 1 must
    succeed: the drop must not stay raised while bank 0 sleeps"""
    t = Tester(dut, na_of(), 0.0)
    await t.reset()
    n = t.nb
    a, b = LINE0, LINE0 + 1                          # banks 0 and 1
    for _ in range(3):
        await t.io_access(0, io_agent.atomic("lr", a, 0, n))
        await delay(dut, 30)
        await t.io_access(0, io_agent.atomic("lr", b, 0, n))
        r = await t.io_access(0, io_agent.atomic("sc", b, 0, n, 0x55))
        assert coh.word(r, 0, n) == 0, f"the SC after an LR in an idle bank failed: {coh.word(r, 0, n):#x}"
    await t.check_directory()


# (xlen, L1Ds, banks, I/O agents)
CONFIGS = [(64, 2, 1, 1), (32, 3, 2, 2), (64, 2, 2, 1)]


@pytest.mark.parametrize("xlen,na,nb,nd", CONFIGS)
def test_io_port_runner(xlen, na, nb, nd):
    """Build NA L1Ds and ND I/O agents on NB banks and run the directed races"""
    common.run("coh_tb", __file__, xlen, extra_sources=sources(),
               build_args=[f"-GNA={na}", f"-GNB={nb}", f"-GND={nd}"],
               extra_env={"NA": str(na), "NB": str(nb), "ND": str(nd)})
