# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
Isolation and poison (rtl/common/iso.sv, plan 6 Task 1), through tb/rtl/iso_tb.sv: a 40-bit domain output
passes poison and an iso cell with a non-zero clamp value. Checked: the iso cell passes the data while the
domain runs and holds its clamp value while isolated; the poison passes the data while the domain runs and
drives a different value every cycle while it does not, wide outputs (more than 32 bits) in every bit.
"""

import random

import cocotb
import common
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

CLAMP = 0x5A_0000_00A5
M40 = (1 << 40) - 1


async def start(dut):
    cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
    dut.en_i.value = 0
    dut.iso_en_i.value = 0
    dut.d_i.value = 0
    await RisingEdge(dut.clk_i)
    await FallingEdge(dut.clk_i)


@cocotb.test()
async def test_pass_when_running(dut):
    """Not isolated: every value passes poison and both iso cells unchanged"""
    await start(dut)
    rng = random.Random(1)
    for v in [0, M40, CLAMP, 1 << 39] + [rng.getrandbits(40) for _ in range(20)]:
        dut.d_i.value = v
        await Timer(1, "ns")
        assert int(dut.poisoned_o.value) == v
        assert int(dut.q_o.value) == v
        assert int(dut.q0_o.value) == v


@cocotb.test()
async def test_clamp_when_isolated(dut):
    """Isolated: the output holds the clamp value whatever the domain drives (poison included)"""
    await start(dut)
    dut.en_i.value = 1
    dut.iso_en_i.value = 1
    rng = random.Random(2)
    for _ in range(20):
        dut.d_i.value = rng.getrandbits(40)
        await RisingEdge(dut.clk_i)
        await Timer(1, "ns")
        assert int(dut.q_o.value) == CLAMP
        assert int(dut.q0_o.value) == 0


@cocotb.test()
async def test_clamp_value(dut):
    """The clamp value is the parameter's, not zero and not the data (the cells with two clamp values differ)"""
    await start(dut)
    dut.iso_en_i.value = 1
    dut.d_i.value = M40
    await Timer(1, "ns")
    assert int(dut.q_o.value) == CLAMP
    assert int(dut.q0_o.value) == 0
    dut.iso_en_i.value = 0
    await Timer(1, "ns")
    assert int(dut.q0_o.value) == M40


@cocotb.test()
async def test_poison_changes_every_cycle(dut):
    """Domain not in RUN, iso cell missing: the output is a new value every cycle, and every bit of the 40
    moves at least once in 64 cycles (the upper 8 bits come from a second random word)"""
    await start(dut)
    dut.d_i.value = 0x12_3456_789A
    dut.en_i.value = 1
    seen, ones, zeros = [], 0, M40
    for _ in range(64):
        await RisingEdge(dut.clk_i)
        await Timer(1, "ns")
        v = int(dut.poisoned_o.value)
        assert int(dut.q_o.value) == v, "iso off: q_o is the poisoned value"
        seen.append(v)
        ones |= v
        zeros &= v
    assert all(a != b for a, b in zip(seen, seen[1:], strict=False)), "the poison repeated a value in consecutive cycles"
    assert ones == M40 and zeros == 0, f"bits that never moved: {(~ones | zeros) & M40:#x}"


@cocotb.test()
async def test_poison_passes_when_off(dut):
    """The poison ends with the domain's RUN: the data pass again in the same cycle"""
    await start(dut)
    dut.d_i.value = 0x0F_0F0F_0F0F
    dut.en_i.value = 1
    await RisingEdge(dut.clk_i)
    await Timer(1, "ns")
    dut.en_i.value = 0
    await Timer(1, "ns")
    assert int(dut.poisoned_o.value) == 0x0F_0F0F_0F0F


@pytest.mark.parametrize("xlen", common.XLENS)
def test_iso_runner(xlen):
    """Build the iso test top and run the cocotb tests"""
    common.run("iso_tb", __file__, xlen, extra_sources=[str(common.source("iso")), str(common.source("poison"))])
