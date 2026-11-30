# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
The SoC with caches (rtl/soc/soc_top.sv, ADR 022, plan 4.1 Task 7): one Sol hart with its L1I and L1D, the
crossbar and one L2 bank, the CLINT on the uncached path. Built with small caches (L1 1 KiB, L2 2 KiB) so that
a short program evicts lines from both levels. The line memory and the uncached port are modelled here; the
memory stalls at random in the slow runs.
"""

import random

import asm
import cocotb
import common
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer
from test_core import BASE, CONFIGS, FENCE_I, MODULES, Memory

LINE = 64
DATA = 0x1000           # data, from BASE (x30 points there)
TOHOST = 0x2000
UART = 0x1000_0000
SMALL = {"L1I_BYTES": 1024, "L1D_BYTES": 1024, "L2_BYTES": 2048, "L2_WAYS": 4}
MEMS = ((0.0, 1), (0.3, 2))


def li(rd, value):
    hi = (value + 0x800) >> 12
    return [asm.lui(rd, hi & 0xFFFFF), asm.addi(rd, rd, value - (hi << 12))]


class Run:
    """the outside of the SoC: a line memory and the uncached port; the commit trace of hart 0"""

    def __init__(self, dut, words, stall, seed):
        self.dut, self.mem, self.stall = dut, Memory(words), stall
        self.rng = random.Random(seed)
        self.trace, self.io, self.line_writes = [], [], []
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
                  dut.io_rsp_valid_i, dut.io_rsp_data_i):
            s.value = 0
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
            if int(dut.trap_o.value):
                return int(dut.commit_pc_o.value)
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
            if int(dut.commit_valid_o.value):
                c = {"pc": int(dut.commit_pc_o.value), "we": int(dut.commit_we_o.value),
                     "rd": int(dut.commit_rd_o.value), "data": int(dut.commit_data_o.value),
                     "st": int(dut.commit_mem_we_o.value), "addr": int(dut.commit_mem_addr_o.value),
                     "wdata": int(dut.commit_mem_wdata_o.value) & ((1 << X) - 1)}
                self.trace.append(c)
                if stop(c):
                    return None
            await FallingEdge(dut.clk_i)
        raise AssertionError(f"no end within {max_cycles} cycles")


def regs(trace):
    r = {}
    for c in trace:
        if c["we"]:
            r[c["rd"]] = c["data"]
    return r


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
        # accesses = hits + misses + the one AMO (atomics go to the home: neither a hit nor a miss)
        assert l1d[0] == l1d[1] + l1d[2] + 1 and l1d[2] >= 80 and l1d[3] > 0, f"L1D counters {l1d}"
        assert l1i[1] > l1i[2] > 0, f"L1I counters {l1i}"
        assert l2[7] == r.reads and l2[8] == len(r.line_writes), f"L2 counters {l2}"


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


@pytest.mark.parametrize("xlen", common.XLENS)
def test_soc_cached_runner(xlen):
    """Build the cached SoC with one hart (Sol 2) and small caches for this XLEN and run the cocotb tests"""
    srcs = [str(common.source(m)) for m in MODULES + ("core_pipe", "rr_arbiter", "clint", "sram", "l1i", "l1d",
                                                        "xbar", "xbar_route", "l2_bank")]
    common.run("soc_top", __file__, xlen, extra_sources=srcs,
               build_args=["-GNHARTS=1"] + [f"-G{k}={v}" for k, v in {**CONFIGS["sol2"], **SMALL}.items()])
