// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// Synchronous single-port memory with byte enables, written so that Yosys and FPGA tools infer a block
// RAM: one always_ff, no reset of the array or of the read register. Read data appear one cycle after
// en_i && !we_i and are held until the next read; a write does not change rdata_o. The tags and data of
// the caches (plan 4.1) are built from it; their valid and state bits live in flip-flops with a reset.
module sram #(
	parameter int DEPTH = 256,
	parameter int WIDTH = 64,
	parameter int BE    = WIDTH / 8
) (
	input  logic                     clk_i,
	input  logic                     en_i,
	input  logic                     we_i,
	input  logic [BE-1:0]            be_i,
	input  logic [$clog2(DEPTH)-1:0] addr_i,
	input  logic [WIDTH-1:0]         wdata_i,
	output logic [WIDTH-1:0]         rdata_o
);

	localparam int LANE = WIDTH / BE;

	initial begin
		if (BE * LANE != WIDTH) $error("sram: WIDTH (%0d) must be a multiple of BE (%0d)", WIDTH, BE);
	end

	logic [WIDTH-1:0] mem [DEPTH];

	always_ff @(posedge clk_i) begin
		if (en_i) begin
			if (we_i) begin
				for (int b = 0; b < BE; b++)
					if (be_i[b]) mem[addr_i][b*LANE +: LANE] <= wdata_i[b*LANE +: LANE];
			end else begin
				rdata_o <= mem[addr_i];
			end
		end
	end

endmodule
