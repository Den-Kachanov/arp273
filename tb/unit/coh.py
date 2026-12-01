# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
The Python side of the coherent memory system (rtl/pkg/soc_pkg.sv, ADR 022): packing and unpacking of the
four channel structs, an agent that obeys MSI (answers snoops from what it holds), a line memory with
random stalls, and a reference memory. Used by the tests of the L2 bank, the L1s and the SoC.
"""

import random

import cocotb
from cocotb.triggers import FallingEdge, RisingEdge

LINE_BYTES, LINE_BITS, OFF_W, AGENT_W, TXN_W = 64, 512, 6, 5, 3

REQ = {n: i for i, n in enumerate(["GETS", "GETM", "PUTS", "PUTM", "READ_ONCE", "WRITE_ONCE", "ATOMIC", "CMO",
                                   "OFFLINE", "ONLINE"])}
SNP = {n: i for i, n in enumerate(["INV", "DOWNGRADE", "RECALL"])}
RSP = {n: i for i, n in enumerate(["INV_ACK", "SNP_DATA", "SNP_ACK"])}
GNT = {n: i for i, n in enumerate(["DATA_S", "DATA_M", "GRANT_M", "PUT_ACK", "READ_DATA", "WRITE_ACK",
                                   "ATOMIC_RESP", "CMO_ACK", "OFFLINE_ACK", "ONLINE_ACK"])}
GNT_NAME = {v: k for k, v in GNT.items()}
SNP_NAME = {v: k for k, v in SNP.items()}

# funct5 of the AMOs (riscv_pkg)
ATOP = {"add": 0b00000, "swap": 0b00001, "lr": 0b00010, "sc": 0b00011, "xor": 0b00100, "or": 0b01000,
        "and": 0b01100, "min": 0b10000, "max": 0b10100, "minu": 0b11000, "maxu": 0b11100}


def la_w(xlen):
    return xlen - OFF_W


def req_w(xlen):
    """width of soc_pkg::req_t"""
    return 4 + AGENT_W + TXN_W + la_w(xlen) + OFF_W + 5 + 1 + LINE_BYTES + LINE_BITS


GNT_W = 4 + AGENT_W + TXN_W + 1 + LINE_BITS


def _pack(fields):
    """fields: list of (value, width), first = most significant (packed struct order)"""
    v = 0
    for val, w in fields:
        v = (v << w) | (val & ((1 << w) - 1))
    return v


def _unpack(v, widths):
    out = []
    for w in reversed(widths):
        out.append(v & ((1 << w) - 1))
        v >>= w
    return list(reversed(out))


def pack_req(xlen, op, src, line, txn=0, offset=0, atop=0, alloc=1, strb=0, data=0):
    return _pack([(REQ[op], 4), (src, AGENT_W), (txn, TXN_W), (line, la_w(xlen)), (offset, OFF_W), (atop, 5),
                  (alloc, 1), (strb, LINE_BYTES), (data, LINE_BITS)])


def pack_rsp(xlen, op, src, line, dirty=0, data=0):
    return _pack([(RSP[op], 2), (src, AGENT_W), (line, la_w(xlen)), (dirty, 1), (data, LINE_BITS)])


def unpack_snp(xlen, v):
    op, dst, line = _unpack(v, [2, AGENT_W, la_w(xlen)])
    return SNP_NAME[op], dst, line


def unpack_gnt(v):
    op, dst, txn, err, data = _unpack(v, [4, AGENT_W, TXN_W, 1, LINE_BITS])
    return GNT_NAME[op], dst, txn, err, data


def pattern(line, salt=0):
    """a recognisable line of data: every 8-byte word differs"""
    rng = random.Random(line * 7919 + salt)
    return rng.getrandbits(LINE_BITS)


def word(data, off, nbytes):
    return (data >> (8 * off)) & ((1 << (8 * nbytes)) - 1)


def merge(old, new, strb):
    for b in range(LINE_BYTES):
        if (strb >> b) & 1:
            m = 0xFF << (8 * b)
            old = (old & ~m) | (new & m)
    return old


def to_signed(v, bits):
    return v - (1 << bits) if v >> (bits - 1) else v


def amo(op, old, operand, nbytes):
    """result of an AMO on nbytes-wide values (the semantics of amo_unit)"""
    m = (1 << (8 * nbytes)) - 1
    a, b = old & m, operand & m
    sa, sb = to_signed(a, 8 * nbytes), to_signed(b, 8 * nbytes)
    return {"add": a + b, "swap": b, "xor": a ^ b, "or": a | b, "and": a & b, "min": a if sa < sb else b,
            "max": a if sa > sb else b, "minu": min(a, b), "maxu": max(a, b)}[op] & m


class LineMemory:
    """the memory below the bank: one line per request; a write answers with an empty response"""

    def __init__(self, dut, stall=0.0, seed=1):
        self.dut, self.stall, self.rng = dut, stall, random.Random(seed)
        self.data = {}
        self.reads = self.writes = 0
        dut.mem_req_ready_i.value = 0
        dut.mem_rsp_valid_i.value = 0
        dut.mem_rsp_data_i.value = 0
        cocotb.start_soon(self._run())

    def read(self, line):
        return self.data.get(line, pattern(line))

    async def _run(self):
        dut, pend = self.dut, []
        while True:
            await FallingEdge(dut.clk_i)
            # the response of a request that has waited its latency
            dut.mem_rsp_valid_i.value = 0
            if pend and pend[0][0] <= 0:
                _, data = pend.pop(0)
                dut.mem_rsp_valid_i.value = 1
                dut.mem_rsp_data_i.value = data
            for p in pend:
                p[0] -= 1
            ready = self.rng.random() >= self.stall
            dut.mem_req_ready_i.value = int(ready)
            await RisingEdge(dut.clk_i)
            if not int(dut.rst_ni.value):
                pend.clear()                   # nothing of the bank counts before its reset
                continue
            if ready and int(dut.mem_req_valid_o.value):
                line = int(dut.mem_req_line_o.value)
                if int(dut.mem_req_we_o.value):
                    self.data[line] = int(dut.mem_req_data_o.value)
                    self.writes += 1
                    pend.append([self.rng.randrange(3), 0])
                else:
                    self.reads += 1
                    pend.append([self.rng.randrange(3), self.read(line)])


class Home:
    """drives the REQ and RSP channels of one bank, collects SNP and GNT, and lets agents answer snoops"""

    def __init__(self, dut, xlen):
        self.dut, self.xlen = dut, xlen
        self.reqq, self.rspq = [], []
        self.gnts, self.snps = [], []          # (cycle, ...) in the order they appeared
        self.agents = {}
        self.cycle = 0
        dut.req_valid_i.value = 0
        dut.rsp_valid_i.value = 0
        dut.snp_ready_i.value = 1
        dut.gnt_ready_i.value = 1
        cocotb.start_soon(self._run())

    def req(self, op, src, line, **kw):
        self.reqq.append(pack_req(self.xlen, op, src, line, **kw))

    def rsp(self, op, src, line, dirty=0, data=0):
        self.rspq.append(pack_rsp(self.xlen, op, src, line, dirty, data))

    async def _run(self):
        dut = self.dut
        while True:
            await FallingEdge(dut.clk_i)
            dut.req_valid_i.value = int(bool(self.reqq))
            if self.reqq:
                dut.req_i.value = self.reqq[0]
            dut.rsp_valid_i.value = int(bool(self.rspq))
            if self.rspq:
                dut.rsp_i.value = self.rspq[0]
            await RisingEdge(dut.clk_i)
            self.cycle += 1
            if not int(dut.rst_ni.value):
                continue                       # outputs are random until the reset has been seen
            if self.reqq and int(dut.req_ready_o.value):
                self.reqq.pop(0)
            if self.rspq and int(dut.rsp_ready_o.value):
                self.rspq.pop(0)
            if int(dut.snp_valid_o.value):
                s = unpack_snp(self.xlen, int(dut.snp_o.value))
                self.snps.append((self.cycle,) + s)
                if s[1] in self.agents:
                    self.agents[s[1]].snoop(*s)
            if int(dut.gnt_valid_o.value):
                g = unpack_gnt(int(dut.gnt_o.value))
                self.gnts.append((self.cycle,) + g)
                if g[1] in self.agents:
                    self.agents[g[1]].grant(self.cycle, *g)

    async def wait_gnts(self, n, limit=2000):
        for _ in range(limit):
            if len(self.gnts) >= n:
                return
            await RisingEdge(self.dut.clk_i)
        raise AssertionError(f"only {len(self.gnts)} of {n} grants after {limit} cycles: {self.gnts}")


class Agent:
    """an L1 that obeys MSI: holds lines in S or M, answers every snoop from what it holds"""

    def __init__(self, home, aid):
        self.home, self.id = home, aid
        self.state, self.data = {}, {}         # line -> "S"/"M", line -> data (also while a PutM is in flight)
        self.pending = None                    # (op, line) waiting for its grant
        self.results = []                      # grants in order
        self.on_grant = None                   # test hook: f(pending, op, data), called before the state changes
        home.agents[aid] = self

    def request(self, op, line, **kw):
        assert self.pending is None
        self.pending = (op, line)
        if op == "PUTM":
            kw.setdefault("data", self.data[line])
            kw.setdefault("strb", (1 << LINE_BYTES) - 1)
            self.state.pop(line, None)         # MI_A: the data stay for a recall
        elif op == "PUTS":
            self.state.pop(line, None)
        self.home.req(op, self.id, line, **kw)

    def snoop(self, op, dst, line):
        st = self.state.get(line)
        in_put = self.pending is not None and self.pending == ("PUTM", line)
        if op == "INV":
            if st == "S":
                del self.state[line]
            self.home.rsp("INV_ACK", self.id, line)
        elif st == "M" or (in_put and line in self.data):
            self.home.rsp("SNP_DATA", self.id, line, dirty=1, data=self.data[line])
            if st == "M":
                if op == "DOWNGRADE":
                    self.state[line] = "S"
                else:
                    del self.state[line]
            if in_put:
                self.data.pop(line, None)      # the PutM that follows is stale
        else:
            self.home.rsp("SNP_ACK", self.id, line)

    def grant(self, cycle, op, dst, txn, err, data):
        self.results.append((op, data))
        if self.pending is None:
            return
        if self.on_grant:
            self.on_grant(self.pending, op, data)
        line = self.pending[1]
        if op == "DATA_S":
            self.state[line], self.data[line] = "S", data
        elif op == "DATA_M":
            self.state[line], self.data[line] = "M", data
        elif op == "GRANT_M":
            self.state[line] = "M"
        elif op == "PUT_ACK":
            self.data.pop(line, None)
        self.pending = None

    def store(self, line, data):
        """a store hit: only in M"""
        assert self.state.get(line) == "M"
        self.data[line] = data

    async def wait(self, limit=2000):
        for _ in range(limit):
            if self.pending is None:
                return self.results[-1]
            await RisingEdge(self.home.dut.clk_i)
        raise AssertionError(f"agent {self.id}: no grant for {self.pending} after {limit} cycles")


def unpack_req(xlen, v):
    op, src, txn, line, offset, atop, alloc, strb, data = _unpack(
        v, [4, AGENT_W, TXN_W, la_w(xlen), OFF_W, 5, 1, LINE_BYTES, LINE_BITS])
    return {"op": {i: n for n, i in REQ.items()}[op], "src": src, "txn": txn, "line": line, "offset": offset,
            "atop": atop, "alloc": alloc, "strb": strb, "data": data}


def unpack_rsp(xlen, v):
    op, src, line, dirty, data = _unpack(v, [2, AGENT_W, la_w(xlen), 1, LINE_BITS])
    return {"op": {i: n for n, i in RSP.items()}[op], "src": src, "line": line, "dirty": dirty, "data": data}


def pack_snp(xlen, op, dst, line):
    return _pack([(SNP[op], 2), (dst, AGENT_W), (line, la_w(xlen))])


def pack_gnt(op, dst, data=0, txn=0, err=0):
    return _pack([(GNT[op], 4), (dst, AGENT_W), (txn, TXN_W), (err, 1), (data, LINE_BITS)])


class HomeModel:
    """the home seen by one L1: memory, the L1's state per line, grants after random delays.

    Grants for lines in `hold` wait until release(line). Snoops are sent by the test with snoop().
    """

    def __init__(self, dut, xlen, aid=0, seed=1, max_delay=4):
        self.dut, self.xlen, self.aid = dut, xlen, aid
        self.rng = random.Random(seed)
        self.max_delay = max_delay
        self.mem, self.state = {}, {}
        self.reqs, self.rsps = [], []          # everything the L1 sent, in order
        self.gntq, self.snpq = [], []          # [delay, packed] / packed
        self.hold, self.held = set(), []
        self.resv = None
        self.has_snp = hasattr(dut, "snp_valid_i")   # an L1I has only REQ and GNT
        dut.req_ready_i.value = 0
        if self.has_snp:
            dut.snp_valid_i.value = 0
            dut.rsp_ready_i.value = 1
        dut.gnt_valid_i.value = 0
        cocotb.start_soon(self._run())

    def read(self, line):
        return self.mem.get(line, pattern(line))

    def snoop(self, op, line):
        self.snpq.append(pack_snp(self.xlen, op, self.aid, line))

    def release(self, line):
        self.hold.discard(line)
        for d, _ln, g in [h for h in self.held if h[1] == line]:
            self.gntq.append([d, g])
        self.held = [h for h in self.held if h[1] != line]

    def _grant(self, line, g):
        d = self.rng.randrange(self.max_delay + 1)
        if line in self.hold:
            self.held.append((d, line, g))
        else:
            self.gntq.append([d, g])

    def _serve(self, r):
        ln, op = r["line"], r["op"]
        if op == "GETS":
            self.state[ln] = "S"
            self._grant(ln, pack_gnt("DATA_S", self.aid, self.read(ln)))
        elif op == "GETM":
            g = pack_gnt("GRANT_M", self.aid) if self.state.get(ln) == "S" else \
                pack_gnt("DATA_M", self.aid, self.read(ln))
            self.state[ln] = "M"
            self._grant(ln, g)
        elif op == "PUTM":
            if self.state.get(ln) == "M":
                self.mem[ln] = r["data"]
            self.state.pop(ln, None)
            self._grant(ln, pack_gnt("PUT_ACK", self.aid))
        elif op == "PUTS":
            self.state.pop(ln, None)
            self._grant(ln, pack_gnt("PUT_ACK", self.aid))
        elif op == "READ_ONCE":
            self._grant(ln, pack_gnt("READ_DATA", self.aid, self.read(ln)))
        elif op == "ATOMIC":
            assert self.state.get(ln) is None, f"atomic to {ln:#x} while the L1 holds it"
            old = self.read(ln)
            off, strb = r["offset"], r["strb"]
            n = bin(strb).count("1")
            name = {v: k for k, v in ATOP.items()}[r["atop"]]
            resp = old
            if name == "lr":
                self.resv = ln
            elif name == "sc":
                ok = self.resv == ln
                self.resv = None
                if ok:
                    self.mem[ln] = merge(old, r["data"], strb)
                resp = (0 if ok else 1) << (8 * off)
            else:
                v = amo(name, word(old, off, n), word(r["data"], off, n), n)
                self.mem[ln] = merge(old, v << (8 * off), strb)
            self._grant(ln, pack_gnt("ATOMIC_RESP", self.aid, resp))
        else:
            raise AssertionError(f"unexpected request {op}")

    async def _run(self):
        dut = self.dut
        while True:
            await FallingEdge(dut.clk_i)
            ready = self.rng.random() < 0.7
            dut.req_ready_i.value = int(ready)
            if self.has_snp:
                dut.snp_valid_i.value = int(bool(self.snpq))
                if self.snpq:
                    dut.snp_i.value = self.snpq[0]
            due = [g for g in self.gntq if g[0] <= 0]
            dut.gnt_valid_i.value = int(bool(due))
            if due:
                dut.gnt_i.value = due[0][1]
            await RisingEdge(dut.clk_i)
            if not int(dut.rst_ni.value):
                continue
            if due and int(dut.gnt_ready_o.value):
                self.gntq.remove(due[0])
            for g in self.gntq:
                g[0] -= 1
            if self.snpq and int(dut.snp_ready_o.value):
                self.snpq.pop(0)
            if self.has_snp and int(dut.rsp_valid_o.value):
                self.rsps.append(unpack_rsp(self.xlen, int(dut.rsp_o.value)))
            if ready and int(dut.req_valid_o.value):
                r = unpack_req(self.xlen, int(dut.req_o.value))
                self.reqs.append(r)
                self._serve(r)


class CorePort:
    """the data port of core_pipe driven by a test: one request at a time, valid until ready"""

    def __init__(self, dut, xlen):
        self.dut, self.xlen = dut, xlen
        for s in ("valid", "addr", "we", "wstrb", "wdata", "amo", "atop"):
            getattr(dut, f"core_req_{s}_i").value = 0

    async def access(self, addr, we=0, wstrb=0, wdata=0, amo=0, atop=0, limit=500):
        dut = self.dut
        await FallingEdge(dut.clk_i)
        dut.core_req_valid_i.value = 1
        dut.core_req_addr_i.value = addr
        dut.core_req_we_i.value = we
        dut.core_req_wstrb_i.value = wstrb if (we or amo) else (1 << (self.xlen // 8)) - 1
        dut.core_req_wdata_i.value = wdata
        dut.core_req_amo_i.value = amo
        dut.core_req_atop_i.value = atop
        for _ in range(limit):
            await RisingEdge(dut.clk_i)
            if int(dut.core_req_ready_o.value):
                break
        else:
            raise AssertionError(f"request {addr:#x} not accepted")
        await FallingEdge(dut.clk_i)
        dut.core_req_valid_i.value = 0
        # the response is sampled at the clock edge that ends its cycle (as the core takes it)
        for _ in range(limit):
            await RisingEdge(dut.clk_i)
            if int(dut.core_rsp_valid_o.value):
                data = int(dut.core_rsp_data_o.value)
                await FallingEdge(dut.clk_i)   # counters and state of that edge are visible from here
                return data
        raise AssertionError(f"no response for {addr:#x}")

    async def load(self, addr):
        return await self.access(addr)

    async def store(self, addr, data, wstrb=None):
        n = self.xlen // 8
        return await self.access(addr, 1, (1 << n) - 1 if wstrb is None else wstrb, data)
