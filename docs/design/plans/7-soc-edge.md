# Step 7: The SoC edge — AXI4, AXI-Lite, UART, PLIC, GPIO, boot ROM — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The SoC talks to DRAM over AXI4 and to its peripherals over AXI-Lite, has a 16550-compatible UART,
a PLIC, GPIO and a boot ROM that loads a program over the UART — everything the FPGA needs — with bus errors
reported to the core as access faults.

**Architecture:** Each L2 bank's line port goes through an AXI4 master bridge (64-bit data, 8-beat INCR
bursts); the `io` path is decoded into internal always-on registers (CLINT, PMU, L2 control) and an AXI-Lite
master for UART, GPIO and PLIC; the boot ROM is read on the `io` path (uncached fetch in L1I). The harness
models an AXI4 DRAM and the UART pins.

**Tech Stack:** as step 4.1; `pyserial` for the host loader (BSD-3-Clause, `requirements.txt`, `THIRD_PARTY.md`).

**Spec:** [ADR 019](../../adr/019-soc-architecture.md) (SoC edge, address map), [docs/design/caches-power.md](../caches-power.md); builds on [6](6-power-controller.md).

## Global Constraints

The Global Constraints of [plan 4.1](4.1-caches-one-core.md#global-constraints) apply, plus:
- Register layouts compatible with what Spike models at the same addresses (ns16550 at `0x1000_0000`, PLIC at
  `0x0C00_0000`), so programs run on both.
- AXI: every channel valid/ready, no valid depending combinationally on ready (AXI rule), `xRESP` checked.

## Review Focus

1. **An AXI `SLVERR`/`DECERR` on a cache line fill** must become an access fault on the instruction or load
   that caused it, not a hang or silent data (`test_soc_edge.py::test_decerr_on_fill_is_load_fault`).
2. **Store to an unmapped I/O address** (a hole in the map): store access fault, mcause 7
   (`test_soc_edge.py::test_store_to_hole_faults`).
3. **UART RX overrun** (bytes faster than software reads): the overrun bit in LSR is set and the loader
   rejects the image by its CRC (`test_uart.py::test_overrun_sets_lsr_oe`, `test_boot.py::test_bad_crc_rejected`).
4. **PLIC claim by two harts for one source**: only one gets the ID, the other gets 0
   (`test_plic.py::test_two_contexts_claim_once`).
5. **Fetch from the boot ROM then jump to RAM**: the L1I must not keep ROM words as if cacheable
   (`test_boot.py::test_boot_to_ram`).

---

### Task 1: Error responses and access faults in the core

**Files:**
- Modify: `rtl/sol/core_pipe.sv`, `rtl/common/csr.sv` (inputs `imem_rsp_err_i`, `dmem_rsp_err_i`; exceptions
  1 instruction access fault, 5 load access fault, 7 store/AMO access fault, `mtval` = the address, taken in WB
  as other exceptions)
- Modify: `rtl/cache/l1i.sv`, `rtl/cache/l1d.sv` (pass `gnt.err` and the `io` response error to the core;
  a line filled with `err` is not kept)
- Test: `tb/unit/test_core.py` (`test_load_access_fault`, `test_store_access_fault`, `test_fetch_access_fault`),
  `tb/unit/test_l1d.py` (`test_err_fill_not_cached`)

- [ ] **Step 1–4:** tests (FAIL), implement, run (PASS); `make riscv-tests CORE=soc` unchanged.
- [ ] **Step 5: Commit** — `Access faults from error responses (mcause 1, 5, 7)`.

### Task 2: AXI4 master bridge for the line ports

**Files:**
- Create: `rtl/soc/axi4_line_bridge.sv`; Create: `tb/unit/axi.py` (AXI4 and AXI-Lite slave models with random
  ready/valid delays and injectable `xRESP`); Test: `tb/unit/test_axi4_line_bridge.py`

**Interfaces:**
- Produces: `axi4_line_bridge #(ID = 0)`: the line port of `l2_bank` in; AXI4 master out with `AXDATA = 64`,
  `ARLEN/AWLEN = 7`, `ARSIZE/AWSIZE = 3`, `INCR`, one ID per bank; read data assembled to a line; `RRESP`/`BRESP`
  ≠ OKAY → `err` on the line response.
- Modify: `rtl/cache/l2_bank.sv` line response gets `mem_rsp_err_i` → `gnt.err`.

- [ ] **Step 1–4:** tests `test_read_burst_assembles_line`, `test_write_burst`, `test_backpressure_each_channel`,
  `test_slverr_reported` (FAIL), implement, run (PASS).
- [ ] **Step 5: Commit** — `AXI4 master bridge for the L2 line ports`.

### Task 3: The I/O decode and the AXI-Lite master

**Files:**
- Create: `rtl/soc/io_decode.sv` (address → CLINT, PMU, L2 control, boot ROM, AXI-Lite; a hole answers `err`)
- Create: `rtl/soc/axil_master.sv`, `rtl/soc/axil_xbar.sv` (one master, N slaves by address)
- Modify: `rtl/soc/soc_top.sv` (ports `m_axi_*` per bank or merged by `line_arb` → one AXI4, and the AXI-Lite
  slave side internal; parameter `EXT_AXIL` for GPU registers later)
- Test: `tb/unit/test_io_decode.py`, `tb/unit/test_axil.py`

**Interfaces:**
- Produces: map as ADR 019 plus `0x0300_0000` PMU, `0x0300_1000` L2 control; holes answer `err`.

- [ ] **Step 1–4:** tests (`test_each_region_routed`, `test_hole_errors`, `test_axil_backpressure`) FAIL,
  implement, PASS. **Step 5: Commit** — `I/O decode, AXI-Lite master and crossbar`.

### Task 4: UART (16550 subset)

**Files:**
- Create: `rtl/soc/uart.sv` (AXI-Lite slave; registers RBR/THR 0, IER 1, IIR/FCR 2, LCR 3, LSR 5 with DR, OE,
  THRE, TEMT; divisor latch DLL/DLM with LCR.DLAB; 16-byte TX and RX FIFOs; 8N1; interrupt on RX data and THR
  empty) ; Test: `tb/unit/test_uart.py`
- Modify: `sw/lib/printf.c` (wait for `LSR.THRE` before each write — Spike's ns16550 also sets THRE, so the
  same binary runs on both)

- [ ] **Step 1–4:** tests (`test_tx_bits_at_divisor`, `test_rx_bytes`, `test_overrun_sets_lsr_oe`,
  `test_irq_on_rx`) FAIL, implement, PASS; `make regress CORE=soc` still matches Spike (UART output equal).
- [ ] **Step 5: Commit** — `UART: 16550 subset with FIFOs`.

### Task 5: PLIC

**Files:**
- Create: `rtl/soc/plic.sv` (`NSRC` sources, priority 0–7, pending, enable per context, threshold,
  claim/complete; one M-mode context per hart; layout of the SiFive/QEMU `virt` PLIC: priority `0x0 + 4·s`,
  pending `0x1000`, enable `0x2000 + 0x80·c`, threshold `0x20_0000 + 0x1000·c`, claim `+4`); sources:
  1 = UART, 2 = GPU done (tied 0 until stage 3)
- Modify: `rtl/soc/soc_top.sv` (`irq_meip` from the PLIC instead of the port)
- Create: `sw/irq/uart_irq.c` (an RX interrupt echoes bytes; on Spike and on the SoC)
- Test: `tb/unit/test_plic.py`

- [ ] **Step 1–4:** tests (`test_priority_and_threshold`, `test_two_contexts_claim_once`,
  `test_complete_rearms`) FAIL, implement, PASS; `make irq CORE=soc` PASS.
- [ ] **Step 5: Commit** — `PLIC (virt layout), MEIP from the UART`.

### Task 6: GPIO, boot ROM, the UART loader

**Files:**
- Create: `rtl/soc/gpio.sv` (out, in with a two-flop synchronizer, direction), `rtl/soc/bootrom.sv` (ROM from a
  hex file, parameter `ROM_HEX`), `sw/boot/boot.S`, `sw/boot/loader.c` (protocol: magic `"ARP1"`, load address,
  length, CRC-32 of the data, data; on success `FENCE.I` and jump; on failure prints `E` and waits again),
  `scripts/load.py` (host side, `pyserial`)
- Modify: `rtl/cache/l1i.sv` (uncached fetch from non-cacheable addresses through an `io` port, one word, not
  kept), `rtl/soc/soc_top.sv` (`RESET_PC` default `0x0000_0000` in the `fpga` configuration, `0x8000_0000` in
  simulation as today)
- Modify: `tb/soc/main.cpp` (UART RX fed from a file `UART_IN`, TX to stdout)
- Test: `tb/unit/test_gpio.py`, `tb/unit/test_boot.py` (`test_boot_to_ram`, `test_bad_crc_rejected`)

- [ ] **Step 1–4:** tests FAIL, implement, PASS; end to end in the harness: boot ROM → loader → `fib` from the
  UART file → `tohost` 0.
- [ ] **Step 5: Commit** — `Boot ROM with a UART loader, GPIO, uncached fetch`.

### Task 7: The harness on AXI, regressions, documents

**Files:**
- Modify: `tb/soc/main.cpp` (AXI4 DRAM model with `MEM_LAT`/`MEM_STALL`, AXI-Lite inside the RTL)
- Create: `docs/modules/axi4_line_bridge.md`, `uart.md`, `plic.md`, `io_decode.md`, `bootrom.md`;
  `docs/img/soc.svg` updated; `docs/spec.md` (address map, peripherals); a new ADR for the SoC edge choices
  (AXI data width, burst shape, the decode, UART and PLIC compatibility)

- [ ] **Step 1: Run** `make regress CORE=soc`, `make riscv-tests CORE=soc`, `make smp`, `make irq CORE=soc`,
  `make pm`, `make coremark CORE=soc`, `make litmus` — all PASS.
- [ ] **Step 2: Measure** cycles of CoreMark through AXI at the same `MEM_LAT` as step 4.1 (the bridge's cost);
  record with date and commit hash.
- [ ] **Step 3: Write** the documents. **Step 4: Run** `make lint struct unit spdx` — OK.
- [ ] **Step 5: Commit** — `SoC edge: AXI4 to DRAM, AXI-Lite peripherals, UART, PLIC, GPIO, boot ROM`.
