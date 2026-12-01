# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
An I/O-coherent agent (plan 4.3: the GPU or a DMA engine as the home sees it): it holds no line and speaks only
ReadOnce, WriteOnce (any strobes) and Atomic (AMOs, LR, SC), with the alloc hint, several requests in flight
(one transaction id each). IoPort keeps the requests of one port; the test bench drives the packed signals of
all ports (tb/unit/test_coherence.py) and tells the port what was taken and granted. random_io_ops makes the
traffic of the random tester.
"""

import coh
from cocotb.triggers import Event

AMOS = ["add", "swap", "xor", "or", "and", "min", "max", "minu", "maxu"]
FULL = (1 << coh.LINE_BYTES) - 1


class IoOp:
    """kind: read, write or atomic (atop a name of coh.ATOP); off and strb in the line"""

    def __init__(self, kind, line, strb=0, data=0, atop=None, off=0, alloc=1):
        self.kind, self.line, self.strb, self.data, self.atop, self.off, self.alloc = \
            kind, line, strb, data, atop, off, alloc
        self.done, self.rsp, self.seen = Event(), None, None
        self.since = self.txn = None
        self.sent = self.granted = None        # cycles: taken by the port, answered

    def req_op(self):
        return {"read": "READ_ONCE", "write": "WRITE_ONCE", "atomic": "ATOMIC"}[self.kind]


class IoPort:
    def __init__(self, agent_id, depth=4):
        self.id, self.depth = agent_id, depth
        self.queue, self.flight = [], {}       # not yet taken; txn -> taken and not answered
        self.done = []

    def offer(self, xlen):
        """the packed request at the head of the queue, or None (no free transaction id)"""
        if not self.queue or len(self.flight) >= self.depth:
            return None
        op = self.queue[0]
        txn = next(t for t in range(1 << coh.TXN_W) if t not in self.flight)
        op.txn = txn
        return coh.pack_req(xlen, op.req_op(), self.id, op.line, txn=txn, offset=op.off,
                            atop=coh.ATOP[op.atop] if op.kind == "atomic" else 0, alloc=op.alloc,
                            strb=op.strb, data=op.data)

    def taken(self, cycle):
        op = self.queue.pop(0)
        op.sent = cycle
        self.flight[op.txn] = op

    def busy(self):
        return bool(self.queue or self.flight)


def read(line, alloc=1):
    return IoOp("read", line, alloc=alloc)


def write(line, strb, data, alloc=1):
    return IoOp("write", line, strb=strb, data=data, alloc=alloc)


def atomic(name, line, off, n, value=0, alloc=1):
    strb = ((1 << n) - 1) << off
    return IoOp("atomic", line, strb=strb, data=(value & ((1 << (8 * n)) - 1)) << (8 * off), atop=name, off=off,
                alloc=alloc)


def random_io_ops(rng, count, lines, xlen):
    """ReadOnce, WriteOnce with random strobes (now and then a whole line), AMOs, LR/SC pairs, lone SCs; the
    alloc hint random. The home runs .D atomics only with XLEN 64"""
    ops = []
    sizes = [4, 8] if xlen == 64 else [4]
    while len(ops) < count:
        line = rng.choice(lines)
        alloc = rng.choice([0, 1])
        r = rng.random()
        if r < 0.40:
            ops.append(read(line, alloc))
        elif r < 0.75:
            if rng.random() < 0.15:
                strb = FULL
            elif rng.random() < 0.5:
                w = rng.randrange(8)                       # one 8-byte word, some of its bytes
                strb = rng.randrange(1, 256) << (8 * w)
            else:
                strb = rng.getrandbits(coh.LINE_BYTES) or 1
            ops.append(write(line, strb, rng.getrandbits(coh.LINE_BITS), alloc))
        else:
            n = rng.choice(sizes)
            off = rng.choice([0, 8]) + (rng.choice([0, 4]) if n == 4 else 0)
            if r < 0.90:
                ops.append(atomic(rng.choice(AMOS), line, off, n, rng.getrandbits(64), alloc))
            elif r < 0.92:
                ops.append(atomic("sc", line, off, n, rng.getrandbits(64), alloc))
            else:
                ops.append(atomic("lr", line, off, n, 0, alloc))
                ops.append(atomic("sc", line, off, n, rng.getrandbits(64), alloc))
    return ops
