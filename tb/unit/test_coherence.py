# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
The random coherence tester (plan 4.2 Task 1): NA L1Ds, the crossbar and NB L2 banks (tb/rtl/coh_tb.sv),
the L2 small enough (32 lines in all) that the 36 lines in use force inclusive back-invalidations, the L1Ds small
(4 sets x 2 ways). Every request is checked against a shadow memory in the cycle it takes effect
(coh_check.py), every response against what its request saw; SWMR is checked every cycle and the directory
against the L1Ds at the end (both in coh_tb.sv); a watchdog fails a request without an answer.

ND I/O-coherent agents (plan 4.3, tb/unit/io_agent.py) add ReadOnce, WriteOnce and Atomic of whole lines; their
requests and the L1Ds' far atomics take effect in the home (coh_tb.sv hx_*).

Power (plan 6): an agent's stream also holds "sleep" steps: with nothing in flight its L1D flushes every line
and leaves the directory (Offline to every bank), stays out a while, and comes back (Online); some flushes are
aborted (before or after the Offline). The banks fail the run if an offline agent is snooped or still holds a
line; the L1D if it holds one while out.

COH_SEEDS (default "1-2") and COH_OPS (default 3000 per agent) set the size of the random runs; the plan's
full run is COH_SEEDS=1-20 COH_OPS=20000.
"""

import os
import random

import cocotb
import coh
import coh_check
import common
import io_agent
import pytest
from cocotb.clock import Clock
from cocotb.triggers import Event, FallingEdge, RisingEdge, Timer

RAM = 0x8000_0000
L1_SETS, L1_WAYS = 4, 2
HOT = [0, 4, 1, 5]                             # 4 hot lines in 2 sets of the L1D (line = set + 4 * tag)
COLD = list(range(8, 40))                      # 32 cold lines
WATCHDOG = 10_000
AMOS = ["add", "swap", "xor", "or", "and", "min", "max", "minu", "maxu"]


def seeds():
    lo, _, hi = os.environ.get("COH_SEEDS", "1-2").partition("-")
    return range(int(lo), int(hi or lo) + 1)


class Op:
    def __init__(self, kind, addr, wstrb=0, wdata=0, atop=None):
        self.kind, self.addr, self.wstrb, self.wdata, self.atop = kind, addr, wstrb, wdata, atop
        self.done, self.rsp, self.seen = Event(), None, None
        self.since = None                      # first offered, then accepted (the watchdog)
        self.down = 0                          # sleep: cycles out of the directory
        self.abort_at = None                   # sleep: abort after this many cycles of flush, or "off" (in M_FOFF)


M_FOFF = 10                                    # l1d main_e values used here


class Tester:
    """drives the NA flattened core ports, watches pf_kind/pf_data and the responses, and checks"""

    def __init__(self, dut, na, stall, seed=1, nio=None):
        self.dut, self.na, self.xlen = dut, na, common.xlen()
        self.nb_banks = int(os.environ.get("NB", "1"))
        nio = nd_of() if nio is None else nio
        self.io = [io_agent.IoPort(na + d) for d in range(nio)]
        self.gnt_stall = 0.0                   # the I/O agents' GNT ready: 1 - gnt_stall of the cycles
        self.nb = self.xlen // 8
        self.chk = coh_check.ShadowChecker(self.xlen)
        self.queue = [[] for _ in range(na)]   # ops not yet accepted
        self.flight = [[] for _ in range(na)]  # accepted: waiting to take effect / to answer
        self.gap = [0] * na
        self.rng = random.Random(seed)
        self.cycle = 0
        self.mem = coh.LineMemory(dut, stall=stall, seed=seed)
        self.pw = [None] * na                  # per agent: [phase, op, cycles] of a sleep step
        self.sleeps = {"done": 0, "aborted": 0}
        self.pw_check_online = []
        for s in ("valid", "addr", "we", "wstrb", "wdata", "amo", "atop"):
            getattr(dut, f"core_req_{s}_i").value = 0
        for s in ("flush_req_i", "flush_abort_i", "online_req_i"):
            getattr(dut, s).value = 0
        dut.dir_check_i.value = 0
        dut.dma_req_valid_i.value = 0
        dut.dma_req_i.value = 0
        dut.dma_gnt_ready_i.value = (1 << max(nio, 1)) - 1
        dut.rst_ni.value = 0
        cocotb.start_soon(Clock(dut.clk_i, 10, unit="ns").start())
        self.task = cocotb.start_soon(self._run())

    async def reset(self, seed=1):
        """a reset; the memory below the L2 and the shadow start again from the pattern"""
        assert not any(self.queue) and not any(self.flight) and not any(p.busy() for p in self.io)
        await FallingEdge(self.dut.clk_i)
        self.dut.rst_ni.value = 0
        self.chk = coh_check.ShadowChecker(self.xlen)
        self.mem.data.clear()
        self.rng = random.Random(seed)
        for _ in range(3):
            await RisingEdge(self.dut.clk_i)
        await FallingEdge(self.dut.clk_i)
        self.dut.rst_ni.value = 1

    def submit(self, agent, op):
        self.queue[agent].append(op)
        return op

    async def access(self, agent, op):
        self.submit(agent, op)
        await op.done.wait()
        return op.rsp

    def _field(self, v, a, w):
        return (v >> (a * w)) & ((1 << w) - 1)

    async def _run(self):
        dut, X, S = self.dut, self.xlen, self.nb
        await FallingEdge(dut.clk_i)
        while True:
            # drive: the head of each queue (a new request may be offered in the cycle the last one is looked up)
            valid = addr = we = wstrb = wdata = amo = atop = 0
            freq = fabort = oreq = 0
            for a in range(self.na):
                if self.pw[a] is None and self.queue[a] and self.queue[a][0].kind == "sleep" and \
                        not self.flight[a] and self.gap[a] == 0:
                    self.pw[a] = ["flush", self.queue[a].pop(0), 0]
                    self.pw[a][1].since = self.cycle
                if self.pw[a] is not None:
                    phase, op, n = self.pw[a]
                    if phase == "flush":
                        freq |= 1 << a
                        late = op.abort_at == "off" and int(dut.g_a[a].u_l1d.m_q.value) == M_FOFF
                        if late or (isinstance(op.abort_at, int) and n >= op.abort_at):
                            fabort |= 1 << a
                    elif phase == "online":
                        oreq |= 1 << a
                    continue
                if self.queue[a] and self.gap[a] == 0 and self.queue[a][0].kind != "sleep":
                    op = self.queue[a][0]
                    valid |= 1 << a
                    addr |= op.addr << (a * X)
                    we |= int(op.kind == "store") << a
                    wstrb |= (op.wstrb if op.kind != "load" else (1 << S) - 1) << (a * S)
                    wdata |= op.wdata << (a * X)
                    amo |= int(op.kind == "amo") << a
                    atop |= (coh.ATOP[op.atop] if op.kind == "amo" else 0) << (a * 5)
            dut.core_req_valid_i.value = valid
            dut.core_req_addr_i.value = addr
            dut.core_req_we_i.value = we
            dut.core_req_wstrb_i.value = wstrb
            dut.core_req_wdata_i.value = wdata
            dut.core_req_amo_i.value = amo
            dut.core_req_atop_i.value = atop
            dut.flush_req_i.value = freq
            dut.flush_abort_i.value = fabort
            dut.online_req_i.value = oreq
            ivalid = ireq = 0
            for d, p in enumerate(self.io):
                r = p.offer(X)
                if r is not None:
                    ivalid |= 1 << d
                    ireq |= r << (d * coh.req_w(X))
            if self.io:
                dut.dma_req_valid_i.value = ivalid
                dut.dma_req_i.value = ireq
                dut.dma_gnt_ready_i.value = sum(1 << d for d in range(len(self.io))
                                                if self.rng.random() >= self.gnt_stall)
            await RisingEdge(dut.clk_i)
            self.cycle += 1
            if self.cycle % 100_000 == 0:
                dut._log.info(f"cycle {self.cycle}: {self.chk.counts}, queued {[len(q) for q in self.queue]}")
            if int(dut.rst_ni.value):
                self._sample_power()
                self._sample(valid)
                if self.io:
                    self._sample_io(ivalid)
            await FallingEdge(dut.clk_i)

    def _sample_power(self):
        """the sleep steps: flush until done or aborted, out for op.down cycles, Online until done"""
        dut = self.dut
        done, aborted, onl = (int(dut.flush_done_o.value), int(dut.flush_aborted_o.value),
                              int(dut.online_done_o.value))
        for a, _ in self.pw_check_online:      # one cycle after online_done: Online reached every bank
            for b in range(self.nb_banks):
                assert not (int(dut.g_b[b].u_l2.off_q.value) >> a) & 1, \
                    f"cycle {self.cycle}: agent {a} back online but still offline in bank {b}"
        self.pw_check_online = []
        for a in range(self.na):
            if self.pw[a] is None:
                assert not (done >> a) & 1 and not (aborted >> a) & 1 and not (onl >> a) & 1, \
                    f"cycle {self.cycle}: agent {a} power answer without a request"
                continue
            phase, op, n = self.pw[a]
            self.pw[a][2] = n + 1
            assert n < WATCHDOG, f"watchdog: agent {a} stuck in {phase} for {n} cycles"
            if phase == "flush" and (aborted >> a) & 1:
                self.pw[a] = None
                self.sleeps["aborted"] += 1
                op.rsp = "aborted"
                op.done.set()
            elif phase == "flush" and (done >> a) & 1:
                self.pw[a] = ["down", op, 0]
                for b in range(self.nb_banks):      # Offline reached every bank
                    assert (int(dut.g_b[b].u_l2.off_q.value) >> a) & 1, \
                        f"cycle {self.cycle}: agent {a} out of the directory but not offline in bank {b}"
            elif phase == "down" and n >= op.down:
                self.pw[a] = ["online", op, 0]
            elif phase == "online" and (onl >> a) & 1:
                self.pw[a] = None
                self.pw_check_online.append((a, self.cycle))
                self.sleeps["done"] += 1
                op.rsp = "done"
                op.done.set()

    def _sample(self, valid):
        dut, X = self.dut, self.xlen
        ready = int(dut.core_req_ready_o.value)
        rspv = int(dut.core_rsp_valid_o.value)
        rspd = int(dut.core_rsp_data_o.value)
        kinds = int(dut.pf_kind_o.value)
        pdata = int(dut.pf_data_o.value)
        assert not int(dut.swmr_err_o.value), f"cycle {self.cycle}: SWMR broken"
        self.chk.now = self.cycle
        self._trace()
        self._home_effects()
        # effects first: stores before loads in one cycle cannot meet on a line (SWMR), so the order is free
        for a in range(self.na):
            k = self._field(kinds, a, 2)
            if not k:
                continue
            pend = [o for o in self.flight[a] if o.seen is None]
            assert pend, f"cycle {self.cycle}: agent {a} took effect with nothing in flight"
            op = pend[0]
            want = {"load": 1, "store": 2, "amo": 3}[op.kind]
            assert k == want, f"cycle {self.cycle}: agent {a} effect {k} for a {op.kind} of {op.addr:#x}"
            d = self._field(pdata, a, X)
            op.seen = d
            if int(os.environ.get("COH_TRACE_LINE", "0"), 0) == op.addr >> coh.OFF_W:
                dut._log.info(f"T {self.cycle} EFFECT agent {a} {op.kind} {op.addr:#x} data {d:#x} "
                              f"m_q {int(dut.g_a[a].u_l1d.m_q.value)} look_hit {int(dut.g_a[a].u_l1d.look_load_hit.value)}")
                u = dut.g_a[a].u_l1d
                dut._log.info(f"   set ways: st {[int(dut.l1_st[a][k].value) for k in range(8)]} "
                              f"line {[hex(int(dut.l1_line[a][k].value)) for k in range(8)]} "
                              f"sb_valid {int(u.sb_valid_q.value)} wb_valid {int(u.wb_valid_q.value)}")
            if op.kind == "load":
                self.chk.on_load_done(self.cycle, a, op.addr, d)
            elif op.kind == "store":
                self.chk.on_store_done(self.cycle, a, op.addr, op.wdata, op.wstrb)
            else:
                self.chk.on_atomic_done(self.cycle, a, op.atop, op.addr, op.wdata, op.wstrb, d)
        for a in range(self.na):
            if (rspv >> a) & 1:
                assert self.flight[a], f"cycle {self.cycle}: agent {a} answered with nothing in flight"
                op = self.flight[a].pop(0)
                assert op.seen is not None, f"cycle {self.cycle}: agent {a} answered {op.addr:#x} before it took effect"
                d = self._field(rspd, a, X)
                if op.kind != "store":
                    assert d == op.seen, f"cycle {self.cycle}: agent {a} answered {d:#x}, it saw {op.seen:#x}"
                op.rsp = d
                op.done.set()
            if (valid >> a) & 1 and (ready >> a) & 1:
                op = self.queue[a].pop(0)
                op.since = self.cycle
                self.flight[a].append(op)
                self.gap[a] = self.rng.choice([0, 0, 0, 1, 2])
            elif self.gap[a]:
                self.gap[a] -= 1
            for op in self.flight[a][:1] + self.queue[a][:1]:
                if op.since is None:
                    op.since = self.cycle
                if self.cycle - op.since >= WATCHDOG:
                    self.dump()
                assert self.cycle - op.since < WATCHDOG, \
                    f"watchdog: agent {a} {op.kind} {op.addr:#x} not done after {WATCHDOG} cycles"

    def _trace(self):
        """env COH_TRACE_LINE=<line address>: log every message of that line on the four channels"""
        ln = int(os.environ.get("COH_TRACE_LINE", "0"), 0)
        if not ln:
            return
        dut, X = self.dut, self.xlen
        for b in range(self.nb_banks):
            u = dut.g_b[b].u_l2
            if int(u.req_valid_i.value) and int(u.req_ready_o.value):
                r = coh.unpack_req(X, int(u.req_i.value))
                if r["line"] == ln or (r["src"] == 0 and 7850 < self.cycle < 7940):
                    dut._log.info(f"T {self.cycle} REQ {r['op']} src {r['src']} line {r['line']:#x} bank {b}")
            if int(u.snp_valid_o.value) and int(u.snp_ready_i.value):
                op, dst, line = coh.unpack_snp(X, int(u.snp_o.value))
                if line == ln:
                    dut._log.info(f"T {self.cycle} SNP {op} dst {dst}")
            if int(u.rsp_valid_i.value):
                r = coh.unpack_rsp(X, int(u.rsp_i.value))
                if r["line"] == ln:
                    dut._log.info(f"T {self.cycle} RSP {r['op']} src {r['src']} dirty {r['dirty']}")
            if int(u.gnt_valid_o.value) and int(u.gnt_ready_i.value):
                op, dst, txn, err, data = coh.unpack_gnt(int(u.gnt_o.value))
                dut._log.info(f"T {self.cycle} GNT {op} dst {dst} txn {txn} byte10 {(data >> 80) & 0xFF}")
            if int(u.mem_req_valid_o.value) and int(u.mem_req_ready_i.value) and int(u.mem_req_line_o.value) == ln:
                dut._log.info(f"T {self.cycle} MEM we {int(u.mem_req_we_o.value)} byte10 "
                              f"{(int(u.mem_req_data_o.value) >> 80) & 0xFF}")

    def _home_effects(self):
        """the requests that took effect in a home this cycle: an I/O agent's, or an L1D's far atomic"""
        dut, X = self.dut, self.xlen
        hv = int(dut.hx_valid_o.value)
        if not hv:
            return
        srcs, txns = int(dut.hx_src_o.value), int(dut.hx_txn_o.value)
        olds, scoks = int(dut.hx_old_o.value), int(dut.hx_scok_o.value)
        events = []
        for b in range(self.nb_banks):
            if (hv >> b) & 1:
                src, txn = self._field(srcs, b, coh.AGENT_W), self._field(txns, b, coh.TXN_W)
                io_op = self.io[src - self.na].flight.get(txn) if src >= self.na else None
                lr = io_op is not None and io_op.atop == "lr"
                sc_fail = io_op is not None and io_op.atop == "sc" and not (scoks >> b) & 1
                events.append((lr, sc_fail, b, src, txn))
        # the banks of one cycle act at once: a bank learns of another bank's LR, SC or Offline one cycle later
        # (resv_kill_i). So an SC in the same cycle as an LR of its agent in another bank is ordered before that
        # LR, and a successful SC before a failing SC of the same agent in another bank (an I/O agent may have
        # both in flight: either order is allowed, the failing one must not take the reservation from the other)
        for _, _, b, src, txn in sorted(events):
            old, scok = self._field(olds, b, coh.LINE_BITS), (scoks >> b) & 1
            if src < self.na:
                pend = [o for o in self.flight[src] if o.seen is None]
                assert pend and pend[0].kind == "amo", f"cycle {self.cycle}: agent {src} atomic in the home unexpected"
                op = pend[0]
                d = self._field(old, (op.addr % coh.LINE_BYTES) // self.nb, X)
                op.seen = d
                self.chk.on_atomic_done(self.cycle, src, op.atop, op.addr, op.wdata, op.wstrb, d)
                continue
            port = self.io[src - self.na]
            assert txn in port.flight, f"cycle {self.cycle}: home effect of agent {src} txn {txn} not in flight"
            op = port.flight[txn]
            assert op.seen is None, f"cycle {self.cycle}: agent {src} txn {txn} took effect twice"
            if op.kind == "read":
                self.chk.on_io_read(self.cycle, src, op.line, old)
                op.seen = old
            elif op.kind == "write":
                self.chk.on_io_write(self.cycle, src, op.line, op.data, op.strb)
                op.seen = 0
            else:
                op.seen = self.chk.on_io_atomic(self.cycle, src, op.atop, op.line, op.off, op.data, op.strb, old, scok)

    def _sample_io(self, ivalid):
        dut = self.dut
        ready = int(dut.dma_req_ready_o.value)
        gv, gr = int(dut.dma_gnt_valid_o.value), int(dut.dma_gnt_ready_i.value)
        gnts = int(dut.dma_gnt_o.value)
        for d, p in enumerate(self.io):
            if (gv >> d) & 1 and (gr >> d) & 1:
                op_name, dst, txn, err, data = coh.unpack_gnt(self._field(gnts, d, coh.GNT_W))
                assert dst == p.id and not err, f"cycle {self.cycle}: port {d} grant to {dst}, err {err}"
                assert txn in p.flight, f"cycle {self.cycle}: port {d} grant for txn {txn} not in flight"
                op = p.flight.pop(txn)
                assert op.seen is not None, f"cycle {self.cycle}: port {d} answered before its request took effect"
                want = {"read": "READ_DATA", "write": "WRITE_ACK", "atomic": "ATOMIC_RESP"}[op.kind]
                assert op_name == want, f"cycle {self.cycle}: port {d} {op.kind} answered {op_name}"
                if op.kind == "read":
                    assert data == op.seen, f"cycle {self.cycle}: port {d} ReadOnce answered other data than it read"
                elif op.kind == "atomic":
                    n = bin(op.strb).count("1")
                    assert coh.word(data, op.off, n) == op.seen, \
                        f"cycle {self.cycle}: port {d} {op.atop} answered {coh.word(data, op.off, n):#x}, saw {op.seen:#x}"
                op.rsp, op.granted = data, self.cycle
                p.done.append(op)
                op.done.set()
            if (ivalid >> d) & 1 and (ready >> d) & 1:
                p.taken(self.cycle)
            for op in list(p.flight.values())[:1] + p.queue[:1]:
                if op.since is None:
                    op.since = self.cycle
                if self.cycle - op.since >= WATCHDOG:
                    self.dump()
                assert self.cycle - op.since < WATCHDOG, \
                    f"watchdog: port {d} {op.kind} line {op.line:#x} not done after {WATCHDOG} cycles"

    def dump(self):
        """the transactions of every bank (for a watchdog failure)"""
        dut = self.dut
        for b in range(self.nb_banks):
            u = dut.g_b[b].u_l2
            tt = len(u.t_ph_q)
            ents = [(i, int(u.t_ph_q[i].value), int(u.t_op_q[i].value), int(u.t_src_q[i].value),
                     hex(int(u.t_line_q[i].value)), int(u.t_na_q.value) >> i & 1, int(u.t_send_q[i].value),
                     int(u.t_wait_q[i].value)) for i in range(tt) if int(u.t_valid_q.value) >> i & 1]
            dut._log.error(f"bank {b}: (entry, phase, op, src, line, na, send, wait) {ents}; ctl {int(u.ctl_q.value)} "
                           f"mem_busy {int(u.mem_busy_q.value)} fill_pend {int(u.fill_pend_q.value)} "
                           f"gnt_v {int(u.gnt_valid_q.value)} snp_v {int(u.snp_valid_q.value)} "
                           f"req_v {int(u.req_valid_i.value)} req_rdy {int(u.req_ready_o.value)} "
                           f"mem_v {int(u.mem_req_valid_o.value)} mem_rdy {int(u.mem_req_ready_i.value)}")
        for p in self.io:
            dut._log.error(f"port {p.id}: queue {len(p.queue)} flight {[(t, o.kind, hex(o.line), o.seen is not None) for t, o in p.flight.items()]}")
        for a in range(self.na):
            u = dut.g_a[a].u_l1d
            st = {n: int(getattr(u, n).value) for n in ("m_q", "sn_q", "far_q", "hold_q", "rsp_valid_q", "wb_valid_q",
                                                       "gnt_valid_i", "snp_valid_i", "q_la", "req_valid_o",
                                                       "req_ready_i", "s_defer", "s_hold", "s_wb", "rsp_free")}
            st["q_la"] = hex(st["q_la"])
            dut._log.error(f"agent {a}: flight {[(o.kind, hex(o.addr), o.seen is not None) for o in self.flight[a]]} {st}")

    async def io_access(self, d, op):
        self.io[d].queue.append(op)
        await op.done.wait()
        return op.rsp

    async def idle(self):
        """until every request has its answer (the watchdog in _sample fails one that hangs)"""
        while any(self.queue) or any(self.flight) or any(p.busy() for p in self.io) or \
                any(p is not None for p in self.pw):
            await RisingEdge(self.dut.clk_i)

    async def check_directory(self):
        """at quiescence: the home's sharers and owner equal the L1D states"""
        await self.idle()
        for _ in range(200):
            await RisingEdge(self.dut.clk_i)
        # plan 6: nothing in flight, so every bank is idle and its clock stopped
        for _ in range(10):
            await RisingEdge(self.dut.clk_i)
            await Timer(1, "ns")
            for b in range(self.nb_banks):
                assert not int(self.dut.g_b[b].bank_clk.value), f"bank {b}'s clock runs while it is idle"
        await FallingEdge(self.dut.clk_i)
        self.dut.dir_check_i.value = 1
        await FallingEdge(self.dut.clk_i)
        self.dut.dir_check_i.value = 0
        await RisingEdge(self.dut.clk_i)
        assert not int(self.dut.dir_err_o.value), "the directory disagrees with the L1Ds (or inclusion broken)"
        assert not int(self.dut.swmr_err_o.value), "SWMR broken"

    # ------------------------------------------------------------------ requests
    def addr(self, line, off):
        return RAM + line * coh.LINE_BYTES + off

    def lanes(self, off, n):
        return ((1 << n) - 1) << (off % self.nb)

    def load(self, line, off=0):
        return Op("load", self.addr(line, off & ~(self.nb - 1)))

    def store(self, line, off, n, value):
        a = self.addr(line, off)
        return Op("store", a & ~(self.nb - 1), self.lanes(off, n), (value & ((1 << (8 * n)) - 1)) << (8 * (off % self.nb)))

    def atomic(self, name, line, off, n, value=0):
        a = self.addr(line, off)
        return Op("amo", a & ~(self.nb - 1) | (off % self.nb), self.lanes(off, n),
                  (value & ((1 << (8 * n)) - 1)) << (8 * (off % self.nb)), name)

    def sleep(self, down, abort_at=None):
        op = Op("sleep", 0)
        op.down, op.abort_at = down, abort_at
        return op

    def random_ops(self, rng, count):
        ops = []
        while len(ops) < count:
            if rng.random() < 0.004:
                # leave the directory and come back; a quarter of them aborted, early, late or after the Offline
                r = rng.random()
                ops.append(self.sleep(rng.randrange(60), None if r < 0.75 else
                                      rng.choice([0, 3, 20, "off"])))
                continue
            line = rng.choice(HOT) if rng.random() < 0.7 else rng.choice(COLD)
            # two hot words per line (true sharing), any word now and then (false sharing)
            word = rng.choice([0, 1]) if rng.random() < 0.8 else rng.randrange(coh.LINE_BYTES // 8)
            r = rng.random()
            if r < 0.40:
                ops.append(self.load(line, 8 * word + rng.choice([0, 4])))
            elif r < 0.75:
                n = rng.choice([1, 2, 4, 8] if self.nb == 8 else [1, 2, 4])
                off = 8 * word + rng.randrange(0, 8, n) if n < 8 else 8 * word
                ops.append(self.store(line, off, n, rng.getrandbits(64)))
            else:
                n = rng.choice([4, 8] if self.nb == 8 else [4])
                off = 8 * word + (rng.choice([0, 4]) if n == 4 else 0)
                if r < 0.88:
                    ops.append(self.atomic(rng.choice(AMOS), line, off, n, rng.getrandbits(64)))
                elif r < 0.90:
                    # an SC without its LR (or after another access): must fail
                    ops.append(self.atomic("sc", line, off, n, rng.getrandbits(64)))
                else:
                    ops.append(self.atomic("lr", line, off, n))
                    if rng.random() < 0.8:
                        ops.append(self.atomic("sc", line, off, n, rng.getrandbits(64)))
        return ops


def na_of():
    return int(os.environ["NA"])


def nd_of():
    return int(os.environ.get("ND", "0"))


def stall_of():
    return float(os.environ.get("COH_STALL", "0"))


@cocotb.test()
async def test_random_traffic(dut):
    """Random loads, stores of 1/2/4/8 bytes, AMOs and LR/SC from every agent on 4 hot and 32 cold lines"""
    n_ops = int(os.environ.get("COH_OPS", "3000"))
    t = None
    for seed in seeds():
        if t is None:
            t = Tester(dut, na_of(), stall_of(), seed)
        await t.reset(seed)
        rng = random.Random(seed * 100 + na_of())
        for a in range(t.na):
            for op in t.random_ops(rng, n_ops):
                t.submit(a, op)
        lines = [(RAM >> coh.OFF_W) + ln for ln in HOT * 6 + COLD]
        for p in t.io:
            p.queue.extend(io_agent.random_io_ops(rng, n_ops, lines, t.xlen))
        await t.check_directory()
        c = t.chk.counts
        assert c["load"] and c["store"] and c["amo"] and c["lr"] and c["sc_ok"] and c["sc_fail"], c
        if t.io:
            assert c.get("io_read") and c.get("io_write") and c.get("io_amo") and c.get("io_sc_ok"), c
        assert t.sleeps["done"] and t.sleeps["aborted"], t.sleeps
        dut._log.info(f"seed {seed}: {c}, sleeps {t.sleeps}")


async def lock(t, a, line, iters, counter_line):
    """an LR/SC spin lock on word 0 of line; the critical section increments word 1 of counter_line"""
    taken = tries = 0
    while taken < iters:
        tries += 1
        assert tries < 200 * iters, f"agent {a}: {taken} of {iters} acquisitions after {tries} tries (livelock)"
        v = await t.access(a, t.atomic("lr", line, 0, 4))
        if v & 0xFFFF_FFFF:
            continue
        if await t.access(a, t.atomic("sc", line, 0, 4, 1)) & 0xFFFF_FFFF:
            continue
        c = await t.access(a, t.load(counter_line, 8))
        await t.access(a, t.store(counter_line, 8, 4, (c & 0xFFFF_FFFF) + 1))
        await t.access(a, t.store(line, 0, 4, 0))
        taken += 1


# Agent 2's stores to the lock's line, back to back. With LR/SC in the home this kept every SC failing
# (measured 30.11.2026: 0 acquisitions in 8000 tries); an LR in the L1D holds its line until the SC
# (ADR 026), so the locks progress however often agent 2 stores
NOISE_GAP = 0


@common.skip_when(lambda: na_of() < 3, "needs three agents")
@cocotb.test()
async def test_false_sharing_lock(dut):
    """Agents 0 and 1 run an LR/SC lock while agent 2 stores to the other half of the same line"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    line = HOT[0]
    await t.access(0, t.store(line, 0, 4, 0))
    await t.access(0, t.store(line, 8, 4, 0))
    stop = [False]

    async def noise():
        k = 0
        while not stop[0]:
            await t.access(2, t.store(line, 32 + 8 * (k % 4), 4, k))
            for _ in range(NOISE_GAP):
                await RisingEdge(dut.clk_i)
            k += 1

    nz = cocotb.start_soon(noise())
    iters = 40
    l0 = cocotb.start_soon(lock(t, 0, line, iters, line))
    l1 = cocotb.start_soon(lock(t, 1, line, iters, line))
    await l0
    await l1
    stop[0] = True
    await nz
    got = await t.access(0, t.load(line, 8)) & 0xFFFF_FFFF
    assert got == 2 * iters, f"counter {got}, acquisitions {2 * iters}"
    await t.check_directory()


@cocotb.test()
async def test_putm_snoop_race(dut):
    """Agent 0 evicts line A in M (PutM) while agent 1 stores to A (Recall to agent 0): delays 0-5 both ways"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    a_line = HOT[0]                             # set 0; lines 8, 12 and 16 also map to set 0
    races = 0
    for k, d in enumerate([*range(6), *range(-5, 0)]):
        await t.access(0, t.store(a_line, 0, 4, 0x100 + k))
        await t.access(0, t.load(8))           # set 0 full: A and line 8
        # the next miss in set 0 evicts the older line, A
        wb0 = int(dut.wb_snoops_o.value)
        if d >= 0:
            t.submit(0, t.load(12))
            for _ in range(d):
                await RisingEdge(dut.clk_i)
            op = t.submit(1, t.store(a_line, 4, 4, 0x200 + k))
        else:
            op = t.submit(1, t.store(a_line, 4, 4, 0x200 + k))
            for _ in range(-d):
                await RisingEdge(dut.clk_i)
            t.submit(0, t.load(12))
        await op.done.wait()
        await t.idle()
        races += int(dut.wb_snoops_o.value) - wb0
        v = await t.access(1, t.load(a_line, 0))
        assert v & 0xFFFF_FFFF == 0x100 + k, f"delay {d}: the data of agent 0's PutM were lost: {v:#x}"
        await t.access(1, t.load(16))          # make room for the next round
        await t.access(1, t.load(20))
    await t.check_directory()
    assert races > 0, "no snoop met a line in a write-back buffer: the race was never exercised"


@cocotb.test()
async def test_reservation_cleared_by_other(dut):
    """LR by agent 0, a store by agent 1 to the same line, SC by agent 0 fails and writes nothing"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    line = HOT[1]
    await t.access(0, t.atomic("lr", line, 0, 4))
    await t.access(1, t.store(line, 16, 4, 0x77))
    r = await t.access(0, t.atomic("sc", line, 0, 4, 0x55))
    assert r & 0xFFFF_FFFF == 1, f"SC answered {r:#x}"
    assert await t.access(1, t.load(line, 0)) & 0xFFFF_FFFF != 0x55
    await t.check_directory()


@cocotb.test()
async def test_reservation_kept_by_own_store(dut):
    """LR by agent 0, its own store to the same line, SC by agent 0 succeeds"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    line = HOT[2]
    await t.access(0, t.atomic("lr", line, 0, 4))
    await t.access(0, t.store(line, 16, 4, 0x77))
    r = await t.access(0, t.atomic("sc", line, 0, 4, 0x55))
    assert r & 0xFFFF_FFFF == 0, f"SC answered {r:#x}"
    assert await t.access(1, t.load(line, 0)) & 0xFFFF_FFFF == 0x55
    await t.check_directory()


async def dirty_lines(t, a, lines, base):
    """agent a writes word 0 of each line (so it holds them in M); returns the values"""
    vals = {}
    for k, ln in enumerate(lines):
        vals[ln] = base + k
        await t.access(a, t.store(ln, 0, 4, vals[ln]))
    return vals


@cocotb.test()
async def test_agent_offline_then_write(dut):
    """Agent 0 holds a line in M and leaves the directory (its PutM writes the line back); agent 1 then writes
    another word of it: agent 1 and agent 0 (back online) see both words"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    ln = HOT[0]
    await t.access(0, t.store(ln, 0, 4, 0xAAAA))
    assert await t.access(0, t.sleep(5)) == "done"
    await t.access(1, t.store(ln, 8, 4, 0xBBBB))
    assert await t.access(1, t.load(ln, 0)) & 0xFFFF_FFFF == 0xAAAA
    assert await t.access(0, t.load(ln, 0)) & 0xFFFF_FFFF == 0xAAAA
    assert await t.access(0, t.load(ln, 8)) & 0xFFFF_FFFF == 0xBBBB
    await t.check_directory()


@cocotb.test()
async def test_flush_writes_back_every_dirty_line(dut):
    """Agent 0 fills its L1D (8 lines in M: every set, both ways); after the flush the L2 has every value
    (agent 1 reads them) and agent 0 holds nothing (the directory check, the L1D's own assertion)"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    lines = [0, 4, 1, 5, 2, 6, 3, 7]           # every set, both ways
    vals = await dirty_lines(t, 0, lines, 0x5000)
    assert await t.access(0, t.sleep(10)) == "done"
    for ln, v in vals.items():
        assert await t.access(1, t.load(ln, 0)) & 0xFFFF_FFFF == v, f"line {ln}"
    await t.check_directory()


@cocotb.test()
async def test_flush_with_snoops_in_flight(dut):
    """While agent 0 flushes 8 dirty lines, the other agents load and store the same lines: every snoop meets
    the line in the L1D, in the write-back buffer or already gone; the values stay right"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    lines = [0, 4, 1, 5, 2, 6, 3, 7]
    for delay in range(0, 24, 3):
        await dirty_lines(t, 0, lines, 0x100 * delay)
        sl = t.submit(0, t.sleep(4))
        for _ in range(delay):
            await RisingEdge(dut.clk_i)
        ops = []
        for k, ln in enumerate(lines):
            b = 1 + k % (t.na - 1)
            ops.append(t.submit(b, t.load(ln, 0)))
            ops.append(t.submit(b, t.store(ln, 16, 4, 0x77 + k)))
        for op in ops:
            await op.done.wait()
        await sl.done.wait()
        await t.idle()
        for k, ln in enumerate(lines):
            assert await t.access(0, t.load(ln, 0)) & 0xFFFF_FFFF == 0x100 * delay + k
            assert await t.access(0, t.load(ln, 16)) & 0xFFFF_FFFF == 0x77 + k
    await t.check_directory()


@cocotb.test()
async def test_flush_abort_between_lines(dut):
    """An abort after 0..40 cycles of the flush: the L1D stops between lines (or, after the Offline, comes
    back online), answers aborted, and serves its core again with the right data"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    lines = [0, 4, 1, 5, 2, 6, 3, 7]
    for at in [0, 1, 2, 5, 9, 14, 20, 30, 40, "off"]:
        vals = await dirty_lines(t, 0, lines, 0x9000)
        r = await t.access(0, t.sleep(3, abort_at=at))
        assert r == "aborted", f"abort at {at}: {r}"
        for ln, v in vals.items():
            assert await t.access(0, t.load(ln, 0)) & 0xFFFF_FFFF == v
        await t.access(1, t.store(lines[0], 8, 4, 0x1234))
        assert await t.access(0, t.load(lines[0], 8)) & 0xFFFF_FFFF == 0x1234
    await t.check_directory()


@cocotb.test()
async def test_offline_clears_reservation(dut):
    """LR by agent 0, a sleep, then its SC fails and writes nothing (the reservation ends with Offline)"""
    t = Tester(dut, na_of(), stall_of())
    await t.reset()
    ln = HOT[3]
    await t.access(0, t.store(ln, 0, 4, 0x11))
    await t.access(0, t.atomic("lr", ln, 0, 4))
    assert await t.access(0, t.sleep(2)) == "done"
    r = await t.access(0, t.atomic("sc", ln, 0, 4, 0x55))
    assert r & 0xFFFF_FFFF == 1, f"SC answered {r:#x} after a sleep"
    assert await t.access(1, t.load(ln, 0)) & 0xFFFF_FFFF == 0x11
    await t.check_directory()


def sources():
    return [str(common.source(m)) for m in ("sram", "l1d", "xbar_route", "xbar", "l2_bank", "line_arb", "clk_gate")]


# (xlen, L1Ds, memory stall, banks, I/O agents). One bank: every L1D count, both XLENs, with and without
# memory stalls; 2 and 4 banks (the same 32 lines split by line % NB, the line ports merged by line_arb) and
# 1 and 2 I/O-coherent agents: a few configurations each
CONFIGS = [(x, na, st, 1, 0) for x in common.XLENS for na in (2, 3, 4) for st in ("0", "0.3")] + \
          [(64, 4, "0.3", nb, 0) for nb in (2, 4)] + [(32, 3, "0", nb, 0) for nb in (2, 4)] + \
          [(64, 2, "0.3", 1, 1), (64, 3, "0", 2, 2), (32, 2, "0.3", 2, 1), (32, 4, "0", 1, 2)]


def build(xlen, na, nb, nd):
    return [f"-GNA={na}", f"-GNB={nb}", f"-GND={nd}"]


@pytest.mark.parametrize("xlen,na,stall,nb,nd", CONFIGS)
def test_coherence_runner(xlen, na, stall, nb, nd):
    """Build NA L1Ds (4 sets x 2 ways) and ND I/O agents on 32 L2 lines in NB banks and run the tester"""
    common.run("coh_tb", __file__, xlen, extra_sources=sources(), build_args=build(xlen, na, nb, nd),
               extra_env={"NA": str(na), "COH_STALL": stall, "NB": str(nb), "ND": str(nd)})
