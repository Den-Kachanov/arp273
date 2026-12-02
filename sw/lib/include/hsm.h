/* SPDX-License-Identifier: CERN-OHL-S-2.0 */
/* SPDX-FileCopyrightText: 2026 Denys Kachanov */
/* Hart state management in M-mode (plan 6, ADR 029) on the power controller at 0x0300_0000: the calls and
   return codes of the SBI HSM extension (hart_start, hart_stop, hart_suspend, hart_get_status), so that an
   OpenSBI port maps them one to one; and two helpers: hsm_suspend_ctx (a non-retentive suspend that returns
   like setjmp) and hsm_idle (the idle policy). Programs that use it are built with -DSMP -DPM and run on the
   SoC only (Spike has no power controller). */
#ifndef HSM_H
#define HSM_H

#define SBI_SUCCESS               0
#define SBI_ERR_FAILED            (-1)
#define SBI_ERR_NOT_SUPPORTED     (-2)
#define SBI_ERR_INVALID_PARAM     (-3)
#define SBI_ERR_DENIED            (-4)
#define SBI_ERR_INVALID_ADDRESS   (-5)
#define SBI_ERR_ALREADY_AVAILABLE (-6)

/* hart_get_status */
#define HSM_STARTED         0
#define HSM_STOPPED         1
#define HSM_START_PENDING   2
#define HSM_STOP_PENDING    3
#define HSM_SUSPENDED       4
#define HSM_SUSPEND_PENDING 5
#define HSM_RESUME_PENDING  6

/* hart_suspend types */
#define HSM_SUSPEND_RETENTIVE     0x00000000u
#define HSM_SUSPEND_NON_RETENTIVE 0x80000000u

/* the power controller (rtl/soc/pmu.sv) */
#define PMU_BASE        0x03000000ul
#define PMU_DOM(h)      (PMU_BASE + 0x80ul * (h))
#define PMU_TARGET      0x00
#define PMU_STATUS      0x08
#define PMU_WAKE_MASK   0x10
#define PMU_RESUME      0x18
#define PMU_OPAQUE      0x20
#define PMU_CYC_RUN     0x28
#define PMU_CYC_CG      0x30
#define PMU_CYC_RET     0x38
#define PMU_CYC_OFF     0x40
#define PMU_ENTRIES     0x48
#define PMU_LAT_ENTRY   0x50
#define PMU_LAT_EXIT    0x58
#define PMU_SYSCTL      (PMU_BASE + 0xF00ul)
#define PMU_NDOM        (PMU_BASE + 0xF08ul)
#define PMU_RET         2               /* target and state codes: soc_pkg::pwr_state_e */
#define PMU_OFF         3
#define PMU_ST_STATE(s) ((s) & 3)
#define PMU_ST_BUSY     (1ul << 2)
#define PMU_ST_DENY(s)  (((s) >> 3) & 3)
#define PMU_ST_WARM     (1ul << 5)
#define PMU_ST_WAKING   (1ul << 6)

static inline unsigned long pmu_rd(unsigned long hart, unsigned long reg)
{
	return *(volatile unsigned long *)(PMU_DOM(hart) + reg);
}

static inline void pmu_wr(unsigned long hart, unsigned long reg, unsigned long v)
{
	*(volatile unsigned long *)(PMU_DOM(hart) + reg) = v;
}

static inline unsigned long hsm_hartid(void)
{
	unsigned long id;
	__asm__ volatile("csrr %0, mhartid" : "=r"(id));
	return id;
}

long hart_start(unsigned long hartid, unsigned long start_addr, unsigned long opaque);
long hart_stop(void);
long hart_suspend(unsigned int type, unsigned long resume_addr, unsigned long opaque);
long hart_get_status(unsigned long hartid);

/* Start address for hart_start: sets the hart's stack (as crt0 does) and calls the function given as opaque,
   void fn(unsigned long hartid); if it returns, the hart stops (hart_stop) */
void hsm_entry(void);

/* A non-retentive suspend (OFF) woken by the interrupts enabled in mie, that returns 0 like setjmp: the
   callee-saved registers, sp, ra, gp, tp and mtvec, mie, mstatus, mscratch are kept in memory and restored
   after the warm boot. Returns a negative SBI error if the suspend was refused or interrupted before it. */
long hsm_suspend_ctx(void);

/* The idle policy: the hart expects no work for `cycles` cycles (until its next timer event, which must be
   enabled in mie); it takes the deepest state that pays off: OFF (through hsm_suspend_ctx), RETENTION, or a
   plain WFI (CLOCK_GATED). Returns the state used (0 WFI, PMU_RET, PMU_OFF). The break-evens are the estimate
   of plan 6 (scripts/power_states.py, docs/results/power-states.json, sky130 tt_025C_1v80, a full dirty L1D:
   the conservative case; ADR 029): RETENTION beats CLOCK_GATED from HSM_BREAK_EVEN_RET idle cycles, OFF beats
   RETENTION from HSM_BREAK_EVEN_OFF. The entry, exit and refill costs are inside them */
#define HSM_BREAK_EVEN_RET 9054ul         /* 2026-12-01, tt_025C_1v80; tt_100C_1v80: 8 168 */
#define HSM_BREAK_EVEN_OFF 11950000ul     /* 2026-12-01, fc8ff5e, tt_025C_1v80; tt_100C_1v80: 38 116 */
unsigned long hsm_idle(unsigned long cycles);

#endif
