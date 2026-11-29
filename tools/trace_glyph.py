"""Trace our logo glyph (white-on-transparent PNG) into ONE single-colour vector outline (SVG path, even-odd), the shape a
sidebar/menu-bar symbol needs. Pure Python (no numpy): marching squares + Douglas-Peucker. Usage: trace_glyph.py [out_dir]"""
import sys
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "design" / "assets"
SIZE = 640                                                                 # trace resolution (square, glyph centred with margin)
src = Image.open(ROOT / "design/assets/logo-glyph-white.png").convert("RGBA").split()[-1]      # alpha = the shape
bb = src.getbbox(); src = src.crop(bb)
scale = (SIZE * 0.8) / max(src.size)
w, h = max(1, round(src.width * scale)), max(1, round(src.height * scale))
src = src.resize((w, h), Image.LANCZOS)
canvas = Image.new("L", (SIZE, SIZE), 0); ox, oy = (SIZE - w) // 2, (SIZE - h) // 2; canvas.paste(src, (ox, oy))
px = canvas.load()
inside = lambda x, y: 0 <= x < SIZE and 0 <= y < SIZE and px[x, y] >= 128

# marching squares on cell corners -> directed edges, then chain them into closed loops
edges = {}                                                                  # start point -> end point (half-cell units)
def add(a, b): edges.setdefault(a, []).append(b)
for y in range(-1, SIZE):
    for x in range(-1, SIZE):
        tl, tr, br, bl = inside(x, y), inside(x + 1, y), inside(x + 1, y + 1), inside(x, y + 1)
        c = tl | tr << 1 | br << 2 | bl << 3
        X, Y = 2 * x + 1, 2 * y + 1                                         # cell centre in half units; corners at +-1
        T, R, B, L = (X + 1, Y), (X + 2, Y + 1), (X + 1, Y + 2), (X, Y + 1)  # edge midpoints
        for a, b in {1: [(L, T)], 2: [(T, R)], 3: [(L, R)], 4: [(R, B)], 5: [(L, T), (R, B)], 6: [(T, B)], 7: [(L, B)],
                     8: [(B, L)], 9: [(B, T)], 10: [(T, R), (B, L)], 11: [(B, R)], 12: [(R, L)], 13: [(R, T)], 14: [(T, L)]}.get(c, []):
            add(a, b)
loops = []
while edges:
    start = next(iter(edges)); cur = start; pts = [start]
    while True:
        nxt = edges[cur].pop()
        if not edges[cur]: del edges[cur]
        if nxt == start: break
        pts.append(nxt); cur = nxt
        if cur not in edges: break
    if len(pts) > 20: loops.append(pts)

def rdp(pts, eps):
    if len(pts) < 3: return pts
    (x1, y1), (x2, y2) = pts[0], pts[-1]; dx, dy = x2 - x1, y2 - y1; n = (dx * dx + dy * dy) ** 0.5 or 1e-9
    d, k = max(((abs(dy * (x - x1) - dx * (y - y1)) / n), i) for i, (x, y) in enumerate(pts[1:-1], 1))
    if d <= eps: return [pts[0], pts[-1]]
    return rdp(pts[:k + 1], eps)[:-1] + rdp(pts[k:], eps)
simplified = []
for p in loops:
    p = [(x / 2, y / 2) for x, y in p]
    half = len(p) // 2
    s = rdp(p[:half + 1], 0.6)[:-1] + rdp(p[half:] + [p[0]], 0.6)[:-1]
    simplified.append(s)
d = " ".join("M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in loop) + " Z" for loop in simplified)
svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {SIZE} {SIZE}" width="{SIZE}" height="{SIZE}">'
       f'<path fill-rule="evenodd" fill="#000" d="{d}"/></svg>')
(out / "vaelo-glyph-single-colour.svg").write_text(svg)
prev = Image.new("RGB", (SIZE * 2, SIZE), (30, 30, 32))
for off, col in ((0, (200, 200, 205)), (SIZE, (60, 60, 64))):                # grey on dark, dark on grey: how a sidebar shows it
    prev.paste(Image.new("RGB", (SIZE, SIZE), (30, 30, 32) if off == 0 else (235, 235, 238)), (off, 0))
    mask = Image.new("L", (SIZE, SIZE), 0); md = ImageDraw.Draw(mask)
    areas = sorted(simplified, key=lambda l: -abs(sum(l[i][0] * l[(i + 1) % len(l)][1] - l[(i + 1) % len(l)][0] * l[i][1] for i in range(len(l)))))
    for k, loop in enumerate(areas): md.polygon(loop, fill=255 if k == 0 else 0)
    prev.paste(Image.new("RGB", (SIZE, SIZE), col if off == 0 else (110, 110, 118)), (off, 0), mask)
prev.save(out / "vaelo-glyph-preview.png")
print(f"{len(simplified)} outlines, {sum(len(l) for l in simplified)} points; wrote {out/'vaelo-glyph-single-colour.svg'}")
