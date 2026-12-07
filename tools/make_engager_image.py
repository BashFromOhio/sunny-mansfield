"""Makes assets/social/top-engagers.jpg, the picture on the weekly top engagers thank-you post.

The post itself is made and sent every Sunday by tools/fb_weekly_thanks.py (GitHub workflow "Facebook weekly thank-you"). Run once:
python3 tools/make_engager_image.py
"""
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
from PIL import Image, ImageDraw  # noqa: E402
from posts import BROWN, CREAM, ORANGE, H, W, font, spaced  # noqa: E402


def sparkle(d, cx, cy, r, fill):
    k = r * 0.22
    d.polygon([(cx, cy - r), (cx + k, cy - k), (cx + r, cy), (cx + k, cy + k),
               (cx, cy + r), (cx - k, cy + k), (cx - r, cy), (cx - k, cy - k)], fill=fill)


def make():
    im = Image.new("RGB", (W, H), ORANGE)
    d = ImageDraw.Draw(im)
    # Sun rays burst from behind the headline.
    cx, cy = W / 2, 620
    for i in range(24):
        a0, a1 = math.radians(i * 15), math.radians(i * 15 + 6)
        far = 1400
        d.polygon([(cx, cy), (cx + far * math.cos(a0), cy + far * math.sin(a0)),
                   (cx + far * math.cos(a1), cy + far * math.sin(a1))], fill=(226, 108, 56))
    d.rectangle((44, 44, W - 45, H - 45), outline=BROWN, width=6)

    def drop(xy, text, f, off, **kw):
        d.text((xy[0] + off, xy[1] + off), text, font=f, fill=BROWN, **kw)
        d.text(xy, text, font=f, fill=CREAM, **kw)

    # Cream medallion
    r = 330
    d.ellipse((cx - r - 8, cy - r - 8 + 8, cx + r + 8, cy + r + 8 + 8), fill=BROWN)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=CREAM, outline=BROWN, width=6)
    d.ellipse((cx - r + 22, cy - r + 22, cx + r - 22, cy + r - 22), outline=ORANGE, width=3)
    d.text((cx, cy - 170), "Thank you", font=font("Yellowtail", 120), fill=ORANGE, anchor="mm")
    spaced(d, (cx, cy - 80), "for being a", font("Josefin-700", 34), BROWN, track=0.24, anchor="m")
    for i, line in enumerate(("Top", "Engager")):
        d.text((cx, cy - 20 + i * 112), line, font=font("Caslon-700", 104), fill=BROWN, anchor="ma")
    spaced(d, (cx, cy + 232), "this week", font("Josefin-700", 34), ORANGE, track=0.24, anchor="m")

    for x, y, s in ((150, 220, 34), (930, 260, 26), (190, 1000, 24), (900, 1010, 36), (120, 640, 18), (965, 640, 20)):
        sparkle(d, x + 3, y + 3, s, BROWN)
        sparkle(d, x, y, s, CREAM)

    drop((W / 2, 150), "Sunny Mansfield", font("Yellowtail", 84), 4, anchor="mm")
    d.line((140, 1120, W - 140, 1120), fill=BROWN, width=5)
    spaced(d, (W / 2, 1160), "sunnymansfield.com", font("Josefin-700", 46), BROWN, track=0.16, anchor="m")
    spaced(d, (W / 2, 1238), "Good news for all seasons", font("Josefin-700", 17), CREAM, anchor="m")
    out = HERE / "assets" / "social" / "top-engagers.jpg"
    im.save(out, quality=88, optimize=True)
    return out


if __name__ == "__main__":
    print(make())
