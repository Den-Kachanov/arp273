// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// The check of the isolation (plan 6): placed between a domain's output and its iso cell, it drives a new
// random value every cycle while en_i is set (the domain is not in RUN), as a powered-off block would drive
// undefined values. An output that misses its iso cell then carries garbage into the always-on logic and
// the tests fail. Simulation only: in synthesis (SYNTHESIS defined, as in Yosys) it is a wire.
module poison #(
	parameter int W = 1
) (
	input  logic         clk_i,
	input  logic         en_i,
	input  logic [W-1:0] d_i,
	output logic [W-1:0] q_o
);

`ifndef SYNTHESIS
	localparam int NW = (W + 31) / 32;
	logic [32*NW-1:0] rnd_q;
	always_ff @(posedge clk_i) begin
		for (int k = 0; k < NW; k++) rnd_q[32*k +: 32] <= $urandom;
	end
	assign q_o = en_i ? rnd_q[W-1:0] : d_i;
	/* verilator lint_off UNUSEDSIGNAL */
	logic unused;
	assign unused = ^rnd_q;
	/* verilator lint_on UNUSEDSIGNAL */
`else
	assign q_o = d_i;
	/* verilator lint_off UNUSEDSIGNAL */
	logic unused;
	assign unused = clk_i ^ en_i;
	/* verilator lint_on UNUSEDSIGNAL */
`endif

endmodule : poison
