/* SPDX-License-Identifier: CERN-OHL-S-2.0 */
/* SPDX-FileCopyrightText: 2026 Denys Kachanov */
/* hart_stop and hart_start (plan 6): every secondary hart stops itself (or is already stopped: a build with
   START_OFF starts it in OFF); hart 0 starts it 3 times at hsm_entry with a worker that counts and returns
   (the hart then stops again). The error codes of the SBI HSM calls: start of a running hart, a status of a
   hart that does not exist, the last hart's stop. Self-checking (exit code 0). SoC only */
#include "pm.h"

volatile long pm_error;
volatile unsigned long count[HARTS], warm[HARTS];

static void worker(unsigned long h)
{
	warm[h] = pmu_rd(h, PMU_STATUS) & PMU_ST_WARM;           /* it woke from OFF (cleared at its next stop) */
	count[h]++;
}

void secondary(unsigned long h)
{
	(void)h;
	hart_stop();                                             /* does not return */
	CHECK(0, 10);
}

int main(void)
{
	CHECK(hart_get_status(HARTS) == SBI_ERR_INVALID_PARAM, 40);
	CHECK(hart_start(0, (unsigned long)hsm_entry, 0) == SBI_ERR_ALREADY_AVAILABLE, 41);
	for (unsigned long h = 1; h < HARTS; h++)
		WAIT(hart_get_status(h) == HSM_STOPPED, 42);
	for (int r = 0; r < 3; r++)
		for (unsigned long h = 1; h < HARTS; h++) {
			CHECK(hart_start(h, (unsigned long)hsm_entry, (unsigned long)worker) == SBI_SUCCESS, 43);
			WAIT(count[h] == (unsigned long)(r + 1), 44);
			WAIT(hart_get_status(h) == HSM_STOPPED, 45);
			CHECK(warm[h], 46);
		}
	/* every other hart is stopped: the last hart may not stop itself */
	CHECK(hart_stop() == SBI_ERR_FAILED, 47);
	CHECK(PMU_ST_DENY(pmu_rd(0, PMU_STATUS)) == 2, 48);
	return (int)pm_error;
}
