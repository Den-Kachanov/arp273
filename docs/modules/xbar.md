# Crossbar (`rtl/cache/xbar.sv`, `rtl/cache/xbar_route.sv`)

The interconnect between the agents (L1D, L1I, later the GPU's I/O-coherent ports) and the L2 banks
([ADR 022](../adr/022-cache-hierarchy-and-coherence.md)). The four channels each go through their own
`xbar_route`, so a message never waits behind a message of another channel (the deadlock rule of the design).

| Channel | From → to | Routed by |
|---|---|---|
| `REQ`, `RSP` | agent → bank | `line % NBANKS` (the low bits of the line address) |
| `SNP`, `GNT` | bank → agent | `dst` |

Every output takes one of the inputs that want it, round robin (the pointer moves past the input served).
No buffers. An offered message that is not taken stays on its output until it is (a register holds the
choice), and no ready reaches a valid in a cycle (valids and readies are computed in separate blocks). With
one bank a grant reaches its agent before any later snoop of the line (design rule 4); a buffered or
multi-bank interconnect must keep that rule. The messages carry everything their routing needs, so a ring or a mesh can replace this
module without touching the agents or the banks. The messages travel as flat vectors of
`N × soc_pkg::REQ_W` … bits (Yosys 0.66 does not take packed arrays of structs in ports).

| Parameter | Default | Meaning |
|---|---|---|
| `NAGENTS` | 2 | agents (in `soc_top`: two per hart) |
| `NBANKS` | 1 | banks, a power of two |

## Testing

`tb/unit/test_xbar.py`, `make unit T=xbar`, 3 agents and 2 banks, XLEN 64 and 32: every message reaches its
bank or agent with its payload; an input is ready only when its output takes it; with all agents asking one
bank, each gets one grant in every 3; an offered message stays until taken, even when an input nearer the
pointer becomes valid. Mutation check: `scripts/mutants/xbar.py` (4) and `xbar_route.py` (6), all caught.
