# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
The checker of the random coherence tester (plan 4.2, tb/unit/test_coherence.py): a shadow memory of bytes
that every request is applied to, or checked against, in the cycle it takes effect in its L1D.

Where a request takes effect (coh_tb.sv, pf_kind_o): a hit in the L1D's lookup cycle; a miss or an upgrade
in the cycle its grant arrives; an atomic in the cycle the L1D runs it on its line in M. An L1D holds the line
in S or M at that moment, so with SWMR the order of these cycles is the coherence order of every byte. The response to the core can come later (a miss also waits for the PutAck of its victim), and by then
another agent may already have changed the line: the response order is not the coherence order, which is
why the checker does not use it, and checks instead that each response carries what its request saw.

Reservations (LR/SC, run in the L1D, ADR 026): one per agent, a line. An SC must not succeed after a write of
another agent to that line since the LR (that write needed the line, which ends the reservation); an SC may
fail with no such write (the line was lost to an L2 back-invalidation, say): counted as spurious.
"""

import coh


class ShadowChecker:
    def __init__(self, xlen):
        self.xlen, self.nb = xlen, xlen // 8
        self.mem = {}                          # byte address -> byte; missing: the line memory's pattern
        self.resv = {}                         # agent -> line address
        self.counts = {"load": 0, "store": 0, "amo": 0, "lr": 0, "sc_ok": 0, "sc_fail": 0, "sc_spurious": 0}
        self.errors = []

    # ------------------------------------------------------------------ memory
    def byte(self, a):
        if a not in self.mem:
            self.mem[a] = coh.word(coh.pattern(a >> coh.OFF_W), a % coh.LINE_BYTES, 1)
        return self.mem[a]

    def read(self, addr, strb):
        """the bytes of strb in the core word at addr (aligned), in their lanes"""
        base = addr & ~(self.nb - 1)
        return sum(self.byte(base + b) << (8 * b) for b in range(self.nb) if (strb >> b) & 1)

    def write(self, agent, addr, data, strb):
        base = addr & ~(self.nb - 1)
        for b in range(self.nb):
            if (strb >> b) & 1:
                self.mem[base + b] = (data >> (8 * b)) & 0xFF
        line = addr >> coh.OFF_W
        for other, ln in list(self.resv.items()):
            if other != agent and ln == line:
                del self.resv[other]

    def fail(self, msg):
        self.errors.append(msg)
        if len(self.errors) == 1:
            raise AssertionError(msg)

    # ------------------------------------------------------------------ the requests
    def on_load_done(self, cycle, agent, addr, data):
        full = (1 << self.nb) - 1
        want = self.read(addr, full)
        self.counts["load"] += 1
        if data != want:
            self.fail(f"cycle {cycle}: agent {agent} load {addr:#x} = {data:#x}, the shadow holds {want:#x}")

    def on_store_done(self, cycle, agent, addr, data, strb):
        self.counts["store"] += 1
        self.write(agent, addr, data, strb)

    def on_atomic_done(self, cycle, agent, op, addr, data, strb, resp):
        """op: a name of coh.ATOP; data: the operand in its lanes; resp: the word the home answered"""
        lane = (strb & -strb).bit_length() - 1
        n = bin(strb).count("1")
        m = (1 << (8 * n)) - 1
        old = self.read(addr, strb) >> (8 * lane)
        got = (resp >> (8 * lane)) & m
        line = addr >> coh.OFF_W
        if op == "lr":
            self.counts["lr"] += 1
            if got != old:
                self.fail(f"cycle {cycle}: agent {agent} LR {addr:#x} = {got:#x}, the shadow holds {old:#x}")
            self.resv[agent] = line
        elif op == "sc":
            held = self.resv.pop(agent, None) == line
            if got == 0:
                self.counts["sc_ok"] += 1
                if not held:
                    self.fail(f"cycle {cycle}: agent {agent} SC {addr:#x} succeeded without a reservation")
                self.write(agent, addr, data, strb)
            else:
                self.counts["sc_fail"] += 1
                if got != 1:
                    self.fail(f"cycle {cycle}: agent {agent} SC {addr:#x} answered {got:#x}")
                if held:
                    # allowed: the L1D loses its reservation with the line, also to an L2 back-invalidation
                    self.counts["sc_spurious"] += 1
        else:
            self.counts["amo"] += 1
            if got != old:
                self.fail(f"cycle {cycle}: agent {agent} AMO{op} {addr:#x} old {got:#x}, the shadow holds {old:#x}")
            new = coh.amo(op, old, data >> (8 * lane), n)
            self.write(agent, addr, new << (8 * lane), strb)
