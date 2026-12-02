# The design on other process nodes: an estimate

How large, how fast and how much energy the Sol 2 core (and the SoC around it) would roughly take on process
nodes from 130 nm to 3 nm. **Only the 130 nm point is measured**; the others are that point times published
scaling factors. Use it for orders of magnitude and trends, not for a tape-out decision.

![The core on other process nodes](../img/node-scaling.svg)

## How it is made

`scripts/node_scaling.py` writes [results/node-scaling.json](../results/node-scaling.json) and the chart above.

- **The measured point.** The Sol 2 core as a macro on sky130 (`sky130_fd_sc_hd`, OpenLane 2, run r5,
  configuration of commit `5b48125`, 25 ns clock): 333 651 µm² of standard cells; setup slack +6.74 ns at the
  typical corner (tt, 25 °C: 54.8 MHz) and −1.71 ns at the worst corner (ss, 100 °C: 37.4 MHz); OpenROAD's
  vectorless power 32.2 mW at 40 MHz (805 pJ a cycle).
- **130 nm to 7 nm.** The relative area, gate delay and switching energy per node of DeepScaleTool (S. Sarangi,
  B. Baas, ISCAS 2021, [arXiv:2102.10195](https://arxiv.org/abs/2102.10195), CC BY 4.0), fitted to Intel silicon
  trends. The factor between two nodes is the ratio the tool computes.
- **The area as a range.** The sources disagree on area most: from 130 nm to 7 nm DeepScaleTool shrinks a
  design 754×, the earlier equations of Stillmaker and Baas (Integration 58, 2017) 110× (both as quoted in the
  DeepScaleTool paper). The range keeps both ends; between the nodes the 110× end follows the shape of the
  DeepScaleTool curve (an assumption).
- **7 nm to 3 nm.** TSMC's claims, applied as two steps: N7 to N5 1.84× logic density, +15 % speed or −30 %
  power; N5 to N3E 1.6× logic density, +18 % speed or −34 % power. A speed claim is at the same power and a power
  claim at the same speed, so the 3 nm delay and energy are two operating points, not one.

## The estimate

| Node | Core area | Fmax, typical / worst corner | Energy a cycle | CoreMark per mJ | SoC logic, 2 harts | Target chip (mostly not built) |
|---|---|---|---|---|---|---|
| 130 nm (measured) | 0.33 mm² | 55 / 37 MHz | 805 pJ | 2.4 | 1.17 mm² | 145 mm² |
| 65 nm | 0.08–0.12 mm² | 107 / 73 MHz | 319 pJ | 6.1 | 0.29–0.43 mm² | 36–54 mm² |
| 40 nm | 0.03–0.06 mm² | 141 / 97 MHz | 176 pJ | 11 | 0.11–0.21 mm² | 13–26 mm² |
| 28 nm | 14 000–35 000 µm² | 160 / 110 MHz | 118 pJ | 17 | 0.05–0.12 mm² | 6–15 mm² |
| 22 nm | 8 800–25 000 µm² | 173 / 118 MHz | 96 pJ | 20 | 0.03–0.09 mm² | 4–11 mm² |
| 14 nm | 3 200–12 000 µm² | 179 / 122 MHz | 61 pJ | 32 | 0.01–0.04 mm² | 1.4–5.4 mm² |
| 7 nm | 440–3 000 µm² | 202 / 138 MHz | 35 pJ | 56 | 1 600–11 000 µm² | 0.2–1.3 mm² |
| 3 nm (TSMC claims) | 150–1 000 µm² | 275 / 188 MHz | 16 pJ | 121 | 500–3 600 µm² | 0.07–0.45 mm² |

The SoC logic is the 2-hart `soc_top` of [ADR 029](../adr/029-power-controller.md) (1 KiB L1s, 2 KiB L2, Yosys with
the sky130 liberty, no layout, srams excluded). The target chip is the estimated floorplan of
[chip-floorplan.svg](../img/chip-floorplan.svg) (2 big cores, 4 Sol, the GPU, 256 KiB L2), mostly not built yet.

## What it says

- **Area shrinks by two to three orders of magnitude, frequency by less than one.** From 130 nm to 7 nm the core
  becomes 110–750 times smaller but only 3.7 times faster at the same design. Gate delay scales much more slowly
  than area since about 90 nm.
- **Frequency here is limited by the design, not the node.** The core's longest path has hundreds of gates (one
  five-stage in-order pipeline, no timing work yet). Cores that reach 3–4 GHz on 3–5 nm have about 15–25 gate
  delays a stage and many more stages; on any node this core would stay in the hundreds of MHz.
- **Energy a cycle falls about 23× to 7 nm and about 50× to 3 nm.** Part of the 130 nm figure is sky130's 1.8 V
  supply, higher than a typical 130 nm logic process; the vectorless activity of the power report also
  overstates a real program.
- **What the factors leave out.** SRAM, I/O and analog shrink less than logic (the caches would dominate the
  area on a small node); leakage per area grows on small nodes, which makes the RETENTION and OFF states of the
  power controller pay off much sooner ([ADR 029](../adr/029-power-controller.md)); each node needs its own
  synthesis, placement and timing closure, and design rules (FinFET, multiple patterning) that change the
  design flow.
