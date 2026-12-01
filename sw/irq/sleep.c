// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov
// A core that mostly waits (plan 5: the energy of a sleeping core): ROUNDS times a little work, then WFI
// until the timer, PERIOD cycles later (mie.MTIE set, mstatus.MIE clear: WFI wakes, nothing is taken).
// Self-checking (exit code 0): every WFI must end only after its mtimecmp, and the work must give the value
// computed again at the end. Runs on the pipelined core (make irq) and on Spike

#include <stdint.h>

#define CLINT_MTIMECMP (*(volatile uint64_t *)0x02004000ul)
#define CLINT_MTIME    (*(volatile uint64_t *)0x0200bff8ul)

#define PERIOD 2000
#define ROUNDS 20

static uint64_t step(uint64_t x)
{
	for (int i = 0; i < 16; i++)
		x = x * 6364136223846793005ul + 1442695040888963407ul;
	return x;
}

int main(void)
{
	uint64_t h = 1, reference = 1;
	__asm__ volatile("csrw mie, %0" ::"r"(1ul << 7));    // MTIE only; MIE stays clear
	for (int r = 0; r < ROUNDS; r++) {
		h = step(h);
		uint64_t until = CLINT_MTIME + PERIOD;
		CLINT_MTIMECMP = until;
		__asm__ volatile("wfi");
		if (CLINT_MTIME < until)
			return 1;                          // woke before the timer
	}
	CLINT_MTIMECMP = ~0ul;
	for (int r = 0; r < ROUNDS; r++)
		reference = step(reference);
	return h == reference ? 0 : 2;
}
