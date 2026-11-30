// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// The interconnect of the coherent memory system (ADR 022): a crossbar between NAGENTS agents (L1D, L1I,
// I/O-coherent ports) and NBANKS L2 banks, the four channels each on its own path (one xbar_route each), so
// a message never waits behind a message of another channel.
//
//   REQ, RSP   agent -> the bank of the line: line % NBANKS (the low bits of the line address)
//   SNP, GNT   bank -> the agent in dst
//
// Round robin at every output; combinational (no buffers), no path from a ready to a valid. A later ring or
// mesh replaces this module only: the messages carry everything their routing needs.
module xbar #(
	parameter int NAGENTS = 2,
	parameter int NBANKS  = 1
) (
	input  logic                                   clk_i,
	input  logic                                   rst_ni,

	// agent side
	input  logic [NAGENTS-1:0]                     a_req_valid_i,
	output logic [NAGENTS-1:0]                     a_req_ready_o,
	input  logic [NAGENTS*soc_pkg::REQ_W-1:0]            a_req_i,
	output logic [NAGENTS-1:0]                     a_snp_valid_o,
	input  logic [NAGENTS-1:0]                     a_snp_ready_i,
	output logic [NAGENTS*soc_pkg::SNP_W-1:0]            a_snp_o,
	input  logic [NAGENTS-1:0]                     a_rsp_valid_i,
	output logic [NAGENTS-1:0]                     a_rsp_ready_o,
	input  logic [NAGENTS*soc_pkg::RSP_W-1:0]            a_rsp_i,
	output logic [NAGENTS-1:0]                     a_gnt_valid_o,
	input  logic [NAGENTS-1:0]                     a_gnt_ready_i,
	output logic [NAGENTS*soc_pkg::GNT_W-1:0]            a_gnt_o,

	// bank side
	output logic [NBANKS-1:0]                      b_req_valid_o,
	input  logic [NBANKS-1:0]                      b_req_ready_i,
	output logic [NBANKS*soc_pkg::REQ_W-1:0]             b_req_o,
	input  logic [NBANKS-1:0]                      b_snp_valid_i,
	output logic [NBANKS-1:0]                      b_snp_ready_o,
	input  logic [NBANKS*soc_pkg::SNP_W-1:0]             b_snp_i,
	output logic [NBANKS-1:0]                      b_rsp_valid_o,
	input  logic [NBANKS-1:0]                      b_rsp_ready_i,
	output logic [NBANKS*soc_pkg::RSP_W-1:0]             b_rsp_o,
	input  logic [NBANKS-1:0]                      b_gnt_valid_i,
	output logic [NBANKS-1:0]                      b_gnt_ready_o,
	input  logic [NBANKS*soc_pkg::GNT_W-1:0]             b_gnt_i
);

	localparam int BW = (NBANKS > 1) ? $clog2(NBANKS) : 1;
	localparam int AW = (NAGENTS > 1) ? $clog2(NAGENTS) : 1;
	localparam int WQ = soc_pkg::REQ_W;
	localparam int WS = soc_pkg::SNP_W;
	localparam int WR = soc_pkg::RSP_W;
	localparam int WG = soc_pkg::GNT_W;

	initial begin
		if (NBANKS > 1 && (1 << BW) != NBANKS) $error("xbar: NBANKS (%0d) must be a power of two", NBANKS);
	end

	// the destinations: a bank from the line, an agent from dst
	logic [NAGENTS*BW-1:0] req_bank, rsp_bank;
	logic [NBANKS*AW-1:0]  snp_agent, gnt_agent;
	// only the routing fields are read here
	/* verilator lint_off UNUSEDSIGNAL */
	soc_pkg::req_t q;
	soc_pkg::rsp_t r;
	soc_pkg::snp_t n;
	soc_pkg::gnt_t g;
	/* verilator lint_on UNUSEDSIGNAL */
	always_comb begin
		for (int a = 0; a < NAGENTS; a++) begin
			q = a_req_i[a*WQ +: WQ];
			r = a_rsp_i[a*WR +: WR];
			req_bank[a*BW +: BW] = BW'(q.line);
			rsp_bank[a*BW +: BW] = BW'(r.line);
		end
		for (int b = 0; b < NBANKS; b++) begin
			n = b_snp_i[b*WS +: WS];
			g = b_gnt_i[b*WG +: WG];
			snp_agent[b*AW +: AW] = AW'(n.dst);
			gnt_agent[b*AW +: AW] = AW'(g.dst);
		end
	end

	xbar_route #(.NI(NAGENTS), .NO(NBANKS), .W(WQ)) u_req (
		.clk_i, .rst_ni,
		.in_valid_i (a_req_valid_i), .in_ready_o (a_req_ready_o), .in_data_i (a_req_i), .in_dest_i (req_bank),
		.out_valid_o(b_req_valid_o), .out_ready_i(b_req_ready_i), .out_data_o(b_req_o)
	);
	xbar_route #(.NI(NAGENTS), .NO(NBANKS), .W(WR)) u_rsp (
		.clk_i, .rst_ni,
		.in_valid_i (a_rsp_valid_i), .in_ready_o (a_rsp_ready_o), .in_data_i (a_rsp_i), .in_dest_i (rsp_bank),
		.out_valid_o(b_rsp_valid_o), .out_ready_i(b_rsp_ready_i), .out_data_o(b_rsp_o)
	);
	xbar_route #(.NI(NBANKS), .NO(NAGENTS), .W(WS)) u_snp (
		.clk_i, .rst_ni,
		.in_valid_i (b_snp_valid_i), .in_ready_o (b_snp_ready_o), .in_data_i (b_snp_i), .in_dest_i (snp_agent),
		.out_valid_o(a_snp_valid_o), .out_ready_i(a_snp_ready_i), .out_data_o(a_snp_o)
	);
	xbar_route #(.NI(NBANKS), .NO(NAGENTS), .W(WG)) u_gnt (
		.clk_i, .rst_ni,
		.in_valid_i (b_gnt_valid_i), .in_ready_o (b_gnt_ready_o), .in_data_i (b_gnt_i), .in_dest_i (gnt_agent),
		.out_valid_o(a_gnt_valid_o), .out_ready_i(a_gnt_ready_i), .out_data_o(a_gnt_o)
	);

endmodule
