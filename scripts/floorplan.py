#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
Floorplan estimate: how the core could look on a die, block by block

Usage: floorplan.py [--top core] [--xlen 64] [--seed 1] [--starts 16] [-j N] [--out build/floorplan]

1. Area. Yosys synthesizes the design with the hierarchy kept, maps it to plain CMOS gates
   (NAND, NOR, NOT and D flip-flops; `abc -g cmos2`) and counts transistors per module, the same
   way `stat -tech cmos` does (NAND/NOR 4, NOT 2, D flip-flop 16). Gate equivalents (GE) are
   transistors / 4, one GE being a 2-input NAND. The area in um^2 assumes the sky130 high-density
   library, where a NAND2 cell is 3.75 um^2, and a placement utilisation of 70 %. These two numbers
   are assumptions, not measurements: the result is an order of magnitude, not a layout.
2. Connections. From the same netlist: every net bit of the top module is traced to the blocks
   it touches (sub-module instances, the glue logic of the top module itself, the top-level
   ports). Bits shared by a pair of blocks form a bus between them. Clock and reset, and any bit
   that reaches more than 6 blocks, are global nets and are not drawn as buses.
3. Placement. Classic slicing floorplanning (Wong and Liu, 1986): a normalized Polish expression
   is improved by simulated annealing; each block is soft (aspect ratio 1:2 to 2:1); the cost is
   the die area, the bus length (bits x Manhattan distance between block centres) and a penalty
   for a die far from square. Each group of top-level ports gets an edge of the die (also chosen
   by the annealing) and sits on it at the point nearest to the blocks it connects to.
   Annealing is random: --starts independent runs with seeds seed, seed + 1, ... run in parallel
   processes (-j, default: number of CPUs) and the one with the lowest cost is kept
4. Drawing: the die with the blocks to scale, buses with their width in bits, the port groups on
   the edges, and a table of the numbers.
5. With --nest, a block that has sub-modules of its own (a core in the SoC) is opened: its parts are
   placed by the same annealing, with the block's own aspect ratio as the target, and drawn inside it;
   the block itself becomes translucent. The same part has the same colour in every block. Inside a
   block the areas keep their proportions but are stretched a little to fill its rectangle.

Blocks that are flip-flop arrays here (the register file) would be a memory macro or latch
array on a real chip, much smaller than flip-flops; the estimate keeps what the RTL gives.
"""

import argparse
import glob
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import rtl_files

REPO = Path(__file__).resolve().parents[1]
TRANSISTORS = {"$_NAND_": 4, "$_NOR_": 4, "$_NOT_": 2, "$_DFF_P_": 16}
NAND2_UM2 = 3.75          # sky130_fd_sc_hd nand2_1, an assumption for the estimate
UTILISATION = 0.70        # share of the block area taken by cells, an assumption
GLOBAL_FANOUT = 6
# the parts inside an opened block: lighter, so that they read as a second level
INNER_COLORS = ("#9ecae9", "#ffbe7d", "#8cd17d", "#ff9d9a", "#86bcb6", "#f1ce63", "#d4a6c8", "#fabfd2",
                "#d7b5a6", "#b6992d", "#79706e", "#a0cbe8")
COLORS = ("#4e79a7", "#f28e2b", "#59a14f", "#e15759", "#76b7b2", "#edc948", "#b07aa1", "#ff9da7",
          "#9c755f", "#bab0ac")


SKY130_UTILISATION = 0.50  # as in the OpenLane runs of the cores (FP_CORE_UTIL 40, 50% after placement)
LIB_AREAS = {}             # --sky130: cell type -> area in um2, read from the Liberty file
SKIP_GROUPS = set()        # --release: port groups that are not pins of the chip (debug outputs)


def cell_cost(cell_type):
    """the cost of a cell: transistors (abc -g cmos2) or, with --sky130, its area in um2 from the library"""
    table = LIB_AREAS or TRANSISTORS
    if cell_type not in table:
        raise ValueError(f"floorplan: unexpected cell {cell_type}")
    return table[cell_type]


def cost_um2(cost):
    """the area of cells in um2 (before the utilisation) from a summed cost"""
    return cost if LIB_AREAS else cost / 4 * NAND2_UM2


def read_liberty_areas(lib):
    """cell name -> area in um2 from a Liberty file: the first `area` after each `cell (...)` header"""
    text = Path(lib).read_text()
    heads = list(re.finditer(r'^\s*cell\s*\(\s*"?([\w$]+)"?\s*\)\s*\{', text, re.M))
    areas = {}
    for k, m in enumerate(heads):
        end = heads[k + 1].start() if k + 1 < len(heads) else len(text)
        a = re.search(r"\barea\s*:\s*([\d.]+)", text[m.end():end])
        if a:
            areas[m.group(1)] = float(a.group(1))
    return areas


def sources():
    files = rtl_files.files(REPO, with_pkg=True, with_soc=True)
    return [str(f.relative_to(REPO)) for f in files]


def synthesize(top, xlen, tmp, lib=None, release=False):
    json_path = Path(tmp) / "netlist.json"
    if lib:      # the cells of the sky130 library, so the areas are those of real cells
        mapping = f"dfflegalize -cell $_DFF_P_ x; dfflibmap -liberty {lib}; abc -liberty {lib}"
    else:
        mapping = "dfflegalize -cell $_DFF_P_ x; abc -g cmos2"
    chparam = f"chparam -set DEBUG 0 {top}; " if release else ""
    script = (f"read_verilog -sv -DXLEN={xlen} {' '.join(sources())}; {chparam}synth -top {top}; "
              f"{mapping}; opt_clean; write_json {json_path}")
    subprocess.run(["yosys", "-q", "-p", script], check=True, capture_output=True, text=True, cwd=REPO)
    return json.loads(json_path.read_text())["modules"]


def module_transistors(mods, name):
    """Transistors of a module including its sub-modules"""
    total = 0
    for cell in mods[name]["cells"].values():
        if cell["type"] in mods:
            total += module_transistors(mods, cell["type"])
        else:
            total += cell_cost(cell["type"])
    return total


def clean(type_name):
    """the module name of a type: Yosys names a parameterized module $paramod\\name\\... or $paramod$<hash>\\name"""
    if type_name.startswith("$paramod"):
        parts = type_name.split("\\")
        return parts[1] if type_name.startswith("$paramod\\") else parts[-1]
    return type_name


def instance_label(inst):
    """a short name from an instance path: g_hart[1].u_core -> hart1_core, u_arb_d -> arb_d"""
    segs = [x[2:] if x.startswith(("u_", "g_")) else x for x in inst.lstrip("\\").split(".")]
    return "_".join(segs).replace("[", "").replace("]", "")


def blocks_and_buses(mods, top):
    """Blocks with transistor counts, buses between blocks, and the top-level port groups"""
    topm = mods[top]
    blocks, glue_t = {}, 0
    endpoints = {}                       # net bit -> set of endpoints
    drivers, loads = {}, {}              # net bit -> blocks that drive it, blocks that read it

    def touch(bit, who, out=None):
        if isinstance(bit, int):
            endpoints.setdefault(bit, set()).add(who)
            if out is True:
                drivers.setdefault(bit, set()).add(who)
            elif out is False:
                loads.setdefault(bit, set()).add(who)

    def is_output(cell, port):
        d = cell.get("port_directions", {}).get(port)
        return d == "output" if d else port in ("Y", "X", "Q", "Q_N", "Z", "SUM", "COUT", "HI", "LO")

    # a block is named after its module; a module used twice (the pipeline has two lsu, the SoC two
    # cores with different HART_ID) is named after the instance instead: u_lsu_mem -> lsu_mem,
    # g_hart[1].u_core -> hart1_core
    types = [clean(c["type"]) for c in topm["cells"].values() if c["type"] in mods]

    for inst, cell in topm["cells"].items():
        if cell["type"] in mods:
            name = clean(cell["type"])
            if types.count(name) > 1:
                name = instance_label(inst)
            blocks[name] = {"t": module_transistors(mods, cell["type"]), "inst": inst, "type": cell["type"]}
            for pn, bits in cell["connections"].items():
                for b in bits:
                    touch(b, name, is_output(cell, pn))
        else:
            glue_t += cell_cost(cell["type"])
            for pn, bits in cell["connections"].items():
                for b in bits:
                    touch(b, "glue", is_output(cell, pn))
    if glue_t:
        blocks["glue"] = {"t": glue_t, "inst": f"{top}.sv"}

    globals_, port_group = set(), {}
    for pname, port in topm["ports"].items():
        group = pname.split("_")[0] if pname not in ("clk_i", "rst_ni") else pname
        if group in SKIP_GROUPS:
            continue
        if pname in ("clk_i", "rst_ni"):
            globals_.update(b for b in port["bits"] if isinstance(b, int))
            continue
        port_group[group] = port_group.get(group, 0) + len(port["bits"])
        for b in port["bits"]:
            touch(b, f"io:{group}", port["direction"] == "input")

    buses = {}
    for bit, ends in endpoints.items():
        if bit in globals_ or len(ends) > GLOBAL_FANOUT:
            continue
        ends = sorted(ends)
        for i in range(len(ends)):
            for j in range(i + 1, len(ends)):
                key = (ends[i], ends[j])
                buses[key] = buses.get(key, 0) + 1
    # direction: how many bits of the bus a block drives into another one
    dirs = {}
    for bit in endpoints:
        if bit in globals_ or len(endpoints[bit]) > GLOBAL_FANOUT:
            continue
        for d in drivers.get(bit, ()):
            for ld in loads.get(bit, ()):
                if d != ld:
                    dirs[(d, ld)] = dirs.get((d, ld), 0) + 1
    # the module's own logic (what is not in a sub-module) is named after the module
    own = f"{clean(top)} logic"
    if "glue" in blocks:
        blocks[own] = blocks.pop("glue")
        buses = {tuple(sorted(own if e == "glue" else e for e in k)): v for k, v in buses.items()}
        dirs = {tuple(own if e == "glue" else e for e in k): v for k, v in dirs.items()}
    return blocks, buses, port_group, dirs


# ---------- slicing floorplan, Wong-Liu ----------

ASPECTS = (0.5, 0.7, 1.0, 1.4, 2.0)


def pareto(shapes):
    """Keep shapes (w, h) that are not dominated, sorted by width"""
    shapes = sorted(set(shapes))
    out, best_h = [], math.inf
    for w, h in shapes:
        if h < best_h - 1e-9:
            out.append((w, h))
            best_h = h
    return out


def evaluate(expr, area):
    """Shape curves bottom-up; return the root curve and, per node, how each shape was built"""
    stack = []
    for tok in expr:
        if tok in ("H", "V"):
            b, a = stack.pop(), stack.pop()
            combos = []
            for ia, (wa, ha) in enumerate(a[0]):
                for ib, (wb, hb) in enumerate(b[0]):
                    if tok == "V":
                        combos.append(((wa + wb, max(ha, hb)), ia, ib))
                    else:
                        combos.append(((max(wa, wb), ha + hb), ia, ib))
            keep = pareto([c[0] for c in combos])
            src = {}
            for shp, ia, ib in combos:
                if shp in keep and shp not in src:
                    src[shp] = (ia, ib)
            stack.append((keep, (tok, a, b, [src[s] for s in keep])))
        else:
            s = [(math.sqrt(area[tok] * r), math.sqrt(area[tok] / r)) for r in ASPECTS]
            stack.append((pareto(s), ("leaf", tok)))
    return stack[0]


def assign(node, k, x, y, rects):
    """Place shape k of a node at (x, y), recursively"""
    shapes, info = node
    w, h = shapes[k]
    if info[0] == "leaf":
        rects[info[1]] = (x, y, w, h)
        return
    tok, a, b, src = info
    ia, ib = src[k]
    assign(a, ia, x, y, rects)
    if tok == "V":
        assign(b, ib, x + a[0][ia][0], y, rects)
    else:
        assign(b, ib, x, y + a[0][ia][1], rects)


def floorplan(names, area, buses, port_group, seed, iters=20000, target=None):
    """
    Simulated annealing over normalized Polish expressions; return (rects, die_w, die_h, wirelength).
    target: the wanted width / height (for the parts of an opened block); None: as square as is cheap
    """
    rng = random.Random(seed)
    edges = [(a, b, w) for (a, b), w in buses.items()]
    groups = sorted(port_group)
    total_area = sum(area.values())

    def pins(sides, centre, die_w, die_h):
        """Each port group on its edge, at the bus-weighted centre of the blocks it connects to"""
        pts = {}
        for g in groups:
            io = f"io:{g}"
            peers = [(b if a == io else a, wt) for a, b, wt in edges if io in (a, b)]
            peers = [(n, wt) for n, wt in peers if n in centre]
            tot = sum(wt for _, wt in peers) or 1
            cx = sum(centre[n][0] * wt for n, wt in peers) / tot if peers else die_w / 2
            cy = sum(centre[n][1] * wt for n, wt in peers) / tot if peers else die_h / 2
            pts[io] = [(0.0, cy), (die_w, cy), (cx, 0.0), (cx, die_h)][sides[g]]
        # groups on the same edge keep a minimum distance, so that they and their labels do not overlap
        for side in range(4):
            on_side = sorted((io for io in pts if sides[io[3:]] == side),
                             key=lambda io: pts[io][1] if side < 2 else pts[io][0])
            length = die_h if side < 2 else die_w
            gap = length / (len(on_side) + 1) if len(on_side) > 1 else 0
            gap = min(gap, 0.12 * length)
            prev = -math.inf
            for io in on_side:
                v = pts[io][1] if side < 2 else pts[io][0]
                v = min(max(v, prev + gap, 0.05 * length), 0.95 * length)
                pts[io] = (pts[io][0], v) if side < 2 else (v, pts[io][1])
                prev = v
        return pts

    def cost(expr, sides):
        root = evaluate(expr, area)
        best = None
        for k, (w, h) in enumerate(root[0]):
            rects = {}
            assign(root, k, 0.0, 0.0, rects)
            centre = {n: (r[0] + r[2] / 2, r[1] + r[3] / 2) for n, r in rects.items()}
            centre.update(pins(sides, dict(centre), w, h))
            wl = sum(wt * (abs(centre[a][0] - centre[b][0]) + abs(centre[a][1] - centre[b][1]))
                     for a, b, wt in edges if a in centre and b in centre)
            if target is None:
                aspect = max(w / h, h / w)
            else:
                aspect = math.exp(abs(math.log((w / h) / target)))
            c = (w * h) / total_area + 0.6 * wl / (wl_norm * math.sqrt(total_area)) + 0.3 * (aspect - 1)
            if best is None or c < best[0]:
                best = (c, rects, w, h, wl, centre)
        assert best is not None
        return best

    wl_norm = max(sum(buses.values()), 1)
    # initial expression: a row of blocks
    expr = [names[0]]
    for n in names[1:]:
        expr += [n, "V" if len(expr) % 4 == 1 else "H"]

    def valid(e):
        operands = 0
        for i, t in enumerate(e):
            operands += -1 if t in ("H", "V") else 1
            if operands < 1:
                return False
            if t in ("H", "V") and i > 0 and e[i - 1] == t:
                return False        # normalized: no two equal operators in a row
        return operands == 1

    sides = {g: i % 4 for i, g in enumerate(groups)}
    cur = cost(expr, sides)
    best_expr, best = expr[:], cur
    temp = 1.0
    for it in range(iters):
        e, sd = expr[:], dict(sides)
        move = rng.randrange(4 if groups else 3)
        idx = [i for i, t in enumerate(e) if t not in ("H", "V")]
        if move == 0:                                   # swap two adjacent operands
            k = rng.randrange(len(idx) - 1)
            e[idx[k]], e[idx[k + 1]] = e[idx[k + 1]], e[idx[k]]
        elif move == 1:                                 # complement a chain of operators
            ops = [i for i, t in enumerate(e) if t in ("H", "V")]
            i = rng.choice(ops)
            while i < len(e) and e[i] in ("H", "V"):
                e[i] = "V" if e[i] == "H" else "H"
                i += 1
        elif move == 2:                                 # swap an operand with a neighbouring operator
            i = rng.randrange(len(e) - 1)
            if (e[i] in ("H", "V")) != (e[i + 1] in ("H", "V")):
                e[i], e[i + 1] = e[i + 1], e[i]
        else:                                           # move a port group to another edge
            sd[rng.choice(groups)] = rng.randrange(4)
        if not valid(e):
            continue
        new = cost(e, sd)
        if new[0] < cur[0] or rng.random() < math.exp((cur[0] - new[0]) / max(temp, 1e-9)):
            expr, sides, cur = e, sd, new
            if cur[0] < best[0]:
                best_expr, best = expr[:], cur
        temp = 1.0 * (0.9995 ** it)
    cost_value, rects, w, h, wl, centre = best
    return cost_value, rects, w, h, wl, best_expr, {k: v for k, v in centre.items() if k.startswith("io:")}


# ---------- wires: orthogonal routes of the buses ----------

WIRE_GAP = 3.0           # px between parallel wires


def wire_width(bits):
    return min(12.0, 1.0 + 0.55 * math.sqrt(bits))


def exit_sides(a, b):
    """the sides of rectangles a and b (x0, y0, x1, y1; y down) that face each other: L, R, T, B"""
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    if ax1 <= bx0 + 0.5:
        return "R", "L"
    if bx1 <= ax0 + 0.5:
        return "L", "R"
    if ay1 <= by0 + 0.5:
        return "B", "T"
    if by1 <= ay0 + 0.5:
        return "T", "B"
    dx, dy = (bx0 + bx1 - ax0 - ax1) / 2, (by0 + by1 - ay0 - ay1) / 2
    if abs(dx) >= abs(dy):
        return ("R", "L") if dx > 0 else ("L", "R")
    return ("B", "T") if dy > 0 else ("T", "B")


def spread(items, lo, hi):
    """positions along an edge [lo, hi] for wires (id, wanted position, width): as wanted, but apart"""
    items = sorted(items, key=lambda it: it[1])
    pos = []
    for k, (_, want, wd) in enumerate(items):
        p = min(max(want, lo + wd / 2), hi - wd / 2)
        if k:
            p = max(p, pos[-1] + (items[k - 1][2] + wd) / 2 + WIRE_GAP)
        pos.append(p)
    if items and pos[-1] + items[-1][2] / 2 > hi:
        pos[-1] = hi - items[-1][2] / 2
        for k in range(len(items) - 2, -1, -1):
            pos[k] = min(pos[k], pos[k + 1] - (items[k][2] + items[k + 1][2]) / 2 - WIRE_GAP)
    return {items[k][0]: pos[k] for k in range(len(items))}


def route_buses(rects, pins, buses):
    """
    Orthogonal routes (px, y down). rects: name -> (x0, y0, x1, y1); pins: name -> (x, y).
    Every bus leaves a block at the side that faces its other end, at its own place on that edge, and
    reaches the other end the same way; the middle segment of a Z-route takes a free lane.
    Returns {(a, b): [(x, y), ...]}.
    """
    box = {n: r for n, r in rects.items()}
    for n, (x, y) in pins.items():
        box[n] = (x, y, x, y)
    todo = [(k, v) for k, v in buses.items() if k[0] in box and k[1] in box]
    sides = {k: exit_sides(box[k[0]], box[k[1]]) for k, _ in todo}
    # places on the edges: (block, side) -> wires that leave there
    want = {}
    for (a, b), bits in todo:
        for end, other, side in ((a, b, sides[(a, b)][0]), (b, a, sides[(a, b)][1])):
            if end in pins:
                continue
            cx, cy = (box[other][0] + box[other][2]) / 2, (box[other][1] + box[other][3]) / 2
            want.setdefault((end, side), []).append(((a, b), cy if side in "LR" else cx, wire_width(bits)))
    port = {}
    for (end, side), items in want.items():
        x0, y0, x1, y1 = box[end]
        lo, hi = (y0 + 3, y1 - 3) if side in "LR" else (x0 + 3, x1 - 3)
        for key, pos in spread(items, lo, hi).items():
            port[(key, end)] = pos
    verticals, horizontals = [], []          # (coordinate, from, to, width) of the laid segments

    def free(lane, a0, a1, wd, laid):
        lo, hi = min(a0, a1), max(a0, a1)
        for c, l0, l1, w2 in laid:
            if abs(lane - c) < (wd + w2) / 2 + WIRE_GAP and min(hi, l1) - max(lo, l0) > 0:
                return False
        return True

    routes = {}
    for (a, b), bits in sorted(todo, key=lambda kv: -kv[1]):
        sa, sb = sides[(a, b)]
        wd = wire_width(bits)

        def end_point(end, side, key=(a, b)):
            if end in pins:
                return pins[end]
            x0, y0, x1, y1 = box[end]
            q = port[(key, end)]
            return {"L": (x0, q), "R": (x1, q), "T": (q, y0), "B": (q, y1)}[side]

        pa, pb = end_point(a, sa), end_point(b, sb)
        if sa in "LR":
            if abs(pa[1] - pb[1]) < 0.5:
                routes[(a, b)] = [pa, pb]
                continue
            mid = (pa[0] + pb[0]) / 2
            for k in range(0, 40):
                lane = mid + (k + 1) // 2 * 4 * (1 if k % 2 else -1) if k else mid
                if free(lane, pa[1], pb[1], wd, verticals):
                    break
            verticals.append((lane, min(pa[1], pb[1]), max(pa[1], pb[1]), wd))
            routes[(a, b)] = [pa, (lane, pa[1]), (lane, pb[1]), pb]
        else:
            if abs(pa[0] - pb[0]) < 0.5:
                routes[(a, b)] = [pa, pb]
                continue
            mid = (pa[1] + pb[1]) / 2
            for k in range(0, 40):
                lane = mid + (k + 1) // 2 * 4 * (1 if k % 2 else -1) if k else mid
                if free(lane, pa[0], pb[0], wd, horizontals):
                    break
            horizontals.append((lane, min(pa[0], pb[0]), max(pa[0], pb[0]), wd))
            routes[(a, b)] = [pa, (pa[0], lane), (pb[0], lane), pb]
    return routes


def draw_wires(o, routes, buses, dirs, pins, opacity=0.95):
    """SVG for routed buses: dark casing, light wire, arrows in the direction of the signal, bit counts"""
    order = sorted(routes, key=lambda k: -buses[k])
    for key in order:                                        # casings first, so they never cover a wire
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in routes[key])
        o.append(f'<polyline points="{pts}" fill="none" stroke="#10151b" stroke-opacity="0.8" '
                 f'stroke-width="{wire_width(buses[key]) + 3:.1f}" stroke-linejoin="round"/>')
    for key in order:
        a, b = key
        bits = buses[key]
        wd = wire_width(bits)
        col = "#f5d76e" if (a in pins or b in pins) else "#ffffff"
        pts = routes[key]
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        n_ab, n_ba = (dirs or {}).get((a, b), 0), (dirs or {}).get((b, a), 0)
        o.append(f'<g><title>{a} -> {b}: {n_ab} bits; {b} -> {a}: {n_ba} bits</title>'
                 f'<polyline points="{poly}" fill="none" stroke="{col}" stroke-opacity="{opacity}" '
                 f'stroke-width="{wd:.1f}" stroke-linejoin="round"/></g>')
        for (end, prev, drives) in ((pts[-1], pts[-2], n_ab), (pts[0], pts[1], n_ba)):
            if not drives:
                continue
            dx, dy = end[0] - prev[0], end[1] - prev[1]
            ln = math.hypot(dx, dy) or 1.0
            ux, uy = dx / ln, dy / ln
            h, hw = wd + 7, wd / 2 + 3.5
            bx, by = end[0] - ux * h, end[1] - uy * h
            o.append(f'<polygon points="{end[0]:.1f},{end[1]:.1f} {bx - uy * hw:.1f},{by + ux * hw:.1f} '
                     f'{bx + uy * hw:.1f},{by - ux * hw:.1f}" fill="{col}" stroke="#10151b" stroke-width="1"/>')
    for key in order:                                        # bit counts on the longest segment
        pts = routes[key]
        k = max(range(len(pts) - 1), key=lambda i: math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]))
        (x0, y0), (x1, y1) = pts[k], pts[k + 1]
        o.append(f'<text x="{(x0 + x1) / 2:.1f}" y="{(y0 + y1) / 2 + 4:.1f}" font-size="11" font-weight="bold" '
                 f'text-anchor="middle" fill="#10151b" stroke="#ffffff" stroke-width="3" paint-order="stroke">'
                 f'{buses[key]}</text>')


def draw(top, xlen, blocks, area_um2, buses, port_group, rects, die_w, die_h, wl, pins, svg_path, nested=None,
         dirs=None):
    """nested: opened blocks, name -> {"rects": parts placed in die coordinates, "area": area of each part}"""
    nested = nested or {}
    scale = 1150 / max(die_w, die_h)

    # channels for the wires: every block is drawn a little smaller, so that neighbours do not touch
    def inset(r, px):
        i = min(px / scale, r[2] / 4, r[3] / 4)
        return (r[0] + i, r[1] + i, r[2] - 2 * i, r[3] - 2 * i)

    rects = {n: inset(r, 9) for n, r in rects.items()}
    nested = {n: {**nb, "rects": {q: inset(r, 5) for q, r in nb["rects"].items()}} for n, nb in nested.items()}
    margin, table_w = 150, 470
    W = int(die_w * scale) + 2 * margin + table_w
    H = max(int(die_h * scale) + 2 * margin + 60, 760)
    ox, oy = margin, margin + 40

    def P(x, y):
        return ox + x * scale, oy + (die_h - y) * scale     # y up, like a layout viewer

    order = sorted(blocks, key=lambda n: -area_um2[n])
    color = {n: COLORS[i % len(COLORS)] for i, n in enumerate(order)}
    total = sum(area_um2.values())
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
         f'font-family="sans-serif">',
         f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
         f'<text x="{margin}" y="38" font-size="22" font-weight="bold" fill="#222">Floorplan estimate of {top} '
         f'(XLEN = {xlen}): {die_w:.0f} x {die_h:.0f} um, {die_w * die_h / 1e6:.3f} mm2</text>',
         (f'<text x="{margin}" y="60" font-size="13" fill="#555">Area: sky130 hd cells from Yosys synthesis (abc -liberty) '
          f'/ {UTILISATION:.0%} utilisation; slicing floorplan by simulated annealing; areas and bus widths are '
          f'real, the positions are an estimate, not a layout</text>' if LIB_AREAS else
          f'<text x="{margin}" y="60" font-size="13" fill="#555">Area from transistor counts (Yosys, abc -g cmos2) x '
          f'{NAND2_UM2} um2 per NAND2 (sky130 hd) / {UTILISATION:.0%} utilisation; slicing floorplan by simulated '
          f'annealing; an estimate, not a layout</text>')]
    # die
    x0, y0 = P(0, die_h)
    o.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{die_w * scale:.1f}" height="{die_h * scale:.1f}" '
             f'fill="#20262e" stroke="#c9a227" stroke-width="3"/>')
    # blocks; an opened block is translucent, its parts inside it
    inner_names = sorted({p for nb in nested.values() for p in nb["rects"]},
                         key=lambda p: -max(nb["area"].get(p, 0) for nb in nested.values()))
    inner_color = {p: INNER_COLORS[i % len(INNER_COLORS)] for i, p in enumerate(inner_names)}
    for n in order:
        x, y, w, h = rects[n]
        rx, ry = P(x, y + h)
        opened = n in nested
        o.append(f'<rect x="{rx + 2:.1f}" y="{ry + 2:.1f}" width="{w * scale - 4:.1f}" height="{h * scale - 4:.1f}" '
                 f'fill="{color[n]}" fill-opacity="{0.3 if opened else 0.85}" stroke="{color[n] if opened else "#111"}" '
                 f'stroke-width="{3 if opened else 1}"/>')
        for part, (qx, qy, qw, qh) in nested.get(n, {}).get("rects", {}).items():
            sx, sy = P(qx, qy + qh)
            o.append(f'<rect x="{sx + 1.5:.1f}" y="{sy + 1.5:.1f}" width="{qw * scale - 3:.1f}" height="{qh * scale - 3:.1f}" '
                     f'fill="{inner_color[part]}" fill-opacity="0.55" stroke="#111" stroke-opacity="0.6" '
                     f'stroke-width="0.8"/>')
    # buses: orthogonal wires between the edges of the blocks; inside opened blocks, between their parts
    def px_rect(r):
        x0, y0 = P(r[0], r[1] + r[3])
        return (x0, y0, x0 + r[2] * scale, y0 + r[3] * scale)

    for nb in nested.values():
        rp = {q: px_rect(r) for q, r in nb["rects"].items()}
        draw_wires(o, route_buses(rp, {}, nb["buses"]), nb["buses"], nb["dirs"], {}, opacity=0.9)
    rp = {n: px_rect(r) for n, r in rects.items()}
    pp = {name: P(px, py) for name, (px, py) in pins.items()}
    draw_wires(o, route_buses(rp, pp, buses), buses, dirs, pp)
    # names of the parts in opened blocks
    for nb in nested.values():
        for part, (qx, qy, qw, qh) in nb["rects"].items():
            cx, cy = P(qx + qw / 2, qy + qh / 2)
            if min(qw, qh) * scale < 34:
                continue
            fs = max(8, min(13, int(qw * scale / (0.62 * len(part)))))
            o.append(f'<text x="{cx:.1f}" y="{cy + 4:.1f}" font-size="{fs}" text-anchor="middle" fill="#111">{part}</text>')
    # labels on top of the buses
    for n in order:
        x, y, w, h = rects[n]
        cx, cy = P(x + w / 2, y + h / 2)
        if n in nested:
            # the name of an opened block in its top band, so that its parts stay visible
            tx_, ty_ = P(x, y + h)
            o.append(f'<text x="{tx_ + 10:.1f}" y="{ty_ + 22:.1f}" font-size="17" font-weight="bold" fill="#fff" '
                     f'stroke="#111" stroke-width="3" paint-order="stroke">{n}  {area_um2[n] / 1e3:.1f}k um2</text>')
            continue
        box = min(w, h) * scale
        if box < 60:
            # too small for a label inside: a short tag, the full name is in the table
            o.append(f'<text x="{cx:.1f}" y="{cy + 4:.1f}" font-size="10" font-weight="bold" text-anchor="middle" '
                     f'fill="#fff" stroke="#111" stroke-width="2.5" paint-order="stroke">{n[:3]}</text>')
            continue
        # fit the name into the block width (about 0.6 em per character)
        fs = max(9, min(20, int(box / 7), int(w * scale / (0.62 * len(n)))))
        o.append(f'<text x="{cx:.1f}" y="{cy - 2:.1f}" font-size="{fs}" font-weight="bold" text-anchor="middle" '
                 f'fill="#fff" stroke="#111" stroke-width="3" paint-order="stroke">{n}</text>')
        o.append(f'<text x="{cx:.1f}" y="{cy + fs - 2:.1f}" font-size="{max(9, fs - 5)}" text-anchor="middle" '
                 f'fill="#fff" stroke="#111" stroke-width="3" paint-order="stroke">'
                 f'{area_um2[n] / 1e3:.1f}k um2</text>')
    # port groups on the edge
    for name, (px, py) in pins.items():
        cx, cy = P(px, py)
        g = name[3:]
        o.append(f'<rect x="{cx - 9:.1f}" y="{cy - 9:.1f}" width="18" height="18" fill="#c9a227" stroke="#111"/>')
        dx = -14 if px == 0 else (14 if px >= die_w - 1e-6 else 0)
        dy = 24 if py == 0 else (-14 if py >= die_h - 1e-6 else 4)
        anchor = "end" if dx < 0 else ("start" if dx > 0 else "middle")
        o.append(f'<text x="{cx + dx:.1f}" y="{cy + dy:.1f}" font-size="12" text-anchor="{anchor}" fill="#222">'
                 f'{g} ({port_group[g]} bits)</text>')
    # table
    tx, ty = W - table_w + 10, oy
    head = ("Block         cells um2  area um2   share" if LIB_AREAS else
            "Block     transistors    GE    area um2    share")
    o.append(f'<text x="{tx}" y="{ty}" font-size="15" font-weight="bold" fill="#222">{head}</text>')
    row = 0
    shown_types = set()
    for n in order:
        t = blocks[n]["t"]
        y = ty + 24 + row * 22
        share = 100 * area_um2[n] / total
        cols = (f"{n:<14}{t:>9,.0f}{area_um2[n]:>11,.0f}{share:>7.1f}%" if LIB_AREAS else
                f"{n:<14}{t:>9,}{t / 4:>9,.0f}{area_um2[n]:>11,.0f}{share:>7.1f}%")
        row += 1
        o.append(f'<rect x="{tx}" y="{y - 12}" width="12" height="12" fill="{color[n]}"/>'
                 f'<text x="{tx + 18}" y="{y}" font-size="13" fill="#222" xml:space="preserve">'
                 f'{cols}'
                 f'{f"  [{n[:3]}]" if min(rects[n][2], rects[n][3]) * scale < 60 and n not in nested else ""}</text>')
        if n in nested and clean(blocks[n]["type"]) not in shown_types:
            # the parts of the first opened block of each module, as shares of that block
            shown_types.add(clean(blocks[n]["type"]))
            nb = nested[n]
            for part in sorted(nb["area"], key=lambda q: -nb["area"][q]):
                y = ty + 24 + row * 20
                row += 1
                share = 100 * nb["area"][part] / sum(nb["area"].values())
                o.append(f'<rect x="{tx + 18}" y="{y - 10}" width="10" height="10" fill="{inner_color[part]}"/>'
                         f'<text x="{tx + 34}" y="{y}" font-size="12" fill="#444" xml:space="preserve">'
                         f'{part:<14}{nb["area"][part]:>22,.0f}{share:>7.1f}% of {n}</text>')
    y = ty + 24 + row * 22 + 14
    lines = [f"blocks: {total / 1e6:.3f} mm2; die: {die_w * die_h / 1e6:.3f} mm2 "
             f"(whitespace {100 * (1 - total / (die_w * die_h)):.0f}%)",
             f"bus length: {wl / 1e3:,.0f} bit-mm (bits x Manhattan distance)",
             f"buses: {len(buses)}, {sum(buses.values())} bit connections; clk, rst and nets",
             f"reaching more than {GLOBAL_FANOUT} blocks are global, not drawn",
             f"top-level ports: {sum(port_group.values())} bits in {len(port_group)} groups",
             "regfile: flip-flops here; on silicon a memory macro would be smaller",
             *(["translucent blocks are opened: their parts are drawn inside"] if nested else []),
             "generated by scripts/floorplan.py from the RTL"]
    for i, t in enumerate(lines):
        o.append(f'<text x="{tx}" y="{y + i * 18}" font-size="12" fill="#444">{t}</text>')
    o.append("</svg>")
    svg_path.write_text("\n".join(o) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--top", default="core")
    ap.add_argument("--xlen", type=int, default=64)
    ap.add_argument("--seed", type=int, default=1, help="first annealing seed; the same seeds give the same floorplan")
    ap.add_argument("--starts", type=int, default=16, help="independent annealing runs, the best is kept")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1, help="parallel processes")
    ap.add_argument("--out", default=str(REPO / "build" / "floorplan"))
    ap.add_argument("--nest", action="store_true", help="open blocks that have sub-modules (the cores of the SoC)")
    ap.add_argument("--sky130", action="store_true",
                    help="areas from the sky130 hd cells of Yosys synthesis (needs the open PDK, see --liberty)")
    ap.add_argument("--release", action="store_true",
                    help="the release build (DEBUG = 0): no commit trace; debug outputs are not drawn as pins")
    ap.add_argument("--liberty", help="Liberty file of the cells (default: sky130_fd_sc_hd tt 1.8 V of the volare PDK)")
    args = ap.parse_args()
    global UTILISATION
    lib = None
    if args.release:
        SKIP_GROUPS.update({"commit", "perf", "trap"})
    if args.sky130 or args.liberty:
        found = sorted(glob.glob(str(Path.home() / ".volare/volare/sky130/versions/*/sky130A/libs.ref/"
                                     "sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib")))
        lib = args.liberty or (found[0] if found else None)
        if not lib or not Path(lib).exists():
            sys.exit("floorplan: no Liberty file; install the PDK with volare or pass --liberty")
        LIB_AREAS.update(read_liberty_areas(lib))
        UTILISATION = SKY130_UTILISATION

    with tempfile.TemporaryDirectory(prefix="floorplan_") as tmp:
        mods = synthesize(args.top, args.xlen, tmp, lib, args.release)
    blocks, buses, port_group, dirs = blocks_and_buses(mods, args.top)
    if not blocks:
        sys.exit(f"floorplan: {args.top} has no sub-modules to place")
    area_um2 = {n: cost_um2(b["t"]) / UTILISATION for n, b in blocks.items()}
    names = sorted(blocks, key=lambda n: -area_um2[n])
    seeds = [args.seed + i for i in range(max(1, args.starts))]
    with ProcessPoolExecutor(max_workers=max(1, min(args.jobs, len(seeds)))) as pool:
        runs = list(pool.map(floorplan, *zip(*[(names, area_um2, buses, port_group, sd) for sd in seeds],
                                             strict=True)))
    best_i = min(range(len(runs)), key=lambda i: runs[i][0])
    _, rects, w, h, wl, expr, pins = runs[best_i]
    best_seed = seeds[best_i]
    wls = sorted(r[4] / 1e3 for r in runs)

    # opened blocks: place their parts with the block's aspect ratio as the target, then fit them into it
    nested = {}
    if args.nest:
        for n, b in blocks.items():
            if n.endswith(" logic"):
                continue
            sub, sub_buses, _, sub_dirs = blocks_and_buses(mods, b["type"])
            if len(sub) < 2:
                continue
            # the opened block's own logic is "<module> logic", not "glue" (that name is the top level's)
            sub_area = {q: cost_um2(sb["t"]) / UTILISATION for q, sb in sub.items()}
            sub_names = sorted(sub, key=lambda q: -sub_area[q])
            px, py, pw, ph = rects[n]
            band = 0.06 * ph                     # the block's name is written in this top band
            target = pw / (ph - band)
            with ProcessPoolExecutor(max_workers=max(1, min(args.jobs, 8))) as pool:
                sub_runs = list(pool.map(floorplan, *zip(*[(sub_names, sub_area, sub_buses, {}, args.seed + k, 20000, target)
                                                            for k in range(8)], strict=True)))
            _, srects, sw_, sh_, _, _, _ = min(sub_runs, key=lambda r: r[0])
            fx, fy = pw / sw_, (ph - band) / sh_
            nested[n] = {"rects": {q: (px + r[0] * fx, py + r[1] * fy, r[2] * fx, r[3] * fy) for q, r in srects.items()},
                         "area": sub_area, "buses": sub_buses, "dirs": sub_dirs}

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    svg = out / f"{args.top}_xlen{args.xlen}{'_nested' if nested else ''}.svg"
    draw(args.top, args.xlen, blocks, area_um2, buses, port_group, rects, w, h, wl, pins, svg, nested, dirs)
    (out / f"{args.top}_xlen{args.xlen}.json").write_text(json.dumps({
        "top": args.top, "xlen": args.xlen, "seed": best_seed, "starts": len(seeds),
        "polish_expression": " ".join(expr),
        "assumptions": ({"cells": "sky130_fd_sc_hd, Yosys abc -liberty", "utilisation": UTILISATION} if LIB_AREAS
                        else {"nand2_um2": NAND2_UM2, "utilisation": UTILISATION}),
        "die_um": [round(w, 1), round(h, 1)],
        "blocks": {n: {"cell_cost": round(b["t"], 1), "area_um2": round(area_um2[n], 1),
                       "rect_um": [round(v, 1) for v in rects[n]]} for n, b in blocks.items()},
        "buses_bits": {f"{a} -- {b}": v for (a, b), v in sorted(buses.items(), key=lambda kv: -kv[1])},
        "ports_bits": port_group}, indent=1))

    print(f"floorplan: {args.top}, XLEN = {args.xlen}, {len(seeds)} annealing runs, best seed {best_seed} "
          f"(bus length {wls[0]:.0f} to {wls[-1]:.0f} bit-mm over the runs)")
    for n in names:
        if LIB_AREAS:
            print(f"  {n:<14} {blocks[n]['t']:>10,.0f} um2 of cells {area_um2[n]:>10,.0f} um2 placed")
        else:
            print(f"  {n:<14} {blocks[n]['t']:>8,} transistors {blocks[n]['t'] / 4:>8,.0f} GE {area_um2[n]:>10,.0f} um2")
    print(f"  die {w:.0f} x {h:.0f} um = {w * h / 1e6:.3f} mm2, blocks {sum(area_um2.values()) / 1e6:.3f} mm2")
    print("  largest buses: " + ", ".join(f"{a}-{b} {v}" for (a, b), v in
                                          sorted(buses.items(), key=lambda kv: -kv[1])[:6]))
    shown = svg.relative_to(REPO) if svg.is_relative_to(REPO) else svg
    print(f"  wrote {shown}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
