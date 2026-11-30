# Step 8: Two Sol on the FPGA with CoreMark — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The `fpga` configuration (2 Sol, caches, the SoC edge) runs on the board: a program loaded over the
UART, CoreMark with the right CRCs, CoreMark/MHz and the clock measured on the board.

**Architecture:** A board top in `fpga/<board>/` wraps `soc_top` with the board's clock, reset, DRAM controller
(AXI4 slave) and pins. Everything board-specific lives in that folder; the RTL is unchanged except the
`clk_gate` FPGA branch.

**Tech Stack:** depends on the board (author's decision, Task 0): Arty A7-100T → Vivado, MIG DDR3L controller;
ULX3S (ECP5-85F) → Yosys + nextpnr-ecp5 + ecppack, SDR SDRAM (not DDR) through an own controller or LiteDRAM.

**Spec:** [ADR 019](../../adr/019-soc-architecture.md) (configurations), [docs/design/caches-power.md](../caches-power.md) ("How each platform shows the states"); builds on [7](7-soc-edge.md).

## Global Constraints

The Global Constraints of [plan 4.1](4.1-caches-one-core.md#global-constraints) apply, plus:
- Generated vendor IP (MIG output, LiteDRAM output) is not committed; the script that generates it is, with its
  version; licences of anything vendored go to `THIRD_PARTY.md`.
- Numbers from the board (Fmax, utilization, CoreMark/MHz) only with date, commit hash, tool version.

## Review Focus

1. **Reset release** synchronous to the generated clock and held until the PLL/MMCM locks and the DRAM
   controller calibrates (`fpga/<board>/README.md`, checked on the board: the boot ROM banner appears every
   power-up, 10 times in a row).
2. **Clock-domain crossing to the DRAM controller** (its user clock differs from the SoC clock): an asynchronous
   FIFO pair with its own test (`test_axi_cdc.py`), or one clock for both if the controller allows.
3. **`clk_gate` on the FPGA**: a `BUFGCE` per core is fine; fine-grained gates are not used on the FPGA (enables
   only) — check the synthesis log for gated-clock warnings.
4. **Cache sizes vs block RAM**: the `fpga` configuration must leave margin for the GPU of stage 3; report the
   block RAM left.
5. **CoreMark timing source**: the board's cycle count from `mcycle` and the wall-clock from `mtime` agree with
   the clock frequency within 1 %.

---

### Task 0 (author): choose the board

- [ ] Choose from the synthesis numbers of `make synth` / `area.py` for the `fpga` configuration (LUTs, flip-flops,
  block RAM of 2 Sol + L1s + L2) and record it in a new ADR (board, toolchain, memory, clock target).

### Task 1: The `fpga` configuration of the SoC

**Files:**
- Create: `rtl/soc/configs.json` (`full`, `fpga`: `NHARTS`, cache sizes, `NBANKS`, `RESET_PC`) read by the
  Makefile and the tests as `rtl/sol/configs.json` is
- Modify: `Makefile` (`SOC_CONFIG=full|fpga`)

- [ ] **Step 1:** test that both configurations build and pass `make regress CORE=soc` in simulation. **Step 2:**
  commit — `SoC configurations: full and fpga`.

### Task 2: Board top, clock, reset, pins

**Files:**
- Create: `fpga/<board>/top.sv`, `fpga/<board>/constraints.(xdc|lpf)`, `fpga/<board>/README.md`
- Create: `rtl/soc/rst_sync.sv`; Test: `tb/unit/test_rst_sync.py`

- [ ] **Step 1–4:** `rst_sync` test (two-flop release, held while `locked = 0`) FAIL → implement → PASS; the board
  top lints with the vendor primitives stubbed (`fpga/<board>/stubs.sv`).
- [ ] **Step 5: Commit** — `fpga/<board>: top, clock, reset synchronizer, pins`.

### Task 3: DRAM

**Files:**
- Create: `fpga/<board>/dram/` (generation script for MIG or LiteDRAM; or `rtl/soc/sdram_ctrl.sv` with its tests
  if an own SDRAM controller is chosen for the ULX3S), `rtl/soc/axi_cdc.sv` if the clocks differ, with
  `tb/unit/test_axi_cdc.py`

- [ ] **Step 1–4:** CDC test FAIL → implement → PASS; a memory test program `sw/fpga/memtest.c` (walking ones,
  address-in-address, random with a seed) passes in simulation against the controller's model if the vendor
  supplies one, else against the harness DRAM.
- [ ] **Step 5: Commit** — `fpga/<board>: DRAM controller, clock crossing`.

### Task 4: Build scripts and reports

**Files:**
- Create: `fpga/<board>/build.tcl` or `fpga/<board>/Makefile` (synthesis, place and route, bitstream), `make fpga`
  and `make fpga-prog` in the top Makefile
- Create: `docs/results/fpga-<board>.json` (utilization, Fmax from the timing report, tool version, date, commit)

- [ ] **Step 1: Run** the build; timing met at the target clock, or lower the clock and record why (critical path
  from the report).
- [ ] **Step 2: Commit** — `make fpga: build for <board>, utilization and timing recorded`.

### Task 5: Bring-up and CoreMark on the board

- [ ] **Step 1:** program the board; the boot ROM banner on the UART (Review Focus 1).
- [ ] **Step 2:** `scripts/load.py` loads `sw/fpga/memtest.c`; pass.
- [ ] **Step 3:** load `fib`, `mbench`, `sw/smp/counter.c` (2 harts); outputs equal the simulation's.
- [ ] **Step 4:** load CoreMark (`ITERATIONS` for ≥ 10 s); CRCs correct; CoreMark/MHz from `mcycle`, cross-checked
  with `mtime` (Review Focus 5); record in `docs/results/fpga-<board>.json` and the README.
- [ ] **Step 5:** an ILA (Vivado) or a signal tap through GPIO (ECP5) on the L2 line port for debugging, kept in a
  build option, off by default.
- [ ] **Step 6: Commit** — `CoreMark on the FPGA: <n> CoreMark/MHz at <f> MHz (measured)`.
