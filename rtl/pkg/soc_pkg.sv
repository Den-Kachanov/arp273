// SPDX-License-Identifier: CERN-OHL-S-2.0
// SPDX-FileCopyrightText: 2026 Denys Kachanov

// The coherent memory system (ADR 022, docs/design/caches-power.md): the four channels between an agent
// (L1D, L1I, an I/O-coherent port) and a home node (an L2 bank), their messages, the performance counters
// of the caches, and which addresses may be cached. One packed struct per channel, so a change of
// topology touches only the interconnect.

`ifndef XLEN
  `define XLEN 64
`endif

package soc_pkg;

	// the same value as riscv_pkg::XLEN (one `XLEN define); Yosys 0.66 cannot resolve a reference to
	// another package inside a package, so the width comes from the define
	localparam int XLEN = `XLEN;

	localparam int LINE_BYTES = 64;
	localparam int LINE_BITS  = 8 * LINE_BYTES;
	localparam int OFF_W      = 6;                              // byte offset in a line
	localparam int LA_W       = XLEN - OFF_W;                   // line address
	localparam int AGENT_W    = 5;                              // up to 32 agents
	localparam int TXN_W      = 3;                              // transaction id of an agent
	localparam int BANK_W     = 2;                              // up to 4 L2 banks

	// REQ: agent -> home
	typedef enum logic [3:0] {
		REQ_GETS, REQ_GETM, REQ_PUTS, REQ_PUTM, REQ_READ_ONCE, REQ_WRITE_ONCE,
		REQ_ATOMIC, REQ_CMO, REQ_OFFLINE, REQ_ONLINE
	} req_op_e;
	// SNP: home -> agent
	typedef enum logic [1:0] { SNP_INV, SNP_DOWNGRADE, SNP_RECALL } snp_op_e;
	// RSP: agent -> home
	typedef enum logic [1:0] { RSP_INV_ACK, RSP_SNP_DATA, RSP_SNP_ACK } rsp_op_e;
	// GNT: home -> agent
	typedef enum logic [3:0] {
		GNT_DATA_S, GNT_DATA_M, GNT_GRANT_M, GNT_PUT_ACK, GNT_READ_DATA,
		GNT_WRITE_ACK, GNT_ATOMIC_RESP, GNT_CMO_ACK, GNT_OFFLINE_ACK, GNT_ONLINE_ACK
	} gnt_op_e;

	// Atomic: offset = byte address in the line, atop = funct5 of the AMO, strb = the 4 or 8 bytes, the
	// operand in data at the byte lanes of offset. WriteOnce: strb marks the bytes written. PutM and the
	// line of a WriteOnce carry the line in data.
	typedef struct packed {
		req_op_e               op;
		logic [AGENT_W-1:0]    src;
		logic [TXN_W-1:0]      txn;
		logic [LA_W-1:0]       line;
		logic [OFF_W-1:0]      offset;
		logic [4:0]            atop;
		logic                  alloc;
		logic [LINE_BYTES-1:0] strb;
		logic [LINE_BITS-1:0]  data;
	} req_t;

	typedef struct packed {
		snp_op_e            op;
		logic [AGENT_W-1:0] dst;
		logic [LA_W-1:0]    line;
	} snp_t;

	typedef struct packed {
		rsp_op_e              op;
		logic [AGENT_W-1:0]   src;
		logic [LA_W-1:0]      line;
		logic                 dirty;
		logic [LINE_BITS-1:0] data;
	} rsp_t;

	// GNT_ATOMIC_RESP returns the old value (SC: 0 success, 1 failure) at the byte lanes of the request
	typedef struct packed {
		gnt_op_e              op;
		logic [AGENT_W-1:0]   dst;
		logic [TXN_W-1:0]     txn;
		logic                 err;
		logic [LINE_BITS-1:0] data;
	} gnt_t;

	// the power state of a domain (plan 6, ADR 023): its value in the power controller's registers
	typedef enum logic [1:0] { PWR_RUN, PWR_CLOCK_GATED, PWR_RETENTION, PWR_OFF } pwr_state_e;

	// widths of the messages (for code that cannot take $bits of a package type: the Yosys 0.66 front end)
	localparam int REQ_W = 4 + AGENT_W + TXN_W + LA_W + OFF_W + 5 + 1 + LINE_BYTES + LINE_BITS;
	localparam int SNP_W = 2 + AGENT_W + LA_W;
	localparam int RSP_W = 2 + AGENT_W + LA_W + 1 + LINE_BITS;
	localparam int GNT_W = 4 + AGENT_W + TXN_W + 1 + LINE_BITS;

	// Counters are 64 bits wide whatever XLEN is (like mcycle), so a long run never wraps them
	typedef struct packed {
		logic [63:0] accesses, hits, misses, writebacks, snoops;
	} l1_perf_t;

	typedef struct packed {
		logic [63:0] hits, misses, upgrades, recalls, invs, back_invs, atomics, mem_reads, mem_writes;
	} l2_perf_t;

	// RAM (from 0x8000_0000) is cacheable; everything below it (boot ROM, CLINT, power controller, L2
	// control, PLIC, UART, GPIO, GPU registers) is not, and goes through the uncached path in order
	// (assignment to the function name, not `return`: the Yosys 0.66 front end rejects `return |x` here)
	/* verilator lint_off UNUSEDSIGNAL */   // only the bits from 31 up decide
	function automatic logic cacheable(input logic [XLEN-1:0] addr);
		cacheable = |addr[XLEN-1:31];   // addr >= 0x8000_0000 for any XLEN
	endfunction
	/* verilator lint_on UNUSEDSIGNAL */

endpackage
