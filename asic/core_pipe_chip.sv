// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// The Sol 2 core as it goes on a chip (openlane-sol2.json, openlane-soc.json): the release build
// (DEBUG = 0) with the functional ports only. The commit trace, the performance counters and trap_o exist
// for verification; they are not pins of the hardened block.

module core_pipe_chip (
	input  logic        clk_i,
	input  logic        rst_ni,

	output logic        imem_req_valid_o,
	input  logic        imem_req_ready_i,
	output logic [63:0] imem_req_addr_o,
	input  logic        imem_rsp_valid_i,
	input  logic [31:0] imem_rsp_data_i,

	output logic        dmem_req_valid_o,
	input  logic        dmem_req_ready_i,
	output logic [63:0] dmem_req_addr_o,
	output logic        dmem_req_we_o,
	output logic [7:0]  dmem_req_wstrb_o,
	output logic [63:0] dmem_req_wdata_o,
	output logic        dmem_req_amo_o,
	output logic [4:0]  dmem_req_atop_o,
	input  logic        dmem_rsp_valid_i,
	input  logic [63:0] dmem_rsp_data_i,

	input  logic        irq_msip_i,
	input  logic        irq_mtip_i,
	input  logic        irq_meip_i
);

	logic        unused_trap;
	logic        unused_commit_bit [4];
	logic [63:0] unused_commit_xlen [4];
	logic [31:0] unused_commit_inst;
	logic [4:0]  unused_commit_rd;
	logic [7:0]  unused_commit_wstrb;
	logic [63:0] unused_perf [4];

	core_pipe #(
		.DEBUG    (1'b0),
		.MUL_BITS (4),
		.BP       (1'b0)
	) u_core (
		.clk_i, .rst_ni,
		.imem_req_valid_o, .imem_req_ready_i, .imem_req_addr_o, .imem_rsp_valid_i, .imem_rsp_data_i,
		.dmem_req_valid_o, .dmem_req_ready_i, .dmem_req_addr_o, .dmem_req_we_o, .dmem_req_wstrb_o,
		.dmem_req_wdata_o, .dmem_req_amo_o, .dmem_req_atop_o, .dmem_rsp_valid_i, .dmem_rsp_data_i,
		.irq_msip_i, .irq_mtip_i, .irq_meip_i,
		.trap_o            (unused_trap),
		.commit_valid_o    (unused_commit_bit[0]),
		.commit_pc_o       (unused_commit_xlen[0]),
		.commit_inst_o     (unused_commit_inst),
		.commit_we_o       (unused_commit_bit[1]),
		.commit_rd_o       (unused_commit_rd),
		.commit_data_o     (unused_commit_xlen[1]),
		.commit_mem_re_o   (unused_commit_bit[2]),
		.commit_mem_we_o   (unused_commit_bit[3]),
		.commit_mem_addr_o (unused_commit_xlen[2]),
		.commit_mem_wdata_o(unused_commit_xlen[3]),
		.commit_mem_wstrb_o(unused_commit_wstrb),
		.perf_cycles_o     (unused_perf[0]),
		.perf_instret_o    (unused_perf[1]),
		.perf_stalls_o     (unused_perf[2]),
		.perf_flushes_o    (unused_perf[3])
	);

endmodule
