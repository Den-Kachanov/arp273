Update: the power controller, RETENTION and OFF are built, with the measured latencies and the leakage estimate ([ADR 029](029-power-controller.md)).
Update: clock gating is built and measured: gates from the register enables and the core clock stopped in WFI ([ADR 028](028-clock-gating.md)).

# ADR 023: Power management: four states per domain, a power controller with handshakes, clock gating

## Context

The author's goal is energy × time first. `make energy` (ADR 016) says that clocking is about half of Sol's
energy, so clock gating is the largest saving our tools can measure. The author also wants the deeper
states (retention, power-off) designed in from the start for every CPU and GPU core, because they touch
the cache protocol (a sleeping core must still answer the directory, or leave it) and are expensive to add
later. The full design is in [docs/design/caches-power.md](../design/caches-power.md).

Industry practice is layered: the OS chooses *when* (PSCI on ARM, `MWAIT` hints on Intel, SBI HSM on
RISC-V), firmware runs *how* (ARM SCP, Intel PCU, NVIDIA's PMU, OpenSBI on RISC-V), per-domain hardware
does handshakes and isolation (ARM PPU with P-/Q-channels), and fine-grained clock gating is automatic.

## Options

| Question | Options | Chosen |
|---|---|---|
| Control | **central controller + handshake per domain + software policy**; autonomous hardware policy; ISA only (a CSR per hart) | **the controller**, plus automatic clock gating for the shallow part: deep states are software's decision, each transition a verifiable sequence; an OFF core could not wake itself under the ISA-only option |
| Firmware | a separate microcontroller; **M-mode on the harts** | **M-mode**, as OpenSBI: a microcontroller is too much at this size; the register interface allows one later |
| Software interface | own; **SBI HSM semantics** | **SBI HSM** (`hart_start`, `hart_stop`, `hart_suspend` retentive / non-retentive): Linux from the reserve would work unchanged |
| States | RUN + clock gating only; **RUN, CLOCK_GATED, RETENTION, OFF** | **four**, the same in Intel (C0, C1, C6), ARM (run, WFI, retention, off) and SBI HSM |
| Coherence while asleep | wake on a snoop; **L1 clock keeps running in CLOCK_GATED**; leave the directory in deeper states | **both**: CLOCK_GATED keeps the L1 snooped (as ARM cores in WFI); RETENTION and OFF clean the L1D and send `Offline` |
| DVFS | yes; **no** | **no**: neither the FPGA nor the sky130 flow can change the voltage |

## Decision

- Domains: each CPU core with its L1s, each Proxima core, the GPU front end, each L2 bank; always on: the
  power controller, CLINT, PLIC, interconnect, DRAM bridge, UART.
- `rtl/soc/pmu.sv` at `0x0300_0000`: per domain `target`, `status`, `wake_mask`, `resume_addr`, cycle
  counters per state and per transition; a handshake `pwr_req` / `pwr_accept` / `pwr_deny` / `active`.
- CLOCK_GATED on `WFI` automatically; RETENTION and OFF on request through `hsm.c`, with the L1D flush
  engine (`PutM`/`PutS` per line, then `Offline` to each bank) and isolation (`rtl/common/iso.sv`).
- One clock-gate cell (`rtl/common/clk_gate.sv`): ICG on the ASIC, clock enable / `BUFGCE` on the FPGA; the
  structure check allows gated clocks only from it.
- In simulation an OFF domain drives random values behind its isolation cells (poison), so a missing
  isolation fails the tests.

## Consequences

- **What can be measured:** clock gating, with `make energy` before and after (its ADR records the
  numbers). **What cannot:** the leakage saved by RETENTION and OFF. The FPGA has no power domains and the
  sky130 flow (OpenLane 2) has no multi-domain (UPF) flow yet; `make energy` gets a leakage *estimate* from
  the liberty cell leakage and the cycles per state, with the retention fraction stated as an assumption.
  On 130 nm leakage is small next to switching, so these states show little here; their value is the
  architecture, which matters on modern nodes.
- **The cache protocol carries the cost:** `Offline`/`Online` messages, reservations cleared on `Offline`,
  a flush engine in the L1D (also used by `cbo.flush` later).
- **Software:** `crt0` gets a warm-boot path; a parameter chooses whether secondary harts start in RUN (as
  now) or in OFF, started by `hart_start`.
- **Verification:** unit tests of every transition and of deny and wake during a transition; the random
  coherence tester with sleeping agents; poison checks in every SoC test; `sw/pm/` programs; mutation
  tests.
- Updates ADR 019, which planned clock gating with the caches but no deeper states.
