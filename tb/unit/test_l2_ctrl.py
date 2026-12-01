# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
The L2 control block (rtl/cache/l2_ctrl.sv, plan 4.3 Task 2): the way mask of every agent and the counters of
every bank as 64-bit registers on the uncached path. Built with 4 agents (2 of them caches), 8 ways, 2 banks.
XLEN = 32 reaches a 64-bit register as two halves.
"""

import random

import cocotb
import common
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge

NAGENTS, NCPU, WAYS, NBANKS = 4, 2, 8, 2
NPERF = 9
MASK_ALL = (1 << WAYS) - 1


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
    for s in (dut.req_valid_i, dut.req_addr_i, dut.req_we_i, dut.req_wstrb_i, dut.req_wdata_i, dut.perf_i):
        s.value = 0
    dut.rst_ni.value = 0
    for _ in range(2):
        await RisingEdge(dut.clk_i)
    await FallingEdge(dut.clk_i)
    dut.rst_ni.value = 1


async def access(dut, addr, we=False, data=0, strb=None):
    """one port access (the core's data-port protocol): returns the response data"""
    x = common.xlen()
    nb = x // 8
    dut.req_valid_i.value = 1
    dut.req_addr_i.value = addr
    dut.req_we_i.value = int(we)
    dut.req_wstrb_i.value = (1 << nb) - 1 if strb is None else strb
    dut.req_wdata_i.value = data
    await RisingEdge(dut.clk_i)
    await ReadOnly()
    assert int(dut.req_ready_o.value) == 1
    await FallingEdge(dut.clk_i)
    dut.req_valid_i.value = 0
    await ReadOnly()
    assert int(dut.rsp_valid_o.value) == 1, "no response one cycle after the request"
    v = int(dut.rsp_data_o.value)
    await FallingEdge(dut.clk_i)
    return v


async def read64(dut, addr):
    if common.xlen() == 64:
        return await access(dut, addr)
    return await access(dut, addr) | (await access(dut, addr + 4)) << 32


async def write64(dut, addr, value):
    if common.xlen() == 64:
        await access(dut, addr, True, value)
    else:
        await access(dut, addr, True, value & 0xFFFF_FFFF)
        await access(dut, addr + 4, True, value >> 32)


def mask_out(dut, a):
    return (int(dut.way_mask_o.value) >> (a * WAYS)) & MASK_ALL


@cocotb.test()
async def test_masks(dut):
    """Masks reset to all ways; an I/O agent's mask can be any value, zero included; bytes by strobe"""
    await setup(dut)
    for a in range(NAGENTS):
        assert await read64(dut, 8 * a) == MASK_ALL and mask_out(dut, a) == MASK_ALL
    await write64(dut, 8 * 3, 0x0F)
    assert await read64(dut, 8 * 3) == 0x0F and mask_out(dut, 3) == 0x0F
    await write64(dut, 8 * 2, 0)
    assert await read64(dut, 8 * 2) == 0 and mask_out(dut, 2) == 0
    await write64(dut, 8 * 3, 0xFFFF_FFFF_FFFF_FF30)            # only the WAYS bits are kept
    assert await read64(dut, 8 * 3) == 0x30
    await access(dut, 8 * 3, True, 0x5500, strb=0b10)           # byte 1 only: no way bits there
    assert await read64(dut, 8 * 3) == 0x30
    assert mask_out(dut, 0) == MASK_ALL and mask_out(dut, 1) == MASK_ALL


@cocotb.test()
async def test_cpu_mask_zero_ignored(dut):
    """A cache's mask cannot be zero (its GetS/GetM must allocate): such a write is ignored"""
    await setup(dut)
    await write64(dut, 8 * 1, 0x01)
    assert await read64(dut, 8 * 1) == 0x01
    await write64(dut, 8 * 1, 0)
    assert await read64(dut, 8 * 1) == 0x01 and mask_out(dut, 1) == 0x01
    await write64(dut, 0, 0)
    assert await read64(dut, 0) == MASK_ALL


@cocotb.test()
async def test_counter_read_is_monotonic(dut):
    """Counters count while they are read: each read lies between the values around it, never decreases,
    and the counters of both banks are each at their own address"""
    await setup(dut)
    rng = random.Random(3)
    vals = [[rng.getrandbits(40) for _ in range(NPERF)] for _ in range(NBANKS)]
    vals[1][8] = (1 << 64) - 50                                  # near the top: a 64-bit read must not tear

    def drive():
        v = 0
        for b in range(NBANKS):
            for k in range(NPERF):
                v |= vals[b][k] << (b * NPERF * 64 + (NPERF - 1 - k) * 64)
        dut.perf_i.value = v

    async def tick():
        while True:
            await FallingEdge(dut.clk_i)
            for b in range(NBANKS):
                for k in range(NPERF):
                    vals[b][k] = min(vals[b][k] + rng.randrange(3), (1 << 64) - 1)
            drive()

    drive()
    cocotb.start_soon(tick())
    last = {}
    for _ in range(60):
        b, k = rng.randrange(NBANKS), rng.randrange(NPERF)
        lo = vals[b][k]
        if common.xlen() == 64:
            v = await access(dut, 0x400 + 8 * (b * 16 + k))
            hi = vals[b][k]
            assert lo <= v <= hi, f"bank {b} counter {k}: read {v}, counting from {lo} to {hi}"
        else:
            v = await read64(dut, 0x400 + 8 * (b * 16 + k))       # two halves: software rereads the high half
            hi = vals[b][k]
            assert v >> 32 in (lo >> 32, hi >> 32)
        assert v >= last.get((b, k), 0), f"bank {b} counter {k} went down"
        last[(b, k)] = v


@cocotb.test()
async def test_geometry_and_unmapped(dut):
    """0x800 tells NBANKS, WAYS and NAGENTS; an unmapped register reads 0 and ignores writes"""
    await setup(dut)
    assert await read64(dut, 0x800) == NBANKS | WAYS << 16 | NAGENTS << 32
    await write64(dut, 0x300, 0x1234)
    assert await read64(dut, 0x300) == 0
    assert await read64(dut, 0x400 + 8 * (0 * 16 + 9)) == 0       # counter 9 does not exist


@pytest.mark.parametrize("xlen", common.XLENS)
def test_l2_ctrl_runner(xlen):
    """Build the control block for 4 agents, 8 ways, 2 banks and run the cocotb tests"""
    common.run("l2_ctrl", __file__, xlen,
               build_args=[f"-GNAGENTS={NAGENTS}", f"-GNCPU={NCPU}", f"-GWAYS={WAYS}", f"-GNBANKS={NBANKS}"])
