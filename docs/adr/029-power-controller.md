# ADR 029: The power controller: RETENTION and OFF per hart, a Q-channel handshake, isolation with poison

## Context

Step 6 of the plan ([plan](../design/plans/6-power-controller.md)), the deep states that [ADR 023](023-power-management.md)
designed: every hart (core, L1I, L1D) is a power domain with RUN, CLOCK_GATED, RETENTION and OFF. CLOCK_GATED
is built ([ADR 028](028-clock-gating.md)). A hart in RETENTION or OFF has no clock, so it cannot answer snoops:
its L1D must leave the directory first. Neither the FPGA nor the sky130 flow can cut power (no UPF), so the
saving of the deep states is an estimate; their sequences, isolation and resets are built and verified, because
they shape the cache protocol and are expensive to add later. The author asked for production-grade
verification (2026-12-01).

## Options

| Question | Options | Chosen |
|---|---|---|
| CLOCK_GATED | the local WFI gate of step 5; driven by the controller | **local**: no added wake latency; the controller sees it and counts its cycles |
| Handshake | P-channel-like (request with a target state); **Q-channel-like** (quiesce: accept or deny) | **Q-channel**: the domain does the same for RETENTION and OFF (its L1D leaves the directory); the difference (reset or not) is only in the controller |
| Leaving the directory | **`PutM`/`PutS` per line, then `Offline`**; only `PutM` and the home scans its directory; the home recalls everything | **per line in the L1D**: the directory stays exact, the home needs one bit per agent |
| An interrupt during the flush | **deny**; finish and wake at once | **deny**: before `Offline` the walk stops between lines; after it the L1D rejoins (`Online`) and then denies, so the core keeps running and is never stopped awake |
| Start after OFF | **reset address and a warm-boot check in `crt0`**; a boot address input of the core; the boot ROM | **`crt0`** (`-DPM`) now, the boot ROM with step 7 |
| Isolation | **every output**; only the valid bits | **every output**: on a chip a floating bus into always-on logic draws current; poison checks all of it |
| The last hart | refuse a stop that leaves no hart able to wake; allow it | **refuse** unless system suspend is allowed |
| Idle policy | **software** (break-even); hardware demotion after N idle cycles | **software**, from the estimate below |
| An idle L2 bank | a clock gate when the bank is idle; nothing | **a gate**: the estimate shows a gain (below) |

## Decision

- `rtl/soc/pmu.sv` at `0x0300_0000`, one FSM per domain: RUN → ENTER (`pwr_req`) → ISO (isolation, clocks
  still on) → SLEEP (clocks off; OFF: reset held) → WAKE (clocks on, still isolated; OFF: 2 cycles of reset) →
  ONLINE (isolation off, the L1D sends `Online`; the core stopped or in reset) → RUN. Registers per domain:
  `target` (2 RETENTION, 3 OFF, 0 wake), `status`, `wake_mask`, `resume_addr`, `opaque`, cycles per state, deep
  entries, the last entry and exit latencies ([module](../modules/pmu.md)). `START_OFF` leaves harts in OFF.
- The L1D's flush engine ([l1d](../modules/l1d.md#leaving-the-directory)): an empty set costs a cycle, a valid
  line a `PutM`/`PutS` and its `PutAck`, then `Offline` to every bank; `Online` on the way back. The bank marks
  the agent offline and drops its reservation; in simulation a snoop to an offline agent, a request from one
  or an `Offline` of an agent still in the directory is an error.
- `soc_top`: per hart an L1 clock gate and a core clock gate (the WFI gate AND the controller's enable), the
  domain's and the core's resets, and a `dom_out` (`poison` + `iso`) on every output. The L1I is invalidated at
  accept.
- `sw/lib/hsm.c`: `hart_start`, `hart_stop`, `hart_suspend`, `hart_get_status` with SBI HSM conventions;
  `hsm_suspend_ctx` (a non-retentive suspend that returns like `setjmp`); `hsm_idle`. `crt0 -DPM`: the warm boot.
- `l2_bank.idle_o` and a gate per bank (`GATE_L2`).

## Consequences

Measured 2026-12-01 on commit `fc8ff5e` (a clean tree; `make pm NHARTS=2`, `sw/pm/idle.c`, 16 KiB L1D, one memory cycle;
`docs/results/power-states.json`):

| | RETENTION | OFF |
|---|---|---|
| Entry, L1D with a few lines (request to accept) | 130 cycles | 148 cycles |
| Entry, L1D full of dirty lines (256) | 1 606 cycles | 1 606 cycles |
| Exit in hardware (wake to RUN) | 6 cycles | 7 cycles |
| Wake to the caller (with the software: OFF is the warm boot and the context restore) | 27 cycles | 154 cycles |
| Writing the 256 lines again after the wake / with the lines still in the L1D | 4 365 / 2 054 cycles | 4 371 / 2 054 cycles |

Estimate (`scripts/power_states.py`; sky130_fd_sc_hd liberty, no layout, srams excluded; one energy unit of
ADR 016 = `C_in · VDD² / 2` with the mean input capacitance of the mapped cells; 37.4 MHz from the r5 layout;
RETENTION keeps 10 % of the leakage, an assumption):

| Per CPU domain | tt_025C_1v80 | tt_100C_1v80 |
|---|---|---|
| Leakage of core + L1 logic | 0.18 µW | 58.5 µW |
| Energy per cycle: RUN (CoreMark, ADR 028) / CLOCK_GATED / RETENTION / OFF (units) | 12 502 / 3 445 / 0.13 / 0 | 12 917 / 3 860 / 41.7 / 0 |
| RETENTION beats CLOCK_GATED from (idle cycles): empty L1D / full dirty L1D | 98 / 9 054 | 88 / 8 168 |
| OFF beats RETENTION from (idle cycles) | 11.9 million | 38 116 |

- **What a deep state saves here is the L1 clock, not leakage.** In CLOCK_GATED the L1s keep their clock to
  answer snoops; after the fine gates of ADR 028 they still drive 1 722 clock pins (L1I 648, L1D 1 074): 3 444 units
  a cycle, against 1.3 units of leakage at 25 °C and 418 at 100 °C. So RETENTION pays off after a short idle (its
  cost is the wake's software and, with a dirty L1D, the flush and the refill), and OFF only where leakage is
  large: at 25 °C after 11.9 million idle cycles (0.3 s), at 100 °C after 38 116. On a modern node the leakage
  term grows and OFF moves forward; the sequences built here do not change.
- **The idle policy** (`hsm_idle`, constants in `hsm.h`) uses the full-dirty break-evens: RETENTION from
  9 054 idle cycles, OFF over RETENTION from 11.95 million. `sw/pm/idle.c` checks the choice for idles of 50 to
  30 000 cycles.
- **An idle L2 bank** still drives 811 clock pins after the fine gates (test geometry, 2 KiB), 1 622
  units a cycle: 47 % of a CPU domain in CLOCK_GATED. Its gate opens in the cycle anything arrives, so it
  costs no latency; the coherence tester checks at quiescence that every bank's clock is stopped, and runs all
  its configurations with the gates.
- **Area** (sky130_fd_sc_hd tt_025C_1v80, Yosys 0.66 `synth -flatten`, `dfflibmap`, `abc -liberty`, no fine clock
  gates, one run, no place and route; `soc_top` with 2 harts, L1 1 KiB, L2 2 KiB, the srams as black boxes):
  1 101 469 → 1 174 954 µm² (+6.7 %). The controller alone is 53 508 µm² of the 73 485 (1 312 flip-flops: per
  domain six 64-bit counters, `resume_addr` and `opaque`); isolation, the flush engine, the domain glue and the
  bank gates are the other 20 000. The counters could be narrowed (32 bits, or only the deep states) if area
  matters more than the diagnostics; with the full caches the share is smaller (not measured: the full L2 keeps
  its directory in flip-flops).
- **Programs that do not use the controller** run as before: CoreMark/MHz 1.960 on `CORE=soc`, riscv-tests
  100/100, `make regress CORE=soc`, `smp`, `irq`, `litmus` on 2 and 4 harts.
- **Found on the way:** an uncached load right after a store hit left the store in the L1D's store buffer outside
  `M_LOOK` ([ADR 025](025-l1d-store-buffer.md)), where a snoop could read the line without it (fixed:
  `test_store_hit_then_uncached_load`); and a gap in the coherence tester's model (two SCs of one I/O agent in two
  banks in one cycle).
- **Verification:** `test_iso.py`, `test_pmu.py` (every transition, races with wakes and target writes, the
  last-hart rule, counters, both XLEN and `START_OFF`), the coherence tester with agents leaving and rejoining
  the directory at random (a quarter of the flushes aborted) plus five directed tests, `test_pmu_soc.py`
  (RETENTION keeps the registers and stops both clocks, OFF resets and resumes, an interrupt during the flush,
  the last-hart rule, `hart_start`, and a build without isolation that the poison makes fail), `make pm` on 2
  and 4 harts with and without `START_OFF`. Mutation check: `iso` 3, `poison` 3, `pmu` 23, `dom_out` 3, the power
  mutants of `soc_top` 11, the new ones of `l1d` and `l2_bank` ([verification](../verification.md)).
- **Not modelled:** the leakage of the srams and of the always-on cells, the energy of the isolation cells,
  retention flip-flops, the power switches' wake-up time and in-rush current. On the chip (step 8) the flow needs
  power domains (UPF) before any of this saves leakage.
