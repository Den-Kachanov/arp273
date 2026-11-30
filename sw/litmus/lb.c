// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov
// Load buffering: r1=x; y=1 || r2=y; x=1. Forbidden on Sol (sequentially consistent): r1=1, r2=1 (RVWMO
// allows it without dependencies). See litmus.h

#define PARTS 2
#define NAME "lb"
#define OUTCOMES "r1=0 r2=0", "r1=0 r2=1", "r1=1 r2=0", "r1=1 r2=1"
#define FORBIDDEN 3
#define VARS &x, &y
#include "litmus.h"

SHARED(x);
SHARED(y);
static long r1, r2;

static void part(int hart)
{
	if (hart == 0) {
		PUT(r1, x);
		y = 1;
	} else {
		PUT(r2, y);
		x = 1;
	}
}

static int classify(void) { return (int)(2 * GET(r1) + GET(r2)); }
static void reset(void) { x = y = 0; PUT(r1, 0); PUT(r2, 0); }

#include "litmus_main.h"
