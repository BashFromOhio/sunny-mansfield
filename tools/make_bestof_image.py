"""The picture for Best of Mansfield Facebook posts: assets/social/best-of-mansfield.jpg (1080x1350, made once).
Usage: python3 tools/make_bestof_image.py"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent.parent
W, H = 1080, 1350
CREAM, BROWN, ORANGE, GOLD = (251, 246, 236), (46, 26, 16), (232, 115, 42), (246, 190, 60)


def font(name, size):
    return ImageFont.truetype(str(HERE / "brand" / "fonts" / f"{name}.ttf"), size)


img = Image.new("RGB", (W, H), ORANGE)
d = ImageDraw.Draw(img)
cx, cy = W / 2, 980
for k in range(20):
    a = math.pi * (k / 19)
    d.line([(cx, cy), (cx - math.cos(a) * 1600, cy - math.sin(a) * 1600)], fill=(242, 136, 58), width=34)
d.ellipse([cx - 240, cy - 240, cx + 240, cy + 240], fill=GOLD)
d.rectangle([0, cy, W, H], fill=CREAM)
d.text((W / 2, 250), "Best of", font=font("Yellowtail", 190), fill=CREAM, anchor="mm")
d.text((W / 2, 440), "MANSFIELD", font=font("Caslon-700", 150), fill=BROWN, anchor="mm")
d.text((W / 2, 590), "VOTED BY NEIGHBORS", font=font("Josefin-700", 52), fill=CREAM, anchor="mm")
d.text((W / 2, 1090), "Nominate & vote every day", font=font("Josefin-700", 54), fill=BROWN, anchor="mm")
d.text((W / 2, 1185), "SUNNYMANSFIELD.COM/BEST-OF", font=font("Caslon-700", 54), fill=ORANGE, anchor="mm")
out = HERE / "assets" / "social" / "best-of-mansfield.jpg"
img.save(out, quality=88)
print(f"Wrote {out}")
