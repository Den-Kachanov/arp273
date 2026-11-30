// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov
// Contended LR/SC (plan 4.2, Review Focus 3): every hart adds 1 to one shared counter N times with its own
// LR/SC loop, all at once. A lost update (an SC that succeeded although another hart wrote the word after
// its LR) makes the sum short. Hart 0 waits for the others and checks; self-checking (exit code 0)

#ifndef HARTS
#define HARTS 2
#endif
#define N 10000

static volatile long counter;
static volatile int done[HARTS];

static void work(void)
{
	for (int i = 0; i < N; i++) {
		long old, fail;
		do {
			__asm__ volatile(
				"lr.d %0, (%2)\n\t"
				"addi %0, %0, 1\n\t"
				"sc.d %1, %0, (%2)"
				: "=&r"(old), "=&r"(fail)
				: "r"(&counter)
				: "memory");
		} while (fail);
	}
}

void secondary(long hart)
{
	if (hart >= HARTS)
		return;
	work();
	__atomic_store_n(&done[hart], 1, __ATOMIC_RELEASE);
}

int main(void)
{
	work();
	for (int h = 1; h < HARTS; h++)
		while (!__atomic_load_n(&done[h], __ATOMIC_ACQUIRE))
			;
	return counter == (long)N * HARTS ? 0 : 1;
}
