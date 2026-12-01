# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
l2_bank (rtl/cache/l2_bank.sv, ADR 022, plan 4.1 Task 4): the home node of its lines. Built small (2 sets
x 4 ways) with four agents; TT = 1 and 4; the memory below stalls with probability L2_MEM_STALL (0 and 0.3).
The agents are coh.Agent BFMs that obey MSI and answer snoops from what they hold.
"""

import os
import random

import cocotb
import coh
import common
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

WAYS, SETS, NAGENTS = 4, 2, 4
BYTES = WAYS * SETS * coh.LINE_BYTES
BASE = 0x8000_0000 >> coh.OFF_W                 # first line of RAM; set = line % SETS
PERF = ["hits", "misses", "upgrades", "recalls", "invs", "back_invs", "atomics", "mem_reads", "mem_writes"]
FULL = (1 << coh.LINE_BYTES) - 1
OPS = ["add", "swap", "xor", "or", "and", "min", "max", "minu", "maxu"]


def perf(dut, name):
    v = int(dut.perf_o.value)
    return (v >> (64 * (len(PERF) - 1 - PERF.index(name)))) & ((1 << 64) - 1)


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
    xlen = common.xlen()
    home = coh.Home(dut, xlen)
    mem = coh.LineMemory(dut, float(os.environ.get("L2_MEM_STALL") or 0), seed=int(os.environ.get("SEED", "1")))
    dut.way_mask_i.value = (1 << (NAGENTS * WAYS)) - 1
    dut.resv_kill_i.value = 0
    dut.rst_ni.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk_i)
    await FallingEdge(dut.clk_i)
    dut.rst_ni.value = 1
    return home, mem, coh.Agent(home, 0), coh.Agent(home, 1)


def set_mask(dut, agent, mask):
    """the ways agent may allocate in (the L2 control block drives way_mask_i in the SoC)"""
    v = int(dut.way_mask_i.value)
    v &= ~(((1 << WAYS) - 1) << (agent * WAYS))
    dut.way_mask_i.value = v | (mask << (agent * WAYS))


def valid_ways(dut, set_):
    return [(int(dut.v_q.value) >> (set_ * WAYS + w)) & 1 for w in range(WAYS)]


async def do(agent, op, line, **kw):
    agent.request(op, line, **kw)
    return await agent.wait()


def snoops_to(home, aid, since=0):
    return [(op, line) for (c, op, dst, line) in home.snps if dst == aid and c >= since]


@cocotb.test()
async def test_gets_miss_fills_from_memory(dut):
    """A GetS that misses reads memory once and grants S with the memory's line"""
    home, mem, a0, _ = await setup(dut)
    assert await do(a0, "GETS", BASE) == ("DATA_S", coh.pattern(BASE))
    assert mem.reads == 1 and perf(dut, "misses") == 1 and perf(dut, "mem_reads") == 1


@cocotb.test()
async def test_getm_then_puts_back_dirty(dut):
    """A dirty line put back by its owner is what the next reader gets"""
    home, mem, a0, a1 = await setup(dut)
    assert (await do(a0, "GETM", BASE))[0] == "DATA_M"
    a0.store(BASE, 0x1234_5678)
    assert (await do(a0, "PUTM", BASE))[0] == "PUT_ACK"
    assert await do(a1, "GETS", BASE) == ("DATA_S", 0x1234_5678)
    assert not snoops_to(home, 0)


@cocotb.test()
async def test_getm_recalls_owner(dut):
    """GetM to a line held in M elsewhere: Recall to the owner, its dirty data go to the requester"""
    home, mem, a0, a1 = await setup(dut)
    await do(a0, "GETM", BASE)
    a0.store(BASE, 0xD0D0)
    assert await do(a1, "GETM", BASE) == ("DATA_M", 0xD0D0)
    assert snoops_to(home, 0) == [("RECALL", BASE)]
    assert BASE not in a0.state and perf(dut, "recalls") == 1


@cocotb.test()
async def test_gets_downgrades_owner(dut):
    """GetS to a line in M elsewhere: Downgrade; both share it, and a later GetM invalidates the other"""
    home, mem, a0, a1 = await setup(dut)
    await do(a0, "GETM", BASE)
    a0.store(BASE, 0xBEEF)
    assert await do(a1, "GETS", BASE) == ("DATA_S", 0xBEEF)
    assert snoops_to(home, 0) == [("DOWNGRADE", BASE)] and a0.state[BASE] == "S"
    assert (await do(a1, "GETM", BASE))[0] == "GRANT_M"
    assert snoops_to(home, 0) == [("DOWNGRADE", BASE), ("INV", BASE)]


@cocotb.test()
async def test_upgrade_without_data(dut):
    """GetM from a sharer: the other sharer is invalidated, the requester gets GrantM without data"""
    home, mem, a0, a1 = await setup(dut)
    await do(a0, "GETS", BASE)
    await do(a1, "GETS", BASE)
    assert (await do(a0, "GETM", BASE))[0] == "GRANT_M"
    assert snoops_to(home, 1) == [("INV", BASE)] and not snoops_to(home, 0)
    assert perf(dut, "upgrades") == 1 and perf(dut, "invs") == 1


@cocotb.test()
async def test_read_once_records_nothing(dut):
    """ReadOnce downgrades an M owner and is not recorded as a sharer"""
    home, mem, a0, a1 = await setup(dut)
    await do(a0, "GETM", BASE)
    a0.store(BASE, 0xCAFE)
    assert await do(a1, "READ_ONCE", BASE) == ("READ_DATA", 0xCAFE)
    assert snoops_to(home, 0) == [("DOWNGRADE", BASE)]
    assert (await do(a0, "GETM", BASE))[0] == "GRANT_M"
    assert not snoops_to(home, 1), "the reader was recorded as a sharer"


@cocotb.test()
async def test_write_once_merges_strobes(dut):
    """WriteOnce of bytes 3..5 changes those bytes only, also over a dirty copy in an L1"""
    home, mem, a0, a1 = await setup(dut)
    strb, new = 0b111000, (1 << coh.LINE_BITS) - 1
    assert (await do(a1, "WRITE_ONCE", BASE, strb=strb, data=new))[0] == "WRITE_ACK"
    assert await do(a0, "GETS", BASE) == ("DATA_S", coh.merge(coh.pattern(BASE), new, strb))
    line = BASE + SETS
    await do(a0, "GETM", line)
    a0.store(line, 0x1111_2222_3333_4444_5555)
    await do(a1, "WRITE_ONCE", line, strb=strb, data=0)
    assert snoops_to(home, 0) == [("RECALL", line)]
    assert await do(a1, "READ_ONCE", line) == ("READ_DATA", coh.merge(0x1111_2222_3333_4444_5555, 0, strb))


async def atomic(agent, line, op, off, nbytes, operand):
    strb = ((1 << nbytes) - 1) << off
    return await do(agent, "ATOMIC", line, offset=off, atop=coh.ATOP[op], strb=strb, data=operand << (8 * off))


@cocotb.test()
async def test_atomics_match_reference(dut):
    """Every AMO, .W and .D, edge operands, at several offsets, against the amo_unit semantics"""
    home, mem, a0, a1 = await setup(dut)
    xlen = common.xlen()
    ref = {BASE: coh.pattern(BASE)}
    sizes = [(4, 0), (4, 4), (4, 12)] + ([(8, 0), (8, 24)] if xlen == 64 else [])
    for op in OPS:
        for nbytes, off in sizes:
            for v in common.edge_values(8 * nbytes):
                agent = a0 if v & 1 else a1
                old_line = ref[BASE]
                g = await atomic(agent, BASE, op, off, nbytes, v)
                assert g[0] == "ATOMIC_RESP"
                old = coh.word(old_line, off, nbytes)
                assert coh.word(g[1], off, nbytes) == old, f"{op}.{nbytes} @{off} old"
                r = coh.amo(op, old, v, nbytes)
                ref[BASE] = coh.merge(old_line, r << (8 * off), ((1 << nbytes) - 1) << off)
    assert await do(a0, "GETS", BASE) == ("DATA_S", ref[BASE])
    assert perf(dut, "atomics") == len(OPS) * len(sizes) * 5


@cocotb.test()
async def test_atomic_recalls_requesters_own_copy(dut):
    """An atomic to a line the requester holds dirty in M sees its own store (plan Review Focus 4)"""
    home, mem, a0, a1 = await setup(dut)
    await do(a0, "GETM", BASE)
    a0.store(BASE, 41)
    g = await atomic(a0, BASE, "add", 0, 4, 1)
    assert coh.word(g[1], 0, 4) == 41 and snoops_to(home, 0) == [("RECALL", BASE)]
    assert coh.word((await do(a1, "GETS", BASE))[1], 0, 4) == 42


@cocotb.test()
async def test_lr_sc(dut):
    """SC succeeds after LR; fails after another agent's GetM; survives the agent's own PutM"""
    home, mem, a0, a1 = await setup(dut)
    n = 8 if common.xlen() == 64 else 4
    assert (await atomic(a0, BASE, "lr", 0, n, 0))[0] == "ATOMIC_RESP"
    assert coh.word((await atomic(a0, BASE, "sc", 0, n, 7))[1], 0, n) == 0
    assert coh.word((await do(a1, "READ_ONCE", BASE))[1], 0, n) == 7

    line = BASE + SETS
    await atomic(a0, line, "lr", 0, n, 0)
    await do(a1, "GETM", line)
    a1.store(line, 99)
    assert coh.word((await atomic(a0, line, "sc", 0, n, 5))[1], 0, n) == 1
    assert (await do(a1, "PUTM", line))[0] == "PUT_ACK"
    assert coh.word((await do(a0, "READ_ONCE", line))[1], 0, n) == 99

    line = BASE + 2 * SETS
    await atomic(a0, line, "lr", 0, n, 0)
    await do(a0, "GETM", line)
    a0.store(line, 3)
    await do(a0, "PUTM", line)
    assert coh.word((await atomic(a0, line, "sc", 0, n, 6))[1], 0, n) == 0
    assert coh.word((await do(a1, "READ_ONCE", line))[1], 0, n) == 6


@cocotb.test()
async def test_mask_limits_victims(dut):
    """Agent 1 may allocate in way 0 only: its four lines of one set all replace way 0, agent 0's lines in
    ways 1 and 2 stay, way 3 stays empty"""
    home, mem, a0, a1 = await setup(dut)
    set_mask(dut, 1, 0b0001)
    a2 = coh.Agent(home, 2)
    own = [BASE + SETS * k for k in range(3)]            # set 0, ways 0, 1, 2 (an invalid way goes first)
    for ln in own:
        await do(a0, "GETS", ln)
    for k in range(3, 7):
        assert (await do(a1, "GETS", BASE + SETS * k))[0] == "DATA_S"
    assert valid_ways(dut, 0) == [1, 1, 1, 0]
    assert own[0] not in a0.state, "the line in way 0 was not back-invalidated"
    reads = mem.reads
    for ln in own[1:]:
        assert await do(a2, "READ_ONCE", ln) == ("READ_DATA", coh.pattern(ln))
    assert mem.reads == reads, "a line outside agent 1's ways was replaced"


@cocotb.test()
async def test_zero_mask_means_no_allocate(dut):
    """An I/O agent with no ways (and any agent with alloc = 0) is served from memory and allocates
    nothing: ReadOnce, WriteOnce (partial: read-merge-write; whole line: no read), AMO, LR/SC; a later GetS
    sees every write; a line the L2 holds is still served from the L2"""
    home, mem, a0, a1 = await setup(dut)
    set_mask(dut, 1, 0)
    ln = BASE + 1
    reads = mem.reads
    for _ in range(2):
        assert await do(a1, "READ_ONCE", ln) == ("READ_DATA", coh.pattern(ln))
    assert mem.reads == reads + 2 and not any(valid_ways(dut, 1))
    strb, new = 0xF0F0, coh.pattern(ln, salt=1)
    assert (await do(a1, "WRITE_ONCE", ln, strb=strb, data=new))[0] == "WRITE_ACK"
    ref = coh.merge(coh.pattern(ln), new, strb)
    assert await do(a1, "READ_ONCE", ln) == ("READ_DATA", ref)
    reads = mem.reads
    full = coh.pattern(ln, salt=2)
    assert (await do(a1, "WRITE_ONCE", ln, strb=FULL, data=full))[0] == "WRITE_ACK"
    assert mem.reads == reads, "a whole-line WriteOnce without allocation read the line first"
    ref = full
    g = await atomic(a1, ln, "add", 8, 4, 5)
    assert g[0] == "ATOMIC_RESP" and coh.word(g[1], 8, 4) == coh.word(ref, 8, 4)
    ref = coh.merge(ref, coh.amo("add", coh.word(ref, 8, 4), 5, 4) << 64, 0xF << 8)
    await atomic(a1, ln, "lr", 16, 4, 0)
    assert coh.word((await atomic(a1, ln, "sc", 16, 4, 0x1234))[1], 16, 4) == 0
    ref = coh.merge(ref, 0x1234 << 128, 0xF << 16)
    assert coh.word((await atomic(a1, ln, "sc", 16, 4, 0x9999))[1], 16, 4) == 1, "SC without a reservation"
    assert not any(valid_ways(dut, 1)), "a request without allocation took a way"
    assert await do(a0, "GETS", ln) == ("DATA_S", ref)
    reads = mem.reads
    assert await do(a1, "READ_ONCE", ln, alloc=0) == ("READ_DATA", ref)
    assert mem.reads == reads, "a line the L2 holds was read from memory again"
    other = BASE + 3
    assert await do(a0, "READ_ONCE", other, alloc=0) == ("READ_DATA", coh.pattern(other))
    assert valid_ways(dut, 1).count(1) == 1, "ReadOnce with alloc = 0 took a way"


@cocotb.test()
async def test_inclusive_victim_recalls(dut):
    """WAYS + 1 lines of one set: the victim's owner is recalled and its data reach memory"""
    home, mem, a0, a1 = await setup(dut)
    lines = [BASE + SETS * k for k in range(WAYS + 1)]
    for k, ln in enumerate(lines[:WAYS]):
        await do(a0, "GETM", ln)
        a0.store(ln, 0x100 + k)
    await do(a1, "GETM", lines[WAYS])
    recalled = snoops_to(home, 0)
    assert len(recalled) == 1 and recalled[0][0] == "RECALL"
    victim = recalled[0][1]
    for _ in range(20):
        await RisingEdge(dut.clk_i)
    assert mem.data[victim] == 0x100 + lines.index(victim)
    assert victim not in a0.state and perf(dut, "back_invs") == 1 and perf(dut, "mem_writes") == 1


@cocotb.test()
async def test_inclusive_victim_invalidates_sharers(dut):
    """WAYS + 1 lines of one set: the sharers of the victim are invalidated before it leaves the L2"""
    home, mem, a0, a1 = await setup(dut)
    lines = [BASE + SETS * k for k in range(WAYS + 1)]
    for ln in lines[:WAYS]:
        await do(a0, "GETS", ln)
    await do(a1, "GETM", lines[WAYS])
    invs = snoops_to(home, 0)
    assert len(invs) == 1 and invs[0][0] == "INV"
    assert invs[0][1] not in a0.state and perf(dut, "back_invs") == 1 and perf(dut, "mem_writes") == 0


@cocotb.test()
async def test_cold_start_all_miss(dut):
    """After reset every line misses, whatever the tag array held (state bits are reset)"""
    home, mem, a0, a1 = await setup(dut)
    for k in range(WAYS * SETS):
        assert (await do(a0, "GETS", BASE + k))[1] == coh.pattern(BASE + k)
    assert perf(dut, "misses") == WAYS * SETS and perf(dut, "hits") == 0


@cocotb.test()
async def test_busy_line_serializes(dut):
    """Two GetM to one line in the same cycle: the second waits until the first has its grant"""
    home, mem, a0, a1 = await setup(dut)
    a0.request("GETM", BASE)
    a1.request("GETM", BASE)
    await a0.wait()
    await a1.wait()
    g = [(c, op, dst) for (c, op, dst, txn, err, data) in home.gnts]
    assert [x[1:] for x in g] == [("DATA_M", 0), ("DATA_M", 1)]
    recall = [c for (c, op, dst, line) in home.snps if op == "RECALL" and dst == 0]
    assert len(recall) == 1 and g[0][0] < recall[0] < g[1][0]
    assert a1.data[BASE] == coh.pattern(BASE)


@cocotb.test()
async def test_random_traffic_against_reference(dut):
    """Two MSI agents, seeded random requests over 12 lines in 2 sets; every grant checked against a reference"""
    home, mem, a0, a1 = await setup(dut)
    xlen = common.xlen()
    rng = random.Random(int(os.environ.get("SEED", "1")))
    lines = [BASE + k for k in range(12)]
    ref = {ln: coh.pattern(ln) for ln in lines}
    nreq = int(os.environ.get("L2_RANDOM_REQS", "5000"))
    count = [0]

    def checker(agent):
        def on_grant(pending, op, data):
            pop, line, extra = pending[0], pending[1], agent.extra
            if op in ("DATA_S", "DATA_M", "READ_DATA"):
                assert data == ref[line], f"agent {agent.id} {pop} {line:#x}: {data:#x} != {ref[line]:#x}"
            elif op == "WRITE_ACK":
                ref[line] = coh.merge(ref[line], extra["data"], extra["strb"])
            elif op == "ATOMIC_RESP":
                nb, off = extra["n"], extra["offset"]
                old = coh.word(ref[line], off, nb)
                assert coh.word(data, off, nb) == old, f"agent {agent.id} AMO {line:#x}"
                r = coh.amo(extra["op"], old, extra["v"], nb)
                ref[line] = coh.merge(ref[line], r << (8 * off), ((1 << nb) - 1) << off)
            count[0] += 1
        return on_grant

    async def run(agent):
        agent.on_grant = checker(agent)
        while count[0] < nreq:
            ln = rng.choice(lines)
            st = agent.state.get(ln)
            agent.extra = {}
            if st in ("S", "M") and rng.random() < 0.3:
                # a load hit in the L1: must see the newest value (a stale S copy fails here)
                assert agent.data[ln] == ref[ln], f"agent {agent.id} load hit {ln:#x} in {st} is stale"
                await RisingEdge(dut.clk_i)
                continue
            if st == "M" and rng.random() < 0.5:
                v = rng.getrandbits(coh.LINE_BITS)
                agent.store(ln, v)
                ref[ln] = v
                await RisingEdge(dut.clk_i)
                continue
            if st == "M":
                op = "PUTM"
            elif st == "S":
                op = rng.choice(["GETM", "PUTS", "READ_ONCE"])
            else:
                op = rng.choice(["GETS", "GETM", "READ_ONCE", "WRITE_ONCE", "ATOMIC"])
            kw = {}
            if op == "WRITE_ONCE":
                kw = {"strb": rng.getrandbits(coh.LINE_BYTES), "data": rng.getrandbits(coh.LINE_BITS)}
                agent.extra = dict(kw)
            elif op == "ATOMIC":
                nb = 8 if xlen == 64 and rng.random() < 0.5 else 4
                off = nb * rng.randrange(coh.LINE_BYTES // nb)
                aop, v = rng.choice(OPS), rng.getrandbits(8 * nb)
                agent.extra = {"n": nb, "offset": off, "op": aop, "v": v}
                kw = {"offset": off, "atop": coh.ATOP[aop], "strb": ((1 << nb) - 1) << off, "data": v << (8 * off)}
            agent.request(op, ln, **kw)
            await agent.wait(limit=5000)

    t0 = cocotb.start_soon(run(a0))
    t1 = cocotb.start_soon(run(a1))
    await t0
    await t1
    assert perf(dut, "back_invs") > 0, "the test never evicted a line held by an agent"


@cocotb.test()
async def test_random_four_agents(dut):
    """Four MSI agents at once: several transactions in the table, fills, write-backs and snoop data overlap"""
    home, mem, a0, a1 = await setup(dut)
    agents = [a0, a1, coh.Agent(home, 2), coh.Agent(home, 3)]
    rng = random.Random(int(os.environ.get("SEED", "1")) + 17)
    lines = [BASE + k for k in range(12)]
    ref = {ln: coh.pattern(ln) for ln in lines}
    count = [0]
    nreq = int(os.environ.get("L2_RANDOM_REQS", "5000"))

    def checker(agent):
        def on_grant(pending, op, data):
            if op in ("DATA_S", "DATA_M", "READ_DATA"):
                assert data == ref[pending[1]], f"agent {agent.id} {pending[0]} {pending[1]:#x}: stale data"
            count[0] += 1
        return on_grant

    async def run(agent):
        agent.on_grant = checker(agent)
        while count[0] < nreq:
            ln = rng.choice(lines)
            st = agent.state.get(ln)
            if st in ("S", "M") and rng.random() < 0.3:
                assert agent.data[ln] == ref[ln], f"agent {agent.id} load hit {ln:#x} is stale"
                await RisingEdge(dut.clk_i)
                continue
            if st == "M" and rng.random() < 0.5:
                v = rng.getrandbits(coh.LINE_BITS)
                agent.store(ln, v)
                ref[ln] = v
                await RisingEdge(dut.clk_i)
                continue
            op = "PUTM" if st == "M" else rng.choice(["GETM", "PUTS"]) if st == "S" else \
                rng.choice(["GETS", "GETM", "READ_ONCE"])
            agent.request(op, ln)
            await agent.wait(limit=5000)

    tasks = [cocotb.start_soon(run(a)) for a in agents]
    for t in tasks:
        await t


@pytest.mark.parametrize("stall", ["0", "0.3"])
@pytest.mark.parametrize("tt", [1, 4])
@pytest.mark.parametrize("xlen", common.XLENS)
def test_l2_bank_runner(xlen, tt, stall):
    """Build a 2-set x 4-way bank with two agents and run the cocotb tests"""
    common.run("l2_bank", __file__, xlen,
               extra_sources=[str(common.source("sram"))],
               build_args=[f"-GWAYS={WAYS}", f"-GBYTES={BYTES}", f"-GNAGENTS={NAGENTS}", f"-GTT={tt}"],
               extra_env={"L2_MEM_STALL": stall})
