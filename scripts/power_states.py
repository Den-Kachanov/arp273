#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""The power states of a CPU domain (plan 6, ADR 029): what each state costs per cycle, what a deep state costs
to enter and leave, and after how many idle cycles it pays off (the break-even the idle policy of
sw/lib/hsm.c uses).

Inputs:
  - the UART log of sw/pm/idle.c on the SoC (make pm NHARTS=2: build/pm_n2/idle.out): lines "pm <key> <value>"
    with the entry, exit and resume latencies and the cycles of writing every line of the L1D before the
    sleep, after it (the refill) and once more with every line present (measured);
  - the gate netlist of the domain's logic (core_pipe release + L1I + L1D, the srams as black boxes), mapped to
    sky130_fd_sc_hd by Yosys at the tt_025C_1v80 corner: the cell leakage from the liberty file (an estimate:
    no layout, no srams) and the mean input capacitance of the cells' inputs;
  - the free-running clock pins of the L1s (Yosys clockgate, groups of at least 4 flip-flops, as ADR 028): in
    CLOCK_GATED the core's clock stops but the L1 clock runs;
  - the CoreMark energy per cycle of Sol 2 with clock gating (docs/results/clock-gating.json, ADR 028).

Units: the relative units of scripts/energy.py (one gate-input toggle, ADR 016). Leakage is turned into them
with the clock frequency of the sky130 layout (r5: 25 ns with -1.71 ns setup slack, so 26.7 ns: 37.4 MHz) and
E_unit = C_in * VDD^2 / 2, C_in the mean input capacitance of the netlist's cells (wires ignored): both
assumptions, stated in the output. RETENTION keeps a fraction RET_FRACTION (0.1, an assumption) of the
leakage; OFF none (the always-on isolation cells and the controller are not counted).

Per cycle:  RUN         core energy per CoreMark cycle + leakage
            CLOCK_GATED leakage + the L1 clock (2 units per free clock pin)
            RETENTION   RET_FRACTION x leakage
            OFF         0
A deep entry costs: the flush (each valid line read from the L1D, each dirty one written to the L2), the
refill afterwards (each line read from the L2 and written to the L1D, and the extra cycles of the misses at
the CoreMark energy per cycle), and the software of the wake (the resume cycles at the same rate).
Break-even = entry cost / (CLOCK_GATED per cycle - the state's per cycle): an idle shorter than that is
better spent in CLOCK_GATED. Given for an empty and for a full dirty L1D.

Break-even of OFF over RETENTION: (OFF's entry cost - RETENTION's) / (RETENTION per cycle - OFF per cycle).
Both are given at two corners, tt_025C_1v80 and tt_100C_1v80 (leakage grows with temperature).

The idle L2 bank (plan 6 Task 7): the clock pins an idle bank still drives after the fine gates (Yosys
clockgate on l2_bank with the test geometry of 2 KiB, 4 ways, 5 agents: the full bank keeps its directory in
flip-flops, which Yosys cannot map in reasonable memory, and a chip keeps it in an sram).

Usage: power_states.py [--log build/pm_n2/idle.out] [--out docs/results/power-states.json] [--commit HASH]
(--commit: the commit the RTL and the programs were measured on, recorded in meta; run it on a clean tree)
"""

import argparse
import datetime
import glob
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import energy
import rtl_files

REPO = Path(__file__).resolve().parents[1]
F_HZ = 1e9 / 26.71                     # sky130 layout r5 (2026-11-27): 25 ns period, setup slack -1.71 ns
RET_FRACTION = 0.1                     # leakage kept in RETENTION (retention flops and array): an assumption
LINE_BITS = 512
L1_BYTES, L1_WAYS = 16384, 4           # the SoC's L1D and L1I (rtl/soc/soc_top.sv defaults)
LIBERTY_DIR = "~/.volare/volare/sky130/versions/*/sky130A/libs.ref/sky130_fd_sc_hd/lib"
CORNERS = ("tt_025C_1v80", "tt_100C_1v80")


# ---------------------------------------------------------------------------------------------- liberty
def parse_liberty(text):
    """{cell: {"leak": leakage in leakage_power_unit, "caps": [input pin capacitances]}}, units, nominal VDD"""
    found = [re.search(r'leakage_power_unit\s*:\s*"1(\w+)"', text),
             re.search(r'capacitive_load_unit\s*\(\s*[\d.]+\s*,\s*"(\w+)"', text),
             re.search(r"nom_voltage\s*:\s*([\d.]+)", text)]
    if not all(found):
        raise ValueError("liberty: no leakage_power_unit, capacitive_load_unit or nom_voltage")
    units = {"leak": found[0].group(1), "cap": found[1].group(1)}
    vdd = float(found[2].group(1))
    cells = {}
    for m in re.finditer(r'(?<!\w)cell\s*\(\s*"?([\w]+)"?\s*\)\s*\{', text):
        name, i, depth = m.group(1), m.end(), 1
        j = i
        while depth and j < len(text):          # the cell's block, to its closing brace
            c = text[j]
            depth += (c == "{") - (c == "}")
            j += 1
        body = text[i:j]
        leak = re.search(r"(?<!\w)cell_leakage_power\s*:\s*([\d.eE+-]+)", body)
        caps = []
        for p in re.finditer(r'(?<!\w)pin\s*\(\s*"?(\w+)"?\s*\)\s*\{', body):
            k, d = p.end(), 1
            e = k
            while d and e < len(body):
                d += (body[e] == "{") - (body[e] == "}")
                e += 1
            pin = body[k:e]
            if re.search(r"direction\s*:\s*\"?input", pin):
                cap = re.search(r"(?<!\w)capacitance\s*:\s*([\d.eE+-]+)", pin)
                if cap:
                    caps.append(float(cap.group(1)))
        cells[name] = {"leak": float(leak.group(1)) if leak else 0.0, "caps": caps}
    return cells, units, vdd


def leakage(counts, cells):
    """the total leakage of a netlist (cell type -> count), in the liberty's unit; unknown cells raise"""
    return sum(n * cells[c]["leak"] for c, n in counts.items())


def mean_input_cap(counts, cells):
    """the mean capacitance of the cells' input pins, weighted by how many of each cell there are"""
    total = pins = 0.0
    for c, n in counts.items():
        total += n * sum(cells[c]["caps"])
        pins += n * len(cells[c]["caps"])
    return total / pins


# ---------------------------------------------------------------------------------------------- the model
def per_cycle(leak_units, l1_clock_pins, core_run):
    """units per cycle of each state"""
    cg = leak_units + energy.CLOCK_WEIGHT * l1_clock_pins
    return {"RUN": core_run + leak_units, "CLOCK_GATED": cg, "RETENTION": RET_FRACTION * leak_units, "OFF": 0.0}


def entry_cost(lines, dirty, tag_bits, extra_cycles, resume_cycles, core_run, ways=L1_WAYS):
    """units of one deep entry and its wake: the flush (each valid line: its set read from the L1D, data and
    tags of every way; each dirty one: written to the L2), the refill (each line read from the L2 and written
    to the L1D; the extra cycles of the misses) and the software of the wake"""
    w = energy.SRAM_ACCESS_WEIGHT
    flush = lines * ways * (LINE_BITS + tag_bits) * w + dirty * LINE_BITS * w
    refill = lines * (2 * LINE_BITS + tag_bits) * w + extra_cycles * core_run
    return flush + refill + resume_cycles * core_run


def break_even(cost, cg, state):
    """idle cycles from which `state` (units per cycle) beats CLOCK_GATED (cg): cost / (cg - state)"""
    return cost / (cg - state) if cg > state else float("inf")


# ---------------------------------------------------------------------------------------------- Yosys
def yosys_cells(top, params, sources, lib, clockgate=False):
    """synthesize `top` (srams as black boxes) and return (cell counts by type, json netlist or None)"""
    with tempfile.TemporaryDirectory() as tmp:
        st, nl = Path(tmp) / "st.json", Path(tmp) / "net.json"
        chp = " ".join(f"-set {k} {v}" for k, v in params.items())
        if clockgate:
            # generic gates: count the flip-flops still on the free clock after clockgate (as energy.py)
            tail = f"clockgate -pos ICG CE:CLK:GCLK -min_net_size 4; opt_clean; write_json {nl}"
        else:
            tail = (f"dfflibmap -liberty {lib}; abc -liberty {lib}; opt_clean; delete t:$scopeinfo; "
                    f"tee -q -o {st} stat -json")
        script = (f"read_verilog -sv -mem2reg -DXLEN=64 -DSYNTHESIS {' '.join(map(str, sources))}; "
                  f"{('chparam ' + chp + ' ' + top + '; ') if chp else ''}blackbox sram; hierarchy -top {top}; "
                  f"synth -top {top} -flatten; {tail}")
        r = subprocess.run(["yosys", "-q", "-p", script], cwd=REPO, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"yosys failed on {top}:\n" + (r.stdout + r.stderr)[-2000:])
        if clockgate:
            return None, json.loads(nl.read_text())
        mod = next(iter(json.loads(st.read_text())["modules"].values()))
        counts = dict(mod["num_cells_by_type"])
        counts.pop("sram", None)                   # the black boxes: no liberty model (excluded, stated)
        return counts, None


def free_clock_pins(netlist, clock="clk_i"):
    """clock pins on the free-running clock: flip-flops and ICGs whose clock input is the module's clock"""
    mod = next(iter(netlist["modules"].values()))
    clk = mod["netnames"][clock]["bits"][0]
    n = 0
    for c in mod["cells"].values():
        pins = c["connections"]
        if ("DFF" in c["type"] and pins.get("C") == [clk]) or (c["type"] == "ICG" and pins.get("CLK") == [clk]):
            n += 1
    return n


def read_log(path):
    """the "pm <key> <value> [<key> <value> ...]" lines of idle.c: the last value of each key"""
    out = {}
    for line in Path(path).read_text().splitlines():
        if line.startswith("pm "):
            words = line.split()[1:]
            for k, v in zip(words[0::2], words[1::2], strict=False):
                out[k] = int(v)
    return out


def corner(lib, srcs, parts, pins, core_run, m):
    """leakage, E_unit, the units per cycle of each state and the break-evens at one liberty corner"""
    cells, units, vdd = parse_liberty(Path(lib).read_text())
    counts, leak, ncells = {}, {}, {}
    for top, p in parts.items():
        c, _ = yosys_cells(top, p, srcs, lib)
        counts[top], leak[top], ncells[top] = c, leakage(c, cells), sum(c.values())
    all_counts = {}
    for c in counts.values():
        for k, v in c.items():
            all_counts[k] = all_counts.get(k, 0) + v
    cin = mean_input_cap(all_counts, cells)                       # in the liberty's capacitance unit
    e_unit = 0.5 * cin * {"pf": 1e-12, "ff": 1e-15}[units["cap"].lower()] * vdd * vdd
    leak_w = sum(leak.values()) * {"nw": 1e-9, "uw": 1e-6, "pw": 1e-12}[units["leak"].lower()]
    leak_units = leak_w / F_HZ / e_unit
    states = per_cycle(leak_units, pins["l1i"] + pins["l1d"], core_run)

    nl = L1_BYTES // 64
    tag_bits = 64 - 6 - (nl // L1_WAYS - 1).bit_length()
    extra = max(0, m["ret_dirty_refill"] - m["ret_dirty_hit"])
    cases = {}
    for name, lines, dirty, ex in (("empty", 0, 0, 0), ("full_dirty", nl, nl, extra)):
        ret = entry_cost(lines, dirty, tag_bits, ex, m["ret_clean_resume"], core_run)
        off = entry_cost(lines, dirty, tag_bits, ex, m["off_clean_resume"], core_run)
        cases[name] = {"entry_cost_units": {"RETENTION": ret, "OFF": off},
                       "break_even_cycles": {
                           "RETENTION_over_CLOCK_GATED": break_even(ret, states["CLOCK_GATED"], states["RETENTION"]),
                           "OFF_over_RETENTION": break_even(off - ret, states["RETENTION"], states["OFF"])}}
    return {"liberty": Path(lib).name, "cells": ncells, "leakage_nw": {k: round(v, 2) for k, v in leak.items()},
            "mean_input_cap_pf": cin, "e_unit_j": e_unit, "leakage_units_per_cycle": leak_units,
            "units_per_cycle": states, "l1d": cases}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", default="build/pm_n2/idle.out")
    ap.add_argument("--out", default=None, help="write the results as JSON")
    ap.add_argument("--commit", default=None, help="commit of the measured RTL and programs (a clean tree)")
    args = ap.parse_args()

    libdir = sorted(glob.glob(os.path.expanduser(LIBERTY_DIR)))[-1]
    m = read_log(REPO / args.log)
    srcs = rtl_files.files(with_pkg=True) + [REPO / "rtl/cache" / f"{x}.sv" for x in ("sram", "l1i", "l1d", "l2_bank")]
    l1 = {"BYTES": L1_BYTES, "WAYS": L1_WAYS}
    parts = {"core_pipe": {"DEBUG": 0, **rtl_files.configs()["sol2"]}, "l1i": l1, "l1d": l1}
    lib0 = f"{libdir}/sky130_fd_sc_hd__{CORNERS[0]}.lib"
    pins = {t: free_clock_pins(yosys_cells(t, parts[t], srcs, lib0, clockgate=True)[1]) for t in ("l1i", "l1d")}
    l2 = {"BYTES": 2048, "WAYS": 4, "NAGENTS": 5}
    l2_pins = free_clock_pins(yosys_cells("l2_bank", l2, srcs, lib0, clockgate=True)[1])
    cg = json.loads((REPO / "docs/results/clock-gating.json").read_text())["coremark_iteration"]["clockgate_final"]
    core_run = cg["energy"] / cg["cycles"]

    res = {
        "meta": {"date": datetime.date.today().isoformat(), "commit": args.commit,
                 "tool": "scripts/power_states.py (plan 6)",
                 "f_hz": F_HZ, "ret_fraction": RET_FRACTION, "core_run_units_per_cycle": core_run,
                 "units": "scripts/energy.py relative units (one gate-input toggle, ADR 016)",
                 "estimate": "leakage from cell_leakage_power (Yosys mapping, no layout, srams excluded); E_unit = "
                             "C_in * VDD^2 / 2 from the mean input capacitance (wires excluded); RETENTION keeps "
                             "ret_fraction of the leakage (assumed)"},
        "measured_cycles": m,
        "l1_free_clock_pins": pins,
        "l2_bank_idle": {"geometry": l2, "free_clock_pins": l2_pins,
                         "units_per_idle_cycle": energy.CLOCK_WEIGHT * l2_pins},
        "corners": {c: corner(f"{libdir}/sky130_fd_sc_hd__{c}.lib", srcs, parts, pins, core_run, m) for c in CORNERS},
    }
    for c, r in res["corners"].items():
        print(f"{c}: domain leakage {sum(r['leakage_nw'].values()):.1f} nW (estimate), E_unit "
              f"{r['e_unit_j'] * 1e15:.2f} fJ, leakage {r['leakage_units_per_cycle']:.2f} units/cycle at "
              f"{F_HZ / 1e6:.1f} MHz")
        for k, v in r["units_per_cycle"].items():
            print(f"  {k:12s} {v:12.2f} units/cycle")
        for name, v in r["l1d"].items():
            b = v["break_even_cycles"]
            print(f"  L1D {name:10s} RETENTION over CLOCK_GATED from {b['RETENTION_over_CLOCK_GATED']:.4g} cycles, "
                  f"OFF over RETENTION from {b['OFF_over_RETENTION']:.4g} cycles")
    print(f"idle L2 bank (2 KiB): {l2_pins} free clock pins, {energy.CLOCK_WEIGHT * l2_pins} units per idle cycle")
    if args.out:
        Path(args.out).write_text(json.dumps(res, indent=1) + "\n")


if __name__ == "__main__":
    main()
