// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// N line ports (the memory ports of the L2 banks) onto one (plan 4.3; step 7 gives each bank its own AXI
// port). Round robin among the inputs that offer a request; an offered request that is not taken stays the
// choice until it is (valid/ready: what the memory saw does not change under it). The id of every request
// taken goes into a FIFO of DEPTH entries; the memory answers in order, so each response goes back to the
// input at the head of the FIFO. A write is answered too (an empty response), so it also takes an entry.
// With the FIFO full no request is offered. No path from out_req_ready_i to out_req_valid_o.
module line_arb #(
	parameter int N     = 2,
	parameter int DEPTH = 4,
	localparam int IW = (N > 1) ? $clog2(N) : 1
) (
	input  logic                                clk_i,
	input  logic                                rst_ni,

	input  logic [N-1:0]                        in_req_valid_i,
	output logic [N-1:0]                        in_req_ready_o,
	input  logic [N-1:0]                        in_req_we_i,
	input  logic [N*soc_pkg::LA_W-1:0]          in_req_line_i,
	input  logic [N*soc_pkg::LINE_BITS-1:0]     in_req_data_i,
	output logic [N-1:0]                        in_rsp_valid_o,
	output logic [soc_pkg::LINE_BITS-1:0]       in_rsp_data_o,

	output logic                                out_req_valid_o,
	input  logic                                out_req_ready_i,
	output logic                                out_req_we_o,
	output logic [soc_pkg::LA_W-1:0]            out_req_line_o,
	output logic [soc_pkg::LINE_BITS-1:0]       out_req_data_o,
	input  logic                                out_rsp_valid_i,
	input  logic [soc_pkg::LINE_BITS-1:0]       out_rsp_data_i
);

	localparam int LA = soc_pkg::LA_W;
	localparam int LB = soc_pkg::LINE_BITS;
	localparam int PW = (DEPTH > 1) ? $clog2(DEPTH) : 1;

	initial begin
		if (DEPTH < 1 || (1 << PW) != DEPTH) $error("line_arb: DEPTH (%0d) must be a power of two", DEPTH);
	end

	logic [IW-1:0] ptr_q, sel, lsel_q;
	logic          lock_q, any, full;
	logic [IW-1:0] fifo_q [DEPTH];
	logic [PW-1:0] wr_q, rd_q;
	logic [PW:0]   cnt_q;
	logic          push, pop;

	assign full = (cnt_q == (PW + 1)'(DEPTH));

	always_comb begin
		any = 1'b0;
		sel = '0;
		for (int k = N - 1; k >= 0; k--) begin : pick
			int i;
			i = int'(ptr_q) + k;
			if (i >= N) i = i - N;
			if (in_req_valid_i[i]) begin
				any = 1'b1;
				sel = IW'(i);
			end
		end
		if (lock_q) begin
			sel = lsel_q;
			any = in_req_valid_i[lsel_q];
		end
	end

	assign out_req_valid_o = any & ~full;
	assign out_req_we_o    = in_req_we_i[sel];
	assign out_req_line_o  = in_req_line_i[sel*LA +: LA];
	assign out_req_data_o  = in_req_data_i[sel*LB +: LB];

	always_comb begin
		in_req_ready_o      = '0;
		in_req_ready_o[sel] = out_req_valid_o & out_req_ready_i;
	end

	assign push = out_req_valid_o & out_req_ready_i;
	assign pop  = out_rsp_valid_i;

	always_comb begin
		in_rsp_valid_o = '0;
		in_rsp_valid_o[fifo_q[rd_q]] = out_rsp_valid_i;
	end
	assign in_rsp_data_o = out_rsp_data_i;

	always_ff @(posedge clk_i) begin
		if (!rst_ni) begin
			ptr_q  <= '0;
			lock_q <= 1'b0;
			wr_q   <= '0;
			rd_q   <= '0;
			cnt_q  <= '0;
		end else begin
			lock_q <= out_req_valid_o & ~out_req_ready_i;
			lsel_q <= sel;
			if (push) begin
				ptr_q        <= (int'(sel) == N - 1) ? '0 : sel + IW'(1);
				fifo_q[wr_q] <= sel;
				wr_q         <= wr_q + PW'(1);
			end
			if (pop) rd_q <= rd_q + PW'(1);
			cnt_q <= cnt_q + (PW + 1)'(push) - (PW + 1)'(pop);
		end
	end

`ifndef SYNTHESIS
	// a response with nothing in flight is a bug of the memory side (simulation only: Yosys 0.66 takes no
	// $error in a process)
	always @(posedge clk_i) begin
		if (rst_ni && pop && cnt_q == '0) $error("line_arb: a response with no request in flight");
	end
`endif

endmodule : line_arb
