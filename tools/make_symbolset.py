"""Turn design/assets/vaelo-glyph-single-colour.svg into an Xcode asset catalog with ONE custom SF Symbol.

    python3 tools/make_symbolset.py

Writes design/symbol/Vaelo.xcassets/vaelo.symbolset/{Contents.json,vaelo.svg}. The catalog is compiled into Assets.car by
Apple's `actool` (Xcode only) - see .github/workflows/symbol.yml, which does it on a free GitHub Mac, so nobody needs Xcode.
Only the Regular weight is written (sizes S, M, L); macOS handles other weights.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "design" / "assets" / "vaelo-glyph-single-colour.svg"
OUT = ROOT / "design" / "symbol" / "Vaelo.xcassets" / "vaelo.symbolset"
NAME = "vaelo"
# SF Symbols template: Regular column x=1559; rows S/M/L sit on baselines 696/1126/1556. actool refuses a symbol that lacks
# the Medium glyph ("must have a glyph for Regular weight Medium size"), so all three sizes are written.
SIZES = {"S": (696.0, 80.0), "M": (1126.0, 90.0), "L": (1556.0, 100.0)}   # name -> (baseline y, glyph height)
CAP_ABOVE_BASELINE = 70.459
CENTRE_X = 1559.0


def main() -> None:
    d = re.search(r' d="([^"]+)"', SRC.read_text()).group(1)
    nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", d)]
    xs, ys = nums[0::2], nums[1::2]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    groups, guides = "", ""
    for size, (baseline, height) in SIZES.items():
        k = height / (y1 - y0)
        width = (x1 - x0) * k

        def fix(m, k=k, width=width, baseline=baseline, height=height):     # one "X,Y" pair -> template coordinates
            x, y = float(m.group(1)), float(m.group(2))
            return f"{CENTRE_X - width / 2 + (x - x0) * k:.2f},{baseline - height + (y - y0) * k:.2f}"
        d2 = re.sub(r"(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)", fix, d)
        left, right = CENTRE_X - width / 2 - 4, CENTRE_X + width / 2 + 4
        line = '<line id="{}" style="fill:none;stroke:#27AAE1;opacity:1;stroke-width:0.5;" x1="{}" x2="{}" y1="{}" y2="{}"/>\n'
        guides += line.format(f"Baseline-{size}", 263, 3036, baseline, baseline)
        guides += line.format(f"Capline-{size}", 263, 3036, baseline - CAP_ABOVE_BASELINE, baseline - CAP_ABOVE_BASELINE)
        guides += line.format(f"left-margin-Regular-{size}", f"{left:.2f}", f"{left:.2f}", baseline - 120, baseline + 20)
        guides += line.format(f"right-margin-Regular-{size}", f"{right:.2f}", f"{right:.2f}", baseline - 120, baseline + 20)
        groups += f'''  <g id="Regular-{size}" transform="matrix(1 0 0 1 0 0)">
   <path fill-rule="evenodd" d="{d2}"/>
  </g>
'''

    svg = f"""<?xml version="1.0" encoding="UTF-8"?>
<svg version="1.1" xmlns="http://www.w3.org/2000/svg" width="3300" height="2200">
 <g id="Notes"><rect height="2200" width="3300" fill="none"/></g>
 <g id="Guides">
  <g id="H-reference" transform="matrix(1 0 0 1 339 696)"><path d="M0 0" fill="none"/></g>
{guides} </g>
 <g id="Symbols">
{groups} </g>
</svg>
"""
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{NAME}.svg").write_text(svg)
    (OUT / "Contents.json").write_text(json.dumps(
        {"info": {"author": "xcode", "version": 1}, "symbols": [{"filename": f"{NAME}.svg", "idiom": "universal"}]}, indent=2))
    (OUT.parent / "Contents.json").write_text(json.dumps({"info": {"author": "xcode", "version": 1}}, indent=2))
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
