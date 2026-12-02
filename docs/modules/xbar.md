# Crossbar (`rtl/cache/xbar.sv`, `rtl/cache/xbar_route.sv`)

The interconnect between the agents (L1D, L1I, later the GPU's I/O-coherent ports) and the L2 banks
([ADR 022](../adr/022-cache-hierarchy-and-coherence.md)). The four channels each go through their own
`xbar_route`, so a message never waits behind a message of another channel (the deadlock rule of the design).

![The crossbar](../img/xbar.svg)

| Channel | From → to | Routed by |
|---|---|---|
| `REQ`, `RSP` | agent → bank | `line % NBANKS` (the low bits of the line address) |
| `SNP`, `GNT` | bank → agent | `dst` |

Every output takes one of the inputs that want it, round robin (the pointer moves past the input served).
No buffers. An offered message that is not taken stays on its output until it is (a register holds the
choice), and no ready reaches a valid in a cycle (valids and readies are computed in separate blocks). A grant
reaches its agent before any later snoop of the line (design rule 4): both come from the bank of the line, the
grant registered first, and an L1D has one request in flight, so no other bank's grant to it can stand in the
way; a buffered interconnect must keep that rule. The messages carry everything their routing needs, so a ring or a mesh can replace this
module without touching the agents or the banks. The messages travel as flat vectors of
`N × soc_pkg::REQ_W` … bits (Yosys 0.66 does not take packed arrays of structs in ports).

| Parameter | Default | Meaning |
|---|---|---|
| `NAGENTS` | 2 | agents (in `soc_top`: two per hart, then the I/O-coherent ports) |
| `NBANKS` | 1 | banks, a power of two |

## Testing

`tb/unit/test_xbar.py`, `make unit T=xbar`, 3 agents and 2 banks, XLEN 64 and 32: every message reaches its
bank or agent with its payload; an input is ready only when its output takes it; with all agents asking one
bank, each gets one grant in every 3; an offered message stays until taken, even when an input nearer the
pointer becomes valid. Mutation check: `scripts/mutants/xbar.py` (4) and `xbar_route.py` (6), all caught.

## Line arbiter (`rtl/cache/line_arb.sv`)

Merges the memory ports of the `NBANKS` banks into the one line port of `soc_top` (`mem_l_*`) until step 7
gives each bank its own AXI port. Round robin among the banks that offer a request; an offered request that is
not taken stays the choice until it is, so the memory never sees it change. The bank of every request taken
goes into a FIFO of `DEPTH` (4) entries; the memory answers in order, so a response goes to the bank at the
head of the FIFO (a write is answered too, with an empty response). With the FIFO full nothing is offered.
Each bank has one memory request in flight, so `NBANKS` ≤ `DEPTH` never stalls on the FIFO.

Testing: `tb/unit/test_line_arb.py`, three inputs with up to two requests in flight each, a memory that
stalls at random and answers 0–6 cycles late: every request goes down once with its write flag, line and data,
an offered request does not change until taken, every response reaches the input that sent the request, never
more than `DEPTH` in flight, and all inputs always asking are served in rotation. Mutation check:
`scripts/mutants/line_arb.py`, 7 mutants, all caught.
