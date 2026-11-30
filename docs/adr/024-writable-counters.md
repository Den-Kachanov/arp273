# ADR 024: Writable mcycle and minstret

## Context

[ADR 014](014-csr-and-exceptions.md) made `mcycle` and `minstret` read-only as a simplification: a write
was accepted and ignored. The privileged specification makes both writable, `rv64mi-p-instret_overflow`
checks it (it was skipped), and RISCOF will check it too. A program may also reset the counters
before it measures itself.

The test fixes the semantics: after `csrwi minstret, 0` the next `csrr a0, minstret` reads 0. The
instruction that writes `minstret` is not counted: the write takes the place of its increment. Spike
does the same, and does the same for `mcycle`.

## Options

| Option | Pros | Cons |
|---|---|---|
| **A. The CSR unit sends the write to `perf_counters` (a write enable per counter and a 64-bit value); the written value replaces the count of that cycle** | The counters stay in one place; the write happens in WB with the other CSR writes; matches the test and Spike | A 64-bit mux in front of each of the two counters |
| B. Keep the counters in the CSR unit | One module fewer between them | The stall and flush counters stay in `perf_counters`, so the counters would be split over two modules |
| C. Keep writes ignored | No logic | Not the specification; RISCOF fails |

## Decision

Option A. `csr` outputs `cnt_wr_o = {minstret, mcycle}` and `cnt_wdata_o`. With XLEN = 32,
`mcycleh` and `minstreth` write the high half and keep the low half. As for every CSR write, nothing is
written when the instruction traps. The single-cycle reference core has no CSR instructions and ties the
write port to 0.

## Consequences

- `rv64mi-p-instret_overflow` passes: riscv-tests 100/100, 3 skipped (30.11.2026, working tree on
  `4805898`).
- Area (Yosys 0.66, `abc -lut 6`, XLEN = 64, one run, 30.11.2026, working tree on `4805898`):
  `perf_counters` 308 → 348 LUT6, `csr` 649 → 729 LUT6.
- Tests: `test_perf_counters.test_write_replaces_count`, `test_csr.test_counters_writable` (also with
  random memory stalls). Mutants: `perf_counters` 12/12, the new `csr` mutants 4/4.
- The XLEN = 32 high-half writes are covered by the lint and the XLEN = 32 builds only, not by a test of
  their own.
