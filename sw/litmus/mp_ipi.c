// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov
// Message passing over an interrupt (plan 4.2, Review Focus 5): hart 0 stores data, `fence w,o`, then
// writes msip[1]; the software-interrupt handler of hart 1 must see the new data (forbidden under RVWMO:
// the old value). The data line is in hart 1's L1D in S (the handler read it the round before), so the
// store must invalidate it before the uncached write to the CLINT leaves hart 0. ITER rounds, each with a
// new value; hart 0 waits for the handler before the next one. Prints the counts, exit code = forbidden

#include <stdint.h>

int printf(const char *fmt, ...);

#ifndef ITER
#define ITER 1000
#endif

#define MSIP(h) (*(volatile uint32_t *)(0x02000000ul + 4 * (h)))

static volatile long data __attribute__((aligned(64)));
static volatile long handled __attribute__((aligned(64)));
static volatile long ready, stale, fresh;

void __attribute__((interrupt("machine"), aligned(4))) handler(void)
{
	long want = handled + 1;
	if (data == want)
		fresh++;
	else
		stale++;
	MSIP(1) = 0;
	__atomic_store_n(&handled, want, __ATOMIC_RELEASE);
}

void secondary(long hart)
{
	if (hart != 1)
		return;
	__asm__ volatile("csrw mtvec, %0" : : "r"(handler));
	__asm__ volatile("csrw mie, %0" : : "r"(1ul << 3));
	__asm__ volatile("csrsi mstatus, 8");
	ready = 1;
	for (;;)
		__asm__ volatile("wfi");
}

int main(void)
{
	while (!ready)
		;
	for (long i = 1; i <= ITER; i++) {
		data = i;
		__asm__ volatile("fence w, o" ::: "memory");
		MSIP(1) = 1;
		while (__atomic_load_n(&handled, __ATOMIC_ACQUIRE) != i)
			;
	}
	printf("litmus mp_ipi: 2 harts, %d rounds\n", ITER);
	printf("  allowed   handler saw the new data: %ld\n", fresh);
	printf("  forbidden handler saw the old data: %ld\n", stale);
	return stale > 100 ? 100 : (int)stale;
}
