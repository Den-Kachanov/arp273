/* SPDX-License-Identifier: CERN-OHL-S-2.0 */
/* SPDX-FileCopyrightText: 2026 Denys Kachanov */
/* Shared by the power-management programs (sw/pm, plan 6): the CLINT, a wait with a bound, and the check that
   ends a program with an exit code naming the failed check */
#ifndef PM_H
#define PM_H

#include "hsm.h"

#ifndef HARTS
#define HARTS 2
#endif
#ifndef L1D_BYTES
#define L1D_BYTES 16384                       /* the SoC's default L1D (rtl/soc/soc_top.sv) */
#endif

#define CLINT_MSIP(h)     (*(volatile unsigned int *)(0x02000000ul + 4ul * (h)))
#define CLINT_MTIMECMP(h) (*(volatile unsigned long *)(0x02004000ul + 8ul * (h)))
#define CLINT_MTIME       (*(volatile unsigned long *)0x0200bff8ul)
#define MIE_MSIE (1ul << 3)
#define MIE_MTIE (1ul << 7)
#define MIP_MSIP (1ul << 3)

#define BOUND 20000ul                         /* polls before a wait counts as hung */

/* the failed check: main returns it (exit code), a secondary hart records it here */
extern volatile long pm_error;
#define CHECK(cond, code) do { if (!(cond) && !pm_error) pm_error = (code); } while (0)

/* wait until cond holds; record code if it never does */
#define WAIT(cond, code) do { unsigned long n_ = 0; while (!(cond) && ++n_ < BOUND) ; CHECK(cond, code); } while (0)

static inline void set_mie(unsigned long m)
{
	__asm__ volatile("csrw mie, %0" ::"r"(m));
}

static inline unsigned long mip(void)
{
	unsigned long m;
	__asm__ volatile("csrr %0, mip" : "=r"(m));
	return m;
}

/* harts that left the reset in OFF (a build with START_OFF) are started here at fn, as crt0 would have
   called them */
static inline void pm_start_secondaries(void (*fn)(unsigned long))
{
	for (unsigned long h = 1; h < HARTS; h++)
		if (hart_get_status(h) == HSM_STOPPED)
			CHECK(hart_start(h, (unsigned long)hsm_entry, (unsigned long)fn) == SBI_SUCCESS, 90);
}

#endif
