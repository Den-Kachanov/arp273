/* SPDX-License-Identifier: CERN-OHL-S-2.0 */
/* SPDX-FileCopyrightText: 2026 Denys Kachanov */
/* A reservation does not survive a deep state (plan 6): hart 1 takes an LR, suspends (RETENTION; its L1D leaves
   the directory with Offline, which ends the reservation), is woken by hart 0, and its SC must fail and write
   nothing. Without the suspend (a call to the power controller in between only) the same LR/SC succeeds.
   Self-checking (exit code 0). SoC only */
#include "pm.h"

volatile long pm_error;
volatile unsigned long flag, go;
volatile unsigned long word __attribute__((aligned(64)));

static unsigned long lr(volatile unsigned long *p)
{
	unsigned long v;
	__asm__ volatile("lr.d %0, (%1)" : "=r"(v) : "r"(p) : "memory");
	return v;
}

static unsigned long sc(volatile unsigned long *p, unsigned long v)
{
	unsigned long r;
	__asm__ volatile("sc.d %0, %2, (%1)" : "=r"(r) : "r"(p), "r"(v) : "memory");
	return r;
}

void secondary(unsigned long h)
{
	if (h != 1)
		return;
	WAIT(go, 9);                                             /* hart 0 has set word */
	set_mie(MIE_MSIE);
	/* the control: LR, a status read, SC: succeeds */
	unsigned long v = lr(&word);
	(void)hart_get_status(1);
	CHECK(sc(&word, v + 1) == 0, 10);
	/* LR, suspend, SC: fails */
	v = lr(&word);
	flag = 1;
	CHECK(hart_suspend(HSM_SUSPEND_RETENTIVE, 0, 0) == SBI_SUCCESS, 11);
	CHECK(sc(&word, 0xBAD) != 0, 12);
	CHECK(word == v, 13);
	CLINT_MSIP(1) = 0;
	flag = 2;
}

int main(void)
{
	word = 7;
	go = 1;
	pm_start_secondaries(secondary);
	WAIT(flag == 1, 40);
	WAIT(hart_get_status(1) == HSM_SUSPENDED, 41);
	CLINT_MSIP(1) = 1;
	WAIT(flag == 2, 42);
	CHECK(word == 8, 43);
	return (int)pm_error;
}
