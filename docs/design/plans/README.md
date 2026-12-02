# Implementation plans: rest of stage 2

The design is [docs/design/caches-power.md](../caches-power.md) (ADR 022, ADR 023). One plan per step; each
ends in software that works and is tested on its own, and each builds on the one before.

![Stage 2 step by step](../../img/stage2-steps.svg)

| Step | Plan | Result |
|---|---|---|
| 4.1 | [Caches for one core](4.1-caches-one-core.md) | L1I, L1D, one L2 bank; every regression through the caches; `soc_flat` kept as the reference |
| 4.2 | [Coherence across several harts](4.2-coherence-several-harts.md) | random coherence tester, SWMR, litmus, `make smp` on the cached SoC |
| 4.3 | [Banks and the I/O-coherent port](4.3-banks-io-coherent-port.md) | `NBANKS`, way masks, counters, the port the GPU will use |
| 5 | [Clock gating](5-clock-gating.md) | fine-grained (Yosys `clockgate`) and the core clock in `WFI`, measured |
| 6 | [Power controller](6-power-controller.md) | RUN / CLOCK_GATED / RETENTION / OFF, flush and `Offline`, isolation with poison, HSM calls |
| 7 | [SoC edge](7-soc-edge.md) | access faults, AXI4, AXI-Lite, UART, PLIC, GPIO, boot ROM with a UART loader |
| 8 | [FPGA](8-fpga.md) | 2 Sol on the board, CoreMark measured (board chosen by the author first) |

Not in these plans, and where it goes: the Zicbom/Zicboz operations (the `Cmo` message is defined in 4.1, the
operations are stage 2b); GPU power domains and the GPU itself (stage 3, on the port of 4.3 and the domains of
6); formal proofs of the protocol (stage 2b).

## Further improvements, not planned yet

Each needs its own decision (and, if it changes speed or energy, a measurement and an ADR):

- **Formal check of the protocol earlier**: SymbiYosys on `l2_bank` + 2 `l1d` with 1–2 lines, right after 4.2,
  instead of waiting for stage 2b: the races of a home-mediated protocol are found faster by a proof than by
  random traffic.
- **A protocol table as the single source**: the transient-state tables in a machine-readable file
  (`docs/design/msi-table.csv`) from which the Python reference of the tests is generated, so the RTL and the
  tests cannot drift apart.
- **Store buffer for Sol**: hides the latency of a store miss; measured first with the L1D counters of 4.1.
- **MESI**: if the upgrade counter of 4.1 shows many S → M upgrades on private data.
- **Three-hop forwarding**: if the recall counter shows that four hops cost much.
- **Faster tests**: `make unit` already takes about 8 minutes; with the caches it grows. `pytest-xdist` with a
  few workers under the memory limit, and a `make unit-fast` subset for every edit.
- **SoC tests in CI** nightly (now only local, ADR 019).
- **The ASIC runs** (`runs/`, 13 GB): the SoC's macros are not connected to power (`PDN-0231`), hold and setup
  fail; fix after the FPGA, record in an ADR.
- **A trace-driven model for the L2 and the GPU traffic**, like `scripts/cachesim.py` for the L1s, before
  sizing the L2 and the GPU's way mask.
