/* SPDX-License-Identifier: CERN-OHL-S-2.0 */
/* SPDX-FileCopyrightText: 2026 Denys Kachanov */
/* The costs of the deep states and the idle policy (plan 6 Task 6). Every other hart stops; hart 0 measures,
   with the power controller's counters, the entry latency (request to accept: the L1D flush and the Offline
   messages) and the exit latency (wake to RUN) of RETENTION and OFF with a clean and with a full dirty L1D, and
   the cycles a dirty L1D needs to be written again (its refill after the wake, which a short sleep does not
   pay). Then it idles through timer periods from 50 to 30000 cycles with hsm_idle and prints the state chosen
   for each. The numbers go to scripts/power_states.py (UART lines "pm <key> <value>"). Self-checking: every
   wake comes after its timer (exit code 0). SoC only */
#include "pm.h"

int printf(const char *fmt, ...);

volatile long pm_error;
static volatile unsigned char buf[L1D_BYTES] __attribute__((aligned(64)));

void secondary(unsigned long h)
{
	(void)h;
	hart_stop();
}

static unsigned long now(void)
{
	return CLINT_MTIME;
}

/* write one byte of every line of buf: the whole L1D in M */
static unsigned long dirty_all(void)
{
	unsigned long t = now();
	for (unsigned long i = 0; i < L1D_BYTES; i += 64)
		buf[i]++;
	return now() - t;
}

static void measure(const char *name, int off, int dirty)
{
	unsigned long fill = dirty ? dirty_all() : 0;
	set_mie(MIE_MTIE);
	unsigned long until = now() + 3000;
	CLINT_MTIMECMP(0) = until;
	long r = off ? hsm_suspend_ctx() : hart_suspend(HSM_SUSPEND_RETENTIVE, 0, 0);
	unsigned long resume = now() - until;              /* the timer fired at until: wake to the caller */
	CHECK(r == 0, off ? 10 : 11);
	CHECK(now() >= until, 12);
	CLINT_MTIMECMP(0) = ~0ul;
	unsigned long refill = dirty ? dirty_all() : 0;
	unsigned long hit = dirty ? dirty_all() : 0;       /* the same loop with every line in the L1D */
	printf("pm %s_entry %lu\n", name, pmu_rd(0, PMU_LAT_ENTRY));
	printf("pm %s_exit %lu\n", name, pmu_rd(0, PMU_LAT_EXIT));
	printf("pm %s_resume %lu\n", name, resume);
	if (dirty)
		printf("pm %s_fill %lu\npm %s_refill %lu\npm %s_hit %lu\n", name, fill, name, refill, name, hit);
}

int main(void)
{
	for (unsigned long h = 1; h < HARTS; h++)
		WAIT(hart_get_status(h) == HSM_STOPPED, 40);

	measure("ret_clean", 0, 0);
	measure("ret_clean", 0, 0);                       /* the L1D is empty after the first */
	measure("ret_dirty", 0, 1);
	measure("off_clean", 1, 0);
	measure("off_clean", 1, 0);
	measure("off_dirty", 1, 1);

	static const unsigned long periods[] = {50, 300, 1000, 3000, 10000, 30000};
	set_mie(MIE_MTIE);
	for (unsigned i = 0; i < sizeof periods / sizeof periods[0]; i++) {
		unsigned long until = now() + periods[i];
		CLINT_MTIMECMP(0) = until;
		unsigned long state = hsm_idle(periods[i]);
		CHECK(now() >= until, 50 + i);
		unsigned long want = periods[i] > HSM_BREAK_EVEN_OFF ? PMU_OFF : periods[i] > HSM_BREAK_EVEN_RET ? PMU_RET : 0;
		CHECK(state == want, 60 + i);
		CLINT_MTIMECMP(0) = ~0ul;
		printf("pm idle_%lu %lu\n", periods[i], state);
	}
	printf("pm cycles_run %lu cg %lu ret %lu off %lu\n", pmu_rd(0, PMU_CYC_RUN), pmu_rd(0, PMU_CYC_CG),
	       pmu_rd(0, PMU_CYC_RET), pmu_rd(0, PMU_CYC_OFF));
	return (int)pm_error;
}
