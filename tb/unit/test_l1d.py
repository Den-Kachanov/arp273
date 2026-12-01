# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
l1d (rtl/cache/l1d.sv, ADR 022, plan 4.1 Task 5): the write-back MSI data cache of Sol. Built small (4 sets
x 4 ways) against coh.HomeModel (grants after random delays) and a simple uncached port; the core side is
driven like core_pipe's data port. X_SEED 1 and 2: the tag and data arrays start with different garbage.
"""

import random

import cocotb
import coh
import common
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

WAYS, SETS = 4, 4
BYTES = WAYS * SETS * coh.LINE_BYTES
RAM = 0x8000_0000
PERF = ["accesses", "hits", "misses", "writebacks", "snoops"]
ADD, SWAP = coh.ATOP["add"], coh.ATOP["swap"]


def perf(dut, name):
    return (int(dut.perf_o.value) >> (64 * (len(PERF) - 1 - PERF.index(name)))) & ((1 << 64) - 1)


def line_of(addr):
    return addr >> coh.OFF_W


class Io:
    """the uncached port: always ready, answers 1 to 3 cycles later; records every access in order"""

    def __init__(self, dut):
        self.dut, self.log, self.mem = dut, [], {}
        self.rng = random.Random(7)
        dut.io_req_ready_i.value = 1
        dut.io_rsp_valid_i.value = 0
        dut.io_rsp_data_i.value = 0
        cocotb.start_soon(self._run())

    async def _run(self):
        dut, pend, delay = self.dut, None, 0
        while True:
            await FallingEdge(dut.clk_i)
            dut.io_rsp_valid_i.value = int(pend is not None and delay == 0)
            if pend is not None and delay == 0:
                dut.io_rsp_data_i.value = pend
                pend = None
            elif pend is not None:
                delay -= 1
            dut.io_req_ready_i.value = int(pend is None)
            await RisingEdge(dut.clk_i)
            if int(dut.rst_ni.value) and pend is None and int(dut.io_req_valid_o.value) and \
                    int(dut.io_req_ready_i.value):
                a, we = int(dut.io_req_addr_o.value), int(dut.io_req_we_o.value)
                self.log.append((a, we, int(dut.io_req_wdata_o.value) if we else None))
                if we:
                    self.mem[a] = int(dut.io_req_wdata_o.value)
                pend, delay = self.mem.get(a, 0x5A5A_5A5A), self.rng.randrange(3)


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
    xlen = common.xlen()
    home = coh.HomeModel(dut, xlen)
    io = Io(dut)
    core = coh.CorePort(dut, xlen)
    for s in (dut.flush_req_i, dut.flush_abort_i, dut.online_req_i):      # the power domain (plan 6): idle
        s.value = 0
    dut.rst_ni.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk_i)
    await FallingEdge(dut.clk_i)
    dut.rst_ni.value = 1
    return home, io, core, xlen


def nbytes():
    return common.xlen() // 8


def mem_word(home, addr):
    """the word of addr as the home holds it"""
    return coh.word(home.read(line_of(addr)), addr % coh.LINE_BYTES, nbytes())


def ops(home, line=None):
    return [r["op"] for r in home.reqs if line is None or r["line"] == line]


async def wait_for(dut, cond, limit=500):
    for _ in range(limit):
        if cond():
            return
        await RisingEdge(dut.clk_i)
    raise AssertionError("condition not met")


@cocotb.test()
async def test_cold_start_all_miss(dut):
    """After reset the first access to each of 8 lines misses, whatever the arrays held"""
    home, io, core, _ = await setup(dut)
    for k in range(8):
        a = RAM + 64 * k
        assert await core.load(a) == mem_word(home, a)
    assert perf(dut, "misses") == 8 and perf(dut, "hits") == 0


@cocotb.test()
async def test_load_hit_after_miss(dut):
    """The second load of a line hits and sends nothing"""
    home, io, core, _ = await setup(dut)
    a = RAM + 0x48
    v = await core.load(a)
    assert await core.load(a) == v == mem_word(home, a)
    assert ops(home) == ["GETS"] and perf(dut, "hits") == 1 and perf(dut, "misses") == 1


@cocotb.test()
async def test_store_hit_in_m_sends_nothing(dut):
    """A store to a line in M is a hit: no request"""
    home, io, core, _ = await setup(dut)
    a = RAM + 0x80
    await core.store(a, 0x11)
    await core.store(a, 0x22)
    assert await core.load(a) == 0x22
    assert ops(home) == ["GETM"]


@cocotb.test()
async def test_store_to_s_line_upgrades(dut):
    """A store to a line in S asks for M; the home answers GrantM without data"""
    home, io, core, _ = await setup(dut)
    a = RAM + 0xC0
    await core.load(a)
    await core.store(a, 0x33)
    assert ops(home) == ["GETS", "GETM"]
    assert await core.load(a) == 0x33


@cocotb.test()
async def test_byte_lanes(dut):
    """Stores of 1, 2, 4, 8 bytes at every aligned offset; loads return the merge"""
    home, io, core, xlen = await setup(dut)
    n = nbytes()
    a = RAM + 0x100
    ref = mem_word(home, a)
    k = 0
    for size in (1, 2, 4, 8):
        if size > n:
            continue
        for off in range(0, n, size):
            k += 1
            v = (0x0102_0304_0506_0708 * k) & ((1 << (8 * size)) - 1)
            strb = ((1 << size) - 1) << off
            await core.store(a, v << (8 * off), strb)
            m = ((1 << (8 * size)) - 1) << (8 * off)
            ref = (ref & ~m) | (v << (8 * off))
            assert await core.load(a) == ref, f"size {size} offset {off}"


@cocotb.test()
async def test_set_thrash_keeps_dirty_data(dut):
    """WAYS + 1 lines of one set, written and read back three times: no dirty line is lost"""
    home, io, core, _ = await setup(dut)
    addrs = [RAM + 8 + SETS * 64 * k for k in range(WAYS + 1)]
    for rnd in range(3):
        for k, a in enumerate(addrs):
            await core.store(a, 0x1000 * (rnd + 1) + k)
        for k, a in enumerate(addrs):
            assert await core.load(a) == 0x1000 * (rnd + 1) + k, f"round {rnd} line {k}"
    for a in addrs:
        seq = ops(home, line_of(a))
        for x, y in zip(seq, seq[1:], strict=False):
            assert not (x in ("PUTM", "PUTS") and y in ("PUTM", "PUTS")), f"{a:#x}: {seq}"
    for r in home.reqs:
        if r["op"] == "PUTM":
            assert coh.word(r["data"], 8, nbytes()) >> 12 in (1, 2, 3)
    assert perf(dut, "writebacks") == ops(home).count("PUTM") > 0


@cocotb.test()
async def test_snoop_inv_recall_downgrade(dut):
    """Inv in S, Recall in M, Downgrade in M: the answers, and what the next access does"""
    home, io, core, _ = await setup(dut)
    a, b, c = RAM + 0x200, RAM + 0x240, RAM + 0x280
    await core.load(a)
    home.snoop("INV", line_of(a))
    await wait_for(dut, lambda: len(home.rsps) == 1)
    assert home.rsps[0]["op"] == "INV_ACK"
    home.state.pop(line_of(a), None)
    await core.load(a)
    assert ops(home, line_of(a)) == ["GETS", "GETS"]

    await core.load(b + SETS * 64)          # same set first: b goes to way 1
    await core.store(b, 0xB0B)
    home.snoop("RECALL", line_of(b))
    await wait_for(dut, lambda: len(home.rsps) == 2)
    r = home.rsps[1]
    assert r["op"] == "SNP_DATA" and r["dirty"] == 1 and coh.word(r["data"], 0, nbytes()) == 0xB0B
    home.state.pop(line_of(b), None)
    home.mem[line_of(b)] = r["data"]
    assert await core.load(b) == 0xB0B
    assert ops(home, line_of(b)) == ["GETM", "GETS"]
    home.rsps.clear()

    await core.store(c, 0xC0C)
    home.snoop("DOWNGRADE", line_of(c))
    await wait_for(dut, lambda: len(home.rsps) == 1)
    assert home.rsps[0]["op"] == "SNP_DATA" and coh.word(home.rsps[0]["data"], 0, nbytes()) == 0xC0C
    home.state[line_of(c)] = "S"
    home.mem[line_of(c)] = home.rsps[0]["data"]
    assert await core.load(c) == 0xC0C
    assert ops(home, line_of(c)) == ["GETM"], "the load after a downgrade must hit"
    await core.store(c, 0xC1C)
    assert ops(home, line_of(c)) == ["GETM", "GETM"]
    assert perf(dut, "snoops") == 3


@cocotb.test()
async def test_snoop_during_own_miss(dut):
    """While its own miss waits for a grant, the L1D answers a snoop to another line it holds"""
    home, io, core, _ = await setup(dut)
    a, b = RAM + 0x300, RAM + 0x340
    await core.store(b, 0xBEE)
    home.hold.add(line_of(a))
    task = cocotb.start_soon(core.load(a))
    await wait_for(dut, lambda: "GETS" in ops(home, line_of(a)))
    home.snoop("RECALL", line_of(b))
    await wait_for(dut, lambda: len(home.rsps) == 1)
    assert home.rsps[0]["op"] == "SNP_DATA" and coh.word(home.rsps[0]["data"], 0, nbytes()) == 0xBEE
    assert not task.done()
    home.release(line_of(a))
    assert await task == mem_word(home, a)


@cocotb.test()
async def test_recall_overtaking_grant_m_waits(dut):
    """Upgrade S -> M waiting for GrantM while a Recall of that line arrives first (an interconnect that lets
    SNP overtake GNT): the L1D must answer after its grant, with the store, not drop the line"""
    home, io, core, _ = await setup(dut)
    a = RAM + 0x600
    await core.load(a)
    home.hold.add(line_of(a))
    task = cocotb.start_soon(core.store(a, 0x5A5A))
    await wait_for(dut, lambda: ops(home, line_of(a)) == ["GETS", "GETM"])
    home.snoop("RECALL", line_of(a))
    for _ in range(20):
        await RisingEdge(dut.clk_i)
    assert not home.rsps, "the L1D answered a Recall while its GrantM was still on the way"
    home.release(line_of(a))
    await task
    await wait_for(dut, lambda: len(home.rsps) == 1)
    r = home.rsps[0]
    assert r["op"] == "SNP_DATA" and coh.word(r["data"], 0, nbytes()) == 0x5A5A


@cocotb.test()
async def test_snoop_to_line_in_writeback(dut):
    """A Recall of the dirty victim while its PutM waits for PutAck is answered from the write-back buffer"""
    home, io, core, _ = await setup(dut)
    addrs = [RAM + SETS * 64 * k for k in range(WAYS + 1)]
    for k, a in enumerate(addrs[:WAYS]):
        await core.store(a, 0x700 + k)
    home.hold.update(line_of(a) for a in addrs[:WAYS])
    task = cocotb.start_soon(core.store(addrs[WAYS], 0x7FF))
    await wait_for(dut, lambda: "PUTM" in ops(home))
    victim = next(r for r in home.reqs if r["op"] == "PUTM")
    home.snoop("RECALL", victim["line"])
    await wait_for(dut, lambda: len(home.rsps) == 1)
    r = home.rsps[0]
    assert r["op"] == "SNP_DATA" and r["dirty"] == 1 and r["data"] == victim["data"]
    home.release(victim["line"])
    await task
    assert await core.load(addrs[WAYS]) == 0x7FF


LR, SC = coh.ATOP["lr"], coh.ATOP["sc"]
HOLD = 64                               # the l1d's LR_HOLD (default)


async def amo(core, a, op, value=0):
    n = nbytes()
    return await core.access(a, we=int(op != LR), wstrb=(1 << n) - 1, wdata=value, amo=1, atop=op)


@cocotb.test()
async def test_amo_after_own_store(dut):
    """An AMO to a line the L1D holds in M runs in the L1D: no message, the old value, the new one stored"""
    home, io, core, xlen = await setup(dut)
    a = RAM + 0x400
    await core.store(a, 41)
    assert await amo(core, a, ADD, 1) == 41
    assert await core.load(a) == 42
    assert ops(home) == ["GETM"], "only the store's miss goes to the home"


@cocotb.test()
async def test_amo_not_in_m_runs_in_the_home(dut):
    """An AMO to a missing line goes to the home as an atomic (a far atomic, nothing allocated); one to a line in
    S gives the line up first (PutS); the L1D answers the home's old value"""
    home, io, core, xlen = await setup(dut)
    a, b = RAM + 0x480, RAM + 0x4C0
    old = mem_word(home, a)
    assert await amo(core, a, SWAP, 5) == old
    assert ops(home) == ["ATOMIC"]
    assert await core.load(a) == 5
    v = await core.load(b)
    assert await amo(core, b, ADD, 3) == v
    assert await core.load(b) == (v + 3) & ((1 << xlen) - 1)
    assert ops(home) == ["ATOMIC", "GETS", "GETS", "PUTS", "ATOMIC", "GETS"]


@cocotb.test()
async def test_snoop_to_a_far_amos_line_is_answered(dut):
    """An AMO to a line in S gives it up (PutS) and runs in the home. An Inv of that line, from a transaction the
    home ordered before the PutS, arrives while the AMO waits: the L1D answers it at once from the write-back
    buffer, which keeps the line until PutAck (the AMO's grant can only come after that transaction)"""
    home, io, core, xlen = await setup(dut)
    b = RAM + 0x7C0
    await core.load(b)
    home.hold.add(line_of(b))
    task = cocotb.start_soon(amo(core, b, ADD, 3))
    await wait_for(dut, lambda: ops(home, line_of(b))[-2:] == ["PUTS", "ATOMIC"])
    home.snoop("INV", line_of(b))
    await wait_for(dut, lambda: len(home.rsps) == 1, limit=40)
    assert home.rsps[0]["op"] == "INV_ACK"
    home.release(line_of(b))
    await task


@cocotb.test()
async def test_lr_sc_upgrade_a_line_in_s(dut):
    """LR to a line in S upgrades it (GetM) and runs in the L1D; the SC stores"""
    home, io, core, xlen = await setup(dut)
    a = RAM + 0x4C0 + 0x100
    v = await core.load(a)
    assert await amo(core, a, LR) == v
    assert await amo(core, a, SC, 11) == 0
    assert await core.load(a) == 11
    assert ops(home) == ["GETS", "GETM"]


@cocotb.test()
async def test_lr_sc_in_the_l1d(dut):
    """LR fetches the line in M; SC after it stores and answers 0; a second SC fails (1) and stores nothing"""
    home, io, core, xlen = await setup(dut)
    a = RAM + 0x440
    assert await amo(core, a, LR) == mem_word(home, a)
    assert await amo(core, a, SC, 7) == 0
    assert await core.load(a) == 7
    assert await amo(core, a, SC, 9) == 1, "no reservation after an SC"
    assert await core.load(a) == 7
    assert ops(home) == ["GETM"]


@cocotb.test()
async def test_sc_fails_after_the_line_was_taken(dut):
    """After an LR the line is recalled (after the hold): the SC answers 1 without a message"""
    home, io, core, xlen = await setup(dut)
    a = RAM + 0x500
    await amo(core, a, LR)
    home.snoop("RECALL", line_of(a))
    await wait_for(dut, lambda: len(home.rsps) == 1, limit=HOLD + 50)
    n = len(home.reqs)
    assert await amo(core, a, SC, 3) == 1
    assert len(home.reqs) == n, "a failing SC sends nothing"
    assert await core.load(a) == mem_word(home, a)


@cocotb.test()
async def test_sc_fails_after_its_line_was_evicted(dut):
    """LR, then loads that evict the line from its set: the reservation leaves with the line, the SC answers 1"""
    home, io, core, xlen = await setup(dut)
    a = RAM + 0x700
    await amo(core, a, LR)
    for k in range(1, WAYS + 1):                   # the same set, WAYS other lines
        await core.load(a + k * SETS * coh.LINE_BYTES)
    assert "PUTM" in ops(home), "the reserved line was evicted"
    assert await amo(core, a, SC, 3) == 1
    assert await core.load(a) == mem_word(home, a)


@cocotb.test()
async def test_lr_holds_the_line_until_sc(dut):
    """A Recall right after an LR waits for the SC (forward progress); the SC succeeds and the Recall gets its data"""
    home, io, core, xlen = await setup(dut)
    a = RAM + 0x540
    await amo(core, a, LR)
    home.snoop("RECALL", line_of(a))
    for _ in range(10):
        await RisingEdge(dut.clk_i)
    assert not home.rsps, "the Recall was answered inside the LR's hold"
    assert await amo(core, a, SC, 0x55) == 0
    await wait_for(dut, lambda: len(home.rsps) == 1)
    r = home.rsps[0]
    assert r["op"] == "SNP_DATA" and coh.word(r["data"], a % coh.LINE_BYTES, nbytes()) == 0x55


@cocotb.test()
async def test_lr_hold_ends(dut):
    """Without an SC the hold ends after LR_HOLD cycles and the Recall is answered"""
    home, io, core, xlen = await setup(dut)
    a = RAM + 0x580
    await amo(core, a, LR)
    home.snoop("RECALL", line_of(a))
    for _ in range(HOLD - 8):
        await RisingEdge(dut.clk_i)
    assert not home.rsps
    await wait_for(dut, lambda: len(home.rsps) == 1, limit=40)
    assert await core.load(RAM + 0x5C0) is not None, "the core side works after the hold"


@cocotb.test()
async def test_lr_spin_does_not_starve_a_snoop(dut):
    """LRs one after another (a spin on a taken lock) neither extend the hold nor start a new one while a snoop
    waits: the Recall is answered within LR_HOLD cycles of the first LR"""
    home, io, core, xlen = await setup(dut)
    a = RAM + 0x600
    await amo(core, a, LR)
    home.snoop("RECALL", line_of(a))
    lrs = 0
    while not home.rsps and lrs < 40:      # 40 LRs take well over LR_HOLD cycles
        await amo(core, a, LR)
        lrs += 1
    assert home.rsps, f"the Recall still waits after {lrs} LRs"


@cocotb.test()
async def test_uncached_in_order(dut):
    """Devices below 0x8000_0000 go to io in program order; RAM goes through REQ"""
    home, io, core, _ = await setup(dut)
    await core.store(0x1000_0000, 0x41)
    v = await core.load(0x0200_BFF8)
    await core.store(RAM + 0x500, 0x99)
    assert [x[:2] for x in io.log] == [(0x1000_0000, 1), (0x0200_BFF8, 0)]
    assert v == 0x5A5A_5A5A and ops(home) == ["GETM"]
    assert await core.access(0x1000_0008, we=1, wstrb=0xF, wdata=3, amo=1, atop=SWAP) is not None
    assert io.log[-1][:2] == (0x1000_0008, 1), "an atomic to a device is a plain access on io"


async def stream(dut, reqs, limit=3000):
    """
    Requests offered back to back, as core_pipe does: the next one is offered from the cycle after the previous
    was taken (the L1D takes it at the earliest in the cycle that answers the previous one). reqs: tuples
    (addr, we, wstrb, wdata). Returns the responses in order and the cycles from the first offer to the last answer
    """
    n = nbytes()
    rsps, i = [], 0
    await FallingEdge(dut.clk_i)
    for cyc in range(limit):
        if i < len(reqs):
            addr, we, wstrb, wdata = reqs[i]
            dut.core_req_valid_i.value = 1
            dut.core_req_addr_i.value = addr
            dut.core_req_we_i.value = we
            dut.core_req_wstrb_i.value = wstrb if we else (1 << n) - 1
            dut.core_req_wdata_i.value = wdata
        else:
            dut.core_req_valid_i.value = 0
        await RisingEdge(dut.clk_i)
        if i < len(reqs) and int(dut.core_req_ready_o.value):
            i += 1
        if int(dut.core_rsp_valid_o.value):
            rsps.append(int(dut.core_rsp_data_o.value))
        await FallingEdge(dut.clk_i)
        if len(rsps) == len(reqs):
            dut.core_req_valid_i.value = 0
            return rsps, cyc + 1
    raise AssertionError(f"{len(rsps)} of {len(reqs)} answered")


def st(addr, data, wstrb=None):
    return (addr, 1, (1 << nbytes()) - 1 if wstrb is None else wstrb, data)


def ld(addr):
    return (addr, 0, 0, 0)


@cocotb.test()
async def test_hits_back_to_back(dut):
    """
    Store and load hits to a line in M, back to back: one cycle each (a store hit used to take two). A load of
    the word a store just left in the store buffer reads the new bytes merged with the old ones (ADR 025)
    """
    home, io, core, _ = await setup(dut)
    n = nbytes()
    a = RAM + 0x600
    await core.store(a, 0x1111_1111)
    await core.store(a + n, 0x2222_2222)
    reqs = [st(a, 0x33, 0x1), ld(a), st(a + n, 0x4444, 0x3), ld(a + n), ld(a), st(a, 0x5500, 0x2), ld(a),
            st(a + 2 * n, 7), st(a + 2 * n, 8, 0x1), ld(a + 2 * n)]
    rsps, cycles = await stream(dut, reqs)
    loads = [r for r, q in zip(rsps, reqs, strict=True) if not q[1]]
    assert loads == [0x1111_1133, 0x2222_4444, 0x1111_1133, 0x1111_5533, 8]
    assert cycles <= len(reqs) + 2, f"{cycles} cycles for {len(reqs)} hits"
    assert ops(home) == ["GETM"] and perf(dut, "hits") == len(reqs) + 1


@cocotb.test()
async def test_buffered_word_of_the_victim(dut):
    """
    The store buffer holds a word of the line that the next miss evicts (loads kept the buffer from being
    written): the PutM must carry that word
    """
    home, io, core, _ = await setup(dut)
    lines = [RAM + 8 + SETS * 64 * k for k in range(WAYS + 1)]
    await core.store(lines[0], 0x100)
    for a in lines[1:WAYS]:
        await core.load(a)
    # the pseudo-LRU victim of the set is line 0 again after the store to it and loads of lines 1 and 2
    rsps, _ = await stream(dut, [st(lines[0], 0x7E57), ld(lines[1]), ld(lines[2]), ld(lines[WAYS])])
    assert rsps[3] == mem_word(home, lines[WAYS])
    puts = [r for r in home.reqs if r["op"] == "PUTM" and r["line"] == line_of(lines[0])]
    assert len(puts) == 1 and coh.word(puts[0]["data"], 8, nbytes()) == 0x7E57
    assert await core.load(lines[0]) == 0x7E57


@cocotb.test()
async def test_snoop_waits_for_the_store_buffer(dut):
    """A Recall of the line whose word sits in the store buffer is answered with that word"""
    home, io, core, _ = await setup(dut)
    a, b = RAM + 0x700, RAM + 0x740
    await core.store(a, 0x1)
    await core.load(b)
    task = cocotb.start_soon(stream(dut, [st(a, 0xA11CE), ld(b), ld(b), ld(b), ld(b), ld(b)]))
    await wait_for(dut, lambda: int(dut.sb_valid_q.value) == 1)
    home.snoop("RECALL", line_of(a))
    await wait_for(dut, lambda: len(home.rsps) == 1)
    r = home.rsps[0]
    assert r["op"] == "SNP_DATA" and coh.word(r["data"], 0, nbytes()) == 0xA11CE
    rsps, _ = await task
    assert rsps[1:] == [mem_word(home, b)] * 5
    home.state.pop(line_of(a), None)
    home.mem[line_of(a)] = r["data"]
    assert await core.load(a) == 0xA11CE


@cocotb.test()
async def test_random_back_to_back(dut):
    """Random loads and stores over 3 sets x 6 lines, back to back, against a byte model of memory"""
    home, io, core, _ = await setup(dut)
    n = nbytes()
    rng = random.Random(25)
    ref = {}
    lines = [RAM + 64 * (s + SETS * k) for s in range(3) for k in range(6)]

    def ref_word(addr):
        return sum(ref.get(addr + b, (mem_word(home, addr) >> (8 * b)) & 0xFF) << (8 * b) for b in range(n))

    for _ in range(12):
        reqs, want = [], []
        for _ in range(30):
            addr = rng.choice(lines) + n * rng.randrange(64 // n)
            if rng.random() < 0.45:
                wstrb, data = rng.randrange(1, 1 << n), rng.getrandbits(8 * n)
                reqs.append(st(addr, data, wstrb))
                want.append(None)
                for b in range(n):
                    if wstrb >> b & 1:
                        ref[addr + b] = (data >> (8 * b)) & 0xFF
            else:
                reqs.append(ld(addr))
                want.append(ref_word(addr))
        rsps, _ = await stream(dut, reqs)
        for k, (r, w) in enumerate(zip(rsps, want, strict=True)):
            assert w is None or r == w, f"request {k} {reqs[k][0]:#x}: {r:#x} != {w:#x}"


@pytest.mark.parametrize("x_seed", ["1", "2"])
@pytest.mark.parametrize("xlen", common.XLENS)
def test_l1d_runner(xlen, x_seed, monkeypatch):
    """Build a 4-set x 4-way L1D and run the cocotb tests"""
    monkeypatch.setenv("X_SEED", x_seed)
    common.run("l1d", __file__, xlen, extra_sources=[str(common.source("sram"))],
               build_args=[f"-GWAYS={WAYS}", f"-GBYTES={BYTES}"])
