# Diagrams generated from the RTL

These pictures are drawn by scripts from the current RTL, not by hand: `make docs-img` regenerates them into
[`img/generated/`](img/generated/). The files are deterministic (fixed seeds, no dates), so they only change when
the RTL changes. Only simple, readable diagrams are kept here; the dense ones (block diagrams of the cores,
gate-level schematics, netlist graphs) are generated locally by `make schematics-all`. Hand-drawn diagrams that
explain each module are in [`img/`](img/) and linked from the [module documents](modules/overview.md).

## Pipelined core: floorplan estimate

How the pipelined core ([ADR 013](adr/013-pipeline-and-memory-interface.md)) could look on a die: block areas
from transistor counts, placed by slicing floorplanning (Wong-Liu simulated annealing), with the buses between
blocks (width in bits) and the port groups on the edges. The areas use two stated assumptions (a NAND2 of
3.75 um^2 as in sky130 high-density cells, 70 % utilisation): an order-of-magnitude estimate, not a layout.

![Floorplan estimate of the pipelined core](img/generated/core_pipe_floorplan.svg)

## SoC: floorplan estimate

The SoC of [ADR 021](adr/021-soc-without-caches.md): two Sol cores, the fetch and data arbiters, the atomics
unit and the CLINT, with the same method and assumptions as above. The cores are almost all of it; the parts
they share sit between them, next to the widest buses (each core's data port to the data arbiter). The cores
are opened (`floorplan.py --nest`): translucent, with their own parts placed inside each by the same
annealing (register file, the pipeline's own logic, multiplier/divider, CSRs, ...), so the two can differ.
This is the first SoC, without caches (`soc_flat`, kept as the reference); the cached `soc_top` keeps its tags
and directory in flip-flops and is not drawn here yet. The whole cached SoC as a block diagram:
[img/system.svg](img/system.svg).

![Floorplan estimate of the SoC](img/generated/soc_floorplan.svg)

## Pipelined core: gate map

Every gate and flip-flop of the pipelined core is one square, grouped by module, all at the same scale: where
the area goes. The register file is the largest block; the logic of `core_pipe.sv` itself (pipeline registers,
forwarding, fetch queue) is the second.

![Gate map of the pipelined core](img/generated/core_pipe_gate_map.svg)

## Branch unit: word-level cells

`branch_unit.sv` after `proc; opt`: the comparators and the selection by `funct3` that decide a branch.

![Branch unit](img/generated/branch_unit_rtl.svg)
