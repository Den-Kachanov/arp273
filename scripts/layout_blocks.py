# SPDX-License-Identifier: CERN-OHL-S-2.0
# SPDX-FileCopyrightText: 2026 Denys Kachanov
"""
Outline the modules of a placed core on a picture of its metal layers.

The hierarchy is kept in the instance names when the macro is synthesised with SYNTH_HIERARCHY_MODE=keep
(u_alu/..., u_regfile/...). For each tile of the die the module with most cell area wins, and the
tiles of one module are filled and outlined. A tile of mixed cells is therefore assigned to one module:
this shows where the modules sit, not an exact border.

usage: layout_blocks.py core.def metal.png out.png [--um-w W --um-h H]
"""
import argparse
import re
from collections import defaultdict

from PIL import Image, ImageDraw, ImageEnhance, ImageFont

COLORS = ["#4f8fd0", "#e07b39", "#59b36a", "#d05a5a", "#b070d0", "#d9c24a", "#5fc4c4", "#d98ab5",
          "#9a7a5a", "#a0a0a0", "#7fb0ff", "#c0d060"]


def parse_def(path):
    text = open(path, encoding="utf-8").read()
    units = int(re.search(r"UNITS DISTANCE MICRONS (\d+)", text).group(1))
    sec = text[text.index("COMPONENTS"):text.index("END COMPONENTS")]
    comps = []
    for m in re.finditer(r"-\s+(\S+)\s+(\S+)\s+(?:\+ SOURCE \w+\s+)?\+\s+(?:PLACED|FIXED)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)", sec):
        comps.append((m.group(1).replace("\\", ""), m.group(2), int(m.group(3)) / units, int(m.group(4)) / units))
    return comps


def group_of(name, ctype, top):
    if ctype.split("__")[-1].startswith(("tap", "fill", "decap", "diode", "conb", "phy")) or name.startswith(("PHY_", "TAP_", "FILLER")):
        return None
    m = re.match(rf"{top}[./](u_[a-z0-9_]+)[./]", name)
    return m.group(1)[2:] if m else "top logic"


def write_svg(path, owner, col, cent, total, a, sx, sy):
    """module regions as one path per module (tiles in um), outlined, with the share of cells in the label"""
    n_all = sum(total.values())
    t = a.tile
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-20 -20 {a.um_w + 40:.0f} {a.um_h + 40:.0f}" width="1400">',
           "<title>Modules of the placed core (sky130): the module with most cells in each tile</title>",
           f'<rect x="-20" y="-20" width="{a.um_w + 40:.0f}" height="{a.um_h + 40:.0f}" fill="#14181d"/>']
    if a.wires:
        out.append(open(a.wires, encoding="utf-8").read())
    for g in total:
        tiles = [k for k, v in owner.items() if v == g]
        fill = "".join(f"M{tx * t:.0f} {a.um_h - (ty + 1) * t:.0f}h{t:.0f}v{t:.0f}h{-t:.0f}z" for tx, ty in tiles)
        edge = []
        for tx, ty in tiles:
            x0, x1, y0, y1 = tx * t, (tx + 1) * t, a.um_h - (ty + 1) * t, a.um_h - ty * t
            for dx, dy, seg in ((1, 0, (x1, y0, x1, y1)), (-1, 0, (x0, y0, x0, y1)),
                                (0, 1, (x0, y0, x1, y0)), (0, -1, (x0, y1, x1, y1))):
                if owner.get((tx + dx, ty + dy)) != g:
                    edge.append(f"M{seg[0]:.0f} {seg[1]:.0f}L{seg[2]:.0f} {seg[3]:.0f}")
        out.append(f'<g id="{g}"><path d="{fill}" fill="{col[g]}" fill-opacity="{0.2 if a.wires else 0.55}"/>'
                   f'<path d="{"".join(edge)}" stroke="{col[g]}" stroke-width="2.2" fill="none"/></g>')
    for g, (cx, cy, n) in cent.items():
        # cent is in picture pixels; convert back to um with the scale of the picture
        x = min(max(cx / n / sx, 95), a.um_w - 95)
        out.append(f'<text x="{x:.0f}" y="{cy / n / sy:.0f}" fill="#fff" stroke="#000" stroke-width="3" paint-order="stroke" '
                   f'font-family="sans-serif" font-weight="bold" font-size="15" text-anchor="middle">{g} {100 * total[g] / n_all:.0f}%</text>')
    out.append("</svg>")
    open(path, "w", encoding="utf-8").write("\n".join(out))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("def_file")
    ap.add_argument("metal")
    ap.add_argument("out")
    ap.add_argument("--um-w", type=float, default=810.0)
    ap.add_argument("--um-h", type=float, default=820.0)
    ap.add_argument("--tile", type=float, default=18.0)
    ap.add_argument("--top", default="u_core")
    ap.add_argument("--svg", help="also write a vector picture of the module regions")
    ap.add_argument("--wires", help="metal fragment from layout_svg.py (-rd frag=...): drawn under the regions in the SVG")
    a = ap.parse_args()

    comps = parse_def(a.def_file)
    area = defaultdict(lambda: defaultdict(float))
    total = defaultdict(int)
    for name, ctype, x, y in comps:
        g = group_of(name, ctype, a.top)
        if g is None:
            continue
        area[(int(x // a.tile), int(y // a.tile))][g] += 1.0
        total[g] += 1
    order = [g for g, _ in sorted(total.items(), key=lambda kv: -kv[1])]
    col = {g: COLORS[i % len(COLORS)] for i, g in enumerate(order)}

    img = ImageEnhance.Brightness(Image.open(a.metal).convert("RGB")).enhance(0.28).convert("RGBA")
    sx, sy = img.width / a.um_w, img.height / a.um_h
    over = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(over)
    owner = {t: max(v.items(), key=lambda kv: kv[1])[0] for t, v in area.items()}
    for _ in range(2):                                        # smooth: a tile takes the majority of its 3x3 neighbourhood
        new = {}
        for tx, ty in owner:
            votes = defaultdict(int)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    o = owner.get((tx + dx, ty + dy))
                    if o:
                        votes[o] += 2 if (dx, dy) == (0, 0) else 1
            new[(tx, ty)] = max(votes.items(), key=lambda kv: kv[1])[0]
        owner = new
    cent = defaultdict(lambda: [0.0, 0.0, 0])
    for (tx, ty), g in owner.items():
        x0, x1 = tx * a.tile * sx, (tx + 1) * a.tile * sx
        y1, y0 = img.height - ty * a.tile * sy, img.height - (ty + 1) * a.tile * sy
        r = int(col[g][1:3], 16), int(col[g][3:5], 16), int(col[g][5:7], 16)
        d.rectangle([x0, y0, x1, y1], fill=r + (150,))
        c = cent[g]
        c[0] += (x0 + x1) / 2
        c[1] += (y0 + y1) / 2
        c[2] += 1
    for (tx, ty), g in owner.items():                         # outline: edges towards another module
        x0, x1 = tx * a.tile * sx, (tx + 1) * a.tile * sx
        y1, y0 = img.height - ty * a.tile * sy, img.height - (ty + 1) * a.tile * sy
        for dx, dy, seg in ((1, 0, (x1, y0, x1, y1)), (-1, 0, (x0, y0, x0, y1)),
                            (0, 1, (x0, y0, x1, y0)), (0, -1, (x0, y1, x1, y1))):
            if owner.get((tx + dx, ty + dy)) != g:
                d.line(seg, fill=col[g], width=6)
    img = Image.alpha_composite(img, over)
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 30)
    except OSError:
        font = ImageFont.load_default()
    n_all = sum(total.values())
    for g, (cx, cy, n) in cent.items():
        label = f"{g}  {100 * total[g] / n_all:.0f}%"
        x = min(max(cx / n, 190), img.width - 190)
        d.text((x, cy / n), label, fill="white", font=font, anchor="mm", stroke_width=4, stroke_fill="black")
    img.convert("RGB").save(a.out)
    if a.svg:
        write_svg(a.svg, owner, col, cent, total, a, sx, sy)
    print("modules:", {g: total[g] for g in order})


if __name__ == "__main__":
    main()
