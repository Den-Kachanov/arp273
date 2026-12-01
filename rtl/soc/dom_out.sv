// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// One output of a power domain on its way into the always-on logic (plan 6): poison (random values in
// simulation while the domain is isolated) and then the iso cell. soc_top uses one per signal or bus, so that
// the simulator sees each output on its own (one wide vector would join unrelated handshakes into a false
// combinational loop). bypass_i (tests only) leaves the iso cell open, to show that the poison then fails.
module dom_out #(
	parameter int W = 1
) (
	input  logic         clk_i,
	input  logic         iso_i,
	input  logic         bypass_i,
	input  logic [W-1:0] d_i,
	output logic [W-1:0] q_o
);

	logic [W-1:0] poisoned;
	poison #(.W(W)) u_poison (.clk_i, .en_i(iso_i), .d_i, .q_o(poisoned));
	iso    #(.W(W)) u_iso    (.iso_en_i(iso_i & ~bypass_i), .d_i(poisoned), .q_o);

endmodule : dom_out
