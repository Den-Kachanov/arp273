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
| `Offline` / `Online` | — | the agent's reservation is dropped and the agent marked offline / marked online again; `OFFLINE_ACK` / `ONLINE_ACK` |

Reservations (LR/SC): one per agent, a whole line. A `GetM`, `WriteOnce`, successful SC or atomic to the line
clears the other agents' reservations; the agent's own accesses never clear its own (as in Spike), its SC and
its `Offline` do. An SC succeeds only if the reservation is still held in the cycle the SC takes effect (an
I/O agent has several requests in flight and may move its reservation by an LR to another line between the
SC's directory step and its execution); if the SC's snoops were already sent, the copies they took are gone
from the directory either way.

**One reservation per agent across the banks.** Each bank keeps the reservations of the lines it owns. When a
bank sets an agent's reservation (LR) or ends it (SC, `Offline`), it raises that agent's bit of `resv_drop_o`
for one cycle (registered); `soc_top` ORs the other banks' bits into `resv_kill_i`, and a bank drops the
reservation of every agent whose kill bit is set, and fails an SC of that agent in that cycle. So an LR to a
line of bank 1 ends the reservation an earlier LR made in bank 0, as with one bank. Two banks acting for one
agent in the same cycle act at once (an SC in bank 0 and an LR in bank 1 of the same cycle: the SC sees the
old reservation).

**Offline agents** (plan 6): an L1D sends `Offline` only after it has given up every line (`PutM`/`PutS`, each
acknowledged), so it is in no sharer vector and owns nothing. In simulation it is an error if an offline agent is
snooped, sends anything but `Online`, or still appears in the directory when its `Offline` is acknowledged.

**Responses**: the bank always takes a response (`rsp_ready_o` = 1) and matches it to the transaction that waits
for that agent on that line. In simulation a response that matches none is an error, so a protocol bug at an
agent cannot be dropped without a trace.

**Idle** (plan 6): `idle_o` is set when no transaction is in flight and no grant waits. Everything else the bank
can have in progress (a snoop to send, a memory request or answer, a fill, the controller's second cycle, a
reservation drop) belongs to a valid transaction or comes with a grant; a simulation check holds this. An edge
without a request, a response, a memory answer or a reservation kill then changes no register, so `soc_top`
stops the bank's clock (`GATE_L2`). The mutants of the four terms `idle_o` once had survived, which showed them
redundant; `test_io_port.py::test_lr_sc_after_an_idle_bank` checks that a reservation drop never outlives the
clock.

**Who sends atomics.** Since [ADR 026](../adr/026-atomics-in-the-l1d.md) an L1D runs LR/SC and the AMOs on
lines it holds in `M` itself; it sends `Atomic` only for an AMO to a line it does not hold in `M` (a far atomic,
cheaper than moving a contended line), never LR or SC. The home's LR/SC and reservations serve agents without
a cache (GPU, DMA). LR/SC in the home has no forward progress under false sharing: a hart storing next to the
reserved word clears the reservation with every upgrade `GetM` (measured 30.11.2026 before ADR 026: two harts
made no acquisition in 8000 LR/SC tries); the L1D's hold after LR is what fixes it for the cores.

## Way masks and requests without allocation

`way_mask_i` (from the [L2 control block](l2_ctrl.md)) gives each agent the ways its misses may allocate in;
a victim is chosen only among them (an invalid way first, then the pseudo-LRU way, then any way without a
transaction). A `GetS` or `GetM` of an agent with a zero mask may use every way (the control block refuses a
zero mask for a cache anyway).

A `ReadOnce`, `WriteOnce` or `Atomic` that misses with `alloc = 0`, or from an agent with a zero mask, allocates
nothing. No line of the L2 holds it, so by inclusion no L1 does, and no snoop is needed. The entry reads the
line from memory (`FILL`), answers from it, merges a write into it (`WriteOnce` by strobe, an AMO's result, a
successful SC) and writes it back (`NAW`); a whole-line `WriteOnce` is written without the read. An LR sets
the reservation as usual; an SC without it fails without touching memory. The answer goes before the write;
the entry keeps the line busy until memory has acknowledged it, so a `WriteAck` still means the write is
visible to every later request. A miss with `alloc = 0` counts as a miss; the memory read and write are counted
as usual. A hit is served from the L2 whatever the hint.

![An I/O request in its bank](../img/io-request.svg)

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
| `way_mask_i` | in | agent a's ways in `[a*WAYS +: WAYS]` |
| `resv_drop_o`, `resv_kill_i` | out/in | one reservation per agent across the banks (above) |
| `perf_o` | out | `soc_pkg::l2_perf_t`: hits, misses, upgrades, recalls, invs, back_invs, atomics, mem_reads, mem_writes |
| `idle_o` | out | nothing in flight or to send (the clock may stop) |

| Parameter | Default | Meaning |
|---|---|---|
| `BANK_ID`, `NBANKS` | 0, 1 | which lines (line % `NBANKS`); in `soc_top` each bank is `L2_BYTES / NBANKS` |
| `NAGENTS` | 2 | width of the sharer vector |
| `BYTES`, `WAYS` | 256 KiB, 8 | size of this bank |
| `TT` | 4 | transactions in flight |

The tags are flip-flops: fine in simulation at 256 KiB, too large for the FPGA; before step 8 they move into
an sram (or the FPGA configuration takes a small L2).

## Testing

`tb/unit/test_l2_bank.py`, `make unit T=l2_bank`: XLEN 64 and 32, `TT` 1 and 4, memory stalls 0 and 0.3, two
`coh.Agent` BFMs that obey MSI. Directed: way masks (an agent limited to way 0 replaces only way 0; another agent's lines stay), requests
without allocation (`ReadOnce`, partial and whole-line `WriteOnce`, AMO, LR/SC: served from memory, nothing
allocated, a later `GetS` sees every write, a hit with `alloc = 0` still served from the L2), a miss fills from memory once, a dirty `PutM` is what the next reader
gets, `Recall`, `Downgrade`, an upgrade without data, `ReadOnce` records nothing, `WriteOnce` merges by strobe
(also over a dirty L1 copy), every AMO `.W`/`.D` with edge operands, an atomic sees the requester's own dirty
copy, LR/SC, inclusive victims (owner and sharers), cold start, two `GetM` in one cycle. Random: 5000
requests of two agents over 12 lines in 2 sets (evictions included), every grant and every load hit checked
against a reference; and four agents at once (several transactions, fills, write-backs and snoop data
overlapping: it found a fill written into the wrong entry, fixed).

**Random coherence tester** (plans 4.2 and 4.3, `tb/unit/test_coherence.py` on `tb/rtl/coh_tb.sv`, `make unit
T=coherence`): 2, 3 and 4 real L1Ds (4 sets × 2 ways), the crossbar and 32 L2 lines in 1, 2 or 4 banks (their
memory ports merged by `line_arb`), 0, 1 or 2 I/O-coherent agents (`tb/unit/io_agent.py`), XLEN 64 and 32,
memory stalls 0 and 0.3 (20 configurations). Random traffic of every agent on 4 hot lines in 2 L1 sets and 32 cold lines (the 36
lines force back-invalidations): loads, stores of 1/2/4/8 bytes, every AMO, LR/SC pairs. A shadow memory of
bytes takes every request in the cycle it takes effect in its L1D (a hit's lookup, or its grant: the L1D
holds the line then, so with SWMR that order is the coherence order of every byte); every response must
carry what its request saw; SC must not succeed without a reservation, nor fail with one held. An I/O agent's
`ReadOnce` (the whole line), `WriteOnce` (random strobes, now and then a whole line), AMO and LR/SC, with the
`alloc` hint at random and up to 4 requests in flight, take effect in the cycle the home executes them (`hx_*`
of `coh_tb.sv`), and so do the L1Ds' far atomics. SWMR (one
line in M in one L1D and nowhere else) is checked every cycle in `coh_tb.sv`, and the directory and inclusion
against the L1Ds at the end; a watchdog fails any request without an answer. Directed races:

| Race | Test |
|---|---|
| A `PutM` of line A crosses a `Recall` of A for another agent's store, both orders, delays 0–5 cycles; the snoop is answered from the write-back buffer and the late `PutM` is only acknowledged | `test_putm_snoop_race` (asserts that a snoop met the write-back buffer) |
| Two harts run an LR/SC lock while a third stores to the other half of the lock's line back to back | `test_false_sharing_lock` (the LR's hold in the L1D gives progress) |
| A reservation cleared by another agent's store; kept by the agent's own store (LR/SC in the L1D) | `test_reservation_cleared_by_other`, `test_reservation_kept_by_own_store` |
| An I/O `WriteOnce` over a line an L1D holds dirty: the bytes outside the strobes survive (with and without allocation) | `test_io_port.py::test_write_once_merges_with_dirty_owner` |
| An I/O `ReadOnce` racing an L1D's upgrade, delays −6..6: the store's bytes all old or all new, both seen | `test_read_once_during_upgrade` |
| L1Ds and I/O agents add to one counter (AMOs, with and without allocation): the exact sum | `test_io_atomic_contended_with_cpus` |
| An I/O agent's LR A, then SC A and LR B in flight; LR B (in the L2) takes effect first: SC A fails, with one bank and with A and B in two banks | `test_sc_after_lr_elsewhere_fails` |
| An I/O agent streams 64 lines without allocation: the L1Ds' lines stay in the L2 | `test_no_allocate_keeps_the_l2` |

The default run is seeds 1–2 with 3000 requests per agent (about 13 minutes for the 20 builds); the long run
is `COH_SEEDS=1-20 COH_OPS=20000`. For a failure, `COH_TRACE_LINE=<line>` logs every message of one line and
the checker reports the last writes of the bytes that differ. The tester found no RTL bug in step 4.1's
protocol; it found the LR/SC livelock under false sharing described above, after ADR 026 a hart spinning with
LRs that kept the line from the hart freeing the lock (fixed: only the first LR since the line came holds it),
and with banks and I/O agents three bugs ([ADR 027](../adr/027-l2-banks-way-masks-io-port.md)): reservations
per bank, an SC deciding success too early, and a stale sharer after a failed SC.

Mutation check: `scripts/mutants/l2_bank.py`, 31 mutants, against `test_l2_bank.py`, `test_io_port.py` and
`test_coherence.py`, all caught (2026-12-01). In step 4.2 the coherence tester alone killed 18 of the first 20;
the other two cannot change a correct result (a counter; `DATA_M` instead of `GRANT_M` to a sharer, which
carries the same clean data). The memory taken in a fixed order is caught by the latency bound of
`test_io_port.py::test_throughput`.

**Throughput** (`scripts/io_throughput.py`, [ADR 027](../adr/027-l2-banks-way-masks-io-port.md)): a bank serves
one I/O request per 3–4 cycles (0.25 lines per cycle for `ReadOnce` hits, 0.20 from memory with one request in
flight), two banks twice that; the bank's memory goes round robin to its transactions (worst latency 23 cycles,
it was 1264 with a fixed order).
