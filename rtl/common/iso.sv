// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// Isolation of a power domain's outputs (plan 6, ADR 023): every output of a domain that can be in RETENTION
// or OFF passes an iso cell into the always-on logic. While iso_en_i is set the output is the safe value
// CLAMP (valid = 0, data = 0 by default), whatever the sleeping domain drives. On an ASIC with a multi-domain
// flow this is the library's isolation cell; here it is plain logic (an AND or OR per bit).
module iso #(
	parameter int           W     = 1,
	parameter logic [W-1:0] CLAMP = '0
) (
	input  logic         iso_en_i,
	input  logic [W-1:0] d_i,
	output logic [W-1:0] q_o
);

	assign q_o = iso_en_i ? CLAMP : d_i;

endmodule : iso
