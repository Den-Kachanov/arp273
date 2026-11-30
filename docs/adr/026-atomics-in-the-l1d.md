# ADR 026: Atomics and LR/SC in the L1D, with a bounded hold after LR

## Context

ADR 022 put the atomics and LR/SC of the cores in the home (the L2 bank): an L1D gave the line up (PutM
or PutS), waited for PutAck and sent an `Atomic`; the home recalled every other copy and answered. Step 4.2
measured two problems with it (30.11.2026, `docs/results/soc-caches.json` key `smp`, the coherence tester):

- **Time.** Every atomic took the line away from every L1D, also from the requester, and went to the home
  even when the L1D held the line in M. With a memory answering in the next cycle, `counter.c` (AMO, CAS and
  a spinlock) needed 43 385 cycles on 2 harts against 13 382 without caches, `lrsc_contend.c` 470 159
  against 240 130.
- **Forward progress.** Nothing held the line between an LR and its SC. A hart storing to the line of
  another hart's reservation cleared it with every upgrade: in `test_false_sharing_lock` two harts made no
  acquisition in 8000 LR/SC tries while a third stored next to the lock. The ISA allows it, but software
  that keeps a field next to a lock would hang.

## Options

| Option | Pros | Cons |
|---|---|---|
| A. Keep the atomics in the home, add a hold of the reserved line there | No change in the L1D | The home cannot set aside other agents' requests to the line without blocking the holder's SC behind them in `REQ` (an offered message stays until taken, design rule 4); needs a retry answer in the protocol; the time problem stays |
| **B. Atomics and LR/SC in the L1D on the line in M (as Rocket and most cores do); LR holds the line for a bounded time** | An atomic on a line already in M costs two cycles and no message; contended atomics move the line like stores do; the hold gives forward progress; no protocol change | An atomic unit (as the home's) in every L1D; a snoop may wait up to `LR_HOLD` cycles |
| C. B without the hold | Simpler | The livelock under false sharing stays (now with two harts in LR/SC loops too) |

## Decision

Option B (`rtl/cache/l1d.sv`):

- An AMO, LR or SC to a cacheable line needs it in M: a line in S is upgraded and a missing one fetched
  with `GetM`, as for a store; after the grant the set is read again (`M_REREAD`) and the lookup runs once
  more. In M the L1D reads the word, computes the operation (`.W` and `.D`, the same operations as the
  home), writes the result in the next cycle (`M_AMOW`) and answers the old word. Snoops cannot start in
  `M_LOOK`, `M_REREAD` or `M_AMOW`, so nobody sees the line between the read and the write.
- **Reservation**: one line per L1D, set by LR, cleared by every SC and when the line leaves (`Inv`,
  `Recall`, eviction; a `Downgrade` keeps it: the line is still unwritten by others). An SC without the
  reservation answers 1 at once and sends nothing.
- **Hold**: the first LR since the line came (or since the last SC) holds it for `LR_HOLD` cycles (64): a
  snoop to the line waits until the SC or the end of the hold, and meanwhile the core's requests go first
  (the SC must get through). A hold is never extended; later LRs without an SC (a spin on a taken lock) do
  not hold, so the hart that frees the lock gets the line within `LR_HOLD` cycles.
- The home keeps its atomics and reservations for agents without a cache (the GPU and DMA, ADR 022); the
  L1D no longer sends `Atomic`. Uncached addresses keep the plain access of the io port.

## Consequences

- Design rule 1 of ADR 022 (which snoops may wait) gains a case: a snoop to the line of an LR's hold, at
  most `LR_HOLD` cycles. A snoop waiting for an agent stops the home's snoop sender for that time.
- The coherence tester checks atomics in the cycle the L1D runs them; an SC may fail without a write of
  another agent (its line was taken by an L2 back-invalidation): counted as spurious, not an error.
- Measured 30.11.2026 (working tree on `5b48125`, `docs/results/soc-caches.json` key `smp`, hart 0's cycles
  for the whole program, memory answering in the next cycle):

  | Program | Harts | Atomics in the home (before) | Every AMO in the L1D | **This decision** | `soc_flat` |
  |---|---|---|---|---|---|
  | `counter.c` (AMO counter, CAS, `amoswap` spinlock) | 2 | 43 385 | 34 413 | **28 448** (−34 %) | 13 382 |
  | `counter.c` | 4 | 76 144 | 122 578 | **75 893** (−0.3 %) | 35 130 |
  | `lrsc_contend.c` (10 000 LR/SC increments per hart) | 2 | 470 159 | 300 155 | **300 155** (−36 %) | 240 130 |
  | `lrsc_contend.c` | 4 | 1 100 255 | 600 191 | **600 191** (−45 %) | 720 227 |
  | `race_free.c` (no shared writes) | 2 | 3 543 | — | 3 543 | 3 508 |

  "Every AMO in the L1D" was built and measured first: a spinlock of `amoswap` on 4 harts moved its line
  between the L1Ds on every AMO and got 61 % slower, which is why an AMO to a line not in `M` stays a far
  atomic. With the hold, `lrsc_contend.c` retires 60 064 instructions on 2 harts instead of 180 064: the
  SCs no longer fail and retry. With 20 extra memory cycles the cached SoC needs 8.5–25 times fewer cycles
  than `soc_flat` on these programs.
- `test_false_sharing_lock` with the third hart storing back to back: every acquisition succeeds and the
  counter is exact (before: none in 8000 tries).
- Area of the L1D logic with the srams as black boxes (16 KiB / 4 ways, XLEN 64, Yosys 0.66, `synth
  -flatten; abc -lut 6`, one run): 5698 → 5890 LUT6 (+3.4 %), 2755 → 2833 flip-flops (reservation, hold
  counter, the result register). Energy not measured (`make energy` covers the core); an atomic on a line
  in `M` now sends no message at all.
- One hart: the 29 benchmarks of `make bench CORE=soc` take exactly the cycles of ADR 025's measurement
  (none of them uses atomics), CoreMark/MHz 1.960.
- Still pass: riscv-tests 100/100 (`rv64ua` included, also with `MEM_STALL=0.3`),
  `make regress` and `make fuzz` with `CORE=soc`, `make smp` and `make litmus` on 2 and 4 harts.
- Tests: `test_l1d.py` (AMO on a line in M, far AMO on a missing line and on a line in S, LR/SC, an SC
  without the reservation, after a Recall and after an eviction, the hold until the SC, the end of the hold,
  LRs spinning without starving a snoop); the coherence tester; mutants `l1d` 38/38.
