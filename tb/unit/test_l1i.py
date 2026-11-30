# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
l1i (rtl/cache/l1i.sv, ADR 022, plan 4.1 Task 6): the instruction cache of Sol. Not tracked by the directory:
a miss is a ReadOnce, FENCE.I (the core's fence_i_o pulse) invalidates every line. Built small (4 sets x
4 ways) against coh.HomeModel; X_SEED 1 and 2.
"""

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


def perf(dut, name):
    return (int(dut.perf_o.value) >> (64 * (len(PERF) - 1 - PERF.index(name)))) & ((1 << 64) - 1)


def inst(home, addr):
    return coh.word(home.read(addr >> coh.OFF_W), addr % coh.LINE_BYTES, 4)


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
    home = coh.HomeModel(dut, common.xlen())
    dut.core_req_valid_i.value = 0
    dut.core_req_addr_i.value = 0
    dut.fence_i_i.value = 0
    dut.rst_ni.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk_i)
    await FallingEdge(dut.clk_i)
    dut.rst_ni.value = 1
    return home


async def fetch(dut, addr, limit=500):
    """one fetch as core_pipe's IF does it: valid until ready, the response sampled at the clock edge"""
    await FallingEdge(dut.clk_i)
    dut.core_req_valid_i.value = 1
    dut.core_req_addr_i.value = addr
    for _ in range(limit):
        await RisingEdge(dut.clk_i)
        if int(dut.core_req_ready_o.value):
            break
    else:
        raise AssertionError(f"fetch {addr:#x} not accepted")
    await FallingEdge(dut.clk_i)
    dut.core_req_valid_i.value = 0
    for _ in range(limit):
        await RisingEdge(dut.clk_i)
        if int(dut.core_rsp_valid_o.value):
            data = int(dut.core_rsp_data_o.value)
            await FallingEdge(dut.clk_i)
            return data
    raise AssertionError(f"no response for fetch {addr:#x}")


async def pulse_fence_i(dut):
    await FallingEdge(dut.clk_i)
    dut.fence_i_i.value = 1
    await FallingEdge(dut.clk_i)
    dut.fence_i_i.value = 0


def read_onces(home):
    return [r["line"] for r in home.reqs if r["op"] == "READ_ONCE"]


@cocotb.test()
async def test_hit_after_miss(dut):
    """A miss reads the line with ReadOnce; the rest of the line then hits"""
    home = await setup(dut)
    for k in range(16):
        a = RAM + 0x40 + 4 * k
        assert await fetch(dut, a) == inst(home, a), f"{a:#x}"
    assert read_onces(home) == [(RAM + 0x40) >> 6]
    assert perf(dut, "misses") == 1 and perf(dut, "hits") == 15


@cocotb.test()
async def test_cold_start_all_miss(dut):
    """After reset every line misses, whatever the tag array held"""
    home = await setup(dut)
    for k in range(WAYS * SETS):
        a = RAM + 64 * k + 8
        assert await fetch(dut, a) == inst(home, a)
    assert perf(dut, "misses") == WAYS * SETS and perf(dut, "hits") == 0


@cocotb.test()
async def test_fence_i_invalidates_all(dut):
    """After the FENCE.I pulse every line misses again, and new code is fetched"""
    home = await setup(dut)
    addrs = [RAM + 64 * k for k in range(4)]
    for a in addrs:
        await fetch(dut, a)
    home.mem[addrs[2] >> 6] = coh.pattern(addrs[2] >> 6, salt=5)       # code written by stores
    assert await fetch(dut, addrs[2]) != inst(home, addrs[2]), "a hit before FENCE.I keeps the old code"
    await pulse_fence_i(dut)
    for a in addrs:
        assert await fetch(dut, a) == inst(home, a)
    assert read_onces(home) == [a >> 6 for a in addrs] * 2


@cocotb.test()
async def test_fence_i_during_miss(dut):
    """FENCE.I while a ReadOnce is in flight: the line reaches the waiting fetch but is not kept"""
    home = await setup(dut)
    a = RAM + 0x100
    home.hold.add(a >> 6)
    task = cocotb.start_soon(fetch(dut, a))
    for _ in range(100):
        await RisingEdge(dut.clk_i)
        if read_onces(home):
            break
    await pulse_fence_i(dut)
    home.release(a >> 6)
    assert await task == inst(home, a)
    assert await fetch(dut, a + 4) == inst(home, a + 4)
    assert read_onces(home) == [a >> 6, a >> 6], "the line filled during FENCE.I was kept"


@cocotb.test()
async def test_uncached_fetch_reads_zero(dut):
    """A fetch below 0x8000_0000 answers 0 (illegal) until step 7 adds the uncached fetch path"""
    home = await setup(dut)
    assert await fetch(dut, 0x1000) == 0
    assert not home.reqs


@pytest.mark.parametrize("x_seed", ["1", "2"])
@pytest.mark.parametrize("xlen", common.XLENS)
def test_l1i_runner(xlen, x_seed, monkeypatch):
    """Build a 4-set x 4-way L1I and run the cocotb tests"""
    monkeypatch.setenv("X_SEED", x_seed)
    common.run("l1i", __file__, xlen, extra_sources=[str(common.source("sram"))],
               build_args=[f"-GWAYS={WAYS}", f"-GBYTES={BYTES}"])
