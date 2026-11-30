/* SPDX-License-Identifier: CERN-OHL-S-2.0 */
/* SPDX-FileCopyrightText: 2026 Denys Kachanov */
/* Litmus tests on several harts (plan 4.2 Task 3, `make litmus`). Each test runs ITER rounds: every hart
   waits at a barrier, spins a short random delay (its own generator, so the harts meet at different
   offsets), runs its part, waits at the barrier again; then hart 0 classifies the outcome of the round and
   resets the variables. At the end hart 0 prints the count of every outcome over the UART and returns the
   number of forbidden ones as the exit code (capped at 100).

   Which outcomes are forbidden (the RVWMO chapter of the unprivileged specification, and its appendix of
   litmus tests):
     test       parts                                         forbidden outcome    forbidden under
     mp         x=1; y=1  ||  r1=y; r2=x                       r1=1, r2=0           SC (RVWMO allows it)
     mp_fence   x=1; fence w,w; y=1 || r1=y; fence r,r; r2=x   r1=1, r2=0           RVWMO
     sb         x=1; r1=y  ||  y=1; r2=x                       r1=0, r2=0           SC (RVWMO allows it)
     sb_fence   x=1; fence rw,rw; r1=y || y=1; fence rw,rw; r2=x
                                                               r1=0, r2=0           RVWMO
     lb         r1=x; y=1  ||  r2=y; x=1                       r1=1, r2=1           SC (RVWMO allows it)
     iriw       x=1 || y=1 || r1=x; fence r,r; r2=y || r3=y; fence r,r; r4=x
                                                               r1=1,r2=0,r3=1,r4=0  RVWMO (multi-copy atomic)
     corr       x=1  ||  r1=x; r2=x                            r1=1, r2=0           RVWMO (coherence)
     mp_ipi     data=1; fence w,o; msip[1]=1 || the handler of hart 1 reads data
                                                               data=0               RVWMO
   The plain variants (mp, sb, lb) are checked against the cores' actual model: Sol is in order, one memory
   access at a time, and its L1D completes a store only while it holds the line in M, which is sequential
   consistency; a core that reorders (Spica, Naos) will need those three moved to "allowed".

   Every round also checks that each hart, after a barrier, reads the shared variables as they were before
   it: 0 after hart 0 reset them, 1 after the parts wrote them (every test writes 1 to each variable). Any
   other value is forbidden under RVWMO (message passing through the barrier, whose AMOs are ordered);
   these "stale" reads count as forbidden too.

   A test file defines PARTS (harts taking part), NAME, OUTCOMES (their names, in the order of the index
   classify() returns), FORBIDDEN (index of the forbidden outcome) and VARS (the addresses of its shared
   variables), includes this file, defines its variables, part(hart), classify() and reset() (the
   variables back to 0), and ends with #include "litmus_main.h" (the rounds, main and the report). */

#ifndef LITMUS_H
#define LITMUS_H

int printf(const char *fmt, ...);

#ifndef HARTS
#define HARTS 2
#endif
#ifndef ITER
#define ITER 1000
#endif
#define NOUT 16

/* every variable in a line of its own: the tests are about two lines, not about one */
#define SHARED(name) static volatile long name __attribute__((aligned(64)))
#define FENCE(pred, succ) __asm__ volatile("fence " #pred ", " #succ ::: "memory")

static volatile int bar_count __attribute__((aligned(64)));
static volatile int bar_sense __attribute__((aligned(64)));
static unsigned long outcome[NOUT];
static long stale;                     /* reads of a value from before the barrier (AMO counter) */

/* A sense-reversing barrier for `n` harts. It reads and writes only with AMOs, which the home of the line
   does: the barrier keeps working on an L1D that answers plain loads from a stale copy, so such a bug shows
   up as forbidden outcomes of the plain loads under test instead of a hang (plan 4.2 Task 3 step 3) */
static void barrier(int n, int *local_sense)
{
	int s = !*local_sense;
	*local_sense = s;
	if (__atomic_add_fetch(&bar_count, 1, __ATOMIC_ACQ_REL) == n) {
		__atomic_exchange_n(&bar_count, 0, __ATOMIC_RELAXED);
		__atomic_exchange_n(&bar_sense, s, __ATOMIC_RELEASE);
	} else {
		while (__atomic_fetch_or(&bar_sense, 0, __ATOMIC_ACQUIRE) != s)
			;
	}
}

/* the results of a round, written and read with AMOs for the same reason */
#define PUT(var, value) __atomic_exchange_n(&(var), (value), __ATOMIC_RELAXED)
#define GET(var) __atomic_fetch_or(&(var), 0, __ATOMIC_RELAXED)

/* 0 to 31 iterations of an empty loop, a different sequence on every hart */
static void delay(unsigned long *seed)
{
	*seed = *seed * 6364136223846793005ul + 1442695040888963407ul;
	for (volatile unsigned long k = (*seed >> 59); k; k--)
		;
}

#endif
