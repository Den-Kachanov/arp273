// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov
// Verilator harness for the cores (XLEN = 64): loads a flat binary at 0x8000_0000, runs until the
// program writes to tohost or the core traps, prints a commit log in the style of
// `spike --log-commits` and the performance counters.
//
// Built twice from this file (the model class is Vtop in both, verilator --prefix Vtop):
//   default  the single-cycle core: combinational memories (ADR 008)
//   -DPIPE   the pipelined core: valid/ready ports, response one cycle or more later (ADR 013).
//            The memory is a synchronous BRAM (always ready, one cycle) unless env MEM_STALL sets
//            the probability that a port is not ready in a cycle; then the response also comes
//            0..3 cycles later at random (env MEM_SEED, default 1)
//   -DPIPE -DRELEASE  the pipelined core built with DEBUG = 0: no commit trace, so the program ends
//            when the data port accepts the store to tohost, and no commit log is written.
//            The debug pipeline build ends at the same point when env END_ON_STORE=1: then both
//            builds read the counters in the same cycle (make release-check compares them).
//            The pipelined core takes exceptions (ADR 014): by default the run still stops at the first
//            one (trap_o), as the C programs install no handler; env TRAP_STOP=0 lets the core enter its
//            handler at mtvec (riscv-tests end with ECALL, and their handler writes tohost)
// A byte stored to 0x1000_0000 (UART transmit register) is printed to stdout (CoreMark's report).
// Built with --coverage-toggle (scripts/energy.py), it writes the toggle counts to env COVERAGE_FILE.
// Built with --trace (scripts/pipeview.py), it writes a VCD to env VCD_FILE: one sample per cycle, taken
// just before the clock edge, so every signal shows the value it has during that cycle.

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <vector>

#include "Vtop.h"
#if VM_TRACE
#include "verilated_vcd_c.h"
static VerilatedVcdC *tfp = nullptr;
static uint64_t trace_time = 0;
#endif
#include "verilated.h"

static const uint64_t BASE = 0x80000000ull;
static const uint64_t SIZE = 1ull << 20;
static std::vector<uint8_t> mem(SIZE, 0);

static bool in_ram(uint64_t addr, unsigned n)
{
	// written without addr + n: a garbage address near 2^64 would wrap around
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

// write the bytes selected by strb of an 8-byte word at base
static void write_strb(uint64_t base, uint64_t wdata, unsigned strb)
{
	for (unsigned i = 0; i < 8; i++)
		if (((strb >> i) & 1) && in_ram(base + i, 1))
			mem[base + i - BASE] = (wdata >> (8 * i)) & 0xFF;
}

// UART transmit register at 0x1000_0000 (the planned SoC address, and Spike's ns16550): a byte
// stored there goes to stdout
static const uint64_t UART_THR = 0x10000000ull;
static void uart_store(uint64_t base, uint64_t wdata, unsigned strb)
{
	if (base == UART_THR && (strb & 1)) {
		putchar((int)(wdata & 0xFF));
		fflush(stdout);
	}
}

// log a store the way Spike does: address of the first byte and the value of the stored bytes;
// return the value
static uint64_t log_store(FILE *log, uint64_t addr, uint64_t wdata, unsigned strb)
{
	unsigned first = 0, count = 0;
	while (!((strb >> first) & 1))
		first++;
	for (unsigned i = first; i < 8 && ((strb >> i) & 1); i++)
		count++;
	uint64_t value = 0;
	for (unsigned i = 0; i < count; i++)
		value |= ((wdata >> (8 * (first + i))) & 0xFF) << (8 * i);
	fprintf(log, " mem 0x%016llx 0x%0*llx", (unsigned long long)addr, (int)(2 * count),
		(unsigned long long)value);
	return value;
}

#ifdef PIPE
// A extension (ADR 019): the memory side executes the atomics, as the L2 will. The lanes of the
// access come in the strobes (LR included); the response is the old word (LR, AMOs) or the SC result
// in the lane (0 = stored, 1 = failed). One reservation, at the exact address of the LR, as in Spike;
// every SC clears it
static bool resv_valid = false;
static uint64_t resv_addr = 0;
static uint64_t amo_value = 0;   // the value the last AMO stored, for the commit log
static bool sc_ok = false;       // whether the last SC stored

// CLINT of one hart at 0x0200_0000 (as rtl/soc/clint.sv and Spike): msip at +0, mtimecmp at +0x4000,
// mtime at +0xBFF8, counting cycles. The interrupt lines follow the state one cycle later, as in the RTL
static const uint64_t CLINT = 0x02000000ull;
static uint64_t mtime = 0, mtimecmp = ~0ull;
static unsigned msip = 0;

static bool clint_owns(uint64_t addr)
{
	return addr >= CLINT && addr < CLINT + 0x10000;
}

static uint8_t *clint_byte(uint64_t a)
{
	if (a >= CLINT + 0x4000 && a < CLINT + 0x4008)
		return (uint8_t *)&mtimecmp + (a - CLINT - 0x4000);   // little-endian host
	if (a >= CLINT + 0xBFF8 && a < CLINT + 0xC000)
		return (uint8_t *)&mtime + (a - CLINT - 0xBFF8);
	return nullptr;
}

static uint64_t clint_access(uint64_t addr, bool we, uint64_t wdata, unsigned strb)
{
	uint64_t v = 0;
	for (unsigned i = 0; i < 8; i++) {
		uint64_t a = addr + i;
		uint8_t *b = clint_byte(a);
		if (we && ((strb >> i) & 1)) {
			uint8_t d = (wdata >> (8 * i)) & 0xFF;
			if (a == CLINT)
				msip = d & 1;
			else if (b)
				*b = d;
		} else if (!we) {
			v |= (uint64_t)(a == CLINT ? msip : (b ? *b : 0)) << (8 * i);
		}
	}
	return we ? 0 : v;
}

static uint64_t amo_execute(uint64_t addr, unsigned atop, uint64_t wdata, unsigned strb)
{
	unsigned off = 0, n = 0;
	while (off < 8 && !((strb >> off) & 1))
		off++;
	for (unsigned i = off; i < 8 && ((strb >> i) & 1); i++)
		n++;
	uint64_t word = read_le(addr, 8);
	uint64_t mask = n == 8 ? ~0ull : ((1ull << (8 * n)) - 1);
	uint64_t a = (word >> (8 * off)) & mask, b = (wdata >> (8 * off)) & mask;
	int64_t sa = n == 8 ? (int64_t)a : (int64_t)(int32_t)a, sb = n == 8 ? (int64_t)b : (int64_t)(int32_t)b;
	uint64_t r = a;
	switch (atop) {
	case 0x02:  // LR
		resv_valid = true;
		resv_addr = addr + off;
		return word;
	case 0x03:  // SC
		sc_ok = resv_valid && resv_addr == addr + off;
		resv_valid = false;
		if (sc_ok)
			write_strb(addr, wdata, strb);
		return (uint64_t)(sc_ok ? 0 : 1) << (8 * off);
	case 0x00: r = a + b; break;
	case 0x01: r = b; break;
	case 0x04: r = a ^ b; break;
	case 0x08: r = a | b; break;
	case 0x0c: r = a & b; break;
	case 0x10: r = sa < sb ? a : b; break;
	case 0x14: r = sa > sb ? a : b; break;
	case 0x18: r = a < b ? a : b; break;
	case 0x1c: r = a > b ? a : b; break;
	default:
		fprintf(stderr, "unknown atomic operation %u\n", atop);
		break;
	}
	amo_value = r & mask;
	write_strb(addr, (r & mask) << (8 * off), strb);
	return word;
}
#endif

// GATE_WFI=1 (pipelined core): the clock gate of soc_top around the core (plan 5). A register on the free
// clock takes sleep_o every cycle; while it is set and no interrupt line enabled in wake_en_o is high, the core
// gets no clock edge (the harness, the memories and mtime go on). mcycle then counts only the core's clock
static bool gate_wfi = false, sleep_q = false;

static void tick(Vtop *top)
{
#if VM_TRACE
	if (tfp)
		tfp->dump(trace_time++);
#endif
	bool open = true;
#ifdef PIPE
	unsigned lines = (top->irq_meip_i << 2) | (top->irq_mtip_i << 1) | top->irq_msip_i;
	open = !sleep_q || (lines & top->wake_en_o);
	sleep_q = gate_wfi && top->sleep_o;
#endif
	if (open) {
		top->clk_i = 1;
		top->eval();
	}
	top->clk_i = 0;
	top->eval();
}

#ifdef PIPE
static uint64_t rng_state = 1;
static uint64_t rng()
{
	// xorshift64: reproducible from MEM_SEED
	rng_state ^= rng_state << 13;
	rng_state ^= rng_state >> 7;
	rng_state ^= rng_state << 17;
	return rng_state;
}

struct pending_t {
	bool     busy = false;
	uint64_t due = 0;
	uint64_t data = 0;
};
#endif

int main(int argc, char **argv)
{
	if (argc < 4) {
		fprintf(stderr, "usage: %s program.bin commit.log tohost_hex [max_cycles]\n", argv[0]);
		return 2;
	}
	std::ifstream in(argv[1], std::ios::binary);
	if (!in) {
		fprintf(stderr, "cannot open %s\n", argv[1]);
		return 2;
	}
	std::vector<uint8_t> image((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
	if (image.size() > SIZE) {
		fprintf(stderr, "program does not fit in 1 MiB\n");
		return 2;
	}
	for (size_t i = 0; i < image.size(); i++)
		mem[i] = image[i];

	FILE *log = fopen(argv[2], "w");
	if (!log) {
		fprintf(stderr, "cannot open %s\n", argv[2]);
		return 2;
	}
	uint64_t tohost = strtoull(argv[3], nullptr, 16);
	uint64_t max_cycles = argc > 4 ? strtoull(argv[4], nullptr, 10) : 1000000;

	// registers without reset start with random values, as on a chip (the model is built with
	// --x-initial unique); the seed is fixed so that a run repeats; env X_SEED changes it
	Verilated::randReset(2);
	Verilated::randSeed(getenv("X_SEED") ? atoi(getenv("X_SEED")) : 1);
	Verilated::commandArgs(argc, argv);
#if VM_TRACE
	if (getenv("VCD_FILE"))
		Verilated::traceEverOn(true);
#endif
	Vtop *top = new Vtop;
#if VM_TRACE
	if (getenv("VCD_FILE")) {
		tfp = new VerilatedVcdC;
		top->trace(tfp, 99);
		tfp->open(getenv("VCD_FILE"));
	}
#endif

	top->clk_i = 0;
	top->rst_ni = 0;
#ifdef PIPE
	double stall = getenv("MEM_STALL") ? atof(getenv("MEM_STALL")) : 0.0;
	rng_state = getenv("MEM_SEED") ? strtoull(getenv("MEM_SEED"), nullptr, 10) | 1 : 1;
	pending_t pi, pd;
	bool trap_stop = !(getenv("TRAP_STOP") && atoi(getenv("TRAP_STOP")) == 0);
	gate_wfi = getenv("GATE_WFI") && atoi(getenv("GATE_WFI")) == 1;
	uint64_t ntraps = 0;
#ifdef RELEASE
	bool end_on_store = true;
#else
	bool end_on_store = getenv("END_ON_STORE") && atoi(getenv("END_ON_STORE"));
#endif
	top->imem_req_ready_i = 0;
	top->imem_rsp_valid_i = 0;
	top->dmem_req_ready_i = 0;
	top->dmem_rsp_valid_i = 0;
	top->irq_msip_i = 0;
	top->irq_mtip_i = 0;
	top->irq_meip_i = 0;
	unsigned line_msip = 0, line_mtip = 0;
#else
	top->imem_rdata_i = 0;
	top->dmem_rdata_i = 0;
#endif
	top->eval();
	tick(top);
	tick(top);
	top->rst_ni = 1;

	int status = 3;
	uint64_t exit_code = 0;

	for (uint64_t cycle = 0; cycle < max_cycles; cycle++) {
#ifdef PIPE
		// the CLINT: lines from the state at the end of the previous cycle, mtime counts this cycle
		line_msip = msip;
		line_mtip = mtime >= mtimecmp;
		mtime++;
		// ready at random when MEM_STALL is set; responses that are due in this cycle
		auto ready = [&]() { return stall <= 0.0 || (double)(rng() % 1000000) / 1e6 >= stall; };
		auto latency = [&]() { return stall <= 0.0 ? 1 : 1 + (int)(rng() % 4); };
		top->imem_req_ready_i = ready();
		top->dmem_req_ready_i = ready();
		bool due_i = pi.busy && pi.due == cycle, due_d = pd.busy && pd.due == cycle;
		top->imem_rsp_valid_i = due_i;
		top->imem_rsp_data_i = due_i ? (uint32_t)pi.data : 0;
		top->dmem_rsp_valid_i = due_d;
		top->dmem_rsp_data_i = due_d ? pd.data : 0;
		top->irq_msip_i = line_msip;
		top->irq_mtip_i = line_mtip;
		top->eval();
#else
		// the memories are combinational: answer in the same cycle
		top->eval();
		top->imem_rdata_i = (uint32_t)read_le(top->imem_addr_o, 4);
		top->eval();
		top->dmem_rdata_i = read_le(top->dmem_addr_o & ~7ull, 8);
		top->eval();
#endif

#ifdef PIPE
		if (top->trap_o && !trap_stop) {
			ntraps++;
		} else
#endif
		if (top->trap_o) {
#ifdef PIPE
			uint64_t trap_pc = top->commit_pc_o;
#else
			uint64_t trap_pc = top->imem_addr_o;
#endif
			fprintf(stderr, "trap at pc 0x%016llx, instruction 0x%08x\n", (unsigned long long)trap_pc,
				top->commit_inst_o);
			status = 1;
			break;
		}

#ifdef PIPE
		// requests accepted at the coming edge; a store writes the memory when it is accepted
		if (due_i)
			pi.busy = false;
		if (due_d)
			pd.busy = false;
		if (top->imem_req_valid_o && top->imem_req_ready_i) {
			if (pi.busy) {
				fprintf(stderr, "protocol error: second instruction request while one is outstanding\n");
				status = 4;
				break;
			}
			pi = {true, cycle + latency(), read_le(top->imem_req_addr_o, 4)};
		}
		if (top->dmem_req_valid_o && top->dmem_req_ready_i) {
			if (pd.busy) {
				fprintf(stderr, "protocol error: second data request while one is outstanding\n");
				status = 4;
				break;
			}
			uint64_t addr = top->dmem_req_addr_o;
			if (clint_owns(addr)) {
				pd = {true, cycle + latency(),
				      clint_access(addr, top->dmem_req_we_o, top->dmem_req_wdata_o, top->dmem_req_wstrb_o)};
			} else if (top->dmem_req_amo_o) {
				pd = {true, cycle + latency(),
				      amo_execute(addr, top->dmem_req_atop_o, top->dmem_req_wdata_o, top->dmem_req_wstrb_o)};
			} else if (top->dmem_req_we_o) {
				write_strb(addr, top->dmem_req_wdata_o, top->dmem_req_wstrb_o);
				uart_store(addr, top->dmem_req_wdata_o, top->dmem_req_wstrb_o);
				pd = {true, cycle + latency(), 0};
				if (end_on_store && addr == (tohost & ~7ull)) {
					exit_code = read_le(tohost, 8) >> 1;
					status = 0;
					break;
				}
			} else {
				pd = {true, cycle + latency(), read_le(addr, 8)};
			}
		}
#endif

		// nothing is committed in this cycle (waiting, or a bubble in the pipeline)
		if (!top->commit_valid_o) {
			tick(top);
			continue;
		}

		uint64_t pc = top->commit_pc_o;
		fprintf(log, "core   0: 3 0x%016llx (0x%08x)", (unsigned long long)pc, top->commit_inst_o);
		if (top->commit_we_o)
			fprintf(log, " x%-2d 0x%016llx", top->commit_rd_o, (unsigned long long)top->commit_data_o);

		bool done = false;
#ifdef PIPE
		// atomics are logged as Spike does: LR a load, an AMO a load and a store of the new value, an SC
		// a store if it succeeded and nothing if it failed
		bool is_amo = (top->commit_inst_o & 0x7f) == 0x2f;
		unsigned funct5 = top->commit_inst_o >> 27;
		if (is_amo && funct5 != 0x02 && funct5 != 0x03) {
			unsigned n = ((top->commit_inst_o >> 12) & 7) == 3 ? 8 : 4;
			fprintf(log, " mem 0x%016llx mem 0x%016llx 0x%0*llx", (unsigned long long)top->commit_mem_addr_o,
				(unsigned long long)top->commit_mem_addr_o, (int)(2 * n), (unsigned long long)amo_value);
		} else if (is_amo && funct5 == 0x03) {
			if (sc_ok)
				log_store(log, top->commit_mem_addr_o, top->commit_mem_wdata_o, top->commit_mem_wstrb_o);
		} else if (top->commit_mem_re_o)
			fprintf(log, " mem 0x%016llx", (unsigned long long)top->commit_mem_addr_o);
		if (!is_amo && top->commit_mem_we_o && top->commit_mem_wstrb_o) {
			uint64_t addr = top->commit_mem_addr_o;
			uint64_t value = log_store(log, addr, top->commit_mem_wdata_o, top->commit_mem_wstrb_o);
			if (addr == tohost) {
				done = true;
				exit_code = value >> 1;
			}
		}
#else
		if (top->dmem_re_o)
			fprintf(log, " mem 0x%016llx", (unsigned long long)top->dmem_addr_o);
		if (top->dmem_wstrb_o) {
			uint64_t addr = top->dmem_addr_o;
			write_strb(addr & ~7ull, top->dmem_wdata_o, top->dmem_wstrb_o);
			uart_store(addr & ~7ull, top->dmem_wdata_o, top->dmem_wstrb_o);
			uint64_t value = log_store(log, addr, top->dmem_wdata_o, top->dmem_wstrb_o);
			if (addr == tohost) {
				done = true;
				exit_code = value >> 1;
			}
		}
#endif
		fprintf(log, "\n");
		if (done) {
			tick(top);  // let the counters see the last instruction
			status = 0;
			break;
		}
		tick(top);
	}

	fclose(log);
	uint64_t cycles = top->perf_cycles_o, instret = top->perf_instret_o;
	fprintf(stderr, "exit code %llu\n", (unsigned long long)exit_code);
	fprintf(stderr, "cycles %llu instret %llu stalls %llu flushes %llu\n", (unsigned long long)cycles,
		(unsigned long long)instret, (unsigned long long)top->perf_stalls_o,
		(unsigned long long)top->perf_flushes_o);
	if (instret)
		fprintf(stderr, "CPI %.3f\n", (double)cycles / (double)instret);
#ifdef PIPE
	if (ntraps)
		fprintf(stderr, "exceptions taken %llu\n", (unsigned long long)ntraps);
#endif
#if VM_COVERAGE
	// built with --coverage-toggle (scripts/energy.py): the toggle counts of every net, for the energy estimate
	Verilated::threadContextp()->coveragep()->write(getenv("COVERAGE_FILE") ? getenv("COVERAGE_FILE") : "coverage.dat");
#endif
#if VM_TRACE
	if (tfp)
		tfp->close();
#endif
	delete top;
	if (status == 3)
		fprintf(stderr, "no tohost write within %llu cycles\n", (unsigned long long)max_cycles);
	return status == 0 ? (int)exit_code : status + 100;
}
