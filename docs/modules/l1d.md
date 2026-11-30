# L1 data cache (`rtl/cache/l1d.sv`)

The L1D of Sol ([ADR 022](../adr/022-cache-hierarchy-and-coherence.md), [design](../design/caches-power.md)):
blocking (one miss in flight), write-back, write-allocate, MSI, physically indexed and tagged, tree
pseudo-LRU. An agent of the home node (`l2_bank`) on all four channels.

![L1D](../img/l1d.svg)

## Core side

The data port of `core_pipe`, unchanged ([spec](../spec.md#ports)). The tags (one sram with a lane per way) are
read in the cycle a request is taken; the data (one sram per way) too, in parallel, for a load or an atomic. A
store hit writes its word in the cycle it answers, or, if that cycle takes a load, keeps it in a one-word
**store buffer** until the first cycle without a load ([ADR 025](../adr/025-l1d-store-buffer.md)):

| Access | Cycles to the response | Next request |
|---|---|---|
| load hit | 1 | in the same cycle as the response (loads can follow every cycle) |
| store hit (line in `M`) | 1 | in the same cycle as the response |
| miss, upgrade, atomic | until the grant (and `PutAck` of a victim) | the cycle after |

A load hit to the buffered word takes the buffered bytes. The buffer is full only across back-to-back load hits
(`M_LOOK`); a miss or an atomic that needs the data of a set with a buffered word, and a store miss with a valid
victim, read the set again first (`M_REREAD`, one cycle).

A store to a line in `S` sends `GetM` (an upgrade). A miss chooses a victim (an invalid way, else the
pseudo-LRU way); the victim leaves through a one-line **write-back buffer** (`PutM` with its data or `PutS`),
and `GetS`/`GetM` follows right behind it. An atomic or LR/SC to a cacheable line gives the line up first if
it is here (`PutM`/`PutS`, waits for `PutAck`), then sends `Atomic`: atomics run in the home. Addresses below
`0x8000_0000` (`soc_pkg::cacheable`) go to the `io` port, in order, as plain loads and stores.

## Snoops

Answered in every state, also while the L1D's own miss waits (rule 1 of the design):

| Snoop | Line in `S` | Line in `M` | Not here | In the write-back buffer |
|---|---|---|---|---|
| `Inv` | → `I`, `InvAck` | — | `InvAck` | `InvAck` |
| `Downgrade` | — | → `S`, `SnpData` (dirty) | `SnpAck` | `SnpData` if dirty (once), else `SnpAck` |
| `Recall` | → `I`, `SnpAck` | → `I`, `SnpData` (dirty) | `SnpAck` | as `Downgrade` |

A snoop reads the srams only in a cycle the core side does not use them and no grant arrives. A snoop to the
line of the L1D's own pending request waits for the grant (design rule 1): the home snoops an agent for a line
only after granting it, so that grant is already on its way (rule 4: the interconnect delivers it first). The
one exception is an `Inv` to a line still held in `S` while its upgrade waits: it is answered at once, because
the home may be serving another agent's `GetM` first and needs that `InvAck`.

An atomic (AMO, LR, SC) to a non-cacheable address is a plain access on the `io` port (an AMO writes its
operand, an SC "succeeds" if the device answers 0): `soc_flat` ran them through `amo_unit`. Atomics are for RAM;
with the PMA of step 7 they will raise an access fault.

## Ports and parameters

Core side: `core_req_*`, `core_rsp_*` (the data port). Coherence: `req_*`, `snp_*`, `rsp_*`, `gnt_*`. Uncached:
`io_req_*`, `io_rsp_*`. Counters: `perf_o` (`soc_pkg::l1_perf_t`: accesses, hits, misses, writebacks, snoops).

| Parameter | Default | Meaning |
|---|---|---|
| `AGENT_ID` | 0 | its id on the channels (hart h: 2h) |
| `BYTES`, `WAYS` | 16 KiB, 4 | `BYTES / WAYS` ≤ 4 KiB (`$error` otherwise): a future VIPT L1 with 4 KiB pages needs no redesign |

## Testing

`tb/unit/test_l1d.py`, `make unit T=l1d`: XLEN 64 and 32, `X_SEED` 1 and 2, against `coh.HomeModel` (grants
after random delays) and an uncached port answering after 1–3 cycles. Cold start, hit after miss, a store hit
sends nothing, upgrade, every byte lane, set thrash (no dirty line lost), `Inv`/`Recall`/`Downgrade`, a snoop
during the own miss, a Recall that overtakes the own GrantM (it waits for it), a snoop to the line in the
write-back buffer, an AMO after the own store, LR/SC, uncached order; requests back to back as the core sends
them (`stream`): store and load hits one cycle each, the buffered word of the next victim, a Recall of a
buffered line, random loads and stores against a byte model. Mutation check: `scripts/mutants/l1d.py`, 24
mutants, all caught.
