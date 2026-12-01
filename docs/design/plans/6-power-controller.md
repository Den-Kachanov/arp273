# Step 6: Power controller, domains, RETENTION and OFF — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every CPU core is a power domain with the states RUN, CLOCK_GATED, RETENTION and OFF, entered and
left through a memory-mapped controller and SBI-HSM M-mode calls, with the L1D leaving coherence before it
sleeps, isolation checked by poisoned outputs, the exit latencies measured and the energy of every state
reported (dynamic measured, leakage estimated). Built to the bar of a production block: every transition and
every race between a transition and an interrupt, a snoop or a `hart_start` is tested; protocol rules are
assertions that run in every SoC test; mutation tests for every new module.

**Architecture:** `pmu` (always on, `0x0300_0000`) runs a Q-channel-like handshake with each domain (quiesce
request, accept or deny); RETENTION and OFF differ only inside the `pmu` (OFF also resets the domain), so the
domain needs no target state. The domain's L1D has a flush engine and sends `Offline`/`Online` to every bank;
isolation cells clamp a sleeping domain's outputs and, in simulation, poison drives random values behind
them. The WFI clock gate of step 5 stays local to the hart (no added wake latency); the `pmu` only adds its
enables for the deep states. Software: `hsm.c` (SBI HSM semantics) and a warm-boot path in `crt0` (`-DPM`).

**Tech Stack:** as step 4.1.

**Spec:** [docs/design/caches-power.md](../caches-power.md) (Part 2), [ADR 023](../../adr/023-power-management.md); builds on [5](5-clock-gating.md) ([ADR 028](../../adr/028-clock-gating.md)).

## Decisions (author, 2026-12-01)

| # | Question | Decision |
|---|---|---|
| 1 | Scope | the full plan; the SoC-level energy estimate and the L2 bank idle gate as the last tasks |
| 2 | CLOCK_GATED | stays the local `WFI` gate of step 5; the `pmu` sees it (`sleep`) and counts its cycles |
| 3 | Handshake | Q-channel-like: `pwr_req` / `pwr_accept` / `pwr_deny`; RETENTION and OFF differ only in the `pmu` |
| 4 | RETENTION | clocks stopped, core registers kept (modelled: no retention flops in the flows), L1D flushed, L1I invalidated |
| 5 | Leaving the directory | `PutM` / `PutS` for every valid line, then `Offline` to every bank (the directory stays exact) |
| 6 | Interrupt during the flush | before `Offline` is sent: the flush stops between lines and the domain denies; after: it completes, accepts, and the `pmu` wakes it at once |
| 7 | Start after OFF | `RESET_PC`; `crt0` (`-DPM`) reads the hart's `status` and jumps to `resume_addr` with `a0 = hartid`, `a1 = opaque`; moves to the boot ROM in step 7 |
| 8 | Secondary harts at reset | parameter `START_OFF` (default 0: RUN as now); a test configuration with 1 starts them by `hart_start` |
| 9 | Isolation | every output of the domain, data included |
| 10 | The last running hart | the `pmu` denies a deep state that would leave no domain able to wake (own `wake_mask` 0 and no other domain in RUN), unless system suspend is allowed |
| 11 | Reservation | `Offline` clears it in every bank |
| 12 | Idle policy | software (`hsm_idle`), the deepest state whose measured exit latency + break-even fits |
| 13 | Leakage | sky130 liberty cell leakage (tt_025C_1v80) × cycles per state; RETENTION fraction 0.1 (assumption); SRAMs excluded (no liberty); labelled estimate |
| 14 | SoC-level energy | core netlist energy + SRAM accesses from the L1/L2 counters × `SRAM_ACCESS_WEIGHT` |
| 15 | L2 bank domain | CLOCK_GATED of an idle bank, if the estimate of 14 shows a gain; else recorded as deferred |

## Global Constraints

The Global Constraints of [plan 4.1](4.1-caches-one-core.md#global-constraints) apply, plus:
- Isolation cells and clock gates only from `iso` and `clk_gate`; `make struct` keeps allowing latches only in `clk_gate`.
- Poison and protocol assertions only under `ifndef SYNTHESIS`, active after the first reset.
- Leakage numbers are labelled "estimate", with the liberty file, corner and the retention fraction stated.
- Programs that touch the `pmu` are built with `-DPM` and run on the SoC only (Spike has no such device).
- Nothing changes for a program that does not use the `pmu`: `make regress CORE=soc`, `make smp`, `make irq`,
  `make litmus` and the CoreMark cycles stay the same.

## Review Focus

1. **Interrupt arriving during the flush** (between `pwr_req` and `pwr_accept`): before `Offline` the domain
   denies, returns to RUN, the interrupt is taken, nothing is lost; after `Offline` it completes and wakes at
   once (`test_pmu_soc.py::test_irq_during_flush_*`).
2. **Another hart writes a line the sleeping hart had dirty**: the data written back by the flush is the base
   of the write (`test_coherence.py::test_agent_offline_then_write`).
3. **Reservation across sleep**: LR, sleep, wake, SC must fail (`sw/pm/lr_across_sleep.c`).
4. **Snoop or grant to an offline agent** must never happen; an assertion in `l2_bank` and one in `soc_top`
   fail the run if it does (the random coherence tester with sleeping agents).
5. **The last hart stops itself**: the controller refuses (`test_pmu.py::test_last_hart_cannot_stop`).
6. **A snoop during the flush** to a line in the write-back buffer or to a line not yet flushed.
7. **`hart_start` racing a wake by an interrupt**, and a `target` write while a transition runs.

---

### Task 1: Isolation cell with poison

**Files:** Create `rtl/common/iso.sv`; Test `tb/unit/test_iso.py`; mutants `scripts/mutants/iso.py`.

**Interfaces:**
- `module iso #(parameter int W = 1, parameter logic [W-1:0] CLAMP = '0) (input iso_en_i, input [W-1:0] d_i,
  output [W-1:0] q_o)`: `q_o = iso_en_i ? CLAMP : d_i`.
- `module poison #(parameter int W = 1) (input clk_i, input en_i, input [W-1:0] d_i, output [W-1:0] q_o)`: in
  simulation (`ifndef SYNTHESIS`) a new random value every cycle while `en_i`, else `d_i`; a wire in synthesis.

- [ ] Tests (FAIL): `test_clamp_when_isolated`, `test_pass_when_running`, `test_clamp_value`,
  `test_poison_changes_every_cycle`, `test_poison_passes_when_off`.
- [ ] Implement, run (PASS, both XLEN); `make synth`/`struct` show `poison` as no cells.
- [ ] Mutants (clamp to the data, clamp value ignored, poison constant) killed.

### Task 2: The power controller

**Files:** Create `rtl/soc/pmu.sv`; Test `tb/unit/test_pmu.py`; Modify `rtl/pkg/soc_pkg.sv`
(`pwr_state_e { PWR_RUN, PWR_CLOCK_GATED, PWR_RETENTION, PWR_OFF }`); mutants `scripts/mutants/pmu.py`.

**Interfaces:** `module pmu #(parameter int NDOM = 2, parameter logic [NDOM-1:0] START_OFF = '0)`; register port
as `l2_ctrl` (valid/ready, `addr[11:0]`, we, wstrb, wdata, response a cycle later); per domain:
`sleep_i` (the hart's WFI gate is closed), `wake_i [2:0]` (MEIP, MTIP, MSIP, raw), `pwr_req_o`,
`pwr_accept_i`, `pwr_deny_i`, `online_req_o`, `online_done_i`, `clk_en_o` (L1 clock), `core_en_o` (core
clock), `rst_no` (domain reset), `iso_o`.

Register map per domain d at `0x0300_0000 + 0x80·d` (64-bit registers; XLEN = 32 reads the low word at `+0`
and the high word at `+4`):

| Offset | Name | |
|---|---|---|
| `0x00` | `target` | write 2 RETENTION / 3 OFF (the state codes): entered at the next `WFI`; write 0 to a domain in RETENTION or OFF: wake it (`hart_start`) |
| `0x08` | `status` | `[1:0]` state, `[2]` busy (a transition runs), `[4:3]` last deny (0 none, 1 domain, 2 last-hart rule), `[5]` warm (woke from OFF) |
| `0x10` | `wake_mask` | MSIP, MTIP, MEIP bits as in `mie` (bits 3, 7, 11) |
| `0x18` | `resume_addr` | |
| `0x20` | `opaque` | |
| `0x28`–`0x40` | cycles in RUN, CLOCK_GATED, RETENTION, OFF | |
| `0x48` | deep entries | |
| `0x50` | last entry latency | `pwr_req` to accept |
| `0x58` | last exit latency | wake to RUN |

`0x0300_0F00` system control: bit 0 system suspend allowed. `0x0300_0F08` number of domains (read-only).

Sequences: entry: `target` deep and `sleep` → `pwr_req` until accept or deny; accept → `iso`, clocks off
(OFF: `rst_no` low from the next wake). Wake (an enabled line in `wake_mask`, or `target` written 0): OFF →
clocks on with reset 2 cycles, reset released; then (both) `iso` off, `online_req` until `online_done`, then
`core_en`, RUN. `target` returns to 0 at accept, deny and wake.

- [ ] Tests (FAIL): every edge of the state graph; `test_deny_returns_to_run`; `test_wake_during_entry`;
  `test_wake_by_target_write`; `test_target_write_while_busy`; `test_counters_sum_to_cycles`;
  `test_latencies`; `test_last_hart_cannot_stop`; `test_system_suspend_allows_it`;
  `test_start_off_harts_wait_for_hart_start`; `test_register_map` (both XLEN).
- [ ] Implement, run (PASS, both XLEN); protocol assertions inside (`iso` set whenever a clock is off,
  reset only with `iso`, `core_en` only with `clk_en`).
- [ ] Mutants (isolation released before reset, deny ignored, wake mask not applied, last-hart rule off,
  counter of the wrong state, online skipped) killed.

### Task 3: L1D flush engine, `Offline` and `Online`; the offline agent at the home

**Files:** Modify `rtl/cache/l1d.sv` (parameter `NBANKS`; `flush_req_i`, `flush_abort_i`, `flush_done_o`,
`flush_aborted_o`, `online_req_i`, `online_done_o`), `rtl/cache/l2_bank.sv` (offline bit per agent, assertions),
`tb/rtl/coh_tb.sv`, `tb/unit/test_coherence.py`, `tb/unit/test_l1d.py` or the tester; mutants.

L1D: in `M_IDLE` a flush request walks the sets: a set with no valid way costs one cycle (the state bits are
flops); otherwise the set is read, its first valid way leaves through the write-back buffer (`PutM` with data
or `PutS`) and the engine waits for the `PutAck` (snoops are answered meanwhile, as for an eviction), then reads
the set again. An abort is taken between lines (never with a `Put` in flight). Then `Offline` to each bank
(line = bank index) and the acks; then `flush_done` and the core port stays closed until `Online` is sent to
each bank and acknowledged. The reservation and the LR hold are dropped at the flush.

- [ ] Tests (FAIL): `test_flush_writes_back_every_dirty_line`, `test_flush_with_snoops_in_flight`,
  `test_flush_abort_between_lines`, `test_online_reopens_the_port`, `test_offline_clears_reservation`;
  the random coherence tester with agents that go offline and online (seeds 1–20, 1/2/4 banks, with I/O agents);
  `test_agent_offline_then_write`.
- [ ] Implement, run (PASS); assertions in `l2_bank`: no `SNP` to an offline agent, no request but `Online`
  from one, `Offline` only with no sharer or owner bit of the agent (checked over the directory in simulation).
- [ ] Mutants (a dirty line skipped, `Offline` before the last `PutAck`, abort with a `Put` in flight,
  offline bit not set) killed.

### Task 4: Domains in `soc_top`

**Files:** Modify `rtl/soc/soc_top.sv` (decode `0x0300_0000`–`0x0300_0FFF` to the `pmu`; per hart: core clock
= `pmu.core_en` AND the step 5 gate, L1 clock from `pmu.clk_en`, domain reset, `poison` + `iso` on every
output; the domain's answer: flush on `pwr_req`, abort when an enabled line rises, accept at `flush_done`,
deny at `flush_aborted`; the L1I invalidated with the flush), `rtl/soc/soc_flat.sv` (unchanged behaviour);
parameter `START_OFF`, test parameter `TEST_ISO_BYPASS`; Test `tb/unit/test_pmu_soc.py`.

- [ ] Tests (FAIL): `test_retention_keeps_registers`, `test_off_resets_and_resumes`,
  `test_irq_during_flush_before_offline`, `test_irq_during_flush_after_offline`, `test_hart_start_from_off`,
  `test_snoop_and_dma_while_off`, `test_poison_catches_missing_isolation` (with `TEST_ISO_BYPASS`).
- [ ] Implement, run (PASS); all existing SoC tests unchanged.
- [ ] Mutants (`soc_top`: isolation of one output, the abort, the L1I invalidation) killed.

### Task 5: Software: HSM calls and warm boot

**Files:** Create `sw/lib/hsm.c`, `sw/lib/include/hsm.h`, `sw/lib/hsm_entry.S`; Modify `sw/crt0.S` (`-DPM`);
Create `sw/pm/suspend_ret.c`, `suspend_off.c`, `start_stop.c`, `lr_across_sleep.c`, `idle.c`; Modify
`Makefile` (`make pm NHARTS=2|4`, also with `START_OFF=1`).

**Interfaces (C, M-mode, SBI HSM conventions):** `long hart_start(unsigned long hartid, unsigned long
start_addr, unsigned long opaque)`, `long hart_stop(void)`, `long hart_suspend(unsigned int type, unsigned long
resume_addr, unsigned long opaque)` (0 retentive, `0x80000000` non-retentive), `long hart_get_status(unsigned
long hartid)`; return codes as SBI (`0`, `SBI_ERR_INVALID_PARAM`, `SBI_ERR_ALREADY_AVAILABLE`, ...).
Helpers: `hsm_entry` (an entry point for `hart_start` that sets the stack and calls the C function in
`opaque`), `hsm_suspend_ctx()` (non-retentive suspend that returns 0 like `setjmp`, restoring the callee-saved
registers and `mtvec`, `mie`, `mstatus`, `mscratch`), `hsm_idle(cycles)` (the policy of task 6).

- [ ] Programs (self-checking), `make pm` FAIL, implement, `make pm` PASS on 2 and 4 harts and with `START_OFF=1`;
  `make smp`, `make irq`, `make litmus`, `make regress CORE=soc` unchanged.

### Task 6: Measurements: exit latencies, leakage estimate, idle policy, SoC-level energy

**Files:** `scripts/energy.py` (`--leakage`, `--soc-counters`), `tb/unit/test_energy_model.py`,
`sw/lib/hsm.c` (`hsm_idle`), `docs/results/power-states.json`.

- [ ] Tests (FAIL → PASS): `test_leakage_by_state`, `test_sram_energy_from_counters`.
- [ ] Measure: entry and exit latency per state (clean and full L1D), dynamic energy and leakage estimate per
  state for `sw/pm/idle.c` and an SMP program with one mostly idle hart; record with date, commit, liberty file
  and corner.

### Task 7: L2 bank idle gate (if task 6 shows a gain)

- [ ] Estimate first (bank flip-flops × idle cycles from the counters); if worthwhile: a `clk_gate` per bank
  closed when the bank is idle (no entry, nothing queued, no output pending), opened combinationally by any
  input valid; tests (`test_l2_bank_gate`: a request to a gated bank, a snoop answer, a memory response);
  mutants. Otherwise recorded as deferred with the estimate.

### Task 8: Documents

**Files:** Create `docs/adr/029-power-controller.md` (decisions above, measured numbers), `docs/modules/pmu.md`,
`docs/modules/iso.md`, `docs/img/power-states.svg`; Modify `docs/adr/023-power-management.md` (`Update:`),
`docs/spec.md` (register map, states, software interface), `docs/modules/soc_top.md`, `l1d.md`, `l2_bank.md`,
`docs/verification.md`, `CLAUDE.md` (outside the repo).

- [ ] Write; run the full check list (ruff, spdx, lint, struct, synth, unit, regress, smp, irq, litmus, pm,
  riscv-tests, release-check, mutants).
