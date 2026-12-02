#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
What the design would roughly be on other process nodes: an estimate, not a measurement

Usage: node_scaling.py [--json docs/results/node-scaling.json] [--svg docs/img/node-scaling.svg]

The one measured point is the Sol 2 core laid out on sky130 (OpenLane 2, run r5). Every other node is that point
times published scaling factors, so the numbers show orders of magnitude and trends, not what a real tape-out
would give:
- 130 nm to 7 nm: the relative area, gate delay and switching energy per node of DeepScaleTool (S. Sarangi,
  B. Baas, "DeepScaleTool: A Tool for the Accurate Estimation of Technology Scaling in the Deep-Submicron Era",
  ISCAS 2021, arXiv:2102.10195, CC BY 4.0; values as in the tool's spreadsheet of 2021-03-02, fitted to Intel
  silicon trends). The ratio between two nodes is what the tool computes.
- The area factors of the sources disagree: DeepScaleTool shrinks a design 754x from 130 nm to 7 nm, the earlier
  equations of Stillmaker and Baas (Integration 58, 2017) 110x (both as quoted in the DeepScaleTool paper). The
  area is given as that range: the large-area end takes the DeepScaleTool curve to the power ln 110 / ln 754.5,
  so that it ends at 110x at 7 nm (an assumption about the shape between the nodes).
- 7 nm to 3 nm: TSMC's own claims, applied as two steps: N7 to N5 1.84x logic density, +15 % speed or -30 %
  power; N5 to N3E 1.6x logic density, +18 % speed or -34 % power. A speed claim is at the same power and a
  power claim at the same speed, so the delay and the energy below are two different operating points.

What it leaves out: SRAM, I/O and analog scale less than logic (the srams are not in the measured area); a
design is re-synthesized and re-timed on each node, not shrunk; leakage per area grows on small nodes (no
factor here); sky130 runs at 1.8 V, more than a typical 130 nm logic process, so the energy from it is high.
"""

import argparse
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# DeepScaleTool, per node: area relative to 45 nm, delay and energy relative to 65 nm
DST = {
    130: (8.3, 1.96, 2.52),
    90: (3.94, 1.31, 1.51),
    65: (2.04, 1.0, 1.0),
    45: (1.0, 0.81, 0.63),
    40: (0.75, 0.76, 0.55),
    32: (0.49, 0.70, 0.44),
    28: (0.35, 0.67, 0.37),
    22: (0.22, 0.62, 0.30),
    14: (0.08, 0.60, 0.19),
    10: (0.03, 0.57, 0.15),
    7: (0.011, 0.53, 0.11),
}
# TSMC claims from 7 nm: (density gain, speed gain, power reduction) per step
TSMC_STEPS = [("N5", 1.84, 1.15, 0.30), ("N3E", 1.6, 1.18, 0.34)]

# The measured point (sky130_fd_sc_hd, OpenLane 2 run r5 of the Sol 2 core macro core_pipe_chip, configuration of
# commit 5b48125, clock 25 ns): cell area, setup slack at the typical corner and at the worst corner, and the
# OpenROAD power report (vectorless default activity) at the 25 ns clock
BASE = {
    "source": "OpenLane 2 run r5, Sol 2 core macro core_pipe_chip, sky130_fd_sc_hd, configuration of commit 5b48125",
    "cell_area_um2": 333651,
    "clock_ns": 25.0,
    "slack_tt_ns": 6.7357,
    "slack_worst_ns": -1.7144,
    "power_w_at_clock": 0.032202,
}
# Areas that are not a layout: the SoC of ADR 029 (2 harts, 1 KiB L1s, 2 KiB L2, Yosys + sky130 liberty, srams
# as black boxes) and the target chip of docs/img/chip-floorplan.svg (an estimated floorplan, mostly not built)
SOC_LOGIC_UM2 = 1174954
TARGET_MM2 = 145.0
NODES = [130, 65, 40, 28, 22, 14, 7, 3]
DST_7NM_AREA = 754.55          # 130 nm to 7 nm, DeepScaleTool (paper, section IV-B)
STILLMAKER_7NM_AREA = 110.0    # the same for Stillmaker and Baas 2017 (as quoted there)
LOW_EXP = __import__("math").log(STILLMAKER_7NM_AREA) / __import__("math").log(DST_7NM_AREA)
COREMARK_PER_MHZ = 1.96


def factors(node):
    """(area, delay, energy) of node relative to 130 nm"""
    a130, d130, e130 = DST[130]
    if node in DST:
        a, d, e = DST[node]
        return a / a130, d / d130, e / e130
    a, d, e = DST[7]
    a, d, e = a / a130, d / d130, e / e130
    for name, dens, speed, power in TSMC_STEPS:
        a, d, e = a / dens, d / speed, e * (1 - power)
        if name == "N3E" and node == 3:
            return a, d, e
    raise ValueError(f"no factors for {node} nm")


def estimate():
    period_tt = BASE["clock_ns"] - BASE["slack_tt_ns"]
    period_worst = BASE["clock_ns"] - BASE["slack_worst_ns"]
    e_cycle_pj = BASE["power_w_at_clock"] * BASE["clock_ns"] * 1e3
    rows = []
    for n in NODES:
        fa, fd, fe = factors(n)
        fa_low = factors(max(n, 7))[0] ** LOW_EXP * (fa / factors(max(n, 7))[0])
        e = e_cycle_pj * fe
        rows.append({
            "node_nm": n,
            "source": "measured layout" if n == 130 else ("DeepScaleTool" if n in DST else "DeepScaleTool to 7 nm, then TSMC claims"),
            "area_factor": round(fa, 6),
            "area_factor_low_shrink": round(fa_low, 6),
            "delay_factor": round(fd, 4),
            "energy_factor": round(fe, 4),
            "core_area_um2": round(BASE["cell_area_um2"] * fa),
            "core_area_um2_low_shrink": round(BASE["cell_area_um2"] * fa_low),
            "core_fmax_mhz_tt": round(1e3 / (period_tt * fd), 1),
            "core_fmax_mhz_worst": round(1e3 / (period_worst * fd), 1),
            "core_energy_pj_per_cycle": round(e, 2),
            "coremark_per_mj": round(COREMARK_PER_MHZ / (e * 1e-9 * 1e6), 1),
            "soc_logic_mm2": round(SOC_LOGIC_UM2 * fa / 1e6, 5),
            "soc_logic_mm2_low_shrink": round(SOC_LOGIC_UM2 * fa_low / 1e6, 5),
            "target_chip_mm2": round(TARGET_MM2 * fa, 3),
            "target_chip_mm2_low_shrink": round(TARGET_MM2 * fa_low, 3),
        })
    return {
        "meta": {
            "what": "estimate: one measured sky130 point scaled by published factors; see scripts/node_scaling.py",
            "base": BASE,
            "base_fmax_mhz_tt": round(1e3 / period_tt, 1),
            "base_fmax_mhz_worst": round(1e3 / period_worst, 1),
            "factors": "DeepScaleTool (Sarangi, Baas, ISCAS 2021, arXiv:2102.10195) to 7 nm; TSMC N5 and N3E claims below",
            "coremark_per_mhz": COREMARK_PER_MHZ,
            "soc_logic_um2": SOC_LOGIC_UM2,
            "target_chip_mm2": TARGET_MM2,
        },
        "nodes": rows,
    }


def fmt_area(um2):
    if um2 >= 1e5:
        return f"{um2 / 1e6:.2f} mm²"
    return f"{um2:,.0f} µm²".replace(",", " ")


def fmt_range(lo, hi):
    """lo, hi in µm² (hi = less shrink); one unit for both"""
    if hi >= 1e5:
        return f"{lo / 1e6:.2f}–{hi / 1e6:.2f} mm²" if lo != hi else f"{lo / 1e6:.2f} mm²"
    return (f"{lo:,.0f}–{hi:,.0f} µm²" if lo != hi else f"{lo:,.0f} µm²").replace(",", " ")


def draw_svg(res, out):
    """Squares to scale (the core, and the SoC logic) and a table per node"""
    rows = res["nodes"]
    W, H = 1000, 660
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
         'font-family="DejaVu Sans, sans-serif" font-size="12">',
         f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
         '<defs><pattern id="h" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
         '<line x1="0" y1="0" x2="0" y2="6" stroke="#b0b0b0" stroke-width="2"/></pattern></defs>',
         f'<text x="{W / 2}" y="26" text-anchor="middle" font-size="17" font-weight="bold">The Sol 2 core on other '
         'process nodes: an estimate</text>',
         f'<text x="{W / 2}" y="46" text-anchor="middle" font-size="11" fill="#555">130 nm is the measured sky130 '
         'layout (OpenLane r5); the rest are published scaling factors: DeepScaleTool to 7 nm, TSMC claims to 3 nm</text>']
    # squares to scale: side of the 130 nm core = 200 px
    side130 = 170.0
    x = 30
    y0 = 80
    o.append(f'<text x="30" y="{y0 - 10}" font-weight="bold">The core drawn to scale (standard cells only): filled = '
             'DeepScaleTool, outline = the smaller shrink of Stillmaker and Baas</text>')
    for r in rows:
        s = side130 * r["area_factor"] ** 0.5
        sl = side130 * r["area_factor_low_shrink"] ** 0.5
        w = max(sl, 8)
        o.append(f'<rect x="{x:.1f}" y="{y0 + side130 - sl:.1f}" width="{max(sl, 0.8):.1f}" height="{max(sl, 0.8):.1f}" '
                 'fill="none" stroke="#12305e" stroke-dasharray="3 2" stroke-width="1"/>')
        o.append(f'<rect x="{x:.1f}" y="{y0 + side130 - s:.1f}" width="{max(s, 0.8):.1f}" height="{max(s, 0.8):.1f}" '
                 'fill="#9dbbe3" stroke="#12305e" stroke-width="0.8"/>')
        o.append(f'<text x="{x + w / 2:.1f}" y="{y0 + side130 + 16}" text-anchor="middle" '
                 f'font-weight="bold">{r["node_nm"]} nm</text>')
        x += w + 52
    # table
    ty = 360
    cols = [("node", 30), ("core area", 100), ("Fmax tt / worst", 255), ("energy / cycle", 390),
            ("CoreMark / mJ", 495), ("SoC logic (2 harts)", 600), ("target chip, if built", 790)]
    o.append(f'<text x="30" y="{ty - 18}" font-weight="bold">Per node</text>')
    for name, cx in cols:
        o.append(f'<text x="{cx}" y="{ty}" font-weight="bold" font-size="11">{name}</text>')
    for i, r in enumerate(rows):
        yy = ty + 22 + 22 * i
        if i % 2 == 0:
            o.append(f'<rect x="24" y="{yy - 15}" width="{W - 48}" height="22" fill="#f4f6f9"/>')
        cells = [f'{r["node_nm"]} nm' + ("" if r["node_nm"] in DST else " *"),
                 fmt_range(r["core_area_um2"], r["core_area_um2_low_shrink"]),
                 f'{r["core_fmax_mhz_tt"]:.0f} / {r["core_fmax_mhz_worst"]:.0f} MHz',
                 f'{r["core_energy_pj_per_cycle"]:.0f} pJ', f'{r["coremark_per_mj"]:.0f}',
                 fmt_range(r["soc_logic_mm2"] * 1e6, r["soc_logic_mm2_low_shrink"] * 1e6),
                 fmt_range(r["target_chip_mm2"] * 1e6, r["target_chip_mm2_low_shrink"] * 1e6)]
        for (name, cx), c in zip(cols, cells, strict=True):
            hatch = name.startswith("target")
            if hatch:
                o.append(f'<rect x="{cx - 4}" y="{yy - 13}" width="180" height="18" fill="url(#h)" opacity="0.6"/>')
            o.append(f'<text x="{cx}" y="{yy}">{c}</text>')
    fy = ty + 22 + 22 * len(rows) + 10
    notes = [
        "Fmax: the critical path of the r5 layout at the typical (tt, 25 °C) and the worst (ss, 100 °C) corner, times the "
        "delay factor. Energy: OpenROAD's vectorless power at 40 MHz, per cycle.",
        "Fmax stays low on every node because the core's longest path has hundreds of gates (one unoptimized 5-stage "
        "pipeline); GHz cores have about 15-25 gates a stage.",
        "* 3 nm: from 7 nm with TSMC's N5 and N3E claims (density; speed at the same power; power at the same speed): two "
        "operating points, not one.",
        "Hatched: the target chip (2 big cores, 4 Sol, the GPU, 256 KiB L2: docs/img/chip-floorplan.svg) is mostly not "
        "built; its 145 mm² at 130 nm is an estimate.",
        "Not modelled: SRAM, I/O and analog shrink less than logic; leakage grows on small nodes; each node needs its own "
        "synthesis and timing. Orders of magnitude only.",
    ]
    for i, t in enumerate(notes):
        o.append(f'<text x="30" y="{fy + 16 * i}" font-size="10.5" fill="#444">{t}</text>')
    o.append("</svg>")
    Path(out).write_text("\n".join(o) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", default=str(REPO / "docs" / "results" / "node-scaling.json"))
    ap.add_argument("--svg", default=str(REPO / "docs" / "img" / "node-scaling.svg"))
    args = ap.parse_args()
    res = estimate()
    Path(args.json).write_text(json.dumps(res, indent=2) + "\n")
    draw_svg(res, args.svg)
    for r in res["nodes"]:
        print(f'{r["node_nm"]:>4} nm  core {fmt_area(r["core_area_um2"]):>12}  Fmax {r["core_fmax_mhz_tt"]:7.1f} / '
              f'{r["core_fmax_mhz_worst"]:7.1f} MHz  {r["core_energy_pj_per_cycle"]:7.1f} pJ/cycle  '
              f'target {r["target_chip_mm2"]:8.3f} mm²')


if __name__ == "__main__":
    main()
