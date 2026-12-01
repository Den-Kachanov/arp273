Update: a store hit no longer takes two cycles: the L1D has a one-word store buffer ([ADR 025](025-l1d-store-buffer.md)).
Update: the cores' atomics and LR/SC run in their L1D (an AMO to a line not in M still in the home), and an LR holds its line until the SC ([ADR 026](026-atomics-in-the-l1d.md)).
Update: the L2 is built in banks with one reservation per agent across them, way masks per agent, requests without allocation served from the home's transaction entry, an SC that succeeds only if the reservation is held when it takes effect, and the I/O-coherent ports ([ADR 027](027-l2-banks-way-masks-io-port.md)).

# ADR 022: Cache hierarchy and coherence: private L1s, one banked L2 as home node, home-mediated MSI

## Context

[ADR 019](019-soc-architecture.md) fixed write-back L1D with MSI, an inclusive shared L2 with a directory and
atomics in L2. It left open how the GPU takes part, and planned a full configuration of 1 Naos + 2 Sol. The
author has since set a larger **target architecture**: 2 Naos/Spica + 4 Sol + Hyades, later about
4 Naos + 4 Spica + 8–12 Sol + Hyades in clusters, with the best configuration chosen by measurement. The
hierarchy has to be simple enough to verify this year and still grow to that size. The full design is in
[docs/design/caches-power.md](../design/caches-power.md).

## Options

| Question | Options | Chosen |
|---|---|---|
| Hierarchy | **private L1s + one shared L2 (LLC) with the directory**; cluster L2 + shared L3; private L2 per core + L3; cluster L2 + memory-side system cache | **private L1s + shared L2**: one coherence level; the L2 is home node and system cache in one block (as ARM CMN's HN-F); a further level saves little at this size and doubles the protocol work |
| Growth to clusters | a two-level protocol later; **a recursive home node** | **recursive**: a cluster L2 is a home for its L1s and one agent for the system home; the same four channels at both levels, the same home RTL instantiated twice |
| Who forwards data | the owner to the requester (three hops); **through the home (four hops)** | **through the home**: agents only talk to the home, one serialization point per line, the L2 is updated anyway (no O state); the cost is measured by a recall counter |
| Messages | one channel; **four channels** (`REQ`, `SNP`, `RSP`, `GNT`) | **four**, each with its own queue: the deadlock rules become three assertions |
| L1I | tracked by the directory; **not tracked** | **not tracked**: an instruction miss is a `ReadOnce`, `FENCE.I` invalidates the L1I; what the specification asks |
| GPU and DMA | full MSI agents; **I/O-coherent agents** | **I/O-coherent**: `ReadOnce`, `WriteOnce`, `Atomic`; GPU L1s write-through and invalidated at kernel start, not in the directory (as Vortex and most integrated GPUs) |
| GPU pollution of an inclusive L2 | none; **allocation hint + way mask per agent** | **hint + mask**, defaults "allocate, all ways", set after a measurement |
| Scaling of the home | one home; **banks by line address** | **banks**, `NBANKS` a parameter (1 now) |
| L1 size rule | none; **L1 size / ways ≤ 4 KiB** | **the rule**, checked by `$error`: a future VIPT L1 with 4 KiB pages needs no redesign |

## Decision

- Private L1I (valid/invalid) and L1D (MSI, blocking on Sol) per core, 64-byte lines, physically indexed and
  tagged; one inclusive L2, banked by line address, each bank the home of its lines with a directory in the
  tags (state, sharer vector, owner, busy).
- Home-mediated MSI on four channels, agent ids and transaction ids in every message, one `packed struct` per
  channel in `rtl/pkg`. The home serializes per line; agents always accept `GNT` and `SNP` (a snoop to the line
  of the agent's own pending request may wait for its grant, design rule 1); the home always accepts `RSP`; a
  home transaction never waits for a `REQ`; the interconnect delivers an agent's `GNT` of a line before a later
  `SNP` of that line (design rule 4, found by the review of step 4.1).
- Atomics and LR/SC in the home (the `amo_unit` of ADR 021 moves there, now at line granularity); `Cmo`
  messages for Zicbom/Zicboz; `Offline`/`Online` for power states (ADR 023).
- Non-cacheable regions (PMA table) bypass the caches to AXI-Lite.
- Counters in L1 and L2 (hits, misses, upgrades, recalls, back-invalidations, DRAM bytes), readable from
  the L2 control block at `0x0300_1000`.

## Consequences

- **ADR 019 is updated**: the GPU is an I/O-coherent agent (ADR 019 left "in the protocol or write-through"
  open); the L1I is not invalidated by the directory; the full configuration is the target architecture
  above, and this year's build is up to 4 Sol (+ Spica 1 later) + Hyades in simulation, 2 Sol + Hyades on
  the FPGA.
- **Not built, allowed by the interfaces:** MESI (an upgrade counter will tell), three-hop forwarding, near
  atomics, non-blocking L1D (Naos), private or cluster L2, ring or mesh interconnect. Each needs a
  measurement and an ADR.
- **Verification is written with the protocol:** random coherence tester with a scoreboard and a deadlock
  watchdog, SWMR assertions, all regressions through the caches against Spike and against the cacheless SoC
  of ADR 021, litmus tests, formal on 2 agents in stage 2b.
- **Performance and energy:** the caches must not make the SoC slower or costlier in energy × time than the
  cacheless SoC on the same programs. Measured 2026-11-29 (step 4.1, one Sol 2 hart, working tree on
  `4805898`, `docs/results/soc-caches.json`): with 20 extra memory cycles per response (a DRAM-like latency,
  an assumption) the cached SoC needs 15–19 times fewer cycles than `soc_flat` on CoreMark and the eight
  riscv-tests benchmarks (CoreMark/MHz 1.949 against 0.130). Against the core on an ideal one-cycle BRAM it
  costs 0.0–6.1 % more cycles (CoreMark 0.6 %), `rt-towers` 27 %: a store hit takes two cycles (one sram
  port). Counters (CoreMark): L1I 174 misses in 4.06 M fetches, L1D 77 misses in 0.69 M accesses; in
  `rt-qsort` 257 of the L2's requests were S → M upgrades, the number that will decide MESI. Energy is
  measured with step 5.
- **Several harts** (step 4.2, measured 2026-11-30, working tree on `5b48125`, `docs/results/soc-caches.json`
  key `smp`, hart 0's cycles for the whole program): with a memory answering in the next cycle, contended
  synchronization costs more with the caches, because every AMO and LR/SC goes to the home and takes the
  line from the other L1D: `counter.c` (AMO, CAS and a spinlock on shared words) 43 385 cycles against
  13 382 for `soc_flat` on 2 harts, 76 144 against 35 130 on 4; `lrsc_contend.c` 470 159 against 240 130
  on 2 harts. With 20 extra memory cycles the cached SoC needs 5.6 times fewer cycles on `counter.c` and 8.9
  times fewer on `lrsc_contend.c` (2 harts; 9.5 and 14.5 on 4), and a program without shared writes
  (`race_free.c`) runs as fast as on an ideal memory. The coherence tester also found that LR/SC in the
  home has no forward progress under false sharing (a hart storing next to another hart's lock cleared its
  reservation with every upgrade). Both led to [ADR 026](026-atomics-in-the-l1d.md): atomics in the L1D on a
  line in M, LR/SC always there with a bounded hold; after it `counter.c` needs 28 448 cycles on 2 harts
  (−34 %) and `lrsc_contend.c` 300 155 (−36 %), on 4 harts 600 191 (−45 %, now fewer than `soc_flat`).
