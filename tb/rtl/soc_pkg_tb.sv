// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// Test-only top: exposes the functions of soc_pkg to cocotb (tb/unit/test_soc_pkg.py)
module soc_pkg_tb
	import riscv_pkg::XLEN;
(
	input  logic [XLEN-1:0] addr_i,
	output logic            cacheable_o,
	output logic [31:0]     req_bits_o,
	output logic [31:0]     gnt_bits_o
);

	assign cacheable_o = soc_pkg::cacheable(addr_i);
	assign req_bits_o  = 32'($bits(soc_pkg::req_t));
	assign gnt_bits_o  = 32'($bits(soc_pkg::gnt_t));

endmodule
