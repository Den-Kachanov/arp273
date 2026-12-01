# ADR 028: Clock gating: gates from the register enables, and the core's clock stopped in WFI

## Context

Step 5 of the plan ([plan](../design/plans/5-clock-gating.md), [ADR 023](023-power-management.md)): the clock
was 40 % of a Sol 2 core's estimated energy per CoreMark iteration ([ADR 016](016-energy-estimate.md): every
flip-flop pays two clock edges a cycle whether it loads or not), and a core waiting in `WFI` paid the full clock
energy for nothing. The rule of Sol 2 applies ([ADR 017](017-multiplier-bits-per-cycle.md)): a change is kept
only if energy × time per CoreMark iteration goes down.

## Options

| Option | Pros | Cons |
|---|---|---|
| A. Explicit `clk_gate` instances in the RTL for every register bank | The designer chooses every gate | Many edits; every gate is a hand-made clock domain; the FPGA cannot take hundreds of gated clocks |
| **B. The RTL keeps plain enables; the ASIC and energy flows turn them into gates (Yosys `clockgate`)** | No RTL change; the same RTL for the FPGA (enables → CE pins); every enable of at least 4 flip-flops gets a gate | Only what synthesis sees as an enable is gated; a register with a reset over its enable is not |
| **C. One explicit gate for a whole core while it sleeps in `WFI`** | A sleeping core costs no clock at all; one cell per hart | The wake-up must come from outside the core (its `mip` has no clock) |

## Decision

B for the fine grain, C for the coarse one:

- **One clock-gate cell** (`rtl/common/clk_gate.sv`): a latch transparent while the clock is low and an AND; an
  enable that changes while the clock is high takes effect at the next edge (no glitch); `test_en_i` for scan.
  sky130: `asic/clk_gate_sky130.v` (`sky130_fd_sc_hd__sdlclkp_1`); FPGA: `BUFGCE` (`-DFPGA`, step 8).
  `make struct` allows a latch only inside `clk_gate`.
- **Fine grain**: `make energy ENERGY_ARGS=--clockgate` runs `clockgate` on the netlist (groups of at least 4
  flip-flops). Yosys 0.66 gates a flip-flop with an enable or an enable over a reset, not one with a reset over an
  enable, so registers that change rarely and have a reset value got the reset folded into their enable:
  `minstret` and the stall and flush counters (`perf_counters`), `mtvec` and `mcause` (`csr`). The same for the
  fetch address `pc_f_q` was measured and rejected (below).
- **Coarse grain**: `core_pipe` reports `sleep_o` (a `WFI` is in WB and no fetch is in flight or starting: no
  response can then arrive while the clock is stopped; once an enabled interrupt is seen the `WFI` leaves WB, a
  fetch starts in that cycle and `sleep_o` falls, so it needs no term for the interrupt) and `wake_en_o` (`mie`: MEIE, MTIE, MSIE). `soc_top` gates each hart's core clock
  (`GATE_WFI`, default 1): closed from the cycle after `sleep_o`, opened combinationally by an interrupt line
  enabled in `wake_en_o` (the latch takes it in the low phase before the edge) or by the reset. The hart's L1I
  and L1D stay on `clk_i`: a sleeping hart's L1D answers snoops.
- **`mcycle` counts the core's clock**: it stops while the core sleeps; `mtime` does not ([spec](../spec.md)).
- **The energy model** counts the clock per clock net: `CLOCK_WEIGHT / 2 × clock pins on the net × toggles of
  the net` (an ICG's clock pin costs one flip-flop pin); without gates this is the old `CLOCK_WEIGHT ×
  flip-flops × cycles` (checked: the stored Sol 2 run recomputed gives the same numbers to the unit). The core
  harness models the `soc_top` gate (`GATE_WFI=1`, `energy.py --gate-wfi`). An SRAM access weight
  (`SRAM_ACCESS_WEIGHT = 2` per bit, an assumption) is defined for later SoC-level estimates; the core netlist
  has no SRAM.

## Consequences

Measured 2026-12-01 (working tree on `5c51c35`, `docs/results/clock-gating.json`; Sol 2, release build; energy in
the units of ADR 016):

| CoreMark iteration | Cycles | Logic | Clock | Energy |
|---|---|---|---|---|
| No gating | 510 631 | 5.822e9 | 3.828e9 | 9.650e9 |
| `clockgate` on the RTL as it was | 510 631 | 5.380e9 | 1.119e9 | 6.499e9 (−32.7 %) |
| + reset in the enable of `pc_f_q`, `mtvec`, `mcause`, counters (rejected) | 510 631 | 5.583e9 | 0.958e9 | 6.541e9 |
| + the same without `pc_f_q` (**kept**) | 510 631 | 5.413e9 | 0.970e9 | **6.383e9 (−33.9 %)** |

- The cycles do not change, so energy × time falls by the same 33.9 %. `rt-qsort` −32.2 %, `rt-dhrystone`
  −34.1 %. 3 587 of 3 748 flip-flops are behind 48 gates (3 397 behind 45 before the enables above); the
  register file alone is 1 984 of them. On the free clock remain `mcycle` (it changes every cycle), `pc_f_q` and
  control bits.
- `pc_f_q` changes in almost every cycle (a fetch per cycle while the pipeline flows): a gate saves little,
  and the folded reset and the new mux order raised the logic energy more than the clock fell. The logic of one
  module cannot be told apart in this flow (the netlist's nets are renamed), so the decision was by A/B runs.
- A core that sleeps most of the time (`sw/irq/sleep.c`: 20 rounds of a little work and a `WFI` of 2 000 cycles;
  the whole program, 55 663 cycles, energy before the enables above): no gating 612.5e6; `clockgate` 265.3e6
  (−57 %); the core's clock stopped in `WFI` 312.2e6 (−49 %); both 219.6e6 (−64 %, −17 % against `clockgate`
  alone). The gate around the core is outside the core's netlist: its own clock pin (2 units a cycle, about
  0.1e6 here) is not counted. Leakage is not modelled: a sleeping core still leaks (power-off is step 6).
- **Area**, sky130 (Yosys 0.66, `synth`, `clockgate -liberty`, `dfflibmap`, `abc -liberty`, one run, no place and
  route): 210 807 → 175 966 µm² (−16.5 %): 48 gate cells (`dlclkp_1`, 841 µm²) replace the 2:1 enable
  multiplexer in front of every gated flip-flop. On the FPGA nothing changes (the enables go to the CE pins of the
  flip-flops); the OpenLane flow does not yet run `clockgate` (to add with step 8's ASIC configuration).
- Not built: the plan's gate of an idle L2 bank. The energy flow simulates `core_pipe` only, so its gain cannot
  be measured yet; it comes with an SoC-level energy flow (step 6).
- Tests: `test_clk_gate.py` (the clock passes and stops; an enable change in the high phase cuts no pulse;
  the test enable), `test_soc_cached.py` (`test_wfi_gated_wakes_on_mtip`, `_on_meip` with MTIP high but not
  enabled, `_on_a_one_cycle_pulse`; the `WFI` is the last word of a line, so its next fetch is in flight when it
  reaches WB; the 4.2 tests of wake-up by `msip` and of a snoop to a sleeping hart now also check that its
  `mcycle` stood still: all fail with `GATE_WFI = 0`), `test_energy_model.py` (clock per net, ICGs in the netlist, SRAM weight), `test_csr.py`
  (writes of other CSRs leave `mcause` and `mtvec`), `test_perf_counters.py` (a `minstret` write without a
  commit). `make irq` (with `sleep.c`), `make smp`, `release-check`, riscv-tests 100/100.
- Mutation check: `clk_gate` 4, `perf_counters` 13, and the new or changed mutants of `soc_top` (3), `core_pipe`
  (2) and `csr` (3), all caught ([verification](../verification.md)). Four survived at first and each showed a
  gap: a disabled line opening the gate, a fetch in flight or starting when the `WFI` reaches WB (the tests now
  make both happen), and a term of `sleep_o` that the fetch term already covers (removed).
