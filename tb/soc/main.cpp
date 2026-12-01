// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov
// Verilator harness for the SoC with caches (rtl/soc/soc_top.sv, ADR 022): cores, L1I, L1D, the crossbar, the L2
// bank and the CLINT are inside the RTL; this file models what is outside:
//   - the 1 MiB RAM at 0x8000_0000 behind the L2's line port: one 64-byte line per request, in order; a write
//     answers with an empty response. Env MEM_STALL (0..1) stalls at random and adds 0..3 cycles; env MEM_LAT
//     adds fixed cycles before every response (tb/soc/flat.cpp takes the same, so both SoCs can be compared)
//   - the uncached port: plain loads and stores; the UART transmit register at 0x1000_0000; other addresses
//     read 0
// Shared parts (commit log, tohost from the commit trace, counters): harness.h.
//
// Usage: soc_sim program.bin commit.log tohost_hex [max_cycles]

#include <deque>

#include "Vtop.h"
#include "harness.h"

static const unsigned LINE = 64;

struct line_rsp_t {
	uint64_t due;
	bool data;
	uint64_t line;
};

template <std::size_t W>
static void put_line(VlWide<W> &out, uint64_t line)
{
	for (unsigned w = 0; w < LINE / 4; w++) {
		uint32_t v = 0;
		for (unsigned b = 0; b < 4; b++) {
			uint64_t a = line * LINE + 4 * w + b;
			v |= (uint32_t)(in_ram(a, 1) ? mem[a - BASE] : 0) << (8 * b);
		}
		out[w] = v;
	}
}

template <std::size_t W>
static void get_line(const VlWide<W> &in, uint64_t line)
{
	for (unsigned w = 0; w < LINE / 4; w++)
		for (unsigned b = 0; b < 4; b++) {
			uint64_t a = line * LINE + 4 * w + b;
			if (in_ram(a, 1))
				mem[a - BASE] = (in[w] >> (8 * b)) & 0xFF;
		}
}

int main(int argc, char **argv)
{
	if (argc < 4) {
		fprintf(stderr, "usage: %s program.bin commit.log tohost_hex [max_cycles]\n", argv[0]);
		return 2;
	}
	if (!load_image(argv[1])) {
		fprintf(stderr, "cannot load %s\n", argv[1]);
		return 2;
	}
	FILE *log = fopen(argv[2], "w");
	if (!log) {
		fprintf(stderr, "cannot write %s\n", argv[2]);
		return 2;
	}
	uint64_t tohost = strtoull(argv[3], nullptr, 16);
	uint64_t max_cycles = argc > 4 ? strtoull(argv[4], nullptr, 10) : 10000000;

	Verilated::randReset(2);
	Verilated::randSeed(getenv("X_SEED") ? atoi(getenv("X_SEED")) : 1);
	Verilated::commandArgs(argc, argv);
#if VM_TRACE
	if (getenv("VCD_FILE"))
		Verilated::traceEverOn(true);
#endif
	Vtop *top = new Vtop;
	trace_open(top);
	const unsigned H = NHARTS;

	mem_timing_t t;
	t.init();
	bool trap_stop = !(getenv("TRAP_STOP") && atoi(getenv("TRAP_STOP")) == 0);
	std::deque<line_rsp_t> lines;
	bool io_busy = false;
	uint64_t io_due = 0, io_data = 0;

	top->clk_i = 0;
	top->rst_ni = 0;
	top->tick_i = 1;
	top->irq_meip_i = 0;
	top->dma_req_valid_i = 0;   // no I/O-coherent agent in these runs
	top->dma_gnt_ready_i = 1;
	top->mem_l_req_ready_i = 0;
	top->mem_l_rsp_valid_i = 0;
	top->io_req_ready_i = 0;
	top->io_rsp_valid_i = 0;
	top->eval();
	for (int i = 0; i < 4; i++)
		tick(top);
	top->rst_ni = 1;

	int status = 3;
	uint64_t exit_code = 0, ntraps = 0, mem_reads = 0, mem_writes = 0;
	bool any_commit = false;                         // a DEBUG=0 build has no commit trace: see the end
	for (uint64_t cycle = 0; cycle < max_cycles; cycle++) {
		top->mem_l_req_ready_i = t.ready();
		top->io_req_ready_i = !io_busy && t.ready();
		bool due_l = !lines.empty() && lines.front().due <= cycle;
		top->mem_l_rsp_valid_i = due_l;
		if (due_l && lines.front().data)
			put_line(top->mem_l_rsp_data_i, lines.front().line);
		bool due_o = io_busy && io_due <= cycle;
		top->io_rsp_valid_i = due_o;
		top->io_rsp_data_i = due_o ? io_data : 0;
		top->eval();

		if (check_traps(top, H, trap_stop, &ntraps)) {
			status = 1;
			break;
		}
		if (due_l)
			lines.pop_front();
		if (due_o)
			io_busy = false;
		if (top->mem_l_req_valid_o && top->mem_l_req_ready_i) {
			uint64_t line = top->mem_l_req_line_o;
			uint64_t after = lines.empty() ? cycle : lines.back().due;
			uint64_t due = (after > cycle ? after : cycle) + t.latency();
			if (top->mem_l_req_we_o) {
				get_line(top->mem_l_req_data_o, line);
				lines.push_back({due, false, line});
				mem_writes++;
			} else {
				lines.push_back({due, true, line});
				mem_reads++;
			}
		}
		if (top->io_req_valid_o && top->io_req_ready_i) {
			uint64_t addr = top->io_req_addr_o;
			io_busy = true;
			io_due = cycle + t.latency();
			io_data = 0;
			if (top->io_req_we_o)
				uart_store(addr, top->io_req_wdata_o, top->io_req_wstrb_o);
		}
		for (unsigned h = 0; h < H && !any_commit; h++)
			any_commit = field(top->commit_valid_o, h, 1);
		if (log_commits(top, log, H, tohost, &exit_code)) {
			status = 0;
			break;
		}
		tick(top);
	}

	fclose(log);
	report(top, H, exit_code, ntraps);
	fprintf(stderr, "memory: %llu line reads, %llu line writes\n", (unsigned long long)mem_reads,
		(unsigned long long)mem_writes);
	// the counters of the caches (soc_pkg::l1_perf_t, l2_perf_t: the first field in the highest bits)
	for (unsigned h = 0; h < H; h++) {
		const char *names[2] = {"L1I", "L1D"};
		for (unsigned c = 0; c < 2; c++) {
			unsigned lo = h * 320;
			uint64_t v[5];
			for (unsigned k = 0; k < 5; k++)
				v[k] = c ? field(top->perf_l1d_o, lo + 64 * (4 - k), 64) : field(top->perf_l1i_o, lo + 64 * (4 - k), 64);
			fprintf(stderr, "hart %u %s: accesses %llu hits %llu misses %llu writebacks %llu snoops %llu\n", h, names[c],
				(unsigned long long)v[0], (unsigned long long)v[1], (unsigned long long)v[2], (unsigned long long)v[3],
				(unsigned long long)v[4]);
		}
	}
	{
		const char *n[9] = {"hits", "misses", "upgrades", "recalls", "invs", "back_invs", "atomics", "mem_reads", "mem_writes"};
		fprintf(stderr, "L2:");
		for (unsigned k = 0; k < 9; k++)
			fprintf(stderr, " %s %llu", n[k], (unsigned long long)field(top->perf_l2_o, 64 * (8 - k), 64));
		fprintf(stderr, "\n");
	}
	trace_close();
	delete top;
	if (status == 3) {
		fprintf(stderr, "no tohost write within %llu cycles\n", (unsigned long long)max_cycles);
		// the run ends on the tohost store seen in the commit trace: without the trace it cannot end
		if (!any_commit)
			fprintf(stderr, "no instruction was committed in the trace: this harness needs a DEBUG=1 build of soc_top "
				"(the commit trace finds the tohost write)\n");
	}
	return status == 0 ? (int)exit_code : status + 100;
}
