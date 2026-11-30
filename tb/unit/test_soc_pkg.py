# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
soc_pkg (rtl/pkg/soc_pkg.sv, ADR 022): the cacheable regions of the address map and the message formats,
through the test-only wrapper tb/rtl/soc_pkg_tb.sv
"""

import cocotb
import common
import pytest
from cocotb.triggers import Timer

LINE_BITS, OFF_W, AGENT_W, TXN_W = 512, 6, 5, 3


async def cacheable(dut, addr):
    dut.addr_i.value = addr
    await Timer(1, unit="ns")
    return int(dut.cacheable_o.value)


@cocotb.test()
async def test_cacheable(dut):
    """RAM from 0x8000_0000 is cacheable; the devices below it are not"""
    for addr, want in ((0x8000_0000, 1), (0x8010_0000 - 8, 1), (0xFFFF_FFF8, 1),
                       (0x1000_0000, 0), (0x0200_0000, 0), (0x0300_0000, 0), (0x2000_0000, 0),
                       (0x7FFF_FFF8, 0), (0, 0)):
        assert await cacheable(dut, addr) == want, f"cacheable({addr:#x})"


@cocotb.test()
async def test_message_widths(dut):
    """req_t and gnt_t carry a whole line plus the fields of the design"""
    await Timer(1, unit="ns")
    la_w = common.xlen() - OFF_W
    req = 4 + AGENT_W + TXN_W + la_w + OFF_W + 5 + 1 + LINE_BITS // 8 + LINE_BITS
    gnt = 4 + AGENT_W + TXN_W + 1 + LINE_BITS
    assert int(dut.req_bits_o.value) == req
    assert int(dut.gnt_bits_o.value) == gnt


@pytest.mark.parametrize("xlen", common.XLENS)
def test_soc_pkg_runner(xlen):
    """Build the wrapper for this XLEN and run the cocotb tests"""
    common.run("soc_pkg_tb", __file__, xlen)
