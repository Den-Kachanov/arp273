/* SPDX-License-Identifier: CERN-OHL-S-2.0 */
/* SPDX-FileCopyrightText: 2026 Denys Kachanov */
/* The rounds of a litmus test and its report: included at the end of a test file (see litmus.h) */

static const char *const names[] = {OUTCOMES, 0};
static volatile long *const vars[] = {VARS};

/* after a barrier every hart reads the shared variables as they were before it: 0 after the reset, 1 after
   the parts (every test writes 1 to each of its variables) */
static void check(long want)
{
	for (unsigned k = 0; k < sizeof vars / sizeof vars[0]; k++)
		if (*vars[k] != want)
			__atomic_fetch_add(&stale, 1, __ATOMIC_RELAXED);
}

static void rounds(int hart)
{
	int sense = 0;
	unsigned long seed = 0x9e3779b97f4a7c15ul * (unsigned long)(hart + 1);
	for (int i = 0; i < ITER; i++) {
		barrier(PARTS, &sense);
		check(0);
		delay(&seed);
		part(hart);
		barrier(PARTS, &sense);
		check(1);
		barrier(PARTS, &sense);
		if (hart == 0) {
			outcome[classify()]++;
			reset();
		}
	}
	barrier(PARTS, &sense);
}

void secondary(long hart)
{
	if (hart < PARTS)
		rounds((int)hart);
}

int main(void)
{
	if (HARTS < PARTS) {
		printf("litmus %s: needs %d harts, has %d\n", NAME, PARTS, HARTS);
		return 101;
	}
	rounds(0);
	printf("litmus %s: %d harts, %d rounds\n", NAME, HARTS, ITER);
	for (int k = 0; names[k]; k++)
		printf("  %s %s: %lu\n", k == FORBIDDEN ? "forbidden" : "allowed  ", names[k], outcome[k]);
	long st = __atomic_fetch_or(&stale, 0, __ATOMIC_RELAXED);
	printf("  forbidden stale read after the barrier: %ld\n", st);
	unsigned long f = outcome[FORBIDDEN] + (unsigned long)st;
	return f > 100 ? 100 : (int)f;
}
