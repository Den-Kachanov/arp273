// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// sky130 implementation of rtl/common/clk_gate.sv (plan 5): the integrated clock-gate cell of the
// sky130_fd_sc_hd library (a latch transparent while CLK is low and an AND, timed as one cell; SCE is the scan
// enable). Read this file instead of rtl/common/clk_gate.sv in the ASIC flow, or as a Yosys techmap.
module clk_gate (
	input  clk_i,
	input  en_i,
	input  test_en_i,
	output gclk_o
);

	sky130_fd_sc_hd__sdlclkp_1 u_icg (
		.CLK  (clk_i),
		.GATE (en_i),
		.SCE  (test_en_i),
		.GCLK (gclk_o)
	);

endmodule
