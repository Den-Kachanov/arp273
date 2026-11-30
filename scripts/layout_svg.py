# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
Vector picture (SVG) of the routing in a placed and routed GDS: the metal shapes of the top cell
(met2..met5) and the outlines of hardened macros. Run inside KLayout:

    klayout -b -r scripts/layout_svg.py -rd gds=soc_flat.gds -rd out=soc_layout.svg -rd top=soc_flat

The inside of a macro is not drawn: it is a separate layout (and its metal is thousands of times denser).
"""
import pya

GDS = gds  # noqa: F821  (passed with -rd)
OUT = out  # noqa: F821
TOP = top  # noqa: F821

FRAG = globals().get("frag")      # -rd frag=file.svg: write only the metal as a <g> (for layout_blocks.py)
FLAT = FRAG is not None
LAYERS = ([("met1", 68, "#4f8fd0", 0.55)] if FLAT else []) + [("met2", 69, "#59b36a", 0.85), ("met3", 70, "#e0b040", 0.85),
          ("met4", 71, "#d05a5a", 0.80), ("met5", 72, "#b070d0", 0.75)]

ly = pya.Layout()
ly.read(GDS)
cell = ly.cell(TOP) if TOP != "-" else ly.top_cell()
bb = cell.dbbox()
W, H = bb.width(), bb.height()


def path(shapes):
    """one compact sub-path per rectangle; a non-rectangular shape falls back to its bounding box"""
    parts = []
    for sh in (shapes.each() if hasattr(shapes, "each") else shapes):
        r = sh.bbox() if hasattr(sh, "bbox") else sh
        x, y, w, h = r.left / 1000.0, H - r.top / 1000.0, r.width() / 1000.0, r.height() / 1000.0
        parts.append(f"M{x:.2f} {y:.2f}h{w:.2f}v{h:.2f}h{-w:.2f}z")
    return "".join(parts)


if FLAT:                                    # the whole hierarchy flattened: every metal shape of the macro
    out = ['<g id="metal">']
    for name, ln, color, opacity in LAYERS:
        region = pya.Region(cell.begin_shapes_rec(ly.layer(ln, 20)))
        d = path(r.bbox() for r in region.each())
        out.append(f'<path id="{name}" d="{d}" fill="{color}" fill-opacity="{opacity}" stroke="{color}" '
                   f'stroke-opacity="{opacity}" stroke-width="0.5"/>')
        print(name, region.count(), "shapes")
    out.append("</g>")
    open(FRAG, "w", encoding="utf-8").write("\n".join(out))
    print("written", FRAG, "die", W, H)
    raise SystemExit(0)


svg = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-40 -60 {W + 80:.0f} {H + 120:.0f}" width="2000">',
       f'<title>Routing of {TOP} (sky130): metal shapes of the top cell, macros as outlines</title>',
       f'<rect x="-40" y="-60" width="{W + 80:.0f}" height="{H + 120:.0f}" fill="#14181d"/>',
       f'<rect x="0" y="0" width="{W:.0f}" height="{H:.0f}" fill="none" stroke="#c9a227" stroke-width="3"/>']
for inst in cell.each_inst():
    b = inst.dbbox()
    if b.width() < 100 or b.height() < 100:        # only hardened macros, not standard cells
        continue
    svg.append(f'<rect x="{b.left:.1f}" y="{H - b.top:.1f}" width="{b.width():.1f}" height="{b.height():.1f}" '
               f'fill="#2a3a4d" stroke="#4f8fd0" stroke-width="3"/>')
    svg.append(f'<text x="{(b.left + b.right) / 2:.0f}" y="{H - (b.top + b.bottom) / 2:.0f}" fill="#9fc3ea" '
               f'font-family="sans-serif" font-size="34" text-anchor="middle">{inst.cell.name}</text>')
for name, ln, color, opacity in LAYERS:
    shapes = cell.shapes(ly.layer(ln, 20))
    svg.append(f'<path id="{name}" d="{path(shapes)}" fill="{color}" fill-opacity="{opacity}" stroke="{color}" stroke-opacity="{opacity}" stroke-width="1.1"/>')
    print(name, shapes.size(), "shapes")
svg.append('</svg>')
open(OUT, "w", encoding="utf-8").write("\n".join(svg))
print("written", OUT)
