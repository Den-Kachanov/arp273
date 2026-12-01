# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
The clock-gate cell (rtl/common/clk_gate.sv, plan 5 Task 1): a latch transparent while the clock is low holds
the enable, the gated clock is the clock AND that latch. The clock is driven here by hand (1 ns steps) so that
the enable can change in the middle of a phase. Checked: the clock passes when enabled and stops when not; an
enable that changes while the clock is high takes effect only from the next rising edge (the gated clock keeps
a whole pulse or none: no glitch); the test enable forces the clock on.
"""

import cocotb
import common
import pytest
from cocotb.triggers import Timer

HALF = 5                                       # ns per clock phase


async def phase(dut, clk, steps=HALF):
    """one clock phase; returns the gated clock sampled every ns of it"""
    dut.clk_i.value = clk
    seen = []
    for _ in range(steps):
        await Timer(1, "ns")
        seen.append(int(dut.gclk_o.value))
    return seen


async def setup(dut, en=0, test_en=0):
    dut.en_i.value = en
    dut.test_en_i.value = test_en
    await phase(dut, 0)


@cocotb.test()
async def test_passes_clock_when_enabled(dut):
    """Enabled: the gated clock follows the clock, whole phases"""
    await setup(dut, en=1)
    for _ in range(5):
        assert await phase(dut, 1) == [1] * HALF
        assert await phase(dut, 0) == [0] * HALF


@cocotb.test()
async def test_stops_clock_when_disabled(dut):
    """The enable falls while the clock is low: no pulse from the next rising edge on"""
    await setup(dut, en=1)
    assert await phase(dut, 1) == [1] * HALF
    dut.clk_i.value = 0
    await Timer(1, "ns")
    dut.en_i.value = 0
    await phase(dut, 0, HALF - 1)
    for _ in range(5):
        assert await phase(dut, 1) == [0] * HALF
        assert await phase(dut, 0) == [0] * HALF


@cocotb.test()
async def test_enable_change_while_high_no_glitch(dut):
    """The enable changes in the middle of a high phase: the pulse of that phase stays whole (or stays absent),
    and the change takes effect at the next rising edge"""
    await setup(dut, en=1)
    dut.clk_i.value = 1
    seen = []
    for k in range(HALF):
        if k == 2:
            dut.en_i.value = 0                 # falls while high
        await Timer(1, "ns")
        seen.append(int(dut.gclk_o.value))
    assert seen == [1] * HALF, f"the pulse was cut: {seen}"
    assert await phase(dut, 0) == [0] * HALF
    assert await phase(dut, 1) == [0] * HALF, "the next pulse came though the enable was low"
    await phase(dut, 0)
    dut.clk_i.value = 1
    seen = []
    for k in range(HALF):
        if k == 2:
            dut.en_i.value = 1                 # rises while high
        await Timer(1, "ns")
        seen.append(int(dut.gclk_o.value))
    assert seen == [0] * HALF, f"a partial pulse appeared: {seen}"
    assert await phase(dut, 0) == [0] * HALF
    assert await phase(dut, 1) == [1] * HALF, "the clock did not come back after the enable rose"


@cocotb.test()
async def test_test_enable_forces_the_clock(dut):
    """With test_en_i (scan) the clock passes whatever en_i says"""
    await setup(dut, en=0, test_en=1)
    for _ in range(3):
        assert await phase(dut, 1) == [1] * HALF
        assert await phase(dut, 0) == [0] * HALF


@pytest.mark.parametrize("xlen", common.XLENS)
def test_clk_gate_runner(xlen):
    """Build the clock-gate cell and run the cocotb tests"""
    common.run("clk_gate", __file__, xlen)
