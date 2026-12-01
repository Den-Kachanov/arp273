# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""The energy model of scripts/energy.py on a tiny made-up netlist (ADR 016); no simulation"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import energy  # noqa: E402

# bits: 1 = clk_i (drives the 2 flip-flops), 2 = rst_ni, 3 = a data net with fanout 3
BIT_OF = {"clk_i": 1, "rst_ni": 2, "d[0]": 3, "d_alias[0]": 3}
LOAD = {1: 2, 2: 2, 3: 3}


def test_clock_counted_once():
    """the clock net is the clock term only; it must not also appear in the logic sum"""
    cycles = 100
    counts = {"clk_i": 2 * cycles, "rst_ni": 1, "d[0]": 10, "d_alias[0]": 10}
    e = energy.energy(cycles, counts, ffs=2, load=LOAD, bit_of=BIT_OF)
    assert e["toggle_load"] == 10 * (3 + 1), "only the data net; an alias counts once"
    assert e["clock"] == energy.CLOCK_WEIGHT * 2 * cycles


def test_partial_coverage_is_caught():
    """the check fails when the coverage file misses most net bits (as without --coverage-underscore)"""
    names = {f"n{i}": i for i in range(100)} | {"perf_cycles_o[0]": 100, "perf_cycles_o[1]": 101}
    full = dict.fromkeys(names, 1) | {"perf_cycles_o[0]": 50, "perf_cycles_o[1]": 25}
    energy.check_coverage("full", 50, full, names)
    partial = {"perf_cycles_o[0]": 50, "perf_cycles_o[1]": 25, "n1": 3}
    with pytest.raises(SystemExit):
        energy.check_coverage("partial", 50, partial, names)


def test_unknown_names_are_caught():
    """names in the coverage file that the netlist does not know mean the two netlists differ"""
    names = {f"n{i}": i for i in range(100)} | {"perf_cycles_o[0]": 100, "perf_cycles_o[1]": 101}
    counts = dict.fromkeys(names, 1) | {"perf_cycles_o[0]": 50, "perf_cycles_o[1]": 25}
    counts |= {f"stray{i}": 1 for i in range(20)}
    with pytest.raises(SystemExit):
        energy.check_coverage("stray", 50, counts, names)


def test_verilator_names_decoded():
    """Verilator writes [ and ] inside a name as __05b and __05d; the netlist has the plain name"""
    assert energy.coverage_name("fq_inst_q__05b0__05d[7]") == "fq_inst_q[0][7]"
    assert energy.coverage_name("u_regfile.wdata_i[9]") == "u_regfile.wdata_i[9]"


def test_constant_bits_are_known_but_free():
    """a net bit tied to 0 or 1 is in the netlist (bit_of maps it to None): known, and costs nothing"""
    bit_of = {"clk_i": 1, "d[0]": 3, "addr[0]": None}
    e = energy.energy(10, {"clk_i": 20, "d[0]": 4, "addr[0]": 0}, ffs=1, load={1: 1, 3: 1}, bit_of=bit_of)
    assert e["toggle_load"] == 4 * 2


def test_flip_flop_regs_are_aliases():
    """write_verilog gives a flip-flop its own reg and assigns it to the netlist's net: the same bit"""
    text = ("  reg n68070;\n  assign mem_cause_q[1] = n68070;\n  assign x = y;\n"
            "  assign \\u_muldiv.div_hi [0] = n69138;\n")
    bit_of = {"mem_cause_q[1]": 7, "x": 8, "y": 9, "u_muldiv.div_hi[0]": 10}
    energy.add_reg_aliases(text, bit_of)
    assert bit_of["n68070"] == 7 and bit_of["x"] == 8
    assert bit_of["n69138"] == 10, "an escaped name (backslash, space before the index)"


# clock energy per clock net (plan 5 Task 2): bit 1 = clk_i, bit 5 = a gated clock from an ICG

def test_ungated_equals_old_formula():
    """every flip-flop on the free-running clock (two toggles a cycle): the old CLOCK_WEIGHT x ffs x cycles"""
    cycles = 100
    assert energy.clock_energy({1: 7}, {1: 2 * cycles}) == energy.CLOCK_WEIGHT * 7 * cycles
    e = energy.energy(cycles, {"clk_i": 2 * cycles, "d[0]": 1}, ffs=7, load=LOAD, bit_of=BIT_OF, clk_ffs={1: 7})
    assert e["clock"] == energy.CLOCK_WEIGHT * 7 * cycles
    e = energy.energy(cycles, {"d[0]": 1}, ffs=7, load=LOAD, bit_of=BIT_OF, clk_ffs={1: 7})
    assert e["clock"] == energy.CLOCK_WEIGHT * 7 * cycles, "clk_i not in the coverage: it runs every cycle"


def test_gated_net_counts_only_its_toggles():
    """flip-flops behind an ICG cost clock energy only when their gated clock toggles; the ICG's own clock
    pin costs like a flip-flop's on the free-running clock"""
    cycles = 100
    bit_of = BIT_OF | {"gclk": 5}
    counts = {"clk_i": 2 * cycles, "gclk": 20}
    e = energy.energy(cycles, counts, ffs=4, load=LOAD | {5: 3}, bit_of=bit_of, clk_ffs={1: 2, 5: 3})
    assert e["clock"] == energy.CLOCK_WEIGHT // 2 * (2 * 2 * cycles + 3 * 20)
    assert e["toggle_load"] == 0, "a clock net is counted by the clock term only"


def test_sram_energy_linear():
    """an SRAM access costs SRAM_ACCESS_WEIGHT per bit, reads and writes alike (an assumption, ADR)"""
    assert energy.sram_energy(0, 0, 512) == 0
    one = energy.sram_energy(1, 0, 512)
    assert one == energy.SRAM_ACCESS_WEIGHT * 512
    assert energy.sram_energy(3, 2, 512) == 5 * one
    assert energy.sram_energy(1, 0, 1024) == 2 * one


def test_clock_nets_from_the_netlist(tmp_path):
    """parse_netlist counts the flip-flops on every clock net, and an ICG's clock pin on the clock it gates"""
    import json
    (tmp_path / "stat.txt").write_text("   Estimated number of transistors:       100\n")
    cells = {
        "f1": {"type": "$_DFF_P_", "connections": {"C": [1], "D": [3], "Q": [4]},
               "port_directions": {"C": "input", "D": "input", "Q": "output"}},
        "f2": {"type": "$_DFF_P_", "connections": {"C": [5], "D": [3], "Q": [6]},
               "port_directions": {"C": "input", "D": "input", "Q": "output"}},
        "f3": {"type": "$_SDFF_PN0_", "connections": {"C": [5], "D": [3], "R": [2], "Q": [7]},
               "port_directions": {"C": "input", "D": "input", "R": "input", "Q": "output"}},
        "g": {"type": energy.ICG_CELL, "connections": {"CLK": [1], "CE": [3], "GCLK": [5]}},   # a black box
    }
    net = {"modules": {"core_pipe": {"cells": cells, "ports": {},
                                     "netnames": {"clk_i": {"bits": [1]}, "rst_ni": {"bits": [2]},
                                                  "d": {"bits": [3]}, "gclk": {"bits": [5]}}}}}
    (tmp_path / "net.json").write_text(json.dumps(net))
    (tmp_path / "net.v").write_text("")
    transistors, ffs, load, bit_of, clk_ffs = energy.parse_netlist(tmp_path)
    assert ffs == 3 and clk_ffs == {1: 2, 5: 2}, clk_ffs
    assert load[3] == 4, "the ICG's enable is a load of its net (no port_directions in the black box)"
    assert transistors == 100 + energy.ICG_TRANSISTORS


# ---------------------------------------------------------------------------- power states (plan 6)
import power_states  # noqa: E402

LIB = """library (tiny) {
    leakage_power_unit : "1nW";
    capacitive_load_unit(1.0000000000, "pf");
    nom_voltage : 1.8000000000;
    cell ("inv") {
        cell_leakage_power : 2.0;
        pin ("A") { direction : "input"; capacitance : 0.002; }
        pin ("Y") { direction : "output"; function : "!A"; }
    }
    cell ("nand2") {
        cell_leakage_power : 3.0;
        pin ("A") { direction : "input"; capacitance : 0.003; }
        pin ("B") { direction : "input"; capacitance : 0.001; }
        pin ("Y") { direction : "output"; }
    }
}
"""


def test_liberty_leakage_and_caps():
    """cell leakage and input pin capacitances from a liberty file; totals by cell count"""
    cells, units, vdd = power_states.parse_liberty(LIB)
    assert units == {"leak": "nW", "cap": "pf"} and vdd == 1.8
    assert cells["inv"] == {"leak": 2.0, "caps": [0.002]}
    assert cells["nand2"]["caps"] == [0.003, 0.001]
    counts = {"inv": 10, "nand2": 5}
    assert power_states.leakage(counts, cells) == 10 * 2.0 + 5 * 3.0
    assert power_states.mean_input_cap(counts, cells) == pytest.approx((10 * 0.002 + 5 * 0.004) / 20)


def test_leakage_by_state():
    """RUN and CLOCK_GATED keep the whole leakage, RETENTION its fraction, OFF none; CLOCK_GATED adds the L1
    clock (CLOCK_WEIGHT units per free clock pin per cycle); RUN adds the core"""
    s = power_states.per_cycle(leak_units=1000.0, l1_clock_pins=50, core_run=20000.0)
    assert s["RUN"] == 21000.0
    assert s["CLOCK_GATED"] == 1000.0 + energy.CLOCK_WEIGHT * 50
    assert s["RETENTION"] == power_states.RET_FRACTION * 1000.0
    assert s["OFF"] == 0.0


def test_entry_cost_and_break_even():
    """an empty L1D costs only the wake's software; a full one its flush and refill too; the break-even is the
    cost over the saving per cycle, infinite when there is no saving"""
    empty = power_states.entry_cost(0, 0, tag_bits=50, extra_cycles=0, resume_cycles=10, core_run=100.0)
    assert empty == 10 * 100.0
    w = energy.SRAM_ACCESS_WEIGHT
    full = power_states.entry_cost(2, 1, tag_bits=50, extra_cycles=30, resume_cycles=10, core_run=100.0, ways=4)
    assert full == 2 * 4 * (512 + 50) * w + 1 * 512 * w + 2 * (2 * 512 + 50) * w + 30 * 100.0 + 10 * 100.0
    assert power_states.break_even(1000.0, cg=30.0, state=10.0) == 50.0
    assert power_states.break_even(1000.0, cg=10.0, state=10.0) == float("inf")
