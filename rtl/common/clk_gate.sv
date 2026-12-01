// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// The one clock-gate cell of the design (plan 5, ADR 023): every gated clock of the RTL comes from an instance
// of this module (make struct allows a latch only here). A latch, transparent while the clock is low, holds the
// enable; the gated clock is the clock AND that latch. The enable may change at any time: a change while the
// clock is high waits for the next low phase, so the gated clock keeps a whole pulse or none (no glitch).
// test_en_i forces the clock on (scan test).
//
// Implementations:
//   simulation, Yosys   this latch and AND (the energy flow sees them)
//   sky130              asic/clk_gate_sky130.v maps it to sky130_fd_sc_hd__sdlclkp_1 (an integrated
//                       clock-gate cell: the same latch and AND, timed as one cell)
//   FPGA (-DFPGA)       a BUFGCE of the Xilinx clock network (step 8)
module clk_gate (
	input  logic clk_i,
	input  logic en_i,
	input  logic test_en_i,
	output logic gclk_o
);

`ifdef FPGA
	BUFGCE u_bufgce (.I(clk_i), .CE(en_i | test_en_i), .O(gclk_o));
`else
	logic en_l;
	always_latch begin
		if (!clk_i) en_l = en_i | test_en_i;           // a latch: blocking, as Verilator wants
	end
	assign gclk_o = clk_i & en_l;
`endif

endmodule : clk_gate
