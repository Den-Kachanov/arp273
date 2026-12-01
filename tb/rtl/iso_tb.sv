// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// Test top of rtl/common/iso.sv (plan 6 Task 1): a 40-bit output of a domain through poison and an iso cell
// with a non-zero clamp value, as a domain output reaches the always-on logic; and a plain iso cell with the
// default clamp (zero)
module iso_tb (
	input  logic        clk_i,
	input  logic        en_i,                   // the domain is not in RUN: poison and isolation on
	input  logic        iso_en_i,               // the iso cell alone (a test may leave it off: a missing iso)
	input  logic [39:0] d_i,
	output logic [39:0] poisoned_o,             // behind the poison only
	output logic [39:0] q_o,                    // behind poison and iso, CLAMP = 40'h5A_0000_00A5
	output logic [39:0] q0_o                    // iso alone, default clamp
);

	poison #(.W(40)) u_poison (.clk_i, .en_i, .d_i, .q_o(poisoned_o));
	iso #(.W(40), .CLAMP(40'h5A_0000_00A5)) u_iso (.iso_en_i, .d_i(poisoned_o), .q_o);
	iso #(.W(40)) u_iso0 (.iso_en_i, .d_i, .q_o(q0_o));

endmodule
