// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// mcycle and minstret are writable (wr_i = {minstret, mcycle}, from the CSR unit in WB): the written value
// replaces the count of that cycle, so the instruction that writes minstret is not counted and the next
// instruction reads exactly the value written (privileged specification, Zicntr; Spike does the same)
module perf_counters (
	input  logic        clk_i,
	input  logic        rst_ni,
	input  logic        commit_i,
	input  logic        stall_i,
	input  logic        flush_i,
	input  logic [1:0]  wr_i,
	input  logic [63:0] wdata_i,
	output logic [63:0] cycles_o,
	output logic [63:0] instret_o,
	output logic [63:0] stalls_o,
	output logic [63:0] flushes_o
);

	logic [63:0] cycles_q;
	logic [63:0] instret_q;
	logic [63:0] stalls_q;
	logic [63:0] flushes_q;

	always_ff @(posedge clk_i) begin
		if (!rst_ni) cycles_q <= '0;
		else         cycles_q <= wr_i[0] ? wdata_i : cycles_q + 64'd1;
	end

	// the other counters change only in some cycles: the reset is part of their enable, so that a clock gate
	// can hold them in the other cycles (Yosys clockgate takes an enable over a reset, not a reset over an
	// enable; plan 5)
	always_ff @(posedge clk_i) begin
		if (!rst_ni || wr_i[1] || commit_i) instret_q <= !rst_ni ? '0 : (wr_i[1] ? wdata_i : instret_q + 64'd1);
	end
	always_ff @(posedge clk_i) begin
		if (!rst_ni || stall_i) stalls_q <= !rst_ni ? '0 : stalls_q + 64'd1;
	end
	always_ff @(posedge clk_i) begin
		if (!rst_ni || flush_i) flushes_q <= !rst_ni ? '0 : flushes_q + 64'd1;
	end

	assign cycles_o  = cycles_q;
	assign instret_o = instret_q;
	assign stalls_o  = stalls_q;
	assign flushes_o = flushes_q;

endmodule : perf_counters
