# ADR 027: L2 banks, way masks and the I/O-coherent port

## Context

Step 4.3 of the plan ([ADR 022](022-cache-hierarchy-and-coherence.md), [plan](../design/plans/4.3-banks-io-coherent-port.md))
prepares the L2 for more agents and for the GPU of stage 3: the L2 in several banks, a way mask per agent so that
GPU traffic cannot evict the CPUs' working set, and the I/O-coherent port through which Hyades will reach memory
(`ReadOnce`, `WriteOnce`, `Atomic`; ADR 022 "I/O-coherent agents"). Questions the design left open:

1. What a request that should not allocate (`alloc = 0`, or an agent with no ways) does.
2. How LR/SC keep one reservation per agent when an agent's lines live in several banks.
3. When an SC decides that it succeeds, now that an agent (the GPU) has several requests in flight.

## Options

**No allocation.**

| Option | Pros | Cons |
|---|---|---|
| A. Allocate anyway | Nothing new in the bank | A streaming GPU evicts the CPUs' lines; the mask means nothing for a zero mask |
| B. Send the request past the home straight to memory | Simple data path | The home no longer orders the line: a CPU could miss on it while the write is in flight; breaks coherence |
| **C. The home serves it from its transaction entry**: read the line into the entry, answer, merge a write and write it back | The line stays ordered by its home (busy until memory has the write); no snoop needed (not in the L2, so in no L1) | A merged write costs a memory read (a whole-line `WriteOnce` skips it); one more phase in the bank |

**One reservation across banks.**

| Option | Pros | Cons |
|---|---|---|
| A. Reservations per bank, as before | Nothing new | An LR to a line of bank 1 does not end a reservation in bank 0: an SC there may succeed after a later LR elsewhere (wrong under the ISA) |
| B. One reservation table outside the banks | Exact | Every LR/SC of every bank goes through it; a new block on the path of every SC |
| **C. Each bank says when it sets or ends an agent's reservation (registered), the others drop theirs** | A few wires per agent; the banks stay independent | The drop arrives one cycle later: an SC in the same cycle as an LR of its agent in another bank is ordered before it |

## Decision

- **Banks**: line `l` in bank `l % NBANKS`, each bank the home of its lines, `L2_BYTES / NBANKS` each. Until step
  7 gives each bank an AXI port, `rtl/cache/line_arb.sv` merges the banks' memory ports (round robin, a FIFO of
  bank ids for the in-order answers).
- **Way masks** in the L2 control block (`rtl/cache/l2_ctrl.sv`, `0x0300_1000`): a miss's victim is chosen among
  the requester's ways only; a cache cannot get a zero mask (the write is ignored). The control block also shows
  every bank's counters.
- **No allocation, option C**: a `ReadOnce`, `WriteOnce` or `Atomic` that misses with `alloc = 0` or from an agent
  with a zero mask is served from its entry (`FILL`, answer, `NAW`); a whole-line `WriteOnce` is written without
  the read. The answer goes before the write to memory; the entry keeps the line busy until memory acknowledges
  it, so a `WriteAck` still means "visible to every later request".
- **Reservations, option C**: `resv_drop_o` / `resv_kill_i` between the banks; an SC fails in a cycle its agent's
  kill arrives.
- **An SC succeeds only if the reservation is still held when it takes effect** (not when the home decided its
  snoops). If its snoops were already sent and it fails, the directory still records that they took every copy.
- **The I/O-coherent ports** (`NDMA` in `soc_top`): `REQ` and `GNT` only, up to 8 requests in flight (`txn`),
  `src` set by `soc_top`. A `WriteAck` means visible to every later request of every agent; requests in flight
  to different lines finish in any order.

![soc_top memory system](../img/l2-banks-io.svg)

![An I/O request in its bank](../img/io-request.svg)

## Consequences

Before and after this step (measured 2026-12-01 unless marked; details below):

| | Before (step 4.2, `97b53d9`) | After (this ADR) |
|---|---|---|
| L2 banks | one | `NBANKS` (1, 2, 4 tested), line `l` in bank `l % NBANKS` |
| Ways an agent may fill | any | its way mask (`l2_ctrl`, `0x0300_1000`) |
| A request that should not stay in the L2 | allocated anyway (the `alloc` hint ignored) | served from memory, nothing allocated |
| GPU / DMA access | none (no port) | `NDMA` I/O-coherent ports, up to 8 requests in flight each |
| LR/SC reservation of an agent | per bank | one across the banks |
| SC success decided | at its directory step | when it takes effect |
| Memory of a bank to its transactions | fixed order (worst wait 1 264 cycles) | round robin (worst 23 cycles) |
| `ReadOnce` hits, lines per cycle | — | 0.25 per bank (0.50 with 2) |
| Two L1Ds' lines read again from memory while 64 lines stream past | — | 15 with allocation, 0 without |
| `sw/smp` on 4 harts, cycles (`counter.c`, `race_free.c`, `lrsc_contend.c`) | 75 893, —, 600 191 ([ADR 026](026-atomics-in-the-l1d.md), 2026-11-30) | 1 bank: 75 938, 3 546, 600 191; 2 banks: 75 859, 3 540, 600 193 |
| CoreMark/MHz (one hart) | 1.960 | 1.960 (1 or 2 banks) |
| L2 counters visible to software | no (harness only) | every bank's, at `0x0300_1400` |
| `l2_bank` area, 2 KiB / 4 ways / 5 agents | 9 642 LUT6, 7 911 FF | 15 133 LUT6, 7 930 FF (+57 % LUT) |
| New blocks | — | `line_arb` 596 LUT6; `l2_ctrl` 610 LUT6 |
| Mutants (`l2_bank`, `soc_top`, new modules) | 20 + 5 | 31 + 8 + 7 + 8, all caught |
| Bugs the random tester can see | L1Ds only | L1Ds, I/O agents, banks: found three in the home (below) |

- The random coherence tester runs with 1, 2 and 4 banks and 0, 1 and 2 I/O agents (`tb/unit/io_agent.py`:
  random `ReadOnce`, `WriteOnce` with random strobes, AMOs, LR/SC, random `alloc`). It checks an I/O request in
  the cycle the home executes it (`coh_tb.sv` `hx_*`), which is its exact place in the coherence order: no L1
  holds the line then (a `ReadOnce` leaves S copies, which only read) and the home keeps the line busy until it
  answers. The L1Ds' far atomics are now checked there too.
- It found three bugs in the home, each fixed:
  1. reservations per bank (above, option A): `test_io_port.py::test_sc_after_lr_elsewhere_fails` with two banks
     failed before the fix;
  2. an SC deciding success at its directory step: the same test with one bank failed with the old rule;
  3. an SC that failed after its snoops (its reservation killed by another bank in between, a consequence of the
     fix of 1) left a stale sharer in the directory: the snooped L1D had given the line up, the home still
     counted it, so a later `GetM` of that L1D got an upgrade without data (stale data in the random test), and
     an `Inv` to it could wait in the L1D for a grant queued behind the snooping transaction (a deadlock in the
     random test). Found with the byte history of the checker and `COH_TRACE_LINE`.
  None of them could show with the L1Ds of step 4.2 alone: an L1D has one request in flight and since
  [ADR 026](026-atomics-in-the-l1d.md) sends no LR/SC to the home. The deadlock first looked like a fault of
  the L1D's snoop rule; changing that rule did not stop the stale data, and the mutants of the changed rule
  survived once the directory was fixed (a snoop to a line the L1D gave up meets its write-back buffer until
  `PutAck`), so the L1D is unchanged.
- Directed tests of the I/O port (`test_io_port.py`, on the tester's bench): a `WriteOnce` over a line an L1D
  holds dirty (the dirty bytes outside the strobes survive, with and without allocation), a `ReadOnce` racing an
  upgrade (the store's bytes are all old or all new, delays −6..6), L1Ds and I/O agents adding to one counter
  (exact sum), streaming without allocation keeps the L1Ds' lines in the L2. In the SoC, a program and the I/O
  port pass data both ways.
- **The bank's memory is taken round robin** by its transactions (victim write-backs, writes without allocation,
  fills). Found by the throughput measurement: with the fixed order (the lowest entry first) a request without
  allocation waited up to 1264 cycles (mean 19) while younger requests kept refilling the low entries. The
  throughput test now bounds the worst latency (≤ 100 cycles without background traffic).
- Measured 2026-12-01 (working tree on `97b53d9`, `docs/results/soc-caches.json` keys `io_port`, `banks`,
  `coremark_nbanks`). I/O port on the tester's bench (`scripts/io_throughput.py`: 4 transactions per bank, a
  memory answering 1–3 cycles after a request, one memory request in flight per bank, 256 requests per port and
  pattern, up to 4 in flight), lines per cycle and worst latency in cycles:

  | Pattern | 1 bank, 1 port | 2 banks, 1 port | 2 banks, 2 ports | 2 banks, 2 ports, 4 L1Ds busy |
  |---|---|---|---|---|
  | `ReadOnce` of lines in the L2 | 0.25 (4) | 0.50 (4) | 0.50 (4) | 0.25 (12) |
  | `ReadOnce` without allocation (memory) | 0.20 (23) | 0.39 (11) | 0.39 (23) | 0.26 (27) |
  | whole-line `WriteOnce` without allocation | 0.25 (15) | 0.47 (9) | 0.48 (15) | 0.30 (17) |
  | 8-byte `WriteOnce` into the L2 | 0.33 (3) | 0.66 (3) | 0.67 (3) | 0.25 (47) |

  A bank serves one I/O request per 3–4 cycles (it does one action per cycle: take, directory, execute, the
  data); a second port adds nothing without a second bank. At 0.25 lines per cycle a bank gives 16 bytes per
  cycle, a quarter of what 16 FP32 lanes would ask of a matrix-vector product without reuse (stage 3 sizes
  the GPU's L1, coalescing and the number of banks from this). Streaming 64 lines through port 0 while two L1Ds
  reuse 12 lines in the L2: with allocation the L1Ds read 15 lines again from memory (17 with two banks),
  without allocation (a zero way mask) none.
- The harts see no difference from banks on the `sw/smp` programs with 4 harts (`counter.c` 75 938 → 75 859
  cycles, `race_free.c` 3 546 → 3 540, `lrsc_contend.c` 600 191 → 600 193 with one memory cycle; the same within
  0.4 % with 20): they contend on a few lines, not on the bank. CoreMark/MHz 1.960 with one bank and with two
  (one hart). Banks are for the GPU and for more cores.
- Area (Yosys 0.66, `synth -flatten; abc -lut 6`, srams as black boxes, one run, XLEN 64, a 2 KiB bank of 4
  ways with 5 agents): `l2_bank` 9 642 → 15 133 LUT6 (+57 %), 7 911 → 7 930 flip-flops. Most of it is the
  512-bit merges and the writes of a whole line into every transaction entry for requests without allocation;
  one NAW buffer per bank (the memory has one request in flight) instead of the line in every entry would save
  much of it, to be measured before the FPGA (step 8). `line_arb` (2 banks): 596 LUT6, 16 flip-flops;
  `l2_ctrl` (5 agents, 8 ways, 2 banks): 610 LUT6, 105 flip-flops. Energy not measured.
- Mutation check: `l2_bank` 31 mutants (11 new: way mask, alloc hint, no allocation, SC timing, reservations
  across banks, the round robin), `line_arb` 7, `l2_ctrl` 8, `soc_top` 8, all caught.
