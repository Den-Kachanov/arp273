# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
sram (rtl/cache/sram.sv, plan 4.1 Task 3): a synchronous single-port memory with byte enables, shaped like a
block RAM. Read data appear one cycle after en_i && !we_i and stay until the next read. Built with
DEPTH = 16, WIDTH = 64; the width does not depend on XLEN, so XLEN only checks that both builds work
"""

import cocotb
import common
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

DEPTH, WIDTH = 16, 64
MASK = (1 << WIDTH) - 1


async def start(dut):
    cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
    dut.en_i.value = 0
    dut.we_i.value = 0
    dut.be_i.value = 0
    dut.addr_i.value = 0
    dut.wdata_i.value = 0
    await FallingEdge(dut.clk_i)


async def write(dut, addr, data, be=(1 << (WIDTH // 8)) - 1):
    dut.en_i.value, dut.we_i.value, dut.be_i.value = 1, 1, be
    dut.addr_i.value, dut.wdata_i.value = addr, data & MASK
    await FallingEdge(dut.clk_i)
    dut.en_i.value, dut.we_i.value = 0, 0


async def read(dut, addr):
    dut.en_i.value, dut.we_i.value, dut.addr_i.value = 1, 0, addr
    await FallingEdge(dut.clk_i)
    dut.en_i.value = 0
    return int(dut.rdata_o.value)


@cocotb.test()
async def test_read_after_write(dut):
    """Every address keeps what was written; the edge values of 64 bits survive"""
    await start(dut)
    vals = common.edge_values(WIDTH)
    for a in range(DEPTH):
        await write(dut, a, vals[a % len(vals)] ^ a)
    for a in range(DEPTH):
        assert await read(dut, a) == (vals[a % len(vals)] ^ a) & MASK, f"address {a}"


@cocotb.test()
async def test_byte_enables(dut):
    """A write with be = 0b0000_0101 changes bytes 0 and 2 only"""
    await start(dut)
    await write(dut, 3, MASK)
    await write(dut, 3, 0, be=0b0000_0101)
    assert await read(dut, 3) == MASK & ~0x0000_0000_00FF_00FF


@cocotb.test()
async def test_rdata_held_without_en(dut):
    """Read data stay until the next read, also across a write to the same address"""
    await start(dut)
    await write(dut, 5, 0x1234)
    await write(dut, 6, 0x5678)
    assert await read(dut, 5) == 0x1234
    dut.addr_i.value = 6  # another address on the port, but en_i is low
    for _ in range(3):
        await RisingEdge(dut.clk_i)
    await FallingEdge(dut.clk_i)
    assert int(dut.rdata_o.value) == 0x1234, "no read without en_i"
    await write(dut, 6, 0x9999)
    assert int(dut.rdata_o.value) == 0x1234, "a write is not a read"
    await write(dut, 6, 0x5678)
    assert await read(dut, 6) == 0x5678


@pytest.mark.parametrize("xlen", common.XLENS)
def test_sram_runner(xlen):
    """Build a 16 x 64 SRAM and run the cocotb tests"""
    common.run("sram", __file__, xlen, build_args=[f"-GDEPTH={DEPTH}", f"-GWIDTH={WIDTH}"])
