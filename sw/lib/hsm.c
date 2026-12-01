/* SPDX-License-Identifier: CERN-OHL-S-2.0 */
/* SPDX-FileCopyrightText: 2026 Denys Kachanov */
/* Hart state management in M-mode on the power controller (plan 6, ADR 029); see hsm.h. A deep state is asked
   for by writing the hart's target and executing WFI: the controller takes the hart down while it sleeps
   there. The controller refuses a stop that would leave no hart able to wake (target reads back 0). */
#include "hsm.h"

#define MIE_WAKE ((1ul << 3) | (1ul << 7) | (1ul << 11))     /* MSIE, MTIE, MEIE: the pmu's wake_mask bits */

static unsigned long ndom(void)
{
	return *(volatile unsigned long *)PMU_NDOM;
}

static unsigned long mie_wake(void)
{
	unsigned long m;
	__asm__ volatile("csrr %0, mie" : "=r"(m));
	return m & MIE_WAKE;
}

long hart_get_status(unsigned long hartid)
{
	if (hartid >= ndom())
		return SBI_ERR_INVALID_PARAM;
	unsigned long s = pmu_rd(hartid, PMU_STATUS);
	unsigned long st = PMU_ST_STATE(s);
	int stopped = pmu_rd(hartid, PMU_WAKE_MASK) == 0;     /* OFF without a wake line: hart_stop */
	if (st == PMU_RET || st == PMU_OFF) {
		if (s & PMU_ST_WAKING)
			return (st == PMU_OFF && stopped) ? HSM_START_PENDING : HSM_RESUME_PENDING;
		return (st == PMU_OFF && stopped) ? HSM_STOPPED : HSM_SUSPENDED;
	}
	if (s & PMU_ST_BUSY)                                  /* entering */
		return (pmu_rd(hartid, PMU_TARGET) == PMU_OFF && stopped) ? HSM_STOP_PENDING : HSM_SUSPEND_PENDING;
	return HSM_STARTED;
}

long hart_start(unsigned long hartid, unsigned long start_addr, unsigned long opaque)
{
	if (hartid >= ndom())
		return SBI_ERR_INVALID_PARAM;
	if (hart_get_status(hartid) != HSM_STOPPED)
		return SBI_ERR_ALREADY_AVAILABLE;
	pmu_wr(hartid, PMU_RESUME, start_addr);
	pmu_wr(hartid, PMU_OPAQUE, opaque);
	pmu_wr(hartid, PMU_TARGET, 0);                        /* wake: the hart boots warm at start_addr */
	return SBI_SUCCESS;
}

long hart_stop(void)
{
	unsigned long me = hsm_hartid();
	__asm__ volatile("csrw mie, zero");                   /* nothing may wake a stopped hart but hart_start */
	pmu_wr(me, PMU_WAKE_MASK, 0);
	for (;;) {
		pmu_wr(me, PMU_TARGET, PMU_OFF);
		if (pmu_rd(me, PMU_TARGET) != PMU_OFF)
			return SBI_ERR_FAILED;                        /* the last hart: refused */
		__asm__ volatile("wfi");                          /* the pmu takes the hart down here */
	}
}

long hart_suspend(unsigned int type, unsigned long resume_addr, unsigned long opaque)
{
	unsigned long me = hsm_hartid();
	unsigned long wake = mie_wake();
	unsigned long target;
	if (type == HSM_SUSPEND_RETENTIVE)
		target = PMU_RET;
	else if (type == HSM_SUSPEND_NON_RETENTIVE)
		target = PMU_OFF;
	else
		return SBI_ERR_INVALID_PARAM;
	if (wake == 0)
		return SBI_ERR_INVALID_PARAM;                     /* nothing could wake it */
	pmu_wr(me, PMU_WAKE_MASK, wake);
	if (target == PMU_OFF) {
		pmu_wr(me, PMU_RESUME, resume_addr);
		pmu_wr(me, PMU_OPAQUE, opaque);
	}
	pmu_wr(me, PMU_TARGET, target);
	if (pmu_rd(me, PMU_TARGET) != target)
		return SBI_ERR_FAILED;
	__asm__ volatile("wfi");
	/* RETENTION: woken, continues here. OFF: here only if an interrupt came before the power-down (the
	   domain denied); the pending target is dropped */
	pmu_wr(me, PMU_TARGET, 0);
	return target == PMU_RET ? SBI_SUCCESS : SBI_ERR_FAILED;
}

unsigned long hsm_idle(unsigned long cycles)
{
	if (cycles > HSM_BREAK_EVEN_OFF && hsm_suspend_ctx() == 0)
		return PMU_OFF;
	if (cycles > HSM_BREAK_EVEN_RET && hart_suspend(HSM_SUSPEND_RETENTIVE, 0, 0) == SBI_SUCCESS)
		return PMU_RET;
	__asm__ volatile("wfi");
	return 0;
}
