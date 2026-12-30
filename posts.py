"""Framed 1080x1350 post images for Facebook and Instagram, one per story, in the Sunny Mansfield style.

build.py calls make_post_images(); each image lands at site/p/<story id>.jpg and is listed in feed.xml,
so an RSS-to-Facebook service can post the framed picture instead of a bare link.
"""
import io
import re
import time
import urllib.request
from datetime import date, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

HERE = Path(__file__).resolve().parent
FONTS = HERE / "brand" / "fonts"
W, H = 1080, 1350
CREAM, BROWN, ORANGE, MUTED = (251, 246, 236), (46, 26, 16), (217, 83, 30), (138, 111, 92)
BORDER = 26  # candy stripe width


def font(name, size):
    return ImageFont.truetype(str(FONTS / f"{name}.ttf"), size)


def stripes():
    """Cream sheet inside an orange and cream candy-stripe border."""
    im = Image.new("RGB", (W, H), CREAM)
    d = ImageDraw.Draw(im)
    for x in range(-H, W + H, 28):
        d.polygon([(x, H), (x + 14, H), (x + 14 + H, 0), (x + H, 0)], fill=ORANGE)
    im.paste(CREAM, (BORDER, BORDER, W - BORDER, H - BORDER))
    d.rectangle((BORDER + 12, BORDER + 12, W - BORDER - 13, H - BORDER - 13), outline=BROWN, width=2)
    return im


def spaced(d, xy, text, f, fill, track=0.14, anchor="l"):
    """Letter-spaced caps, like the site's Josefin labels. anchor is l, m or r."""
    text = text.upper()
    gap = f.size * track
    width = sum(d.textlength(c, font=f) for c in text) + gap * (len(text) - 1)
    x, y = xy
    x -= {"l": 0, "m": width / 2, "r": width}[anchor]
    for c in text:
        d.text((x, y), c, font=f, fill=fill)
        x += d.textlength(c, font=f) + gap
    return width


def wrap(d, text, f, width, lines):
    """Word-wrap to at most `lines` lines, or None if it doesn't fit."""
    out, cur = [], ""
    for word in text.split():
        test = (cur + " " + word).strip()
        if d.textlength(test, font=f) <= width:
            cur = test
        else:
            if cur:
                out.append(cur)
            cur = word
    out.append(cur)
    return out if len(out) <= lines else None


def headline(d, text, box_w, sizes, lines):
    for size in sizes:
        f = font("Caslon-700", size)
        got = wrap(d, text, f, box_w, lines)
        if got:
            return f, got
    f = font("Caslon-700", sizes[-1])
    got = wrap(d, text, f, box_w, 99)[:lines]
    got[-1] = got[-1].rstrip(".,;:") + "…"
    return f, got


def footer(im, d, credit, center=False):
    logo = Image.open(HERE / "brand" / "post-logo.png").convert("RGBA")
    logo = logo.resize((300, round(300 * logo.height / logo.width)))
    y = H - BORDER - (72 if center else 40) - logo.height
    x = (W - logo.width) // 2 if center else 80
    im.paste(logo, (x, y), logo)
    small = font("Josefin-700", 17)
    if center:
        spaced(d, (W / 2, y - 44), "Good news for all seasons", small, MUTED, anchor="m")
        spaced(d, (W / 2, H - BORDER - 36), credit, font("Josefin-700", 13), MUTED, anchor="m")
    else:
        spaced(d, (W - 80, y + 18), "Good news for all seasons", small, BROWN, anchor="r")
        spaced(d, (W - 80, y + 48), "Mansfield & Richland County", small, MUTED, anchor="r")
        spaced(d, (W - 80, y + 78), credit, font("Josefin-700", 13), MUTED, anchor="r")


# The photo window on a story card (see photo_post); collages are made at this size so nothing gets cropped twice.
PHOTO_X, PHOTO_Y, PHOTO_W, PHOTO_H = 48, 200, W - 96, 600


def collage(photos, size=(PHOTO_W, PHOTO_H)):
    """Up to 4 photos in one picture: 2 side by side, 3 as one big and two small, 4 in a grid."""
    w, h, gap = size[0], size[1], 8
    pics = [ImageOps.exif_transpose(p).convert("RGB") for p in photos[:4]]
    im = Image.new("RGB", size, CREAM)
    half_w, half_h = (w - gap) // 2, (h - gap) // 2
    if len(pics) == 2:
        boxes = [(0, 0, half_w, h), (half_w + gap, 0, half_w, h)]
    elif len(pics) == 3:
        big = (w * 3) // 5
        boxes = [(0, 0, big, h), (big + gap, 0, w - big - gap, half_h), (big + gap, half_h + gap, w - big - gap, half_h)]
    else:
        boxes = [(0, 0, half_w, half_h), (half_w + gap, 0, half_w, half_h), (0, half_h + gap, half_w, half_h),
                 (half_w + gap, half_h + gap, half_w, half_h)]
    for pic, (x, y, bw, bh) in zip(pics, boxes):
        im.paste(ImageOps.fit(pic, (bw, bh), centering=(0.5, 0.4)), (x, y))
    return im


def franklin(size, weight=500):
    """Libre Franklin (the site's body face) at a given weight; brand/fonts/Franklin.ttf is the variable font."""
    f = font("Franklin", size)
    try:
        f.set_variation_by_axes([weight])
    except Exception:  # a FreeType without variable-font support still draws the default weight
        pass
    return f


def fill_window(photo, box_w, box_h):
    """The photo sized for the card's photo window. Tall pictures (event flyers, portraits) are shown whole on a
    soft, darkened copy of themselves instead of being cropped, so the words on a flyer stay readable."""
    pic = ImageOps.exif_transpose(photo).convert("RGB")
    if pic.height / pic.width <= 0.85:  # landscape or close to it: fill the window
        return ImageOps.fit(pic, (box_w, box_h), centering=(0.5, 0.4))
    from PIL import ImageEnhance, ImageFilter
    back = ImageOps.fit(pic, (box_w // 4, box_h // 4)).filter(ImageFilter.GaussianBlur(6)).resize((box_w, box_h))
    back = ImageEnhance.Brightness(back).enhance(0.45)
    whole = ImageOps.contain(pic, (box_w - 40, box_h))
    back.paste(whole, ((box_w - whole.width) // 2, (box_h - whole.height) // 2))
    return back


def first_sentence(s):
    """A short dek under the headline: the story's first sentence that doesn't just repeat the headline."""
    title = set(_words(s.get("title")))
    for line in re.split(r"\r?\n+", s.get("summary") or ""):
        for sent in _sentences(line.strip()):
            words = _words(sent)
            if len(words) >= 5 and (not title or len(set(words) - title) > len(words) // 3):
                return sent
    return ""


def photo_post(s, section, photo, credit, count=0):
    """The story card for Facebook and Instagram (1080x1350): an orange nameplate band with the logo, the story
    photo big, an orange-and-brown rule, the headline in Caslon, a one-line dek, and the section along the bottom.
    count: how many photos the story has, when photo is a collage of the first few ("12 PHOTOS" tag)."""
    im = Image.new("RGB", (W, H), CREAM)
    d = ImageDraw.Draw(im)
    # Nameplate band: the logo on orange, where the story is from on the right.
    d.rectangle((0, 0, W, 150), fill=ORANGE)
    logo = Image.open(HERE / "brand" / "reel-logo-reverse.png").convert("RGBA")
    logo = logo.resize((470, round(470 * logo.height / logo.width)), Image.LANCZOS)
    im.paste(logo, (44, (150 - logo.height) // 2 + 4), logo)
    small = font("Josefin-700", 19)
    spaced(d, (W - 48, 50), "Good news from", small, CREAM, anchor="r")
    spaced(d, (W - 48, 80), "Mansfield, Ohio", small, BROWN, anchor="r")
    # The photo, framed in brown ink.
    x, y, bw, bh = PHOTO_X, PHOTO_Y, PHOTO_W, PHOTO_H
    im.paste(fill_window(photo, bw, bh), (x, y))
    d.rectangle((x - 3, y - 3, x + bw + 2, y + bh + 2), outline=BROWN, width=3)
    if count > 1:  # a tag on the photo that says there are more on the site
        tag = f"{count} photos \u00b7 see them all on sunnymansfield.com" if count > 4 else f"{count} photos on sunnymansfield.com"
        f = font("Josefin-700", 20)
        tw = d.textlength(tag.upper(), font=f) + len(tag) * 20 * 0.14
        x1, y1 = x + bw - 18, y + bh - 18
        d.rectangle((x1 - tw - 32, y1 - 44, x1, y1), fill=ORANGE)
        spaced(d, (x1 - 16, y1 - 32), tag, f, CREAM, anchor="r")
    by = y + bh + 14
    if s.get("source"):
        spaced(d, (x + bw, by), f"Photo: {s['source']}", font("Josefin-700", 14), MUTED, anchor="r")
    # Two-tone rule: a short orange bar sitting on a full brown hairline, like the site's orange underline.
    ry = by + 40
    d.rectangle((x, ry, x + bw, ry + 2), fill=BROWN)
    d.rectangle((x, ry - 8, x + 220, ry - 1), fill=ORANGE)
    d.ellipse((x + 232, ry - 9, x + 244, ry + 3), fill=ORANGE)  # the sun, setting on the line
    # Headline and dek.
    dek = first_sentence(s)
    f, lines = headline(d, s["title"], bw, (68, 62, 56, 50, 46), 3)
    ty = ry + 30
    step = round(f.size * 1.1)
    for line in lines:
        d.text((x, ty), line, font=f, fill=BROWN)
        ty += step
    bottom = H - 80  # the section line
    if dek:
        fd = franklin(30, 500)
        room = max(0, min(2, (bottom - 22 - ty) // 40))
        if room:
            got = wrap(d, dek, fd, bw, room) or (wrap(d, dek, fd, bw, 99) or [""])[:room]
            if got and not dek.endswith(got[-1]):
                got[-1] = got[-1].rstrip(".,;:") + "\u2026"
            ty += 16
            for line in got:
                d.text((x, ty), line, font=fd, fill=MUTED)
                ty += 40
    # Section label and the site along the bottom.
    lab = font("Josefin-700", 20)
    d.rectangle((x, bottom - 4, x + 12, bottom + 8), fill=ORANGE)
    spaced(d, (x + 24, bottom - 2), section, lab, BROWN)
    spaced(d, (x + bw, bottom - 2), credit, lab, ORANGE, anchor="r")
    d.rectangle((0, H - 16, W, H), fill=ORANGE)
    return im


def text_post(s, section, credit, script="Good news!"):
    im = stripes()
    d = ImageDraw.Draw(im)
    d.text((W / 2, 190), script, font=font("Yellowtail", 84), fill=ORANGE, anchor="mm")
    spaced(d, (W / 2, 270), section, font("Josefin-700", 26), BROWN, anchor="m")
    d.line((W / 2 - 60, 322, W / 2 + 60, 322), fill=ORANGE, width=4)
    f, lines = headline(d, s["title"], W - 220, (84, 76, 68, 60, 54), 6)
    step = round(f.size * 1.2)
    y = 380 + (6 - len(lines)) * step // 2
    for line in lines:
        d.text((W / 2, y), line, font=f, fill=BROWN, anchor="ma")
        y += step
    if s.get("source"):
        spaced(d, (W / 2, y + 30), f"via {s['source']}", font("Josefin-700", 22), MUTED, anchor="m")
    footer(im, d, credit, center=True)
    return im


def own_asset(src):
    """The repo file behind a photo in assets/, given as a path or as our own site's address for it.
    build.py turns raw GitHub photo links into sunnymansfield.com/assets/... links, but a photo merged minutes ago
    isn't on the live site until this build deploys, so fetching it gave the Facebook post a text card instead
    (Bubba Toddie story, Dec 10 2026). Reading the checkout works the moment the photo is merged."""
    m = re.match(r"(?i)^(?:https?://(?:www\.)?sunnymansfield\.com/)?(assets/[^?#]+)$", src or "")
    path = (HERE / m.group(1)).resolve() if m else None
    return path if path and path.is_relative_to(HERE / "assets") and path.is_file() else None


PHOTO_BYTES = 8_000_000      # biggest photo file we download
PHOTO_SECONDS = 25           # whole download, not per read: a server that sends one byte at a time can't hang the build
PHOTO_PIXELS = 40_000_000    # biggest photo we decode (a 40-megapixel phone photo); bigger files are skipped
PHOTO_FORMATS = ["JPEG", "PNG", "WEBP", "GIF", "MPO"]  # only ordinary photo formats (no EPS, which runs Ghostscript)


def fetch_limited(src, ua, limit=PHOTO_BYTES, seconds=PHOTO_SECONDS):
    """Download src in chunks, stopping at `limit` bytes or after `seconds` in total."""
    start = time.monotonic()
    req = urllib.request.Request(src, headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=15) as resp:
        size = resp.headers.get("Content-Length")
        if size and size.isdigit() and int(size) > limit:
            raise ValueError("photo too big")
        chunks, got = [], 0
        while got < limit:
            if time.monotonic() - start > seconds:
                raise TimeoutError("photo download too slow")
            chunk = resp.read(min(65536, limit - got))
            if not chunk:
                break
            chunks.append(chunk)
            got += len(chunk)
        return b"".join(chunks)


def load_photo(src, ua):
    if not src:
        return None
    try:
        local = own_asset(src)
        raw = local.read_bytes() if local else fetch_limited(src, ua)
        photo = Image.open(io.BytesIO(raw), formats=PHOTO_FORMATS)
        if photo.width * photo.height > PHOTO_PIXELS:
            return None
        photo.load()
        return photo
    except Exception:
        return None


def make_post_images(stories, out, section_names, ua, credit, outlet_photos=False, limit=40, note=print):
    """Write out/p/<id>.jpg for the newest stories and set s["post_image"] to its file name.

    Outlet photos belong to their publishers, so only community photos are framed unless outlet_photos is on.
    Everything else gets the text card.
    """
    folder = Path(out) / "p"
    folder.mkdir(parents=True, exist_ok=True)

    def one(s):
        own = s.get("community") or outlet_photos
        photo = load_photo(s.get("image"), ua) if own else None
        section = section_names.get(s["section"], "Good News")
        count = 0
        # A video story always shows a real frame from the video, never a made-up title card.
        still = load_photo(s.get("still"), ua) if s.get("still") else None
        if still is not None and still.width <= 200 and "maxresdefault" in s["still"]:  # YouTube's tiny placeholder
            still = load_photo(s["still"].replace("maxresdefault", "hqdefault"), ua)
        if still is not None and s.get("community"):
            photo = still
        if photo and s.get("community"):
            # Our own 1200x630 copy of the story's photo for its Facebook link preview. Facebook falls back to some
            # other picture on the page (e.g. a neighboring story's thumbnail) when it can't use the og:image it's
            # given, so the preview always points at a right-sized image on our own site.
            (Path(out) / "og").mkdir(exist_ok=True)
            ImageOps.fit(ImageOps.exif_transpose(photo).convert("RGB"), (1200, 630), centering=(0.5, 0.4)).save(
                Path(out) / "og" / f"{s['id']}.jpg", quality=86, optimize=True, progressive=False)
            s["og_image"] = f"og/{s['id']}.jpg"
        if photo and s.get("community") and len(s.get("gallery") or []) > 1:
            more = [p for p in (load_photo(x, ua) for x in s["gallery"][1:4]) if p]
            if more:  # preview the first few photos; the rest are on the story page
                photo, count = collage([photo] + more), len(s["gallery"])
        im = photo_post(s, section, photo, credit, count) if photo else text_post(s, section, credit)
        im.save(folder / f"{s['id']}.jpg", quality=86, optimize=True, progressive=False)
        s["post_image"] = f"p/{s['id']}.jpg"
        return bool(photo)

    done = framed = 0
    with ThreadPoolExecutor(8) as pool:
        for ok in pool.map(lambda s: _safe(one, s), stories[:limit]):
            done += ok is not None
            framed += bool(ok)
    note(f"Post images: {done} made, {framed} with photos")


def _safe(fn, s):
    try:
        return fn(s)
    except Exception:
        return None


# ---- Social autopilot: one ready-made post a day, in the weekly rhythm from the social media kit ----
# In these posting feeds each item's <link> is the framed image, because Zapier's RSS trigger doesn't always
# expose enclosures. The story link is in the caption (description) instead.

TAGS = "#SunnyMansfield #MansfieldOhio #RichlandCounty"


def fb_link(url, campaign):
    """Tag links we post to Facebook so Google Analytics can show which posts bring people to the site."""
    if "sunnymansfield.com" not in url and "://" in url:
        return url
    base, _, frag = url.partition("#")
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}utm_source=facebook&utm_medium=social&utm_campaign={campaign}" + (f"#{frag}" if frag else "")


SIGNUP_TEXT = "\U0001F4EC Get the good news in your inbox every Thursday:"
# One line per kind of post; the giveaway line replaces all of them while a giveaway is running.
SIGNUP_LINES = {
    "quote": "\u2600\ufe0f More good news like this, free every Thursday:",
    "daily": "\U0001F4EC Get stories like this in your inbox every Thursday:",
    "top": "\U0001F4EC Get stories like this in your inbox every Thursday:",
    "link-post": "\U0001F4EC Get stories like this in your inbox every Thursday:",
    "community": "\U0001F3E1 Get your neighbors' good news every Thursday, free:",
    "pets": "\U0001F43E Get the week's good news, pets and all, every Thursday:",
    "weekend": "\U0001F4C5 Plan your weekend: Mansfield's best events in your inbox every Thursday:",
}


def giveaway(cfg, now=None):
    """The running giveaway from config (newsletter.giveaway: prize, ends YYYY-MM-DD, live true), or None."""
    g = (cfg.get("newsletter") or {}).get("giveaway") or {}
    if not (g.get("live") and g.get("prize") and g.get("ends")):
        return None
    today = (now or datetime.now()).date()
    try:
        ends = datetime.strptime(g["ends"], "%Y-%m-%d").date()
    except ValueError:
        return None
    return g if today <= ends else None


def signup_text(cfg, campaign="post"):
    g = giveaway(cfg)
    if g:
        end = datetime.strptime(g["ends"], "%Y-%m-%d")
        return f"\U0001F381 Subscribe free by {end:%b} {end.day} for a chance to win {g['prize']}:"
    return SIGNUP_LINES.get(campaign, SIGNUP_TEXT)


def signup_url(cfg, campaign="post"):
    """The newsletter's sign-up page, tagged so beehiiv shows which posts brought each reader."""
    page = ((cfg.get("newsletter") or {}).get("page") or "").rstrip("/")
    return f"{page}/subscribe?utm_source=facebook&utm_medium=social&utm_campaign={campaign}" if page else ""


def with_signup(caption, cfg, campaign="post"):
    """Add the newsletter sign-up line to a post, just above its hashtags (or at the end when there are none)."""
    url = signup_url(cfg, campaign)
    if not url:
        return caption
    line = f"{signup_text(cfg, campaign)} {url}"
    if giveaway(cfg):
        line += f"\nRules: {cfg['site_url'].rstrip('/')}/giveaway.html"
    head, sep, last = caption.rpartition("\n\n")
    if sep and last.lstrip().startswith("#"):
        return f"{head}\n\n{line}\n\n{last}"
    return f"{caption}\n\n{line}"


# ---- Facebook captions: the headline once, one or two whole sentences, then the link ----
_ABBR = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|St|Jr|Sr|Ave|Rd|Blvd|Mt|No|Inc|Co|Corp|Ltd|vs|Jan|Feb|Mar|Apr|Jun|Jul|Aug|"
                   r"Sep|Sept|Oct|Nov|Dec|U\.S|a\.m|p\.m|[A-Z])\.$")


def _words(text):
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).split()


def _sentences(text):
    """Split prose into sentences without breaking on "Dr." "St." "Nov." "U.S." and initials."""
    out, cur = [], ""
    for piece in re.split(r"(?:(?<=[.!?])|(?<=[.!?][\"\u201d')]))\s+", text):
        cur = f"{cur} {piece}".strip() if cur else piece
        if not _ABBR.search(cur.rstrip("\"\u201d')")):
            out.append(cur)
            cur = ""
    return out + ([cur] if cur else [])


def teaser(title, text, limit=280):
    """One or two whole sentences from a story for a Facebook caption. Drops a first line that only repeats the
    headline (people often paste the headline at the top of their story), and never ends mid-sentence with "..."."""
    paras = [p.strip() for p in re.split(r"\r?\n+", text or "") if p.strip()]
    head = _words(title)
    norm = lambda w: re.sub(r"[^a-z0-9]+", "", w.lower())
    while paras and len(head) >= 4:
        toks = paras[0].split()
        k = 0  # how many leading words repeat the headline
        while k < len(toks) and k < len(head) and norm(toks[k]) == head[k]:
            k += 1
        if k < max(4, int(len(head) * 0.6)):
            break
        rest = " ".join(toks[k:])
        if not re.search(r"[.!?]\s+\S", rest):
            paras.pop(0)  # only the headline (maybe with a subtitle like ", Serving 1,577 Neighbors"): skip it
            continue
        # The whole headline runs straight into the story ("Headline, Serving 1,577 Neighbors The spirit..."):
        # drop the headline words, but only when what follows starts fresh, never mid-sentence.
        if k == len(head) and re.match(r"[,:;\-\u2013\u2014]|[A-Z0-9]", rest):
            paras[0] = rest.lstrip(" ,:;-\u2013\u2014")
        break
    body = " ".join(paras).replace("\u2026", "").strip()
    body = re.sub(r"\s*\.\.\.$", ".", body)
    picked = []
    for sent in _sentences(body):
        if picked and len(" ".join(picked + [sent])) > limit:
            break
        picked.append(sent)
        if len(" ".join(picked)) >= limit * 0.55:
            break
    if len(picked) > 1 and not re.search(r"[.!?][\"\u201d')]?$", picked[-1]):
        picked.pop()  # the feed cut its summary off mid-sentence; end on the last whole sentence
    text = " ".join(picked)
    if len(text) > limit + 120:  # one giant run-on sentence: end it at a word, honestly marked
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "\u2026"
    return text


def fb_caption(title, text, link, tags, cta="\U0001F449 Full story:", lead="", campaign="post"):
    """A tidy Facebook post: optional lead line, the headline with the link right under it (so it shows before
    Facebook's "See more"), a short teaser, then hashtags. Site links get tracking tags for Google Analytics."""
    top = title.strip()
    if link:
        top += f"\n{cta} {fb_link(link, campaign)}" if cta else f"\n{fb_link(link, campaign)}"
    bits = ([lead] if lead else []) + [top]
    short = teaser(title, text)
    if short:
        bits.append(short)
    if tags:
        bits.append(tags)
    return "\n\n".join(bits)


def photo_cta(s):
    n = len(s.get("gallery") or [])
    if n > 1:
        return f"\U0001F4F8 See all {n} photos and the full story:"
    return "\U0001F4F8 Photos and the full story:" if s.get("image") else "\U0001F449 Full story:"


def story_text(s):
    """The fullest text we have for a story: a neighbor's whole post, or the feed summary."""
    return "\n".join(s.get("body") or []) or s.get("summary") or ""

THEMES = {  # weekday (Monday = 0): theme name, hashtag
    0: ("Neighbor news", "#GoodNews"),
    1: ("Shop Local Tuesday", "#ShopLocal"),
    2: ("What's happening", "#ThingsToDoMansfield"),
    3: ("Game day", "#RichlandSports"),
    4: ("5 good things", "#FiveGoodThings"),
    5: ("Neighbors helping neighbors", "#GiveLocal"),
    6: ("Story of the week", "#GoodNews"),
}


def roundup_post(items, credit):
    im = stripes()
    d = ImageDraw.Draw(im)
    d.text((W / 2, 170), "This week in Mansfield", font=font("Yellowtail", 72), fill=ORANGE, anchor="mm")
    spaced(d, (W / 2, 240), f"{len(items)} good things", font("Josefin-700", 40), BROWN, anchor="m")
    y = 350
    num, f = font("Caslon-700", 60), font("Caslon-700", 42)
    for i, title in enumerate(items, 1):
        lines = wrap(d, title, f, W - 260, 2)
        if not lines:
            lines = wrap(d, title, f, W - 300, 99)[:2]
            lines[-1] = lines[-1].rstrip(".,;:") + "…"
        d.text((96, y - 8), str(i), font=num, fill=ORANGE)
        for line in lines:
            d.text((170, y), line, font=f, fill=BROWN)
            y += 54
        y += 40
        if i < len(items):
            d.line((170, y - 22, W - 96, y - 22), fill=(216, 194, 160), width=2)
    footer(im, d, credit, center=True)
    return im


def quote_post(quote, credit):
    """Quote of the day in the logo's framed retro style, inverted: cream letters with a brown drop on orange."""
    im = Image.new("RGB", (W, H), ORANGE)
    d = ImageDraw.Draw(im)
    d.rectangle((44, 44, W - 45, H - 45), outline=BROWN, width=6)

    def drop(xy, text, f, off, **kw):
        d.text((xy[0] + off, xy[1] + off), text, font=f, fill=BROWN, **kw)
        d.text(xy, text, font=f, fill=CREAM, **kw)

    drop((W / 2, 200), "Mansfield", font("Yellowtail", 110), 4, anchor="mm")
    spaced(d, (W / 2, 278), "Quote of the day", font("Josefin-700", 32), BROWN, track=0.24, anchor="m")
    text = "\u201c" + quote["text"].strip().strip('"\u201c\u201d') + "\u201d"
    box_top, box_h = 380, 640
    for size in (84, 76, 68, 62, 56, 50, 44, 40):
        f = font("Caslon-700", size)
        lines = wrap(d, text, f, W - 220, 9)
        if lines and len(lines) * size * 1.24 <= box_h:
            break
    else:
        lines = (wrap(d, text, f, W - 220, 99) or [text])[:9]
        lines[-1] = lines[-1].rstrip(".,;:") + "\u2026"
    step = round(f.size * 1.24)
    y = box_top + (box_h - step * len(lines)) // 2
    for line in lines:
        drop((W / 2, y), line, f, max(3, f.size // 16), anchor="ma")
        y += step
    if quote.get("author"):
        spaced(d, (W / 2, y + 26), "\u2014 " + quote["author"], font("Josefin-700", 28), BROWN, anchor="m")
    d.line((140, 1120, W - 140, 1120), fill=BROWN, width=5)
    spaced(d, (W / 2, 1160), "sunnymansfield.com", font("Josefin-700", 46), BROWN, track=0.16, anchor="m")
    spaced(d, (W / 2, 1238), "Good news for all seasons", font("Josefin-700", 17), CREAM, anchor="m")
    return im


def make_quote_image(quote, out, credit, note=print):
    """site/quote.jpg: today's quote as a post image, for the site's Share button and the daily post."""
    if not quote:
        return None
    try:
        im = quote_post(quote, credit)
    except Exception as exc:
        note(f"Quote image: skipped ({exc})")
        return None
    im.save(Path(out) / "quote.jpg", quality=88, optimize=True, progressive=False)
    return "quote.jpg"


def cake(d, cx, top, color=ORANGE, scale=1.0):
    """A little line-drawn birthday cake, like the one on the site."""
    k = scale
    w2, t = 150 * k, 5 * k
    d.polygon([(cx, top), (cx + 12 * k, top + 26 * k), (cx, top + 40 * k), (cx - 12 * k, top + 26 * k)], fill=color)  # flame
    d.rectangle((cx - 7 * k, top + 46 * k, cx + 7 * k, top + 90 * k), fill=color)  # candle
    d.rectangle((cx - w2 * .8, top + 90 * k, cx + w2 * .8, top + 140 * k), outline=color, width=round(t))
    d.rectangle((cx - w2, top + 140 * k, cx + w2, top + 210 * k), outline=color, width=round(t))
    pts = [(cx - w2 * .8 + i * (w2 * 1.6 / 8), top + (112 if i % 2 else 100) * k) for i in range(9)]
    d.line(pts, fill=color, width=round(t), joint="curve")


def round_photo(im, photo, cx, top, size):
    """The birthday person's photo in an orange-ringed circle (in place of the cake)."""
    pic = ImageOps.fit(ImageOps.exif_transpose(photo).convert("RGB"), (size, size), centering=(0.5, 0.35))
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    mask = mask.resize((size, size), Image.LANCZOS)
    x = round(cx - size / 2)
    ring = 10
    ImageDraw.Draw(im).ellipse((x - ring, top - ring, x + size + ring, top + size + ring), fill=ORANGE)
    im.paste(pic, (x, top), mask)


def birthday_post(b, credit, photo=None, heading="Happy Birthday!", icon=True):
    """One approved birthday shout-out: their photo (or a cake), the name big, the optional message, who it's from
    and their Cash App, if the sender added one. Other shout-outs reuse it with their own heading and no cake."""
    im = stripes()
    d = ImageDraw.Draw(im)
    d.text((W / 2, 190), heading, font=font("Yellowtail", 110), fill=ORANGE, anchor="mm")
    spaced(d, (W / 2, 280), "A Sunny Mansfield shout-out", font("Josefin-700", 24), BROWN, anchor="m")
    f, lines = headline(d, b["name"], W - 200, (110, 96, 84, 72, 62), 2)
    step = round(f.size * 1.12)
    got, mf = [], None
    if b.get("message"):
        text = "\u201c" + b["message"].strip().strip('"\u201c\u201d') + "\u201d"
        for size in (46, 42, 38, 34, 30):
            mf = font("Caslon-700", size)
            got = wrap(d, text, mf, W - 240, 5)
            if got:
                break
        else:
            got = (wrap(d, text, mf, W - 240, 99) or [text])[:5]
            got[-1] = got[-1].rstrip(".,;:") + "\u2026"
    # Center the cake, name, message and "From" between the heading and the logo.
    if photo is not None:  # a photo takes more room, so the message gets fewer lines
        got = got[:3]
        if got and len(got) == 3 and not got[-1].endswith("\u201d"):
            got[-1] = got[-1].rstrip(".,;:\u201d") + "\u2026\u201d"
    extra = (60 if b.get("by") else 0) + (100 if b.get("cashtag") else 0)
    pic = 360 if photo is not None else 0
    while True:  # shrink the photo (and then the message) until everything fits above the logo
        top = pic + 50 if pic else (170 if icon else 0)
        height = top + step * len(lines) + (40 + round(mf.size * 1.3) * len(got) if got else 0) + extra
        if height <= 1090 - 330 or not pic:
            break
        if pic > 220:
            pic -= 20
        elif len(got) > 1:
            got = got[:-1]
            got[-1] = got[-1].rstrip(".,;:\u201d") + "\u2026\u201d"
        else:
            break
    y = 330 + max(0, (1060 - 330 - height) // 2)
    if pic:
        round_photo(im, photo, W / 2, y, pic)
    elif icon:
        cake(d, W / 2, y, scale=0.7)
    y += top
    for line in lines:
        d.text((W / 2, y), line, font=f, fill=BROWN, anchor="ma")
        y += step
    if got:
        y += 40
        for line in got:
            d.text((W / 2, y), line, font=mf, fill=MUTED, anchor="ma")
            y += round(mf.size * 1.3)
    if b.get("by"):
        spaced(d, (W / 2, y + 30), "\u2014  " + b["by"], font("Josefin-700", 26), ORANGE, anchor="m")
        y += 60
    if b.get("cashtag"):
        tf = font("Josefin-700", 30)
        text = f"Send a gift: {b['cashtag']} on Cash App"
        tw = d.textlength(text, font=tf)
        d.rounded_rectangle((W / 2 - tw / 2 - 30, y + 14, W / 2 + tw / 2 + 30, y + 74), radius=30, fill=BROWN)
        d.text((W / 2, y + 44), text, font=tf, fill=CREAM, anchor="mm")
    footer(im, d, credit, center=True)
    return im


def birthday_invite_post(credit):
    """The every-other-day ask: send a free birthday shout-out. Orange, like the quote of the day."""
    im = Image.new("RGB", (W, H), ORANGE)
    d = ImageDraw.Draw(im)
    d.rectangle((44, 44, W - 45, H - 45), outline=BROWN, width=6)

    def drop(xy, text, f, off, **kw):
        d.text((xy[0] + off, xy[1] + off), text, font=f, fill=BROWN, **kw)
        d.text(xy, text, font=f, fill=CREAM, **kw)

    drop((W / 2, 190), "Birthday", font("Yellowtail", 150), 5, anchor="mm")
    spaced(d, (W / 2, 290), "Shout-outs", font("Josefin-700", 56), BROWN, track=0.24, anchor="m")
    cake(d, W / 2, 380, color=CREAM, scale=0.62)
    f = font("Caslon-700", 54)
    y = 560
    for line in ("Know someone with a", "birthday coming up?"):
        drop((W / 2, y), line, f, 3, anchor="ma")
        y += 66
    y += 30
    small = font("Caslon-700", 36)
    for n, text in enumerate(("Type their name and birthday", "Add a special message (optional)",
                              "We wish them a happy birthday here!"), 1):
        d.ellipse((150, y - 4, 202, y + 48), fill=BROWN)
        d.text((176, y + 22), str(n), font=font("Josefin-700", 30), fill=CREAM, anchor="mm")
        d.text((228, y + 4), text, font=small, fill=CREAM)
        y += 84
    d.line((140, 1120, W - 140, 1120), fill=BROWN, width=5)
    spaced(d, (W / 2, 1160), "sunnymansfield.com/birthdays", font("Josefin-700", 40), BROWN, track=0.12, anchor="m")
    spaced(d, (W / 2, 1238), "Free · Every shout-out is approved by an editor", font("Josefin-700", 17), CREAM, anchor="m")
    return im


def make_birthday_invite_image(out, credit, note=print):
    """site/birthday.jpg: the birthday shout-out invite, also the share picture for birthdays.html."""
    try:
        birthday_invite_post(credit).save(Path(out) / "birthday.jpg", quality=88, optimize=True, progressive=False)
    except Exception as exc:
        note(f"Birthday invite image: skipped ({exc})")


BIRTHDAY_TAGS = "#SunnyMansfield #MansfieldOhio #RichlandCounty #HappyBirthday"
BIRTHDAY_HOUR = 9   # approved shout-outs post at 9 a.m. Eastern on the birthday
INVITE_HOUR = 12    # the "send a shout-out" invite posts at noon Eastern, every other day


def birthday_items(cfg, birthdays, folder, credit, now, note=print, ua="Mozilla/5.0 (Sunny Mansfield)"):
    """Feed items for today's approved shout-outs (from 9 a.m.) and the every-other-day invite (at noon)."""
    from email.utils import format_datetime
    from html import escape as e
    site = cfg["site_url"].rstrip("/")
    link = f"{site}/birthdays.html"
    items = []
    at = now.replace(hour=BIRTHDAY_HOUR, minute=0, second=0, microsecond=0)
    if now >= at:
        for b in [b for b in birthdays if b.get("today", True)][:8]:  # Facebook posts once, on the birthday
            key = f"{at:%Y-%m-%d}-{b['id']}"
            try:
                photo = load_photo(b.get("image"), ua)
                if photo is not None and min(photo.size) < 200:
                    photo = None  # too small to look good; the cake instead
                birthday_post(b, credit, photo).save(folder / f"birthday-{key}.jpg", quality=88, optimize=True, progressive=False)
            except Exception as exc:
                note(f"Birthday post: skipped ({exc})")
                continue
            note_line = f"\n\n\u201c{b['message']}\u201d" if b.get("message") else ""
            note_line += f"\n\u2014 {b['by']}" if b.get("by") else ""
            gift = (f"\U0001F381 Want to send {b['name']} a birthday gift? Cash App: {b['cashtag']}\n"
                    f"https://cash.app/{b['cashtag']}\n\n") if b.get("cashtag") else ""
            caption = (f"\U0001F382 Happy birthday, {b['name']}! \U0001F389{note_line}\n\n{gift}"
                       f"From all of us at Sunny Mansfield, have a sunny day!\n\n"
                       f"Know someone with a birthday coming up? Send a free shout-out: {link}\n\n{BIRTHDAY_TAGS}")
            image = f"{site}/social/birthday-{key}.jpg"
            items.append((at, f"""<item><title>{e("Happy birthday, " + b["name"] + "!")}</title><link>{e(image)}</link>
<guid isPermaLink="false">sunny-birthday-{key}</guid><pubDate>{format_datetime(at)}</pubDate>
<description>{e(caption)}</description><enclosure url="{e(image)}" type="image/jpeg" length="0"/></item>"""))
    # The invite: every other day at noon. Keep the last two, so the feed always has one to show.
    day = now.replace(hour=INVITE_HOUR, minute=0, second=0, microsecond=0)
    if now < day:
        day -= timedelta(days=1)
    invites = []
    while len(invites) < 2:
        if (day.date() - INVITE_START).days % 2 == 0:
            invites.append(day)
        day -= timedelta(days=1)
    caption = ("\U0001F382 Know someone with a birthday coming up?\n\n"
               "Send them a free Sunny Mansfield birthday shout-out! Here's how:\n"
               "1\ufe0f\u20e3 Type their name and birthday (just the month and day)\n"
               "2\ufe0f\u20e3 Want more? Add their photo, a special message, or their Cash App so friends can send a gift\n"
               "3\ufe0f\u20e3 An editor approves it, and we wish them a happy birthday on the site and right here on Facebook on their big day\n\n"
               f"Send one here: {link}\n\n{BIRTHDAY_TAGS}")
    image = f"{site}/birthday.jpg"
    for when in invites:
        items.append((when, f"""<item><title>Send a free birthday shout-out</title><link>{e(image)}</link>
<guid isPermaLink="false">sunny-birthday-invite-{when:%Y-%m-%d}</guid><pubDate>{format_datetime(when)}</pubDate>
<description>{e(caption)}</description><enclosure url="{e(image)}" type="image/jpeg" length="0"/></item>"""))
    return items


INVITE_START = date(2026, 11, 17)  # invites go out on this day and every second day after


# ---- Other shout-outs (shoutouts.html): anniversaries, congrats, thank-yous, new babies, in memory.
# kind: (image heading, caption opening, emoji, hashtag)
SHOUTOUT_POST = {
    "anniversary": ("Happy Anniversary!", "Happy anniversary, {name}!", "\U0001F48D", "#HappyAnniversary"),
    "congrats": ("Congratulations!", "Congratulations, {name}!", "\U0001F389", "#Congratulations"),
    "thanks": ("Thank You!", "A big thank-you to {name}!", "\U0001F49B", "#ThankYou"),
    "baby": ("Welcome, Baby!", "Welcome to the world, {name}!", "\U0001F476", "#NewBaby"),
    "memory": ("In Loving Memory", "In loving memory of {name}.", "\U0001F54A\uFE0F", "#InLovingMemory"),
}
SHOUTOUT_HOUR = 10      # approved shout-outs post at 10 a.m. Eastern
SHOUTOUT_POST_DAYS = 4  # the post stays in the feed for 4 mornings after it was sent, in case the editor approves it late
SHOUTOUT_MAX = 3        # at most this many shout-out posts a morning


def shoutout_items(cfg, shoutouts, folder, credit, now, note=print, ua="Mozilla/5.0 (Sunny Mansfield)"):
    """One feed item per approved shout-out, posted once at 10 a.m. Eastern. Its guid never changes, and its time is
    the latest 10 a.m., so whichever morning the shout-out is first approved, it posts then (fb_post.py skips
    anything already on the Page, and Zapier skips a guid it has seen)."""
    from email.utils import format_datetime
    from html import escape as e
    site = cfg["site_url"].rstrip("/")
    link = f"{site}/shoutouts.html"
    at = now.replace(hour=SHOUTOUT_HOUR, minute=0, second=0, microsecond=0)
    if now < at:
        at -= timedelta(days=1)
    items = []
    fresh = [x for x in shoutouts if timedelta(0) <= at.date() - x["date"].astimezone(now.tzinfo).date() < timedelta(days=SHOUTOUT_POST_DAYS)]
    for x in sorted(fresh, key=lambda x: x["date"])[:SHOUTOUT_MAX]:
        heading, opening, emoji, tag = SHOUTOUT_POST.get(x.get("cat"), SHOUTOUT_POST["congrats"])
        key = x["id"]
        try:
            photo = load_photo(x.get("image"), ua)
            if photo is not None and min(photo.size) < 200:
                photo = None
            birthday_post(x, credit, photo, heading=heading, icon=False).save(folder / f"shoutout-{key}.jpg", quality=88,
                                                                             optimize=True, progressive=False)
        except Exception as exc:
            note(f"Shout-out post: skipped ({exc})")
            continue
        line = f"\n\n\u201c{x['message']}\u201d" if x.get("message") else ""
        line += f"\n\u2014 {x['by']}" if x.get("by") else ""
        title = opening.format(name=x["name"])
        caption = (f"{emoji} {title}{line}\n\n"
                   + ("Want to remember someone special? " if x.get("cat") == "memory" else "Want to celebrate someone? ")
                   + f"Send a free Sunny Mansfield shout-out: {link}\n\n"
                   f"#SunnyMansfield #MansfieldOhio #RichlandCounty {tag}")
        image = f"{site}/social/shoutout-{key}.jpg"
        items.append((at, f"""<item><title>{e(title)}</title><link>{e(image)}</link>
<guid isPermaLink="false">sunny-shoutout-{key}</guid><pubDate>{format_datetime(at)}</pubDate>
<description>{e(caption)}</description><enclosure url="{e(image)}" type="image/jpeg" length="0"/></item>"""))
    return items


# ---- Giveaway countdown: a signup-only post on the Facebook Page while the newsletter giveaway runs.
# It rides in quotes.xml, so the quote Zap posts it. 3 p.m. Eastern on the days between birthday invites
# (so the Page never gets two asks at noon), and every day for the last three days.
COUNTDOWN_HOUR = 15
COUNTDOWN_START = date(2026, 12, 2)   # first countdown post; nothing earlier, so the feed never posts a backlog


def days_left_text(ends, today):
    n = (ends - today).days
    return "Last day" if n <= 0 else "Ends tomorrow" if n == 1 else f"{n} days left"


def giveaway_post(cfg, today=None, size=(W, H)):
    """The giveaway ask as a picture: the prize, how to enter, and (with today) how many days are left.
    size=(1200, 630) gives the share picture for giveaway.html."""
    g = (cfg.get("newsletter") or {}).get("giveaway") or {}
    ends = datetime.strptime(g["ends"], "%Y-%m-%d").date()
    w, h = size
    im = Image.new("RGB", (w, h), ORANGE)
    d = ImageDraw.Draw(im)
    pad = 30 if h < 800 else 44
    d.rectangle((pad, pad, w - pad - 1, h - pad - 1), outline=BROWN, width=6)

    def drop(xy, text, f, off, **kw):
        d.text((xy[0] + off, xy[1] + off), text, font=f, fill=BROWN, **kw)
        d.text(xy, text, font=f, fill=CREAM, **kw)

    end_txt = f"{ends:%B} {ends.day}"
    if h < 800:  # wide share picture
        drop((w / 2, 130), "Win a $50", font("Yellowtail", 120), 5, anchor="mm")
        spaced(d, (w / 2, 240), "Gift card", font("Josefin-700", 54), BROWN, track=0.24, anchor="m")
        drop((w / 2, 340), "to a Mansfield-area business", font("Caslon-700", 46), 3, anchor="mm")
        drop((w / 2, 430), f"Subscribe free by {end_txt} to enter", font("Caslon-700", 40), 3, anchor="mm")
        d.line((180, 492, w - 180, 492), fill=BROWN, width=4)
        spaced(d, (w / 2, 530), "sunnymansfield.com/giveaway", font("Josefin-700", 30), BROWN, track=0.12, anchor="m")
        return im
    drop((w / 2, 180), "Giveaway", font("Yellowtail", 150), 5, anchor="mm")
    top = days_left_text(ends, today).upper() if today else "WIN A GIFT CARD"
    spaced(d, (w / 2, 290), top, font("Josefin-700", 52), BROWN, track=0.2, anchor="m")
    drop((w / 2, 470), "$50", font("Caslon-700", 230), 6, anchor="mm")
    f = font("Caslon-700", 54)
    y = 610
    for line in ("gift card to a", "Mansfield-area business"):
        drop((w / 2, y), line, f, 3, anchor="ma")
        y += 66
    y += 40
    small = font("Caslon-700", 36)
    for n, text in enumerate(("Subscribe free to the Weekly", f"Do it by {end_txt}", "Every subscriber is entered"), 1):
        d.ellipse((170, y - 4, 222, y + 48), fill=BROWN)
        d.text((196, y + 22), str(n), font=font("Josefin-700", 30), fill=CREAM, anchor="mm")
        d.text((248, y + 4), text, font=small, fill=CREAM)
        y += 84
    d.line((140, 1150, w - 140, 1150), fill=BROWN, width=5)
    spaced(d, (w / 2, 1190), "sunnymansfield.com/giveaway", font("Josefin-700", 40), BROWN, track=0.12, anchor="m")
    spaced(d, (w / 2, 1262), "Free · Ohio, 18+ · No purchase necessary", font("Josefin-700", 17), CREAM, anchor="m")
    return im


def make_giveaway_images(cfg, out, note=print):
    """site/giveaway.jpg (the post picture) and site/giveaway-share.jpg (1200x630, the share picture for giveaway.html)."""
    if not giveaway(cfg):
        return
    try:
        giveaway_post(cfg).save(Path(out) / "giveaway.jpg", quality=88, optimize=True, progressive=False)
        giveaway_post(cfg, size=(1200, 630)).save(Path(out) / "giveaway-share.jpg", quality=88, optimize=True, progressive=False)
    except Exception as exc:
        note(f"Giveaway images: skipped ({exc})")


def giveaway_items(cfg, folder, now, note=print):
    """The countdown posts for quotes.xml: the last two that are due, none before COUNTDOWN_START."""
    from email.utils import format_datetime
    from html import escape as e
    g = giveaway(cfg, now)
    if not g:
        return []
    site = cfg["site_url"].rstrip("/")
    ends = datetime.strptime(g["ends"], "%Y-%m-%d").date()
    day = now.replace(hour=COUNTDOWN_HOUR, minute=0, second=0, microsecond=0)
    if now < day:
        day -= timedelta(days=1)
    due = []
    while len(due) < 2 and day.date() >= COUNTDOWN_START:
        d0 = day.date()
        if d0 <= ends and ((d0 - INVITE_START).days % 2 == 1 or (ends - d0).days < 3):
            due.append(day)
        day -= timedelta(days=1)
    items = []
    end_txt = f"{ends:%b} {ends.day}"
    for when in due:
        key = f"{when:%Y-%m-%d}"
        try:
            giveaway_post(cfg, when.date()).save(folder / f"giveaway-{key}.jpg", quality=88, optimize=True, progressive=False)
        except Exception as exc:
            note(f"Giveaway post: skipped ({exc})")
            continue
        left = days_left_text(ends, when.date())
        hook = {"Last day": "\u23F0 Last day to enter! Subscribe free before midnight for a chance to win",
                "Ends tomorrow": "\u23F3 Ends tomorrow! Subscribe free for a chance to win"}.get(left, f"\u23F3 {left} to win")
        caption = (f"{hook} {g['prize']}! \U0001F381\n\n"
                   f"Every subscriber to the free Sunny Mansfield Weekly on {end_txt} is entered. It's one short email a week "
                   f"with Mansfield's good news, and you can unsubscribe anytime.\n\n"
                   f"\U0001F449 Enter free: {signup_url(cfg, 'countdown')}\n"
                   f"Rules: {site}/giveaway.html (Ohio, 18+, no purchase necessary)\n\n"
                   f"Know someone who'd love it? Send them this post.\n\n{TAGS} #Giveaway")
        image = f"{site}/social/giveaway-{key}.jpg"
        items.append((when, f"""<item><title>{e("Giveaway: " + left)}</title><link>{e(image)}</link>
<guid isPermaLink="false">sunny-giveaway-{key}</guid><pubDate>{format_datetime(when)}</pubDate>
<description>{e(caption)}</description><enclosure url="{e(image)}" type="image/jpeg" length="0"/></item>"""))
    return items


# Bash stopped the twice-a-day quote of the day cards on Facebook on 2026-12-30. The site still shows the quote, and
# quotes.xml still carries the birthday, giveaway and shout-out posts.
QUOTE_POSTS_PAUSED = True


def make_quote_feed(cfg, quote, out, credit, birthdays=(), note=print, shoutouts=()):
    """quotes.xml: a framed quote image twice a day (8 a.m. and 8 p.m. Eastern), ready to post to Facebook.
    Like social.xml, each item's link is the image itself and the caption is in the description.
    The same feed carries birthday posts, so the quote's Facebook Zap posts them too: each approved shout-out
    at 9 a.m. on the birthday, and an invite to send one every other day at noon."""
    from email.utils import format_datetime
    from html import escape as e
    from zoneinfo import ZoneInfo
    site = cfg["site_url"].rstrip("/")
    folder = Path(out) / "social"
    folder.mkdir(parents=True, exist_ok=True)
    items = []
    for q in ([] if QUOTE_POSTS_PAUSED else (quote or {}).get("recent", [])):
        key = q["at"].strftime("%Y-%m-%d-") + ("pm" if q["at"].hour >= 12 else "am")
        try:
            quote_post(q, credit).save(folder / f"quote-{key}.jpg", quality=88, optimize=True, progressive=False)
        except Exception as exc:
            note(f"Quote feed: skipped ({exc})")
            break
        text = q["text"].strip().strip('"\u201c\u201d')
        tags = " ".join(dict.fromkeys(TAGS.split() + [x for x in q.get("tags", "").split() if x.startswith("#")]))
        caption = (f"💬 Mansfield quote of the day\n\n\u201c{text}\u201d" + (f"\n\u2014 {q['author']}" if q.get("author") else "")
                   + f"\n\nMore good news: {site}/\n\n{tags}")
        caption = with_signup(caption, cfg, "quote")
        image = f"{site}/social/quote-{key}.jpg"
        items.append((q["at"], f"""<item><title>{e("Quote of the day: " + text[:80])}</title><link>{e(image)}</link>
<guid isPermaLink="false">sunny-quote-{key}</guid><pubDate>{format_datetime(q["at"])}</pubDate>
<description>{e(caption)}</description><enclosure url="{e(image)}" type="image/jpeg" length="0"/></item>"""))
    items += birthday_items(cfg, list(birthdays), folder, credit, datetime.now(ZoneInfo("America/New_York")), note=note)
    items += giveaway_items(cfg, folder, datetime.now(ZoneInfo("America/New_York")), note=note)
    items += shoutout_items(cfg, list(shoutouts), folder, credit, datetime.now(ZoneInfo("America/New_York")), note=note)
    items.sort(key=lambda x: x[0], reverse=True)
    (Path(out) / "quotes.xml").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>{e(cfg['site_name'])} quote of the day</title><link>{e(site)}/</link>
<description>A Mansfield quote twice a day, birthday shout-outs, ready for Facebook</description>
{"".join(x for _, x in items)}
</channel></rss>""")
    note(f"Quote feed: {quote['text'][:60] if quote else 'no quote'}; {sum(1 for b in birthdays if b.get('today', True))} birthdays today")


# ---- No repeats: remember which story each Facebook slot featured, so the same story isn't posted day after day.
# The build keeps no state of its own, so the record rides along on the live site as /posted.json and each build
# reads it back, adds today's picks and publishes it again. {"link:2026-11-29": "b614e4d539", ...}
REPEAT_DAYS = 7      # a story featured in any slot isn't picked again for this many days
KEEP_DAYS = 30
DAILY_FRESH_DAYS = 4  # the morning post only features stories this new; never the same story twice (old ones kept coming back)
POSTED_CACHE = Path(__file__).resolve().parent / ".posted-cache.json"   # kept between GitHub runs by actions/cache
GENERIC_NAMES = {"", "community", "a neighbor", "neighbor", "anonymous", "anon", "admin", "sunny mansfield", "n/a", "none"}


def posted_history(cfg, sample=False, note=print):
    if sample:
        return {}
    import json
    # A copy kept between runs (actions/cache), so the history survives a run that can't read the live posted.json.
    # Before this, one bad read wiped the record and old stories came back as if never posted.
    cached = {}
    try:
        got = json.loads(POSTED_CACHE.read_text())
        cached = {k: v for k, v in got.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(got, dict) else {}
    except Exception:
        pass
    live = _posted_live(cfg, note)
    return {**live, **cached} if cached else live


def _posted_live(cfg, note=print):
    import json
    site = cfg["site_url"].rstrip("/")
    get = lambda name: urllib.request.urlopen(urllib.request.Request(f"{site}/{name}", headers={"User-Agent": "SunnyMansfieldBuild"}),
                                              timeout=15).read().decode("utf-8", "ignore")
    try:
        got = json.loads(get("posted.json"))
        if isinstance(got, dict):
            note(f"Posted history: {len(got)} recent picks")
            return {k: v for k, v in got.items() if isinstance(k, str) and isinstance(v, str)}
    except Exception as exc:
        note(f"Posted history: none yet ({exc}); reading today's live feeds instead")
    # First run (or posted.json unreachable): rebuild what we can from the feeds that are live right now.
    seed = {}
    for name, slot, rx in (("links.xml", "link", r"sunny-link-(\d{4}-\d\d-\d\d)"), ("social.xml", "daily", r"sunny-daily2-(\d{4}-\d\d-\d\d)")):
        try:
            xml = get(name)
        except Exception:
            continue
        for item in re.findall(r"<item>.*?</item>", xml, re.S):
            d, sid = re.search(rx, item), re.search(r"/s/([0-9a-f]+)\.html", item)
            if d and sid:
                seed[f"{slot}:{d.group(1)}"] = sid.group(1)
    return seed


def recent_ids(posted, day):
    """Story ids featured on the days before `day` (same-day reuse, like the noon story as the 6 p.m. link, is fine)."""
    out = set()
    for k, sid in posted.items():
        try:
            d = date.fromisoformat(k.split(":", 1)[1])
        except (IndexError, ValueError):
            continue
        if day - timedelta(days=REPEAT_DAYS) <= d < day:
            out.add(sid)
    return out


def pinned(posted, slot, day, stories):
    """Today's pick for a slot once it's made, so later builds that day keep the same story (no double posts)."""
    sid = posted.get(f"{slot}:{day:%Y-%m-%d}")
    return next((s for s in stories if s["id"] == sid), None) if sid else None


def remember(posted, slot, day, s):
    if posted is not None and s and s.get("id"):
        posted.setdefault(f"{slot}:{day:%Y-%m-%d}", s["id"])


def save_posted(posted, out):
    import json
    cutoff = date.today() - timedelta(days=KEEP_DAYS)
    keep = {}
    for k, v in sorted(posted.items()):
        try:
            if date.fromisoformat(k.split(":", 1)[1]) >= cutoff:
                keep[k] = v
        except (IndexError, ValueError):
            pass
    (Path(out) / "posted.json").write_text(json.dumps(keep, indent=0))
    try:
        POSTED_CACHE.write_text(json.dumps(keep, indent=0))
    except Exception:
        pass


def pick(stories, *sections, athletes=False):
    pool = [s for s in stories if s["section"] in sections and (not athletes or s.get("athlete") is not None)]
    # Neighbors' own stories with photos first; among those, the one Jev expects to be shared most (insights.py).
    pool.sort(key=lambda s: (not s.get("community"), not s.get("image"), -(s.get("share") or 0)))
    return pool[0] if pool else None


def make_daily_post(cfg, stories, businesses, flyers, funds, listings, out, section_names, ua, credit, page_url, note=print, posted=None):
    """Write site/social/<date>.jpg and social.xml with today's post. It switches over at 8 a.m. Eastern."""
    from datetime import datetime, timedelta
    from email.utils import format_datetime
    from html import escape as e
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("America/New_York"))
    day = (now - timedelta(hours=8)).replace(hour=8, minute=0, second=0, microsecond=0)
    theme, tag = THEMES[day.weekday()]
    site = cfg["site_url"].rstrip("/")
    story_photo = lambda s: load_photo(s.get("image"), ua) if s.get("community") else None
    im = link = title = text = None
    wd = day.weekday()
    if wd == 1:
        biz = next((b for b in businesses if not b.get("sample")), None)
        if biz:
            fake = {"title": biz["name"], "source": biz.get("neighborhood") or ""}
            photo = load_photo(biz.get("image") if (biz.get("image") or "").startswith("https://") else None, ua)
            im = photo_post(fake, "Shop local", photo, credit) if photo else text_post(fake, "Business spotlight", credit, "Shop local!")
            link, title = f"{site}/b/{biz['slug']}.html", biz["name"]
            text = f"{biz['name']}\n\n{teaser(biz['name'], biz.get('what') or '')}".strip()
    elif wd == 2 and flyers:
        f = flyers[0]
        when = f["day"].strftime("%A, %B %-d") if f.get("day") else "coming up"
        fake = {"title": f["title"], "source": f.get("town") or ""}
        photo = load_photo(f.get("image"), ua)
        im = photo_post(fake, f"Event · {when}", photo, credit) if photo else text_post(fake, f"Event · {when}", credit, "Save the date!")
        link, title, text = f"{site}/#events", f["title"], f"\U0001F4C5 {when}\n\n{f['title']}\n\n{teaser(f['title'], f.get('summary') or '')}".strip()
    elif wd == 4:
        # The stories Mansfield actually read most this week (our page counter); the newest five until there are 3.
        read = sorted([s for s in stories if s.get("views_week") and s["section"] != "life"], key=lambda s: -s["views_week"])[:5]
        if len(read) >= 3:
            im = roundup_post([s["title"] for s in read], credit)
            theme, link, title = "Most read this week", f"{site}/", f"The {len(read)} most-read stories this week"
            text = (f"\U0001F4F0 What Mansfield read most this week:\n" + "\n".join(f"{i}. {s['title']}" for i, s in enumerate(read, 1))
                    + "\n\nMissed one? They're all on the site.")
        else:
            top = [s for s in stories if s["section"] != "life" and s.get("date") and s["date"] >= day - timedelta(days=7)][:5]
            if top:
                im = roundup_post([s["title"] for s in top], credit)
                link, title = f"{site}/", "5 good things this week in Mansfield"
                text = "5 good things this week in Richland County:\n" + "\n".join(f"{i}. {s['title']}" for i, s in enumerate(top, 1))
    elif wd == 5 and funds:
        f = funds[0]
        fake = {"title": f["title"], "source": f.get("by") or ""}
        photo = load_photo(f.get("image"), ua)
        im = photo_post(fake, "Fundraiser", photo, credit) if photo else text_post(fake, "Fundraiser", credit, "Lend a hand!")
        link, title = f"{site}/give/{f['id']}.html", f["title"]
        text = f"{f['title']}\n\n{teaser(f['title'], f.get('summary') or '')}\n\nGive if you can, share if you can't.".replace("\n\n\n\n", "\n\n")
    shout = None
    posted = {} if posted is None else posted
    today_pick = pinned(posted, "daily", day.date(), stories)
    # Only new stories, and never one the morning post (or any slot) already featured: no fallback to old ones.
    # If nothing new fits, the general picker below takes any fresh story; with none at all, there's no post today.
    featured = {sid for k, sid in posted.items() if k != f"daily:{day:%Y-%m-%d}"}
    age = lambda x, days: x.get("date") is not None and day - timedelta(days=days) <= x["date"] <= now
    pool = [x for x in stories if x["id"] not in featured and age(x, DAILY_FRESH_DAYS)]
    if im is None and wd == 0:
        # Neighbor shout-out: the most-read story a neighbor posted through the site this week, thanking them by name.
        mine = [x for x in stories if x["id"] not in featured and age(x, 7) and x.get("community") and x.get("views_week") and x["section"] != "life"]
        shout = max(mine, key=lambda x: x["views_week"]) if mine else None
        if today_pick:
            shout = today_pick if today_pick.get("community") else None
    if im is None:
        s = today_pick or shout or {0: pick(pool, "hoods", "good"), 3: pick(pool, "sports", athletes=True) or pick(pool, "sports"),
             6: pick(pool, "good", "biz", "seniors")}.get(wd) or pick(pool, "good", "hoods", "biz", "seniors", "sports") or next((x for x in pool if x["section"] != "life"), None)
        if s is None:
            note(f"Daily post: no new story from the last {DAILY_FRESH_DAYS} days that hasn't been posted, so no post today")
            return
        remember(posted, "daily", day.date(), s)
        photo = story_photo(s)
        section = section_names.get(s["section"], "Good News")
        im = photo_post(s, section, photo, credit) if photo else text_post(s, section, credit)
        link, title = page_url(s), s["title"]
        text = f"{s['title']}\n\n{teaser(s['title'], story_text(s))}".strip()
        if s is shout:
            theme = "Neighbor shout-out"
            who = (s.get("source") or "").strip()
            who = "neighbor" if who.lower() in GENERIC_NAMES else who   # no "Thank you, Community!"
            text = (f"\U0001F49B Thank you, {who}! Your post was the most-read neighbor story on Sunny Mansfield this week.\n\n"
                    + text + "\n\nGot good news? Share it at sunnymansfield.com/submit.html")
    folder = Path(out) / "social"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{day:%Y-%m-%d}.jpg"
    im.save(folder / name, quality=86, optimize=True, progressive=False)
    image = f"{site}/social/{name}"
    caption = with_signup(f"{theme} ☀️\n👉 Full story: {fb_link(link, 'daily')}\n\n{text}\n\n{TAGS} {tag}", cfg, "daily")
    milestone = milestone_item(cfg, folder, credit, day, e, format_datetime, note)
    (Path(out) / "social.xml").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>{e(cfg['site_name'])} daily post</title>
<link>{e(site)}/</link><description>One ready-made post a day for Facebook and Instagram</description>
<item><title>{e(theme + ': ' + title)}</title><link>{e(image)}</link><guid isPermaLink="false">sunny-daily2-{day:%Y-%m-%d}</guid>
<pubDate>{format_datetime(day)}</pubDate><description>{e(caption)}</description>
<enclosure url="{e(image)}" type="image/jpeg" length="0"/></item>{milestone}
</channel></rss>""")
    note(f"Daily post: {theme} - {title}")


MILESTONES = [25000, 50000, 100000, 250000, 500000, 1000000]  # Bash: only thank people for really big numbers


FB_MILESTONES = [200000, 250000, 500000, 1000000, 2500000, 5000000]   # Facebook Page views, last 28 days


def short_number(n):
    return f"{n // 1000000}M" if n >= 1000000 and n % 1000000 == 0 else (f"{n / 1000000:g}M" if n >= 1000000 else f"{n // 1000}K")


def fb_milestone_images(folder, credit):
    """Ready-made thank-you images for big Facebook view milestones (social/fb-milestone-<n>.jpg). They're only
    published here; tools/fb_milestone.py posts one after Bash approves it with the FB_MILESTONE_OK variable."""
    for m in FB_MILESTONES:
        f = Path(folder) / f"fb-milestone-{m}.jpg"
        if not f.exists():
            title = ("200K views in our first month. And we're just getting started!" if m == 200000
                     else f"{short_number(m)} views on Facebook. Thank you, Mansfield!")
            text_post({"title": title, "source": ""}, "Sunny Mansfield", credit, "Thank you!").save(f, quality=86, optimize=True, progressive=False)


def milestone_item(cfg, folder, credit, day, e, format_datetime, note=print):
    """A thank-you post when the 30-day page views pass a milestone. Its guid is fixed per milestone, so the
    Zapier RSS trigger posts each one only once, ever (even if the count dips and climbs back)."""
    fb_milestone_images(folder, credit)
    total = cfg.get("reach_total30") or 0
    passed = [m for m in MILESTONES if total >= m]
    if not passed:
        return ""
    m = passed[-1]
    site = cfg["site_url"].rstrip("/")
    name = f"milestone-{m}.jpg"
    if not (Path(folder) / name).exists():
        text_post({"title": f"{m:,} page views in 30 days", "source": ""}, "Thank you, Mansfield", credit, "Thank you!").save(
            Path(folder) / name, quality=86, optimize=True, progressive=False)
    image = f"{site}/social/{name}"
    caption = (f"\u2600\ufe0f Thank you, Mansfield!\n\nYou helped Sunny Mansfield pass {m:,} page views in the last 30 days. "
               f"Every share, every story you send in and every neighbor you tag is how good news gets around.\n\n"
               f"\U0001F449 See what everyone's reading: {fb_link(site + '/', 'milestone')}\n\n{TAGS} #GoodNews")
    note(f"Milestone post: {m:,} views")
    return (f'\n<item><title>{e(f"Thank you, Mansfield: {m:,} page views")}</title><link>{e(image)}</link>'
            f'<guid isPermaLink="false">sunny-milestone-30d-{m}</guid><pubDate>{format_datetime(day)}</pubDate>'
            f'<description>{e(caption)}</description><enclosure url="{e(image)}" type="image/jpeg" length="0"/></item>')


def make_top_story_feed(cfg, stories, out, page_url, note=print, posted=None):
    """top.xml: the single best new story each day, switching over at noon Eastern. Kept to one post a day
    so the Page stays inside Zapier's free plan alongside the daily post."""
    from datetime import datetime, timedelta
    from email.utils import format_datetime
    from html import escape as e
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("America/New_York"))
    noon = (now - timedelta(hours=12)).replace(hour=12, minute=0, second=0, microsecond=0)
    fresh = [s for s in stories if s.get("post_image") and s["section"] != "life"
             and noon - timedelta(hours=36) <= s["date"] <= noon]
    posted = {} if posted is None else posted
    recent = recent_ids(posted, noon.date())
    fresh = [s for s in fresh if s["id"] not in recent]   # nothing featured in the last week
    fresh.sort(key=lambda s: (not s.get("community"), not s.get("image"), -(s.get("share") or 0), -s["date"].timestamp()))
    top_pick = pinned(posted, "top", noon.date(), stories)
    if top_pick and top_pick.get("post_image"):
        fresh = [top_pick] + [s for s in fresh if s is not top_pick]
    site = cfg["site_url"].rstrip("/")
    item = ""
    if fresh:
        s = fresh[0]
        remember(posted, "top", noon.date(), s)
        link, image = page_url(s), f"{site}/{s['post_image']}"
        cta = photo_cta(s) if s.get("community") else "\U0001F449 Read more:"
        caption = fb_caption(s["title"], story_text(s), link, "#SunnyMansfield #MansfieldOhio #GoodNews", cta, campaign="top")
        caption = with_signup(caption, cfg, "top")
        item = (f"<item><title>{e(s['title'])}</title><link>{e(image)}</link><guid isPermaLink=\"false\">sunny-top2-{s['id']}</guid>"
                f"<pubDate>{format_datetime(noon)}</pubDate><description>{e(caption)}</description>"
                f"<enclosure url=\"{e(image)}\" type=\"image/jpeg\" length=\"0\"/>"
                f"</item>")
        note(f"Top story: {s['title']}")
    # links.xml: the same top story as a link-card post (Facebook shows the page's preview with a tap-through),
    # posted at 6 p.m. Eastern so it doesn't crowd the photo posts. The item's link is the story page itself.
    evening = noon.replace(hour=18)
    card = ""
    # Trending now: the story with the most views today (our page counter, at least 5), else the day's top story.
    # A story already featured in the last week can't be "trending" again (that's what kept reposting one story).
    hot = max((s for s in stories if s.get("views_today", 0) >= 5 and s["section"] != "life" and s["id"] not in recent),
              key=lambda s: s["views_today"], default=None)
    link_pick = pinned(posted, "link", evening.date(), stories)
    if link_pick:
        hot = link_pick if link_pick.get("views_today", 0) >= 5 else None
        fresh = [link_pick] + [s for s in fresh if s is not link_pick]
    nl_page = ((cfg.get("newsletter") or {}).get("page") or "").rstrip("/")
    if nl_page and evening.weekday() == 3 and now >= evening:
        # Thursday: the evening link post points to this week's newsletter edition instead of the day's top story.
        message = ("\U0001F4EC This week's Sunny Mansfield newsletter is out: the best good news, events and things to do "
                   "in Mansfield and Richland County.\n\nRead it, and get next week's free in your inbox every Thursday \U0001F447")
        card = (f"<item><title>{e('This week in Mansfield: the Sunny Mansfield newsletter')}</title>"
                f"<link>{e(nl_page + '/?utm_source=facebook&utm_medium=social&utm_campaign=thursday-edition')}</link>"
                f"<guid isPermaLink=\"false\">sunny-newsletter-{evening:%Y-%m-%d}</guid><pubDate>{format_datetime(evening)}</pubDate>"
                f"<description>{e(message)}</description></item>")
    elif (hot or fresh) and now >= evening:
        s = hot or fresh[0]
        remember(posted, "link", evening.date(), s)
        summary = teaser(s["title"], story_text(s), 200)
        lead = "\U0001F525 Trending in Mansfield today: " if hot else "☀️ "
        signup = signup_url(cfg, "link-post")
        message = (f"{lead}{s['title']}" + (f"\n\n{summary}" if summary else "")
                   + (f"\n\n{signup_text(cfg, 'weekend' if evening.weekday() == 4 else 'link-post')} {signup}" if signup else "")
                   + (f"\nRules: {cfg['site_url'].rstrip('/')}/giveaway.html" if signup and giveaway(cfg) else "") + "\n\nTap below for the full story 👇")
        card = (f"<item><title>{e(s['title'])}</title><link>{e(fb_link(page_url(s), 'link-post'))}</link>"
                f"<guid isPermaLink=\"false\">sunny-link-{evening:%Y-%m-%d}</guid><pubDate>{format_datetime(evening)}</pubDate>"
                f"<description>{e(message)}</description></item>")
    (Path(out) / "links.xml").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>{e(cfg['site_name'])} link post</title>
<link>{e(site)}/</link><description>The day's top story as a Facebook link post</description>{card}</channel></rss>""")
    (Path(out) / "top.xml").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>{e(cfg['site_name'])} top story</title>
<link>{e(site)}/</link><description>The best new story each day, for Facebook</description>{item}</channel></rss>""")


def make_community_feed(cfg, stories, flyers, funds, businesses, out, page_url, ua, credit, note=print):
    """community.xml: everything people post through the site (stories, athlete spotlights, event flyers,
    fundraisers and business spotlights), each with a framed image, for posting to the Facebook Page."""
    from datetime import datetime, timezone
    from email.utils import format_datetime
    from html import escape as e
    site = cfg["site_url"].rstrip("/")
    folder = Path(out) / "p"
    folder.mkdir(parents=True, exist_ok=True)
    tags = "#SunnyMansfield #MansfieldOhio #RichlandCounty"
    items = []
    extra = {}  # gid -> (section, gallery photo URLs), read by fb_post.py's growth automations

    def framed(key, title, by, label, image, script):
        path = folder / f"c-{key}.jpg"
        photo = load_photo(image, ua)
        fake = {"title": title, "source": by}
        im = photo_post(fake, label, photo, credit) if photo else text_post(fake, label, credit, script)
        im.save(path, quality=86, optimize=True, progressive=False)
        return f"{site}/p/{path.name}"

    import insights
    peak = cfg.get("facebook_peak_hours") or []  # the most shareable stories (Jev's score) wait for the next peak hour
    videos = []  # neighbors' video stories go out as link posts to the video itself, so Facebook shows it playing
    for s in stories:
        clip = s.get("fb_video") or (f"https://www.youtube.com/watch?v={s['video']}" if s.get("video") else "")
        if s.get("community") and clip:
            link = page_url(s)
            videos.append((insights.post_time(s, peak), f"v-{s['id']}", s["title"], clip,
                           fb_caption(s["title"], story_text(s), link, tags, "\U0001F449 Full story:", campaign="community-video")))
            continue
        if s.get("community") and s.get("post_image"):
            link = page_url(s)
            items.append((insights.post_time(s, peak), f"c-{s['id']}", s["title"], link, f"{site}/{s['post_image']}",
                          fb_caption(s["title"], story_text(s), link, tags, photo_cta(s), campaign="community")))
            # For the growth automations in fb_post.py: the section (#8 sports fast-track) and the story's own photos (#7 albums)
            extra[f"c-{s['id']}"] = (s.get("section") or "",
                                     [p if p.startswith("http") else f"{site}/{p.lstrip('/')}" for p in (s.get("gallery") or [])])
    for f in flyers:
        when = f["day"].strftime("%A, %B %-d") if f.get("day") else "Coming up"
        img = framed(f"f{f['id']}", f["title"], f.get("town") or "", f"Event · {when}", f.get("image"), "Save the date!")
        items.append((f["date"], f"f-{f['id']}", f["title"], f"{site}/e/{f['id']}.html", img,
                      fb_caption(f["title"], f.get("summary") or "", f"{site}/e/{f['id']}.html", f"{tags} #ThingsToDoMansfield",
                                 "\U0001F449 Details:", lead=f"\U0001F4C5 {when}", campaign="event")))
    for f in funds:
        link = f"{site}/give/{f['id']}.html"
        img = framed(f"d{f['id']}", f["title"], f.get("by") or "", "Fundraiser", f.get("image"), "Lend a hand!")
        give = f"\n\nGive here: {f['link']}" if f.get("link") else ""
        items.append((f["date"], f"d-{f['id']}", f["title"], link, img,
                      fb_caption(f["title"], f.get("summary") or "", link,
                                 f"{give.strip()}\n\nGive if you can, share if you can't.\n\n{tags} #GiveLocal".lstrip(),
                                 "\U0001F449 Read more:", lead="\U0001F49B Neighbors helping neighbors", campaign="fundraiser")))
    for b in businesses:
        if b.get("community"):  # spotlights sent in through the site
            link = f"{site}/b/{b['slug']}.html"
            img = framed(f"b{b['slug']}", b["name"], b.get("neighborhood") or "", "Business spotlight",
                         b.get("image") if (b.get("image") or "").startswith("https://") else None, "Shop local!")
            items.append((b.get("date") or datetime.now(timezone.utc), f"b-{b['slug']}", b["name"], link, img,
                          fb_caption(b["name"], b.get("what") or "", link, f"{tags} #ShopLocal",
                                     "\U0001F449 Read more:", lead="\U0001F6CD Shop local", campaign="spotlight")))
    items.sort(key=lambda x: x[0], reverse=True)
    body = "".join(
        f"<item><title>{e(t)}</title><link>{e(img)}</link><guid isPermaLink=\"false\">sunny2-{gid}</guid>"
        f"<pubDate>{format_datetime(d)}</pubDate><description>{e(with_signup(cap, cfg, 'community'))}</description>"
        f"<enclosure url=\"{e(img)}\" type=\"image/jpeg\" length=\"0\"/>"
        + (f"<category>{e(extra[gid][0])}</category>" if gid in extra and extra[gid][0] else "")
        + (f"<gallery>{e(' '.join(extra[gid][1][:9]))}</gallery>" if gid in extra and len(extra[gid][1]) >= 3 else "")
        + "</item>"
        for d, gid, t, link, img, cap in items[:30])
    (Path(out) / "community.xml").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>{e(cfg['site_name'])}: posted by neighbors</title>
<link>{e(site)}/</link><description>Everything posted through Sunny Mansfield, for the Facebook Page</description>{body}</channel></rss>""")
    videos.sort(key=lambda x: x[0], reverse=True)
    body = "".join(
        f"<item><title>{e(t)}</title><link>{e(clip)}</link><guid isPermaLink=\"false\">sunny-video-{gid}</guid>"
        f"<pubDate>{format_datetime(d)}</pubDate><description>{e(with_signup(cap, cfg, 'community'))}</description></item>"
        for d, gid, t, clip, cap in videos[:30])
    (Path(out) / "videos.xml").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>{e(cfg['site_name'])}: neighbors' videos</title>
<link>{e(site)}/</link><description>Video stories posted through Sunny Mansfield, as Facebook link posts to the video</description>{body}</channel></rss>""")
    note(f"Community feed: {len(items)} posts, {len(videos)} videos")


# ---- Daily series for the Facebook Page: Adopt-a-Paw (dog of the day) and Home of the day ----
SERIES_SLOTS = [  # key, hour (Eastern), label on the image, script word, hashtag, page, weekly ask day (Monday = 0)
    ("pets", 10, "Dog of the day", "Adopt-a-Paw!", "#AdoptAPaw #AdoptDontShop", "pets.html", 6),
    ("homes", 12, "Home of the day", "Home sweet home!", "#MansfieldHomes", "homes.html", None),
    ("scent", 14, "Scent of the day", "Shop local!", "#ShopLocal #ShopSmall #SoyCandles", "shop.html#scent-of-the-day", None),
    ("shopcall", 16, "Shop Local", "Calling local makers!", "#ShopLocal #ShopSmall #MansfieldMakers", "shop.html", None),
    ("services", 11, "Ofgeneration LLC", "Made in Mansfield!", "#MansfieldBusiness #SmallBusiness #ShopLocal", "design.html", None),
]
SHOPCALL_EMAIL = "hello@sunnymansfield.com"
# First day each newer slot may post. series.xml looks back 3 days so a missed run still posts, and an RSS Zap
# posts every item it hasn't seen, so without this a new slot's first build would post the 2 days before launch too.
SERIES_START = {"scent": "2026-12-01", "shopcall": "2026-12-02", "services": "2026-12-07"}
# Slots that stay off Facebook for now (the site still shows them). Bash paused the daily scent post on 2026-12-21,
# and stopped the dog of the day cards (and their Sunday adoption-story ask) on 2026-12-30.
SERIES_PAUSED = {"scent", "pets"}
# One-day skips: (slot, date). Bash turned off the 11 a.m. Ofgeneration services post for 2026-12-30 only.
SERIES_SKIP = {("services", "2026-12-30")}
# 11 a.m. services post: one of these a day, in turn. Each image shows our own work (assets/services/): Sunny Mansfield, Drop Table, Tally and SPARK Digital.
# (key, image, label on the image, headline, link page, opening line, middle of the caption)
SERVICES_POSTS = [
    ("website", "website.jpg", "Website redesigns", "Customers check your website before they visit. Make it count.", "design.html",
     "\U0001F4BB Is your website working as hard as you do?",
     "Hours, address, menu and phone number right where people look. Fast on phones. Easy to update. Set up so Google can find you.\n\n"
     "Ofgeneration LLC, the Mansfield company behind Sunny Mansfield, builds and redesigns websites for Richland County businesses. "
     "This site is our work."),
    ("branding", "branding.jpg", "Logos and branding", "A logo your neighbors remember.", "design.html",
     "\U0001F3A8 New business, or ready for a fresh look?",
     "We design logos, colors and fonts that work everywhere: your sign, your shirts, your menu and your website. "
     "You get every file you need and a one-page guide so it all matches.\n\nThe Sunny Mansfield logo is ours, made right here in Mansfield."),
    ("social", "social.jpg", "Social media graphics", "Look sharp in every feed.", "design.html",
     "\U0001F4F1 Posting on Facebook and Instagram?",
     "We make profile pictures, cover photos, post templates and event flyers sized right for each platform, "
     "so your business looks its best every time you post.\n\nEvery graphic on the Sunny Mansfield Page is our work."),
    ("droptable", "droptable.jpg", "Our work", "Drop Table: a free coding course, built from scratch.", "design.html",
     "\U0001F45F Meet Drop Table, one of ours.",
     "Drop Table is a free website that teaches coding through Big Face, a kid working shifts at a rare sneaker shop. "
     "Ofgeneration LLC built the whole thing: the site, the story, the characters and the look, and it works great on a phone.\n\n"
     "Your business deserves that kind of care too. Websites, logos and graphics for Richland County businesses."),
    ("work", "work.jpg", "Our work", "Websites for teachers, students and small businesses.", "design.html",
     "\U0001F6E0\uFE0F A few more websites we've built.",
     "Tally, a grading helper for teachers, and SPARK Digital, a year-round platform for high school students. "
     "Different audiences, different looks, each one designed to fit the people who use it.\n\n"
     "Next could be yours. Ofgeneration LLC designs websites, logos and social graphics for Richland County businesses."),
    ("featured", "featured.jpg", "Featured business", "Put your business first, all week.", "businesses.html",
     "\u2B50 Want more neighbors to find your business?",
     "Our Featured business spot puts you first in the front page's Local Business shelf and at the top of the Businesses page, "
     "marked Sponsored. It's $25 a week.\n\n\U0001F4E7 Email hello@sunnymansfield.com to book a week. "
     "Need a logo or photos for it? We can help with that too."),
]


def services_pick(day):
    return SERVICES_POSTS[(day.toordinal() - 739957) % len(SERVICES_POSTS)]  # 739957 = Dec 7 2026, so the website post goes first
SERIES_ASKS = {
    "pets": ("Adopted a shelter dog?", "Adopted a dog from the Richland County Dog Shelter? We'd love to share your adoption story. Send us a photo and a few lines about how they're doing."),
}


def dog_post(dog, photo, credit):
    fake = {"title": f"Meet {dog['name']}", "source": dog.get("breed") or "Richland County Dog Shelter"}
    if photo is None:
        return text_post(fake, "Dog of the day", credit, "Adopt-a-Paw!")
    label = " · ".join(x for x in ("Dog of the day", dog.get("age"), dog.get("sex")) if x)
    return photo_post({**fake, "source": "Richland County Dog Shelter"}, label, photo, credit)


def home_post(h, photo, credit):
    """Price first: the price is the headline, the kind, beds, baths and town sit above it."""
    label = f"{h.get('kind') or 'Home'} · {h['facts']}"[:46]
    fake = {"title": h["price_label"], "source": h["title"][:60]}
    if photo is not None:
        return photo_post({**fake, "source": h.get("by") or "the owner"}, label, photo, credit)
    return text_post(fake, label, credit, "Home sweet home!")


def series_pick(pool, day, at):
    """Something new since yesterday's slot when there is one (so it posts once, the day it arrives); otherwise go
    round the recent ones, each at most once a week."""
    fresh = [s for s in pool if at - timedelta(days=1) < s["date"] <= at]
    if fresh:
        return max(fresh, key=lambda s: s["date"])
    pool = sorted((s for s in pool if s["date"] <= at), key=lambda s: s["id"])
    if not pool:
        return None
    n = day.toordinal()
    if len(pool) < 7 and n % 7 >= len(pool):
        return None
    return pool[n % len(pool)]


def make_series_feed(cfg, series, dogs, out, page_url, ua, credit, dog_of_the_day, note=print, homes=(), scent=None):
    """series.xml: daily posts for the Facebook Page: the shelter's dog of the day (with its photo) at 10 a.m.,
    a home listed on the site at noon, our own design services (and the Featured business spot) at 11 a.m., Shop Local's
    scent of the day at 2 p.m., and every other day at 4 p.m. a flyer inviting local online stores to be featured on Shop Local (Eastern). A series with nothing to share skips the day, and asks
    people to send something in once a week instead. Like social.xml, each item's link is the framed image."""
    from datetime import datetime, timedelta
    from email.utils import format_datetime
    from html import escape as e
    from zoneinfo import ZoneInfo
    try:
        site = cfg["site_url"].rstrip("/")
        folder = Path(out) / "social"
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.now(ZoneInfo("America/New_York"))
        items = []
        for back in range(3):  # today and the two days before, so a missed run still gets posted
            day = (now - timedelta(days=back)).date()
            for key, hour, label, script, tag, page, ask_day in SERIES_SLOTS:
                at = datetime(day.year, day.month, day.day, hour, tzinfo=now.tzinfo)
                if (at > now or key in SERIES_PAUSED or f"{day:%Y-%m-%d}" < SERIES_START.get(key, "")
                        or (key, f"{day:%Y-%m-%d}") in SERIES_SKIP):
                    continue
                name = f"series-{key}-{day:%Y-%m-%d}.jpg"
                im = title = text = link = None
                if key == "pets" and dogs:
                    d = dog_of_the_day(dogs, day)
                    photo = load_photo(d.get("big"), ua)
                    if photo is None or min(photo.size) < 400:
                        note(f"Series feed: no usable photo for {d['name']} on {day}, so no dog post that day")
                        continue  # never post a dog without its photo
                    im = dog_post(d, photo, credit)
                    line = " · ".join(x for x in (d.get("age"), d.get("sex"), d.get("breed")) if x)
                    title, link = f"Dog of the day: {d['name']}", d["url"]
                    others = len(dogs) - 1
                    more = f", plus {others} more dog{'s' if others != 1 else ''} waiting at the shelter" if others > 0 else ""
                    text = (f"🐾 Meet {d['name']}{more}.\n👉 See them all: {fb_link(f'{site}/{page}', 'dog-of-the-day')}"
                            + (f"\n\n{d['name']}: {line}" if line else "")
                            + f"\n\n{d['name']} is waiting at the Richland County Dog Shelter for a family. "
                            f"Can't adopt? A share might reach the right home.")
                elif key == "scent":
                    sc = scent(day) if scent else None
                    if not sc:
                        continue
                    photo = load_photo(sc.get("image") + ("&" if "?" in sc.get("image", "") else "?") + "width=1200" if sc.get("image") else "", ua)
                    if photo is None:
                        note(f"Series feed: no photo for the scent of the day ({sc['name']}) on {day}, so no scent post that day")
                        continue
                    who = f"{sc['shop']}, {sc['maker_line']}" if sc.get("maker_line") else sc["shop"]
                    im = photo_post({"title": sc["name"], "source": sc["shop"]}, label, photo, credit)
                    title, link = f"Scent of the day: {sc['name']}", sc["url"]
                    text = (f"🕯️ Scent of the day: {sc['name']}\n\n" + (f"{sc['note']}\n\n" if sc.get("note") else "")
                            + f"From {who}.\n{sc['options']}\n\n👉 Get it here: {fb_link(link, 'scent-of-the-day')}"
                            + f"\nA new scent every day on Shop Local: {fb_link(f'{site}/shop.html', 'scent-of-the-day')}")
                elif key == "services":
                    sk, img, sl, head, pg, lead, body = services_pick(day)
                    try:
                        photo = Image.open(HERE / "assets" / "services" / img)
                    except OSError:
                        note(f"Series feed: services image {img} is missing, so no services post on {day}")
                        continue
                    im = photo_post({"title": head, "source": "Ofgeneration LLC"}, f"{label} \u00b7 {sl}", photo, credit)
                    title, link = f"{sl}: {head}", f"{site}/{pg}"
                    more = f"{site}/design.html"
                    text = (f"{lead}\n\n{body}\n\n\U0001F449 {dict(featured='Book it', website='Free look at your site and a quote').get(sk, 'Get a free quote')}: "
                            f"{fb_link(link, 'services-' + sk)}"
                            + (f"\nWebsites, logos and social graphics: {fb_link(more, 'services-' + sk)}" if pg != "design.html" else "")
                            + "\n\nKnow a local business that could use a hand? Tag them or share this post!")
                elif key == "shopcall":
                    if day.toordinal() % 2:
                        continue  # every other day
                    im = text_post({"title": "Have a local online store? Let us show it off.", "source": ""}, label, credit, script)
                    title, link = "Have a local online store? Let us show it off.", f"{site}/shop.html"
                    text = ("🛍️ Calling local makers! Do you sell online from Mansfield or Richland County, or are you a local who makes "
                            "something great? We'd love to feature your store on Sunny Mansfield's Shop Local page, for free.\n\n"
                            f"📧 Email {SHOPCALL_EMAIL} with your store link. Your products show up on their own, and neighbors "
                            f"buy straight from you.\n\n👉 See Shop Local: {fb_link(link, 'shop-call')}\n\n"
                            "Know a local maker who should be on here? Tag them below or share this post!")
                elif key == "homes":
                    h = series_pick(list(homes), day, at)
                    if h:
                        im = home_post(h, load_photo(h.get("image"), ua), credit)
                        title, link = f"{h['price_label']}: {h['title']}", h["url"]
                        text = (f"🏡 {h.get('kind') or 'Home'}: {h['price_label']}\n{h['facts']}\n\n{h['title']}"
                                f"\n\n👉 Photos and details: {fb_link(link, 'home-of-the-day')}\nMore homes: {fb_link(f'{site}/{page}', 'home-of-the-day')}")
                else:
                    s = series_pick(series.get(key) or [], day, at)
                    if s:
                        im = text_post(s, label, credit, script)
                        title, link = s["title"], page_url(s)
                        text = f"{script} {s['title']}. {s.get('summary') or ''}".strip() + f"\n\nRead more: {fb_link(link, key)}\nMore {label}: {fb_link(f'{site}/{page}', key)}"
                    elif ask_day is not None and day.weekday() == ask_day:
                        head, body = SERIES_ASKS[key]
                        im = text_post({"title": head, "source": ""}, label, credit, script)
                        title, link = head, f"{site}/submit.html"
                        text = f"{body}\n\nSend it in: {link}"
                if im is None:
                    continue
                im.save(folder / name, quality=86, optimize=True, progressive=False)
                image = f"{site}/social/{name}"
                caption = with_signup(f"{text}\n\n{TAGS} {tag}", cfg, key)
                items.append((at, f"""<item><title>{e(title)}</title><link>{e(image)}</link>
<guid isPermaLink="false">sunny-series-{key}-{day:%Y-%m-%d}</guid><pubDate>{format_datetime(at)}</pubDate>
<description>{e(caption)}</description><enclosure url="{e(image)}" type="image/jpeg" length="0"/></item>"""))
        items.sort(key=lambda x: x[0], reverse=True)
        (Path(out) / "series.xml").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>{e(cfg['site_name'])} daily series</title><link>{e(site)}/</link>
<description>Dog of the day, home of the day, our design services, scent of the day and Shop Local invites, ready for Facebook</description>
{"".join(x for _, x in items)}
</channel></rss>""")
        note(f"Series feed: {len(items)} posts in the last 3 days")
    except Exception as exc:  # the site still builds if a post image fails
        note(f"Series feed: skipped ({exc})")


def fill_enclosure_lengths(out, site):
    """Give each enclosure its real file size. Some RSS readers, Zapier among them, skip enclosures with length 0."""
    import re
    site = site.rstrip("/")
    for name in ("social.xml", "community.xml", "top.xml", "quotes.xml", "series.xml", "feed.xml"):
        path = Path(out) / name
        if not path.exists():
            continue
        def size(m):
            local = Path(out) / m.group(1)[len(site) + 1:] if m.group(1).startswith(site + "/") else None
            n = local.stat().st_size if local and local.exists() else 0
            return f'<enclosure url="{m.group(1)}" type="image/jpeg" length="{n}"/>'
        path.write_text(re.sub(r'<enclosure url="([^"]+)" type="image/jpeg" length="0"/>', size, path.read_text()))


def watch_image(title, host, photo=None, credit="sunnymansfield.com"):
    """Facebook link preview for a Watch Mansfield video (1200x630): the video's picture in the same frame as the site,
    with a Play button, the orange WATCH MANSFIELD tag, the title, and the orange timer bar along the bottom."""
    from PIL import ImageChops, ImageFilter
    ww, hh = 1200, 630
    im = Image.new("RGB", (ww, hh), (20, 20, 20))
    if photo:
        im.paste(ImageOps.fit(ImageOps.exif_transpose(photo).convert("RGB"), (ww, hh), centering=(0.5, 0.45)))
    else:  # no picture: the site's dark card with an orange glow
        glow = Image.new("L", (ww, hh), 0)
        ImageDraw.Draw(glow).ellipse((620, -260, 1320, 440), fill=150)
        im = Image.composite(Image.new("RGB", (ww, hh), ORANGE), im, glow.filter(ImageFilter.GaussianBlur(120)))
    # darken toward the bottom so the white title always reads
    ramp = Image.linear_gradient("L").resize((ww, hh))
    shade = ramp.point(lambda v: int(min(235, max(0, v - 40) * 1.45)))  # bottom: up to ~92% black under the title
    top = ramp.point(lambda v: int(max(0, 140 - v * 1.6)))  # top: a light shade behind the play button and name
    im = Image.composite(Image.new("RGB", (ww, hh), (0, 0, 0)), im, ImageChops.lighter(shade, top))
    d = ImageDraw.Draw(im)
    white = (255, 255, 255)
    d.ellipse((56, 56, 152, 152), fill=ORANGE)
    d.polygon([(93, 80), (93, 128), (133, 104)], fill=white)
    spaced(d, (ww - 56, 70), "Sunny Mansfield", font("Josefin-700", 22), white, track=0.2, anchor="r")
    f, lines = headline(d, title, ww - 112, (64, 58, 52, 46, 42), 3)
    step = round(f.size * 1.16)
    meta_y = hh - 74
    y = meta_y - 22 - step * len(lines)
    for line in lines:
        d.text((56, y), line, font=f, fill=white)
        y += step
    tag = font("Josefin-700", 22)
    ty = meta_y - 22 - step * len(lines) - 58
    tw = spaced(d, (0, -100), "Watch Mansfield", tag, white, track=0.16)  # measure off-canvas
    d.rectangle((56, ty, 56 + tw + 28, ty + 40), fill=ORANGE)
    spaced(d, (70, ty + 10), "Watch Mansfield", tag, white, track=0.16)
    meta = f"{host}  ·  {credit}" if host else credit
    spaced(d, (56, meta_y), meta, font("Josefin-700", 18), (225, 225, 225), track=0.12)
    d.rectangle((0, hh - 10, ww * 0.62, hh), fill=ORANGE)
    return im
