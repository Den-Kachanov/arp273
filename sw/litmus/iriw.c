// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov
// Independent reads of independent writes, four harts: x=1 || y=1 || r1=x; fence r,r; r2=y ||
// r3=y; fence r,r; r4=x. Forbidden under RVWMO (multi-copy atomic): r1=1, r2=0, r3=1, r4=0, the two
// readers seeing the writes in opposite orders. See litmus.h

#define PARTS 4
#define NAME "iriw"
#define OUTCOMES "0000", "0001", "0010", "0011", "0100", "0101", "0110", "0111", \
                 "1000", "1001", "1010", "1011", "1100", "1101", "1110", "1111"
#define FORBIDDEN 10                 // r1 r2 r3 r4 = 1 0 1 0
#define VARS &x, &y
#include "litmus.h"

SHARED(x);
SHARED(y);
static long r1, r2, r3, r4;

static void part(int hart)
{
	if (hart == 0) {
		x = 1;
	} else if (hart == 1) {
		y = 1;
	} else if (hart == 2) {
		PUT(r1, x);
		FENCE(r, r);
		PUT(r2, y);
	} else {
		PUT(r3, y);
		FENCE(r, r);
		PUT(r4, x);
	}
}

static int classify(void) { return (int)(8 * GET(r1) + 4 * GET(r2) + 2 * GET(r3) + GET(r4)); }
static void reset(void) { x = y = 0; PUT(r1, 0); PUT(r2, 0); PUT(r3, 0); PUT(r4, 0); }

#include "litmus_main.h"
