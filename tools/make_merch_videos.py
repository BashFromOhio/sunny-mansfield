"""Mansfield Supply Co. product videos: one vertical video (1080x1920, about 15 seconds) per product in merch.json
"videos", made from the real product photos. tools/fb_merch_video.py posts one of them to Facebook each day.

  python3 tools/make_merch_videos.py           # (re)make every video that is missing or older than its inputs
  python3 tools/make_merch_videos.py --all     # remake all of them

Writes assets/merch/videos/<slug>.mp4 and <slug>.jpg (cover). Needs ffmpeg. The videos are committed, so the
site build doesn't have to make them.
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

HERE = Path(__file__).resolve().parent.parent
FONTS = HERE / "brand" / "fonts"
OUT = HERE / "assets" / "merch" / "videos"
W, H, FPS = 1080, 1920, 30
NAVY, CREAM, GOLD, RED = (11, 45, 87), (244, 234, 213), (232, 179, 42), (146, 25, 43)
SHOP = "shop.sunnymansfield.com"


def font(name, size):
    return ImageFont.truetype(str(FONTS / name), size)


def centered(d, y, text, f, fill):
    w = d.textlength(text, font=f)
    d.text(((W - w) / 2, y), text, font=f, fill=fill)


def wrap(d, text, f, width):
    lines, line = [], ""
    for word in text.split():
        test = (line + " " + word).strip()
        if d.textlength(test, font=f) <= width or not line:
            line = test
        else:
            lines.append(line)
            line = word
    return lines + ([line] if line else [])


def logo(width):
    im = Image.open(HERE / "assets" / "merch" / "supply-co-logo-pennant.png").convert("RGBA")
    return im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)


def card_open(path):
    """Opening card: cream, the Supply Co. logo and the collab line."""
    im = Image.new("RGB", (W, H), CREAM)
    lg = logo(860)
    im.paste(lg, ((W - lg.width) // 2, 640), lg)
    d = ImageDraw.Draw(im)
    centered(d, 640 + lg.height + 50, "× SUNNY MANSFIELD", font("Josefin-700.ttf", 46), RED)
    im.save(path, quality=92)


def card_photo(path, photo, name, price):
    """A product photo filling the frame (with room to zoom), and a navy band with the name and price."""
    src = Image.open(HERE / photo.lstrip("/")).convert("RGB")
    im = ImageOps.fit(src, (W, H), Image.LANCZOS, centering=(0.5, 0.4))
    d = ImageDraw.Draw(im)
    d.rectangle((0, H - 360, W, H), fill=NAVY)
    d.rectangle((0, H - 368, W, H - 360), fill=GOLD)
    f = font("Caslon-700.ttf", 70)
    lines = wrap(d, name.upper(), f, W - 140)[:2]
    y = H - 330 + (0 if len(lines) == 2 else 40)
    for line in lines:
        centered(d, y, line, f, CREAM)
        y += 84
    centered(d, H - 110, f"${float(price):,.2f}", font("Josefin-700.ttf", 50), GOLD)
    im.save(path, quality=92)


def card_end(path):
    """Closing card: where to buy."""
    im = Image.new("RGB", (W, H), NAVY)
    d = ImageDraw.Draw(im)
    centered(d, 700, "SHOP THE DROP", font("Caslon-700.ttf", 110), CREAM)
    centered(d, 860, SHOP, font("Josefin-700.ttf", 58), GOLD)
    centered(d, 1010, "Printed to order. Shipped to your door.", font("Josefin-700.ttf", 38), CREAM)
    centered(d, 1500, "EST. 1808. BUILT ON GRIT.", font("Josefin-700.ttf", 40), GOLD)
    im.save(path, quality=92)


def make(v, ffmpeg):
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        cards = [(tmp / "0.jpg", 3.0, False)]
        card_open(cards[0][0])
        for n, photo in enumerate(v["images"][:3], 1):
            p = tmp / f"{n}.jpg"
            card_photo(p, photo, v["name"], v["price"])
            cards.append((p, 4.0, True))
        cards.append((tmp / "9.jpg", 3.5, False))
        card_end(cards[-1][0])
        parts = []
        for n, (img, secs, zoom) in enumerate(cards):
            frames = int(secs * FPS)
            z = "min(zoom+0.0009,1.12)" if zoom else "1"
            part = tmp / f"p{n}.mp4"
            subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-loop", "1", "-i", str(img), "-vf",
                            f"scale={W * 2}:{H * 2},zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                            f"d={frames}:s={W}x{H}:fps={FPS},format=yuv420p",
                            "-frames:v", str(frames), "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", str(part)],
                           check=True)
            parts.append((part, secs))
        # Cross-fade the parts together.
        inputs, chain, offset, last = [], "", 0.0, "0:v"
        for n, (part, secs) in enumerate(parts):
            inputs += ["-i", str(part)]
        fade = 0.4
        for n in range(1, len(parts)):
            offset += parts[n - 1][1] - fade
            out = f"v{n}"
            chain += f"[{last}][{n}:v]xfade=transition=fade:duration={fade}:offset={offset:.2f}[{out}];"
            last = out
        total = sum(s for _, s in parts) - fade * (len(parts) - 1)
        music = HERE / "brand" / "reel-music.m4a"
        cmd = [ffmpeg, "-y", "-loglevel", "error", *inputs]
        if music.exists():
            cmd += ["-stream_loop", "-1", "-i", str(music)]
            chain += f"[{len(parts)}:a]atrim=0:{total:.2f},afade=t=out:st={total - 1.5:.2f}:d=1.5,volume=0.8[a]"
            maps = ["-map", f"[{last}]", "-map", "[a]", "-c:a", "aac", "-b:a", "128k"]
        else:
            chain = chain.rstrip(";")
            maps = ["-map", f"[{last}]"]
        mp4 = OUT / f"{v['slug']}.mp4"
        subprocess.run(cmd + ["-filter_complex", chain, *maps, "-c:v", "libx264", "-preset", "medium", "-crf", "22",
                              "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-t", f"{total:.2f}", str(mp4)], check=True)
        shutil.copy(cards[1][0], OUT / f"{v['slug']}.jpg")
        print(f"made {mp4.relative_to(HERE)} ({total:.1f}s)")


def main():
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        print("ffmpeg isn't installed; no videos made")
        return
    m = json.loads((HERE / "merch.json").read_text())
    for v in m.get("videos", []):
        mp4 = OUT / f"{v['slug']}.mp4"
        inputs = [HERE / p.lstrip("/") for p in v["images"]] + [HERE / "merch.json"]
        if "--all" in sys.argv or not mp4.exists() or any(p.stat().st_mtime > mp4.stat().st_mtime for p in inputs):
            make(v, ffmpeg)


if __name__ == "__main__":
    main()
