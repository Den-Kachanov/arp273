# Step 6: Power controller, domains, RETENTION and OFF — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every CPU core is a power domain with the states RUN, CLOCK_GATED, RETENTION and OFF, entered and
left through a memory-mapped controller and SBI-HSM-like M-mode calls, with the L1D leaving coherence
before it sleeps and isolation checked by poisoned outputs.

**Architecture:** `pmu` (always on, `0x0300_0000`) runs a handshake with each domain; the domain's L1D has a
flush engine and sends `Offline`/`Online`; isolation cells clamp a sleeping domain's outputs and, in
simulation, the domain drives random values behind them. Software: `hsm.c` and a warm-boot path in `crt0`.
GPU domains reuse the same controller in stage 3.

**Tech Stack:** as step 4.1.

**Spec:** [docs/design/caches-power.md](../caches-power.md) (Part 2), [ADR 023](../../adr/023-power-management.md); builds on [5](5-clock-gating.md).

## Global Constraints

The Global Constraints of [plan 4.1](4.1-caches-one-core.md#global-constraints) apply, plus:
- Isolation cells and clock gates only from `iso` and `clk_gate`.
- Leakage numbers are labelled "estimate", with the liberty file, corner and the retention fraction stated.

## Review Focus

1. **Interrupt arriving during the flush** (between `pwr_req` and `pwr_accept`): the domain denies, returns to
   RUN, the interrupt is taken, nothing is lost (`test_pmu_soc.py::test_irq_during_flush_denies`).
2. **Another hart writes a line the sleeping hart had dirty**: the data written back by the flush is the base
   of the write (`test_coherence.py::test_agent_offline_then_write`).
3. **Reservation across sleep**: LR, sleep, wake, SC must fail (`sw/pm/lr_across_sleep.c`).
4. **Snoop to an offline agent** must never happen; an assertion in `l2_bank` fails the run if it does
   (`test_coherence.py` with sleeping agents).
5. **Hart 0 stops itself** (the last running hart): the controller must refuse (`pwr_deny` on the last hart
   unless the system-suspend bit is set) (`test_pmu.py::test_last_hart_cannot_stop`).

---

### Task 1: Isolation cell with poison

**Files:**
- Create: `rtl/common/iso.sv`; Test: `tb/unit/test_iso.py`

**Interfaces:**
- Produces: `module iso #(parameter int W = 1, parameter logic [W-1:0] CLAMP = '0) (input iso_en_i,
  input [W-1:0] d_i, output [W-1:0] q_o)`: `q_o = iso_en_i ? CLAMP : d_i`.
- Produces: `module poison #(parameter int W = 1) (input clk_i, input en_i, input [W-1:0] d_i, output [W-1:0]
  q_o)`: in simulation (`ifndef SYNTHESIS`) drives `$urandom` values each cycle while `en_i`, else `d_i`;
  synthesizes to a wire.

- [ ] **Step 1: Write the failing tests**: `test_clamp_when_isolated`, `test_pass_when_running`,
  `test_poison_changes_every_cycle`.
- [ ] **Step 2–4: Run** (FAIL), **implement**, **run** (PASS; `make synth` shows `poison` as zero cells).
- [ ] **Step 5: Commit** — `iso and poison: isolation cell and its simulation check`.

### Task 2: The power controller

**Files:**
- Create: `rtl/soc/pmu.sv`; Test: `tb/unit/test_pmu.py`
- Modify: `rtl/pkg/soc_pkg.sv` (`pwr_state_e { PWR_RUN, PWR_CLOCK_GATED, PWR_RETENTION, PWR_OFF }`)

**Interfaces:**
- Produces: `module pmu #(parameter int NDOM = 2, parameter logic [NDOM-1:0] START_OFF = '0)` with a register
  port (the shape of the CLINT's: valid/ready, address, we, wstrb, wdata, response data) and per domain:
  `pwr_req_o`, `pwr_state_o` (`pwr_state_e`), `pwr_accept_i`, `pwr_deny_i`, `active_i`, `wake_lines_i [2:0]`
  (MEIP, MTIP, MSIP of that hart, raw), and the controls `clk_en_o`, `l1_clk_en_o`, `iso_en_o`, `rst_dom_no`.
- Register map per domain d at `0x0300_0000 + 0x40·d`: `+0x00 target`, `+0x08 status` (state, last deny),
  `+0x10 wake_mask`, `+0x18 resume_addr`, `+0x20..0x38` cycles in RUN, CLOCK_GATED, RETENTION, OFF;
  `0x0300_0F00`: system control (bit 0 system suspend allowed).
- Sequences as in the design doc ("Sequences"); OFF holds `rst_dom_no` low and `clk_en_o` low; wake from OFF
  releases reset first with the clock running for 2 cycles, then clears isolation.

- [ ] **Step 1: Write the failing tests**: one test per edge of the state graph; `test_deny_returns_to_run`;
  `test_wake_during_entry` (wake line rises between `pwr_req` and `pwr_accept`); `test_counters_sum_to_cycles`;
  `test_last_hart_cannot_stop` (Review Focus 5); `test_start_off_harts_wait_for_hart_start`.
- [ ] **Step 2–4: Run** (FAIL), **implement**, **run** (PASS, both XLEN).
- [ ] **Step 5: Mutation list** `scripts/mutants/pmu.txt` (isolation released before reset, deny ignored, wake
  mask not applied, counter of the wrong state) — killed.
- [ ] **Step 6: Commit** — `pmu: power controller with a handshake per domain (ADR 023)`.

### Task 3: L1D flush engine, `Offline` and `Online` at the home

**Files:**
- Modify: `rtl/cache/l1d.sv` (inputs `flush_req_i`, output `flush_done_o`; walks every set and way: `PutM`
  for M, `PutS` for S, then `REQ_OFFLINE` to every bank; after `GNT_OFFLINE_ACK` from all banks raises
  `flush_done_o`; `online_req_i` sends `REQ_ONLINE` and waits for the acks), `rtl/cache/l1i.sv`
  (`flush_req_i` invalidates all, done the next cycle)
- Modify: `rtl/cache/l2_bank.sv` (an offline bit per agent; `Offline` clears the agent's reservation;
  assertion: no `SNP` to an offline agent, no sharer bit of an offline agent set)
- Test: `tb/unit/test_l1d.py` (`test_flush_writes_back_every_dirty_line`, `test_flush_with_snoops_in_flight`),
  `tb/unit/test_l2_bank.py` (`test_offline_clears_reservation`), `tb/unit/test_coherence.py` (agents go
  offline and online at random; `test_agent_offline_then_write`, Review Focus 2)

- [ ] **Step 1–4:** tests (FAIL), implement, run (PASS); the random tester with sleeping agents, seeds 1–20.
- [ ] **Step 5: Mutation additions** (a dirty line skipped by the flush; `Offline` before the last `PutAck`).
- [ ] **Step 6: Commit** — `L1D flush engine; agents leave and rejoin the directory`.

### Task 4: Domains in `soc_top`

**Files:**
- Modify: `rtl/soc/soc_top.sv` (per hart: the core clock gate of step 5 now driven by `pmu.clk_en_o`
  combined with the `WFI` gate; an L1 clock gate from `l1_clk_en_o`; `rst_dom_no` and `rst_ni` combined for
  the domain; `iso` + `poison` on every output of the domain toward the crossbar and the `io` path; handshake
  logic: the domain accepts when the core is in `WFI` in WB with an empty pipeline and `flush_done`; denies
  when an enabled interrupt is pending); decode `0x0300_0000`–`0x0300_0FFF` to the `pmu`
- Test: `tb/unit/test_pmu_soc.py`

- [ ] **Step 1: Write the failing tests**: `test_retention_keeps_registers` (asm program: set registers, ask
  RETENTION, WFI, timer wakes, registers unchanged, continues after WFI); `test_off_resets_and_resumes`
  (`resume_addr` reached after the wake, registers random); `test_irq_during_flush_denies` (Review Focus 1);
  `test_poison_catches_missing_isolation` (temporarily bypass one `iso` in a test build parameter
  `ISO_BYPASS_TEST`: the run must fail, then the normal build passes).
- [ ] **Step 2–4:** run (FAIL), implement, run (PASS).
- [ ] **Step 5: Commit** — `CPU power domains in the SoC: clocks, reset, isolation, the handshake`.

### Task 5: Software: HSM calls and warm boot

**Files:**
- Create: `sw/lib/hsm.c`, `sw/lib/include/hsm.h`
- Modify: `sw/crt0.S` (with `-DSMP`: read the hart's `status`; after an OFF wake jump to `resume_addr` with
  the stack and `mscratch` restored from the context block the address points to)
- Create: `sw/pm/suspend_ret.c`, `sw/pm/suspend_off.c`, `sw/pm/start_stop.c`, `sw/pm/lr_across_sleep.c`
- Modify: `Makefile` (`make pm NHARTS=2`: SoC only, exit code 0 = pass; Spike has no such controller)

**Interfaces:**
- Produces (C, M-mode): `int hart_start(unsigned long hartid, unsigned long start_addr, unsigned long opaque);`
  `int hart_stop(void);` `int hart_suspend(unsigned int type /* 0: retentive, 0x80000000: non-retentive */,
  unsigned long resume_addr, unsigned long opaque);` `int hart_get_status(unsigned long hartid);` — the
  argument and return conventions of SBI HSM (0 = success, negative SBI error codes), so a later OpenSBI port
  maps one to one.

- [ ] **Step 1: Write** the programs (each self-checking).
- [ ] **Step 2: Run** `make pm` — FAIL until `hsm.c` and `crt0` are done. **Step 3: Implement.**
- [ ] **Step 4: Run** `make pm`, `make smp` (unchanged programs still pass), `make regress CORE=soc` — PASS.
- [ ] **Step 5: Commit** — `hsm.c: hart_start/stop/suspend with SBI HSM conventions; warm boot`.

### Task 6: Leakage estimate and the idle policy

**Files:**
- Modify: `scripts/energy.py` (`--leakage`: per domain the cell leakage from `PDK_LIB`, times the cycles per
  state read from the `pmu` counters at the end of the run; RETENTION fraction `--ret-frac 0.1` default, OFF 0;
  output labelled estimate), `tb/unit/test_energy_model.py` (`test_leakage_by_state`)
- Modify: `sw/lib/hsm.c` (`idle(unsigned long next_event_cycles)`: picks the deepest state whose measured exit
  latency + break-even fits, latencies from the `pmu` transition counters measured in `make pm`)

- [ ] **Step 1–4:** test (FAIL), implement, run (PASS).
- [ ] **Step 5: Measure** `sw/pm/*` and an SMP program with one mostly idle hart: dynamic energy and the
  leakage estimate per state; record with date, commit hash, liberty file and corner.
- [ ] **Step 6: Commit** — `Leakage estimate per power state; idle policy from measured exit latencies`.

### Task 7: Documents

**Files:**
- Create: `docs/modules/pmu.md`, `docs/img/power-states.svg` (state graph and the sequences)
- Modify: `docs/adr/023-power-management.md` (Consequences: the measured exit latencies and the estimates),
  `docs/spec.md` (register map, states, software interface), `docs/verification.md`

- [ ] **Step 1: Write** them. **Step 2: Run** `make lint struct unit spdx` — OK.
- [ ] **Step 3: Commit** — `Power management documented (ADR 023)`.
