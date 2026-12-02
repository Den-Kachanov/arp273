# Caches, coherence and power management: design

This is the design of the memory hierarchy of the SoC (step 4 of stage 2, ADR 019) and of its power
management, written together because each shapes the other: a core that sleeps must still answer the
directory, or leave it first. Decisions: [ADR 022](../adr/022-cache-hierarchy-and-coherence.md) (caches and
coherence) and [ADR 023](../adr/023-power-management.md) (power). This document is what a builder plans from.
What is built of it today, in one picture with the parts not built yet hatched: [img/system.svg](../img/system.svg).

## Intent

- The author's goal for the whole project holds here: **energy × time first, area second**; every speed
  or energy feature that is not cheap to add later is enabled only after a measurement, with the numbers
  before and after in an ADR.
- **Target architecture** (not the result of this year): 2 Naos/Spica + 4 Sol + the iGPU (Hyades), and
  later about 4 Naos + 4 Spica + 8–12 Sol + Hyades, in clusters. Which configuration is best is decided by
  measurement, so the SoC is described by parameters, not built by hand per configuration.
- **What is built this year:** private L1s, one banked shared L2 with the directory, up to 4 Sol (and
  Spica 1 later) plus Hyades in simulation, 2 Sol + Hyades on the FPGA; the power states and their
  hardware from the start, so that nothing has to be re-designed when they are used.

### Goals

1. Write-back L1D with MSI, coherent across all CPU cores, correct under any interleaving.
2. One protocol that works on a flat SoC now and in clusters later without change (recursive home node).
3. The GPU and DMA see coherent memory without taking part in MSI (I/O-coherent agents).
4. Power states RUN, CLOCK_GATED, RETENTION, OFF for every CPU core and every GPU core; their hardware
   (controller, handshakes, isolation, the cache leaving coherence) is built now, even where the platform
   cannot cut the power.
5. Clock gating that is measurable with `make energy`, which today says that clocking is about half of
   Sol's energy (ADR 016).
6. Counters everywhere that later decisions need (hits, misses, upgrades, recalls, DRAM bytes, cycles per
   power state).

### Non-goals

- MESI/MOESI, near atomics, private L2 for Naos, cluster L2, ring or mesh interconnect, non-blocking L1 for
  Sol: possible later, each after a measurement, and the interfaces below allow them.
- DVFS (neither the FPGA nor the sky130 flow can change the voltage).
- A separate power-management microcontroller (ARM SCP, Intel PCU): M-mode firmware on the harts plays
  that part, as OpenSBI does on RISC-V.
- Virtual memory. Only the L1 size rule that keeps a future VIPT L1 possible is taken now.

### Anti-goals (a failure even if it works)

- A protocol that deadlocks or loses a write under some interleaving that the tests did not try. The
  verification is written with the protocol, not after it.
- Power states that save nothing measurable and are not verified: every state has a test that enters and
  leaves it under traffic, and an energy figure (measured for clock gating, estimated for leakage).
- A cache that makes the SoC slower or more energy-hungry than the current cacheless SoC on the same
  programs.

## Constraints

- The conventions of `CLAUDE.md`: `XLEN` parameter, valid/ready everywhere, synchronous memory reads (BRAM),
  no combinational loops between modules, synchronous active-low reset, `packed struct` with `valid` for
  stage registers.
- The core port of ADR 019: own valid/ready, extended with `id`, `size`, `err`, several requests in flight
  (Sol keeps one).
- Atomics in L2 (ADR 019).
- On the FPGA the cache sizes depend on the board's block RAM. The board is not chosen yet; sizes are
  parameters.
- Heavy jobs one at a time, under a memory limit (the 26.11.2026 incident).

## Approaches

### Hierarchy

| | Description | Trade-off |
|---|---|---|
| **A. Private L1s + one shared L2 (LLC) with the directory** | one coherence level, the L2 is home node and system cache in one block | simplest to verify, lowest latency to DRAM; a flat directory is fine up to about 8 agents |
| B. Cluster L2 + shared L3 (ARM DSU + CMN) | two coherence levels | scales to many cores; doubles the protocol work |
| C. Private L2 per core + shared L3 (Intel, AMD desktop) | an extra level per core | pays off only for large OoO cores |
| D. Cluster L2 + memory-side system cache (Apple M) | cache below the point of coherence | the directory still has to live somewhere |

**Chosen: A, with interfaces that allow B and a private L2 for Naos later** (the author's choice after the
discussion of 2026-11-28). The recursive home node (below) makes a cluster L2 a new instance of the same
module, not a new protocol.

### How power states are controlled

| | Description | Trade-off |
|---|---|---|
| **A. Central power controller + a handshake per domain + policy in software** | software asks for a state, the controller runs the sequence, a domain can deny | the industry pattern (ARM PPU/P-channel, PSCI; Intel PCU, MWAIT; RISC-V SBI HSM); each transition is a verifiable sequence |
| B. Autonomous hardware policy | idle counters move domains down by themselves | better on short idles, hard to verify, hidden from software |
| C. ISA only (a CSR per hart) | simplest | an OFF core cannot wake itself; does not cover the GPU and L2 |

**Chosen: A, plus B only for the cheap shallow part** (automatic fine-grained clock gating and an automatic
RUN → CLOCK_GATED of idle blocks); the deep states are software's decision. No separate microcontroller
(author's choice, 2026-11-29).

## Part 1: caches and coherence

### Blocks

The whole picture (agents, channels, banks, the uncached path, the power controller, domains and states):

![Memory system and power domains](../img/memory-power.svg)

How the target configuration could sit on a die (sky130, to scale): the L2 banks around the crossbar in the
middle, every agent on its edge, the memory interface next to its pads. Only the Sol core area is measured
(OpenLane, 0.70 mm²); the SRAM areas assume the OpenRAM 2 KiB macro, the rest are guesses. SRAM is about 70 %
of the blocks.

![Estimated floorplan of the target SoC](../img/chip-floorplan.svg)

```
 core ──► L1I ─┐                                    ┌──► L2 bank 0 (home, directory) ──┐
 core ──► L1D ─┼──► interconnect (crossbar now) ──┼──► L2 bank 1 …                   ├──► AXI4 ──► DRAM
 GPU / DMA  ───┘    4 channels, agent ids         └──► uncached path ──► AXI-Lite ──► peripherals
```

- **Agent**: anything with a coherence port to the home: an L1D, an L1I, a GPU port, later a private L2 or
  a cluster L2. The home does not know what is behind a port.
- **Home node**: one L2 bank. The bank of a line is chosen by line-address bits (`NBANKS` = 1, 2, 4 …).
- **Uncached path**: regions marked non-cacheable in the PMA table (all peripherals, the CLINT, the PLIC,
  the power controller, GPU registers) go to AXI-Lite and never enter a cache. The L1 controllers pass
  such requests straight through, in order.

### Parameters (defaults are the builder's starting point, changed by measurement)

| Parameter | Default | Note |
|---|---|---|
| `LINE_BYTES` | 64 | AXI bursts, DDR |
| `L1I_BYTES`, `L1I_WAYS` | 16 KiB, 4 | |
| `L1D_BYTES`, `L1D_WAYS` | 16 KiB, 4 | rule: `L1D_BYTES / L1D_WAYS ≤ 4 KiB`, so a future VIPT L1 with 4 KiB pages needs no redesign; checked by `$error` |
| `L2_BYTES`, `L2_WAYS` | 256 KiB, 8 (total over banks) | FPGA value after the board is chosen |
| `NBANKS` | 1 | 2–4 in the target configuration |
| `NAGENTS` | from the configuration | the width of the sharer vector |
| `AGENT_W` | `$clog2(NAGENTS)` | field width in messages |
| `L2_TT` | 4 per bank | transaction table entries (lines in flight per bank) |

L1s and L2 are physically indexed and tagged. Replacement: tree pseudo-LRU. L2 never picks a victim that
has a transaction in flight.

### States

- **L1D**: stable I, S, M; transient states as in Sorin, Hill, Wood, *A Primer on Memory Consistency and
  Cache Coherence*, chapter 8 (MSI directory protocol), adapted to the home-mediated variant below. MESI
  is not built; an upgrade counter (S → M requests) is, so the E state can be judged later.
- **L1I**: valid / invalid only. **L1I is not tracked by the directory**: an instruction miss is a
  `ReadOnce` (below), and `FENCE.I` invalidates the whole L1I. Stale instructions after a store are
  allowed until `FENCE.I`, which is what the specification asks; between harts, software sends the
  remote `FENCE.I` (an IPI), as Linux does.
- **Directory** (in the L2 tags; L2 is inclusive of every L1D): per line a state I / S / M, a sharer
  vector of `NAGENTS` bits, an owner id; a busy flag while a transaction runs.

### Home-mediated protocol

All messages go between an agent and the home; **agents never talk to each other**. A line held in M by
another agent is recalled to the home first, and the home answers the requester (four hops instead of
three). Reasons: the crossbar and a later cluster level only route agent ↔ home; the L2 has to be updated
anyway (MSI has no O state); the verification has one serialization point per line. The extra latency is
measured (counter of recalls) and three-hop forwarding is a later optimization if the numbers ask for it.

The home serializes per line: one transaction per line in its transaction table; a request to a busy
line waits in the request queue. This blocks later requests to other lines behind it (head-of-line); that
costs performance, not correctness, and is measured.

### Channels and messages

Four channels, each with its own valid/ready and queue, so that a message on one channel never waits
behind a message on another (the classic deadlock):

| Channel | Direction | Messages |
|---|---|---|
| `REQ` | agent → home | `GetS`, `GetM`, `PutS`, `PutM` (+ data), `ReadOnce`, `WriteOnce` (+ data, strobes), `Atomic` (op, size, data), `Cmo` (clean, flush, inval, zero), `Offline`, `Online` |
| `SNP` | home → agent | `Inv`, `Downgrade` (M → S, return data), `Recall` (→ I, return data if dirty) |
| `RSP` | agent → home | `InvAck`, `SnpData` (+ data), `SnpAck` |
| `GNT` | home → agent | `Data` (grants S or M), `GrantM` (upgrade without data), `PutAck`, `ReadData`, `WriteAck`, `AtomicResp`, `CmoAck`, `OfflineAck`, `OnlineAck`; each with `err` |

Rules that keep it deadlock-free (each becomes an assertion or a test):
1. An agent always accepts `GNT`, and accepts `SNP` also while its own miss is pending (it answers a snoop
   from its transient state). One snoop may wait: a snoop to the line of the agent's own pending request,
   unless it is an `Inv` to a line the agent still holds in `S` (an upgrade waiting behind another agent's
   `GetM`, which needs that `InvAck`). Such a snoop can only exist after the home granted that line to this
   agent, so the grant is already on its way (rule 4) and the wait ends.
2. The home always accepts `RSP`.
3. A transaction at the home finishes on `RSP` and `GNT` traffic only; it never waits for a `REQ`.
4. The interconnect delivers, for one agent and one line, a `GNT` before any `SNP` the home sent after it
   (in step 4.1: one bank and a crossbar without buffers, so a grant arrives a cycle after it leaves and the
   next snoop of that line at least three cycles later; a buffered or multi-bank interconnect must keep it).
   An offered message stays on its output until it is taken.

Every message carries `src`, `dst` (agent id and bank), a transaction id, and the line address. The
format is one `packed struct` per channel in `rtl/pkg`, so a topology change (crossbar → ring → mesh)
touches only the interconnect.

### I/O-coherent agents (GPU, DMA)

The GPU's L1s are **not** in the directory. They are write-through and invalidated at kernel start; the
GPU port speaks only `ReadOnce` (the home returns the current data, recalling an M copy if needed, and
records nothing), `WriteOnce` (the home invalidates or recalls every CPU copy, then writes L2) and
`Atomic`. So the GPU always sees the CPU's latest data, and a GPU write removes stale CPU copies, without
the GPU caches taking part in MSI. A kernel's completion interrupt is raised only after every `WriteOnce`
of that kernel has its `WriteAck`.

Each request carries an allocation hint (`alloc`, `no_alloc`) and the L2 has a **way mask per agent**
(registers in the L2 control block), so that GPU streaming cannot evict the CPU's working set and, through
inclusion, back-invalidate the CPU's L1s. Both default to "allocate, all ways"; the masks are set after a
measurement.

### Atomics, LR/SC, cache-management operations

- **Atomics of a core** ([ADR 026](../adr/026-atomics-in-the-l1d.md)): in its L1D on a line held in `M` (two
  cycles, no message); LR and SC always there (the line fetched with `GetM` first), the reservation is the
  line and leaves with it, and the first LR since the line came holds it against snoops for at most
  `LR_HOLD` cycles, which gives LR/SC loops forward progress. An AMO to a line not in `M` is sent to the home
  instead, so that a contended word does not move between L1Ds on every AMO.
- **`Atomic`** at the home (far AMOs of the cores; every atomic of an agent without a cache): recall or
  invalidate every copy of the line, do the read-modify-write in L2, answer the old value. The `amo_unit` of
  ADR 021 moves into the home logic (same rules, now per line).
- **LR/SC at the home** (agents without a cache): reservation per agent, line granularity (the
  specification allows it). A write to the line by any other agent clears it; the agent's own store does
  not (as Spike). An agent that goes `Offline` loses its reservation.
- **Zicbom/Zicboz** (stage 2b), hooks now: `cbo.clean` / `cbo.flush` / `cbo.inval` are done in the L1 and
  then sent as `Cmo` to the home, which applies them system-wide (recalls dirty copies, writes back to DRAM
  for clean and flush). `cbo.zero` is a `GetM` whose grant is a zero line without a DRAM read.
- **`FENCE.I`**: invalidate the L1I. No L1D flush is needed: an instruction miss is a `ReadOnce`, which
  recalls a dirty copy from any L1D.

### Recursion (later: cluster L2, private L2 for Naos)

A cluster L2 is a **home** for the agents under it and **one agent** for the system home above it. It
must be inclusive of the L1s under it (or keep a snoop filter) to answer `SNP` without asking each of
them. Because both levels speak the same four channels, the same home RTL is instantiated twice, and the
system directory tracks clusters, not cores. Nothing of this is built this year; the rule for now is
**no special case for "an L1" in the home**.

### Counters

- L1: accesses, hits, misses, write-backs, snoops received.
- L2 per agent: hits, misses, upgrades (`GetM` from S), recalls, invalidations sent, back-invalidations
  caused by L2 victims, atomics, CMOs; per bank: cycles busy, cycles with a blocked request queue; DRAM
  bytes read and written.
- Readable over the uncached path (L2 control block).

### Verification

1. Unit tests (cocotb) of the L1 controller and the home against a reference model of memory.
2. **Random coherence tester**: N agents (L1Ds and I/O agents) issue random loads, stores, atomics, CMOs to
   a few hot lines across banks; a scoreboard checks each load against a model of the order the home
   serialized; a watchdog fails on any request without an answer within a bound (deadlock or livelock).
   Saved seeds, as `make fuzz`.
3. **Assertions**: single writer or many readers per line at all times (SWMR), the directory agrees with
   the L1 states when no transaction is in flight, the three channel rules above.
4. **Programs**: every existing regression (`make regress`, `riscv-tests`, `make smp`, CoreMark) through
   the caches, compared with Spike; the cacheless SoC of ADR 021 stays as the reference for the same
   programs.
5. **Litmus tests** (message passing, store buffering, load buffering, IRIW, with fences) on 2–4 harts.
6. **Formal** (stage 2b): the protocol on 2 agents × 1–2 lines.
7. Mutation tests as for every module (`scripts/mutate.py`).

## Part 2: power management

### Domains

| Domain | Contents | States |
|---|---|---|
| `cpu<k>` | core k with its L1I and L1D | RUN, CLOCK_GATED, RETENTION, OFF |
| `gpu<k>` | Proxima core k with its L1s and shared memory | RUN, CLOCK_GATED, RETENTION, OFF |
| `gpu_common` | the GPU front end (command processor, dispatch) | RUN, CLOCK_GATED, OFF |
| `l2_<b>` | L2 bank b | RUN, CLOCK_GATED, RETENTION (OFF only with the whole system) |
| always on | power controller, CLINT, PLIC, interconnect, DRAM bridge, UART | RUN |

Inside a CPU domain there are two clocks behind gates: the core clock and the L1 clock. In CLOCK_GATED the
core clock stops and **the L1 clock keeps running**, so the L1D still answers snoops and the core stays
coherent without waking (as ARM cores do in WFI).

### States

| State | Core logic | L1 contents | In the directory | Wake-up |
|---|---|---|---|---|
| RUN | clocked | valid | yes | — |
| CLOCK_GATED | clock stopped, kept | kept, still snooped | yes | a few cycles, continues after `WFI` |
| RETENTION | clock stopped, kept (retention flops on an ASIC) | cleaned and invalidated | no (`Offline`) | short, continues after `WFI` |
| OFF | lost | lost (cleaned first) | no (`Offline`) | reset of the domain, warm boot from a resume address |

RETENTION and OFF differ only in whether the core's registers survive. An L1 that has left the directory
must be empty: keeping clean lines while not snooped would let them go stale.

### Power controller (`rtl/soc/pmu.sv`)

Memory-mapped in the always-on domain. Per domain:
- `target` (the state software asks for on the next idle), `status` (current state),
- `wake_mask` (which interrupt lines of that hart or GPU core wake it: MSIP, MTIP, MEIP from the CLINT and
  the PLIC directly, because an OFF core has no `mip`),
- `resume_addr` (for OFF; read by the warm-boot code),
- counters: cycles in each state, number of transitions, cycles spent in each transition.

Per domain a handshake (like ARM's Q-channel):
- `pwr_req` (with the requested state) from the controller, `pwr_accept` or `pwr_deny` from the domain,
- `active` from the domain: it has work or a pending interrupt.

A domain accepts only when quiescent (no request of its own in flight) and denies if an enabled
interrupt is pending. A deny returns the domain to RUN; software sees it in `status`.

### Sequences

**CPU to RETENTION or OFF** (software calls the SBI-HSM-like `hart_suspend` or `hart_stop` in M-mode):
1. M-mode saves the context to memory (OFF only), writes `target` and `resume_addr`, executes `WFI`.
2. The core reaches `WFI` in WB with an empty pipeline, signals idle; the controller sends `pwr_req`.
3. The L1D runs its flush engine: `PutM` for each dirty line, `PutS` for each clean one (so the directory
   stays exact without a scan), then `Offline` to every bank; the L1I is invalidated. The domain then
   accepts.
4. The controller enables isolation, stops the clocks, and (OFF) holds the domain in reset.

**Wake-up**: an interrupt in `wake_mask` → the controller releases the clocks (and reset for OFF), turns
isolation off; the L1 sends `Online` to every bank; the core continues after `WFI` (RETENTION) or starts
at the warm-boot vector, which reads `resume_addr` (OFF).

**CLOCK_GATED** needs no software: `WFI` in WB with no pending interrupt gates the core clock
automatically; an enabled pending interrupt (as `WFI` defines it, independent of `mstatus.MIE`) ungates
it. The handshake still runs, so the controller's counters see it.

**Harts at reset**: a parameter chooses whether harts other than 0 start in RUN (today's `crt0 -DSMP`) or
in OFF, started by hart 0 through `hart_start` (SBI HSM).

**GPU cores**: the driver puts idle Proxima cores in OFF or CLOCK_GATED. No flush is needed (write-through
L1s); the domain accepts after its writes have their `WriteAck`.

**L2 banks**: an idle bank (no request for a programmable number of cycles) is clock-gated automatically.
RETENTION only for a system suspend; OFF only with the whole system.

### Isolation

Every output of a domain that can go to RETENTION or OFF passes an isolation cell (`rtl/common/iso.sv`)
that clamps it to a safe value (valid = 0, data = 0) while the domain is not in RUN. On the ASIC this maps
to the library's isolation cells when the flow supports power domains; until then it is plain logic.

### Clock gating

- **Fine-grained, automatic**: every register bank has an enable (already the convention); idle units gate
  themselves (the multiplier/divider when not busy, the branch predictor when off, GPU lanes masked off,
  GPU units not used by the current instruction). One clock-gate cell module (`rtl/common/clk_gate.sv`,
  latch-based behavioural model, mapped to `sky130_fd_sc_hd__dlclkp` on the ASIC and to a clock enable or
  `BUFGCE` on the FPGA). The structure check (`make struct`) allows a gated clock only from this module.
- **Coarse**: the domain clocks above.

### How each platform shows the states

| | Simulation | FPGA | ASIC (sky130, OpenLane 2) |
|---|---|---|---|
| CLOCK_GATED | real | real (clock enables, `BUFGCE`) | real (ICG cells) |
| RETENTION | clock stopped, state kept | the same | the same; no retention flops in the flow, modelled |
| OFF | clock stopped, domain reset, **poison**: behind the isolation cells the domain drives random values on its outputs | clock stopped + reset | no multi-domain flow (UPF) yet; architecture only |

The poison mode is the main check of isolation: if any output of an OFF domain is used, the tests fail.

### Energy model

`make energy` (ADR 016) measures dynamic energy from switching. It gets:
- the gated clocks counted correctly (a gated flip-flop does not toggle its clock pin), so clock gating is
  **measured** before and after;
- a **leakage estimate** per domain: the leakage of its cells from the sky130 liberty (typical corner)
  times the cycles in RUN or CLOCK_GATED, a fraction for RETENTION (assumption, stated in the ADR), zero
  for OFF. On 130 nm leakage is small next to switching, so OFF and RETENTION will show little; their value
  here is the architecture. The leakage numbers are estimates, not measurements, and are labelled as such.

### Software

- `sw/lib/hsm.c`: M-mode functions with the semantics of SBI HSM: `hart_start`, `hart_stop`,
  `hart_suspend` (retentive → RETENTION, non-retentive → OFF), `hart_get_status`; the warm-boot path in
  `crt0`.
- A simple idle policy: before `WFI`, if the next timer event is further than a state's exit latency plus
  its break-even time, ask for that state. Exit latencies come from the controller's counters.

### Verification

- Unit tests of the controller (every transition, deny, wake during a transition).
- A test per state that enters and leaves it under coherence traffic from other agents (random tester with
  sleeping agents).
- Poison and isolation checks in every SoC test where a domain is OFF.
- Programs: `sw/pm/` (a hart suspends and is woken by the timer; hart 0 starts and stops another; a
  context survives RETENTION; OFF resumes through warm boot).
- Mutation tests of the controller and the isolation.

## Order of work (rest of stage 2)

The implementation plans, one per step: [docs/design/plans/](plans/README.md).

1. **Message format and the home** on flat memory, the blocking L1D and L1I of Sol, one core; all
   regressions through the caches, compared with Spike.
2. **Several harts**: random coherence tester, SWMR assertions, litmus tests; atomics and LR/SC in the
   home (replaces `amo_unit`); `FENCE.I`; counters.
3. **Banks, way masks, I/O-coherent port** (`ReadOnce`/`WriteOnce`) tested with a traffic generator in
   place of the GPU; the L2 control block.
4. **Clock gating**: `clk_gate`, unit enables, the automatic CLOCK_GATED on `WFI`; `make energy` before and
   after (ADR).
5. **Power controller**, domains, isolation with poison, `Offline`/`Online`, RETENTION and OFF, `hsm.c`,
   the leakage estimate (ADR).
6. **SoC edge**: AXI4 bridge to DRAM, AXI-Lite, UART, PLIC, GPIO, boot ROM with the UART loader. (UART TX
   can be pulled earlier if the board work needs it.)
7. **FPGA**: 2 Sol, CoreMark on the board.

Then stage 3 (Hyades, tiers 1 and 2) uses the I/O-coherent port and the GPU power domains from steps 3
and 5.

## Address map additions

| Address | Device |
|---|---|
| 0x0300_0000 | power controller |
| 0x0300_1000 | L2 control block (way masks, counters) |

Both non-cacheable. (The builder's call; the range is free in the map of ADR 019.)

## Left to the builder

The exact transient-state tables (starting from the Primer's chapter 8 and changed for the home-mediated
variant), queue depths, the pseudo-LRU encoding, the bit layout of the messages and the registers, the
flush engine's order, the idle-cycle threshold of the L2 banks, and the defaults above, each measured
before it is changed.

## Open (the author's)

- The board, which fixes the FPGA cache sizes.
- Packed INT8 dot products in the GPU (stage 3, next to FP32): to be decided when the GPU is designed.
