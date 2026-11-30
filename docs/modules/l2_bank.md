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
overlapping: it found a fill written into the wrong entry, fixed). Mutation check: `scripts/mutants/l2_bank.py`,
18 mutants, all caught.
