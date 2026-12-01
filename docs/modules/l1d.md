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
| AMO, LR or SC on a line in `M` | 2 (`M_LOOK`, then `M_AMOW` writes the result and answers) | the cycle after |
| SC without its reservation | 2, answers 1, sends nothing | the cycle after |
| miss, upgrade, far AMO | until the grant (and `PutAck` of a victim) | the cycle after |

A load hit to the buffered word takes the buffered bytes. The buffer is full only across back-to-back load hits
(`M_LOOK`): an uncached access next to a store hit reads no sram, so that store is written at once (before plan
6 an uncached load counted as a load here and left the word buffered in `M_IO`, where a snoop could read the line
without it; found by the coherence tester, `test_soc_cached.py::test_store_hit_then_uncached_load`); a miss or an atomic that needs the data of a set with a buffered word, and a store miss with a valid
victim, read the set again first (`M_REREAD`, one cycle).

A store to a line in `S` sends `GetM` (an upgrade). A miss chooses a victim (an invalid way, else the
pseudo-LRU way); the victim leaves through a one-line **write-back buffer** (`PutM` with its data or `PutS`),
and `GetS`/`GetM` follows right behind it. Addresses below `0x8000_0000` (`soc_pkg::cacheable`) go to the `io`
port, in order, as plain loads and stores.

## Atomics ([ADR 026](../adr/026-atomics-in-the-l1d.md))

| Request | Line in `M` | Line in `S` | Not here |
|---|---|---|---|
| AMO (`.W`, `.D`) | runs here: read, compute, write in `M_AMOW`, answer the old word | `PutS`, then `Atomic`: runs in the home (far) | `Atomic`: runs in the home, nothing allocated |
| LR | runs here: the word; reservation = the line; the first LR since the line came holds it `LR_HOLD` cycles | `GetM` (upgrade), then as in `M` | `GetM`, then as in `M` |
| SC with the reservation | runs here: stores, answers 0, ends the hold | `GetM`, then as in `M` | — (the reservation leaves with the line) |
| SC without it | answers 1 at once, sends nothing | | |

After the `GetM` of an LR or SC the set is read again (`M_REREAD`) and the lookup runs once more. The
reservation is lost with the line (`Inv`, `Recall`, eviction; a `Downgrade` keeps it) and at every SC.
During a hold a snoop to the reserved line waits and the core's requests go first, so the SC gets through
(forward progress of LR/SC loops even when another hart keeps storing next to the lock). A hold is never
extended, and LRs after the first (a spin on a taken lock) do not hold, so the hart that frees the lock gets
the line within `LR_HOLD` cycles. AMOs to a line not in `M` run in the home so that a contended word is not
moved between L1Ds by every AMO (a spinlock with `amoswap` on 4 harts: 122 578 cycles with every AMO here,
75 893 with this rule; `docs/results/soc-caches.json`).

## Snoops

Answered in every state, also while the L1D's own miss waits (rule 1 of the design):

| Snoop | Line in `S` | Line in `M` | Not here | In the write-back buffer |
|---|---|---|---|---|
| `Inv` | → `I`, `InvAck` | — | `InvAck` | `InvAck` |
| `Downgrade` | — | → `S`, `SnpData` (dirty) | `SnpAck` | `SnpData` if dirty (once), else `SnpAck` |
| `Recall` | → `I`, `SnpAck` | → `I`, `SnpData` (dirty) | `SnpAck` | as `Downgrade` |

A snoop reads the srams only in a cycle the core side does not use them and no grant arrives, and not while an
atomic writes (`M_AMOW`). A snoop to the reserved line waits during an LR's hold (above). A snoop to the
line of the L1D's own pending request (not a far AMO) waits for the grant (design rule 1): the home snoops an agent for a line
only after granting it, so that grant is already on its way (rule 4: the interconnect delivers it first). The
one exception is an `Inv` to a line still held in `S` while its upgrade waits: it is answered at once, because
the home may be serving another agent's `GetM` first and needs that `InvAck`.

An atomic (AMO, LR, SC) to a non-cacheable address is a plain access on the `io` port (an AMO writes its
operand, an SC "succeeds" if the device answers 0): `soc_flat` ran them through `amo_unit`. Atomics are for RAM;
with the PMA of step 7 they will raise an access fault.

## Leaving the directory

Plan 6 ([ADR 029](../adr/029-power-controller.md)): before its hart goes to RETENTION or OFF the L1D gives up every
line and leaves the directory, so that no snoop ever needs it while it sleeps.

| State | What happens |
|---|---|
| `M_IDLE` | `flush_req_i` (held by the power domain while the core sleeps in WFI) is taken before any core request; the core port closes; the reservation and an LR hold end |
| `M_FSCAN` | a set with no valid way: one cycle (the state bits are flip-flops), next set; otherwise its tags and data are read; after the last set: `M_FOFF` |
| `M_FREAD` | the set's first valid way leaves through the write-back buffer: `PutM` with its data (`M`) or `PutS` (`S`) |
| `M_FWAIT` | until the `PutAck`; snoops are answered meanwhile (a snoop to the line in the buffer from the buffer, as for an eviction); then `M_FSCAN` again on the same set |
| `M_FOFF` | `Offline` to every bank, one at a time (the line field names the bank), each acknowledged |
| `M_DOWN` | empty and out of the directory: `flush_done_o`; the core port stays closed |
| `M_FON` | on `online_req_i` (also taken in `M_IDLE`, after the reset of a power-off): `Online` to every bank; `online_done_o` with the last ack; then `M_IDLE` |

`flush_abort_i` (an interrupt came) is taken between lines: before `Offline` the walk stops and
`flush_aborted_o` is raised (the lines already given up stay gone); once `Offline` went out, the L1D sends
`Online` after it and then raises `flush_aborted_o`, so a denied power-down always leaves it in the directory.
With 16 KiB and 4 ways a full dirty L1D (256 lines) takes 1 606 cycles to leave, one with a few lines about 140
([ADR 029](../adr/029-power-controller.md)). In simulation it is an error if a grant arrives that the L1D does
not wait for, or if any line is valid in `M_DOWN`.

## Ports and parameters

Core side: `core_req_*`, `core_rsp_*` (the data port). Coherence: `req_*`, `snp_*`, `rsp_*`, `gnt_*`. Uncached:
`io_req_*`, `io_rsp_*`. Counters: `perf_o` (`soc_pkg::l1_perf_t`: accesses, hits, misses, writebacks, snoops).
Power (plan 6): `flush_req_i`, `flush_abort_i`, `flush_done_o`, `flush_aborted_o`, `online_req_i`,
`online_done_o`.

| Parameter | Default | Meaning |
|---|---|---|
| `AGENT_ID` | 0 | its id on the channels (hart h: 2h) |
| `BYTES`, `WAYS` | 16 KiB, 4 | `BYTES / WAYS` ≤ 4 KiB (`$error` otherwise): a future VIPT L1 with 4 KiB pages needs no redesign |
| `LR_HOLD` | 64 | cycles an LR holds its line against snoops (ADR 026) |
| `NBANKS` | 1 | the L2 banks: `Offline` and `Online` go to each |

## Testing

`tb/unit/test_l1d.py`, `make unit T=l1d`: XLEN 64 and 32, `X_SEED` 1 and 2, against `coh.HomeModel` (grants
after random delays) and an uncached port answering after 1–3 cycles. Cold start, hit after miss, a store hit
sends nothing, upgrade, every byte lane, set thrash (no dirty line lost), `Inv`/`Recall`/`Downgrade`, a snoop
during the own miss, a Recall that overtakes the own GrantM (it waits for it), a snoop to the line in the
write-back buffer, uncached order; the atomics of ADR 026 (an AMO on a line in M, a far AMO on a missing line
and on a line in S, LR/SC, an SC without the reservation, after a Recall and after an eviction, the hold until
the SC, the end of the hold, spinning LRs that must not starve a snoop); requests back to back as the core
sends them (`stream`): store and load hits one cycle each, the buffered word of the next victim, a Recall of a
buffered line, random loads and stores against a byte model. Several real L1Ds against the real home: the
random coherence tester `tb/unit/test_coherence.py` ([l2_bank](l2_bank.md#testing)). Mutation check:
`scripts/mutants/l1d.py`, 38 mutants against `test_l1d.py` and `test_coherence.py`, all caught (2026-11-30). A
mutant that let a snoop to a far AMO's line wait survived: that snoop can only meet the write-back buffer,
which is answered on its own path, so the term was removed from the RTL. Leaving the directory (plan 6): the
random coherence tester sends agents out and back at random (a quarter of the flushes aborted, early, late or
during the `Offline` messages), plus `test_agent_offline_then_write`, `test_flush_writes_back_every_dirty_line`,
`test_flush_with_snoops_in_flight`, `test_flush_abort_between_lines` and `test_offline_clears_reservation`. `test_snoop_to_a_far_amos_line_is_answered`
(plan 4.3) holds that case: an `Inv` ordered before the AMO's `PutS` is answered from the buffer while the
AMO waits.
