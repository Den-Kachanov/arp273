# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
xbar (rtl/cache/xbar.sv, ADR 022, plan 4.1 Task 7): the crossbar between the agents (L1D, L1I, I/O ports) and
the L2 banks. REQ and RSP go to the bank of their line (line % NBANKS), SNP and GNT to the agent in dst;
round robin at every output. Built with 3 agents and 2 banks.
"""

import random

import cocotb
import coh
import common
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

NA, NB = 3, 2


def width(kind, xlen):
    la = coh.la_w(xlen)
    return {"req": 4 + coh.AGENT_W + coh.TXN_W + la + coh.OFF_W + 5 + 1 + coh.LINE_BYTES + coh.LINE_BITS,
            "rsp": 2 + coh.AGENT_W + la + 1 + coh.LINE_BITS,
            "snp": 2 + coh.AGENT_W + la,
            "gnt": 4 + coh.AGENT_W + coh.TXN_W + 1 + coh.LINE_BITS}[kind]


def part(v, i, w):
    return (v >> (i * w)) & ((1 << w) - 1)


def join(vals, w):
    return sum(v << (i * w) for i, v in enumerate(vals))


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
    for s in ("a_req_valid_i", "a_rsp_valid_i", "b_snp_valid_i", "b_gnt_valid_i", "a_req_i", "a_rsp_i",
              "b_snp_i", "b_gnt_i"):
        getattr(dut, s).value = 0
    dut.b_req_ready_i.value = (1 << NB) - 1
    dut.b_rsp_ready_i.value = (1 << NB) - 1
    dut.a_snp_ready_i.value = (1 << NA) - 1
    dut.a_gnt_ready_i.value = (1 << NA) - 1
    dut.rst_ni.value = 0
    for _ in range(2):
        await RisingEdge(dut.clk_i)
    await FallingEdge(dut.clk_i)
    dut.rst_ni.value = 1


@cocotb.test()
async def test_routes_by_bank_and_dst(dut):
    """Every REQ/RSP reaches the bank of its line, every SNP/GNT the agent in dst, with its payload"""
    await setup(dut)
    xlen = common.xlen()
    wq, wr, ws, wg = (width(k, xlen) for k in ("req", "rsp", "snp", "gnt"))
    rng = random.Random(3)
    for _ in range(40):
        a, line = rng.randrange(NA), (0x200_0000 + rng.randrange(64))
        req = coh.pack_req(xlen, "GETS", a, line, data=rng.getrandbits(64))
        rsp = coh.pack_rsp(xlen, "SNP_DATA", a, line, 1, rng.getrandbits(64))
        b, dst = rng.randrange(NB), rng.randrange(NA)
        snp = coh.pack_snp(xlen, "RECALL", dst, line)
        gnt = coh.pack_gnt("DATA_S", dst, rng.getrandbits(64))
        await FallingEdge(dut.clk_i)
        dut.a_req_valid_i.value = 1 << a
        dut.a_req_i.value = join([req if i == a else 0 for i in range(NA)], wq)
        dut.a_rsp_valid_i.value = 1 << a
        dut.a_rsp_i.value = join([rsp if i == a else 0 for i in range(NA)], wr)
        dut.b_snp_valid_i.value = 1 << b
        dut.b_snp_i.value = join([snp if i == b else 0 for i in range(NB)], ws)
        dut.b_gnt_valid_i.value = 1 << b
        dut.b_gnt_i.value = join([gnt if i == b else 0 for i in range(NB)], wg)
        await RisingEdge(dut.clk_i)
        bank = line % NB
        assert int(dut.b_req_valid_o.value) == 1 << bank and int(dut.a_req_ready_o.value) == 1 << a
        assert part(int(dut.b_req_o.value), bank, wq) == req
        assert int(dut.b_rsp_valid_o.value) == 1 << bank and int(dut.a_rsp_ready_o.value) == 1 << a
        assert part(int(dut.b_rsp_o.value), bank, wr) == rsp
        assert int(dut.a_snp_valid_o.value) == 1 << dst and int(dut.b_snp_ready_o.value) == 1 << b
        assert part(int(dut.a_snp_o.value), dst, ws) == snp
        assert int(dut.a_gnt_valid_o.value) == 1 << dst and int(dut.b_gnt_ready_o.value) == 1 << b
        assert part(int(dut.a_gnt_o.value), dst, wg) == gnt
    await FallingEdge(dut.clk_i)
    for s in ("a_req_valid_i", "a_rsp_valid_i", "b_snp_valid_i", "b_gnt_valid_i"):
        getattr(dut, s).value = 0


@cocotb.test()
async def test_ready_waits_for_the_output(dut):
    """An input is ready only when its output takes it; a waiting input keeps its place"""
    await setup(dut)
    xlen = common.xlen()
    wq = width("req", xlen)
    await FallingEdge(dut.clk_i)
    dut.b_req_ready_i.value = 0
    dut.a_req_valid_i.value = 0b001
    dut.a_req_i.value = join([coh.pack_req(xlen, "GETM", 0, 0x200_0000), 0, 0], wq)
    await RisingEdge(dut.clk_i)
    assert int(dut.b_req_valid_o.value) == 0b01 and int(dut.a_req_ready_o.value) == 0
    await FallingEdge(dut.clk_i)
    dut.b_req_ready_i.value = 0b01
    await RisingEdge(dut.clk_i)
    assert int(dut.a_req_ready_o.value) == 0b001


@cocotb.test()
async def test_choice_held_until_accepted(dut):
    """An output that is not ready keeps its message: an input nearer the pointer that becomes valid later
    does not take its place (the receiver may have started on the first one)"""
    await setup(dut)
    xlen = common.xlen()
    wq = width("req", xlen)
    r1 = coh.pack_req(xlen, "GETS", 1, 0x200_0000)
    r0 = coh.pack_req(xlen, "GETM", 0, 0x200_0002)
    await FallingEdge(dut.clk_i)
    dut.b_req_ready_i.value = 0
    dut.a_req_valid_i.value = 0b010
    dut.a_req_i.value = join([0, r1, 0], wq)
    await RisingEdge(dut.clk_i)
    assert part(int(dut.b_req_o.value), 0, wq) == r1
    await FallingEdge(dut.clk_i)
    dut.a_req_valid_i.value = 0b011
    dut.a_req_i.value = join([r0, r1, 0], wq)
    await RisingEdge(dut.clk_i)
    assert part(int(dut.b_req_o.value), 0, wq) == r1, "the waiting message was replaced"
    await FallingEdge(dut.clk_i)
    dut.b_req_ready_i.value = 0b11
    await RisingEdge(dut.clk_i)
    assert int(dut.a_req_ready_o.value) == 0b010, "the first message must be the one taken"
    await FallingEdge(dut.clk_i)
    dut.a_req_valid_i.value = 0


@cocotb.test()
async def test_fair_rr(dut):
    """All agents asking one bank all the time: within every NA grants each agent gets one"""
    await setup(dut)
    xlen = common.xlen()
    wq = width("req", xlen)
    await FallingEdge(dut.clk_i)
    dut.a_req_valid_i.value = (1 << NA) - 1
    dut.a_req_i.value = join([coh.pack_req(xlen, "GETS", a, 0x200_0000) for a in range(NA)], wq)
    order = []
    for _ in range(4 * NA):
        await RisingEdge(dut.clk_i)
        r = int(dut.a_req_ready_o.value)
        assert bin(r).count("1") == 1
        order.append(r.bit_length() - 1)
    for k in range(0, len(order), NA):
        assert sorted(order[k:k + NA]) == list(range(NA)), order


@pytest.mark.parametrize("xlen", common.XLENS)
def test_xbar_runner(xlen):
    """Build a 3-agent, 2-bank crossbar and run the cocotb tests"""
    common.run("xbar", __file__, xlen, extra_sources=[str(common.source("xbar_route"))],
               build_args=[f"-GNAGENTS={NA}", f"-GNBANKS={NB}"])
