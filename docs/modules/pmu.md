# Power controller (`rtl/soc/pmu.sv`)

The always-on controller of the power domains (plan 6, [ADR 029](../adr/029-power-controller.md),
[ADR 023](../adr/023-power-management.md), [design](../design/caches-power.md) Part 2). `soc_top` maps it at
`0x0300_0000`–`0x0300_0FFF`; each hart (its core, L1I and L1D) is one domain. CLOCK_GATED is the hart's own
`WFI` clock gate ([ADR 028](../adr/028-clock-gating.md)); the controller sees it (`sleep_i`) and counts it.
RETENTION and OFF are asked for by software and run here.

![Power states](../img/power-states.svg)

## Registers

64 bits each; with XLEN = 32 the high word is at `+4`. Domain `d` at `0x80·d`:

| Offset | Register | Access |
|---|---|---|
| `0x00` | `target`: write 2 (RETENTION) or 3 (OFF), the codes of `soc_pkg::pwr_state_e`: entered at the domain's next `WFI`. Refused (target stays 0, `status.deny` = 2) when it would leave no domain able to wake: the domain's `wake_mask` is 0 and no other domain runs, unless system suspend is allowed. Write 0: a sleeping domain wakes (`hart_start`), an entering one wakes as soon as it is asleep, a running one forgets its pending target. Other values are ignored | read/write |
| `0x08` | `status`: `[1:0]` state, `[2]` busy (not in RUN), `[4:3]` the last deny (0 none, 1 the domain: an interrupt came during its flush, 2 the last-hart rule), `[5]` warm (woke from OFF; cleared at the next entry), `[6]` waking | read |
| `0x10` | `wake_mask`: bits 3, 7, 11 (MSIP, MTIP, MEIP, as in `mie`): the lines that wake the domain from a deep state | read/write |
| `0x18` | `resume_addr`, `0x20` `opaque`: for software (the warm boot jumps to `resume_addr` with `a1` = `opaque`) | read/write |
| `0x28`–`0x40` | cycles in RUN, CLOCK_GATED, RETENTION, OFF (a transition counts as RUN); their sum is the cycles since the reset | read |
| `0x48` | deep entries; `0x50` the last entry latency (request to accept); `0x58` the last exit latency (wake to RUN) | read |
| `0xF00` | system control: bit 0, system suspend allowed (lifts the last-hart rule) | read/write |
| `0xF08` | `NDOM` | read |

Port: the data-port protocol of the cores, as the [CLINT](clint.md) and the [L2 control block](l2_ctrl.md):
always ready, the response one cycle later, writes by byte strobe, other addresses read 0.

## Sequences

One FSM per domain:

| State | Controls | Leaves |
|---|---|---|
| RUN | everything on; reported as CLOCK_GATED while `sleep_i` | `target` deep and `sleep_i`: ENTER |
| ENTER | `pwr_req_o` | `pwr_accept_i`: ISO (`target` cleared, one entry counted); `pwr_deny_i`: RUN (`deny` = 1) |
| ISO | isolation on, clocks still running | next cycle: SLEEP |
| SLEEP | clocks off; OFF: both resets held | a line of `wake_mask`, a `target` write of 0, or a wake asked for while entering: WAKE |
| WAKE | clocks on, still isolated; OFF: 2 cycles of reset with the clocks running, RETENTION: 1 cycle | ONLINE |
| ONLINE | isolation off, `online_req_o`; the core still stopped (RETENTION) or held in reset (OFF) | `online_done_i`: RUN (`warm` after OFF) |

The domain side (in `soc_top`): on `pwr_req` the L1D flushes every line and sends `Offline` to every bank
([l1d](l1d.md#leaving-the-directory)); the domain accepts when that is done and the core still sleeps, and denies
when an interrupt enabled in the core's `mie` came first (the L1D stops between lines or, after `Offline`, rejoins
with `Online`). The handshake is Q-channel-like: the domain does the same for RETENTION and OFF; the difference
(reset or not) is only here. On accept the L1I is invalidated. Every output of the domain passes
[`dom_out`](soc_top.md#power-domains): poison in simulation, then an `iso` cell.

In simulation (`ifndef SYNTHESIS`, after the first reset) it is an error if a domain has a clock stopped without
isolation, is in reset without isolation, has a core clock without its L1 clock, or answers a request that was
not made.

| Parameter | Default | Meaning |
|---|---|---|
| `NDOM` | 2 | domains (1–30) |
| `START_OFF` | 0 | bit `d`: domain `d` leaves the reset in OFF (with `wake_mask` 0: stopped, until `hart_start`) |

## Software

`sw/lib/hsm.c` (`hsm.h`): `hart_start`, `hart_stop`, `hart_suspend`, `hart_get_status` with the arguments and
return codes of the SBI HSM extension, so that an OpenSBI port maps them one to one. `hart_get_status` maps the
state, `busy`, `waking` and `wake_mask` (OFF with a zero mask is STOPPED, with one SUSPENDED). The warm boot is in
`sw/crt0.S` (`-DPM`): a hart whose status says warm jumps to `resume_addr` with `a0` = hartid, `a1` = `opaque`.
Helpers: `hsm_entry` (a start address that sets the stack and calls the C function in `opaque`),
`hsm_suspend_ctx` (a non-retentive suspend that returns 0 like `setjmp`), `hsm_idle` (the idle policy).

## Testing

- `tb/unit/test_pmu.py` (two domains modelled in the test, XLEN 64 and 32, `START_OFF` 0 and 2): every edge of
  the state graph with the controls of each step, a deny, a wake asked for while entering, wakes by an enabled
  line only and by a target write, target writes in every state, the last-hart rule (also with the other
  domain's stop pending) and system suspend, the counters (their sum is the cycle count), the latencies, the
  register map. Mutation check: `scripts/mutants/pmu.py` (23).
- In the SoC: `tb/unit/test_pmu_soc.py` and `make pm` ([soc_top](soc_top.md#power-domains)).
