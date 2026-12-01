# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
The line arbiter (rtl/cache/line_arb.sv): three line ports (as three L2 banks) share one memory that stalls
at random and answers in order 0 to 3 cycles late. Every input may have up to two requests in flight.
Checked: each request goes down exactly once with its write flag, line and data; an offered request does not
change until it is taken; each response comes back to the input that sent the request, with the memory's
data; never more than DEPTH requests in flight; all inputs always requesting are served in rotation
"""

import random

import cocotb
import common
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

N, DEPTH = 3, 4
LA = 58                                        # soc_pkg::LA_W at XLEN 64; the test uses lines below 2**20
LB = 512


def line_data(line):
    return (line * 0x9E37_79B9_7F4A_7C15) & ((1 << LB) - 1) | (line << 480)


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
    dut.rst_ni.value = 0
    for s in (dut.in_req_valid_i, dut.in_req_we_i, dut.in_req_line_i, dut.in_req_data_i,
              dut.out_req_ready_i, dut.out_rsp_valid_i, dut.out_rsp_data_i):
        s.value = 0
    await RisingEdge(dut.clk_i)
    await RisingEdge(dut.clk_i)
    await FallingEdge(dut.clk_i)
    dut.rst_ni.value = 1


async def run(dut, rng, cycles, load, stall, max_lat, per_input=2):
    """random traffic; returns the inputs in the order their requests were taken"""
    la = common.xlen() - 6
    offer: list[tuple[int, int, int] | None] = [None] * N   # (we, line, data) offered by each input
    sent = [[] for _ in range(N)]              # per input: what it waits an answer for, in order
    mem = []                                   # (due cycle, input, data) in order
    order, flight, last_out = [], 0, None
    cycle = -1
    while True:
        cycle += 1
        if cycle >= cycles and not mem and all(o is None for o in offer):
            break                              # drained: the next run starts with nothing in flight
        for i in range(N):
            if cycle < cycles and offer[i] is None and len(sent[i]) < per_input and rng.random() < load:
                we = rng.random() < 0.4
                line = rng.getrandbits(20)
                offer[i] = (int(we), line, rng.getrandbits(LB) if we else 0)
        dut.in_req_valid_i.value = sum(1 << i for i in range(N) if offer[i] is not None)
        dut.in_req_we_i.value = sum((offer[i][0] if offer[i] else 0) << i for i in range(N))
        dut.in_req_line_i.value = sum((offer[i][1] if offer[i] else 0) << (i * la) for i in range(N))
        dut.in_req_data_i.value = sum((offer[i][2] if offer[i] else 0) << (i * LB) for i in range(N))
        ready = int(rng.random() >= stall)
        dut.out_req_ready_i.value = ready
        due = bool(mem) and mem[0][0] <= cycle
        dut.out_rsp_valid_i.value = int(due)
        dut.out_rsp_data_i.value = mem[0][2] if due else 0
        await Timer(1, "ns")

        rv = int(dut.in_rsp_valid_o.value)
        if due:
            _, i, data = mem.pop(0)
            assert rv == 1 << i, f"cycle {cycle}: the response of input {i} went to {rv:#b}"
            assert int(dut.in_rsp_data_o.value) == data
            assert sent[i], f"cycle {cycle}: input {i} got a response it did not wait for"
            sent[i].pop(0)
            flight -= 1
        else:
            assert rv == 0, f"cycle {cycle}: a response without the memory's"
        ov, rdy = int(dut.out_req_valid_o.value), int(dut.in_req_ready_o.value)
        if ov:
            cur = (int(dut.out_req_we_o.value), int(dut.out_req_line_o.value), int(dut.out_req_data_o.value))
            if last_out is not None:
                assert cur == last_out, f"cycle {cycle}: an offered request changed before it was taken"
            src = [i for i in range(N) if offer[i] is not None and
                   (offer[i][0], offer[i][1], offer[i][2] if offer[i][0] else cur[2]) == cur]
            assert src, f"cycle {cycle}: the memory sees a request no input offers"
        if ov and ready:
            assert bin(rdy).count("1") == 1, f"cycle {cycle}: ready {rdy:#b}"
            i = rdy.bit_length() - 1
            we, line, data = offer[i]
            assert int(dut.out_req_line_o.value) == line and int(dut.out_req_we_o.value) == we
            if we:
                assert int(dut.out_req_data_o.value) == data
            offer[i] = None
            sent[i].append(line)
            flight += 1
            assert flight <= DEPTH, f"cycle {cycle}: {flight} requests in flight"
            lat = cycle + 1 + rng.randrange(max_lat + 1)
            after = mem[-1][0] + 1 if mem else 0
            mem.append((max(lat, after), i, 0 if we else line_data(line)))
            order.append(i)
            last_out = None
        else:
            assert rdy == 0, f"cycle {cycle}: ready {rdy:#b} without a transfer"
            last_out = cur if ov else None
        await RisingEdge(dut.clk_i)
        await FallingEdge(dut.clk_i)
    return order


@cocotb.test()
async def test_responses_return_to_owner(dut):
    """Random requests of three inputs, a stalling memory answering 0-3 cycles late, up to DEPTH in flight"""
    await setup(dut)
    rng = random.Random(7)
    for load, stall, lat in ((0.5, 0.3, 3), (1.0, 0.5, 3), (0.2, 0.0, 0), (1.0, 0.0, 6)):
        order = await run(dut, rng, 3000, load, stall, lat)
        assert len(order) > 300, f"load {load} stall {stall}: only {len(order)} requests"


@cocotb.test()
async def test_fair(dut):
    """All inputs always requesting, a memory that never stalls: they are served in rotation"""
    await setup(dut)
    order = await run(dut, random.Random(1), 300, load=1.0, stall=0.0, max_lat=0, per_input=1)
    assert len(order) > 60
    assert order == [(order[0] + k) % N for k in range(len(order))], f"order {order[:12]}"


@pytest.mark.parametrize("xlen", common.XLENS)
def test_line_arb_runner(xlen):
    """Build the arbiter for three line ports and run the cocotb tests"""
    common.run("line_arb", __file__, xlen, build_args=[f"-GN={N}", f"-GDEPTH={DEPTH}"])
