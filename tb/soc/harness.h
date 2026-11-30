// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov
// What the two SoC harnesses share (tb/soc/flat.cpp for rtl/soc/soc_flat.sv, tb/soc/main.cpp for the cached
// rtl/soc/soc_top.sv): the 1 MiB RAM image at 0x8000_0000, reading fields of wide outputs, the random
// stalls, the commit log in the format of `spike -p<N> --log-commits`, and the end of a run.
//
// A run ends on a *committed* store to tohost from any hart (the commit trace, not a memory port: with a
// write-back L1D the store may never leave the cache). Exit code = the stored value >> 1.

#pragma once

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <vector>

#include "verilated.h"
#if VM_TRACE
#include "verilated_vcd_c.h"
static VerilatedVcdC *tfp = nullptr;
static uint64_t trace_time = 0;
#endif

static const uint64_t BASE = 0x80000000ull;
static const uint64_t SIZE = 1ull << 20;
static std::vector<uint8_t> mem(SIZE, 0);

static bool in_ram(uint64_t addr, unsigned n)
{
	return addr >= BASE && addr - BASE <= SIZE - n;
}

static uint64_t read_le(uint64_t addr, unsigned n)
{
	uint64_t v = 0;
	if (!in_ram(addr, n))
		return 0;
	for (unsigned i = 0; i < n; i++)
		v |= (uint64_t)mem[addr - BASE + i] << (8 * i);
	return v;
}

static void write_strb(uint64_t base, uint64_t wdata, unsigned strb)
{
	for (unsigned i = 0; i < 8; i++)
		if (((strb >> i) & 1) && in_ram(base + i, 1))
			mem[base + i - BASE] = (wdata >> (8 * i)) & 0xFF;
}

static bool load_image(const char *path)
{
	std::ifstream in(path, std::ios::binary);
	std::vector<uint8_t> image((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
	if (image.empty() || image.size() > SIZE)
		return false;
	for (size_t i = 0; i < image.size(); i++)
		mem[i] = image[i];
	return true;
}

// n bits from bit lo of an output of any width (Verilator: plain integers up to 64 bits, VlWide above)
static uint64_t field(uint64_t v, unsigned lo, unsigned n)
{
	return n >= 64 ? v >> lo : (v >> lo) & ((1ull << n) - 1);
}

template <std::size_t W>
static uint64_t field(const VlWide<W> &v, unsigned lo, unsigned n)
{
	uint64_t r = 0;
	for (unsigned i = 0; i < n; i++) {
		unsigned b = lo + i;
		if ((v[b / 32] >> (b % 32)) & 1)
			r |= 1ull << i;
	}
	return r;
}

static uint64_t rng_state = 1;
static uint64_t rng()
{
	rng_state ^= rng_state << 13;
	rng_state ^= rng_state >> 7;
	rng_state ^= rng_state << 17;
	return rng_state;
}

// env MEM_STALL (0..1): a port is not ready with that probability and answers 1..4 cycles later;
// env MEM_LAT: fixed extra cycles before every response (both SoCs, so they can be compared at one latency)
struct mem_timing_t {
	double stall = 0.0;
	unsigned lat = 0;
	void init()
	{
		stall = getenv("MEM_STALL") ? atof(getenv("MEM_STALL")) : 0.0;
		lat = getenv("MEM_LAT") ? (unsigned)atoi(getenv("MEM_LAT")) : 0;
		rng_state = getenv("MEM_SEED") ? strtoull(getenv("MEM_SEED"), nullptr, 10) | 1 : 1;
	}
	bool ready() { return stall <= 0.0 || (double)(rng() % 1000000) / 1e6 >= stall; }
	unsigned latency() { return 1 + lat + (stall <= 0.0 ? 0 : (unsigned)(rng() % 4)); }
};

template <class T>
static void tick(T *top)
{
#if VM_TRACE
	if (tfp)
		tfp->dump(trace_time++);
#endif
	top->clk_i = 1;
	top->eval();
	top->clk_i = 0;
	top->eval();
}

template <class T>
static void trace_open(T *top)
{
#if VM_TRACE
	if (getenv("VCD_FILE")) {
		tfp = new VerilatedVcdC;
		top->trace(tfp, 99);
		tfp->open(getenv("VCD_FILE"));
	}
#else
	(void)top;
#endif
}

static void trace_close()
{
#if VM_TRACE
	if (tfp)
		tfp->close();
#endif
}

// the value of the bytes `strb` selects, as Spike logs a store
static uint64_t store_value(uint64_t wdata, unsigned strb, unsigned *count)
{
	unsigned first = 0, n = 0;
	while (first < 8 && !((strb >> first) & 1))
		first++;
	for (unsigned i = first; i < 8 && ((strb >> i) & 1); i++)
		n++;
	uint64_t value = 0;
	for (unsigned i = 0; i < n; i++)
		value |= ((wdata >> (8 * (first + i))) & 0xFF) << (8 * i);
	*count = n;
	return value;
}

// the new memory value of an AMO from the old one (the loaded rd value) and the operand
static uint64_t amo_result(unsigned f5, uint64_t old, uint64_t opd, unsigned n)
{
	uint64_t m = n == 8 ? ~0ull : 0xFFFFFFFFull;
	old &= m;
	opd &= m;
	int64_t so = n == 8 ? (int64_t)old : (int64_t)(int32_t)old, sb = n == 8 ? (int64_t)opd : (int64_t)(int32_t)opd;
	switch (f5) {
	case 0x01: return opd;
	case 0x04: return old ^ opd;
	case 0x08: return old | opd;
	case 0x0C: return old & opd;
	case 0x10: return so < sb ? old : opd;
	case 0x14: return so > sb ? old : opd;
	case 0x18: return old < opd ? old : opd;
	case 0x1C: return old > opd ? old : opd;
	default: return (old + opd) & m;
	}
}

// One cycle of the commit trace: the log lines of every hart that commits, in hart order. An AMO is logged
// as Spike does (the read and the new value); an SC only when it succeeded; LR as a read. Returns true on
// a committed store to tohost; exit_code gets its value >> 1.
template <class T>
static bool log_commits(T *top, FILE *log, unsigned harts, uint64_t tohost, uint64_t *exit_code)
{
	const unsigned X = 64, S = 8;
	bool done = false;
	for (unsigned h = 0; h < harts; h++) {
		if (!field(top->commit_valid_o, h, 1))
			continue;
		uint64_t pc = field(top->commit_pc_o, h * X, X);
		unsigned inst = (unsigned)field(top->commit_inst_o, h * 32, 32);
		uint64_t rdata = field(top->commit_data_o, h * X, X);
		fprintf(log, "core %3u: 3 0x%016llx (0x%08x)", h, (unsigned long long)pc, inst);
		if (field(top->commit_we_o, h, 1))
			fprintf(log, " x%-2u 0x%016llx", (unsigned)field(top->commit_rd_o, h * 5, 5), (unsigned long long)rdata);
		uint64_t maddr = field(top->commit_mem_addr_o, h * X, X);
		uint64_t wdata = field(top->commit_mem_wdata_o, h * X, X);
		unsigned wstrb = (unsigned)field(top->commit_mem_wstrb_o, h * S, S);
		bool is_amo = (inst & 0x7f) == 0x2f;
		unsigned f5 = inst >> 27, n = 0;
		if (is_amo && f5 != 0x02 && f5 != 0x03) {
			unsigned w = ((inst >> 12) & 7) == 3 ? 8 : 4;
			uint64_t opd = store_value(wdata, wstrb, &n);
			fprintf(log, " mem 0x%016llx mem 0x%016llx 0x%0*llx", (unsigned long long)maddr, (unsigned long long)maddr,
				(int)(2 * w), (unsigned long long)amo_result(f5, rdata, opd, w));
		} else if (is_amo && f5 == 0x03) {
			if (rdata == 0) {
				uint64_t v = store_value(wdata, wstrb, &n);
				fprintf(log, " mem 0x%016llx 0x%0*llx", (unsigned long long)maddr, (int)(2 * n), (unsigned long long)v);
			}
		} else {
			if (field(top->commit_mem_re_o, h, 1))
				fprintf(log, " mem 0x%016llx", (unsigned long long)maddr);
			if (field(top->commit_mem_we_o, h, 1) && wstrb) {
				uint64_t v = store_value(wdata, wstrb, &n);
				fprintf(log, " mem 0x%016llx 0x%0*llx", (unsigned long long)maddr, (int)(2 * n), (unsigned long long)v);
				if (maddr == (tohost & ~7ull) && (wstrb & 1)) {
					*exit_code = (wdata & 0xFFFFFFFFull) >> 1;
					done = true;
				}
			}
		}
		fprintf(log, "\n");
	}
	return done;
}

// exceptions of this cycle: with TRAP_STOP (the default) the first one ends the run; returns true then
template <class T>
static bool check_traps(T *top, unsigned harts, bool trap_stop, uint64_t *ntraps)
{
	bool stop = false;
	for (unsigned h = 0; h < harts; h++) {
		if (!field(top->trap_o, h, 1))
			continue;
		if (!trap_stop) {
			(*ntraps)++;
			continue;
		}
		fprintf(stderr, "hart %u: trap at pc 0x%016llx, instruction 0x%08x\n", h,
			(unsigned long long)field(top->commit_pc_o, h * 64, 64), (unsigned)field(top->commit_inst_o, h * 32, 32));
		stop = true;
	}
	return stop;
}

template <class T>
static void report(T *top, unsigned harts, uint64_t exit_code, uint64_t ntraps)
{
	fprintf(stderr, "exit code %llu\n", (unsigned long long)exit_code);
	for (unsigned h = 0; h < harts; h++) {
		uint64_t cycles = field(top->perf_cycles_o, h * 64, 64), instret = field(top->perf_instret_o, h * 64, 64);
		fprintf(stderr, "hart %u: cycles %llu instret %llu", h, (unsigned long long)cycles, (unsigned long long)instret);
		if (instret)
			fprintf(stderr, " CPI %.3f", (double)cycles / (double)instret);
		fprintf(stderr, "\n");
	}
	if (ntraps)
		fprintf(stderr, "exceptions taken %llu\n", (unsigned long long)ntraps);
}

static void uart_store(uint64_t addr, uint64_t wdata, unsigned wstrb)
{
	if (addr == 0x10000000ull && (wstrb & 1)) {
		putchar((int)(wdata & 0xFF));
		fflush(stdout);
	}
}
