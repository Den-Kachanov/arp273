# Step 5: Clock gating — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Clock gating at two levels — every register bank whose enable is low, and a whole core while it
waits in `WFI` — measured by `make energy` before and after, kept only where energy × time goes down.

**Architecture:** One clock-gate cell module for explicit (coarse) gates; fine-grained gates are inserted
from register enables by Yosys `clockgate` (present in Yosys 0.66) in the energy and ASIC flows, so the RTL
stays plain enables. The energy model counts clock energy per gated clock net instead of
`flip-flops × cycles`. A sleeping core's clock is gated by logic outside it, woken by its interrupt lines.

**Tech Stack:** as step 4.1, plus the sky130 liberty (`sky130_fd_sc_hd__tt_025C_1v80.lib`, path from the
OpenLane PDK installation, set by `PDK_LIB`).

**Spec:** [docs/design/caches-power.md](../caches-power.md) ("Clock gating", "Energy model"), [ADR 023](../../adr/023-power-management.md), [ADR 016](../../adr/016-energy-estimate.md).

## Global Constraints

The Global Constraints of [plan 4.1](4.1-caches-one-core.md#global-constraints) apply, plus:
- Gated clocks come only from `clk_gate` instances (RTL) or from Yosys `clockgate` (netlists); `make struct`
  enforces it.
- A change is accepted only if energy × time per CoreMark iteration goes down (Sol 2 rule, ADR 017).

## Review Focus

1. **Interrupt while the core's clock is gated**: `mip` lives inside the core and does not update without a
   clock; the wake-up must come from the raw lines and `mie` outside
   (`test_soc_cached.py::test_wfi_gated_wakes_on_mtip`).
2. **`mcycle` during a gated `WFI`** stops counting while `mtime` keeps going; programs that time with
   `mcycle` across `WFI` see fewer cycles. Documented in `docs/spec.md`; `sw/irq/timer.c` still exits 0.
3. **Glitch on the gated clock** when the enable changes while the clock is high
   (`test_clk_gate.py::test_enable_change_while_high_no_glitch`).
4. **Snoop to a sleeping core** keeps working (its L1 clock is not gated) — the 4.2 test
   `test_snoop_while_wfi` must still pass with gating on.
5. **Release vs debug builds** behave the same with gating (`make release-check`).

---

### Task 1: The clock-gate cell

**Files:**
- Create: `rtl/common/clk_gate.sv`
- Create: `asic/clk_gate_sky130.v` (Yosys techmap: `clk_gate` → `sky130_fd_sc_hd__dlclkp_1`)
- Modify: `Makefile` `struct` (allow `$dlatch` only inside `clk_gate`; with `-DFPGA` the module is a
  `BUFGCE` instance, checked in step 8)
- Test: `tb/unit/test_clk_gate.py`

**Interfaces:**
- Produces: `module clk_gate (input clk_i, input en_i, input test_en_i, output gclk_o)`: latch transparent while
  `clk_i` is low, `gclk_o = clk_i & latched(en_i | test_en_i)`; `ifdef FPGA`: `BUFGCE`.

- [ ] **Step 1: Write the failing tests**: `test_passes_clock_when_enabled`, `test_stops_clock_when_disabled`,
  `test_enable_change_while_high_no_glitch` (Review Focus 3: toggle `en_i` in the high phase; `gclk_o` keeps
  the full pulse or none).
- [ ] **Step 2: Run** `make unit T=clk_gate` — FAIL. **Step 3: Implement.** **Step 4: Run** — PASS; `make struct`
  OK (and fails if a latch is added elsewhere: check once with a temporary latch, then remove it).
- [ ] **Step 5: Commit** — `clk_gate: the one clock-gate cell (latch model, sky130 ICG, BUFGCE)`.

### Task 2: Clock energy per gated net in `make energy`; SRAM access energy

**Files:**
- Modify: `scripts/energy.py`, `tb/unit/test_energy_model.py`
- Modify: `docs/adr/016-energy-estimate.md` (an `Update:` line pointing to the ADR of this step)

**Interfaces:**
- Produces: `clock_energy(ff_count_by_clock_net: dict[str, int], toggles: dict[str, int]) -> float` =
  `Σ CLOCK_WEIGHT/2 · ffs(net) · toggles(net)` (a free-running clock toggles twice per cycle, so an ungated
  design gives today's `CLOCK_WEIGHT · ffs · cycles` exactly).
- Produces: option `--clockgate` (run `clockgate -pos <ICG> GATE:CLK:GCLK` on the netlist with a minimum group
  size of 4 flip-flops) so the same RTL is measured with and without fine-grained gates.
- Produces: `sram_energy(reads, writes, bits) -> float` with a per-access weight relative to a flip-flop
  toggle, stated as an assumption in the ADR (the SRAMs of the caches are not in the gate netlist).

- [ ] **Step 1: Write the failing tests**: `test_ungated_equals_old_formula` (same numbers as the stored Sol 2
  result for a fixed `.dat`), `test_gated_net_counts_only_its_toggles`, `test_sram_energy_linear`.
- [ ] **Step 2: Run** `pytest tb/unit/test_energy_model.py` — FAIL. **Step 3: Implement.** **Step 4: Run** — PASS.
- [ ] **Step 5: Run** `make energy CONFIG=sol2` without `--clockgate` — the totals equal `docs/results/sol2-energy.json`
  (self-check against the old model).
- [ ] **Step 6: Commit** — `make energy: clock energy per gated net, --clockgate, SRAM access weight`.

### Task 3: Fine-grained gating: enables where registers hold

**Files:**
- Modify: `rtl/common/regfile.sv`, `rtl/common/muldiv.sv`, `rtl/common/csr.sv`, `rtl/sol/core_pipe.sv` (only
  where a register is written every cycle with its own value: make the hold an explicit enable, so
  `clockgate` can group it; no behaviour change)
- Modify: `docs/results/` (new `clock-gating.json`)

- [ ] **Step 1: Measure the baseline**: `make energy CONFIG=sol2` (CoreMark 1 and 2 iterations, rt-qsort,
  rt-dhrystone) and `make area`; save.
- [ ] **Step 2: Run** `make energy CONFIG=sol2 ENERGY_ARGS=--clockgate` on the unchanged RTL — the gain from
  enables that already exist.
- [ ] **Step 3: Change** the hold patterns into enables, one module at a time; after each: `make unit`,
  `make regress CORE=pipe`, `make release-check` — PASS, then the energy run.
- [ ] **Step 4: Record** per module: energy per iteration, cycles (unchanged), area of ICGs (`make area`
  with the techmap), logic delay (`area.py --xc7`); keep a module's change only if energy × time goes down.
- [ ] **Step 5: Commit** — `Fine-grained clock gating from register enables, measured`.

### Task 4: Coarse gating: the core clock during `WFI`

**Files:**
- Modify: `rtl/sol/core_pipe.sv` (outputs `sleep_o` — WFI waiting in WB, no enabled interrupt pending — and
  `wake_en_o [2:0]` — `mie.MEIE`, `mie.MTIE`, `mie.MSIE`)
- Modify: `rtl/soc/soc_top.sv` (per hart: `clk_gate` on the core clock; enable =
  `~sleep_q | (|({meip, mtip, msip} & wake_en))`; the L1I/L1D clock stays ungated; per L2 bank a
  `clk_gate` closed after `L2_IDLE_GATE` cycles (parameter, default 16) without a request, a response or a
  transaction in the table, opened combinationally by any incoming valid — the bank's input queues stay on the
  ungated clock so nothing is dropped)
- Modify: `rtl/common/csr.sv` (document that `mcycle` counts the core's clock); `docs/spec.md`
- Test: `tb/unit/test_soc_cached.py` (`test_wfi_gated_wakes_on_mtip`, `_on_msip`, `_on_meip`,
  `test_wfi_gated_snoop` = 4.2's test with gating), `tb/unit/test_irq.py` (unchanged, must pass)

- [ ] **Step 1: Write the failing tests** (Review Focus 1, 4).
- [ ] **Step 2: Run** — FAIL. **Step 3: Implement.** **Step 4: Run** `make unit`, `make irq`, `make smp`,
  `make release-check` — PASS.
- [ ] **Step 5: Measure** `sw/irq/timer.c` and an SMP program where hart 1 mostly waits: energy with and without
  the gate (`make energy` on the SoC top with `NHARTS=2`, or on `core_pipe` with `sleep_o` gating modelled in
  the harness if the SoC is too slow for the energy flow — state which).
- [ ] **Step 6: Commit** — `Core clock gated while it waits in WFI`.

### Task 5: ADR and documents

**Files:**
- Create: `docs/adr/<next>-clock-gating.md` (options: explicit gates everywhere vs `clockgate` from enables;
  numbers before/after with date and commit hash; the SRAM-weight and ICG-cost assumptions)
- Modify: `docs/modules/regfile.md`, `muldiv.md`, `csr.md`, `soc_top.md`, `docs/cores/sol/` (the change in
  energy), `CLAUDE.md` state (by the author)

- [ ] **Step 1: Write** them. **Step 2: Run** `make lint struct unit spdx` — OK.
- [ ] **Step 3: Commit** — `ADR: clock gating, measured`.
