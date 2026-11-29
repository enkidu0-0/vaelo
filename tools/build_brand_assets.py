"""Build the final brand assets from design/assets/logo-final-sheet.webp (cloud glyph, white glyph, wordmark).
Run: .venv/bin/python tools/build_brand_assets.py   -> writes PNGs + AppIcon.icns into design/assets/
Edges are smoothed (upscale -> blur -> soft threshold) so the 600 px source gives crisp 2048 px output."""
import math
import os
import subprocess
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent / "design" / "assets"
sheet = Image.open(ROOT / "logo-final-sheet.webp").convert("RGB")
PANELS = {"glyph": (0, 667), "white": (667, 1333), "word": (1333, 2000)}


def mask_from(panel_box, invert: bool, target_w: int, pad_src=6) -> Image.Image:
    """Crop the foreground, return a smooth 'L' alpha mask of width target_w (height keeps the aspect)."""
    p = sheet.crop((panel_box[0], 0, panel_box[1], sheet.size[1])).convert("L")
    if invert:
        p = p.point(lambda v: 255 - v)
    fg = p.point(lambda v: 255 if v < 128 else 0)       # foreground = dark here
    bb = fg.getbbox()
    bb = (bb[0] - pad_src, bb[1] - pad_src, bb[2] + pad_src, bb[3] + pad_src)
    dark = p.crop(bb).point(lambda v: 255 - v)           # foreground bright
    scale = target_w / dark.size[0]
    big = dark.resize((target_w, round(dark.size[1] * scale)), Image.LANCZOS)
    big = big.filter(ImageFilter.GaussianBlur(radius=max(1.5, scale * 0.9)))
    lo, hi = 100, 156                                    # soft threshold = anti-aliased crisp edge
    return big.point(lambda v: 0 if v <= lo else 255 if v >= hi else int((v - lo) * 255 / (hi - lo)))


def tight(mask: Image.Image) -> Image.Image:
    return mask.crop(mask.getbbox())


def colored(mask: Image.Image, rgb) -> Image.Image:
    out = Image.new("RGBA", mask.size, rgb + (0,))
    out.putalpha(mask)
    return out


def on_square(img: Image.Image, size: int, fill_ratio: float) -> Image.Image:
    img = img.copy()
    k = size * fill_ratio / max(img.size)
    img = img.resize((round(img.size[0] * k), round(img.size[1] * k)), Image.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas.alpha_composite(img, ((size - img.size[0]) // 2, (size - img.size[1]) // 2))
    return canvas


glyph_mask = tight(mask_from(PANELS["glyph"], invert=False, target_w=1800))
word_mask = tight(mask_from(PANELS["word"], invert=False, target_w=2000))

on_square(colored(glyph_mask, (0, 0, 0)), 2048, 0.84).save(ROOT / "logo-glyph-hires.png")
on_square(colored(glyph_mask, (255, 255, 255)), 2048, 0.84).save(ROOT / "logo-glyph-white.png")
colored(word_mask, (0, 0, 0)).save(ROOT / "wordmark-hires.png")
colored(word_mask, (255, 255, 255)).save(ROOT / "wordmark-white.png")


# ---------- macOS app icon: 824 squircle inside a 1024 canvas, soft shadow (Apple icon grid) ----------
def squircle_mask(size: int, n: float = 5.0, ss: int = 4) -> Image.Image:
    S = size * ss
    pts = []
    for i in range(720):
        t = 2 * math.pi * i / 720
        c, s = math.cos(t), math.sin(t)
        x = math.copysign(abs(c) ** (2 / n), c)
        y = math.copysign(abs(s) ** (2 / n), s)
        pts.append((S / 2 + x * S / 2, S / 2 + y * S / 2))
    m = Image.new("L", (S, S), 0)
    ImageDraw.Draw(m).polygon(pts, fill=255)
    return m.resize((size, size), Image.LANCZOS)


def make_icon(dark: bool) -> Image.Image:
    tile_size = 824
    mask = squircle_mask(tile_size)
    top, bottom = ((44, 44, 48), (9, 9, 10)) if dark else ((255, 255, 255), (238, 238, 242))
    grad = Image.new("RGB", (1, tile_size))
    for y in range(tile_size):
        t = y / (tile_size - 1)
        grad.putpixel((0, y), tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    tile = grad.resize((tile_size, tile_size)).convert("RGBA")
    tile.putalpha(mask)
    g = colored(glyph_mask, (255, 255, 255) if dark else (0, 0, 0))
    k = tile_size * 0.56 / g.size[0]
    g = g.resize((round(g.size[0] * k), round(g.size[1] * k)), Image.LANCZOS)
    tile.alpha_composite(g, ((tile_size - g.size[0]) // 2, (tile_size - g.size[1]) // 2 + 6))
    if not dark:                                           # hairline edge so a white tile is visible on white
        edge = ImageChops.subtract(mask, mask.filter(ImageFilter.MinFilter(3)))
        tile.alpha_composite(colored(edge, (0, 0, 0)).point(lambda v: v) if False else Image.merge(
            "RGBA", (Image.new("L", mask.size, 0),) * 3 + (edge.point(lambda v: v // 6),)))
    canvas = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    shadow.paste((0, 0, 0, 80), (100, 112), squircle_mask(tile_size))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(16)))
    canvas.alpha_composite(tile, (100, 100))
    return canvas


icon_dark, icon_light = make_icon(True), make_icon(False)
icon_dark.save(ROOT / "app-icon-1024.png")
icon_light.save(ROOT / "app-icon-light-1024.png")

iconset = ROOT / "AppIcon.iconset"
iconset.mkdir(exist_ok=True)
for base in (16, 32, 128, 256, 512):
    for scale in (1, 2):
        px = base * scale
        name = f"icon_{base}x{base}{'@2x' if scale == 2 else ''}.png"
        icon_dark.resize((px, px), Image.LANCZOS).save(iconset / name)
subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(ROOT / "AppIcon.icns")], check=True)

# ---------- menu-bar template glyph (black + transparency; macOS tints it) ----------
def menubar(scale: int) -> Image.Image:
    W, H = 22 * scale, 16 * scale                           # ~18 pt tall bar: glyph sits inside 22x16 pt
    g = colored(glyph_mask, (0, 0, 0))
    k = min((W - 2 * scale) / g.size[0], (H - 1 * scale) / g.size[1])
    g = g.resize((max(1, round(g.size[0] * k)), max(1, round(g.size[1] * k))), Image.LANCZOS)
    c = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    c.alpha_composite(g, ((W - g.size[0]) // 2, (H - g.size[1]) // 2))
    return c


menubar(1).save(ROOT / "menubarTemplate.png")
menubar(2).save(ROOT / "menubarTemplate@2x.png")
menubar(3).save(ROOT / "menubarTemplate@3x.png")
print("built:", sorted(p.name for p in ROOT.iterdir() if p.suffix in (".png", ".icns")))
