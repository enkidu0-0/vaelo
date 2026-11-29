"""Draw the small badges Finder puts on files in the native drive.
    python3 tools/make_badge.py   ->  design/assets/badge-uploading-1024.png  (blue disc, white up-arrow: still uploading)
                                      design/assets/badge-failed-1024.png     (red disc, white "!": couldn't upload)
spike/fileprovider/build.sh turns it into an .icns inside the extension."""
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024 * 2
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
m = S * 0.06
d.ellipse([m, m, S - m, S - m], fill=(0, 122, 255, 255))                      # Apple system blue disc
c, w = S / 2, S * 0.30
d.polygon([(c, S * 0.20), (c + w, S * 0.50), (c + w * 0.38, S * 0.50), (c + w * 0.38, S * 0.78),
           (c - w * 0.38, S * 0.78), (c - w * 0.38, S * 0.50), (c - w, S * 0.50)], fill=(255, 255, 255, 255))
out = Path(__file__).resolve().parent.parent / "design" / "assets" / "badge-uploading-1024.png"
img.resize((1024, 1024), Image.LANCZOS).save(out)
print("wrote", out)

# couldn't upload: Apple system red disc with a white "!" (rounded bar + dot), same size and margin as the blue one
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.ellipse([m, m, S - m, S - m], fill=(255, 59, 48, 255))
bw = S * 0.13
d.rounded_rectangle([c - bw / 2, S * 0.18, c + bw / 2, S * 0.56], radius=bw / 2, fill=(255, 255, 255, 255))
d.ellipse([c - bw * 0.62, S * 0.635, c + bw * 0.62, S * 0.635 + bw * 1.24], fill=(255, 255, 255, 255))
out = out.with_name("badge-failed-1024.png")
img.resize((1024, 1024), Image.LANCZOS).save(out)
print("wrote", out)
