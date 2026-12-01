/* SPDX-License-Identifier: CERN-OHL-S-2.0 */
/* SPDX-FileCopyrightText: 2026 Denys Kachanov */
/* Retentive suspend (RETENTION, plan 6): every secondary hart suspends 3 times, woken each time by hart 0's
   software interrupt; values it keeps in callee-saved registers across the calls must survive. Hart 0 sees
   each one SUSPENDED and in RETENTION before it wakes it, and finally suspends itself until its own timer.
   Self-checking (exit code 0, else the number of the failed check). SoC only (-DSMP -DPM) */
#include "pm.h"

volatile long pm_error;
volatile unsigned long flag[HARTS], entries[HARTS];

void secondary(unsigned long h)
{
	unsigned long a = h * 3 + 1, b = a * 7, c = b ^ 0x55;
	set_mie(MIE_MSIE);
	for (int r = 0; r < 3; r++) {
		flag[h] = 2 * r + 1;
		CHECK(hart_suspend(HSM_SUSPEND_RETENTIVE, 0, 0) == SBI_SUCCESS, 10 + r);
		CLINT_MSIP(h) = 0;
		WAIT(!(mip() & MIP_MSIP), 20);
		__asm__ volatile("" : "+r"(a), "+r"(b), "+r"(c));
		flag[h] = 2 * r + 2;
	}
	CHECK(a == h * 3 + 1 && b == a * 7 && c == (b ^ 0x55), 30);
	CHECK(hart_get_status(h) == HSM_STARTED, 31);
	entries[h] = pmu_rd(h, PMU_ENTRIES);         /* read here: a hart started by hart_start stops after this */
	flag[h] = 100;
}

int main(void)
{
	pm_start_secondaries(secondary);
	for (int r = 0; r < 3; r++)
		for (unsigned long h = 1; h < HARTS; h++) {
			WAIT(flag[h] == (unsigned long)(2 * r + 1), 40);
			WAIT(hart_get_status(h) == HSM_SUSPENDED, 41);
			CHECK(PMU_ST_STATE(pmu_rd(h, PMU_STATUS)) == PMU_RET, 42);
			CLINT_MSIP(h) = 1;
			WAIT(flag[h] == (unsigned long)(2 * r + 2), 43);
		}
	for (unsigned long h = 1; h < HARTS; h++) {
		WAIT(flag[h] == 100, 50);
		CHECK(entries[h] == 3, 51);
	}
	/* hart 0 itself, woken by its timer */
	set_mie(MIE_MTIE);
	unsigned long until = CLINT_MTIME + 3000;
	CLINT_MTIMECMP(0) = until;
	CHECK(hart_suspend(HSM_SUSPEND_RETENTIVE, 0, 0) == SBI_SUCCESS, 60);
	CHECK(CLINT_MTIME >= until, 61);
	CHECK(pmu_rd(0, PMU_ENTRIES) == 1, 62);
	CHECK(pmu_rd(0, PMU_CYC_RET) > 1000, 63);
	CLINT_MTIMECMP(0) = ~0ul;
	set_mie(0);
	/* a suspend with nothing enabled to wake it is refused */
	CHECK(hart_suspend(HSM_SUSPEND_RETENTIVE, 0, 0) == SBI_ERR_INVALID_PARAM, 64);
	return (int)pm_error;
}
