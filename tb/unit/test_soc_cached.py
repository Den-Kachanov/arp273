# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
The SoC with caches (rtl/soc/soc_top.sv, ADR 022, plans 4.1 Task 7 and 4.2 Task 2): Sol harts with their L1I
and L1D, the crossbar and one L2 bank, the CLINT on the uncached path. Built with small caches (L1 1 KiB, L2
2 KiB) so that a short program evicts lines from both levels, once with one hart and once with two. The line
memory and the uncached port are modelled here; the memory stalls at random in the slow runs. With two harts
the cases of test_soc.py (the cacheless SoC) run here too, and a snoop meets a hart sleeping in WFI.
"""

import os
import random

import asm
import cocotb
import coh
import common
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer
from test_core import BASE, CONFIGS, FENCE_I, MODULES, Memory
from test_soc import HART1, case_ipi_and_timers, case_reservation, case_shared_counter, program

LINE = 64
DATA = 0x1000           # data, from BASE (x30 points there)
TOHOST = 0x2000
UART = 0x1000_0000
SMALL = {"L1I_BYTES": 1024, "L1D_BYTES": 1024, "L2_BYTES": 2048, "L2_WAYS": 4}
MEMS = ((0.0, 1), (0.3, 2))


def li(rd, value):
    hi = (value + 0x800) >> 12
    return [asm.lui(rd, hi & 0xFFFFF), asm.addi(rd, rd, value - (hi << 12))]


def nharts():
    return int(os.environ.get("NHARTS", "1"))


class Run:
    """the outside of the SoC: a line memory and the uncached port; the commit trace of every hart"""

    def __init__(self, dut, words, stall, seed):
        self.dut, self.mem, self.stall = dut, Memory(words), stall
        self.rng = random.Random(seed)
        self.traces = [[] for _ in range(nharts())]
        self.trace = self.traces[0]
        self.io, self.line_writes = [], []
        self.reads = 0

    def line(self, la):
        return sum(self.mem.bytes.get(la * LINE + k, 0) << (8 * k) for k in range(LINE))

    async def run(self, stop, max_cycles=40000):
        dut, X = self.dut, common.xlen()
        cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
        dut.rst_ni.value = 0
        dut.tick_i.value = 1
        dut.irq_meip_i.value = 0
        for s in (dut.mem_l_req_ready_i, dut.mem_l_rsp_valid_i, dut.mem_l_rsp_data_i, dut.io_req_ready_i,
                  dut.io_rsp_valid_i, dut.io_rsp_data_i, dut.dma_req_valid_i, dut.dma_req_i):
            s.value = 0
        dut.dma_gnt_ready_i.value = 1
        for _ in range(3):
            await RisingEdge(dut.clk_i)
        await FallingEdge(dut.clk_i)
        dut.rst_ni.value = 1
        lines, io = [], None
        for cycle in range(max_cycles):
            dut.mem_l_req_ready_i.value = int(self.rng.random() >= self.stall)
            dut.io_req_ready_i.value = int(io is None and self.rng.random() >= self.stall)
            due = bool(lines) and lines[0][0] <= cycle
            dut.mem_l_rsp_valid_i.value = int(due)
            dut.mem_l_rsp_data_i.value = lines[0][1] if due else 0
            due_io = io is not None and io[0] <= cycle
            dut.io_rsp_valid_i.value = int(due_io)
            dut.io_rsp_data_i.value = io[1] if due_io else 0
            await Timer(1, "ns")
            traps = int(dut.trap_o.value)
            if traps & 1:
                self.cycles = cycle
                return int(dut.commit_pc_o.value) & ((1 << X) - 1)
            assert not traps, f"cycle {cycle}: a hart other than 0 trapped"
            if due:
                lines.pop(0)
            if due_io:
                io = None
            lat = 1 + (self.rng.randrange(4) if self.stall else 0)
            if int(dut.mem_l_req_valid_o.value) and int(dut.mem_l_req_ready_i.value):
                la = int(dut.mem_l_req_line_o.value)
                after = max([cycle] + [d for d, _ in lines])
                if int(dut.mem_l_req_we_o.value):
                    data = int(dut.mem_l_req_data_o.value)
                    for k in range(LINE):
                        self.mem.bytes[la * LINE + k] = (data >> (8 * k)) & 0xFF
                    self.line_writes.append(la)
                    lines.append((after + lat, 0))
                else:
                    self.reads += 1
                    lines.append((after + lat, self.line(la)))
            if int(dut.io_req_valid_o.value) and int(dut.io_req_ready_i.value):
                a, we = int(dut.io_req_addr_o.value), int(dut.io_req_we_o.value)
                self.io.append((a, we, int(dut.io_req_wdata_o.value) if we else None))
                io = (cycle + lat, 0)
            valid = int(dut.commit_valid_o.value)
            for h in range(len(self.traces)):
                if not (valid >> h) & 1:
                    continue
                m = (1 << X) - 1
                c = {"pc": (int(dut.commit_pc_o.value) >> (h * X)) & m, "we": (int(dut.commit_we_o.value) >> h) & 1,
                     "rd": (int(dut.commit_rd_o.value) >> (5 * h)) & 31,
                     "data": (int(dut.commit_data_o.value) >> (h * X)) & m,
                     "st": (int(dut.commit_mem_we_o.value) >> h) & 1,
                     "addr": (int(dut.commit_mem_addr_o.value) >> (h * X)) & m,
                     "wdata": (int(dut.commit_mem_wdata_o.value) >> (h * X)) & m}
                self.traces[h].append(c)
                if h == 0 and stop(c):
                    self.cycles = cycle
                    return None
            await FallingEdge(dut.clk_i)
        raise AssertionError(f"no end within {max_cycles} cycles")


def regs(trace):
    r = {}
    for c in trace:
        if c["we"]:
            r[c["rd"]] = c["data"]
    return r


@common.skip_when(lambda: nharts() != 1, "one hart only")
@cocotb.test()
async def test_program_through_caches(dut):
    """Stores, loads, an AMO, a UART store, and 40 lines written and read back through both cache levels"""
    x64 = common.xlen() == 64
    st, ld, w = (asm.sd, asm.ld, "d") if x64 else (asm.sw, asm.lw, "w")
    prog = [asm.auipc(30, 1)]                                    # x30 = BASE + DATA
    # self-modifying code in the first line (already in the L1I): store an instruction over the NOP, FENCE.I
    prog += [asm.auipc(21, 0)] + li(22, asm.addi(20, 0, 77)) + [asm.sw(22, 20, 21), FENCE_I, asm.NOP]
    # the CLINT on the uncached path: mtime counts
    prog += [asm.lui(23, 0x0200C), asm.lw(24, -8, 23)]
    prog += li(5, 0x1234) + [st(5, 0, 30), ld(6, 0, 30)]
    prog += [asm.addi(7, 0, 5), asm.amo("add", w, 8, 7, 30), ld(9, 0, 30)]
    prog += [asm.lui(10, UART >> 12), asm.addi(11, 0, 65), asm.sb(11, 0, 10)]
    prog += [asm.addi(13, 0, 0), asm.addi(14, 0, 40), asm.addi(15, 30, 0),
             st(13, 0, 15), asm.addi(15, 15, LINE), asm.addi(13, 13, 1), asm.bne(13, 14, -12)]
    prog += [asm.addi(13, 0, 0), asm.addi(15, 30, 0), asm.addi(16, 0, 0),
             ld(17, 0, 15), asm.add(16, 16, 17), asm.addi(15, 15, LINE), asm.addi(13, 13, 1), asm.bne(13, 14, -16)]
    prog += [asm.EBREAK]
    for stall, seed in MEMS:
        r = Run(dut, prog, stall, seed)
        await r.run(lambda c: False)
        g = regs(r.trace)
        assert g[20] == 77, "the instruction stored before FENCE.I was not executed"
        assert g[24] > 0, "mtime read through the uncached path"
        assert g[6] == 0x1234 and g[8] == 0x1234 and g[9] == 0x1239
        assert g[16] == sum(range(40)), f"sum of the 40 lines read back: {g[16]}"
        assert r.io == [(UART, 1, 65 << (8 * ((UART % 8) if x64 else (UART % 4))))], r.io
        assert r.line_writes, "40 lines through a 2 KiB L2 must write some back"
        l1d = [(int(dut.perf_l1d_o.value) >> (64 * (4 - k))) & ((1 << 64) - 1) for k in range(5)]
        l1i = [(int(dut.perf_l1i_o.value) >> (64 * (4 - k))) & ((1 << 64) - 1) for k in range(5)]
        l2 = [(int(dut.perf_l2_o.value) >> (64 * (8 - k))) & ((1 << 64) - 1) for k in range(9)]
        # accesses = hits + misses (the AMO runs in the L1D on its line in M, a hit, ADR 026)
        assert l1d[0] == l1d[1] + l1d[2] and l1d[2] >= 80 and l1d[3] > 0, f"L1D counters {l1d}"
        assert l2[6] == 0, "no atomic reaches the home"
        assert l1i[1] > l1i[2] > 0, f"L1I counters {l1i}"
        assert l2[7] == r.reads and l2[8] == len(r.line_writes), f"L2 counters {l2}"


@common.skip_when(lambda: nharts() != 1, "one hart only")
@cocotb.test()
async def test_store_hit_then_uncached_load(dut):
    """A store hit followed at once by an uncached load (mtime): the store is written at once (it used to wait in
    the store buffer, which then lived on outside M_LOOK where a snoop could read the line without it; the
    L1D's own check failed); the line keeps every store"""
    x64 = common.xlen() == 64
    st, ld = (asm.sd, asm.ld) if x64 else (asm.sw, asm.lw)
    prog = [asm.auipc(30, 1), asm.lui(23, 0x0200C)] + li(5, 0x55) + [st(5, 0, 30), ld(6, 0, 30)]
    for k in range(4):
        prog += [asm.addi(5, 5, 1), st(5, 8 * (k + 1), 30), asm.lw(24, -8, 23)]
    prog += [ld(10, 8, 30), ld(11, 16, 30), ld(12, 24, 30), ld(13, 32, 30), asm.EBREAK]
    r = Run(dut, prog, 0.0, 1)
    await r.run(lambda c: False)
    g = regs(r.trace)
    assert [g[10], g[11], g[12], g[13]] == [0x56, 0x57, 0x58, 0x59], [hex(g[k]) for k in (10, 11, 12, 13)]


@common.skip_when(lambda: nharts() != 1, "one hart only")
@cocotb.test()
async def test_l2_ctrl_from_software(dut):
    """Software reads the L2 geometry and a counter at 0x0300_1000 and sets way masks: a zero mask of the
    L1D is ignored, the L1I's mask takes, and a one-way mask of the L1D makes lines of one set evict each other"""
    x64 = common.xlen() == 64
    ld, st = (asm.ld, asm.sd) if x64 else (asm.lw, asm.sw)
    prog = li(9, 0x0300_1400)                                   # the counters (misses at +8); masks at -0x400, geometry at +0x400
    prog += [ld(20, 0x400, 9), ld(21, 8, 9), st(0, -0x400, 9), ld(22, -0x400, 9),
             asm.addi(5, 0, 3), st(5, -0x3F8, 9), ld(23, -0x3F8, 9)]
    # the L1D may allocate in way 0 only: three lines of one L2 set (8 sets apart) evict each other, and with
    # them the L1D's copies (back-invalidations)
    prog += [asm.addi(5, 0, 1), st(5, -0x400, 9), asm.auipc(30, 1),
             asm.lw(24, 0, 30), asm.lw(25, 8 * LINE, 30), asm.lw(26, 16 * LINE, 30), asm.lw(27, 0, 30), asm.EBREAK]
    r = Run(dut, prog, 0.0, 1)
    await r.run(lambda c: False)
    g = regs(r.trace)
    geometry = 1 | SMALL["L2_WAYS"] << 16 | (2 + 1) << 32       # an L1D, an L1I and the I/O port (NDMA = 1)
    assert g[20] == geometry & ((1 << common.xlen()) - 1), f"geometry {g[20]:#x}"
    misses = (int(dut.perf_l2_o.value) >> (64 * 7)) & ((1 << 64) - 1)
    assert 0 < g[21] <= misses, f"L2 misses read {g[21]}, at the end {misses}"
    assert g[22] == (1 << SMALL["L2_WAYS"]) - 1, "the L1D's mask was set to zero"
    assert g[23] == 3, "the L1I's mask was not written"
    assert not r.io, f"the L2 control block's accesses went out: {r.io}"
    back_invs = (int(dut.perf_l2_o.value) >> (64 * 3)) & ((1 << 64) - 1)
    assert back_invs >= 3, f"with one way for the L1D, three lines of a set: {back_invs} back-invalidations"


async def dma(dut, op, line, **kw):
    """one request on the I/O-coherent port 0 and its grant: (grant op, data)"""
    await FallingEdge(dut.clk_i)
    dut.dma_req_i.value = coh.pack_req(common.xlen(), op, 0, line, **kw)
    dut.dma_req_valid_i.value = 1
    while True:
        await RisingEdge(dut.clk_i)
        if int(dut.dma_req_ready_o.value):
            break
    await FallingEdge(dut.clk_i)
    dut.dma_req_valid_i.value = 0
    for _ in range(2000):
        if int(dut.dma_gnt_valid_o.value):
            g = coh.unpack_gnt(int(dut.dma_gnt_o.value))
            assert g[1] == 2 * nharts(), f"grant to agent {g[1]}, the port is agent {2 * nharts()}"
            return g[0], g[4]
        await FallingEdge(dut.clk_i)
    raise AssertionError(f"no grant for {op}")


@common.skip_when(lambda: nharts() != 1, "one hart only")
@cocotb.test()
async def test_dma_port_from_software(dut):
    """A hart and the I/O-coherent port pass data both ways: the port's WriteOnce reaches a hart spinning on
    the line in its L1D, the hart's store (in its L1D, M) reaches the port's ReadOnce, an AMO of the port too"""
    la = (BASE + DATA) // LINE                                  # x30 = BASE + DATA: lines la, la + 1, la + 2
    prog = [asm.auipc(30, 1), asm.addi(13, 0, 0x55), asm.lw(11, 0, 30), asm.bne(11, 13, -4),
            asm.addi(5, 0, 0x77), asm.sw(5, LINE, 30),
            asm.addi(14, 0, 0x99), asm.lw(12, 2 * LINE, 30), asm.bne(12, 14, -4), asm.lw(15, 4, 30), asm.EBREAK]
    got = {}

    async def device():
        for _ in range(300):
            await RisingEdge(dut.clk_i)
        assert (await dma(dut, "WRITE_ONCE", la, strb=0xF, data=0x55))[0] == "WRITE_ACK"
        for _ in range(200):
            op, data = await dma(dut, "READ_ONCE", la + 1, alloc=0)
            if data & 0xFFFF_FFFF == 0x77:
                break
        got["y"] = data & 0xFFFF_FFFF
        old = await dma(dut, "ATOMIC", la, offset=4, atop=coh.ATOP["add"], strb=0xF0, data=5 << 32)
        got["old"] = (old[1] >> 32) & 0xFFFF_FFFF
        assert (await dma(dut, "WRITE_ONCE", la + 2, strb=0xF, data=0x99, alloc=0))[0] == "WRITE_ACK"

    r = Run(dut, prog, 0.0, 1)
    task = cocotb.start_soon(device())
    await r.run(lambda c: False)
    await task
    g = regs(r.trace)
    assert got["y"] == 0x77, f"the port read {got['y']:#x} from the line the hart wrote"
    assert g[15] == got["old"] + 5, f"the hart read {g[15]:#x} after the port's AMO on {got['old']:#x}"


@common.skip_when(lambda: nharts() != 1, "one hart only")
@cocotb.test()
async def test_tohost_in_cache(dut):
    """The store to tohost stays in the L1D; the commit trace still shows it (the harness ends runs on that)"""
    x64 = common.xlen() == 64
    st = asm.sd if x64 else asm.sw
    prog = [asm.auipc(30, 2), asm.addi(5, 0, (7 << 1) | 1), st(5, 0, 30), asm.jal(0, 0)]
    r = Run(dut, prog, 0.0, 1)
    await r.run(lambda c: c["st"] and c["addr"] == BASE + TOHOST)
    for _ in range(50):
        await RisingEdge(dut.clk_i)
    end = r.trace[-1]
    assert end["wdata"] >> 1 == 7, "exit code from the committed store"
    assert (BASE + TOHOST) // LINE not in r.line_writes, "the tohost line left the cache (it should stay in L1D)"


async def two_harts(dut, case):
    prog, check = case()
    for stall, seed in MEMS:
        r = Run(dut, prog, stall, seed)
        trap = await r.run(lambda c: False)
        check(r.traces, trap)


@cocotb.test()
async def test_harts_and_shared_counter(dut):
    """Two harts, AMOADD to one word 20 times each (test_soc.py, now through the caches)"""
    if nharts() == 2:
        await two_harts(dut, case_shared_counter)


@cocotb.test()
async def test_reservation_lost_to_the_other_hart(dut):
    """Hart 1's LR, hart 0's store, hart 1's SC fails; a fresh LR/SC succeeds (test_soc.py, through the caches)"""
    if nharts() == 2:
        await two_harts(dut, case_reservation)


@cocotb.test()
async def test_ipi_and_timers(dut):
    """msip and mtimecmp wake hart 1 from WFI (test_soc.py, through the caches)"""
    if nharts() == 2:
        await two_harts(dut, case_ipi_and_timers)
        assert mcycle(dut, 0) - mcycle(dut, 1) > 100, "hart 1's clock never stopped in its WFIs"


def mcycle(dut, h):
    """hart h's mcycle: it counts the core's clock, which stops while the core sleeps in WFI (plan 5)"""
    return (int(dut.perf_cycles_o.value) >> (64 * h)) & ((1 << 64) - 1)


def wfi_program(mie_bit, timer):
    """set mie to one interrupt (MIE stays 0: WFI wakes, nothing is taken), then WFI; afterwards x20 = 77.
    timer: mtimecmp = mtime + 300; otherwise mtimecmp = 0, so that MTIP is high but not enabled (it must not
    open the core's clock gate). The WFI is the last instruction of a 64-byte line: the fetch after it misses in
    the L1I and is still in flight when the WFI reaches WB (the core must not sleep before it has arrived)"""
    x64 = common.xlen() == 64
    prog = [asm.lui(23, 0x0200C), asm.lui(25, 0x02004)]
    if timer:
        if x64:
            prog += [asm.ld(24, -8, 23), asm.addi(24, 24, 300), asm.sd(24, 0, 25)]
        else:
            prog += [asm.sw(0, 4, 25), asm.lw(24, -8, 23), asm.addi(24, 24, 300), asm.sw(24, 0, 25)]
    else:
        prog += [asm.sw(0, 0, 25), asm.sw(0, 4, 25)]
    prog += li(5, 1 << mie_bit) + [asm.csrw("mie", 5)]
    while (len(prog) + 1) % (LINE // 4):
        prog.append(asm.NOP)
    return prog + [asm.WFI, asm.addi(20, 0, 77), asm.EBREAK]


@common.skip_when(lambda: nharts() != 1, "one hart only")
@cocotb.test()
async def test_wfi_gated_wakes_on_mtip(dut):
    """The core sleeps in WFI with its clock stopped (mcycle stands still while the run goes on) and wakes when
    its timer line rises: its mip cannot see the line without a clock, the gate outside opens on it"""
    r = Run(dut, wfi_program(7, timer=True), 0.0, 1)
    await r.run(lambda c: False)
    assert regs(r.trace).get(20) == 77, "the core did not wake"
    assert r.cycles - mcycle(dut, 0) > 200, f"the clock was not stopped: {r.cycles} cycles, mcycle {mcycle(dut, 0)}"


@common.skip_when(lambda: nharts() != 1, "one hart only")
@cocotb.test()
async def test_wfi_gated_wakes_on_a_one_cycle_pulse(dut):
    """MEIP high for one cycle only: the core's gate opens for that edge, the core keeps the line it saw and its
    WFI completes once the gate opens again in the next cycle (it must not stay asleep with the interrupt seen)"""

    async def pulse():
        for _ in range(400):
            await RisingEdge(dut.clk_i)
        await FallingEdge(dut.clk_i)
        dut.irq_meip_i.value = 1
        await FallingEdge(dut.clk_i)
        dut.irq_meip_i.value = 0

    r = Run(dut, wfi_program(11, timer=False), 0.0, 1)
    cocotb.start_soon(pulse())
    await r.run(lambda c: False, max_cycles=3000)
    assert regs(r.trace).get(20) == 77, "the core did not wake on the pulse"
    assert r.cycles - mcycle(dut, 0) > 300, f"the clock was not stopped: {r.cycles} cycles, mcycle {mcycle(dut, 0)}"


@common.skip_when(lambda: nharts() != 1, "one hart only")
@cocotb.test()
async def test_wfi_gated_wakes_on_meip(dut):
    """The same with the external interrupt line, raised by the test 400 cycles after the start"""

    async def raise_meip():
        for _ in range(400):
            await RisingEdge(dut.clk_i)
        dut.irq_meip_i.value = 1

    r = Run(dut, wfi_program(11, timer=False), 0.0, 1)
    cocotb.start_soon(raise_meip())
    await r.run(lambda c: False)
    dut.irq_meip_i.value = 0
    assert regs(r.trace).get(20) == 77, "the core did not wake"
    assert r.cycles - mcycle(dut, 0) > 300, f"the clock was not stopped: {r.cycles} cycles, mcycle {mcycle(dut, 0)}"


def snoops(dut, h):
    """snoops received by hart h's L1D (the last field of l1_perf_t)"""
    return (int(dut.perf_l1d_o.value) >> (320 * h)) & ((1 << 64) - 1)


@common.skip_when(lambda: nharts() != 2, "two harts only")
@cocotb.test()
async def test_snoop_while_wfi(dut):
    """Hart 1 holds a line in M and sleeps in WFI; hart 0 reads it: hart 1's L1D answers without waking the core"""
    msie = 1 << 3
    # x7: flags (hart 1 ready at +0, woken at +4), x8: the line hart 1 writes; both away from x30's line
    hart1 = ([asm.addi(7, 30, LINE), asm.addi(8, 30, 2 * LINE)] + li(5, 0xABC) + [asm.sw(5, 0, 8)]
             + li(6, msie) + [asm.csrw("mie", 6), asm.addi(6, 0, 1), asm.sw(6, 0, 7),
                              asm.WFI, asm.addi(6, 0, 2), asm.sw(6, 4, 7)])
    hart0 = ([asm.addi(7, 30, LINE), asm.addi(8, 30, 2 * LINE), asm.addi(13, 0, 1),
              asm.lw(11, 0, 7), asm.bne(11, 13, -4)]                        # hart 1 ready (and about to sleep)
             + [asm.addi(14, 0, 200), asm.addi(14, 14, -1), asm.bne(14, 0, -4)]   # let it reach WFI
             + [asm.lw(20, 0, 8), asm.lw(21, 4, 7)]                         # the line in M, the woken flag
             + li(9, 0x0200_0004) + [asm.sw(13, 0, 9)]                      # msip[1] = 1
             + [asm.addi(13, 0, 2), asm.lw(11, 4, 7), asm.bne(11, 13, -4)])
    for stall, seed in MEMS:
        r = Run(dut, program(hart0, hart1), stall, seed)
        await r.run(lambda c: False)
        g = regs(r.traces[0])
        assert g[20] == 0xABC, f"hart 0 read {g[20]:#x} from the line hart 1 holds in M"
        assert g[21] == 0, "hart 1 was woken before hart 0 read its line"
        assert snoops(dut, 1) > 0, "hart 1's L1D received no snoop"
        assert r.cycles - mcycle(dut, 1) > 100, "hart 1's clock did not stop while it slept (with the snoop)"
        assert any(c["pc"] == BASE + 4 * (HART1 + 2 + hart1.index(asm.WFI)) for c in r.traces[1]), \
            "hart 1 committed its WFI"


@pytest.mark.parametrize("nh", [1, 2])
@pytest.mark.parametrize("xlen", common.XLENS)
def test_soc_cached_runner(xlen, nh):
    """Build the cached SoC with one or two harts (Sol 2) and small caches for this XLEN and run the cocotb tests"""
    srcs = [str(common.source(m)) for m in MODULES + ("core_pipe", "rr_arbiter", "clint", "sram", "l1i", "l1d",
                                                        "xbar", "xbar_route", "l2_bank", "line_arb", "l2_ctrl", "clk_gate", "pmu",
                                                        "iso", "poison", "dom_out")]
    common.run("soc_top", __file__, xlen, extra_sources=srcs,
               build_args=[f"-GNHARTS={nh}", "-GNDMA=1"] + [f"-G{k}={v}" for k, v in {**CONFIGS["sol2"], **SMALL}.items()],
               extra_env={"NHARTS": str(nh)})
