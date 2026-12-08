"""The picture for weekly poll Facebook posts: assets/social/weekly-poll.jpg (1080x1350, made once).
Usage: python3 tools/make_poll_image.py"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent.parent
W, H = 1080, 1350
CREAM, BROWN, ORANGE, SAND = (251, 246, 236), (46, 26, 16), (217, 83, 30), (243, 230, 207)


def font(name, size):
    return ImageFont.truetype(str(HERE / "brand" / "fonts" / f"{name}.ttf"), size)


img = Image.new("RGB", (W, H), CREAM)
d = ImageDraw.Draw(img)
for x in range(-H, W, 56):  # candy-stripe trim, top and bottom
    d.polygon([(x, 0), (x + 28, 0), (x + 28 + 40, 40), (x + 40, 40)], fill=ORANGE)
    d.polygon([(x, H - 40), (x + 28, H - 40), (x + 28 + 40, H), (x + 40, H)], fill=ORANGE)
d.text((W / 2, 200), "Have your say", font=font("Yellowtail", 120), fill=ORANGE, anchor="mm")
d.text((W / 2, 360), "WEEKLY POLL", font=font("Caslon-700", 118), fill=BROWN, anchor="mm")
d.line([(140, 460), (W - 140, 460)], fill=BROWN, width=4)
bars = [(0.78, "A"), (0.52, "B"), (0.31, "C"), (0.18, "D")]
for i, (w, _) in enumerate(bars):
    y = 540 + i * 120
    d.rectangle([160, y, W - 160, y + 84], fill=SAND, outline=BROWN, width=3)
    d.rectangle([160, y, 160 + int((W - 320) * w), y + 84], fill=ORANGE if i == 0 else (234, 160, 120))
d.text((W / 2, 1090), "One quick question every Monday", font=font("Josefin-700", 50), fill=BROWN, anchor="mm")
d.text((W / 2, 1190), "SUNNYMANSFIELD.COM/POLL", font=font("Caslon-700", 52), fill=ORANGE, anchor="mm")
out = HERE / "assets" / "social" / "weekly-poll.jpg"
img.save(out, quality=88)
print(f"Wrote {out}")
