# L2 bank (`rtl/cache/l2_bank.sv`)

One bank of the shared L2 and the **home node** of its lines ([ADR 022](../adr/022-cache-hierarchy-and-coherence.md),
[design](../design/caches-power.md)). Every coherent request of every agent for a line of this bank is
serialised here; agents never talk to each other.

![L2 bank](../img/l2_bank.svg)

## What it keeps

Per line, in flip-flops: valid, dirty (against memory), the tag, and the directory: state `I`/`S`/`M`, a
sharer vector of `NAGENTS` bits and the owner. Valid, dirty and state are reset; the tags are not. The data
are in one `sram` (one line per entry). The L2 is inclusive of every L1D: a victim that an agent holds is
invalidated (sharers) or recalled (owner) first. Replacement: tree pseudo-LRU; an invalid way first; never a
way with a transaction in flight.

A **transaction table** of `TT` entries holds the lines in flight, one transaction per line. A request to a
line in flight, or to a line whose eviction is not finished, waits at the head of `REQ` and blocks the
requests behind it (head of line: a cost in time, counted, not in correctness).

## Requests

| Request | Snoops | Answer and directory |
|---|---|---|
| `GetS` | `M` elsewhere: `Downgrade` to the owner | `DATA_S`; sharers += requester (and the old owner) |
| `GetM` | `M` elsewhere: `Recall`; `S`: `Inv` to the other sharers | a sharer gets `GRANT_M` (an upgrade, no data), others `DATA_M`; owner = requester |
| `PutS` | — | `PUT_ACK`; the sharer bit is cleared |
| `PutM` | — | `PUT_ACK`; the owner's line is written; a `PutM` from a non-owner (it lost a race with a `Recall` and already sent its data) is only acknowledged |
| `ReadOnce` | `M`: `Downgrade` | `READ_DATA`; the reader is not recorded (L1I, GPU, DMA) |
| `WriteOnce` | `M`: `Recall`; `S`: `Inv` to all | merged by `strb`; line `I` in every L1; `WRITE_ACK` |
| `Atomic` (AMO) | as `WriteOnce`, the requester's own copy too | read-modify-write in the sram (ops of the A extension, `.W` and `.D`); `ATOMIC_RESP` with the old line |
| `Atomic` LR / SC | LR as `ReadOnce`; a successful SC as `WriteOnce` | LR sets the reservation; SC answers 0 (stored) or 1 at the byte of `offset` |
| `Offline` / `Online` | — | the agent's reservation is dropped / nothing; `OFFLINE_ACK` / `ONLINE_ACK` |

Reservations (LR/SC): one per agent, a whole line. A `GetM`, `WriteOnce`, successful SC or atomic to the line
clears the other agents' reservations; the agent's own accesses never clear its own (as in Spike), its SC and
its `Offline` do.

**Who sends atomics.** Since [ADR 026](../adr/026-atomics-in-the-l1d.md) an L1D runs LR/SC and the AMOs on
lines it holds in `M` itself; it sends `Atomic` only for an AMO to a line it does not hold in `M` (a far atomic,
cheaper than moving a contended line), never LR or SC. The home's LR/SC and reservations serve agents without
a cache (GPU, DMA). LR/SC in the home has no forward progress under false sharing: a hart storing next to the
reserved word clears the reservation with every upgrade `GetM` (measured 30.11.2026 before ADR 026: two harts
made no acquisition in 8000 LR/SC tries); the L1D's hold after LR is what fixes it for the cores.

## How it runs

One controller does one action per cycle, in this order: write a line that came from memory; decide the
snoops of a request (`DIR`); execute a request whose snoops are answered (`EXEC`: one cycle, or two when it
reads the sram first); start a victim write-back; start a memory read; take a new request. A small sender
puts one snoop per cycle on `SNP`. `RSP` is always accepted (rule 2 of the design): dirty snoop data go into
the sram in that cycle, and the controller waits for the sram then. Memory: one request in flight.

## Ports

| Port | Direction | Description |
|---|---|---|
| `req_*`, `snp_*`, `rsp_*`, `gnt_*` | | the four channels (`soc_pkg::req_t` … `gnt_t`), valid/ready each |
| `mem_req_valid_o`, `mem_req_ready_i`, `mem_req_we_o`, `mem_req_line_o`, `mem_req_data_o` | out/in | one line per request |
| `mem_rsp_valid_i`, `mem_rsp_data_i` | in | the answer; a write answers with an empty response |
| `perf_o` | out | `soc_pkg::l2_perf_t`: hits, misses, upgrades, recalls, invs, back_invs, atomics, mem_reads, mem_writes |

| Parameter | Default | Meaning |
|---|---|---|
| `BANK_ID`, `NBANKS` | 0, 1 | which lines (line % `NBANKS`) |
| `NAGENTS` | 2 | width of the sharer vector |
| `BYTES`, `WAYS` | 256 KiB, 8 | size of this bank |
| `TT` | 4 | transactions in flight |

The tags are flip-flops: fine in simulation at 256 KiB, too large for the FPGA; before step 8 they move into
an sram (or the FPGA configuration takes a small L2).

## Testing

`tb/unit/test_l2_bank.py`, `make unit T=l2_bank`: XLEN 64 and 32, `TT` 1 and 4, memory stalls 0 and 0.3, two
`coh.Agent` BFMs that obey MSI. Directed: a miss fills from memory once, a dirty `PutM` is what the next reader
gets, `Recall`, `Downgrade`, an upgrade without data, `ReadOnce` records nothing, `WriteOnce` merges by strobe
(also over a dirty L1 copy), every AMO `.W`/`.D` with edge operands, an atomic sees the requester's own dirty
copy, LR/SC, inclusive victims (owner and sharers), cold start, two `GetM` in one cycle. Random: 5000
requests of two agents over 12 lines in 2 sets (evictions included), every grant and every load hit checked
against a reference; and four agents at once (several transactions, fills, write-backs and snoop data
overlapping: it found a fill written into the wrong entry, fixed).

**Random coherence tester** (plan 4.2, `tb/unit/test_coherence.py` on `tb/rtl/coh_tb.sv`, `make unit
T=coherence`): 2, 3 and 4 real L1Ds (4 sets × 2 ways), the crossbar and a 32-line bank, XLEN 64 and 32,
memory stalls 0 and 0.3. Random traffic of every agent on 4 hot lines in 2 L1 sets and 32 cold lines (the 36
lines force back-invalidations): loads, stores of 1/2/4/8 bytes, every AMO, LR/SC pairs. A shadow memory of
bytes takes every request in the cycle it takes effect in its L1D (a hit's lookup, or its grant: the L1D
holds the line then, so with SWMR that order is the coherence order of every byte); every response must
carry what its request saw; SC must not succeed without a reservation, nor fail with one held. SWMR (one
line in M in one L1D and nowhere else) is checked every cycle in `coh_tb.sv`, and the directory and inclusion
against the L1Ds at the end; a watchdog fails any request without an answer. Directed races:

| Race | Test |
|---|---|
| A `PutM` of line A crosses a `Recall` of A for another agent's store, both orders, delays 0–5 cycles; the snoop is answered from the write-back buffer and the late `PutM` is only acknowledged | `test_putm_snoop_race` (asserts that a snoop met the write-back buffer) |
| Two harts run an LR/SC lock while a third stores to the other half of the lock's line back to back | `test_false_sharing_lock` (the LR's hold in the L1D gives progress) |
| A reservation cleared by another agent's store; kept by the agent's own store (LR/SC in the L1D) | `test_reservation_cleared_by_other`, `test_reservation_kept_by_own_store` |

The default run is seeds 1–2 with 3000 requests per agent (about 4 minutes for the 12 builds); the long run
is `COH_SEEDS=1-20 COH_OPS=20000`. The tester found no RTL bug in step 4.1's protocol; it found the LR/SC
livelock under false sharing described above, and, after ADR 026, a hart spinning with LRs that kept the
line from the hart freeing the lock (fixed: only the first LR since the line came holds it).

Mutation check: `scripts/mutants/l2_bank.py`, 20 mutants, against `test_l2_bank.py` and `test_coherence.py`.
The coherence tester alone kills 18; the other two cannot change a correct result (a counter; `DATA_M`
instead of `GRANT_M` to a sharer, which carries the same clean data).
