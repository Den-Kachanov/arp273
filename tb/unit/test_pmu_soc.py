# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
Power domains in the SoC (rtl/soc/soc_top.sv with rtl/soc/pmu.sv, plan 6 Task 4): two harts, small caches.
Hart 1 is sent into RETENTION and OFF by its own program and woken by hart 0 (msip) or by the test (MEIP);
hart 0 reads the lines hart 1 had dirty while it is asleep (its L1D flushed them and left the directory: the
banks fail the run on any snoop to it). Checked: RETENTION keeps the core's registers and continues after the
WFI; OFF resets the hart, which resumes at resume_addr with status.warm; an interrupt during the flush (after
k cycles, or while the Offline messages go out) makes the domain deny and the hart continue with its data;
hart_start of a hart that left the reset in OFF (START_OFF); the last-hart rule; and, in a build without one
domain's isolation (TEST_ISO_BYPASS), that the poison makes the run fail.
"""

import os
from pathlib import Path

import asm
import cocotb
import common
import pytest
from cocotb.triggers import FallingEdge, RisingEdge, Timer
from test_core import BASE, CONFIGS, MODULES
from test_soc import HART1, program
from test_soc_cached import LINE, SMALL, Run, li, regs

PMU = 0x0300_0000
CLINT = 0x0200_0000
TARGET, STATUS, MASK, RESUME = 0x00, 0x08, 0x10, 0x18
CYC_OFF, ENTRIES = 0x40, 0x48
RET, OFF = 2, 3                                # target and state codes (soc_pkg::pwr_state_e)
MSIE, MEIE = 1 << 3, 1 << 11
M_FSCAN, M_FOFF = 7, 10                        # l1d main_e values
H1 = 0x80                                      # hart 1's registers


def mode():
    return os.environ.get("PM_MODE", "normal")


def ld():
    return asm.ld if common.xlen() == 64 else asm.lw


def st():
    return asm.sd if common.xlen() == 64 else asm.sw


def dirty(n, base_reg=8, first=0x100):
    """hart 1 writes word 0 of n lines from base_reg on (value first + k): they are in M in its L1D"""
    out = []
    for k in range(n):
        out += li(5, first + k) + [asm.sw(5, k * LINE, base_reg)]
    return out


def sum_lines(n, rd, base_reg=8):
    """rd = the sum of word 0 of n lines from base_reg on"""
    out = [asm.addi(rd, 0, 0)]
    for k in range(n):
        out += [asm.lw(6, k * LINE, base_reg), asm.add(rd, rd, 6)]
    return out


def wait_flag(reg, off, value):
    """spin until the word at off(reg) == value (x13 = value)"""
    return [asm.addi(13, 0, value), asm.lw(11, off, reg), asm.bne(11, 13, -4)]


def wait_state(d, state):
    """spin until hart d's power state (status[1:0]) == state"""
    return [asm.addi(13, 0, state), asm.lw(12, 0x80 * d + STATUS, 9), asm.andi(12, 12, 3), asm.bne(12, 13, -8)]


COMMON = [asm.addi(7, 30, LINE), asm.addi(8, 30, 2 * LINE)] + li(9, PMU)   # x7 flags, x8 hart 1's lines, x9 pmu


S_SLEEP, S_ONLINE = 3, 5                       # pmu fsm_e


async def watch_online(dut, h, seen):
    """when hart h's domain comes back from OFF (ONLINE): its L1s were reset (their counters start from 0)"""
    while True:
        await RisingEdge(dut.clk_i)
        if int(dut.rst_ni.value) and int(dut.u_pmu.st_q[h].value) == S_ONLINE and int(dut.u_pmu.off_q[h].value):
            g = dut.g_hart[h]
            seen.append((int(g.u_l1d.perf_q.value), int(g.u_l1i.perf_q.value)))
            return


async def watch_sleep(dut, h, seen):
    """once hart h's domain is asleep: its L1I is empty, and in every cycle that begins asleep (the gate's latch
    took the enable in the low phase before) neither its L1 clock nor its core clock rises. seen gets
    ("l1i_valid", bits) and ("asleep", cycles, cycles with a clock edge)"""
    while True:
        await RisingEdge(dut.clk_i)
        if int(dut.rst_ni.value) and int(dut.u_pmu.st_q[h].value) == S_SLEEP:
            break
    g = dut.g_hart[h]
    seen.append(("l1i_valid", int(g.u_l1i.v_q.value)))
    cycles = moved = 0
    while True:
        await FallingEdge(dut.clk_i)
        if int(dut.u_pmu.st_q[h].value) != S_SLEEP:
            break
        await RisingEdge(dut.clk_i)
        await Timer(1, "ns")
        cycles += 1
        moved += int(g.l1_clk.value) | int(g.core_clk.value)
    seen.append(("asleep", cycles, moved))


@common.skip_when(lambda: mode() != "normal", "normal build only")
@cocotb.test()
async def test_retention_keeps_registers(dut):
    """Hart 1 holds a dirty line, asks for RETENTION and sleeps; hart 0 reads its line (written back by the
    flush) and wakes it with msip: its registers are unchanged, it continues after the WFI, status is RUN and
    one deep entry is counted"""
    hart1 = (COMMON + li(16, 0x1111) + li(17, 0x2222) + li(18, 0x3333) + li(19, 0x4444) + [asm.sw(16, 0, 8)]
             + li(5, MSIE) + [asm.csrw("mie", 5), asm.sw(5, H1 + MASK, 9), asm.addi(5, 0, RET),
                              asm.sw(5, H1 + TARGET, 9), asm.addi(6, 0, 1), asm.sw(6, 0, 7), asm.WFI,
                              asm.sw(16, 8, 7), asm.sw(17, 12, 7), asm.sw(18, 16, 7), asm.sw(19, 20, 7),
                              asm.lw(10, H1 + STATUS, 9), asm.sw(10, 24, 7),
                              asm.lw(10, H1 + ENTRIES, 9), asm.sw(10, 28, 7), asm.addi(6, 0, 2), asm.sw(6, 4, 7)])
    hart0 = (COMMON + wait_flag(7, 0, 1) + wait_state(1, RET) + [asm.lw(20, 0, 8)]
             + li(14, CLINT + 4) + [asm.addi(15, 0, 1), asm.sw(15, 0, 14)]
             + wait_flag(7, 4, 2) + [asm.sw(0, 0, 14)]
             + [asm.lw(21, 8, 7), asm.lw(22, 12, 7), asm.lw(23, 16, 7), asm.lw(24, 20, 7), asm.lw(25, 24, 7),
                asm.lw(26, 28, 7)])
    seen = []
    cocotb.start_soon(watch_sleep(dut, 1, seen))
    r = Run(dut, program(hart0, hart1), 0.0, 1)
    await r.run(lambda c: False, max_cycles=30000)
    g = regs(r.trace)
    assert seen and seen[0] == ("l1i_valid", 0), f"hart 1's L1I kept lines into RETENTION: {seen}"
    assert len(seen) == 2 and seen[1][1] >= 3 and seen[1][2] == 0, f"clocks ran while asleep: {seen}"
    assert g[20] == 0x1111, f"hart 1's dirty line, read while it sleeps: {g[20]:#x}"
    assert [g[21], g[22], g[23], g[24]] == [0x1111, 0x2222, 0x3333, 0x4444], "registers lost in RETENTION"
    assert g[25] & 0x3F in (0, 1), f"status after the wake {g[25]:#x}: RUN, no deny, not warm"
    assert g[26] == 1, f"deep entries {g[26]}"


def resume_code():
    """the start of hart 1's code: if it woke from OFF (status.warm), jump to resume_addr"""
    return [asm.lw(10, H1 + STATUS, 9), asm.andi(10, 10, 32), asm.beq(10, 0, 12),
            ld()(5, H1 + RESUME, 9), asm.jalr(0, 0, 5)]


@common.skip_when(lambda: mode() != "normal", "normal build only")
@cocotb.test()
async def test_off_resets_and_resumes(dut):
    """Hart 1 asks for OFF with a resume address and sleeps; hart 0 reads its dirty line and wakes it: hart 1
    starts again from the reset address, sees status.warm and jumps to resume_addr"""
    pre = COMMON + resume_code()
    body = (li(16, 0x5151) + [asm.sw(16, 0, 8)] + li(5, MSIE) + [asm.csrw("mie", 5), asm.sw(5, H1 + MASK, 9)])
    # resume_addr = the address of the "resumed" part: auipc + offset to it
    tail_after_auipc = [asm.addi(5, 5, 0), st()(5, H1 + RESUME, 9), asm.addi(5, 0, OFF), asm.sw(5, H1 + TARGET, 9),
                        asm.addi(6, 0, 1), asm.sw(6, 0, 7), asm.WFI, asm.jal(0, 0)]
    resumed = [asm.lw(10, H1 + STATUS, 9), asm.sw(10, 24, 7), asm.addi(6, 0, 2), asm.sw(6, 4, 7)]
    off = 4 * (1 + len(tail_after_auipc))     # from the auipc to the first word after the tail
    tail_after_auipc[0] = asm.addi(5, 5, off)
    hart1 = pre + body + [asm.auipc(5, 0)] + tail_after_auipc + resumed
    hart0 = (COMMON + wait_flag(7, 0, 1) + wait_state(1, OFF) + [asm.lw(20, 0, 8)]
             + li(14, CLINT + 4) + [asm.addi(15, 0, 1), asm.sw(15, 0, 14)]
             + wait_flag(7, 4, 2) + [asm.sw(0, 0, 14), asm.lw(25, 24, 7)])
    seen = []
    cocotb.start_soon(watch_online(dut, 1, seen))
    r = Run(dut, program(hart0, hart1), 0.0, 1)
    await r.run(lambda c: False, max_cycles=30000)
    assert seen == [(0, 0)], f"hart 1's L1s were not reset by OFF: counters {seen}"
    g = regs(r.trace)
    assert g[20] == 0x5151, f"hart 1's dirty line, read while it is off: {g[20]:#x}"
    assert g[25] & 0x3F == 0x20, f"status after the wake from OFF {g[25]:#x}: RUN and warm"
    resets = sum(1 for c in r.traces[1] if c["pc"] == BASE)
    assert resets == 2, f"hart 1 started from the reset address {resets} times"


def irq_program(nlines):
    """hart 1 dirties nlines, asks for RETENTION (wake: MEIP), sleeps; afterwards status at 24(x7), the sum of
    its lines at 28(x7), done flag 2 at 4(x7). Hart 0 waits for the flag and reads both"""
    hart1 = (COMMON + dirty(nlines) + li(5, MEIE) + [asm.csrw("mie", 5), asm.sw(5, H1 + MASK, 9),
             asm.addi(5, 0, RET), asm.sw(5, H1 + TARGET, 9), asm.addi(6, 0, 1), asm.sw(6, 0, 7), asm.WFI,
             asm.lw(10, H1 + STATUS, 9), asm.sw(10, 24, 7)] + sum_lines(nlines, 10)
             + [asm.sw(10, 28, 7), asm.addi(6, 0, 2), asm.sw(6, 4, 7)])
    hart0 = COMMON + wait_flag(7, 4, 2) + [asm.lw(25, 24, 7), asm.lw(26, 28, 7)] + sum_lines(nlines, 27)
    return program(hart0, hart1)


async def meip_during_flush(dut, after, seen):
    """raise MEIP of hart 1 `after` cycles into its flush, or ("off") while its Offline messages go out"""
    u = dut.g_hart[1].u_l1d
    n = None
    while True:
        await RisingEdge(dut.clk_i)
        if not int(dut.rst_ni.value):
            continue
        m = int(u.m_q.value)
        if n is None and m == M_FSCAN:
            n = 0
        elif n is not None:
            n += 1
        if (after == "off" and m == M_FOFF) or (after != "off" and n is not None and n >= after):
            dut.irq_meip_i.value = 2
            seen.append(m)
            return


@common.skip_when(lambda: mode() != "normal", "normal build only")
@cocotb.test()
async def test_irq_during_flush(dut):
    """MEIP (enabled in mie and wake_mask) rises 0..40 cycles into hart 1's flush, or while its Offline messages
    go out: the domain denies (status.deny = 1), hart 1 continues after its WFI with its data, and hart 0
    reads the same data"""
    nlines = 10
    want = sum(0x100 + k for k in range(nlines))
    for after in (0, 2, 7, 15, 40, "off"):
        dut.irq_meip_i.value = 0
        seen = []
        cocotb.start_soon(meip_during_flush(dut, after, seen))
        r = Run(dut, irq_program(nlines), 0.0, 3)
        await r.run(lambda c: False, max_cycles=30000)
        g = regs(r.trace)
        assert seen and M_FSCAN <= seen[0] <= M_FOFF, f"after {after}: MEIP rose in state {seen}"
        assert (g[25] >> 3) & 3 == 1, f"after {after}: status {g[25]:#x}, the domain did not deny"
        assert g[26] == want and g[27] == want, f"after {after}: sums {g[26]:#x} {g[27]:#x}, want {want:#x}"
    dut.irq_meip_i.value = 0


@common.skip_when(lambda: mode() != "normal", "normal build only")
@cocotb.test()
async def test_last_hart_rule(dut):
    """Hart 1 stops itself (wake_mask 0: allowed, hart 0 runs); hart 0's own stop with wake_mask 0 is then
    refused (target stays 0, deny = 2) and hart 0 goes on"""
    hart1 = COMMON + [asm.sw(0, H1 + MASK, 9), asm.addi(5, 0, OFF), asm.sw(5, H1 + TARGET, 9), asm.WFI,
                      asm.jal(0, 0)]
    hart0 = (COMMON + wait_state(1, OFF) + [asm.sw(0, MASK, 9), asm.addi(5, 0, OFF), asm.sw(5, TARGET, 9),
             asm.lw(20, TARGET, 9), asm.lw(21, STATUS, 9)])
    r = Run(dut, program(hart0, hart1), 0.0, 1)
    await r.run(lambda c: False, max_cycles=20000)
    g = regs(r.trace)
    assert g[20] == 0, f"the last hart's stop was taken: target {g[20]}"
    assert (g[21] >> 3) & 3 == 2, f"status {g[21]:#x}: deny should be 2"


@common.skip_when(lambda: mode() != "start_off", "START_OFF build only")
@cocotb.test()
async def test_hart_start_from_off(dut):
    """START_OFF: hart 1 leaves the reset in OFF (status 3, busy); hart 0 sets its resume_addr and writes its
    target 0 (hart_start): hart 1 starts at the reset address, sees warm, jumps to resume_addr and runs"""
    resumed = [asm.addi(5, 0, 0x77), asm.sw(5, 0, 7), asm.jal(0, 0)]
    hart1 = COMMON + resume_code() + [asm.jal(0, 0)] + resumed
    idx1 = HART1 + 2 + len(hart1) - len(resumed)          # the word of "resumed" (hart 1's prefix: 2 words)
    hart0_head = COMMON + [asm.lw(20, H1 + STATUS, 9)]
    k = 4 + len(hart0_head)                                # the word of the auipc (program's prefix: 4 words)
    hart0 = (hart0_head + [asm.auipc(5, 0), asm.addi(5, 5, 4 * (idx1 - k)), st()(5, H1 + RESUME, 9),
                           asm.sw(0, H1 + TARGET, 9)] + wait_flag(7, 0, 0x77)
             + [asm.lw(21, H1 + STATUS, 9), ld()(22, H1 + CYC_OFF, 9)])
    r = Run(dut, program(hart0, hart1), 0.0, 1)
    await r.run(lambda c: False, max_cycles=20000)
    g = regs(r.trace)
    assert g[20] & 7 == 7, f"hart 1's status at the start {g[20]:#x}: OFF and busy"
    assert g[21] & 0x3F in (0x20, 0x21), f"hart 1's status after hart_start {g[21]:#x}: RUN (or WFI) and warm"
    assert g[22] > 10, f"cycles hart 1 spent in OFF: {g[22]}"
    assert not r.traces[1] or r.traces[1][0]["pc"] == BASE


@common.skip_when(lambda: mode() != "bypass", "isolation-bypass build only")
@cocotb.test()
async def test_poison_catches_missing_isolation(dut):
    """TEST_ISO_BYPASS: hart 1 is OFF from the reset and its outputs pass without isolation; the poison drives
    random requests into the crossbar and the run must fail (the runner expects the failure)"""
    hart0 = COMMON + dirty(4) + sum_lines(4, 20)
    r = Run(dut, program(hart0, [asm.jal(0, 0)]), 0.0, 1)
    await r.run(lambda c: False, max_cycles=5000)
    assert regs(r.trace).get(20) == sum(0x100 + k for k in range(4))


def sources():
    return [str(common.source(m)) for m in MODULES + ("core_pipe", "rr_arbiter", "clint", "sram", "l1i", "l1d",
                                                        "xbar", "xbar_route", "l2_bank", "line_arb", "l2_ctrl",
                                                        "clk_gate", "pmu", "iso", "poison", "dom_out")]


def build(start_off, bypass):
    return (["-GNHARTS=2", "-GNDMA=1", f"-GSTART_OFF={start_off}", f"-GTEST_ISO_BYPASS={bypass}"]
            + [f"-G{k}={v}" for k, v in {**CONFIGS["sol2"], **SMALL}.items()])


@pytest.mark.parametrize("xlen", common.XLENS)
@pytest.mark.parametrize("pm_mode", ["normal", "start_off"])
def test_pmu_soc_runner(xlen, pm_mode):
    """Build the SoC with two harts (hart 1 starting in RUN, or in OFF) and run the power tests"""
    common.run("soc_top", __file__, xlen, extra_sources=sources(),
               build_args=build(2 if pm_mode == "start_off" else 0, 0),
               extra_env={"NHARTS": "2", "PM_MODE": pm_mode})


def test_pmu_soc_poison_runner():
    """The same SoC without hart 1's isolation: the poison must make the run fail"""
    # a failed cocotb test is an AssertionError; a simulation stopped by an RTL check ($error) a SystemExit or a
    # RuntimeError of the runner's test step. A RuntimeError of the build step would be a broken build, not a
    # caught missing isolation: the failure must come from runner.test
    with pytest.raises((AssertionError, SystemExit, RuntimeError)) as caught:
        common.run("soc_top", __file__, 64, extra_sources=sources(), build_args=build(2, 1),
                   extra_env={"NHARTS": "2", "PM_MODE": "bypass"})
    if caught.type is RuntimeError:
        steps = [str(e.statement) for e in caught.traceback if Path(str(e.path)).name == "common.py"]
        assert any("runner.test" in st for st in steps), f"the poison build itself failed: {caught.value}"
