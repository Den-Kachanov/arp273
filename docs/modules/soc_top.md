# SoC tops: `soc_top` (with caches) and `soc_flat` (without)

Plan of the whole SoC: [ADR 019](../adr/019-soc-architecture.md). Caches and coherence:
[ADR 022](../adr/022-cache-hierarchy-and-coherence.md), [design](../design/caches-power.md).

## `soc_top` (`rtl/soc/soc_top.sv`): with caches

```
 core h ── l1i (agent 2h+1, REQ/GNT) ──┐            ┌─ l2_bank 0 ─┐
 core h ── l1d (agent 2h)  ────────────┼── xbar ────┤     ...     ├── line_arb ── mem_l_* (64-byte lines)
 dma d  (agent 2 NHARTS + d, REQ/GNT) ─┘            └─ l2_bank B ─┘
                └─ io (below 0x8000_0000) ── rr_arbiter ─┬─ 0x0200_xxxx: clint ── msip, mtip
                                                          ├─ 0x0300_0xxx: pmu ── power domains (a hart each)
                                                          ├─ 0x0300_1xxx: l2_ctrl ── way masks, counters
                                                          └─ otherwise:   io_* (UART, devices)
```

![soc_top memory system](../img/l2-banks-io.svg)

Line `l` lives in bank `l % NBANKS` (its home); each bank holds `L2_BYTES / NBANKS`. The banks' memory ports
are merged by [`line_arb`](xbar.md#line-arbiter-rtlcacheline_arbsv) until step 7 gives each bank an AXI port.
An agent has one LR/SC reservation across all banks ([l2_bank](l2_bank.md#requests)). The
[L2 control block](l2_ctrl.md) holds the way mask of every agent and shows every bank's counters.

**Clocks** ([ADR 028](../adr/028-clock-gating.md)): each hart's core runs on its own gated clock
(`rtl/common/clk_gate.sv`). It stops from the cycle after the core reports `sleep_o` (a `WFI` waits in WB with
nothing in flight) and opens again, in the same cycle, when an interrupt line enabled in the core's `mie`
(`wake_en_o`) rises, or on reset: the core's own `mip` cannot see a line without a clock. The interrupt lines
must be synchronous to `clk_i` (an asynchronous source needs a synchronizer before `irq_meip_i`), because they
open the gate combinationally. The L1I and L1D run on the domain's L1 clock, which the power controller stops
only in RETENTION and OFF (after the L1D has left the directory), so a hart asleep in `WFI` still answers snoops. `mcycle` counts the core's clock (it stands still while the
core sleeps); `mtime` does not stop. `GATE_WFI = 0` keeps every core on `clk_i`. The finer gates (one per group of
flip-flops with a common enable) are not in the RTL: the ASIC and energy flows insert them from the enables.
An idle L2 bank's clock stops too (`GATE_L2`, plan 6): a bank with nothing in flight and nothing to send
(`l2_bank.idle_o`) changes no register on an edge without input, so its gate closes then and opens in the same
cycle on a request, a snoop response, a memory answer or another bank's reservation kill.

## Power domains

Plan 6 ([ADR 029](../adr/029-power-controller.md), [pmu](pmu.md)): each hart (core, L1I, L1D) is a domain of the
power controller. Its L1 clock and its core clock come from two `clk_gate` cells: the L1 clock runs except in
RETENTION and OFF; the core clock is the WFI gate above AND the pmu's `core_en`. The domain's reset and its
core's reset come from the pmu too (OFF: the domain is reset while it wakes, the core until its L1D is back
online). The domain answers the pmu's request: its L1D flushes every line and leaves the directory while the core
sleeps in WFI ([l1d](l1d.md#leaving-the-directory)); it accepts when that is done, and denies when an interrupt
enabled in the core's `mie` comes first (the core then leaves WFI). On accept the L1I is invalidated.

Every output of a domain toward the always-on logic (requests, responses, ready signals, the uncached port, the
trace, the counters, its answers to the pmu) passes a `dom_out`: [`poison`](../../rtl/common/poison.sv) (in
simulation, a new random value every cycle while the domain is isolated) and then an
[`iso`](../../rtl/common/iso.sv) cell clamping it to 0. One `dom_out` per signal or bus, so that the simulator
sees each on its own. In simulation it is an error if a grant, a snoop or an uncached response reaches an
isolated hart. `TEST_ISO_BYPASS` (tests only) leaves the last hart's outputs without isolation: the poison then
makes the run fail. `START_OFF` (a bit per hart) leaves harts in OFF after the reset until `hart_start`.

**I/O-coherent ports** (`NDMA`, for the GPU and DMA engines): `REQ` and `GNT` only, `soc_pkg::req_t` /
`gnt_t` flattened (port `d` in `[d*REQ_W +: REQ_W]`). An I/O agent holds no line, so it gets no snoop and sends
no response; it may send `ReadOnce`, `WriteOnce` (any strobes) and `Atomic` (every AMO, LR, SC), with up to 8
requests in flight (one `txn` each), and set `alloc` to 0 for data it will not reuse (or get a zero way mask).
The `src` of a request is set by `soc_top` to the port's agent id. Ordering rule for the GPU: a `WriteAck` means
the write is visible to every later request of every agent; requests in flight to different lines may finish in
any order.

| Port | Direction | Description |
|---|---|---|
| `clk_i`, `rst_ni`, `tick_i` | input | Clock, reset, `mtime` increment |
| `mem_l_req_*`, `mem_l_rsp_*` | | The L2 bank's line port: one 64-byte line per request; a write answers with an empty response |
| `io_req_*`, `io_rsp_*` | | Plain loads and stores of the uncached addresses (the core protocol), in order |
| `dma_req_*`, `dma_gnt_*` | | The I/O-coherent ports (`NDMA`; one unused port when 0) |
| `irq_meip_i` | input | External interrupt of every hart |
| `trap_o`, `commit_*`, `perf_cycles_o`, `perf_instret_o` | output | As in `soc_flat`: hart h in bits `[h*W +: W]` |
| `perf_l1i_o`, `perf_l1d_o`, `perf_l2_o` | output | The cache counters (`soc_pkg::l1_perf_t` per hart; `l2_perf_t`, the sum over the banks) |

| Parameter | Default | Meaning |
|---|---|---|
| `NHARTS`, `RESET_PC`, `DEBUG`, `MUL_BITS`, `BP` | 1, `0x8000_0000`, 1, 4, 0 | As in `soc_flat` |
| `L1I_BYTES`, `L1D_BYTES`, `L1_WAYS` | 16 KiB, 16 KiB, 4 | The L1s of every hart (`docs/results/cachesim.json`) |
| `L2_BYTES`, `L2_WAYS` | 256 KiB, 8 | The L2: all banks together, ways of a bank |
| `NBANKS` | 1 | L2 banks, a power of two (`make ... NBANKS=2`) |
| `NDMA` | 0 | I/O-coherent ports |
| `GATE_WFI` | 1 | stop a core's clock while it sleeps in `WFI` |
| `GATE_L2` | 1 | stop an idle L2 bank's clock (plan 6) |
| `START_OFF` | 0 | bit h: hart h leaves the reset in OFF (plan 6) |
| `TEST_ISO_BYPASS` | 0 | tests only: the last hart's outputs without isolation |

Harness: `tb/soc/main.cpp` (line memory with `MEM_STALL`, `MEM_LAT`; UART on the uncached port; prints the
cache counters). `make ... CORE=soc` runs it with one hart (`sim`, `compare`, `regress`, `fuzz`,
`riscv-tests`, `coremark`, `bench`); `make smp` and `make litmus` with `NHARTS` harts (2 or 4; `SOC=flat`
runs the same programs on `soc_flat`). A run ends on a committed store to `tohost` (the commit trace): the
line may stay in the L1D. Atomics and LR/SC of the harts run in their L1Ds, an AMO to a line not held in M in
the home ([ADR 026](../adr/026-atomics-in-the-l1d.md)); `amo_unit` is used only by `soc_flat`.

**Measured** (2026-11-29, `docs/results/soc-caches.json`, one Sol 2 hart): CoreMark/MHz 1.950 with the
caches and a memory answering in the next cycle, against 1.961 for the core on a one-cycle BRAM; with 20 extra
memory cycles per response 1.949 with the caches against 0.130 for `soc_flat`. The other eight riscv-tests
benchmarks: 0.0–6.1 % more cycles than the core on BRAM, `rt-towers` 27 % more (store hits took two
cycles); 15–19 times fewer cycles than `soc_flat` at 20 memory cycles. With the store buffer of the L1D
([ADR 025](../adr/025-l1d-store-buffer.md), 2026-11-30, `docs/results/l1d-store-buffer.json`): CoreMark/MHz
1.960, `rt-towers` 0.5 % above the core on BRAM, 29 benchmarks −1.85 % cycles (geometric mean). Several
harts (2026-11-30, key `smp` of the same file, atomics as of [ADR 026](../adr/026-atomics-in-the-l1d.md)):
with a memory answering in the next cycle, 4 harts contending with LR/SC need 600 191 cycles against 720 227
for `soc_flat`; a spinlock with `amoswap` and shared AMO counters (`counter.c`) still costs about twice the
cycles of `soc_flat` (the contended line moves between the L1Ds); with 20 memory cycles per response the
cached SoC needs 8.5–25 times fewer cycles. Two L2 banks (2026-12-01, key `banks`, [ADR 027](../adr/027-l2-banks-way-masks-io-port.md))
change these programs by less than 0.4 % (they contend on a few lines, not on a bank); CoreMark/MHz stays
1.960. The I/O port: 0.25 lines per cycle per bank for `ReadOnce` hits, twice that with two banks (key
`io_port`).

Testing:
- `tb/unit/test_soc_cached.py`, small caches (L1 1 KiB, L2 2 KiB), one hart: stores, loads, an AMO, FENCE.I
  over self-modified code, the CLINT, 40 lines through both levels, the counters, `tohost` staying in the
  L1D. Two harts: the cases of `test_soc.py` (shared AMO counter, a reservation lost to the other hart's
  store, wake-up from WFI by `msip` and `mtimecmp`) through the caches, and a snoop to a hart sleeping in
  WFI: hart 1 holds a line in M and waits in WFI, hart 0 reads the line and gets hart 1's data while hart 1
  is still asleep (its L1D answers the `Downgrade` without the core).
- `tb/unit/test_coherence.py`: the random coherence tester on 2, 3 and 4 L1Ds and 0, 1 or 2 I/O agents with
  the crossbar and 1, 2 or 4 L2 banks; `tb/unit/test_io_port.py`: races of I/O agents with the L1Ds
  ([l2_bank](l2_bank.md#testing)).
- In `test_soc_cached.py` (built with one I/O port): a program reads and sets the [L2 control
  block](l2_ctrl.md); a hart and the I/O port pass data both ways (a `WriteOnce` reaches a hart spinning on the
  line in its L1D, the hart's store reaches a `ReadOnce`, an AMO of the port is seen by the hart).
- `make regress CORE=soc NBANKS=2`, `make coremark CORE=soc NBANKS=2`.
- The gated core clock: `test_wfi_gated_wakes_on_mtip` and `_on_meip` (one hart sleeps in `WFI`, wakes on its
  line; its `mcycle` stood still); the wake-up by `msip` and the snoop to a sleeping hart (two harts) check the
  same. All fail with `GATE_WFI = 0`.
- `make smp` (2 and 4 harts), `make litmus` (below).
- Power domains: `tb/unit/test_pmu_soc.py` (two harts, XLEN 64 and 32): RETENTION keeps the core's registers
  and continues after the WFI, while asleep neither clock of the domain moves and its L1I is empty; OFF resets
  the hart (its L1 counters start from 0) and it resumes at `resume_addr`; an interrupt 0–40 cycles into the
  flush or while the `Offline` messages go out makes the domain deny with its data intact; the last-hart rule;
  `hart_start` of a hart left in OFF by `START_OFF`; and the poison makes a build without one domain's
  isolation fail. Hart 0 reads the lines a sleeping hart had dirty (the banks fail the run on a snoop to an
  offline agent). `make pm NHARTS=2|4 [PARAMS=START_OFF=...]` runs `sw/pm` (`hsm.c`): retentive and
  non-retentive suspend, stop and start, a reservation across a sleep, the idle policy. Mutation check:
  `scripts/mutants/soc_top_pm.py` (11), `dom_out.py` (3). The coherence tester stops every idle bank's
  clock and checks that it is stopped at quiescence.
- `test_store_hit_then_uncached_load`: a store hit next to an uncached load (the L1D's store buffer, fixed in
  plan 6).
- Mutation check `scripts/mutants/soc_top.py`, 8 mutants, all caught. The units: [l1i](l1i.md),
  [l1d](l1d.md), [xbar](xbar.md), [l2_bank](l2_bank.md).

**Litmus tests** (`sw/litmus`, `make litmus NHARTS=2|4 ITER=1000`): MP, SB and LB without fences (forbidden
outcome under sequential consistency, which the in-order Sol with a blocking L1D gives), MP and SB with
fences, IRIW with `fence r,r` (4 harts), CoRR, and MP over an interrupt (`data`, `fence w,o`, `msip`; the
handler must see the data). The harts meet at a barrier built from AMOs, wait a different random delay each,
run their parts and meet again; hart 0 counts the outcome. After every barrier each hart also checks that
it reads the shared variables as they were before it (0 after the reset, 1 after the parts). The table of
forbidden outcomes, with the RVWMO reasons, is in `sw/litmus/litmus.h`. Checked that it can fail: an L1D
that keeps a line in S after `Inv` makes `mp` report 2000 stale reads in 1000 rounds.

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
- `make smp SOC=flat`: `sw/smp/*.c` on `soc_flat` (`tb/soc/flat.cpp`) and on `spike -p<NHARTS>`:
  - `counter.c`: AMO, compare-and-swap, spinlock;
  - `ipi.c`: software and timer interrupts between harts;
  - `lrsc_contend.c`: every hart adds 1 to one counter 10 000 times with its own LR/SC loop;
  - `race_free.c`: compared with Spike for each hart.
- Mutation check (2026-11-27): `rr_arbiter` 10 mutants, 9 caught, 1 equivalent (a response with nothing in
  flight, which the protocol excludes); `amo_unit` 21, all caught; `soc_flat` 7, all caught.
