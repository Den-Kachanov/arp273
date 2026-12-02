# Documentation

Where to start, depending on the question.

| Question | Read |
|---|---|
| What does the design implement, and what does it not? | [spec.md](spec.md): ISA, CSRs, exceptions, address map, ports, timing, the SoC; everything in one picture: [img/system.svg](img/system.svg) |
| How is it verified, and what is not covered? | [verification.md](verification.md): methods, coverage matrix, mutation results, known gaps |
| Why was it built this way? | [adr/](#architecture-decisions): one record per decision, with the options and the measurements |
| How does one block work? | [modules/](#modules): interface, behaviour, timing and a diagram per module |
| What comes next? | [design/plans/](design/plans/README.md): the step plans of stage 2 |
| Where do the numbers come from? | [results/](results/): measurements as JSON, each with its date, commit and tools |

## Cores

[cores/README.md](cores/README.md): the family (Naos, Spica, Sol, Proxima) and its naming.
[Sol](cores/sol/README.md) is the in-order core that exists today ([Sol 1](cores/sol/sol1.md),
[Sol 2](cores/sol/sol2.md)); [Spica](cores/spica/README.md), [Naos](cores/naos/README.md) and
[Proxima](cores/proxima/README.md) are plans.

## Design

- [design/caches-power.md](design/caches-power.md): the cache hierarchy, coherence and power management of the SoC
- [design/sol2.md](design/sol2.md), [design/sol2-plan.md](design/sol2-plan.md): Sol 2 and its plan
- [design/plans/](design/plans/README.md): steps 4.1 (caches) to 8 (FPGA)
- [design/process-nodes.md](design/process-nodes.md): the core and the SoC on nodes from 130 nm to 3 nm (an estimate)

## Modules

[modules/overview.md](modules/overview.md) connects them.

- Core: [alu](modules/alu.md), [regfile](modules/regfile.md), [imm_gen](modules/imm_gen.md),
  [decoder](modules/decoder.md), [branch_unit](modules/branch_unit.md), [lsu](modules/lsu.md),
  [muldiv](modules/muldiv.md), [csr](modules/csr.md), [perf_counters](modules/perf_counters.md),
  [bpred](modules/bpred.md), [core](modules/core.md) (single-cycle reference), [core_pipe](modules/core_pipe.md)
  (Sol)
- Caches: [l1i](modules/l1i.md), [l1d](modules/l1d.md), [l2_bank](modules/l2_bank.md),
  [l2_ctrl](modules/l2_ctrl.md), [xbar](modules/xbar.md)
- SoC: [soc_top](modules/soc_top.md), [clint](modules/clint.md), [pmu](modules/pmu.md),
  [isolation](modules/isolation.md) (`iso`, `poison`, `dom_out`), [clk_gate](modules/clk_gate.md)

## Architecture decisions

| ADR | Decision |
|---|---|
| [001](adr/001-license.md) | CERN-OHL-S-2.0 licence, public from the first commit |
| [002](adr/002-alu-word-variants.md) | One ALU with a `word_i` input |
| [003](adr/003-synthesizable-subset-yosys.md) | The SystemVerilog subset Yosys understands |
| [004](adr/004-regfile-write-through.md) | Register file write-through |
| [005](adr/005-regfile-no-reset-no-x0-storage.md) | Register file without reset and without x0 |
| [006](adr/006-imm-sel-from-decoder.md) | The decoder selects the immediate format |
| [007](adr/007-alu-shared-adder-shifter.md) | ALU with one adder and one shifter |
| [008](adr/008-single-cycle-memory-interface.md) | Memory interface of the single-cycle core |
| [009](adr/009-muldiv-iterative.md) | Iterative multiply/divide |
| [010](adr/010-alu-flat-select-shared-compare.md) | ALU: comparison on the adder, flat result mux |
| [011](adr/011-muldiv-short-path.md) | `muldiv`: a short path |
| [012](adr/012-chip-readiness-checks.md) | Chip-readiness checks |
| [013](adr/013-pipeline-and-memory-interface.md) | Five-stage pipeline and a valid/ready memory interface |
| [014](adr/014-csr-and-exceptions.md) | Machine-mode CSRs and precise exceptions |
| [015](adr/015-core-family.md) | A family of cores |
| [016](adr/016-energy-estimate.md) | Energy estimate from the gate netlist |
| [017](adr/017-multiplier-bits-per-cycle.md) | Four multiplier bits per cycle |
| [018](adr/018-branch-prediction.md) | Branch prediction: built, measured, not enabled |
| [019](adr/019-soc-architecture.md) | A heterogeneous SoC on one coherent L2 |
| [020](adr/020-interrupts.md) | Interrupts, WFI and the CLINT |
| [021](adr/021-soc-without-caches.md) | The first SoC, without caches |
| [022](adr/022-cache-hierarchy-and-coherence.md) | Cache hierarchy and MSI coherence through the home |
| [023](adr/023-power-management.md) | Power management: four states per domain |
| [024](adr/024-writable-counters.md) | Writable `mcycle` and `minstret` |
| [025](adr/025-l1d-store-buffer.md) | A one-word store buffer in the L1D |
| [026](adr/026-atomics-in-the-l1d.md) | Atomics and LR/SC in the L1D |
| [027](adr/027-l2-banks-way-masks-io-port.md) | L2 banks, way masks and the I/O-coherent port |
| [028](adr/028-clock-gating.md) | Clock gating |
| [029](adr/029-power-controller.md) | The power controller: RETENTION and OFF per hart |

## Diagrams

[diagrams.md](diagrams.md): the diagrams generated from the RTL; hand-drawn ones are in [img/](img/).
