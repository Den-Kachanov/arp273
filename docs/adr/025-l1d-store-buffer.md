Update: an uncached load next to a store hit no longer counts as reading the srams, so the store is never buffered outside `M_LOOK` ([ADR 029](029-power-controller.md)).

# ADR 025: A one-word store buffer in the L1D

## Context

The L1D of plan 4.1 ([ADR 022](022-cache-hierarchy-and-coherence.md)) has one port per sram. It read the
tags and all four data ways in the cycle it took a request, also for a store, and a store hit wrote its word
in the next cycle. The data srams were busy with that write, so the next request could not be taken in the
same cycle: a store hit cost two cycles, a load hit one. Measured on 29.11.2026 (`docs/results/soc-caches.json`):
`rt-towers` (stores of a recursive program) needed 27 % more cycles than the core on an ideal one-cycle BRAM,
and the other benchmarks up to 6 %.

## Options

| Option | Pros | Cons |
|---|---|---|
| A. Two-port data srams (one read, one write) | No new logic in the L1D | An FPGA BRAM has two ports, but an ASIC two-port sram is larger and uses more energy per access; the L1I and L2 would differ from the L1D |
| **B. A store reads only the tags; its word is written in the next cycle, or, if that cycle takes a load, kept in a one-word buffer until a cycle without one** | One sram port; a store also stops reading four data ways it never needed (less energy per store) | A load hit to the buffered word must take its bytes from the buffer; an eviction or atomic that needs the line's data must not use data read before the buffered word was written |
| C. A store buffer of several entries in front of the L1D | Hides store misses too | Ordering against snoops and loads becomes a search over the entries; more than this problem needs |

## Decision

Option B (`rtl/cache/l1d.sv`). The buffer holds set, way, word index, byte strobes and the word. It is
written in the first cycle that does not take a load, so it is full only in `M_LOOK`, across back-to-back
load hits:

- a load hit to the buffered word merges the buffered bytes into the word read from the sram;
- a snoop cannot start in `M_LOOK` (that was already so), so it never sees the buffer full;
- an eviction or an atomic that needs the data of a set holding a buffered word goes through `M_REREAD`:
  the buffer is written in that `M_LOOK`, the set is read again in `M_REREAD`, and the lookup runs once more.
  A store miss with a valid victim always takes this path, since a store no longer reads the data.

Two simulation checks (`$error`) state the invariants: a store hit never finds the buffer full, and the
buffer is never full outside `M_LOOK`. The buffered word is repeated over the line and the byte enables pick
its lane (a shifter of the word into the line cost about 3700 LUT6 when the srams are flip-flops).

## Consequences

Measured 30.11.2026 (working tree on `4805898`, `docs/results/l1d-store-buffer.json`, one Sol 2 hart in
`soc_top`, memory answering in the next cycle, 29 benchmarks):

- cycles: geometric mean −1.85 %; `rt-towers` −20.9 % (now 0.5 % above the core on BRAM), `eb-slre`
  −6.2 %, `eb-picojpeg` −3.9 %, `rt-rsort` −3.1 %; worst `rt-memcpy` +0.44 % (the one-cycle re-read on store
  misses); CoreMark/MHz 1.950 → 1.960 (the core on BRAM: 1.961);
- area of the L1D logic with the srams as black boxes (16 KiB, Yosys 0.66, `abc -lut 6`, one run):
  5573 → 5495 LUT6 (within the noise of ABC), 2668 → 2755 flip-flops (the buffer);
- energy: not measured (`make energy` covers the core only). A store now reads the tag sram alone instead of
  the tags and four data ways; the energy of the caches is measured with step 5.

Tests: `test_l1d.py` drives requests back to back as the core does (`stream`): hits one cycle each with
merged bytes, the buffered word of the next victim in its `PutM`, a Recall of a buffered line, random loads and
stores against a byte model. Mutants: `l1d` 24/24.
