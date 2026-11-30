# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
The random coherence tester (plan 4.2 Task 1): NA L1Ds, the crossbar and one L2 bank (tb/rtl/coh_tb.sv),
the L2 small enough (32 lines) that the 36 lines in use force inclusive back-invalidations, the L1Ds small
(4 sets x 2 ways). Every request is checked against a shadow memory in the cycle it takes effect
(coh_check.py), every response against what its request saw; SWMR is checked every cycle and the directory
against the L1Ds at the end (both in coh_tb.sv); a watchdog fails a request without an answer.

COH_SEEDS (default "1-2") and COH_OPS (default 3000 per agent) set the size of the random runs; the plan's
full run is COH_SEEDS=1-20 COH_OPS=20000.
"""

import os
import random

import cocotb
import coh
import coh_check
import common
import pytest
from cocotb.clock import Clock
from cocotb.triggers import Event, FallingEdge, RisingEdge

RAM = 0x8000_0000
L1_SETS, L1_WAYS = 4, 2
HOT = [0, 4, 1, 5]                             # 4 hot lines in 2 sets of the L1D (line = set + 4 * tag)
COLD = list(range(8, 40))                      # 32 cold lines
WATCHDOG = 10_000
AMOS = ["add", "swap", "xor", "or", "and", "min", "max", "minu", "maxu"]


def seeds():
    lo, _, hi = os.environ.get("COH_SEEDS", "1-2").partition("-")
    return range(int(lo), int(hi or lo) + 1)


class Op:
    def __init__(self, kind, addr, wstrb=0, wdata=0, atop=None):
        self.kind, self.addr, self.wstrb, self.wdata, self.atop = kind, addr, wstrb, wdata, atop
        self.done, self.rsp, self.seen = Event(), None, None
        self.since = None                      # first offered, then accepted (the watchdog)


class Tester:
    """drives the NA flattened core ports, watches pf_kind/pf_data and the responses, and checks"""

    def __init__(self, dut, na, stall, seed=1):
        self.dut, self.na, self.xlen = dut, na, common.xlen()
        self.nb = self.xlen // 8
        self.chk = coh_check.ShadowChecker(self.xlen)
        self.queue = [[] for _ in range(na)]   # ops not yet accepted
        self.flight = [[] for _ in range(na)]  # accepted: waiting to take effect / to answer
        self.gap = [0] * na
        self.rng = random.Random(seed)
        self.cycle = 0
        self.mem = coh.LineMemory(dut, stall=stall, seed=seed)
        for s in ("valid", "addr", "we", "wstrb", "wdata", "amo", "atop"):
            getattr(dut, f"core_req_{s}_i").value = 0
        dut.dir_check_i.value = 0
        dut.rst_ni.value = 0
        cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
        self.task = cocotb.start_soon(self._run())

    async def reset(self, seed=1):
        """a reset; the memory below the L2 and the shadow start again from the pattern"""
        assert not any(self.queue) and not any(self.flight)
        await FallingEdge(self.dut.clk_i)
        self.dut.rst_ni.value = 0
        self.chk = coh_check.ShadowChecker(self.xlen)
        self.mem.data.clear()
        self.rng = random.Random(seed)
        for _ in range(3):
            await RisingEdge(self.dut.clk_i)
        await FallingEdge(self.dut.clk_i)
        self.dut.rst_ni.value = 1

    def submit(self, agent, op):
        self.queue[agent].append(op)
        return op

    async def access(self, agent, op):
        self.submit(agent, op)
        await op.done.wait()
        return op.rsp

    def _field(self, v, a, w):
        return (v >> (a * w)) & ((1 << w) - 1)

    async def _run(self):
        dut, X, S = self.dut, self.xlen, self.nb
        await FallingEdge(dut.clk_i)
        while True:
            # drive: the head of each queue (a new request may be offered in the cycle the last one is looked up)
            valid = addr = we = wstrb = wdata = amo = atop = 0
            for a in range(self.na):
                if self.queue[a] and self.gap[a] == 0:
                    op = self.queue[a][0]
                    valid |= 1 << a
                    addr |= op.addr << (a * X)
                    we |= int(op.kind == "store") << a
                    wstrb |= (op.wstrb if op.kind != "load" else (1 << S) - 1) << (a * S)
                    wdata |= op.wdata << (a * X)
                    amo |= int(op.kind == "amo") << a
                    atop |= (coh.ATOP[op.atop] if op.kind == "amo" else 0) << (a * 5)
            dut.core_req_valid_i.value = valid
            dut.core_req_addr_i.value = addr
            dut.core_req_we_i.value = we
            dut.core_req_wstrb_i.value = wstrb
            dut.core_req_wdata_i.value = wdata
            dut.core_req_amo_i.value = amo
            dut.core_req_atop_i.value = atop
            await RisingEdge(dut.clk_i)
            self.cycle += 1
            if self.cycle % 100_000 == 0:
                dut._log.info(f"cycle {self.cycle}: {self.chk.counts}, queued {[len(q) for q in self.queue]}")
            if int(dut.rst_ni.value):
                self._sample(valid)
            await FallingEdge(dut.clk_i)

    def _sample(self, valid):
        dut, X = self.dut, self.xlen
        ready = int(dut.core_req_ready_o.value)
        rspv = int(dut.core_rsp_valid_o.value)
        rspd = int(dut.core_rsp_data_o.value)
        kinds = int(dut.pf_kind_o.value)
        pdata = int(dut.pf_data_o.value)
        assert not int(dut.swmr_err_o.value), f"cycle {self.cycle}: SWMR broken"
        # effects first: stores before loads in one cycle cannot meet on a line (SWMR), so the order is free
        for a in range(self.na):
            k = self._field(kinds, a, 2)
            if not k:
                continue
            pend = [o for o in self.flight[a] if o.seen is None]
            assert pend, f"cycle {self.cycle}: agent {a} took effect with nothing in flight"
            op = pend[0]
            want = {"load": 1, "store": 2, "amo": 3}[op.kind]
            assert k == want, f"cycle {self.cycle}: agent {a} effect {k} for a {op.kind} of {op.addr:#x}"
            d = self._field(pdata, a, X)
            op.seen = d
            if op.kind == "load":
                self.chk.on_load_done(self.cycle, a, op.addr, d)
            elif op.kind == "store":
                self.chk.on_store_done(self.cycle, a, op.addr, op.wdata, op.wstrb)
            else:
                self.chk.on_atomic_done(self.cycle, a, op.atop, op.addr, op.wdata, op.wstrb, d)
        for a in range(self.na):
            if (rspv >> a) & 1:
                assert self.flight[a], f"cycle {self.cycle}: agent {a} answered with nothing in flight"
                op = self.flight[a].pop(0)
                assert op.seen is not None, f"cycle {self.cycle}: agent {a} answered {op.addr:#x} before it took effect"
                d = self._field(rspd, a, X)
                if op.kind != "store":
                    assert d == op.seen, f"cycle {self.cycle}: agent {a} answered {d:#x}, it saw {op.seen:#x}"
                op.rsp = d
                op.done.set()
            if (valid >> a) & 1 and (ready >> a) & 1:
                op = self.queue[a].pop(0)
                op.since = self.cycle
                self.flight[a].append(op)
                self.gap[a] = self.rng.choice([0, 0, 0, 1, 2])
            elif self.gap[a]:
                self.gap[a] -= 1
            for op in self.flight[a][:1] + self.queue[a][:1]:
                if op.since is None:
                    op.since = self.cycle
                assert self.cycle - op.since < WATCHDOG, \
                    f"watchdog: agent {a} {op.kind} {op.addr:#x} not done after {WATCHDOG} cycles"

    async def idle(self):
        """until every request has its answer (the watchdog in _sample fails one that hangs)"""
        while any(self.queue) or any(self.flight):
            await RisingEdge(self.dut.clk_i)

    async def check_directory(self):
        """at quiescence: the home's sharers and owner equal the L1D states"""
        await self.idle()
        for _ in range(200):
            await RisingEdge(self.dut.clk_i)
        await FallingEdge(self.dut.clk_i)
        self.dut.dir_check_i.value = 1
        await FallingEdge(self.dut.clk_i)
        self.dut.dir_check_i.value = 0
        await RisingEdge(self.dut.clk_i)
        assert not int(self.dut.dir_err_o.value), "the directory disagrees with the L1Ds (or inclusion broken)"
        assert not int(self.dut.swmr_err_o.value), "SWMR broken"

    # ------------------------------------------------------------------ requests
    def addr(self, line, off):
        return RAM + line * coh.LINE_BYTES + off

    def lanes(self, off, n):
        return ((1 << n) - 1) << (off % self.nb)

    def load(self, line, off=0):
        return Op("load", self.addr(line, off & ~(self.nb - 1)))

    def store(self, line, off, n, value):
        a = self.addr(line, off)
        return Op("store", a & ~(self.nb - 1), self.lanes(off, n), (value & ((1 << (8 * n)) - 1)) << (8 * (off % self.nb)))

    def atomic(self, name, line, off, n, value=0):
        a = self.addr(line, off)
        return Op("amo", a & ~(self.nb - 1) | (off % self.nb), self.lanes(off, n),
                  (value & ((1 << (8 * n)) - 1)) << (8 * (off % self.nb)), name)

    def random_ops(self, rng, count):
        ops = []
        while len(ops) < count:
            line = rng.choice(HOT) if rng.random() < 0.7 else rng.choice(COLD)
            # two hot words per line (true sharing), any word now and then (false sharing)
            word = rng.choice([0, 1]) if rng.random() < 0.8 else rng.randrange(coh.LINE_BYTES // 8)
            r = rng.random()
            if r < 0.40:
                ops.append(self.load(line, 8 * word + rng.choice([0, 4])))
            elif r < 0.75:
                n = rng.choice([1, 2, 4, 8] if self.nb == 8 else [1, 2, 4])
                off = 8 * word + rng.randrange(0, 8, n) if n < 8 else 8 * word
                ops.append(self.store(line, off, n, rng.getrandbits(64)))
            else:
                n = rng.choice([4, 8] if self.nb == 8 else [4])
                off = 8 * word + (rng.choice([0, 4]) if n == 4 else 0)
                if r < 0.88:
                    ops.append(self.atomic(rng.choice(AMOS), line, off, n, rng.getrandbits(64)))
                elif r < 0.90:
                    # an SC without its LR (or after another access): must fail
                    ops.append(self.atomic("sc", line, off, n, rng.getrandbits(64)))
                else:
                    ops.append(self.atomic("lr", line, off, n))
                    if rng.random() < 0.8:
                        ops.append(self.atomic("sc", line, off, n, rng.getrandbits(64)))
        return ops


def na_of():
    return int(os.environ["NA"])


def stall_of():
    return float(os.environ.get("COH_STALL", "0"))


@cocotb.test()
async def test_random_traffic(dut):
    """Random loads, stores of 1/2/4/8 bytes, AMOs and LR/SC from every agent on 4 hot and 32 cold lines"""
    n_ops = int(os.environ.get("COH_OPS", "3000"))
    t = None
    for seed in seeds():
        if t is None:
            t = Tester(dut, na_of(), stall_of(), seed)
        await t.reset(seed)
        rng = random.Random(seed * 100 + na_of())
        for a in range(t.na):
            for op in t.random_ops(rng, n_ops):
                t.submit(a, op)
        await t.check_directory()
        c = t.chk.counts
        assert c["load"] and c["store"] and c["amo"] and c["lr"] and c["sc_ok"] and c["sc_fail"], c
        dut._log.info(f"seed {seed}: {c}")


async def lock(t, a, line, iters, counter_line):
    """an LR/SC spin lock on word 0 of line; the critical section increments word 1 of counter_line"""
    taken = tries = 0
    while taken < iters:
        tries += 1
        assert tries < 200 * iters, f"agent {a}: {taken} of {iters} acquisitions after {tries} tries (livelock)"
        v = await t.access(a, t.atomic("lr", line, 0, 4))
        if v & 0xFFFF_FFFF:
            continue
        if await t.access(a, t.atomic("sc", line, 0, 4, 1)) & 0xFFFF_FFFF:
            continue
        c = await t.access(a, t.load(counter_line, 8))
        await t.access(a, t.store(counter_line, 8, 4, (c & 0xFFFF_FFFF) + 1))
        await t.access(a, t.store(line, 0, 4, 0))
        taken += 1


# Agent 2's stores to the lock's line, back to back. With LR/SC in the home this kept every SC failing
# (measured 30.11.2026: 0 acquisitions in 8000 tries); an LR in the L1D holds its line until the SC
# (ADR 026), so the locks progress however often agent 2 stores
NOISE_GAP = 0


@cocotb.test()
async def test_false_sharing_lock(dut):
    """Agents 0 and 1 run an LR/SC lock while agent 2 stores to the other half of the same line"""
    if na_of() < 3:
        return
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    line = HOT[0]
    await t.access(0, t.store(line, 0, 4, 0))
    await t.access(0, t.store(line, 8, 4, 0))
    stop = [False]

    async def noise():
        k = 0
        while not stop[0]:
            await t.access(2, t.store(line, 32 + 8 * (k % 4), 4, k))
            for _ in range(NOISE_GAP):
                await RisingEdge(dut.clk_i)
            k += 1

    nz = cocotb.start_soon(noise())
    iters = 40
    l0 = cocotb.start_soon(lock(t, 0, line, iters, line))
    l1 = cocotb.start_soon(lock(t, 1, line, iters, line))
    await l0
    await l1
    stop[0] = True
    await nz
    got = await t.access(0, t.load(line, 8)) & 0xFFFF_FFFF
    assert got == 2 * iters, f"counter {got}, acquisitions {2 * iters}"
    await t.check_directory()


@cocotb.test()
async def test_putm_snoop_race(dut):
    """Agent 0 evicts line A in M (PutM) while agent 1 stores to A (Recall to agent 0): delays 0-5 both ways"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    a_line = HOT[0]                             # set 0; lines 8, 12 and 16 also map to set 0
    races = 0
    for k, d in enumerate([*range(6), *range(-5, 0)]):
        await t.access(0, t.store(a_line, 0, 4, 0x100 + k))
        await t.access(0, t.load(8))           # set 0 full: A and line 8
        # the next miss in set 0 evicts the older line, A
        wb0 = int(dut.wb_snoops_o.value)
        if d >= 0:
            t.submit(0, t.load(12))
            for _ in range(d):
                await RisingEdge(dut.clk_i)
            op = t.submit(1, t.store(a_line, 4, 4, 0x200 + k))
        else:
            op = t.submit(1, t.store(a_line, 4, 4, 0x200 + k))
            for _ in range(-d):
                await RisingEdge(dut.clk_i)
            t.submit(0, t.load(12))
        await op.done.wait()
        await t.idle()
        races += int(dut.wb_snoops_o.value) - wb0
        v = await t.access(1, t.load(a_line, 0))
        assert v & 0xFFFF_FFFF == 0x100 + k, f"delay {d}: the data of agent 0's PutM were lost: {v:#x}"
        await t.access(1, t.load(16))          # make room for the next round
        await t.access(1, t.load(20))
    await t.check_directory()
    assert races > 0, "no snoop met a line in a write-back buffer: the race was never exercised"


@cocotb.test()
async def test_reservation_cleared_by_other(dut):
    """LR by agent 0, a store by agent 1 to the same line, SC by agent 0 fails and writes nothing"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    line = HOT[1]
    await t.access(0, t.atomic("lr", line, 0, 4))
    await t.access(1, t.store(line, 16, 4, 0x77))
    r = await t.access(0, t.atomic("sc", line, 0, 4, 0x55))
    assert r & 0xFFFF_FFFF == 1, f"SC answered {r:#x}"
    assert await t.access(1, t.load(line, 0)) & 0xFFFF_FFFF != 0x55
    await t.check_directory()


@cocotb.test()
async def test_reservation_kept_by_own_store(dut):
    """LR by agent 0, its own store to the same line, SC by agent 0 succeeds"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    line = HOT[2]
    await t.access(0, t.atomic("lr", line, 0, 4))
    await t.access(0, t.store(line, 16, 4, 0x77))
    r = await t.access(0, t.atomic("sc", line, 0, 4, 0x55))
    assert r & 0xFFFF_FFFF == 0, f"SC answered {r:#x}"
    assert await t.access(1, t.load(line, 0)) & 0xFFFF_FFFF == 0x55
    await t.check_directory()


def sources():
    return [str(common.source(m)) for m in ("sram", "l1d", "xbar_route", "xbar", "l2_bank")]


@pytest.mark.parametrize("stall", ["0", "0.3"])
@pytest.mark.parametrize("na", [2, 3, 4])
@pytest.mark.parametrize("xlen", common.XLENS)
def test_coherence_runner(xlen, na, stall):
    """Build NA L1Ds (4 sets x 2 ways) on a 32-line L2 bank and run the tester"""
    common.run("coh_tb", __file__, xlen, extra_sources=sources(), build_args=[f"-GNA={na}"],
               extra_env={"NA": str(na), "COH_STALL": stall})
