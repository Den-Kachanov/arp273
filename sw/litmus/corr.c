// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov
// Coherence of two reads: x=1 || r1=x; r2=x. Forbidden under RVWMO (coherence): r1=1, r2=0. See litmus.h

#define PARTS 2
#define NAME "corr"
#define OUTCOMES "r1=0 r2=0", "r1=0 r2=1", "r1=1 r2=0", "r1=1 r2=1"
#define FORBIDDEN 2
#define VARS &x
#include "litmus.h"

SHARED(x);
static long r1, r2;

static void part(int hart)
{
	if (hart == 0) {
		x = 1;
	} else {
		PUT(r1, x);
		PUT(r2, x);
	}
}

static int classify(void) { return (int)(2 * GET(r1) + GET(r2)); }
static void reset(void) { x = 0; PUT(r1, 0); PUT(r2, 0); }

#include "litmus_main.h"
