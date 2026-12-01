/* SPDX-License-Identifier: CERN-OHL-S-2.0 */
/* SPDX-FileCopyrightText: 2026 Denys Kachanov */
/* Non-retentive suspend (OFF, plan 6): every secondary hart calls hsm_suspend_ctx (the hart is reset while
   asleep; the warm boot restores its context, and the call returns 0); hart 0 sees it SUSPENDED and OFF,
   writes data for it, and wakes it with a software interrupt. The secondary checks its locals and the data.
   Then hart 0 does the same itself, woken by its timer. Self-checking (exit code 0). SoC only */
#include "pm.h"

volatile long pm_error;
volatile unsigned long flag[HARTS], data[HARTS];

void secondary(unsigned long h)
{
	unsigned long a = h * 11 + 5, b = a * a;
	volatile unsigned long on_stack = 0xC0DE0000ul + h;
	set_mie(MIE_MSIE);
	flag[h] = 1;
	long r = hsm_suspend_ctx();
	CHECK(r == 0, 10);
	__asm__ volatile("" : "+r"(a), "+r"(b));
	CHECK(a == h * 11 + 5 && b == a * a, 11);
	CHECK(on_stack == 0xC0DE0000ul + h, 12);
	CHECK(data[h] == 0xD0000000ul + h, 13);                 /* written by hart 0 while this hart was off */
	CHECK(pmu_rd(h, PMU_STATUS) & PMU_ST_WARM, 14);
	unsigned long mie;
	__asm__ volatile("csrr %0, mie" : "=r"(mie));
	CHECK(mie == MIE_MSIE, 15);                              /* restored */
	CLINT_MSIP(h) = 0;
	flag[h] = 2;
}

int main(void)
{
	pm_start_secondaries(secondary);
	for (unsigned long h = 1; h < HARTS; h++) {
		WAIT(flag[h] == 1, 40);
		WAIT(hart_get_status(h) == HSM_SUSPENDED, 41);
		CHECK(PMU_ST_STATE(pmu_rd(h, PMU_STATUS)) == PMU_OFF, 42);
		data[h] = 0xD0000000ul + h;
		CLINT_MSIP(h) = 1;
		WAIT(flag[h] == 2, 43);
		CHECK(pmu_rd(h, PMU_CYC_OFF) > 0, 44);
	}
	/* hart 0 itself: off until its timer, then back here with its context */
	unsigned long keep = 0x1234567ul;
	set_mie(MIE_MTIE);
	unsigned long until = CLINT_MTIME + 4000;
	CLINT_MTIMECMP(0) = until;
	CHECK(hsm_suspend_ctx() == 0, 50);
	__asm__ volatile("" : "+r"(keep));
	CHECK(keep == 0x1234567ul, 51);
	CHECK(CLINT_MTIME >= until, 52);
	CHECK(pmu_rd(0, PMU_STATUS) & PMU_ST_WARM, 53);
	CLINT_MTIMECMP(0) = ~0ul;
	return (int)pm_error;
}
