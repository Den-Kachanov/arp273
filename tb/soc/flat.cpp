// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov
// Verilator harness for the cacheless SoC (rtl/soc/soc_flat.sv, ADR 019, ADR 021): NHARTS cores, the CLINT and
// the atomics unit are inside the RTL; this file models what is outside: the 1 MiB RAM at 0x8000_0000 with an
// instruction port and a data port (a synchronous BRAM; env MEM_STALL stalls at random, env MEM_LAT adds fixed
// cycles before every response), and the UART transmit register at 0x1000_0000. Shared parts: harness.h.
//
// Usage: soc_flat_sim program.bin commit.log tohost_hex [max_cycles]
//
// The run ends on a committed store to tohost (any hart): exit code = the value >> 1. The commit log has the
// lines of all harts in the format of `spike -p<N> --log-commits`; scripts/compare.py --hart picks one. By
// default the first exception of any hart ends the run; env TRAP_STOP=0 lets the harts take them.
// Built with --trace (scripts/pipeview.py --soc), it writes a VCD to env VCD_FILE, one sample per cycle.

#include "Vtop.h"
#include "harness.h"

struct pending_t {
	bool busy = false;
	uint64_t due = 0;
	uint64_t data = 0;
};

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
	pending_t pi, pd;

	top->clk_i = 0;
	top->rst_ni = 0;
	top->tick_i = 1;
	top->irq_meip_i = 0;
	top->mem_i_req_ready_i = 0;
	top->mem_i_rsp_valid_i = 0;
	top->mem_d_req_ready_i = 0;
	top->mem_d_rsp_valid_i = 0;
	top->eval();
	tick(top);
	tick(top);
	top->rst_ni = 1;

	int status = 3;
	uint64_t exit_code = 0, ntraps = 0;
	for (uint64_t cycle = 0; cycle < max_cycles; cycle++) {
		top->mem_i_req_ready_i = t.ready();
		top->mem_d_req_ready_i = t.ready();
		bool due_i = pi.busy && pi.due == cycle, due_d = pd.busy && pd.due == cycle;
		top->mem_i_rsp_valid_i = due_i;
		top->mem_i_rsp_data_i = due_i ? (uint32_t)pi.data : 0;
		top->mem_d_rsp_valid_i = due_d;
		top->mem_d_rsp_data_i = due_d ? pd.data : 0;
		top->eval();

		if (check_traps(top, H, trap_stop, &ntraps)) {
			status = 1;
			break;
		}
		if (due_i)
			pi.busy = false;
		if (due_d)
			pd.busy = false;
		if (top->mem_i_req_valid_o && top->mem_i_req_ready_i) {
			if (pi.busy) {
				fprintf(stderr, "protocol error: second instruction request while one is outstanding\n");
				status = 4;
				break;
			}
			pi = {true, cycle + t.latency(), read_le(top->mem_i_req_addr_o, 4)};
		}
		if (top->mem_d_req_valid_o && top->mem_d_req_ready_i) {
			if (pd.busy) {
				fprintf(stderr, "protocol error: second data request while one is outstanding\n");
				status = 4;
				break;
			}
			uint64_t addr = top->mem_d_req_addr_o;
			if (top->mem_d_req_we_o) {
				write_strb(addr, top->mem_d_req_wdata_o, top->mem_d_req_wstrb_o);
				uart_store(addr, top->mem_d_req_wdata_o, top->mem_d_req_wstrb_o);
				pd = {true, cycle + t.latency(), 0};
			} else {
				pd = {true, cycle + t.latency(), read_le(addr, 8)};
			}
		}
		if (log_commits(top, log, H, tohost, &exit_code)) {
			status = 0;
			break;
		}
		tick(top);
	}

	fclose(log);
	report(top, H, exit_code, ntraps);
	trace_close();
	delete top;
	if (status == 3)
		fprintf(stderr, "no tohost write within %llu cycles\n", (unsigned long long)max_cycles);
	return status == 0 ? (int)exit_code : status + 100;
}
