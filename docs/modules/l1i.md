# L1 instruction cache (`rtl/cache/l1i.sv`)

The L1I of Sol ([ADR 022](../adr/022-cache-hierarchy-and-coherence.md)). **Not tracked by the directory**: a
miss reads the line with `ReadOnce` (the home first takes a dirty copy back from any L1D, so the newest stores
are seen), and `FENCE.I` invalidates every line. Between `FENCE.I` instructions stale code may be fetched, as
the specification allows; code changed by another hart needs that hart's `FENCE.I` (an IPI, as Linux does).
It has only the `REQ` and `GNT` channels.

![The L1I](../img/l1i.svg)

## Core side

The instruction port of `core_pipe`. Tags (one sram, a lane per way) and data (one sram per way) are read in
parallel: a hit answers in the next cycle and fetches follow every cycle. One miss in flight. The core's
`fence_i_o` pulse (a FENCE.I retiring in WB) clears every valid bit; a miss in flight at that moment delivers
its line to the waiting fetch but does not keep it. A fetch below `0x8000_0000` answers 0 (an illegal
instruction) until step 7 adds the uncached fetch path.

| Parameter | Default | Meaning |
|---|---|---|
| `AGENT_ID` | 0 | its id on the channels (hart h: 2h + 1) |
| `BYTES`, `WAYS` | 16 KiB, 4 | `BYTES / WAYS` ≤ 4 KiB (`$error` otherwise) |

## Testing

`tb/unit/test_l1i.py`, `make unit T=l1i`: XLEN 64 and 32, `X_SEED` 1 and 2: hit after miss, cold start,
`FENCE.I` invalidates all and new code is fetched, `FENCE.I` during a miss, an uncached fetch reads 0.
`tb/unit/test_core.py::test_fence_i_pulse`: one pulse per retired `FENCE.I`, none for a flushed one.
In the SoC: `test_soc_cached.py` stores an instruction, runs `FENCE.I` and executes it; `rv64ui-p-fence_i`
passes on `make riscv-tests CORE=soc`. Mutation check: `scripts/mutants/l1i.py`, 8 mutants, 7 caught and 1
equivalent (the invalid-way-first rule: every way becomes invalid at once, so the pseudo-LRU walk finds them).
