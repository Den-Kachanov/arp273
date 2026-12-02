# L2 control block (`rtl/cache/l2_ctrl.sv`)

Registers of the shared L2 on the uncached path; `soc_top` maps them at `0x0300_1000`–`0x0300_1FFF`
(plan 4.3, [design](../design/caches-power.md) "Counters"). Every register is 64 bits.

![The L2 control block](../img/l2_ctrl.svg)

| Offset | Register | Access |
|---|---|---|
| `0x000 + 8·a` | Way mask of agent `a`: the L2 ways its misses may allocate in. Reset: all ways. Bits above `WAYS` read 0 | read/write |
| `0x400 + 8·(16·b + k)` | Counter `k` of bank `b`, in the order of `soc_pkg::l2_perf_t`: hits, misses, upgrades, recalls, invs, back_invs, atomics, mem_reads, mem_writes | read |
| `0x800` | `NBANKS` in bits 15:0, `WAYS` in 31:16, `NAGENTS` in 47:32 | read |

Agents are numbered as in `soc_top`: hart `h`'s L1D is `2h`, its L1I `2h + 1`, then the I/O-coherent ports.

**Masks.** A bank chooses a miss's victim only among the requester's ways (an invalid way first, then the
pseudo-LRU way, then any way without a transaction). A cache (agent `< NCPU`, its `GetS`/`GetM` must
allocate) cannot be given a zero mask: such a write is ignored and the register keeps its value. An I/O
agent with a zero mask allocates nothing: its misses are served from memory ([l2_bank](l2_bank.md#way-masks-and-requests-without-allocation)).
Typical use: give the GPU two of the eight ways (or none, for streaming data), so that it cannot evict the
CPUs' working set.

**Counters.** A read returns the value of the cycle the request is taken. With XLEN = 32 a register is read as
two halves; the counters keep counting between them, so software reads the high half, the low half and the
high half again (as for `mcycle` on RV32).

Port: the data-port protocol of the cores, as the [CLINT](clint.md): always ready, one response one cycle
after the request, writes by byte strobe, other addresses read 0 and ignore writes.

| Parameter | Default | Meaning |
|---|---|---|
| `NAGENTS` | 2 | agents (masks) |
| `NCPU` | 2 | the first `NCPU` agents are caches (no zero mask) |
| `WAYS` | 8 | ways of a bank (1–64) |
| `NBANKS` | 1 | banks (counters) |

## Testing

`tb/unit/test_l2_ctrl.py`, `make unit T=l2_ctrl`, 4 agents (2 caches), 8 ways, 2 banks, XLEN 64 and 32:
reset values, masks of an I/O agent (zero included), bits above `WAYS`, byte strobes, a zero mask of a cache
ignored, counters read while they count (each read between the values around it, never decreasing, one near
the top of 64 bits), the geometry register, unmapped addresses. In the SoC
(`test_soc_cached.py::test_l2_ctrl_from_software`) a program reads the geometry and the miss counter, sets
masks (a zero mask of the L1D is ignored) and, with the L1D limited to one way, makes three lines of one set
evict each other (back-invalidations counted). Mutation check: `scripts/mutants/l2_ctrl.py`.
