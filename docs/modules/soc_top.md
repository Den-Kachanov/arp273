# SoC tops: `soc_top` (with caches) and `soc_flat` (without)

Plan of the whole SoC: [ADR 019](../adr/019-soc-architecture.md). Caches and coherence:
[ADR 022](../adr/022-cache-hierarchy-and-coherence.md), [design](../design/caches-power.md).

## `soc_top` (`rtl/soc/soc_top.sv`): with caches

```
 core h ── l1i (agent 2h+1, REQ/GNT) ──┐
 core h ── l1d (agent 2h)  ────────────┼── xbar ── l2_bank (home) ── mem_l_* (64-byte lines)
                └─ io (below 0x8000_0000) ── rr_arbiter ─┬─ 0x0200_xxxx: clint ── msip, mtip
                                                          └─ otherwise:   io_* (UART, devices)
```

| Port | Direction | Description |
|---|---|---|
| `clk_i`, `rst_ni`, `tick_i` | input | Clock, reset, `mtime` increment |
| `mem_l_req_*`, `mem_l_rsp_*` | | The L2 bank's line port: one 64-byte line per request; a write answers with an empty response |
| `io_req_*`, `io_rsp_*` | | Plain loads and stores of the uncached addresses (the core protocol), in order |
| `irq_meip_i` | input | External interrupt of every hart |
| `trap_o`, `commit_*`, `perf_cycles_o`, `perf_instret_o` | output | As in `soc_flat`: hart h in bits `[h*W +: W]` |
| `perf_l1i_o`, `perf_l1d_o`, `perf_l2_o` | output | The cache counters (`soc_pkg::l1_perf_t` per hart, `l2_perf_t`) |

| Parameter | Default | Meaning |
|---|---|---|
| `NHARTS`, `RESET_PC`, `DEBUG`, `MUL_BITS`, `BP` | 1, `0x8000_0000`, 1, 4, 0 | As in `soc_flat` |
| `L1I_BYTES`, `L1D_BYTES`, `L1_WAYS` | 16 KiB, 16 KiB, 4 | The L1s of every hart (`docs/results/cachesim.json`) |
| `L2_BYTES`, `L2_WAYS` | 256 KiB, 8 | The one L2 bank (step 4.3 adds banks) |

Harness: `tb/soc/main.cpp` (line memory with `MEM_STALL`, `MEM_LAT`; UART on the uncached port; prints the
cache counters). `make ... CORE=soc` runs it with one hart (`sim`, `compare`, `regress`, `fuzz`,
`riscv-tests`, `coremark`, `bench`); `make smp SOC=cached` with `NHARTS` harts. A run ends on a committed
store to `tohost` (the commit trace): the line may stay in the L1D.

**Measured** (2026-11-29, `docs/results/soc-caches.json`, one Sol 2 hart): CoreMark/MHz 1.950 with the
caches and a memory answering in the next cycle, against 1.961 for the core on a one-cycle BRAM; with 20 extra
memory cycles per response 1.949 with the caches against 0.130 for `soc_flat`. The other eight riscv-tests
benchmarks: 0.0–6.1 % more cycles than the core on BRAM, `rt-towers` 27 % more (store hits took two
cycles); 15–19 times fewer cycles than `soc_flat` at 20 memory cycles. With the store buffer of the L1D
([ADR 025](../adr/025-l1d-store-buffer.md), 2026-11-30, `docs/results/l1d-store-buffer.json`): CoreMark/MHz
1.960, `rt-towers` 0.5 % above the core on BRAM, 29 benchmarks −1.85 % cycles (geometric mean).

Testing: `tb/unit/test_soc_cached.py` (small caches: stores, loads, an AMO, FENCE.I over self-modified code,
the CLINT, 40 lines through both levels, the counters, `tohost` staying in the L1D); mutation check
`scripts/mutants/soc_top.py`, 5 mutants, all caught. The units: [l1i](l1i.md), [l1d](l1d.md),
[xbar](xbar.md), [l2_bank](l2_bank.md).

## `soc_flat` (`rtl/soc/soc_flat.sv`): without caches

The SoC of stage 2, step 3 ([ADR 021](../adr/021-soc-without-caches.md)): `NHARTS` Sol cores on one memory,
without caches. It stays as the reference for the same programs (`make smp SOC=flat`, `make socview`;
harness `tb/soc/flat.cpp`).

```
 core 0 ─┐ fetch                         ┌─ mem_i_* (instruction memory)
 core 1 ─┴─ rr_arbiter ──────────────────┘
 core 0 ─┐ data            ┌─ 0x0200_xxxx ─ clint ─── msip, mtip of every hart
 core 1 ─┴─ rr_arbiter ────┤
                           └─ otherwise ── amo_unit ─ mem_d_* (RAM, UART, tohost)
```

### Ports

| Port | Direction | Width | Description |
|---|---|---|---|
| `clk_i`, `rst_ni`, `tick_i` | input | 1 | Clock, reset, `mtime` increment |
| `mem_i_req_*`, `mem_i_rsp_*` | | | The shared instruction port (the core protocol, 32-bit responses) |
| `mem_d_req_*`, `mem_d_rsp_*` | | | The shared data port: plain loads and stores (no `amo`) |
| `irq_meip_i` | input | `NHARTS` | External interrupt of each hart (no PLIC yet) |
| `trap_o`, `commit_*`, `perf_cycles_o`, `perf_instret_o` | output | per hart | The outputs of the cores side by side: hart h in bits `[h*W +: W]` |

| Parameter | Default | Meaning |
|---|---|---|
| `NHARTS` | 2 | Cores; `HART_ID` = 0 … `NHARTS` − 1 |
| `RESET_PC`, `DEBUG`, `MUL_BITS`, `BP` | as `core_pipe` | Passed to every core |

## `rr_arbiter`

N masters share one port. One request is in flight at a time; a new one is granted in the cycle the
previous response arrives. The response goes to the master that sent the request, and `req_id_o` names it
downstream. Round-robin: after a grant, the next master has the highest priority, so a master that keeps
requesting waits at most N − 1 grants. Parameters: `N`, `W` (request bits), `RW` (response bits).

## `amo_unit`

Executes the A extension in front of memory. The memory below sees only loads and stores.

| Request | What happens | Response |
|---|---|---|
| load, store | passed through | memory's |
| LR | a load; the hart's reservation = its byte address | the word |
| SC, reservation matches | a store; the hart's reservation is cleared | 0 in the lane |
| SC, no match | nothing goes to memory; the hart's reservation is cleared | 1 in the lane |
| AMO | a read, then the write of the result (indivisible: the arbiter grants nothing else meanwhile) | the old word |

A store, a successful SC or an AMO clears the reservations of the other harts on the same aligned word.
A hart's own store leaves its reservation (as Spike does). `.W` operations work on a 4-byte lane (the
strobes say which), `.D` on the whole word. Parameter: `NHARTS`.

## Watching it run

`make socview PROG=counter` (any program of `sw/smp`) writes `build/pipeview/counter-soc.html`, the viewer
of `make pipeview` for the SoC. Above the pipelines of all harts it shows the shared parts cycle by cycle:
which harts ask for the fetch and data ports and which one is granted, whose request is in flight, whether
a data request goes to the CLINT or the atomics unit, the atomics unit's state and the harts' reservations,
`mtime`, `mtimecmp` and the interrupt lines, and the requests to the memory outside. Area and placement
of the blocks: [diagrams.md](../diagrams.md#soc-floorplan-estimate).

## Testing

- `tb/unit/test_rr_arbiter.py`: three masters with random traffic on a stalling, late-answering port.
  It checks one request in flight, payload and id, the routing of responses, at most N − 1 grants passing
  over a waiting master, a grant in the response cycle, and the exact rotation 0, 1, 2 under full load.
- `tb/unit/test_amo_unit.py`: 3000 random requests from three harts to four words against a reference
  model. It checks every response, the final memory, one memory access in flight, a failed SC not reaching
  memory, and an AMO as exactly a read then a write.
- `tb/unit/test_soc.py`: two harts on the RTL with a BRAM and two stalling memories:
  - `mhartid`;
  - a shared AMO counter;
  - an LR reservation broken by the other hart's store;
  - wake-up from WFI by `msip` and by the hart's own `mtimecmp`.
- `make smp`: `sw/smp/*.c` on the SoC (`tb/soc/main.cpp`) and on `spike -p2`:
  - `counter.c`: AMO, compare-and-swap, spinlock;
  - `ipi.c`: software and timer interrupts between harts;
  - `race_free.c`: compared with Spike for each hart.
- Mutation check (2026-11-27): `rr_arbiter` 10 mutants, 9 caught, 1 equivalent (a response with nothing in
  flight, which the protocol excludes); `amo_unit` 21, all caught; `soc_flat` 7, all caught.
