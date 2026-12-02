# Clock gate (`rtl/common/clk_gate.sv`)

The one clock-gate cell of the design ([ADR 028](../adr/028-clock-gating.md)): every gated clock of the RTL comes
from an instance of it, and `make struct` allows a latch only here.

![The clock-gate cell](../img/clk_gate.svg)

A latch, transparent while the clock is low, holds the enable; the gated clock is the clock AND that latch. The
enable may change at any time: a change in the high phase waits for the next low phase, so the gated clock
keeps a whole pulse or none. `test_en_i` forces the clock on (scan test).

| Port | Direction | Description |
|---|---|---|
| `clk_i` | input | The free-running clock |
| `en_i` | input | 1: pass the next pulse |
| `test_en_i` | input | 1: always pass (scan); 0 in the SoC today |
| `gclk_o` | output | The gated clock |

| Implementation | What it becomes |
|---|---|
| Simulation, Yosys (energy flow) | This latch and AND |
| sky130 | `asic/clk_gate_sky130.v`: `sky130_fd_sc_hd__sdlclkp_1`, an integrated clock-gate cell |
| FPGA (`-DFPGA`) | A `BUFGCE` of the Xilinx clock network (step 8) |

Users in `soc_top`: per hart the core clock (the `WFI` gate AND the power controller's enable) and the L1
clock (the power controller), and per L2 bank the idle gate (`GATE_L2`). The finer gates (one per group of
flip-flops with a common enable) are not in the RTL: the energy and ASIC flows insert them from the enables.

## Testing

`tb/unit/test_clk_gate.py`, `make unit T=clk_gate`: the gate passes and stops the clock, and cuts no pulse when
the enable changes in the high phase. Mutation check: `scripts/mutants/clk_gate.py`, 4 mutants, all caught.
