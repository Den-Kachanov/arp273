# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
The power controller (rtl/soc/pmu.sv, plan 6 Task 2) with two domains, the domains modelled here: they
answer pwr_req with an accept or a deny after a few cycles and online_req with online_done. Checked: every
edge of the state graph for RETENTION and OFF, with the controls of each step (isolation, the two clocks, the
two resets); a deny; a wake asked for while entering; wakes by an enabled line only and by a target write;
target writes in every state; the last-hart rule and system suspend; the counters (their sum is the cycle
count) and the latencies; a domain that leaves the reset in OFF (START_OFF) until hart_start; the register
map for both XLEN.
"""

import os

import cocotb
import common
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

RUN, CG, RET, OFF = 0, 1, 2, 3
TARGET, STATUS, MASK, RESUME, OPAQUE = 0x00, 0x08, 0x10, 0x18, 0x20
CYC = 0x28                         # + 8 k: RUN, CLOCK_GATED, RETENTION, OFF
ENTRIES, LENT, LEXIT = 0x48, 0x50, 0x58
SYS, NDOM_REG = 0xF00, 0xF08
MSIP, MTIP, MEIP = 1 << 3, 1 << 7, 1 << 11
NDOM = 2


def bit(sig, d):
    return (int(sig.value) >> d) & 1


class Pmu:
    """the register port and the domains' side, driven between falling edges"""

    def __init__(self, dut):
        self.dut = dut
        self.sleep = [0] * NDOM
        self.lines = [0] * NDOM               # MEIP, MTIP, MSIP as wake_i bits 2, 1, 0
        self.answer = ["accept"] * NDOM       # "accept", "deny" or None (no answer)
        self.answer_after = [3] * NDOM
        self.online_after = [2] * NDOM
        self.req_seen = [0] * NDOM
        self.onl_seen = [0] * NDOM
        self.cycle = 0
        self.port = None                      # (addr, we, data, strb) for the next cycle
        self.got = False                      # its response arrived
        self.rsp = 0

    async def start(self):
        dut = self.dut
        cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
        dut.rst_ni.value = 0
        for s in (dut.req_valid_i, dut.req_addr_i, dut.req_we_i, dut.req_wstrb_i, dut.req_wdata_i, dut.sleep_i,
                  dut.wake_i, dut.pwr_accept_i, dut.pwr_deny_i, dut.online_done_i):
            s.value = 0
        for _ in range(3):
            await RisingEdge(dut.clk_i)
        await FallingEdge(dut.clk_i)
        dut.rst_ni.value = 1
        self.cycle = 0
        cocotb.start_soon(self.loop())

    async def loop(self):
        """every cycle: the domains answer; the port request is presented for one cycle"""
        dut = self.dut
        while True:
            acc = deny = done = 0
            for d in range(NDOM):
                if bit(dut.pwr_req_o, d):
                    self.req_seen[d] += 1
                    if self.answer[d] and self.req_seen[d] == self.answer_after[d]:
                        if self.answer[d] == "accept":
                            acc |= 1 << d
                        else:
                            deny |= 1 << d
                else:
                    self.req_seen[d] = 0
                if bit(dut.online_req_o, d):
                    self.onl_seen[d] += 1
                    if self.onl_seen[d] == self.online_after[d]:
                        done |= 1 << d
                else:
                    self.onl_seen[d] = 0
            dut.pwr_accept_i.value = acc
            dut.pwr_deny_i.value = deny
            dut.online_done_i.value = done
            dut.sleep_i.value = sum(s << d for d, s in enumerate(self.sleep))
            dut.wake_i.value = sum(v << (3 * d) for d, v in enumerate(self.lines))
            if self.port:
                a, we, data, strb = self.port
                dut.req_valid_i.value = 1
                dut.req_addr_i.value = a
                dut.req_we_i.value = we
                dut.req_wdata_i.value = data
                dut.req_wstrb_i.value = strb
                self.port = None
                sent = True
            else:
                dut.req_valid_i.value = 0
                sent = False
            await RisingEdge(dut.clk_i)
            self.cycle += 1
            await Timer(1, "ns")
            if sent:                          # the response: in the cycle after the one that took the request
                assert int(dut.rsp_valid_o.value), "no response a cycle after the request"
                self.rsp = int(dut.rsp_data_o.value)
                self.got = True
            await FallingEdge(dut.clk_i)

    async def tick(self, n=1):
        for _ in range(n):
            await FallingEdge(self.dut.clk_i)

    async def access(self, addr, we, data=0):
        """one 64-bit register (two halves with XLEN = 32); returns the value read"""
        x = common.xlen()
        out = 0
        for half in range(64 // x):
            a = addr + 4 * half
            part = (data >> (32 * half)) & common.mask() if x == 32 else data
            self.got = False
            self.port = (a, we, part, (1 << (x // 8)) - 1)
            while not self.got:
                await self.tick()
            out |= self.rsp << (32 * half)
        return out

    async def write(self, addr, data):
        await self.access(addr, 1, data)

    async def read(self, addr):
        return await self.access(addr, 0)

    def ctl(self, d):
        """the controls of domain d: (iso, clk_en, core_en, rst_n, core_rst_n, pwr_req, online_req)"""
        dut = self.dut
        return (bit(dut.iso_o, d), bit(dut.clk_en_o, d), bit(dut.core_en_o, d), bit(dut.rst_no, d),
                bit(dut.core_rst_no, d), bit(dut.pwr_req_o, d), bit(dut.online_req_o, d))

    async def status(self, d):
        s = await self.read(0x80 * d + STATUS)
        return {"state": s & 3, "busy": (s >> 2) & 1, "deny": (s >> 3) & 3, "warm": (s >> 5) & 1,
                "waking": (s >> 6) & 1}

    async def wait_ctl(self, d, pred, limit=50):
        for _ in range(limit):
            if pred(self.ctl(d)):
                return
            await self.tick()
        raise AssertionError(f"domain {d}: condition not reached in {limit} cycles, controls {self.ctl(d)}")


RUNNING = (0, 1, 1, 1, 1, 0, 0)


async def setup(dut):
    p = Pmu(dut)
    await p.start()
    await p.tick()
    return p


async def enter(p, d, state, mask=MTIP):
    """target `state`, then the hart sleeps: the domain goes down to SLEEP"""
    await p.write(0x80 * d + MASK, mask)
    await p.write(0x80 * d + TARGET, state)
    p.sleep[d] = 1
    await p.wait_ctl(d, lambda c: c[1] == 0)


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_register_map(dut):
    """resume_addr and opaque keep 64 bits; wake_mask keeps bits 3, 7, 11 only; counters and NDOM read only;
    other addresses read 0; target reads back the pending state"""
    p = await setup(dut)
    for d in range(NDOM):
        await p.write(0x80 * d + RESUME, 0x8000_1234_5678_9ABC + d)
        await p.write(0x80 * d + OPAQUE, 0xFEDC_BA98_7654_3210 ^ d)
        await p.write(0x80 * d + MASK, (1 << 64) - 1)
    for d in range(NDOM):
        assert await p.read(0x80 * d + RESUME) == 0x8000_1234_5678_9ABC + d
        assert await p.read(0x80 * d + OPAQUE) == 0xFEDC_BA98_7654_3210 ^ d
        assert await p.read(0x80 * d + MASK) == MSIP | MTIP | MEIP
    await p.write(CYC, 0)
    assert await p.read(CYC) > 10, "a write cleared the RUN counter"
    assert await p.read(NDOM_REG) == NDOM
    await p.write(NDOM_REG, 7)
    assert await p.read(NDOM_REG) == NDOM
    assert await p.read(0x60) == 0
    assert await p.read(0x80 * NDOM) == 0
    await p.write(SYS, 1)
    assert await p.read(SYS) == 1
    await p.write(TARGET, RET)
    assert await p.read(TARGET) == RET
    await p.write(TARGET, 2)            # CLOCK_GATED is not a target: ignored
    assert await p.read(TARGET) == RET
    await p.write(TARGET, 0)            # a running domain forgets its pending target
    assert await p.read(TARGET) == 0


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_retention_round_trip(dut):
    """RUN, CLOCK_GATED, ENTER, ISO, SLEEP, WAKE, ONLINE, RUN with the controls of each step; RETENTION keeps
    the resets released; a wake by an enabled line"""
    p = await setup(dut)
    assert p.ctl(0) == RUNNING
    p.sleep[0] = 1
    await p.tick(2)
    assert (await p.status(0))["state"] == CG, "WFI without a target: CLOCK_GATED"
    p.sleep[0] = 0
    await p.write(MASK, MTIP)
    await p.write(TARGET, RET)
    await p.tick(5)
    assert p.ctl(0) == RUNNING, "entered without the hart sleeping"
    p.sleep[0] = 1
    await p.wait_ctl(0, lambda c: c[5] == 1)
    assert p.ctl(0) == (0, 1, 1, 1, 1, 1, 0), "ENTER: the request, everything else as in RUN"
    await p.wait_ctl(0, lambda c: c[0] == 1)
    assert p.ctl(0) == (1, 1, 0, 1, 1, 0, 0), "ISO: isolation on with the L1 clock still running"
    await p.tick()
    assert p.ctl(0) == (1, 0, 0, 1, 1, 0, 0), "SLEEP: clocks stopped, no reset in RETENTION"
    s = await p.status(0)
    assert s["state"] == RET and s["busy"] == 1 and s["deny"] == 0 and s["waking"] == 0
    assert await p.read(TARGET) == 0, "the target stays pending after the entry"
    p.lines[0] = 0b101                  # MEIP and MSIP: not in the mask
    await p.tick(10)
    assert p.ctl(0)[1] == 0, "a line outside wake_mask woke the domain"
    p.lines[0] = 0b010                  # MTIP
    p.online_after[0] = 12              # long enough to read the status while waking
    await p.wait_ctl(0, lambda c: c[1] == 1)
    assert p.ctl(0) == (1, 1, 0, 1, 1, 0, 0), "WAKE: clocks on, still isolated, the core still stopped"
    await p.wait_ctl(0, lambda c: c[6] == 1)
    assert p.ctl(0) == (0, 1, 0, 1, 1, 0, 1), "ONLINE: isolation off, the core still stopped"
    s = await p.status(0)
    assert s["waking"] == 1 and s["busy"] == 1 and s["state"] == RET, s
    p.sleep[0] = 0
    p.lines[0] = 0
    await p.wait_ctl(0, lambda c: c == RUNNING)
    s = await p.status(0)
    assert s == {"state": RUN, "busy": 0, "deny": 0, "warm": 0, "waking": 0}
    assert await p.read(ENTRIES) == 1


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_off_round_trip(dut):
    """OFF: the domain is in reset while asleep; the wake resets it for 2 cycles with the clocks running and
    holds the core in reset until RUN (its clock on); status.warm afterwards"""
    p = await setup(dut)
    await enter(p, 0, OFF, mask=MEIP)
    assert p.ctl(0) == (1, 0, 0, 0, 0, 0, 0), "SLEEP in OFF: isolated, clocks off, both resets"
    assert (await p.status(0))["state"] == OFF
    p.lines[0] = 0b100
    await p.wait_ctl(0, lambda c: c[1] == 1)
    seen = []
    while not p.ctl(0)[6]:
        seen.append(p.ctl(0))
        assert len(seen) < 10, f"no ONLINE after the wake from OFF: {seen}"
        await p.tick()
    assert seen == [(1, 1, 1, 0, 0, 0, 0)] * 2, f"WAKE from OFF: 2 cycles of reset with clocks, got {seen}"
    assert p.ctl(0) == (0, 1, 1, 1, 0, 0, 1), "ONLINE: the L1s out of reset, the core still in reset"
    p.sleep[0] = 0
    p.lines[0] = 0
    await p.wait_ctl(0, lambda c: c == RUNNING)
    assert await p.status(0) == {"state": RUN, "busy": 0, "deny": 0, "warm": 1, "waking": 0}
    # the next entry clears warm
    await enter(p, 0, RET)
    assert (await p.status(0))["warm"] == 0


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_deny_returns_to_run(dut):
    """The domain denies (an interrupt came during its flush): RUN, deny = 1, the target dropped, no entry
    counted; the next WFI does not enter again"""
    p = await setup(dut)
    p.answer[0] = "deny"
    await p.write(TARGET, RET)
    p.sleep[0] = 1
    await p.wait_ctl(0, lambda c: c[5] == 1)
    await p.wait_ctl(0, lambda c: c[5] == 0)
    assert p.ctl(0) == RUNNING
    assert await p.status(0) == {"state": CG, "busy": 0, "deny": 1, "warm": 0, "waking": 0}
    assert await p.read(TARGET) == 0
    assert await p.read(ENTRIES) == 0
    await p.tick(10)
    assert p.ctl(0) == RUNNING, "a denied entry was tried again"


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_wake_during_entry(dut):
    """A target write of 0 (hart_start, or software changing its mind) while the domain enters: the entry
    completes and the domain wakes at once, without a wake line"""
    p = await setup(dut)
    p.answer_after[0] = 12
    await p.write(MASK, MTIP)
    await p.write(TARGET, OFF)
    p.sleep[0] = 1
    await p.wait_ctl(0, lambda c: c[5] == 1)
    await p.write(TARGET, 0)
    await p.wait_ctl(0, lambda c: c[1] == 0)
    p.sleep[0] = 0
    await p.wait_ctl(0, lambda c: c == RUNNING, limit=20)
    assert (await p.status(0))["warm"] == 1


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_wake_by_target_write(dut):
    """A domain stopped with wake_mask 0 (hart_stop) ignores every line and wakes only by a target write"""
    p = await setup(dut)
    await enter(p, 1, OFF, mask=0)
    p.lines[1] = 0b111
    await p.tick(20)
    assert p.ctl(1)[1] == 0, "a stopped domain woke on a line"
    p.lines[1] = 0
    await p.write(0x80 + TARGET, 0)
    p.sleep[1] = 0
    await p.wait_ctl(1, lambda c: c == RUNNING)
    assert (await p.status(1))["warm"] == 1


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_target_write_while_busy(dut):
    """A deep target written to a sleeping domain is ignored (it stays asleep, the target stays 0); a deep
    target written to the other domain does not touch this one"""
    p = await setup(dut)
    await enter(p, 0, RET)
    await p.write(TARGET, OFF)
    assert await p.read(TARGET) == 0
    assert (await p.status(0))["state"] == RET
    await p.write(0x80 + MASK, MSIP)
    await p.write(0x80 + TARGET, RET)
    assert await p.read(0x80 + TARGET) == RET
    assert (await p.status(0))["state"] == RET
    p.lines[0] = 0b010
    p.sleep[0] = 0
    await p.wait_ctl(0, lambda c: c == RUNNING)
    assert (await p.status(0))["state"] == RUN, "RETENTION woke as OFF"
    assert (await p.status(0))["warm"] == 0


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_entry_waits_for_sleep(dut):
    """The request goes out only while the hart sleeps in WFI; a hart that leaves WFI before the request
    keeps its target for the next WFI"""
    p = await setup(dut)
    await p.write(TARGET, RET)
    await p.tick(10)
    assert p.ctl(0)[5] == 0
    p.sleep[0] = 1
    await p.wait_ctl(0, lambda c: c[5] == 1, limit=3)


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_counters_sum_to_cycles(dut):
    """Cycles in RUN + CLOCK_GATED + RETENTION + OFF = cycles since the reset, each state counted where it
    was spent; entry and exit latencies are the cycles of request to accept and wake to RUN"""
    p = await setup(dut)
    p.answer_after[0] = 5
    p.online_after[0] = 4
    p.sleep[0] = 1
    await p.tick(30)
    p.sleep[0] = 0
    await enter(p, 0, RET)
    await p.tick(40)
    p.lines[0] = 0b010
    await p.wait_ctl(0, lambda c: c == RUNNING)
    p.lines[0] = 0
    p.sleep[0] = 0
    await enter(p, 0, OFF)
    await p.tick(25)
    p.lines[0] = 0b010
    await p.wait_ctl(0, lambda c: c == RUNNING)
    p.lines[0] = 0
    p.sleep[0] = 0
    await p.tick(3)
    c0 = p.cycle
    vals = [await p.read(CYC + 8 * k) for k in range(4)]
    # each read takes 2 cycles; the counters were read in that order, so allow for the cycles between reads
    total = vals[0] + vals[1] + vals[2] + vals[3]
    assert abs(total - c0) <= 8, f"counters {vals} sum {total}, cycles {c0}"
    assert vals[1] >= 30 and vals[2] >= 40 and vals[3] >= 25, vals
    assert await p.read(ENTRIES) == 2
    assert await p.read(LENT) == 5, "entry latency: 5 cycles of request"
    assert await p.read(LEXIT) == 2 + 4, "exit latency from OFF: 2 cycles WAKE + 4 ONLINE"


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_last_hart_cannot_stop(dut):
    """With the other domain off, a stop with wake_mask 0 is refused at the write (deny = 2, target stays 0);
    with a wake line enabled it is allowed; with the other running it is allowed"""
    p = await setup(dut)
    await enter(p, 1, OFF, mask=0)
    await p.write(MASK, 0)
    await p.write(TARGET, OFF)
    assert await p.read(TARGET) == 0
    assert (await p.status(0))["deny"] == 2
    p.sleep[0] = 1
    await p.tick(10)
    assert p.ctl(0) == RUNNING, "the last hart stopped itself"
    await p.write(MASK, MTIP)
    await p.write(TARGET, OFF)
    assert await p.read(TARGET) == OFF
    assert (await p.status(0))["deny"] == 0
    await p.wait_ctl(0, lambda c: c[1] == 0)


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_system_suspend_allows_it(dut):
    """System suspend allowed: the last hart may stop with wake_mask 0"""
    p = await setup(dut)
    await enter(p, 1, OFF, mask=0)
    await p.write(SYS, 1)
    await p.write(MASK, 0)
    await p.write(TARGET, OFF)
    assert await p.read(TARGET) == OFF


@common.skip_when(lambda: os.environ.get("START_OFF", "0") != "0", "not with START_OFF")
@cocotb.test()
async def test_other_domain_pending_counts_as_gone(dut):
    """Domain 1 has a stop pending (target OFF, mask 0): it no longer counts as able to wake domain 0, so
    domain 0's stop with mask 0 is refused (two harts stopping at once cannot both succeed)"""
    p = await setup(dut)
    await p.write(0x80 + MASK, 0)
    await p.write(0x80 + TARGET, OFF)
    assert await p.read(0x80 + TARGET) == OFF
    await p.write(MASK, 0)
    await p.write(TARGET, OFF)
    assert await p.read(TARGET) == 0
    assert (await p.status(0))["deny"] == 2


@common.skip_when(lambda: os.environ.get("START_OFF", "0") == "0", "START_OFF only")
@cocotb.test()
async def test_start_off_harts_wait_for_hart_start(dut):
    """START_OFF: domain 1 leaves the reset asleep in OFF (isolated, clocks off, in reset); lines do not wake
    it; a target write of 0 does, through the reset and ONLINE, with status.warm"""
    p = await setup(dut)
    assert p.ctl(0) == RUNNING
    assert p.ctl(1) == (1, 0, 0, 0, 0, 0, 0)
    assert (await p.status(1))["state"] == OFF
    p.lines[1] = 0b111
    await p.tick(10)
    assert p.ctl(1)[1] == 0
    p.lines[1] = 0
    await p.write(0x80 + TARGET, 0)
    await p.wait_ctl(1, lambda c: c == RUNNING)
    assert await p.status(1) == {"state": RUN, "busy": 0, "deny": 0, "warm": 1, "waking": 0}
    assert await p.read(0x80 + CYC + 8 * OFF) > 10


@pytest.mark.parametrize("start_off", ["0", "2"])
@pytest.mark.parametrize("xlen", common.XLENS)
def test_pmu_runner(xlen, start_off):
    """Build the power controller (2 domains; domain 1 starting in OFF or not) and run the cocotb tests"""
    common.run("pmu", __file__, xlen, build_args=[f"-GNDOM={NDOM}", f"-GSTART_OFF={NDOM}'d{start_off}"],
               extra_env={"START_OFF": start_off})
