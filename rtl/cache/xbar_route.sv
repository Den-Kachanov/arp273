// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// One channel of the crossbar (rtl/cache/xbar.sv): NI inputs, NO outputs, every input names its output in
// dest_i. Each output takes one of the inputs that want it, round robin (the pointer moves past the input
// that was served). An offered message that is not taken stays on its output until it is (a register
// holds the choice), so a receiver that started on it sees it unchanged. An output's valid depends on the
// inputs' valids and that register, an input's ready on its output's ready: no ready reaches a valid in a cycle.
module xbar_route #(
	parameter int NI = 2,
	parameter int NO = 1,
	parameter int W  = 8,
	localparam int DW = (NO > 1) ? $clog2(NO) : 1,
	localparam int IW = (NI > 1) ? $clog2(NI) : 1
) (
	input  logic            clk_i,
	input  logic            rst_ni,
	input  logic [NI-1:0]   in_valid_i,
	output logic [NI-1:0]   in_ready_o,
	input  logic [NI*W-1:0] in_data_i,
	input  logic [NI*DW-1:0] in_dest_i,
	output logic [NO-1:0]   out_valid_o,
	input  logic [NO-1:0]   out_ready_i,
	output logic [NO*W-1:0] out_data_o
);

	logic [IW-1:0] ptr_q  [NO];
	logic [IW-1:0] sel    [NO];
	logic [NO-1:0] lock_q;                                 // an offered message not taken yet: keep it
	logic [IW-1:0] lsel_q [NO];

	// the choice depends on the valids only; the readies are a separate block, so that a simulator does not
	// see a path from a ready to a valid
	always_comb begin
		out_valid_o = '0;
		out_data_o  = '0;
		for (int o = 0; o < NO; o++) begin
			sel[o] = '0;
			for (int k = NI - 1; k >= 0; k--) begin : pick
				int i;
				i = int'(ptr_q[o]) + k;
				if (i >= NI) i = i - NI;
				if (in_valid_i[i] && (NO == 1 || in_dest_i[i*DW +: DW] == DW'(o))) begin
					out_valid_o[o] = 1'b1;
					sel[o]         = IW'(i);
				end
			end
			// valid/ready: an offered message stays until it is taken (the input holds it, so its valid is 1)
			if (lock_q[o]) begin
				sel[o]         = lsel_q[o];
				out_valid_o[o] = in_valid_i[lsel_q[o]];
			end
			out_data_o[o*W +: W] = in_data_i[sel[o]*W +: W];
		end
	end

	always_comb begin
		in_ready_o = '0;
		for (int o = 0; o < NO; o++)
			if (out_valid_o[o]) in_ready_o[sel[o]] = out_ready_i[o];
	end

	always_ff @(posedge clk_i) begin
		if (!rst_ni) begin
			for (int o = 0; o < NO; o++) ptr_q[o] <= '0;
			lock_q <= '0;
		end else begin
			for (int o = 0; o < NO; o++) begin
				if (out_valid_o[o] && out_ready_i[o])
					ptr_q[o] <= (int'(sel[o]) == NI - 1) ? '0 : sel[o] + IW'(1);
				lock_q[o] <= out_valid_o[o] & ~out_ready_i[o];
				lsel_q[o] <= sel[o];
			end
		end
	end

endmodule
