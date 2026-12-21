#!/usr/bin/env python3
"""Build the positive-news site.

Reads the RSS feeds in config.json, keeps only uplifting local stories,
sorts them into sections, and writes a static site to --out:
  index.html     the front page (all sections, tab filter)
  s/<id>.html    one share page per story (Open Graph tags for Facebook)
  feed.xml       RSS feed people can subscribe to

We only republish the headline, a short summary, and a link back to the
original article. Full articles are never copied.

  python3 build.py                  # live feeds -> ./site
  python3 build.py --sample         # sample_stories.json -> ./site (preview)
"""
import argparse
import csv
import io
import email.utils
import hashlib
import html
import functools
import json
import base64
import os
import re
import unicodedata
import shutil
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import push  # web push alerts (push.py)
import bestof  # Best of Mansfield voting page (bestof.py)
import polls  # weekly community poll (polls.py, polls.json)
import jev  # TypeSafe's Jev model: judges feed stories, with the word lists as backup (jev.py)
import insights  # Jev's share score, sponsor and story leads, and topics for every story (insights.py)

HERE = Path(__file__).resolve().parent

SECTIONS = [
    ("good", "Good News"),
    ("sports", "Sports"),
    ("students", "Student Voices"),
    ("hoods", "Neighborhoods"),
    ("biz", "Local Business"),
    ("sales", "Garage Sales"),
    ("seniors", "Seniors"),
]
SECTION_NAMES = {**dict(SECTIONS), "life": "Celebrations of Life"}  # life: its own page (celebrations.html), not a front page shelf

# A story with any of these words is dropped, however upbeat the rest is.
# These are the backup when Jev (jev.py) can't answer. Whole words where a short word hides inside longer ones:
# "meth" in "something", "dies" in "studies", "trial" in "industrial", "kill" in "skills", "gun" in "begun".
NEGATIVE = r"""shoot|shot|killed|\bkill|murder|homicide|stabb|dead\b|death|died|\bdies\b|fatal|crash|
wreck|arrest|charged|indict|sentenc|convict|prison|jail|inmate|police|sheriff|deputies|
assault|\brap(e|ed|es|ist)\b|abuse|theft|stolen|robber|burglar|overdose|drug|fentanyl|\bmeth\b|fire\b|blaze|
lawsuit|sued|lawsuit|layoff|laid off|closing|closes|closure|shut down|bankrupt|missing|injur|
victim|weapon|\bguns?\b|\btrials?\b|guilty|scam|fraud|evict|warning|threat|lockdown|outage|crime|
investigat|suspect|accident|hospitalized|emergency|traffic impact|detour|lane restriction|road closure"""

# A story needs at least one of these to count as good news.
POSITIVE = r"""celebrat|award|honor|win\b|wins|won\b|champion|record|first place|scholarship|
graduat|donat|volunteer|grant|raise[sd]? \$|fundrais|opens|opening|grand opening|ribbon|
expan|new\b|launch|milestone|anniversary|birthday|festival|parade|concert|fair\b|
celebration|thank|hero|kindness|helps|helping|rescue|adopt|garden|plant|park|mural|
restor|renovat|reopen|welcome|proud|success|achiev|inspir|hiring|jobs|community|free\b|
students|kids|library|cheer|smile|gift|joy|family|reunion|bloom|harvest|sanctuary|
shop small|shop local|small business saturday|hall of fame|all-ohio|all-state|nominat"""

# Section rules, checked in order. First match wins; "good" is the fallback.
SECTION_RULES = [
    ("sales", r"garage sale|yard sale|rummage|flea market|estate sale|porch sale|swap meet"),
    ("sports", r"\b(football|basketball|volleyball|soccer|baseball|softball|wrestl\w*|swim\w*|cross country|"
               r"track and field|golf|tennis|bowling|hockey|lacrosse|cheerlead\w*|athlet\w*|varsity|playoffs?|"
               r"ohsaa|state champion\w*|district champion\w*|regional champion\w*|tygers|quarterback|touchdown|"
               r"state titles?|title game|championship game|pep rally|undefeated|semifinals?)\b"),
    # Whole words only: a bare "aging" also matched "managing", "packaging" and "engaging".
    ("seniors", r"\b(senior citizens?|senior centers?|senior living|seniors\b(?! night| day| class| game| prom)|"
                r"retire(e|es|d|ment)?\b|centenarian|100th birthday|(9\d|1\d\d)(th)? birthday|older adults|"
                r"aging\b|grandparents?\b|veterans?\b(?! (coach|chef|player|teacher|owner|journalist))|nursing homes?\b|assisted living)"),
    ("biz", r"business|grand opening|ribbon cutting|shop\b|store|restaurant|cafe|bakery|brewery|"
            r"owner|entrepreneur|downtown mansfield|chamber|hiring|small business|boutique"),
    ("hoods", r"neighborhood|block party|residents|ocie hill|north end|woodland|springmill|"
              r"madison|lexington|ontario|bellville|shelby|butler|lucas|plymouth|shiloh|"
              r"crestline|mifflin|clear fork|lexington|street"),
]
# Obituaries and memorials stay off the site.
LIFE_HINTS = (r"obituar|celebration of life|in loving memory|in memory of|life of|passed away|memorial service|funeral|"
              r"\(\d{4} ?[-\u2013] ?\d{4}\)")


def rx(pattern):
    return re.compile(pattern.replace("\n", ""), re.I)


# Elections and politics stay off the site.
VOTING = r"\bvot(e|ed|er|ers|ing)\b|ballot|election|polls?\b|candidate|levy|board of elections|campaign"

# Stories from wide searches (Google News, Bing) must name a place here to count as local.
LOCAL = r"""mansfield|richland|madison|lexington|ontario|bellville|shelby|butler|lucas|plymouth|shiloh|
crestline|mifflin|clear fork|crestview|mohican|malabar|kingwood|ashland|galion|loudonville"""

# Other towns named Mansfield (Texas, Massachusetts, Connecticut, Louisiana...) and their schools and papers.
OTHER_MANSFIELD = r"""mansfield,? (texas|tx|mass\w*|ma\b|conn\w*|ct\b|louisiana|la\b|pa\b|penn\w*|ga\b|georgia|mo\b|
missouri|ark\w*|nottinghamshire|england|uk\b)|timberview|mansfield (legacy|lake ridge|summit|isd)|southlake|
fort worth|arlington|dallas|frisco|keller|attleboro|foxboro|norton|sun chronicle|star-telegram|uconn|storrs|
desoto parish|nottingham|marshfield|bishop feehan|mansfield hornets|mansfield tigers\b|hockomock"""

# A bare "Mansfield" isn't enough on its own for a wide-search story: plenty of towns share the name, and junk
# score-update sites from anywhere (a "Cochrane Eagle" posting Marshfield vs Mansfield, Massachusetts) copy it.
# A wide-search story counts as local when it names Ohio or a Richland County place besides Mansfield, or when it
# comes from an Ohio outlet.
LOCAL_STRONG = r"""\bohio\b|\boh\b|tygers|richland|madison|lexington|ontario|bellville|shelby|butler|lucas|plymouth|
shiloh|crestline|mifflin|clear fork|crestview|mohican|malabar|kingwood|ashland|galion|loudonville"""
OHIO_SOURCES = r"""richland source|ashland source|knox pages|wmfd|times-gazette|ohio|cleveland|akron|beacon journal|
canton repository|columbus dispatch|10tv|wbns|nbc4i|wcmh|wsyx|wosu|ideastream|wkyc|wews|news 5 cleveland|wjw|toledo|
wtol|13abc|dayton daily|cincinnati|galion inquirer|bucyrus|telegraph-forum|marion star|wooster daily record|
mount vernon news|chronicle-telegram|sandusky register|norwalk reflector|wtam|whbc|wqkt|wvno|wnco|wkbn|wfmj|
vindicator|zanesville|lancaster eagle|chillicothe gazette|lima news|findlay courier|ohsaa"""

# Obituary wording, and the feed tags, authors and web addresses obituaries come with.
OBIT_TEXT = rx(r"obituar|passed away|funeral|in loving memory|survived by|preceded (him |her )?in death|calling hours|"
               r"entered (into )?(eternal )?rest|laid to rest|went (home )?to be with the lord|passed peacefully|"
               r"\bdied\b|\bR\.?I\.?P\b|rest in peace|age (of )?\d{2,3}\b.{0,40}\b(died|passed)")
OBIT_TAG = rx(r"obituar|\bobits?\b|death notice|funeral|cremation|mortuary|legacy\.com|tributearchive")
NEG, POS, LIFE, VOTE = rx(NEGATIVE), rx(POSITIVE), rx(LIFE_HINTS), rx(VOTING)
NEAR, AWAY = rx(LOCAL), rx(OTHER_MANSFIELD)
STRONG, OHIO_SOURCE = rx(LOCAL_STRONG), rx(OHIO_SOURCES)


def is_local(story, text):
    """Trusted local feeds always count; a wide-search story must clearly be about Mansfield, Ohio."""
    if story.get("local"):
        return True
    return bool(STRONG.search(text) or (NEAR.search(text) and OHIO_SOURCE.search(story.get("source") or "")))
RULES = [(key, rx(p)) for key, p in SECTION_RULES]
# Hospitals, clinics and doctors aren't Local Business news even when they "expand" or are "hiring": they go to Good News.
HEALTH = rx(r"hospital|ohiohealth|avita|medical|health ?care|physician|surgeon|surg(ery|ical)|clinic\b|patients?\b|\bdo\b,|\bmd\b")


# ---- Jev: one request per feed story answers all of these at once (jev.py). The word lists above stay as the backup.
JEV_VERSION = "stories-1"  # change when the questions change, so cached answers are asked again
JEV_SECTIONS = {
    "good": "General good news: people, honors, schools, health, nonprofits, events, anything else upbeat",
    "sports": "Sports: games, teams, athletes, coaches, signings, tournaments",
    "biz": "Local business: a shop, restaurant or company opening, growing, hiring or celebrating (not hospitals or clinics)",
    "seniors": "Seniors: older adults, retirees, veterans, senior centers, a big birthday like 90 or 100",
    "hoods": "Neighborhoods and nearby towns: residents, streets, block parties, a village or township",
    "sales": "Garage sales, yard sales, rummage sales, flea markets, estate sales",
}
JEV_QUESTIONS = {
    "good_news": {"type": "noul",
        "instructions": "Is this a positive, uplifting or feel-good story that a good-news-only community site would happily share?",
        "criteria": {"true": "Good news: wins, helping, openings, honors, celebrations, community events, a rescue or happy ending.",
                     "false": "Bad or downbeat news: a loss or defeat, crime, a crash, injury or death, a closing, layoffs, cuts, a scandal or a problem."}},
    "bad_news": {"type": "noul",
        "instructions": "Is the main point of this story a loss, defeat, crime, accident, death, closing, layoff or other bad news?"},
    "local": {"type": "noul",
        "instructions": "Is this story about Mansfield, Ohio, or somewhere in or right next to Richland County, Ohio "
                        "(Ontario, Lexington, Madison, Bellville, Shelby, Butler, Lucas, Plymouth, Crestline, Ashland, Galion and so on)?",
        "criteria": {"false": "It's about another Mansfield (Texas, Massachusetts, Connecticut, England...) or somewhere else entirely."}},
    "kind": {"type": "choice", "instructions": "What kind of item is this?",
        "criteria": {"story": "A news story or feature about people, places, events, sports or business",
                     "obituary": "An obituary, death notice, funeral or memorial for someone who died",
                     "politics": "Elections, candidates, campaigns, levies, ballot issues, or political fighting",
                     "advert": "An advertisement, sponsored content or a sales pitch"}},
    "section": {"type": "choice", "instructions": "Which section of a local good-news site does this story belong in?",
        "criteria": JEV_SECTIONS},
}
JEV_GOOD, JEV_BAD, JEV_LOCAL, JEV_KIND, JEV_SECTION = 0.6, 0.5, 0.6, 0.5, 0.45


def jev_state(story):
    return {"source": story.get("source") or "", "headline": story["title"], "summary": (story.get("summary") or "")[:800]}


def jev_check(stories):
    """Ask Jev about each story (cached), and keep the answer on story["jev"] for classify() and series_ok()."""
    todo = [s for s in stories if "jev" not in s]
    for s, a in zip(todo, jev.ask_many(todo, jev_state, JEV_QUESTIONS, JEV_VERSION)):
        s["jev"] = a


def jev_kind(v, kind):
    k = (v or {}).get("kind") or {}
    return (k.get("p") or {}).get(kind, 0) >= JEV_KIND


def classify(story, forced=None):
    """Return a section key, or None if the story should be skipped. Jev decides when it answered (story["jev"]);
    otherwise the word lists do, as before."""
    text = f"{story['title']} {story['summary']}"
    v = story.get("jev")
    if story.get("jev_only") and not v:
        return None  # from a wide search that's only safe when Jev has read it
    # Obituaries stay off whichever check spots them (the words or Jev).
    if (forced == "life" or LIFE.search(story["title"]) or OBIT_TEXT.search(text)
            or OBIT_TAG.search(" | ".join(story.get("tags") or [])) or OBIT_TAG.search(story.get("link") or "")
            or jev_kind(v, "obituary")):
        return None
    if v:
        # Jev reads the whole story, so "firefighters rescue a family" or "voted best pizza" aren't thrown out on one word.
        # Adverts only when Jev is sure: it calls some yard-sale listings half an ad, and those are welcome.
        advert = ((v.get("kind") or {}).get("p") or {}).get("advert", 0) >= 0.8
        if v.get("bad_news", 0) >= JEV_BAD or jev_kind(v, "politics") or advert:
            return None
    elif NEG.search(text) or VOTE.search(text):
        return None
    if AWAY.search(f"{text} {story.get('source', '')}"):
        return None  # another Mansfield, named outright
    if not story.get("local"):
        # A wide-search story must be about Mansfield, Ohio: Jev judges it, or it has to name a local place.
        if (v.get("local", 0) < JEV_LOCAL) if v else not is_local(story, text):
            return None
    upbeat = v.get("good_news", 0) >= JEV_GOOD if v else bool(POS.search(text))
    if v:
        sec = v.get("section") or {}
        if sec.get("choice") in JEV_SECTIONS and (sec.get("confidence") or 0) >= JEV_SECTION:
            # Garage sales are useful even when they aren't "uplifting".
            if sec["choice"] == "sales" or upbeat:
                return sec["choice"]
            return None
    for key, pattern in RULES:
        if pattern.search(text):
            if key == "biz" and HEALTH.search(text):
                continue
            # Garage sales are useful even when they aren't "uplifting".
            if key == "sales" or upbeat:
                return key
    return "good" if upbeat else None


def clean(text, limit=220):
    # Strip tags before unescaping, and respect quoted attributes: WordPress puts escaped HTML inside
    # attributes like data-image-caption, which otherwise leaks "data-large-file=..." into the summary.
    tag = r"""<(?:[^>"']|"[^"]*"|'[^']*')*>"""
    text = re.sub(tag, " ", html.unescape(re.sub(tag, " ", text or "")))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",.;:") + "…"
    return text


def paragraphs(text):
    # The full submitted text for the story page, split on line breaks into paragraphs and tidied up.
    parts = [clean(p, 10**6) for p in re.split(r"\r?\n\s*\n|\r?\n", text or "")]
    return [q for p in parts if p for q in tidy_paragraph(p)]


# Headline style for every title on the site (feeds and neighbor posts, old and new): AP-style title case.
SMALL_WORDS = {"a", "an", "and", "as", "at", "but", "by", "for", "if", "in", "nor", "of", "off", "on", "or", "per", "so",
               "the", "to", "up", "via", "vs", "vs.", "yet", "with"}
ACRONYMS = {"ai", "aka", "bgsu", "ceo", "cfo", "cpr", "diy", "dj", "ems", "fbi", "fema", "gop", "hs", "id", "ii", "iii", "iv",
            "llc", "mlk", "mshs", "naacp", "nba", "ncaa", "necic", "nfl", "nhl", "ohsaa", "osu", "pta", "pto", "rv", "stem",
            "tv", "u.s.", "usa", "us", "vfw", "voa", "wnba", "ymca", "ywca", "5k", "10k", "4-h"}
SHOUTY_TAIL = re.compile(r"([!?])[!?]+")


def headline_style(title):
    """Consistent, readable headlines: ALL-CAPS posts become title case, small words stay lowercase (AP style), names and
    acronyms written in mixed case keep their capitals, emoji and doubled punctuation go, stray spaces are fixed."""
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200d]", "", title or "")
    t = re.sub(r"\s+([,.;:!?])", r"\1", " ".join(t.split()))
    t = SHOUTY_TAIL.sub(r"\1", t).strip(" -–—")
    letters = [c for c in t if c.isalpha()]
    shouty = bool(letters) and sum(c.isupper() for c in letters) / len(letters) > 0.6
    words, out = t.split(" "), []
    for i, w in enumerate(words):
        core = w.strip("\"“”‘’'()[],.:;!?")
        low = core.lower()
        first = i == 0 or re.search(r"[:—–]$|^[-–—]$", words[i - 1] or "") is not None
        last = i == len(words) - 1
        if not core:
            out.append(w)
            continue
        if low in ACRONYMS and (shouty or core.isupper()):
            new = core.upper()
        elif not shouty and (any(c.isupper() for c in core[1:]) or core.isupper() and len(core) <= 5):
            new = core  # McDonald's, iPhone, GROW, NECIC: written that way on purpose
        elif low in SMALL_WORDS and not first and not last:
            new = low
        else:
            new = "-".join(p[:1].upper() + p[1:].lower() if shouty or p.islower() else p for p in core.split("-"))
            new = re.sub(r"(?<=[’'])S\b", "s", new)
        out.append(w.replace(core, new, 1))
    return " ".join(out)


CONTRACTIONS = {"Ive": "I've", "Im": "I'm", "dont": "don't", "cant": "can't", "wont": "won't", "didnt": "didn't",
                "doesnt": "doesn't", "isnt": "isn't", "wasnt": "wasn't", "couldnt": "couldn't", "wouldnt": "wouldn't",
                "shouldnt": "shouldn't", "thats": "that's", "theyre": "they're", "youre": "you're", "weve": "we've"}


def tidy_paragraph(p, max_len=420):
    """Neighbors type posts on phones. Fix the common slips (no space after a comma, a lone lowercase i, "Ive"),
    drop lines that are only hashtags, and break a wall of text into short paragraphs of a few sentences."""
    p = " ".join(p.split())
    if re.fullmatch(r"(#\w+\s*)+", p):
        return []
    p = re.sub(r"\s+([,.;:!?])", r"\1", p)                                   # "books ." -> "books."
    p = re.sub(r"(?<=[a-z\)])([,;!?])(?=[A-Za-z])", r"\1 ", p)                # "books,however" -> "books, however"
    p = re.sub(r"(?<=[a-z]{2})\.(?=[A-Z][a-z])", ". ", p)                      # "books.Then" -> "books. Then" (not U.S. or .com)
    p = re.sub(r"\bi\b(?=[\s',.!?])", "I", p)
    p = re.sub(r"\b(" + "|".join(CONTRACTIONS) + r")\b", lambda m: CONTRACTIONS[m.group(1)], p)
    p = re.sub(r"(^|(?<=[a-z]{2})[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), p)  # capital after a full stop (not "p.m.")
    if len(p) <= max_len:
        return [p]
    out, cur = [], ""
    for sent in re.split(r"(?<=[.!?])\s+(?=[A-Z\"“])", p):
        if cur and len(cur) + len(sent) > max_len * 0.7:
            out.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip()
    return out + ([cur] if cur else [])


def parse_date(value):
    try:
        dt = email.utils.parsedate_to_datetime(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (AttributeError, ValueError):
            return datetime.now(timezone.utc)


VIDEO = re.compile(r"\.(mp4|m4v|mov|webm|m3u8|avi|mp3|wav|pdf)(\?|$)", re.I)


def is_image(url, kind=None, medium=None):
    """True unless the address or its declared type says it's a video, audio or document."""
    kind, medium = (kind or "").lower(), (medium or "").lower()
    if kind and not kind.startswith("image"):
        return False
    return medium in ("", "image") and not VIDEO.search(url.strip())


def fetch_feed(feed):
    req = urllib.request.Request(feed["url"], headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        root = ET.fromstring(resp.read())
    items = []
    for item in root.iter():
        if item.tag.split("}")[-1] not in ("item", "entry"):
            continue
        def get(*names):
            # Elements without children are falsy, so compare to None explicitly.
            for name in names:
                found = next((c for c in item if c.tag.split("}")[-1] == name), None)
                if found is not None:
                    return found
            return None
        title, link = get("title"), get("link")
        href = (link.text or link.get("href")) if link is not None else None
        desc = get("description", "summary", "encoded")
        date = get("pubDate", "published", "updated")
        source = get("source", "Source")
        # Feed tags and author: Richland Source files obituaries under the "Obituaries" category, written by a funeral home.
        tags = [c.text.strip() for c in item if c.tag.split("}")[-1] in ("category", "creator", "author") and (c.text or "").strip()]
        # Feeds can list videos alongside photos (WordPress puts an .mp4 first); take the first real image.
        media = [c for c in item for n in ("content", "thumbnail", "enclosure", "Image") if c.tag.split("}")[-1] == n]
        image = next((u for c in media if (u := c.get("url") or c.text) and is_image(u, c.get("type"), c.get("medium"))), None)
        if image and image.startswith("http://www.bing.com/"):
            image = "https://" + image[len("http://"):]
        if not image and desc is not None and desc.text:
            found = re.search(r'<img[^>]+src="([^"]+)"', desc.text)
            image = found.group(1) if found else None
        if title is None or not href:
            continue
        # Bing News wraps the article in a click-tracking link; keep the real address.
        if "bing.com/news/apiclick" in href:
            href = urllib.parse.parse_qs(urllib.parse.urlparse(href.strip()).query).get("url", [href])[0]
        name = feed["name"]
        title_text = title.text or ""
        # Google News titles end with " - Publisher"; use that as the source.
        if source is not None and source.text:
            name = source.text
            title_text = re.sub(r"\s+-\s+" + re.escape(source.text) + r"$", "", title_text)
        summary = clean(desc.text if desc is not None else "")
        if re.sub(r"\W+", "", summary.lower()).startswith(re.sub(r"\W+", "", clean(title_text, 200).lower())[:50]):
            summary = ""  # Google News repeats the headline here
        items.append({
            "title": clean(title_text, 200),
            "summary": summary,
            "link": href.strip(),
            "source": name,
            "image": image if feed.get("photos", True) and image and image.startswith("https://") else None,
            "photos": feed.get("photos", True),
            "date": parse_date(date.text if date is not None else None),
            "forced": feed.get("section"),
            "local": feed.get("local", False),
            "jev_only": feed.get("jev_only", False),
            "tags": tags,
        })
    return items


def load_sample():
    now = datetime.now(timezone.utc)
    rows = json.loads((HERE / "sample_stories.json").read_text())
    return [{**r, "date": now - timedelta(hours=r["hours_ago"]), "forced": r.get("section"), "local": True} for r in rows]


def worth_asking(s, cutoff):
    """Only ask Jev about stories the word lists can't already rule out for sure (too old, an obituary, another Mansfield)."""
    text = f"{s['title']} {s['summary']}"
    return (s["date"] >= cutoff and not LIFE.search(s["title"]) and not OBIT_TEXT.search(text)
            and not AWAY.search(f"{text} {s.get('source', '')}"))


def collect(config, sample):
    raw = load_sample() if sample else []
    if not sample:
        for feed in config["feeds"]:
            if feed.get("jev_only") and not jev.available():
                continue  # a wide search that's only safe with Jev judging whether each story is really local
            try:
                got = fetch_feed(feed)
                print(f"  {feed['name']}: {len(got)} items, {sum(1 for g in got if g['image'])} with photos", file=sys.stderr)
                raw += got
            except Exception as exc:  # one bad feed shouldn't stop the build
                note(f"{feed['name']}: skipped ({exc})")
    cutoff = datetime.now(timezone.utc) - timedelta(days=config.get("max_age_days", 21))
    # Outlets we never repost, matched on the outlet name or its web address (config.json "skip_sources").
    skip = [x.lower() for x in config.get("skip_sources", [])]
    skipped = lambda s: any(x in s["source"].lower() or x in s["link"].lower() for x in skip)
    seen, stories = set(), []
    jev_check([s for s in raw if worth_asking(s, cutoff) and not skipped(s)])
    for s in sorted(raw, key=lambda s: s["date"], reverse=True):
        key = re.sub(r"\W+", "", s["title"].lower())[:60]
        if key in seen or s["date"] < cutoff or skipped(s):
            continue
        section = classify(s, s.get("forced"))
        if not section:
            continue
        seen.add(key)
        s["section"] = section
        s["id"] = hashlib.sha1((s["link"] + s["title"]).encode()).hexdigest()[:10]
        stories.append(s)
    if not sample:
        add_photos(stories)
        stories = [s for s in stories if not skipped(s)]  # Google News links only show the real address once decoded
        if config.get("require_photos", True):
            # Every news-feed story needs a photo, brand-new ones included (Bash, Dec 2026): no line-drawing placeholders.
            dropped = [s for s in stories if not s.get("image")]
            stories = [s for s in stories if s.get("image")]
            note(f"Left out {len(dropped)} stories with no photo")
    return stories


# ---- Daily series: Adopt-a-Paw (shelter dogs and their happy endings) ----
SERIES = [  # key, page, name, script word, what the page is about
    ("pets", "pets.html", "Adopt-a-Paw", "Meet your new best friend!",
     "Adoptable dogs at the Richland County Dog Shelter, a new dog of the day every morning, and the happy endings that follow."),
]
SERIES_NAMES = {k: name for k, _, name, _, _ in SERIES}
SERIES_RX = {
    "pets": rx(r"\b(dog shelter|animal shelter|dog warden|humane society|happy tails?|forever homes?|fur-?ever homes?|for adoption|adoption (events?|fees?|days?|specials?)|"
               r"(adopt\w*|rescue[ds]?|foster\w*|shelter) (a |an |the |your |their |our )?(dogs?|cats?|pets?|pupp(y|ies)|kittens?|animals?)|"
               r"(dogs?|cats?|pets?|pupp(y|ies)|kittens?|animals?) (adoption|rescue|shelter)s?)\b"),
}


def series_of(s):
    text = f"{s['title']} {s['summary']}"
    keys = [k for k in SERIES_RX if SERIES_RX[k].search(text)]
    if s.get("series") in SERIES_NAMES and s.get("trusted") and s["series"] not in keys:
        keys.append(s["series"])  # a series' own trusted source counts whatever its words
    return keys


def series_ok(s):
    """The same skip rules as the front page (no crime, crashes, obituaries, politics, other Mansfields), without
    needing an upbeat word: a race schedule or a restoration update is still good news for its page."""
    text = f"{s['title']} {s['summary']}"
    v = s.get("jev")
    if (LIFE.search(s["title"]) or OBIT_TEXT.search(text) or OBIT_TAG.search(" | ".join(s.get("tags") or []))
            or jev_kind(v, "obituary")):
        return False
    if v:
        if v.get("bad_news", 0) >= JEV_BAD or jev_kind(v, "politics"):
            return False
    elif NEG.search(text) or VOTE.search(text):
        return False
    if AWAY.search(f"{text} {s.get('source', '')}"):
        return False
    return s.get("local") or (v.get("local", 0) >= JEV_LOCAL if v else is_local(s, text))


def collect_series(cfg, stories, sample):
    """Stories for the three series pages: front-page stories that fit, plus the series' own feeds, kept longer
    (series_max_age_days) because these topics move slower than the front page."""
    raw = []
    if not sample:
        for feed in cfg.get("series_feeds", []):
            try:
                got = fetch_feed(feed)
                for g in got:
                    g["series"], g["trusted"] = feed.get("series"), feed.get("trusted", False)
                raw += got
                print(f"  {feed['name']}: {len(got)} items", file=sys.stderr)
            except Exception as exc:
                note(f"{feed['name']}: skipped ({exc})")
    cutoff = datetime.now(timezone.utc) - timedelta(days=cfg.get("series_max_age_days", 60))
    skip = [x.lower() for x in cfg.get("skip_sources", [])]
    seen = {re.sub(r"\W+", "", s["title"].lower())[:60] for s in stories}
    jev_check([s for s in raw if worth_asking(s, cutoff) and series_of(s)])
    extra = []
    for s in sorted(raw, key=lambda s: s["date"], reverse=True):
        key = re.sub(r"\W+", "", s["title"].lower())[:60]
        if key in seen or s["date"] < cutoff or any(x in s["source"].lower() or x in s["link"].lower() for x in skip):
            continue
        if not series_ok(s) or not series_of(s):
            continue
        seen.add(key)
        s["section"] = next((k for k, p in RULES if p.search(f"{s['title']} {s['summary']}")), "good")
        s["id"] = hashlib.sha1((s["link"] + s["title"]).encode()).hexdigest()[:10]
        extra.append(s)
    out = {k: [] for k in SERIES_NAMES}
    for s in sorted([s for s in stories if s["section"] != "life"] + extra, key=lambda s: s["date"], reverse=True):
        for k in series_of(s):
            out[k].append(s)
    note("Series: " + ", ".join(f"{SERIES_NAMES[k]} {len(v)}" for k, v in out.items()))
    return out, extra


SAMPLE_DOGS = [
    {"id": "1", "name": "Biscuit", "breed": "Labrador Retriever Mix", "age": "Young", "sex": "Female", "image": "", "url": "https://www.adoptapet.com/"},
    {"id": "2", "name": "Moose", "breed": "Pit Bull Terrier Mix", "age": "Adult", "sex": "Male", "image": "", "url": "https://www.adoptapet.com/"},
    {"id": "3", "name": "Pepper", "breed": "Beagle Mix", "age": "Senior", "sex": "Female", "image": "", "url": "https://www.adoptapet.com/"},
]


def fetch_shelter_dogs(cfg, sample):
    """Adoptable dogs from the shelter's Adopt-a-Pet list (the same list the county's Adoptable Dogs page shows)."""
    shelter = cfg.get("shelter") or {}
    if sample:
        return SAMPLE_DOGS
    if not shelter.get("adoptapet_id"):
        return []
    url = ("https://searchtools.adoptapet.com/cgi-bin/searchtools.cgi/portable_pet_list?"
           + urllib.parse.urlencode({"shelter_id": shelter["adoptapet_id"], "clan_name": "dog", "sort_by": "pet_name"}))
    try:
        _, page = fetch(url, limit=3_000_000)
    except Exception as exc:
        note(f"Shelter dogs: skipped ({exc})")
        return []
    dogs, seen = [], set()
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.S | re.I):  # every other row has no class
        link = re.search(r'href="(?:https://[^"/]+)?(/pet/(\d+)-[\w-]+)"', row)
        name = re.search(r'class="name[^"]*"[^>]*>\s*<p>\s*<a[^>]*>(.*?)</a>', row, re.S)
        if not (link and name) or link.group(2) in seen:
            continue
        seen.add(link.group(2))
        cells = [clean(c, 80) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        breed = re.search(r'class="[^"]*breed[^"]*"[^>]*>(.*?)</td>', row, re.S)
        img = re.search(r'<img[^>]+src="(https://pet-uploads\.adoptapet\.com/[^"]+)"', row)
        if not img:
            continue  # no photo yet: leave the dog off the site and Facebook until the shelter adds one
        dogs.append({"id": link.group(2), "name": clean(name.group(1), 60), "url": "https://www.adoptapet.com" + link.group(1),
                     "breed": clean(breed.group(1), 60) if breed else "", "age": cells[-2] if len(cells) >= 5 else "",
                     "sex": cells[-1] if len(cells) >= 5 else "", "image": img.group(1) if img else "",
                     "big": big_dog_photo(img.group(1)) if img else ""})
    note(f"Shelter dogs: {len(dogs)} adoptable with photos")
    return dogs


def big_dog_photo(thumb, height=1000):
    """The list only has 136-pixel thumbnails. Adopt-a-Pet stores each upload's full-size photo five numbers
    before its thumbnail; callers fall back to the thumbnail if that ever stops being true."""
    m = re.search(r"/(\d{6,})\.jpg$", thumb or "")
    return f"https://media.adoptapet.com/image/upload/c_fit,h_{height}/f_jpg,q_auto/{int(m.group(1)) - 5}" if m else ""


def dog_of_the_day(dogs, day=None):
    """One dog a day, the same on the site and on Facebook. Goes through every dog before repeating."""
    if not dogs:
        return None
    day = day or eastern().date()
    ordered = sorted(dogs, key=lambda d: int(d["id"]) if str(d["id"]).isdigit() else 0)
    return ordered[day.toordinal() % len(ordered)]


UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/128.0 Safari/537.36")
STATS = {}


NOTES = []  # every note() of this build, saved to health.json for monitoring


def note(msg):
    """Log a line; on GitHub Actions it also shows as a notice on the run."""
    NOTES.append(msg)
    print(("::notice::" if os.environ.get("GITHUB_ACTIONS") else "  ") + msg, file=sys.stderr)


def fetch(url, data=None, limit=400_000, headers=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, "Accept-Language": "en-US,en", **(headers or {})})
    if data:
        req.add_header("Content-Type", "application/x-www-form-urlencoded;charset=UTF-8")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.geturl(), resp.read(limit).decode("utf-8", "ignore")


def google_news_url(link):
    """Google News links hide the real article; ask Google for it, like its own redirect page does."""
    gid = urllib.parse.urlparse(link).path.rstrip("/").split("/")[-1]
    _, page = fetch(f"https://news.google.com/rss/articles/{gid}", limit=5_000_000)
    sig = re.search(r'data-n-a-sg="([^"]+)"', page)
    ts = re.search(r'data-n-a-ts="([^"]+)"', page)
    if not (sig and ts):
        return None
    req = ["Fbv4je", json.dumps(["garturlreq", [["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1, None, None,
            None, None, None, 0, 1], "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0], gid, int(ts.group(1)), sig.group(1)])]
    body = urllib.parse.urlencode({"f.req": json.dumps([[req]])}).encode()
    _, text = fetch("https://news.google.com/_/DotsSplashUi/data/batchexecute", data=body)
    payload = json.loads(text.split("\n\n")[1])
    return json.loads(payload[0][2])[1]


def bing_photo(s):
    """Some sites block robots; Bing News often has a thumbnail for the same headline."""
    try:
        q = urllib.parse.quote_plus(f'"{s["title"][:90]}"')
        _, feed = fetch(f"https://www.bing.com/news/search?q={q}&format=rss")
        norm = lambda x: re.sub(r"\W+", "", html.unescape(x).lower())
        want = norm(s["title"])[:40]
        for item in re.findall(r"<item>(.*?)</item>", feed, re.S):
            title = re.search(r"<title>(.*?)</title>", item, re.S)
            found = re.search(r"<News:Image>([^<]+)</News:Image>", item)
            if title and found and want in norm(title.group(1)):
                break
        else:
            return False  # only use a photo from the very same story
        url = html.unescape(found.group(1)).replace("http://", "https://", 1)
        s["image"] = re.sub(r"&pid=News.*", "", url) + "&w=800&h=450&c=14&pid=News"
        return True
    except Exception:
        return False


# Columns of the "Publish" tab in the submissions sheet (see FORMS.md). Emails never reach this tab.
SUBMIT_COLS = ["when", "section", "title", "summary", "photo", "link", "name", "role", "business", "town",
               "event_date", "price", "contact"]
SECTION_BY_LABEL = {**{n.lower(): k for k, n in SECTIONS}, "cool research": "good",  # section retired; old posts go to Good News
                    "business spotlight": "spotlight",
                    "celebration of life": "life", "celebrations of life": "life",
                    "event flyer": "flyer", "free stuff": "market", "buy & sell": "market", "buy and sell": "market",
                    "job": "job", "jobs": "job", "home for rent or sale": "home", "home": "home", "homes": "home",
                    "athlete spotlight": "athlete", "bracket": "bracket", "fundraiser": "fund",
                    "headline": "headline", "link": "link", "birthday": "birthday", "shout-out": "shoutout", "hide": "hide"}
# Sections that only the admin page writes. The database holds these for an editor only under these exact labels, so
# load_submissions ignores any other spelling ("hide", "LINK"), which a verified contributor could get auto-approved.
EDITOR_TOOLS = {"hide": "Hide", "headline": "Headline", "link": "Link", "bracket": "Bracket"}
LIFE_LABEL = "Celebration Of Life"  # an editor can move a post here from the admin page's "Move to" menu
LIFE_DAYS = 90  # a Celebration of Life shout-out stays on celebrations.html this long
FUND_DAYS = 90  # fundraisers without an end date come down after this
MAX_PHOTOS = 24  # photos per post shown in its gallery (the submit form still takes 10; editors can add more, like Jingle & Mingle 2026)
ATHLETE_FACTS = ("Sport", "School", "Class of")  # folded into the summary by the submit form
STUDENT_FACTS = ("Story type", "School", "Class of")  # the same, for Student Voices posts
STUDENT_TYPES = ["CTE Spotlight", "Yearbook Throwback", "Athlete's View", "School News"]
# Free Stuff categories: (key, name, words that suggest it when a listing has no category).
MARKET_CATS = [
    ("furniture", "Furniture", r"table|chair|couch|sofa|dresser|desk|bed\b|mattress|cabinet|shelf|recliner"),
    ("household", "Household & appliances", r"washer|dryer|fridge|refrigerator|stove|microwave|vacuum|dishes|lamp|rug|decor"),
    ("electronics", "Electronics", r"\btv\b|television|laptop|computer|phone|ipad|tablet|console|xbox|playstation|nintendo|speaker|camera"),
    ("kids", "Kids & baby", r"kid|baby|toddler|stroller|crib|car seat|toy"),
    ("clothing", "Clothing & shoes", r"cloth|shirt|dress|coat|jacket|shoe|boots|jeans"),
    ("tools", "Tools & yard", r"tool|drill|saw|mower|blower|trimmer|ladder|generator|compressor|snow ?blower"),
    ("vehicles", "Cars & trucks", r"\bcar\b|truck|suv|van\b|tires?|vehicle|motorcycle|atv|trailer"),
    ("bikes", "Bikes & outdoors", r"bike|bicycle|kayak|canoe|camping|tent|grill|fishing|hunting"),
    ("sports", "Sports & hobbies", r"golf|ball|sports|instrument|guitar|piano|craft|game|collect"),
    ("farm", "Farm & garden", r"farm|garden|hay|chicken|plant|seed|tractor|livestock"),
    ("pets", "Pet supplies", r"\bpet|dog|cat\b|kennel|aquarium|leash"),
    ("other", "Everything else", r""),
]
MARKET_CAT_NAMES = {k: n for k, n, _ in MARKET_CATS}
MARKET_CAT_BY_NAME = {n.lower(): k for k, n, _ in MARKET_CATS}


def market_category(title, summary, given=""):
    if given.lower() in MARKET_CAT_BY_NAME:
        return MARKET_CAT_BY_NAME[given.lower()]
    text = f"{title} {summary}".lower()
    for key, _, words in MARKET_CATS:
        if words and re.search(rf"\b(?:{words})", text):
            return key
    return "other"


GIVEN_DAYS = 3  # a Free Stuff post marked given away stays up, greyed out, this long
LISTING_DAYS = 30  # flyers without a date and Free Stuff listings come down after this
JOB_DAYS = 30
JOB_TYPES = ["Full-time", "Part-time", "Seasonal", "Temporary", "Internship"]
# Free Stuff is free only: a price, a trade or a payment app means it isn't (old Buy & Sell posts included).
PAID = re.compile(r"\$\s?\d|\b(obo|or best offer|for sale|asking|venmo|cash ?app|zelle|paypal)\b"
                  r"|^\s*(wanted|wtb|iso)\b|\b(wanted|wtb|iso)\s*:", re.I | re.M)  # "WANTED: ..." posts, not "I wanted to give"
PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def scrub(text):
    """Take phone numbers and email addresses out of Free Stuff, job and home posts. People reply through the site instead."""
    return EMAIL.sub("[removed]", PHONE.sub("[removed]", text or ""))


def parse_day(text):
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            return datetime.strptime(text.strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


BIRTHDAY_TITLE = re.compile(r"^happy birthday,?\s*(.+?)!?$", re.I | re.S)


def eastern(dt=None):
    """A time in Mansfield (Eastern), now if none is given."""
    from zoneinfo import ZoneInfo
    return (dt or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York"))


def birthday_on(month, day, year):
    """The day a birthday falls on in a year. February 29 birthdays get February 28 in other years."""
    try:
        return datetime(year, month, day).date()
    except ValueError:
        return datetime(year, 2, 28).date()


# Optional Cash App on a shout-out: the form saves it in the link column as https://cash.app/$tag (1-20 letters,
# numbers or underscores, at least one letter). Anything else in that column is ignored, so it never becomes a link.
CASHTAG_LINK = re.compile(r"^https://cash\.app/\$((?=[A-Za-z0-9_]*[A-Za-z])[A-Za-z0-9_]{1,20})$")
BIRTHDAY_DAYS = 2  # a shout-out stays on the site for its birthday and the day after


def birthday_day(birthday, sent):
    """A shout-out runs once: on the first birthday on or after the day it was sent."""
    first = birthday_on(birthday.month, birthday.day, sent.year)
    if first < sent:
        first = birthday_on(birthday.month, birthday.day, sent.year + 1)
    return first


def drive_image(url):
    """Turn a shared Google Drive photo link into a direct image address."""
    found = re.search(r"drive\.google\.com/(?:file/d/|open\?id=|uc\?id=)([\w-]+)", url or "")
    return f"https://lh3.googleusercontent.com/d/{found.group(1)}" if found else (url or "").strip()


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "business"


def backend_on(config):
    return bool(config.get("supabase_url") and config.get("supabase_anon_key"))


def fetch_published(config):
    """Approved posts from the Supabase "published" view (no email addresses in it)."""
    key = config["supabase_anon_key"]
    url = config["supabase_url"].rstrip("/") + "/rest/v1/published?select=*&order=created_at.desc&limit=1000"
    _, text = fetch(url, limit=5_000_000, headers={"apikey": key, "Authorization": f"Bearer {key}"})
    rows = json.loads(text)
    # Birthday shout-outs can be sent months ahead, so fetch them on their own (the view only lists today's).
    _, bdays = fetch(url.split("&order=")[0] + "&section=eq.Birthday", limit=1_000_000,
                     headers={"apikey": key, "Authorization": f"Bearer {key}"})
    seen = {r.get("id") for r in rows}
    rows += [r for r in json.loads(bdays) if r.get("id") not in seen]
    rename = {"created_at": "when", "photo_url": "photo"}
    return [{rename.get(k, k): ("" if v is None else str(v)) for k, v in r.items()} for r in rows]


EMAIL_LIKE = re.compile(r"^\s*[^\s@]+@[^\s@]+\.[^\s@]+\s*$")


def byline_name(name, config):
    """A byline that is an email address: the site's own address becomes the site name, any other becomes blank
    (so the usual fallback, such as "A neighbor", shows) and nobody's email is published."""
    if not EMAIL_LIKE.match(name):
        return name
    own = {config.get("submit_email", "").strip().lower()}
    host = re.sub(r"^https?://(www\.)?", "", config.get("site_url", "")).split("/")[0].lower()
    if host and name.strip().lower().endswith("@" + host):
        return config.get("site_name") or "Sunny Mansfield"
    return (config.get("site_name") or "Sunny Mansfield") if name.strip().lower() in own else ""


def load_submissions(config, sample):
    """Approved posts: from Supabase on the live site, from sample_submissions.csv in the preview."""
    got = {"stories": [], "spotlights": [], "flyers": [], "listings": [], "jobs": [], "brackets": [], "fundraisers": [],
           "headlines": [], "links": [], "birthdays": [], "shoutouts": [], "lives": [], "homes": [], "hidden": []}
    try:
        if sample:
            rows = list(csv.reader(io.StringIO((HERE / "sample_submissions.csv").read_text())))
        elif backend_on(config):
            rows = fetch_published(config)
        else:
            return got
    except Exception as exc:
        note(f"Submissions: skipped ({exc})")
        return got
    now = datetime.now(timezone.utc)
    for row in rows:
        if isinstance(row, list):
            row = dict(zip(SUBMIT_COLS, [c.strip() for c in row] + [""] * len(SUBMIT_COLS)))
        section = SECTION_BY_LABEL.get(row["section"].lower())
        if not section or not row["title"]:
            continue  # header row, blank row or unknown section
        if section in EDITOR_TOOLS and row["section"] != EDITOR_TOOLS[section]:
            continue  # editor tools only count with the exact label the admin page writes; "hide" from a contributor is ignored
        try:
            date = datetime.strptime(row["when"], "%m/%d/%Y %H:%M:%S").replace(tzinfo=timezone.utc)
        except ValueError:
            date = parse_date(row["when"])
        row["name"] = byline_name(row.get("name") or "", config)  # never print a raw email address as a byline
        row["link"] = full_link(row["link"])  # only http(s), so a typed javascript: or data: link never becomes an href
        # photo_url can hold several photos, one per line (the submit form takes up to 10). The first is the main photo.
        photos = [p for p in (site_asset(drive_image(x), config.get("site_url", "")) for x in row["photo"].split())
                  if p.startswith("https://") or (sample and p.startswith("assets/"))]
        image = photos[0] if photos else None
        sid = hashlib.sha1(("community" + row.get("id", "") + row["when"] + row["title"]).encode()).hexdigest()[:10]
        if section == "flyer":
            day = parse_day(row["event_date"])
            if (day and day + timedelta(days=1) < now) or (not day and date + timedelta(days=LISTING_DAYS) < now):
                continue  # the event is over
            got["flyers"].append({"id": sid, "title": row["title"], "summary": row["summary"], "image": image,
                                  "link": row["link"], "day": day, "town": row["town"], "date": date})
            continue
        if section == "market":
            if date + timedelta(days=LISTING_DAYS) < now:
                continue
            given, keep = "", []
            for line in row["summary"].splitlines():
                k, _, v = line.partition(": ")
                if k == "Category" and v.strip():
                    given = v.strip()
                else:
                    keep.append(line)
            text = " ".join(keep).strip()
            if PAID.search(f'{row["title"]} {text}') or row["price"].strip().lower() not in ("", "free", "$0"):
                continue  # not free, so not for this page
            gone = parse_date(row["given_at"]) if row.get("given_at") else None
            if gone and gone + timedelta(days=GIVEN_DAYS) < now:
                continue  # given away a while ago: take it down
            got["listings"].append({"id": sid, "pid": row.get("id") or (sid if sample else ""), "title": scrub(row["title"]), "summary": scrub(text),
                                    "body": scrub("\n".join(keep).strip()), "gallery": photos[:MAX_PHOTOS] if len(photos) > 1 else [],
                                    "image": image, "town": row["town"], "date": date, "given": gone, "by": clean(row.get("name") or "", 80),
                                    "cat": market_category(row["title"], text, given)})
            continue
        if section == "job":
            if date + timedelta(days=JOB_DAYS) < now:
                continue
            kind, keep = "", []
            for line in row["summary"].splitlines():
                k, _, v = line.partition(": ")
                if k == "Type" and v.strip():
                    kind = v.strip()
                else:
                    keep.append(line)
            got["jobs"].append({"id": sid, "pid": row.get("id") or (sid if sample else ""), "title": scrub(row["title"]),
                                "summary": scrub("\n".join(keep).strip()), "employer": row["business"].strip() or row["name"],
                                "type": kind, "pay": scrub(row["price"]), "town": row["town"], "link": row["link"],
                                "image": image, "date": date, "until": date + timedelta(days=JOB_DAYS)})
            continue
        if section == "home":
            if date + timedelta(days=HOME_DAYS) < now:
                continue
            facts, keep = {}, []
            for line in row["summary"].splitlines():
                k, _, v = line.partition(": ")
                if k in ("Listing", "Beds", "Baths") and v.strip():
                    facts[k] = v.strip()
                else:
                    keep.append(line)
            kind = facts.get("Listing") if facts.get("Listing") in HOME_KINDS else ""
            got["homes"].append({"id": sid, "pid": row.get("id") or (sid if sample else ""), "title": scrub(row["title"]),
                                 "summary": scrub("\n".join(keep).strip()), "kind": kind, "price": scrub(row["price"]),
                                 "amount": home_price(row["price"]), "beds": facts.get("Beds", ""), "baths": facts.get("Baths", ""),
                                 "town": row["town"], "link": row["link"], "image": image, "by": row["business"].strip() or row["name"],
                                 "date": date})
            continue
        if section == "spotlight":
            name = row["business"] or row["title"]
            got["spotlights"].append({"name": name, "what": row["summary"], "neighborhood": row["town"],
                               "link": row["link"] or "", "image": image, "by": row["name"], "slug": slug(name),
                                      "date": date, "community": True})
            continue
        if section == "fund":
            day = parse_day(row["event_date"])
            if (day and day + timedelta(days=1) < now) or (not day and date + timedelta(days=FUND_DAYS) < now):
                continue
            got["fundraisers"].append({"id": sid, "title": row["title"], "summary": row["summary"], "image": image,
                                       "link": row["link"], "goal": row["price"], "cause": row["business"].strip(),
                                       "by": row["name"], "town": row["town"], "day": day, "date": date})
            continue
        if section == "birthday":  # shows on the person's birthday only, once an editor approves it
            today = eastern().date()
            tag = row["event_date"].strip().lower()
            if sample and tag in ("today", "yesterday"):  # previews only
                day = on = today - timedelta(days=tag == "yesterday")
            else:
                day = parse_day(row["event_date"])
                on = birthday_day(day, eastern(date).date()) if day else None
            if not on or not timedelta(0) <= today - on < timedelta(days=BIRTHDAY_DAYS):
                continue
            who = BIRTHDAY_TITLE.match(row["title"].strip())
            cash = CASHTAG_LINK.match(row["link"] or "")
            got["birthdays"].append({"id": sid, "name": clean(who.group(1) if who else row["title"], 80),
                                     "message": clean(row["summary"], 300), "by": clean(row["name"], 80), "date": date,
                                     "today": on == today, "image": image, "cashtag": "$" + cash.group(1) if cash else ""})
            continue
        if section == "shoutout":  # anniversaries, congrats, thank-yous, new babies, in memory: up for two weeks
            cat = SHOUTOUT_BY_NAME.get(row["role"].strip().lower(), "congrats")
            life = cat == "memory"  # Celebration of Life shout-outs go on celebrations.html, not the Shout-Outs tab
            if date + timedelta(days=LIFE_DAYS if life else SHOUTOUT_DAYS) < now:
                continue
            got["lives" if life else "shoutouts"].append({"id": sid, "cat": cat, "name": clean(row["title"], 80), "message": clean(row["summary"], 500),
                                     "by": clean(row["name"], 80), "date": date, "image": image})
            continue
        if section == "link":  # an editor pasted an article link; it becomes a regular news story
            got["links"].append({"link": row["link"], "title": row["title"], "summary": row["summary"],
                                 "section": row["business"], "date": date})
            continue
        if section == "hide":  # an editor took a news-feed story off the site (admin page, Remove from site)
            got["hidden"].append({"title": row["title"], "link": row["link"]})
            continue
        if section == "headline":  # an editor pinned this story to the top of the front page
            got["headlines"].append({"title": row["title"], "link": row["link"], "date": date})
            continue
        if section == "bracket":
            if all(b["title"] != row["title"] for b in got["brackets"]):  # newest version of each bracket wins
                got["brackets"].append({"id": sid, "title": row["title"], "text": row["summary"], "link": row["link"],
                                        "date": date})
            continue
        facts = {}
        if section == "athlete":
            keep = []
            for line in row["summary"].splitlines():
                k, _, v = line.partition(": ")
                if k in ATHLETE_FACTS and v.strip():
                    facts[k] = v.strip()
                else:
                    keep.append(line)
            row["summary"], section = " ".join(keep), "sports"
        if section == "students":
            keep = []
            for line in row["summary"].splitlines():
                k, _, v = line.partition(": ")
                if k in STUDENT_FACTS and v.strip():
                    facts[k] = v.strip()
                else:
                    keep.append(line)
            row["summary"] = "\n".join(keep).strip()  # students write whole articles, so keep their paragraphs
        byline = row["name"] or "A neighbor"
        link = full_link(row["link"])
        video = youtube_id(link)
        fb_video = "" if video or sample else facebook_video(link)
        fb_tall = bool(fb_video) and is_reel(link)
        if video:  # play it right on the story page instead of sending readers off to YouTube
            image = image or f"https://img.youtube.com/vi/{video}/hqdefault.jpg"
            link = ""
        elif fb_video:  # a Facebook reel or video plays right on the story page too
            link = ""
        got["stories"].append({"athlete": facts if section == "sports" and (facts or row["section"].lower() == "athlete spotlight") else None,
                        "student": facts if section == "students" else None, "id": sid, "title": clean(fix_pasted_title(row["title"]), 200), "summary": clean(row["summary"], 400),
                        "body": paragraphs(row["summary"]), "link": link, "posted_link": full_link(row["link"]), "video": video, "fb_video": fb_video, "fb_tall": fb_tall, "source": byline,
                        "role": row["role"], "image": image, "still": "" if sample else video_still(fb_video or (f"https://youtu.be/{video}" if video else "")), "date": date, "section": section, "community": True,
                        "town": row["town"], "gallery": photos[:MAX_PHOTOS] if len(photos) > 1 else []})
    got["flyers"].sort(key=lambda f: f["day"] or f["date"] + timedelta(days=LISTING_DAYS))
    got["listings"].sort(key=lambda x: x["date"], reverse=True)
    got["listings"].sort(key=lambda x: bool(x.get("given")))  # given-away posts sink to the bottom, greyed out
    got["birthdays"].sort(key=lambda b: (not b["today"], b["date"]))  # today's first, then yesterday's
    got["shoutouts"].sort(key=lambda x: x["date"], reverse=True)
    got["lives"].sort(key=lambda x: x["date"], reverse=True)
    note("Community: " + ", ".join(f"{len(v)} {k}" for k, v in got.items()))
    return got


def full_link(link):
    """Neighbors often type "youtube.com/..." or "www.site.com"; give those an https:// so they open."""
    link = (link or "").strip()
    if link and not link.startswith("http") and re.match(r"^[\w-]+(\.[\w-]+)+(/|$)", link):
        link = "https://" + link
    return untrack(link) if re.match(r"(?i)^https?://", link) else ""


TRACKING = re.compile(r"^(fbclid|gclid|dclid|msclkid|mibextid|igshid|__cft__.*|__tn__|_hsenc|_hsmi|mc_eid)$", re.I)


def untrack(link):
    """Facebook and ad links carry long click-tracking codes (?fbclid=...). Drop them so links are clean and match."""
    u = urllib.parse.urlsplit(link)
    if not u.query:
        return link
    q = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True) if not TRACKING.match(k)]
    return urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode(q)))


FB_LABEL = re.compile(r"\b(\w{1,2}) what[’']s this ([a-z])")


def fix_pasted_title(title):
    """A headline copied from a Facebook link preview can pick up its "what's this" label mid-word
    ("Formed Leadership A what's this dvisory"); put the word back together."""
    return FB_LABEL.sub(r"\1\2", title or "")


def youtube_id(link):
    m = re.search(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/)|youtu\.be/)([\w-]{11})", link or "")
    return m.group(1) if m else ""


FB_VIDEO = re.compile(r"(?i)^https?://(?:www\.|m\.|web\.)?facebook\.com/(?:reel/\d+|watch/?\?(?:.*&)?v=\d+|[^?#]+/videos/(?:[^/?#]+/)?\d+)")


@functools.lru_cache(maxsize=None)
def facebook_video(link):
    """A Facebook reel or video address the embedded player accepts, or "". Short share links
    (facebook.com/share/r/..., /share/v/..., fb.watch/...) are followed to the reel or video they open."""
    link = (link or "").strip()
    if not re.search(r"(?i)^https?://((www|m|web)\.)?(facebook\.com|fb\.watch)/", link):
        return ""
    if FB_VIDEO.match(link):
        return reel_to_watch(link.split("#")[0])
    if not re.search(r"(?i)facebook\.com/share/[rv]/|fb\.watch/", link):
        return ""
    known = json.loads((HERE / "config.json").read_text()).get("facebook_videos") or {}  # short link -> full address
    key = link.split("?")[0].rstrip("/")
    if any(k.split("?")[0].rstrip("/") == key for k in known):
        return reel_to_watch(next(v for k, v in known.items() if k.split("?")[0].rstrip("/") == key))
    try:
        req = urllib.request.Request(link, headers={"User-Agent": UA, "Accept-Language": "en-US,en"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            final = resp.geturl()
    except Exception as exc:
        note(f"Facebook video link not followed ({exc})")
        return ""
    nxt = urllib.parse.parse_qs(urllib.parse.urlparse(final).query).get("next")  # sent to the login page first
    final = nxt[0] if nxt else final
    m = re.search(r"/reel/(\d+)", final)
    if m:
        return reel_to_watch(f"https://www.facebook.com/reel/{m.group(1)}")
    return reel_to_watch(final.split("#")[0]) if FB_VIDEO.match(final) else ""


def is_reel(link):
    """True for a Facebook reel (a vertical, phone-shaped video): a /reel/ address, a share/r/ short link, or a short link
    that config.json facebook_videos maps to a /reel/ address. Reels get the tall player so faces aren't cropped
    (June Burrage, December 2026). Plain videos (/videos/, watch?v=, share/v/) keep the wide player."""
    link = (link or "").strip()
    if re.search(r"(?i)facebook\.com/(reel/|share/r/)", link):
        return True
    known = json.loads((HERE / "config.json").read_text()).get("facebook_videos") or {}
    key = link.split("?")[0].rstrip("/")
    return any(k.split("?")[0].rstrip("/") == key and "/reel/" in v for k, v in known.items())


def reel_to_watch(link):
    """facebook.com/reel/<id> -> facebook.com/watch/?v=<id>. Facebook's embedded player shows a black box on phones for
    reel addresses, but plays the same video from its watch address (the Myles Bradley clip, December 2026)."""
    m = re.search(r"(?i)facebook\.com/reel/(\d+)", link or "")
    return f"https://www.facebook.com/watch/?v={m.group(1)}" if m else link


def site_asset(url, site):
    """A photo in this repo linked through raw.githubusercontent.com -> the same file on our own site. Phones were
    showing a broken-image icon for the raw GitHub address (June Burrage lead story, December 2026)."""
    m = re.match(r"(?i)^https://raw\.githubusercontent\.com/BashFromOhio/sunny-mansfield/(?:main|refs/heads/main)/(.+)$", url or "")
    return f"{site.rstrip('/')}/{m.group(1)}" if m else url


FB_BOT_UA = "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)"


@functools.lru_cache(maxsize=None)
def video_still(link):
    """A real frame from the video itself, for its link preview. Never a made-up title card.

    config.json "video_stills" names one by hand (video link -> image address or assets/ path) for when Facebook
    won't say. Otherwise YouTube's own thumbnail, or the still Facebook shows for a reel or video (its og:image).
    "" when none can be found; the story's own photo is used then."""
    link = (link or "").strip()
    if not link:
        return ""
    key = link.split("?")[0].rstrip("/")
    hand = json.loads((HERE / "config.json").read_text()).get("video_stills") or {}
    for k, v in hand.items():
        if k.split("?")[0].rstrip("/") == key and v:
            return v
    vid = youtube_id(link)
    if vid:
        return f"https://img.youtube.com/vi/{vid}/maxresdefault.jpg"
    fb = facebook_video(link)
    if not fb:
        return ""
    for k, v in hand.items():  # a short share link may be listed by the reel it opens
        if k.split("?")[0].rstrip("/") == fb.rstrip("/") and v:
            return v
    try:
        req = urllib.request.Request(fb, headers={"User-Agent": FB_BOT_UA, "Accept-Language": "en-US,en"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            page = resp.read(2_000_000).decode("utf-8", "replace")
        found = (re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', page)
                 or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image', page))
        if not found:
            raise ValueError("no og:image")
        still = html.unescape(found.group(1))
        if not still.startswith("https://") or "static.xx.fbcdn" in still:  # Facebook's logo, not a frame
            raise ValueError("no frame")
        return still
    except Exception as exc:
        note(f"Video still for {fb} not found ({exc}); add it to config.json video_stills")
        return ""


def add_photos(stories, limit=80):
    """Fill in missing photos from each article's own share image (og:image). Bing News thumbnails are checked the
    same way and swapped for the article's own image when we can read it: Bing sometimes attaches a photo from a
    different story (a basketball game on a legal-clinic story, November 2026)."""
    bing = lambda s: "bing.com/th" in (s.get("image") or "")
    todo = [s for s in stories if (not s.get("image") or bing(s)) and s.get("photos", True)][:limit]
    fails = {}
    for s in todo:
        try:
            if "news.google.com" in s["link"]:
                time.sleep(0.5)  # be gentle with Google
                real = google_news_url(s["link"])
                if not real:
                    raise ValueError("google link not decoded")
                s["link"] = real
                STATS["google_decoded"] = STATS.get("google_decoded", 0) + 1
            _, page = fetch(s["link"])
            found = (re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', page)
                     or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image', page)
                     or re.search(r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)', page))
            if not found:
                raise ValueError("no og:image")
            image = html.unescape(found.group(1))
            if image.startswith("//"):
                image = "https:" + image
            if image.startswith("https://") and is_image(image):
                if bing(s):
                    STATS["bing_swapped"] = STATS.get("bing_swapped", 0) + 1
                s["image"] = image
        except Exception as exc:
            if bing(s):
                continue  # couldn't read the article; keep Bing's thumbnail from the feed
            if bing_photo(s):
                STATS["bing"] = STATS.get("bing", 0) + 1
                continue
            key = f"{urllib.parse.urlparse(s['link']).netloc}: {type(exc).__name__} {str(exc)[:60]}"
            fails[key] = fails.get(key, 0) + 1
    have = sum(1 for s in stories if s.get("image"))
    note(f"Photos: {have} of {len(stories)} stories ({len(todo)} looked up, "
         f"{STATS.get('google_decoded', 0)} Google links decoded, {STATS.get('bing', 0)} photos from Bing, "
         f"{STATS.get('bing_swapped', 0)} Bing thumbnails swapped for the article's own)")
    if fails:  # one line, so the notice limit (10 per run) leaves room for the rest
        note("Photo lookups failed: " + "; ".join(f"{k.split(':')[0]} x{n}" for k, n in sorted(fails.items(), key=lambda kv: -kv[1])[:10]))


# ---------- rendering ----------

e = lambda s: html.escape(str(s), quote=True)
FONTS = ("https://fonts.googleapis.com/css2?family=Yellowtail&family=Libre+Caslon+Text:wght@400;700"
         "&family=Libre+Franklin:wght@400;500;600;700;800&family=Josefin+Sans:wght@600;700&display=swap")
BRAND = HERE / "brand"

# Sunny Mansfield design system: flat, sharp, bordered; brown ink, one orange accent, cream paper. Light in every theme.
CSS = """
/* Sunny Mansfield design system (VoiceBox structure, Sunny branding).
   Layout: a flat paper sheet with 2px rules over the photo collage. Nameplate, sticky section bar,
   lead story with "Also today", bordered story cards, then memories, civic and submit blocks. Radius 0, no shadows. */
:root{
  --primary:#012438; --secondary:#d9531e; --secondary-dk:#b8431a; --secondary-xdk:#963614; --tertiary:#f5fcfe;
  --surface:#dbf4fc; --surface-raised:#c4e7f4;
  --text:#012438; --text-2:#3e5a6b; --text-3:#8aa2b0;
  --border-subtle:#d5e7ee; --border-medium:#b4cfdb; --border-strong:#012438;
  --serif:"Libre Caslon Text",Georgia,"Times New Roman",serif;
  --sans:"Libre Franklin",-apple-system,"Segoe UI",Helvetica,sans-serif;
  --caps:"Josefin Sans","Futura","Century Gothic",sans-serif;
  --ring:0 0 0 2px var(--tertiary),0 0 0 4px var(--primary);
  color-scheme:light;
}
body{color:var(--text);font:400 16px/1.7 var(--sans);
  background:transparent}
/* The collage sits on a fixed layer, which phones (iOS especially) handle better than background-attachment:fixed. */
html{background:var(--surface)}
html::before{content:"";position:fixed;inset:0;z-index:-1;pointer-events:none;
  background:linear-gradient(rgba(219,244,252,.74),rgba(219,244,252,.74)),url(/assets/collage.jpg) center/cover no-repeat}
body::before{content:"";position:fixed;inset:0 0 auto;height:env(safe-area-inset-top,0px);z-index:10;background:var(--tertiary)}
a{color:inherit}
[hidden]{display:none!important}
:focus-visible{outline:none;box-shadow:var(--ring)}
.sheet{max-width:1200px;margin:32px auto;background:rgba(245,252,254,.86);border:2px solid var(--border-strong)}
@media (max-width:1264px){.sheet{margin:24px}}
@media (max-width:600px){.sheet{margin:10px;background:rgba(245,252,254,.9)}}
.wrap{padding-left:max(clamp(16px,4vw,48px),env(safe-area-inset-left,0px));padding-right:max(clamp(16px,4vw,48px),env(safe-area-inset-right,0px))}
.caps,.overline{font:700 11px/1.4 var(--caps);letter-spacing:.12em;text-transform:uppercase}
.muted{color:var(--text-2)}

/* nameplate */
.plate{display:grid;grid-template-columns:1fr minmax(0,500px) 1fr;align-items:center;gap:24px;padding-block:32px 24px}
.plate .logo{display:block;line-height:0}
.plate .logo svg{width:100%;height:auto}
.ear{display:grid;gap:4px;align-content:center}
.ear.right{justify-items:end;text-align:right;gap:12px}
.motto{line-height:1.7}.motto.mobile{display:none}
@media (max-width:900px){.plate{grid-template-columns:minmax(0,1fr);justify-items:center;padding-block:24px 16px;gap:12px}.ear{display:none}.plate .logo{width:min(100%,420px)}
  .motto.mobile{display:block;text-align:center;color:var(--text-2)}}
.strip{display:flex;flex-wrap:wrap;justify-content:center;align-items:center;gap:0 18px;padding-block:6px;
  border-top:2px solid var(--border-strong);border-bottom:2px solid var(--border-strong)}
.navgroup{display:flex;flex-wrap:wrap;justify-content:center;align-items:center;gap:4px 18px}
.navlabel{display:none}
@media (max-width:1240px){.strip{justify-content:center;gap:0 18px}.navgroup{justify-content:center}}
@media (max-width:820px){.navgroup{gap:2px 12px}.strip a,.navbtn{padding-block:6px}}
.navlabel{color:var(--text-3)}
.strip a,.navbtn{text-decoration:none;white-space:nowrap;padding-block:8px}
.navbtn{font:inherit;letter-spacing:inherit;text-transform:inherit;color:inherit;background:none;border:0;cursor:pointer;padding-inline:0}
.strip a:hover,.navbtn:hover{color:var(--secondary)}
.strip .navcta{background:var(--secondary);color:var(--tertiary);padding:8px 14px}
.strip .navcta:hover{background:var(--secondary-dk);color:var(--tertiary)}
@media (max-width:900px){.strip{justify-content:center}.navgroup{justify-content:center}.navlabel{display:none}}
/* the "why this paper" pop-out: first visit, and the About link */
.about{position:fixed;right:24px;bottom:24px;z-index:30;width:min(420px,calc(100vw - 32px));max-height:calc(100vh - 48px);overflow:auto;box-sizing:border-box;
  background:var(--tertiary);border:2px solid var(--border-strong);border-top:6px solid var(--secondary);padding:28px 28px 24px;display:grid;gap:10px}
.about .script{font-size:30px;color:var(--secondary);line-height:1}
.about .hed{font-size:28px;line-height:1.15;margin:0}
.about p{margin:0;font-size:15px;line-height:1.6}
.about ul{margin:0;padding-left:18px;font-size:14px;line-height:1.55;display:grid;gap:6px}
.about .close{position:absolute;top:8px;right:10px;font:400 28px/1 var(--sans);background:none;border:0;cursor:pointer;color:var(--text-2);padding:4px 8px}
@media (max-width:600px){.about{right:16px;left:16px;bottom:16px;width:auto}}

/* section bar: active item gets the 3px accent underline */
.sections{position:sticky;top:env(safe-area-inset-top,0px);z-index:5;background:rgba(245,252,254,.97);border-bottom:2px solid var(--border-subtle)}
.sections .wrap{display:flex;gap:8px;overflow-x:auto;scrollbar-width:none}
.tab{font:700 11px/1 var(--caps);letter-spacing:.12em;text-transform:uppercase;white-space:nowrap;background:none;border:0;border-radius:0;
  border-bottom:3px solid transparent;color:var(--text-2);padding:18px 8px 13px;min-height:48px;cursor:pointer}
.tab .n{color:var(--text-3);margin-left:4px;font-variant-numeric:tabular-nums}
.tab:hover{color:var(--text)}
.tab[aria-pressed="true"]{border-bottom-color:var(--secondary);color:var(--text)}
.note{font:500 12px/1.5 var(--sans);letter-spacing:.01em;color:var(--text-2);padding-block:16px 0;margin:0}

/* story parts */
.kicker{color:var(--text)}
.meta{display:flex;flex-wrap:wrap;gap:2px 12px;font:500 12px/1.5 var(--sans);letter-spacing:.01em;color:var(--text-2)}
.photo{display:block;position:relative;overflow:hidden;aspect-ratio:3/2;max-width:100%;background:var(--surface);border-radius:0}
.photo img{width:100%;height:100%;object-fit:cover;display:block;filter:sepia(.18) contrast(1.04)}
.photo .art{position:absolute;inset:0;display:grid;place-items:center}
/* Drift: the old-photo collage behind the paper moves a little slower than the page (scroll-driven, no JS;
   off for readers who ask for less motion). */
@media (prefers-reduced-motion:no-preference){@supports (animation-timeline:scroll()){
  html::before{inset:-5vh 0;animation:drift linear both;animation-timeline:scroll(root)}
  @keyframes drift{from{transform:translateY(4vh)}to{transform:translateY(-4vh)}}}}
.photo .art svg{width:40%;max-height:62%;stroke:var(--primary);fill:none;stroke-width:3;stroke-linecap:round;stroke-linejoin:round}
h1.hed,h2.hed,h3.hed{font-family:var(--serif);font-weight:700;margin:0;text-wrap:balance}
.hed a{text-decoration:none}.hed a:hover{text-decoration:underline;text-decoration-thickness:2px;text-underline-offset:4px}
.dek{margin:0;color:var(--text-2)}
.share{display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px}

/* buttons: primary (ink, accent on hover), secondary (outline), ghost (text) */
.btn{font:700 14px/1 var(--sans);letter-spacing:.06em;text-transform:uppercase;display:inline-flex;align-items:center;justify-content:center;gap:8px;
  min-height:44px;padding:10px 24px;border-radius:0;border:2px solid var(--primary);background:transparent;color:var(--primary);text-decoration:none;cursor:pointer}
.btn:hover{background:var(--primary);color:var(--tertiary)}
.btn:active{background:#4a2c1c}
.btn svg{width:14px;height:14px;fill:currentColor;flex:none}
.btn.fb,.btn.solid{background:var(--primary);color:var(--tertiary)}
.btn.fb:hover,.btn.solid:hover{background:var(--secondary);border-color:var(--secondary);color:var(--tertiary)}
.btn.fb:active,.btn.solid:active{background:var(--secondary-dk);border-color:var(--secondary-dk)}
.btn.sm,.card .btn,.shop .btn{font-size:12px;padding:6px 16px}
.textbtn{font:700 12px/1 var(--sans);letter-spacing:.06em;text-transform:uppercase;background:none;border:0;border-radius:0;padding:14px 4px;color:var(--primary);
  cursor:pointer;text-decoration:none;min-height:44px;display:inline-flex;align-items:center}
.textbtn:hover{color:var(--secondary)}.textbtn:active{color:var(--secondary-dk)}

/* front page */
.front{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:48px;padding-block:32px 64px}
@media (max-width:860px){.front{grid-template-columns:minmax(0,1fr);gap:32px;padding-block:24px 48px}}
.lead{display:grid;gap:16px;align-content:start;min-width:0;background:var(--tertiary);padding:0 0 24px;border-bottom:3px solid var(--secondary);padding-bottom:24px}
.lead .hed{font-size:clamp(34px,4.6vw,56px);line-height:1.05;letter-spacing:-.02em}
.lead .dek{font-size:20px;line-height:1.65;max-width:60ch}
.readfull{display:flex;flex-wrap:wrap;align-items:center;gap:12px 16px;margin:20px 0 4px;font-size:15px;color:var(--text-2)}
.lead .dek.body p{margin:0 0 1em}.lead .dek.body p:last-child{margin-bottom:0}
.also{display:grid;align-content:start;min-width:0;background:var(--tertiary);padding:16px;align-self:start}
.label{font:700 11px/1.4 var(--caps);letter-spacing:.12em;text-transform:uppercase;margin:0;padding-bottom:8px;border-bottom:2px solid var(--border-strong)}
.brief{display:grid;grid-template-columns:minmax(0,1fr) 88px;gap:16px;padding:14px 8px;margin-inline:-8px;border-bottom:1px solid var(--border-subtle)}
.brief:hover{background:var(--surface)}
.brief .hed{font-size:16px;line-height:1.35;margin-block:4px 8px}
.brief .photo{aspect-ratio:1}
.brief .photo .art svg{width:56%}

/* grid of default cards */
.latest{padding-block:0 64px;scroll-margin-top:64px}
.latest .label{margin-bottom:24px}
.postimg{display:block;padding-block:4px 36px}
.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:24px}
@media (max-width:960px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:600px){.grid{grid-template-columns:minmax(0,1fr)}}
.card{display:grid;gap:12px;align-content:start;min-width:0;background:var(--tertiary);border:2px solid var(--border-subtle);padding:24px}
.card:hover{border-color:var(--border-strong)}
.card .photo{margin:-24px -24px 4px;max-width:none;width:calc(100% + 48px)}
.card .hed{font-size:24px;line-height:1.2;letter-spacing:-.01em}
.card .dek{font-size:14px;line-height:1.6;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.empty{grid-column:1/-1;margin:0;color:var(--text-2)}
.home .photo{position:relative}.home .price{position:absolute;left:12px;bottom:12px;background:var(--secondary);color:var(--tertiary);font:700 20px/1 var(--sans);padding:8px 12px}
#h-sort{font:inherit;padding:10px 12px;border:2px solid var(--border-strong);background:var(--tertiary);color:var(--text)}
.dogs.grid{grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:20px}
.dogs .dogcard .photo{aspect-ratio:1}.dogs .dogcard .hed{font-size:21px}
.dogcard .photo img{object-position:50% 25%}.give .listing.dogcard .photo{aspect-ratio:1}
.dogcard .goal-v{font-size:17px}.give .dogcard .goal-v{font-size:14px}
.give-note svg.paw{fill:var(--secondary);stroke:none}
/* the newsletter pop-up: opens once for returning readers, and from the footer link. Same look as the welcome email. */
.nlpop{padding:0;border:0;background:transparent;width:min(460px,calc(100vw - 32px));max-width:none;max-height:calc(100dvh - 32px);overflow:auto}
.nlpop::backdrop{background:rgba(1,36,56,.6)}
.nl2{position:relative;background:var(--tertiary);border:2px solid var(--border-strong);border-top:6px solid var(--secondary);text-align:center}
.nl2 .close{position:absolute;top:6px;right:8px;z-index:2;font:400 30px/1 var(--sans);background:none;border:0;cursor:pointer;color:var(--text-2);padding:4px 8px}
.nl-top{padding:30px 24px 0}
.nl-logo{display:block;width:min(250px,72%);margin:0 auto}.nl-logo svg{display:block;width:100%;height:auto}
.nl-top .script{display:block;font-size:26px;line-height:1.1;color:var(--secondary);margin-top:10px}
.nl-body{padding:16px clamp(18px,6vw,30px) 16px;display:grid;gap:14px}
.nl-hed{font:700 clamp(23px,6vw,28px)/1.15 var(--serif);margin:0;color:var(--text)}
.nl-hed:focus,.nl-hed:focus-visible{outline:none;box-shadow:none}
.nl-sub{font-size:16px;line-height:1.5;margin:0;color:var(--text-2)}
.nl-list{list-style:none;margin:0;padding:0;display:grid;gap:10px;text-align:left;justify-self:center}
.nl-list li{display:flex;gap:10px;align-items:center;font:700 13px/1.3 var(--caps);letter-spacing:.06em;text-transform:uppercase;color:var(--text)}
.nl-ico{flex:none;width:30px;height:30px;border-radius:50%;background:var(--secondary);color:var(--tertiary);display:grid;place-items:center;font-size:15px;line-height:1}
.nl-form{min-height:47px}.nl-form iframe{max-width:100%}
.nl-fine{font-size:13px;line-height:1.5;margin:0;color:var(--text-2)}
.nl-no{justify-self:center;padding:6px 8px;color:var(--text-2)}
.nl-inline{margin:24px 0;padding:22px clamp(16px,5vw,28px);background:var(--tertiary);border:2px solid var(--border-strong);border-top:6px solid var(--secondary);text-align:center;display:grid;gap:10px;justify-items:center}
.nl-inline .script{font-size:24px;line-height:1.1;color:var(--secondary)}
.nl-in-hed{font:700 clamp(20px,5vw,24px)/1.2 var(--serif);margin:0;color:var(--text)}
.nl-in-sub{font-size:15px;line-height:1.5;margin:0;color:var(--text-2);max-width:52ch}
.dogday{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.1fr);gap:32px;align-items:center;background:var(--tertiary);border:2px solid var(--border-strong);padding:24px}
.dogday .photo{aspect-ratio:1}.dogday .hed{font-size:clamp(30px,4vw,48px);line-height:1.05;margin:6px 0 12px}.dogday .dek{font-size:18px;line-height:1.6}
@media (max-width:700px){.dogday{grid-template-columns:minmax(0,1fr);gap:16px;padding:16px}}
.more-row{display:flex;justify-content:center;padding-top:32px}

/* candy-stripe frame: the "Greetings from" postcard look, used for memories and the closing call to action */
.candy{background:repeating-linear-gradient(-55deg,var(--secondary) 0 14px,var(--tertiary) 14px 30px);padding:16px}
.candy-in{background:var(--tertiary);border:3px solid var(--secondary)}
.script{font:400 clamp(26px,3vw,36px)/1 "Yellowtail","Brush Script MT",cursive;color:var(--secondary);display:block;transform:rotate(-5deg);margin-bottom:10px}
.retro{font:700 clamp(40px,7vw,84px)/.95 var(--caps);text-transform:uppercase;letter-spacing:.04em;color:var(--secondary);margin:0;
  text-shadow:2px 2px 0 var(--tertiary),5px 5px 0 var(--primary);display:block}
.retro.sm{font-size:clamp(30px,4vw,48px)}
.memories{display:grid;gap:24px;justify-items:center;text-align:center;padding:32px clamp(16px,3vw,32px);margin-bottom:64px}
@media (max-width:860px){.memories{margin-bottom:48px}}
.memories{margin-bottom:0}.candy{margin-bottom:64px}
.memories p{margin:0;color:var(--text-2);font-size:14px;line-height:1.6}
.greet{display:grid;justify-items:center}
.greet .script{margin-bottom:2px;position:relative;z-index:1}
.postcards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;width:100%}
@media (max-width:600px){.postcards{grid-template-columns:repeat(2,minmax(0,1fr))}}
.postcard{margin:0;background:var(--tertiary);border:2px solid var(--border-medium);padding:8px;display:grid;gap:8px}
.postcard svg,.postcard img{display:block;width:100%;height:auto;aspect-ratio:300/190;object-fit:cover}
.postcard figcaption{font:500 12px/1.5 var(--sans);color:var(--text-2)}
.link{color:var(--primary);font:700 12px/1 var(--sans);letter-spacing:.06em;text-transform:uppercase;text-decoration:none;
  border-bottom:2px solid var(--primary);padding-bottom:4px}
.link:hover{color:var(--secondary);border-color:var(--secondary)}

/* civic: elevated card for voting, list for shops */
.civic{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr);gap:48px;padding-block:0 64px}
@media (max-width:860px){.civic{grid-template-columns:minmax(0,1fr);gap:32px;padding-block:0 48px}}
.box{align-self:start;background:var(--tertiary);border:2px solid var(--border-subtle);border-top:4px solid var(--secondary);padding:24px;display:grid;gap:16px;align-content:start}
.box .hed{font-size:24px;line-height:1.2}
.steps{margin:0;padding:0;list-style:none;display:grid;gap:0;font-size:14px;line-height:1.6}
.steps li{display:grid;grid-template-columns:24px minmax(0,1fr);gap:8px;padding-block:14px;border-bottom:1px solid var(--border-subtle)}
.steps li:last-child{border-bottom:0}
.steps .n{font:700 14px/1.6 var(--sans)}
.shoplist{display:grid}
.shop{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 16px;align-items:center;padding-block:14px;border-bottom:1px solid var(--border-subtle)}
.shop:last-child{border-bottom:0}
.shop .hed{font-size:20px}
.shop p{margin:0;color:var(--text-2);font-size:14px;line-height:1.6;grid-column:1}
.shop .share{grid-row:1/span 3;grid-column:2}
@media (max-width:600px){.shop{grid-template-columns:minmax(0,1fr)}.shop .share{grid-row:auto;grid-column:1}}

/* submit: the last call to action */
.submit{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:16px 32px;padding:28px clamp(16px,3vw,32px)}
.submit .script{margin-bottom:22px}
.submit p{margin:12px 0 0;max-width:56ch;color:var(--text-2)}
#submit .candy{margin-bottom:48px}

/* carousels ("shelves"): swipe on phones, arrow buttons on desktop; the rail scrolls, never the page */
.railbox{padding-block:0 48px;min-width:0;scroll-margin-top:72px}
.rail-head{display:flex;align-items:end;gap:16px;border-bottom:2px solid var(--border-strong);margin-bottom:20px}
.rail-head .label{border:0;padding-bottom:10px;flex:1}
.rail-head .link{margin-bottom:10px;background:none;border-top:0;border-left:0;border-right:0;cursor:pointer;padding:0 0 2px}
.rail-nav{display:flex;gap:4px;margin-bottom:6px}
.arrow{width:36px;height:36px;display:grid;place-items:center;background:var(--tertiary);border:2px solid var(--border-strong);cursor:pointer;color:var(--primary)}
.arrow svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:2.5}
.arrow:hover{background:var(--primary);color:var(--tertiary)}
.arrow:disabled{opacity:.35;cursor:default;background:var(--tertiary);color:var(--primary)}
@media (hover:none){.rail-nav{display:none}}
.rail{display:grid;grid-auto-flow:column;grid-auto-columns:calc((100% - 48px)/3);gap:24px;overflow-x:auto;overscroll-behavior-x:contain;
  scroll-snap-type:x mandatory;scrollbar-width:none;padding-bottom:4px}
.rail::-webkit-scrollbar{display:none}
.rail>*{scroll-snap-align:start;min-width:0}
@media (max-width:960px){.rail{grid-auto-columns:calc((100% - 24px)/2.15)}}
@media (max-width:600px){.rail{grid-auto-columns:82%;gap:16px}}
.flyers .rail{grid-auto-columns:calc((100% - 72px)/4)}
@media (max-width:960px){.flyers .rail{grid-auto-columns:calc((100% - 24px)/2.3)}}
@media (max-width:600px){.flyers .rail{grid-auto-columns:64%}}
.flyer{display:grid;gap:8px;align-content:start;text-decoration:none}
.flyer-img{display:block;aspect-ratio:4/5;background:var(--surface);border:2px solid var(--border-strong);overflow:hidden}
.flyer-img img{width:100%;height:100%;object-fit:cover;display:block}
.flyer .hed{font-size:18px;line-height:1.25}
.flyer .dek{font-size:14px;line-height:1.5;margin:0;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.flyer .hed a{text-decoration:none}.flyer .hed a:hover{color:var(--secondary)}
.flyer .more-link{font-size:11px;color:var(--secondary);text-decoration:none}.flyer .more-link:hover{text-decoration:underline}
.flyer.add .flyer-img{display:grid;place-items:center;border-style:dashed;border-color:var(--border-medium)}
.flyer.add .plus{font:700 64px/1 var(--serif);color:var(--secondary)}
.flyer.add:hover .flyer-img{border-color:var(--secondary)}
.listing{display:grid;gap:10px;align-content:start;background:var(--tertiary);border:2px solid var(--border-subtle);padding:0 0 20px}
.listing>:not(.photo){padding-inline:20px}
.listing .photo{aspect-ratio:4/3}
.listing .hed{font-size:20px;line-height:1.25}
.listing .dek{font-size:14px;line-height:1.55;margin:0}
.price{position:absolute;left:0;bottom:0;background:var(--secondary);color:var(--tertiary);font:700 16px/1 var(--sans);padding:8px 12px}
.ad{display:grid;gap:10px;align-content:start;text-decoration:none;background:var(--tertiary);border:2px solid var(--border-subtle);padding:0 0 20px}
.ad>:not(.photo){padding-inline:20px}
.ad .hed{font:700 20px/1.25 var(--serif)}
.ad .sponsor{color:var(--text-3);padding-top:16px}
.ad.house{background:var(--surface);border:2px dashed var(--secondary);padding:20px 0;align-content:center;text-align:center;justify-items:center}
.ad.house .script{font-size:34px;color:var(--secondary)}
.ad.house .sponsor{padding-top:0}
.ad:hover{border-color:var(--border-strong)}
.market-grid .listing{border-color:var(--border-subtle)}
.market{display:grid;grid-template-columns:240px minmax(0,1fr);gap:40px;padding-block:0 64px;align-items:start}
@media (max-width:800px){.market{grid-template-columns:minmax(0,1fr);gap:20px}}
.catside{display:grid;gap:14px;position:sticky;top:16px}
@media (max-width:800px){.catside{position:static}.catgroup ul{columns:2;column-gap:16px}}
.catside .btn{justify-self:stretch;text-align:center}
.catgroup h3{margin:6px 0 6px;font-size:11px;letter-spacing:.14em;color:var(--text-2);border-bottom:2px solid var(--border-strong);padding-bottom:6px}
.catgroup ul{list-style:none;margin:0;padding:0}
.catside a[data-cat]{display:flex;justify-content:space-between;gap:8px;padding:5px 0;text-decoration:none;font-size:15px;break-inside:avoid}
.catside a[data-cat]:hover{color:var(--secondary)}
.catside a[aria-current="true"]{color:var(--secondary);font-weight:700}
.catside .n{color:var(--text-3);font-size:13px}
.allcat{font-weight:600}
.mtools{display:flex;gap:12px;align-items:center;margin-bottom:16px}
.mtools input{flex:1;min-width:0}.mtools select{flex:none;width:auto}
.homephotos{padding-block:4px 20px}
@media (max-width:600px){.mtools:has(select){flex-wrap:wrap}.mtools:has(select) input{flex:1 1 100%}.mtools select{flex:1 1 0}}
.viewtog{display:flex}
.mlist{display:grid;gap:0;border-top:2px solid var(--border-strong)}
.mlist .listing{grid-template-columns:120px minmax(0,1fr);grid-template-rows:auto auto 1fr auto;column-gap:16px;row-gap:4px;
  padding:14px 0;background:none;border:0;border-bottom:1px solid var(--border-subtle)}
.mlist .listing>:not(.photo){padding-inline:0;grid-column:2}
.mlist .listing .photo{grid-row:1/span 4;aspect-ratio:1;align-self:start}
.mlist .listing .price{font-size:13px;padding:5px 7px}
.mlist .listing .hed{font-size:18px}
.mlist .listing .dek{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
@media (max-width:600px){.mlist .listing{grid-template-columns:88px minmax(0,1fr)}}
.mlist.grid{grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:20px;border-top:0}
.mlist.grid .listing{display:grid;grid-template-columns:minmax(0,1fr);grid-template-rows:none;background:var(--tertiary);border:2px solid var(--border-subtle);padding:0 0 16px}
.mlist.grid .listing>:not(.photo){grid-column:1;padding-inline:16px}
.mlist.grid .listing .photo{grid-row:auto;aspect-ratio:4/3}
.madwrap{max-width:360px;margin:24px 0}
/* Free Stuff with nothing posted yet: the "Be the first" box and the house ad below it line up on the column's left edge, same width */
.marketmain .first-wrap{max-width:520px;margin:20px 0 0}
.marketmain .madwrap{max-width:520px}
.marketmain .madwrap .slide{width:100%;box-sizing:border-box}
.freehero{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:24px 48px;align-items:center;padding-block:48px 40px}
.freehero .fcopy{display:grid;gap:4px;justify-items:start}
.freehero .retro{margin:0}
.freehero .flead{font:700 clamp(22px,2.6vw,30px)/1.25 var(--serif);margin:12px 0 0}
.freehero .intro{font-size:17px;line-height:1.65;color:var(--text-2);margin:8px 0 12px;max-width:56ch}
.ftiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.ftile{position:relative;display:grid;justify-items:center;gap:6px;padding:22px 12px 16px;background:var(--tertiary);border:2px solid var(--primary);box-shadow:5px 5px 0 var(--secondary)}
.ftile svg{width:64%;max-width:110px;stroke:var(--primary);fill:none;stroke-width:3;stroke-linecap:round;stroke-linejoin:round}
.ftag{position:absolute;top:-2px;right:-2px;background:var(--secondary);color:var(--tertiary);font:700 13px/1 var(--sans);letter-spacing:.08em;text-transform:uppercase;padding:6px 9px}
.flabel{font:600 13px/1 var(--sans);letter-spacing:.12em;text-transform:uppercase}
.fsteps{grid-column:1/-1;list-style:none;margin:16px 0 0;padding:20px 0 0;border-top:2px solid var(--primary);display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:20px}
.fsteps li{display:grid;grid-template-columns:52px minmax(0,1fr);gap:14px;align-items:start;font-size:15px;line-height:1.5;color:var(--text-2)}
.fsteps b{display:block;color:var(--text);font-size:16px}
.fsteps svg{width:52px;height:52px;stroke:var(--secondary);fill:none;stroke-width:4;stroke-linecap:round;stroke-linejoin:round}
@media (max-width:800px){.freehero{grid-template-columns:minmax(0,1fr);padding-block:32px}.fsteps{grid-template-columns:minmax(0,1fr)}
 .ftiles{grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}.ftile{padding:14px 6px 10px}.flabel{font-size:10px}.ftag{font-size:10px;padding:4px 6px}}
.job{display:grid;gap:8px;align-content:start;background:var(--tertiary);border:2px solid var(--border-subtle);padding:20px}
.job .hed{font-size:20px;line-height:1.25;margin:0}.job .hed a{color:inherit;text-decoration:none}.job .hed a:hover{text-decoration:underline}
.job .employer{margin:0;font-weight:700;display:flex;flex-wrap:wrap;gap:4px 12px;align-items:center}
.job .pay{background:var(--secondary);color:var(--tertiary);font:700 13px/1 var(--sans);padding:5px 8px}
.job .dek{font-size:14px;line-height:1.55;margin:0}
.jobs{padding-block:0 64px}.jobs .qtabs{margin:12px 0 20px}
.joblist{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,320px),1fr));gap:20px}
.railbox.jobs .rail .job{width:300px}
.jobpage{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:40px;align-items:start;padding-block:0 32px}
.jobpage .box{display:grid;gap:14px}
@media (max-width:800px){.jobpage{grid-template-columns:minmax(0,1fr);gap:20px}}
.replybox{max-width:560px;width:calc(100% - 32px);border:2px solid var(--primary);background:var(--tertiary);color:var(--primary);padding:24px;border-radius:0}
.replybox::backdrop{background:rgba(1,36,56,.55)}
.replybox .close{position:absolute;top:8px;right:12px;background:none;border:0;font-size:28px;line-height:1;cursor:pointer;color:inherit}
.replybox form{position:relative;align-items:start}
.safenote{display:flex;gap:10px;align-items:flex-start}
.safenote svg{width:22px;height:22px;flex:none;fill:none;stroke:var(--secondary);stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.adrow{display:grid;gap:4px;justify-items:center;padding-block:16px}
.adlabel{font-size:10px;letter-spacing:.14em;color:var(--text-3)}
.adbanner{display:block;width:100%;max-width:728px;line-height:0;text-decoration:none}
.adbanner img{width:100%;height:auto;display:block;border:1px solid var(--border-subtle)}
.adbanner.house{display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:4px 16px;min-height:90px;line-height:1.3;
  padding:12px 20px;background:var(--surface);border:2px dashed var(--secondary);text-align:center}
.adbanner.house .script{font-size:30px;color:var(--secondary);line-height:1}
.adbanner.house .adtext{font:600 15px/1.4 var(--sans)}
.adbanner.house .adspot{font-size:11px;color:var(--text-2);flex-basis:100%}
.adbanner.house:hover{border-style:solid}
.adbanner.promo{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px 20px;min-height:90px;box-sizing:border-box;
  line-height:1.2;padding:12px 24px;color:var(--primary);border:8px solid transparent;
  background:linear-gradient(var(--tertiary),var(--tertiary)) padding-box,repeating-linear-gradient(-55deg,var(--secondary) 0 9px,var(--tertiary) 9px 18px) border-box}
.adbanner.promo .ptext{display:grid;gap:6px;text-align:left}
.adbanner.promo .script{font-size:22px;color:var(--secondary);line-height:1}
.adbanner.promo .retro{font-size:24px;line-height:1.05}
.adbanner.promo .adtext{font:500 14px/1.4 var(--sans);color:var(--text-2)}
.adbanner.promo.hot{background:linear-gradient(135deg,#d9531e 0%,var(--secondary) 55%,var(--secondary-dk) 100%);border:0;border-radius:18px;corner-shape:squircle;box-shadow:0 10px 30px -14px rgba(1,36,56,.45)}
.adbanner.promo.hot .script{color:var(--tertiary)}
.adbanner.promo.hot .retro{color:var(--tertiary);text-shadow:2px 2px 0 var(--primary)}
.adbanner.promo.hot .adtext{color:var(--tertiary)}
.adbanner.promo.hot .btn{background:var(--tertiary);color:var(--primary);border-color:var(--tertiary);border-radius:999px;corner-shape:squircle}
.adbanner.promo.hot:hover .btn{background:var(--primary);color:var(--tertiary);border-color:var(--primary)}
.ad.house.promo{border:8px solid transparent;background:linear-gradient(var(--tertiary),var(--tertiary)) padding-box,repeating-linear-gradient(-55deg,var(--secondary) 0 9px,var(--tertiary) 9px 18px) border-box}
.ad.house.promo .dek{font-size:14px;line-height:1.5;margin:0;color:var(--text-2)}
.evad.promo .flyer-img .script{font-size:34px}
.sponsortag{display:flex;align-items:center;gap:8px;margin-bottom:10px;text-decoration:none;font-size:11px;color:var(--text-2)}
.sponsortag img{height:28px;width:auto}
.sponsortag.house{border-bottom:1px dashed var(--secondary);letter-spacing:.1em}
.sponsortag.house:hover{color:var(--secondary)}
@media (max-width:600px){.sponsortag.house{display:none}}
.evad .flyer-img .script{font-size:40px;line-height:1.1;color:var(--secondary);text-align:center}
.evad .sponsor{color:var(--text-3)}
footer .wrap.sponsors{justify-content:center;gap:6px 14px;padding-block:14px;border-top:1px solid rgba(245,252,254,.18);font-size:14px}
footer .sponsors .caps{color:var(--secondary)}
footer .sponsors a{color:inherit}
.spots{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:20px}
.spot{background:var(--tertiary);border:2px solid var(--border-subtle);border-top:4px solid var(--secondary);padding:20px;display:grid;gap:6px;align-content:start}
.spot .code{font:700 13px/1 var(--caps);letter-spacing:.12em;color:var(--secondary)}
.spot h3{font:700 20px/1.25 var(--serif);margin:0}
.spot p{margin:0;font-size:14px;line-height:1.55}
.spot .price{position:static;display:inline-block;justify-self:start;font-size:14px;padding:6px 10px;margin-top:6px}
.fund .cause,.watch-head .cause{display:inline-block;justify-self:start;margin-inline:20px;background:var(--surface);border:1px solid var(--secondary);color:var(--secondary-dk);font:700 11px/1 var(--caps);letter-spacing:.1em;text-transform:uppercase;padding:5px 7px}
.fund .muted{font-size:13px;color:var(--text-2)}
.fund .share{display:flex;flex-wrap:wrap;gap:8px}
.causebox .script{display:block;font-size:28px;line-height:1.3;color:var(--secondary)}
.goal{position:absolute;right:14px;bottom:-26px;z-index:1;width:104px;height:104px;border-radius:50%;display:grid;place-content:center;justify-items:center;
  background:var(--secondary);color:var(--tertiary);border:3px solid var(--tertiary);outline:2px solid var(--secondary);transform:rotate(-8deg);text-align:center}
.goal-k{font:700 10px/1 var(--caps);letter-spacing:.16em;text-transform:uppercase;opacity:.9}
.goal-v{font:700 24px/1.05 var(--serif);margin:3px 0 2px;white-space:nowrap}.goal-v.long{font-size:19px}
.fund .photo{overflow:visible}.fund .photo>img,.fund .photo>.art{overflow:hidden}
.play{position:absolute;left:50%;top:50%;width:64px;height:64px;margin:-32px 0 0 -32px;border-radius:50%;background:rgba(1,36,56,.78);border:3px solid var(--tertiary)}
.play::after{content:"";position:absolute;left:24px;top:17px;border-style:solid;border-width:12px 0 12px 19px;border-color:transparent transparent transparent var(--tertiary)}
.photo.video{aspect-ratio:16/9;background:#000}.photo.video iframe{position:absolute;inset:0;width:100%;height:100%;border:0}
.photo.video.fb.tall{aspect-ratio:9/16;width:100%;max-width:360px;margin-left:auto;margin-right:auto}
.fund .tagline{font:700 10px/1 var(--caps);letter-spacing:.12em;text-transform:uppercase;color:var(--text-3)}
.fund .report{font-size:12px;color:var(--text-3);text-decoration:underline;justify-self:start}
.fund .report:hover{color:var(--secondary)}
.givebox{padding-block:0 48px}
.give{background:var(--surface);border:2px solid var(--border-strong);padding:18px clamp(14px,2.4vw,24px) 14px}
.give-top{display:flex;flex-wrap:wrap;align-items:end;justify-content:space-between;gap:10px 24px;margin-bottom:12px}
.give-top .script{display:block;margin-bottom:6px;font-size:24px;transform-origin:0 100%}
.give-top .retro{font-size:clamp(22px,2.6vw,32px);line-height:1}
.give-top p{margin:6px 0 0;max-width:60ch;font-size:14px;color:var(--text-2)}
.give .rail-head{margin-bottom:12px}.give .rail-head .label{padding-bottom:6px}
.give .rail{grid-auto-columns:calc((100% - 72px)/4)}
@media (max-width:960px){.give .rail{grid-auto-columns:calc((100% - 24px)/2.3)}}
@media (max-width:600px){.give .rail{grid-auto-columns:74%}}
.give .listing{gap:6px;padding-bottom:14px}.give .listing>:not(.photo){padding-inline:14px}
.give .listing .photo{aspect-ratio:16/10}.give .listing .hed{font-size:17px}
.give .listing .dek{font-size:13px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.give .fund .cause{margin-inline:14px;font-size:10px;padding:4px 6px}.give .fund .muted{font-size:12px}
.give .goal{width:80px;height:80px;bottom:-20px;right:10px}.give .goal-v{font-size:18px}.give .goal-v.long{font-size:15px}.give .goal-k{font-size:8px}
.give .give-note{margin-top:12px;padding-top:10px;font-size:12px}
.give-top .share{display:flex;flex-wrap:wrap;gap:8px}
.give .rail-head{border-bottom-color:var(--border-medium);margin-bottom:16px}
.give .railbox{padding:0}
.give .listing{border-color:var(--border-medium)}
.give-note{display:flex;gap:12px;align-items:flex-start;margin-top:20px;padding-top:16px;border-top:1px dashed var(--border-medium);font-size:13px;line-height:1.55;color:var(--text-2)}
.give-note b{color:var(--text)}
.give-note svg{flex:none;width:20px;height:20px;margin-top:1px;fill:none;stroke:var(--secondary);stroke-width:2}
.givefacts{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px 32px;margin:0;padding:24px clamp(16px,3vw,32px);background:var(--surface);border:2px solid var(--border-strong);list-style:none}
.givefacts li{font-size:14px;line-height:1.55;color:var(--text-2)}
.givefacts b{display:block;font:700 12px/1.3 var(--caps);letter-spacing:.1em;text-transform:uppercase;color:var(--text);margin-bottom:4px}
.workgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,420px),1fr));gap:24px}
.work{background:var(--tertiary);border:2px solid var(--border-strong);display:grid;gap:6px;align-content:start;padding-bottom:16px}
.work img{width:100%;height:auto;display:block;border-bottom:2px solid var(--border-strong);aspect-ratio:960/527;object-fit:cover;object-position:top}
.work h3{font:700 20px/1.25 var(--serif);margin:8px 16px 0}.work p{margin:0 16px;font-size:14px;line-height:1.55;color:var(--text-2)}.work .link{margin:4px 16px 0;justify-self:start}
.tiers{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:20px;align-items:stretch}
.tier{position:relative;background:var(--tertiary);border:2px solid var(--border-strong);padding:24px 20px;display:grid;gap:8px;align-content:start}
.tier.pick{border:3px solid var(--secondary);background:#ffffff}
.tier .picked{position:absolute;top:-13px;left:16px;background:var(--secondary);color:var(--tertiary);font-size:11px;padding:5px 8px}
.tier h3{font:700 22px/1.2 var(--serif);margin:0}
.tier .cost{margin:0;font-size:15px;color:var(--text-2)}.tier .cost b{font:700 36px/1 var(--serif);color:var(--secondary)}
.tier ul{margin:4px 0 8px;padding-left:18px;font-size:14px;line-height:1.55;display:grid;gap:4px}
.tier .btn{justify-self:start}
.deals{margin:24px 0 0;padding-left:18px;display:grid;gap:4px;font-size:15px}
.reqs{columns:2 320px;column-gap:40px}
.reqs li{break-inside:avoid;margin-bottom:10px;font-size:15px;line-height:1.6}
footer .wrap.credit{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:center;gap:4px 10px;text-align:center;
  padding-top:18px;padding-bottom:22px;border-top:1px solid rgba(245,252,254,.18);font:600 14px/1.4 var(--sans)}
footer .credit .script{font-size:26px;color:var(--secondary);line-height:1}
footer .credit small{flex-basis:100%;font:400 12px/1.6 var(--sans);opacity:.7}
footer .credit .legal{flex-basis:100%;display:flex;flex-wrap:wrap;justify-content:center;gap:4px 18px;font:600 13px/1.6 var(--sans)}
footer .credit .legal a{color:inherit;text-decoration:underline;text-underline-offset:3px}
.note.report{font-size:14px;opacity:.85;margin-bottom:32px}
footer .credit .legal.towns{font-weight:400;opacity:.85}
footer .credit .legal.joinin{align-items:baseline;padding:10px 0 4px;border-top:1px dashed rgba(245,252,254,.25)}
footer .credit .legal.joinin .script{font-size:24px;text-decoration:none;margin-right:4px}
.note.towns{font-size:15px;margin-top:8px}
.grid.events .slide.flyer{width:auto}
.vh{position:absolute;width:1px;height:1px;margin:-1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.legaltext h3{font:700 19px/1.3 var(--sans);margin:22px 0 4px}.legaltext ul{font-size:17px;line-height:1.65;margin:6px 0 0;padding-left:22px}.legaltext li{margin:4px 0}.legaltext ol.clusters{font-size:16px;line-height:1.6;margin:6px 0 0;padding-left:26px;columns:2;column-gap:32px}
@media (max-width:600px){.legaltext ol.clusters{columns:1}}
.picsteps{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:40px 32px;max-width:900px;padding-block:8px 24px}
@media (max-width:700px){.picsteps{grid-template-columns:minmax(0,1fr)}}
.picstep{margin:0;display:grid;gap:12px;align-content:start}.picstep figcaption{font-size:16px;line-height:1.55}
.picstep .n{display:inline-grid;place-items:center;width:28px;height:28px;border-radius:50%;background:var(--secondary);color:var(--tertiary);font:700 14px/1 var(--sans);margin-right:10px;vertical-align:1px}
.picstep img{width:100%;max-width:390px;height:auto;border:2px solid var(--border-subtle);display:block}.picshare{padding-bottom:48px}
.guide .steps{font-size:16px}.guide #faq~p{margin-bottom:12px}.guide .share{margin-top:28px}.tmpl{background:var(--tertiary);border:2px solid var(--border-subtle);border-left:4px solid var(--secondary);padding:16px 20px;margin-top:12px;display:grid;gap:8px}
.tmpl p{font-size:16px}.tmpl.jump ul{margin:0}.checks{list-style:none;padding-left:0}.checks li{padding-left:30px;position:relative}
.checks li::before{content:"";position:absolute;left:2px;top:5px;width:16px;height:16px;border:2px solid var(--secondary);border-radius:3px;corner-shape:squircle}
.legaltext{max-width:760px;padding-block:8px 40px}.legaltext .hed{font-size:24px;margin:28px 0 6px}.legaltext p{font-size:17px;line-height:1.65;margin:0}

/* sports: athlete cards and tournament brackets */
.athlete .sport{color:var(--secondary)}
.bracketbox{display:grid;gap:12px;margin-bottom:40px}
.bracketbox .rail-head{margin:0}
.bracketbox h3.hed{font-size:24px;line-height:1.2;margin:0}
.bracket{display:grid;grid-template-columns:repeat(var(--rounds),minmax(190px,1fr));gap:0;overflow-x:auto;overscroll-behavior-x:contain;
  background:var(--tertiary);border:2px solid var(--border-strong);border-top:4px solid var(--secondary);padding:16px 0}
.round{display:grid;grid-template-rows:auto 1fr;padding:0 16px;border-left:2px dashed var(--border-medium)}
.round:first-child{border-left:0}
.round h4{margin:0 0 12px;font-size:12px;letter-spacing:.12em;color:var(--text-2)}
.games{display:flex;flex-direction:column;justify-content:space-around;gap:16px}
.game{border:2px solid var(--border-strong);background:#ffffff}
.team{display:flex;justify-content:space-between;gap:12px;padding:8px 10px;font:400 15px/1.3 var(--sans)}
.team+.team{border-top:1px solid var(--border-subtle)}
.team b{font-variant-numeric:tabular-nums;min-width:2ch;text-align:right}
.team.won{background:var(--secondary);color:var(--tertiary);font-weight:700}
.trophy{display:grid;justify-items:center;gap:8px;text-align:center}
.trophy svg{width:72px;height:72px;fill:none;stroke:var(--secondary);stroke-width:4;stroke-linecap:round;stroke-linejoin:round}
.trophy .hed{font:700 22px/1.2 var(--serif)}

/* birthday shout-outs: front page box and birthdays.html */
.bday{display:grid;gap:24px;padding:32px clamp(16px,3vw,32px);justify-items:center;text-align:center}
.bday-head{display:grid;justify-items:center;gap:6px}
.bday-head .script{margin-bottom:4px}
.bday-head .muted{margin:8px 0 0}
.bday-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr));gap:16px;width:100%}
.bday-card{background:linear-gradient(160deg,#ffffff 0%,#dbf4fc 100%);border:0;border-radius:18px;corner-shape:squircle;padding:28px 22px 26px;display:grid;gap:10px;justify-items:center;align-content:start;
  box-shadow:0 10px 30px -14px rgba(1,36,56,.35);transition:transform .2s ease,box-shadow .2s ease}
.bday-card:hover{transform:translateY(-3px);box-shadow:0 16px 36px -14px rgba(1,36,56,.45)}
.bday-cake{width:56px;height:56px;border-radius:50%;background:var(--secondary);color:var(--tertiary);display:grid;place-items:center;line-height:0}
.bday-cake svg{width:30px;height:30px}
.bday-photo{width:120px;height:120px;border-radius:50%;object-fit:cover;border:4px solid var(--secondary);box-shadow:0 6px 18px -8px rgba(1,36,56,.5)}
.bday-gift{display:inline-flex;align-items:center;gap:6px;margin-top:4px;padding:9px 16px;border-radius:999px;corner-shape:squircle;background:#00b33f;color:#fff;font:700 14px/1 var(--sans);text-decoration:none}
.bday-gift:hover{filter:brightness(.93)}
.bday-card .kicker{color:var(--secondary);letter-spacing:.16em}
.bday-name{font:700 clamp(24px,3vw,30px)/1.15 var(--serif);margin:0;overflow-wrap:anywhere}
.bday-msg{font:italic 400 16px/1.55 var(--serif);margin:0;color:var(--text);overflow-wrap:anywhere}
.bday-from{margin:0;color:var(--text-2)}
.bdays .bday-card{height:100%;box-sizing:border-box;text-align:center}
.bdays .rail{padding:6px 4px 22px;margin:-6px -4px -18px}
.bdays .rail:focus,.bdays .rail:focus-visible{outline:none;box-shadow:none}
.bday-card.add{background:var(--secondary);color:var(--tertiary);text-decoration:none;align-content:center}
.bday-card.add .kicker,.bday-card.add .bday-from{color:var(--tertiary)}
.bday-card.add .plus{width:56px;height:56px;border-radius:50%;background:var(--tertiary);color:var(--secondary);display:grid;place-items:center;font:700 34px/1 var(--sans)}
.bday-acts{justify-content:center;width:100%}.bday-acts .btn{flex:0 1 280px}
/* Shout-Outs banner beside the logo: two colors only */
.so-banner{display:flex;align-items:center;gap:18px;max-width:728px;min-height:90px;box-sizing:border-box;padding:14px 22px;background:var(--secondary);color:var(--tertiary);text-decoration:none}
.so-banner:hover{background:var(--secondary-dk)}
.so-plus{flex:0 0 auto;width:56px;height:56px;border-radius:50%;background:var(--tertiary);color:var(--secondary);display:grid;place-items:center;font:700 34px/1 var(--sans)}
.so-btext{display:grid;gap:4px;min-width:0}
.so-kinds,.so-sub{color:var(--tertiary);font-size:11px;letter-spacing:.14em}
.so-big{font:700 clamp(24px,2.6vw,32px)/1.05 var(--serif);color:var(--tertiary)}
@media (max-width:700px){.so-banner{gap:12px;padding:12px 14px;min-height:0}.so-plus{width:42px;height:42px;font-size:26px}.so-big{font-size:22px}.so-kinds{font-size:9.5px;letter-spacing:.1em}.so-sub{font-size:9.5px}}
/* Shout-Outs tab (shoutouts.html) */
.so-cats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;margin-top:8px;margin-bottom:36px}
@media (max-width:600px){.so-cats{grid-template-columns:1fr 1fr;gap:10px}.so-tile{padding:16px 14px}.so-tile .hed{font-size:18px}}
.so-tile{display:grid;gap:6px;align-content:start;padding:20px 18px;border-radius:18px;corner-shape:squircle;background:linear-gradient(160deg,#f5fcfe 0%,#fee8d8 100%);
  color:var(--text);text-decoration:none;box-shadow:0 10px 30px -14px rgba(1,36,56,.35);transition:transform .2s ease}
.so-tile:hover{transform:translateY(-3px)}
.so-tile .so-emoji{font-size:30px;line-height:1}
.so-tile .hed{font:700 20px/1.2 var(--serif)}
.so-tile .dek{font:400 14px/1.45 var(--sans);color:var(--text-2)}
.so-tile .more-link{color:var(--secondary)}
.so-icon{font-size:28px;line-height:1}
.so-chips{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 16px}
.so-chip{border:2px solid var(--secondary);background:none;color:var(--secondary);border-radius:999px;corner-shape:squircle;padding:7px 14px;font:700 12px/1 var(--sans);letter-spacing:.08em;text-transform:uppercase;cursor:pointer}
.so-chip[aria-pressed=true]{background:var(--secondary);color:var(--tertiary)}
.so-latest{margin-top:36px}.so-latest + .formbox{margin-top:36px}
.so-latest .bday-grid{margin-top:4px}
.so-memory{background:linear-gradient(160deg,#f5fcfe 0%,#e6f2f7 100%)}.so-memory .kicker{color:var(--text-2)}.so-memory .bday-cake{background:var(--text-2)}
.bday-date{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);gap:8px}
.bday-extra{display:grid;grid-template-columns:minmax(0,1fr);gap:20px;padding:16px;background:var(--surface)}

.verify{display:grid;gap:12px;background:var(--tertiary);border:2px solid var(--border-subtle);border-top:4px solid var(--secondary);padding:clamp(16px,3vw,32px)}
.verify .script{margin-bottom:16px}.verify p{margin:0}
.verify .row{display:flex;gap:12px;flex-wrap:wrap}.verify [data-v-code]{flex:0 1 200px;font:700 22px/1 var(--sans);letter-spacing:.3em;text-align:center}

/* forms and the admin desk */
.formbox{padding-block:0 64px;scroll-margin-top:72px}
.formbox .label{margin-bottom:24px}
form.sunny{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:20px 24px;background:var(--tertiary);border:2px solid var(--border-subtle);border-top:4px solid var(--secondary);padding:clamp(16px,3vw,32px)}
@media (max-width:700px){form.sunny{grid-template-columns:minmax(0,1fr)}}
.fld{display:grid;gap:6px;min-width:0}.fld.wide,.wide{grid-column:1/-1}
.fld>.caps{color:var(--text)}
.hint{font:400 13px/1.5 var(--sans);color:var(--text-2);margin:0}
input:not([type=checkbox]):not([type=file]),select,textarea{font:400 16px/1.4 var(--sans);color:var(--text);background:#ffffff;border:2px solid var(--border-medium);border-radius:0;padding:10px 12px;min-height:44px;width:100%;box-sizing:border-box}
textarea{resize:vertical;min-height:120px}
input:focus,select:focus,textarea:focus{outline:none;border-color:var(--primary);box-shadow:var(--ring)}
input[type=file]{font:400 14px/1.4 var(--sans)}
.check{display:flex;gap:10px;align-items:flex-start;font-size:14px;line-height:1.5}
.check input{width:20px;height:20px;margin-top:2px;accent-color:var(--secondary)}
.hp{position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden}
.submitrow{display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.formmsg{font:600 14px/1.4 var(--sans);color:var(--secondary-dk);margin:0}
.formnote{grid-column:1/-1;margin:0;padding:12px 16px;background:var(--surface);font-size:14px}
.btn:disabled{opacity:.35;cursor:not-allowed}
.signin{background:var(--surface);padding:16px;gap:8px}
.btn.social{background:#fff;color:#1f1f1f;border-color:#747775;text-transform:none;letter-spacing:0;font-size:15px;padding:10px 16px}
.btn.social svg{width:20px;height:20px;flex:none}.socialrow{display:flex;gap:12px;flex-wrap:wrap;margin:8px 0}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.row input{flex:1 1 220px;width:auto}
.thanks{background:var(--tertiary);border:2px solid var(--border-subtle);border-top:4px solid var(--secondary);padding:32px;text-align:center;display:grid;justify-items:center;gap:8px}
.thanks .script{font-size:40px;color:var(--secondary)}
.admin{padding-block:0 64px;display:grid;gap:24px}
.admin .box{max-width:560px;justify-self:center;width:100%}
.logform{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr) auto;gap:8px}
@media (max-width:600px){.logform{grid-template-columns:minmax(0,1fr)}}
.deskbar{display:grid;gap:8px;margin-bottom:16px}
.qtabs{display:flex;flex-wrap:wrap;gap:0 8px}
.queue{display:grid;gap:16px}
  background:var(--secondary);color:var(--tertiary);border:2px solid var(--secondary);box-shadow:inset 0 0 0 6px var(--secondary),inset 0 0 0 8px var(--primary)}
.qitem.pick{grid-template-columns:120px minmax(0,1fr);padding:12px;align-items:center}.qitem.pick .hed{font-size:18px;margin:4px 0 8px}
.qitem.pick.on{border-color:var(--secondary);background:var(--surface)}.qitem.pick .qphoto img{aspect-ratio:3/2;object-fit:cover;width:100%;display:block}
.qitem{display:grid;grid-template-columns:200px minmax(0,1fr);gap:20px;background:var(--tertiary);border:2px solid var(--border-subtle);padding:20px}
.qitem:not(:has(.qphoto)){grid-template-columns:minmax(0,1fr)}
@media (max-width:700px){.qitem{grid-template-columns:minmax(0,1fr)}}
.qphoto img{width:100%;aspect-ratio:4/3;object-fit:cover;display:block}
.qbody{display:grid;gap:8px;align-content:start;min-width:0}
.qbody .hed{font-size:22px;line-height:1.2}
.qtext{margin:0;white-space:pre-line;font-size:15px}
.facts{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:2px 12px;margin:0;font-size:13px}
.facts dt{font-weight:700}.facts dd{margin:0;overflow-wrap:anywhere}
.btn.ghost{border-color:transparent;background:none}.btn.ghost:hover{color:var(--secondary-dk);background:none}

/* community pages */
.pagehead{padding-block:48px 32px;text-align:center;display:grid;justify-items:center;gap:4px}
.pagehead .retro{margin:0}
.pagehead .intro{max-width:60ch;margin:16px 0 0;font-size:18px;line-height:1.65;color:var(--text-2)}
.card .art.sm,.path .art.sm,.role .art.sm{width:56px;height:56px;display:block}
.art.sm svg{width:100%;height:100%;fill:none;stroke:var(--primary);stroke-width:4;stroke-linecap:round;stroke-linejoin:round}
.path .hed,.role .hed{font-size:24px;line-height:1.2}
.path .dek,.role .dek{-webkit-line-clamp:unset;display:block}
.grid.four{grid-template-columns:repeat(4,minmax(0,1fr))}
@media (max-width:960px){.grid.four{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:600px){.grid.four{grid-template-columns:minmax(0,1fr)}}
.meta .tag{color:var(--secondary-dk);font-weight:700}
.bizhero .photo{aspect-ratio:16/9;max-height:460px}
.lead h1.hed{font-size:clamp(34px,4.6vw,56px);line-height:1.05;letter-spacing:-.02em;margin:0}

/* candy stripes: the one decorative brand element, used as trim only */
.stripes{height:14px;background:repeating-linear-gradient(-55deg,var(--secondary) 0 9px,var(--tertiary) 9px 18px)}
footer{background:var(--primary);color:var(--tertiary)}
footer .sky{display:block;width:100%;height:auto;color:var(--tertiary);opacity:.12}
footer .wrap{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:16px 48px;padding-block:24px 32px}
footer .logo{width:220px;line-height:0}footer .logo svg{width:100%;height:auto}
footer p{margin:0;max-width:56ch;font-size:14px;line-height:1.6;opacity:.85}



/* magazine front: ticker, lead + stack, sidebar, labelled rules with "Explore all" */
.ticker{background:var(--primary);color:var(--tertiary)}
.ticker-in{display:flex;align-items:stretch;gap:0;overflow:hidden}
.tick-label{flex:none;display:flex;align-items:center;gap:8px;padding:12px 18px 10px 0;margin-right:16px;border-right:2px solid var(--secondary);
  font:700 12px/1 var(--caps);letter-spacing:.12em;text-transform:uppercase;color:var(--tertiary);white-space:nowrap}
.tick-label::before{content:"";width:10px;height:10px;background:var(--secondary)}
.tick-viewport{flex:1;min-width:0;overflow:hidden;mask-image:linear-gradient(90deg,transparent,#000 24px,#000 calc(100% - 24px),transparent)}
.tick-track{display:flex;width:max-content;animation:tick 70s linear infinite}
.tick-dup{display:flex}
.ticker:hover .tick-track,.ticker:focus-within .tick-track{animation-play-state:paused}
.tick-track a{display:flex;align-items:center;gap:10px;padding:10px 28px 10px 0;color:var(--tertiary);text-decoration:none;font:600 14px/1.3 var(--sans);white-space:nowrap}
.tick-track a:hover{color:#f3b38f}
.tick-tag{background:var(--secondary);color:var(--tertiary);font:700 10px/1 var(--caps);letter-spacing:.1em;text-transform:uppercase;padding:5px 7px 3px}
@keyframes tick{to{transform:translateX(-50%)}}
@media (prefers-reduced-motion:reduce){.tick-track{animation:none}.tick-dup{display:none}.tick-viewport{overflow-x:auto;mask-image:none}}
@media (max-width:600px){.tick-label{font-size:0;gap:0;padding-right:12px;margin-right:12px}.tick-label::before{width:12px;height:12px}}
.mag-head{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;border-bottom:2px solid var(--primary);margin-bottom:20px}
.mag-label{white-space:nowrap;margin:0;background:var(--primary);color:var(--tertiary);font:700 12px/1 var(--caps);letter-spacing:.12em;text-transform:uppercase;padding:9px 12px 7px}
.explore{white-space:nowrap;font:700 11px/1 var(--caps);letter-spacing:.12em;text-transform:uppercase;color:var(--text-2);text-decoration:none;padding:8px 0}
.explore:hover{color:var(--secondary)}
.mag{background:var(--tertiary);display:grid;grid-template-columns:minmax(0,2.4fr) minmax(0,1fr);gap:40px;padding-block:32px 56px}
.mag-grid{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);gap:24px;align-items:start}
.mag .lead{border-bottom:3px solid var(--secondary)}
.mag .lead .hed{font-size:clamp(30px,3vw,40px)}
.mag .lead .dek{font-size:17px;line-height:1.6}
.mag-stack{display:grid;gap:20px}
.midcard{display:grid;gap:8px;align-content:start;padding-bottom:20px;border-bottom:1px solid var(--border-subtle)}
.midcard:last-child{border-bottom:0;padding-bottom:0}
.midcard .photo{margin-bottom:4px}
.midcard .hed{font-size:20px;line-height:1.22;letter-spacing:-.01em;margin:0}
.mag-side{min-width:0}
.mag-side .brief{grid-template-columns:84px minmax(0,1fr)}
.mag-side .brief .photo{grid-column:1;grid-row:1}
.mag-side .brief > div{grid-column:2;grid-row:1}
@media (max-width:1100px){.mag{grid-template-columns:minmax(0,1fr);gap:32px}.mag-side .brief{padding-inline:8px}}
@media (min-width:601px) and (max-width:1100px){.mag-side{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));column-gap:24px}.mag-side .mag-head{grid-column:1/-1}}
@media (max-width:760px){.mag-grid{grid-template-columns:minmax(0,1fr)}.mag-stack{grid-template-columns:repeat(2,minmax(0,1fr))}.midcard{border-bottom:0;padding-bottom:0}}
@media (max-width:600px){.mag{padding-block:20px 40px}.mag-stack{grid-template-columns:minmax(0,1fr)}.midcard{border-bottom:1px solid var(--border-subtle);padding-bottom:20px}}

/* ===== NewsFlash structure, Sunny orange accent (2026) ===== */
:root{--primary:#141414;--text:#1b1b1b;--text-2:#5a5a5a;--text-3:#8c8c8c;--tertiary:#fff;--surface:#f3f3f3;--surface-raised:#e9e9e9;
  --border-subtle:#e6e6e6;--border-medium:#d4d4d4;--border-strong:#141414}
html{background:#fff}html::before{display:none}
.sheet,.sheet:is(*){max-width:none;margin:0;border:0;background:#fff}
@media (max-width:1264px){.sheet{margin:0}}@media (max-width:600px){.sheet{margin:0;background:#fff}}
.wrap{max-width:1200px;margin-inline:auto;box-sizing:border-box}
.stripes{height:4px;background:var(--secondary)}
.photo img{filter:none}
.hed{font-family:var(--sans);font-weight:800;letter-spacing:-.01em}
.kicker{color:var(--secondary)}
.topbar{background:var(--primary);color:#fff}
.topbar-in{display:flex;justify-content:space-between;align-items:center;gap:16px;padding-block:8px;font-size:10.5px}
.topbar-mid{opacity:.7}
.topshare{display:flex;align-items:center;gap:6px;color:#fff;text-decoration:none}.topshare svg{width:12px;height:12px;fill:currentColor}
.topshare:hover{color:var(--secondary)}
.plate{display:grid;grid-template-columns:minmax(220px,340px) minmax(0,728px);justify-content:space-between;align-items:center;gap:32px;padding-block:22px}
.plate-ad .adrow{padding:0}.plate-ad .adbanner{min-height:90px;max-width:728px}
.plate-ad .adbanner.promo{padding:14px 20px}
.plate-ad .adbanner.promo .retro{font-size:22px}
.navbar{border-block:1px solid var(--border-subtle);box-shadow:0 2px 0 rgba(0,0,0,.03)}
.navbar .strip{display:flex;justify-content:space-between;align-items:stretch;flex-wrap:nowrap;gap:12px;padding-block:0}
.navbar .navgroup{display:flex;align-items:stretch;gap:0;overflow-x:auto;scrollbar-width:none}
.navbar .navgroup a,.navbar .navbtn{display:flex;align-items:center;padding:15px 13px 13px;color:var(--text);font-size:11.5px}
.navbar .navgroup a:hover,.navbar .navbtn:hover{color:var(--secondary)}
.navbar .navgroup a.on{background:var(--secondary);color:#fff}
.navbar .navcta{align-self:center;background:var(--primary);color:#fff;padding:9px 14px 8px;white-space:nowrap;text-decoration:none}
.navbar .navcta:hover{background:var(--secondary);color:#fff}
.navbar .navsearch{align-self:center;display:inline-flex;align-items:center;justify-content:center;width:44px;height:44px;margin-left:auto;flex:none;color:var(--text)}
.navbar .navsearch:hover,.navbar .navsearch.on{color:var(--secondary)}
.ticker{display:flex;align-items:stretch;gap:0;margin-block:20px 0;background:none;color:var(--text)}
.ticker>*{border-block:1px solid var(--border-subtle)}
.tick-label{flex:none;display:flex;align-items:center;margin:0;padding:0 16px;background:var(--secondary);color:#fff;border:0;
  font:700 12px/1 var(--caps);letter-spacing:.12em;text-transform:uppercase}
.tick-label::before{display:none}
.tick-list{flex:1;min-width:0;list-style:none;margin:0;padding:0 16px;position:relative;border-left:0}
.tick-list li{display:none}.tick-list li.on{display:block;animation:tickin .35s ease}
.tick-list a{display:flex;align-items:center;gap:10px;padding:11px 0 10px;color:var(--text);text-decoration:none;font:600 14px/1.3 var(--sans);
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tick-list a:hover{color:var(--secondary)}
.tick-tag{flex:none;background:none;color:var(--text-3);font:700 10px/1 var(--caps);letter-spacing:.1em;text-transform:uppercase;padding:0}
.tick-nav{display:flex;border-left:0}
.tick-nav button{width:36px;border:1px solid var(--border-subtle);border-block:0;background:#fff;color:var(--text);font-size:20px;line-height:1;cursor:pointer}
.tick-nav button+button{border-left:0}
.tick-nav button:hover{background:var(--secondary);color:#fff;border-color:var(--secondary)}
@keyframes tickin{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion:reduce){.tick-list li.on{animation:none}}
.hero{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:4px;padding-block:20px 8px}
.hero.solo{grid-template-columns:1fr}
.hero-side{display:grid;grid-template-rows:1fr 1fr;gap:4px}
.lead-car{position:relative;min-width:0;background:#222}
.lc-track{display:flex;overflow-x:auto;scroll-snap-type:x mandatory;scrollbar-width:none;overscroll-behavior-x:contain;height:100%}
.lc-track::-webkit-scrollbar{display:none}
.lc-track>.ov{flex:0 0 100%;scroll-snap-align:start;scroll-snap-stop:always}
.lc-nav{position:absolute;top:14px;right:14px;display:flex;align-items:center;gap:6px;background:rgba(0,0,0,.45);padding:4px 6px;z-index:2}
.lc-arrow{width:30px;height:30px;border:0;background:transparent;color:#fff;font-size:26px;line-height:1;cursor:pointer;padding:0 0 3px}
.lc-arrow:hover,.lc-arrow:focus-visible{background:var(--secondary)}
.lc-dots{display:flex;gap:6px}
.lc-dots button{width:9px;height:9px;padding:0;border:1.5px solid #fff;background:transparent;border-radius:50%;cursor:pointer}
.lc-dots button[aria-current]{background:#fff}
@media (max-width:760px){.lc-nav{top:10px;right:10px}.lc-arrow{display:none}.lc-dots button{width:8px;height:8px}}
.ov{position:relative;overflow:hidden;background:#222;min-height:0}
.ov.big{aspect-ratio:16/10}
.ov .photo{position:absolute;inset:0;aspect-ratio:auto;height:100%}
.ov .photo img{transition:transform .6s ease}.ov:hover .photo img{transform:scale(1.04)}
.ov-text{position:absolute;inset:auto 0 0;display:grid;justify-items:start;gap:8px;padding:70px 22px 18px;color:#fff;pointer-events:none;
  background:linear-gradient(rgba(0,0,0,0),rgba(0,0,0,.82))}
.ov-text a{pointer-events:auto}
.ov .kicker{background:var(--secondary);color:#fff;padding:5px 8px 3px}
.ov .hed{margin:0;color:#fff;font-size:clamp(16px,1.6vw,20px);line-height:1.2;text-wrap:balance}
.ov.big .hed{font-size:clamp(22px,3vw,36px);line-height:1.1}
.ov-meta{font:500 12px/1.3 var(--sans);opacity:.85}
.nf{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:40px;padding-block:28px 12px}
.nf-col,.nf-side{display:grid;gap:12px;align-content:start}
.nf-side{gap:20px}
.mag-head{align-items:center;border-bottom:1px solid var(--border-subtle);margin-bottom:6px;padding-bottom:10px}
.mag-label{background:none;color:var(--text);border-left:4px solid var(--secondary);padding:2px 0 0 10px;
  font:800 19px/1.1 var(--sans);letter-spacing:-.01em;text-transform:none}
.explore{color:var(--text-2)}.explore:hover{color:var(--secondary)}
.mag-head .sections{position:static;background:none;border:0;display:flex;gap:2px;overflow-x:auto;scrollbar-width:none;min-width:0}
.mag-head .sections .tab{border:0;background:none;padding:4px 8px;font:600 12px/1.2 var(--sans);text-transform:none;letter-spacing:0;color:var(--text-2);white-space:nowrap;box-shadow:none}
.mag-head .sections .tab .n{display:none}
.mag-head .sections .tab:hover,.mag-head .sections .tab[aria-pressed="true"]{color:var(--secondary);box-shadow:none}
.trend{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:24px;margin-bottom:28px}
.tcard{display:grid;gap:8px;align-content:start}
.tcard .hed{margin:4px 0 0;font-size:24px;line-height:1.15}
.tcard .dek{margin:0;color:var(--text-2);font-size:15px;line-height:1.6}
.trend-list,.side-list{display:grid;gap:16px;align-content:start}
.thumb{display:grid;grid-template-columns:104px minmax(0,1fr);gap:14px;align-items:start}
.thumb .photo{aspect-ratio:4/3}
.thumb>div{display:grid;gap:4px}
.thumb .kicker{font-size:10px}
.thumb .hed{margin:0;font-size:15px;line-height:1.3}
.tdate{font:500 12px/1.2 var(--sans);color:var(--text-3)}
.around{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:24px}
.around .midcard{display:grid;gap:8px;align-content:start}
.around .hed{margin:0;font-size:17px;line-height:1.25}
.nf-side .side-list .thumb{grid-template-columns:84px minmax(0,1fr)}
.watch{background:#141414}
.w-slide{position:absolute;inset:0}
.w-media{position:absolute;inset:0;background:radial-gradient(circle at 75% 25%,rgba(217,83,30,.55),transparent 55%),linear-gradient(135deg,#2a2a2a,#0d0d0d)}
.w-media img,.w-media iframe{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;border:0;display:block}
.ov.watch:hover .w-media img{transform:scale(1.04)}.w-media img{transition:transform .6s ease}
.w-play{position:absolute;inset:0;width:100%;border:0;padding:0 0 18%;background:none;cursor:pointer;display:grid;place-items:center}
.w-play span{width:54px;height:54px;border-radius:50%;background:var(--secondary);display:grid;place-items:center;box-shadow:0 4px 18px rgba(0,0,0,.4);transition:transform .2s}
.w-play span::after{content:"";margin-left:4px;border-style:solid;border-width:10px 0 10px 17px;border-color:transparent transparent transparent #fff}
.w-play:hover span,.w-play:focus-visible span{transform:scale(1.1)}
.watch .ov-text{z-index:1;padding-top:90px;background:linear-gradient(rgba(0,0,0,0),rgba(0,0,0,.6) 40%,rgba(0,0,0,.92))}
.watch .hed{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.w-play{padding:14px!important;place-items:start!important}
.watch.playing .ov-text,.watch.playing .w-dots,.watch.playing .w-bar{display:none}
.w-dots{position:absolute;top:12px;right:12px;z-index:2;display:flex;gap:6px}
.w-dots button{width:9px;height:9px;padding:0;border:1.5px solid #fff;border-radius:50%;background:transparent;cursor:pointer}
.w-dots button[aria-current]{background:var(--secondary);border-color:var(--secondary)}
.w-bar{position:absolute;left:0;bottom:0;z-index:2;height:3px;width:0;background:var(--secondary)}
.w-bar.run{animation:wbar 10s linear forwards}
.watch:hover .w-bar,.watch:focus-within .w-bar{animation-play-state:paused}
@keyframes wbar{to{width:100%}}
@media (prefers-reduced-motion:reduce){.w-bar{display:none}}
.w-share{display:inline-flex;align-items:center;gap:5px;margin-left:12px;padding:3px 8px 2px;border:1px solid rgba(255,255,255,.6);color:#fff;
  font:700 10px/1.4 var(--caps);letter-spacing:.1em;text-transform:uppercase;text-decoration:none;pointer-events:auto}
.w-share svg{width:11px;height:11px;fill:currentColor}.w-share:hover{background:var(--secondary);border-color:var(--secondary)}
.watch-page{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(0,1fr);gap:32px;align-items:start;padding-block:28px}
.watch.solo{aspect-ratio:16/9}
.watch.solo.tall{aspect-ratio:9/16;width:100%;max-width:400px;justify-self:center}
.w-slide.tall .w-media img{object-fit:contain}
.w-slide.tall .w-media iframe{left:50%;right:auto;width:auto;height:100%;aspect-ratio:9/16;transform:translateX(-50%)}
.watch-body{display:grid;gap:10px;align-content:start}
.watch-body h1.hed{margin:0;font-size:clamp(26px,3vw,36px);line-height:1.12}
.watch-body .host{margin:0;color:var(--text-2)}
.watch-body .dek{color:var(--text-2);font-size:16px;line-height:1.65}.watch-body .dek p{margin:0 0 10px}
.watch-body .share{display:flex;flex-wrap:wrap;align-items:center;gap:10px 20px;margin-top:4px}.watch-body .share .textbtn{padding:0}
.watch-body .note{margin:6px 0 0;font-size:14px;color:var(--text-2)}
.watch-more{padding-block:12px 32px}
.watch-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:24px}
.watch-tile{display:grid;gap:8px;text-decoration:none;color:var(--text)}
.watch-tile .w-media{position:relative;aspect-ratio:16/9;overflow:hidden}
.watch-tile .hed{font-size:17px;line-height:1.25}.watch-tile:hover .hed{color:var(--secondary)}
@media (max-width:860px){.watch-page,.watch-grid{grid-template-columns:1fr}}
.first{display:grid;justify-items:center;align-content:center;text-align:center;gap:8px;padding:26px 20px;box-sizing:border-box;
  border:2px dashed var(--secondary);background:#fff4ec;color:var(--text);text-decoration:none}
.first:hover{background:#ffeee2}
.first-logo img{display:block;width:min(200px,80%);height:auto;margin-inline:auto}
.first .kicker{margin-top:4px}
.first .hed{font-family:var(--serif);font-weight:700;font-size:22px;line-height:1.15}
.first .dek{margin:0;color:var(--text-2);font-size:14px;line-height:1.5;max-width:34ch}
.first .btn{margin-top:6px}
.first-wrap{max-width:520px;margin:8px auto 0}
.first-wrap .first{padding:34px 28px}
.first-wrap .first-logo img{width:min(260px,80%)}
.watch.big{aspect-ratio:16/9}
.watch.big .hed{font-size:clamp(20px,2.6vw,32px)}
.watch-hub{padding-block:8px 20px}
.watch-tile .w-play{position:absolute;inset:0;padding:12px;place-items:start}
.watch-tile .w-play span{width:40px;height:40px}.watch-tile .w-play span::after{border-width:8px 0 8px 13px;margin-left:3px}
.givebox{padding-block:24px 40px}
.watch-layout{display:grid;grid-template-columns:minmax(0,1fr) 340px;gap:40px;align-items:start;padding-block:28px 12px}
.watch-layout.solo{grid-template-columns:minmax(0,860px);justify-content:center}
.watch-main{display:grid;gap:18px;min-width:0}
.watch-head{display:grid;gap:8px;padding-bottom:18px;border-bottom:1px solid var(--border-subtle)}
.watch-head .kicker{text-decoration:none}
.watch-head h1.hed{margin:0;font-size:clamp(26px,2.8vw,36px);line-height:1.1;text-wrap:balance}
.watch-meta{margin:0;color:var(--text-2)}
.watch-head .share{display:flex;flex-wrap:wrap;align-items:center;gap:10px 16px;margin-top:6px}
.watch-head .share .btn{padding:10px 16px 9px}.watch-head .share .textbtn{padding:0}
.badgecode{display:block;width:100%;box-sizing:border-box;font:13px/1.45 ui-monospace,Menlo,Consolas,monospace;color:var(--ink,#012438);background:#fff;border:1px solid #B4CFDB;padding:10px;resize:vertical;margin:4px 0 12px}
.badgebox img{max-width:100%;height:auto}
.follow-card{display:flex;gap:16px;align-items:flex-start;background:var(--surface);border-left:4px solid #1877F2;padding:18px 22px;margin:18px 0}
.follow-card .fc-logo{border-radius:50%;flex:none}
.follow-card .fc-name{font-weight:700;margin:0 0 4px;display:flex;align-items:center;gap:6px}
.follow-card .vbadge{width:18px;height:18px;flex:none}
.follow-card .fc-dek{margin:0 0 10px}
.follow-card .share{margin:0}
.wu-card{position:relative;background:var(--surface);border-left:4px solid var(--secondary);padding:22px 26px 18px}
.wu-head{margin:0 0 12px;font:800 18px/1.2 var(--sans)}
.wu-body{max-height:340px;overflow:hidden;position:relative;font-size:16px;line-height:1.7;color:var(--text)}
.wu-card:not(.open) .wu-body::after{content:"";position:absolute;inset:auto 0 0;height:90px;background:linear-gradient(rgba(243,243,243,0),var(--surface))}
.wu-card.open .wu-body{max-height:none}
.wu-body p{margin:0 0 14px;max-width:68ch}
.wu-label{margin:22px 0 10px;font:700 12px/1.3 var(--caps);letter-spacing:.14em;text-transform:uppercase;color:var(--secondary)}
.wu-label:first-child{margin-top:0}
.wu-list{list-style:none;margin:0 0 16px;padding:0;display:grid;gap:10px;max-width:68ch}
.wu-list li{position:relative;padding-left:22px}
.wu-list li::before{content:"";position:absolute;left:2px;top:.62em;width:8px;height:8px;background:var(--secondary)}
.wu-list li.has-ts{display:flex;gap:12px;padding-left:0}.wu-list li.has-ts::before{display:none}
.wu-ts{flex:none;min-width:52px;text-align:center;box-sizing:border-box;font:700 12px/1.9 var(--sans);color:#fff;background:var(--primary);padding:0 8px;text-decoration:none;height:fit-content}
a.wu-ts:hover{background:var(--secondary)}
.wu-body a:not(.wu-ts){color:var(--secondary-dk);text-decoration:underline;text-underline-offset:3px}
.wu-tags{display:flex;flex-wrap:wrap;gap:6px}.wu-tags span{font:600 12px/1 var(--sans);color:var(--text-2);background:#fff;border:1px solid var(--border-medium);padding:6px 9px}
.wu-more{margin-top:10px;border:0;background:none;padding:0;cursor:pointer;font:700 12px/1.4 var(--caps);letter-spacing:.12em;text-transform:uppercase;color:var(--text);
  text-decoration:underline;text-decoration-color:var(--secondary);text-decoration-thickness:2px;text-underline-offset:5px}
.wu-more:hover{color:var(--secondary)}
.watch-pitch{margin:0;font-size:14px;color:var(--text-2)}
.watch-aside{display:grid;gap:4px;align-content:start;position:sticky;top:16px}
.watch-list{display:grid;gap:14px;margin-bottom:10px}
.watch-row{display:grid;grid-template-columns:140px minmax(0,1fr);gap:12px;align-items:start;text-decoration:none;color:var(--text)}
.watch-row .w-media{position:relative;aspect-ratio:16/9;overflow:hidden}
.watch-row .hed{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;font-size:15px;line-height:1.3;margin-bottom:4px}
.watch-row .host{font-size:10px;color:var(--text-3)}
.watch-row:hover .hed{color:var(--secondary)}
@media (max-width:980px){.watch-layout{grid-template-columns:minmax(0,1fr)}.watch-aside{position:static}}
@media (max-width:600px){.wu-card{padding:18px 16px 14px}.watch-row{grid-template-columns:120px minmax(0,1fr)}}
.story-layout .photo{aspect-ratio:16/9}
.story-layout .photo img{object-fit:cover}
.story-layout .wu-body .readfull{display:grid;gap:12px;justify-items:start;margin-top:6px;padding-top:16px;border-top:1px solid var(--border-medium);color:var(--text-2);font-size:15px}
.story-facts{display:flex;flex-wrap:wrap;gap:0;margin:0;border:1px solid var(--border-subtle)}
.story-facts div{flex:1 1 140px;padding:12px 16px;border-right:1px solid var(--border-subtle)}.story-facts div:last-child{border-right:0}
.story-facts dt{font:700 10px/1.4 var(--caps);letter-spacing:.14em;text-transform:uppercase;color:var(--secondary)}
.story-facts dd{margin:2px 0 0;font:700 17px/1.3 var(--sans)}
.story-note{margin:0;font-size:14px;color:var(--text-2)}
.story-layout .watch-meta .tag{color:var(--secondary)}
.fund .dek{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.fund .hed a,.fund .photo{color:inherit;text-decoration:none}.fund .hed a:hover{text-decoration:underline}
.fund .more-link{display:inline-block;margin:2px 0 6px;color:var(--primary);font-size:12px;text-decoration:none}
.watch-head .cause{margin:8px 0 4px;justify-self:start}.watch-main .give-note{margin:18px 0 0}
.event-top{display:grid;grid-template-columns:minmax(0,300px) minmax(0,1fr);gap:28px;align-items:start}
.event-top .watch-head{border-bottom:0;padding-bottom:0}
.event-flyer{border:1px solid var(--border-subtle);background:var(--surface)}
.event-flyer img{display:block;width:100%;height:auto}
.event-facts{margin-top:6px}
.event-row .w-media{aspect-ratio:4/5;width:84px}.event-row{grid-template-columns:84px minmax(0,1fr)}
.event-row .w-media img{width:100%;height:100%;object-fit:cover}
@media (max-width:700px){.event-top{grid-template-columns:1fr}.event-flyer{max-width:420px}}
footer{background:var(--primary)!important}
.btn.solid{background:var(--secondary);border-color:var(--secondary)}
@media (max-width:980px){.nf{grid-template-columns:1fr}.nf-side{grid-template-columns:repeat(auto-fit,minmax(280px,1fr));align-items:start}}
@media (max-width:760px){
  .plate{grid-template-columns:1fr;justify-items:center;gap:14px;padding-block:16px}.plate .logo{width:min(300px,80%)}
  .topbar-mid{display:none}
  .hero{grid-template-columns:1fr}.hero-side{grid-template-rows:none;grid-template-columns:1fr 1fr}
  .ov.big{aspect-ratio:4/3}.hero-side .ov{aspect-ratio:1}.hero-side .ov-text{padding:40px 12px 12px}.hero-side .ov .hed{font-size:15px}
  .hero-side .ov-meta{display:none}.w-play{padding:12px;place-items:start}.w-play span{width:40px;height:40px}.w-play span::after{border-width:8px 0 8px 13px;margin-left:3px}
  .trend{grid-template-columns:1fr}.around{grid-template-columns:1fr}
  .mag-head{flex-wrap:wrap}
  .navbar .navcta{display:none}}
body{margin:0}
.nf>*,.nf-col>*,.nf-side>*,.hero>*{min-width:0}
.navbar .strip{border:0}
.navbar .navgroup{flex-wrap:nowrap;justify-content:flex-start}
.navbar .navgroup a,.navbar .navbtn{padding-inline:7.5px}
/* the menu lines up with the page column below it (five items, two icons and Submit news fit in 1200px);
   it only scrolls (with a soft fade at the edge) on small screens */
.navbar .wrap.strip{max-width:1200px;justify-content:center;gap:10px}
@media (max-width:760px){.navbar .strip .navsaved,.navbar .strip .navsearch{width:36px}.navbar .wrap.strip{gap:0;padding-right:4px}}
.navbar .navgroup{flex:0 1 auto;min-width:0}
.navbar .navgroup>:first-child{margin-left:auto}.navbar .navgroup>:last-child{margin-right:auto}
.navbar .navcta{flex:none}
.navbar .navcta[aria-current]{background:var(--secondary)}
.navbar .navgroup.fade-r{-webkit-mask-image:linear-gradient(90deg,#000 calc(100% - 44px),transparent);mask-image:linear-gradient(90deg,#000 calc(100% - 44px),transparent)}
.navbar .navgroup.fade-l{-webkit-mask-image:linear-gradient(90deg,transparent,#000 44px);mask-image:linear-gradient(90deg,transparent,#000 44px)}
.navbar .navgroup.fade-l.fade-r{-webkit-mask-image:linear-gradient(90deg,transparent,#000 44px,#000 calc(100% - 44px),transparent);mask-image:linear-gradient(90deg,transparent,#000 44px,#000 calc(100% - 44px),transparent)}
@media (min-width:1400px){.navbar .navgroup a{padding-inline:12px}.navbar .wrap.strip{gap:20px}}
.toplinks{display:flex;align-items:center;gap:18px}
.topbar-in>*{white-space:nowrap}
@media (max-width:1120px){.topbar-mid{display:none}}
.toplinks a,.toplinks .navbtn{color:#fff;text-decoration:none;padding:0;white-space:nowrap}
.toplinks a:hover,.toplinks .navbtn:hover{color:var(--secondary)}
.toplinks a.on{text-decoration:underline;text-underline-offset:3px}
@media (max-width:760px){.topbar-in>.caps:first-child .dow{display:none}.toplinks{gap:14px}.topshare span{display:none}}
@media (max-width:420px){.topbar-in>.caps:first-child{display:none}.topbar-in{justify-content:center}}
.mag-head .sections{flex:0 1 auto}
.plate-ad .adbanner.promo .ptext{gap:4px}.plate-ad .adbanner.promo .script{display:block;line-height:1.25;font-size:20px}
@media (max-width:760px){.navbar .wrap.strip{padding-inline:0}.navbar .navgroup{padding-inline:8px}
  .plate-ad{width:100%}.plate-ad .adbanner.promo{min-height:0;padding:12px 14px;flex-wrap:wrap;justify-content:center;gap:10px}.plate-ad .adbanner.promo .ptext{justify-items:center;text-align:center}.plate-ad .adbanner.promo .adtext{display:none}
  .plate-ad .adbanner.promo .retro{font-size:19px}.plate-ad .adbanner.promo .script{font-size:16px}.plate-ad .btn{white-space:nowrap}}
@media (max-width:480px){.ticker .tick-tag{display:none}.tick-label{padding:0 10px;font-size:11px}}

.toast{position:fixed;left:50%;bottom:calc(24px + env(safe-area-inset-bottom,0px));transform:translateX(-50%);z-index:20;max-width:min(92vw,440px);
  background:var(--primary);color:var(--tertiary);padding:8px 16px;border-radius:0;font:600 14px/1.5 var(--sans);text-align:center}

/* ===== Shop Local (shop.html) ===== */
/* Mansfield Supply Co. x Sunny Mansfield merch (top of shop.html) */
.mc-in-wrap{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr);gap:0;background:#0b2d57;color:#fff2df;border:2px solid #0b2d57}
.mc-head{padding:40px;display:grid;align-content:center;gap:12px;border-right:4px solid #e8b32a;background:#f4ead5;color:#0b2d57}
.mc-logo{width:100%;max-width:380px;height:auto}
.mc-x{color:#92192b;font-size:13px;letter-spacing:.16em}
.mc-hl{margin:4px 0 2px;font:700 clamp(28px,3.4vw,40px)/1.08 var(--serif);color:#0b2d57;letter-spacing:-.01em;text-transform:uppercase}
.mc-lines p{margin:0;font:400 20px/1.45 var(--serif);color:#0b2d57}
.mc-sign{margin:4px 0 8px;color:#92192b;font-size:12px;letter-spacing:.16em}
.mc .share{display:flex;gap:12px;flex-wrap:wrap}
.mc .btn.solid{background:#92192b;border-color:#92192b;color:#fff}
.mc .btn.fb{background:transparent;border:2px solid #0b2d57;color:#0b2d57}
.mc .btn.fb svg{fill:#0b2d57}
.mc-car{position:relative;min-width:0;background:#fff2df}
.mc-grid{display:flex;overflow-x:auto;scroll-snap-type:x mandatory;scroll-behavior:smooth;scrollbar-width:none;gap:0;background:#fff2df;height:100%}
.mc-grid::-webkit-scrollbar{display:none}
.mc-card{flex:0 0 50%;scroll-snap-align:start;display:flex;flex-direction:column;color:var(--text);background:#fff;border-left:2px solid #0b2d57;box-sizing:border-box}
.mc-nav{position:absolute;top:38%;width:44px;height:44px;border-radius:50%;border:2px solid #0b2d57;background:#fff2df;color:#0b2d57;font:700 28px/1 var(--serif);cursor:pointer;display:grid;place-items:center;padding:0 0 4px}
.mc-nav.prev{left:10px}.mc-nav.next{right:10px}.mc-nav:hover{background:#e8b32a}
.mc-ph{display:block;aspect-ratio:4/5;overflow:hidden;background:#e9e9e9}
.mc-ph img{width:100%;height:100%;object-fit:cover;display:block}
.mc-in{padding:16px 18px 18px;display:grid;gap:4px}
.mc-card .hed{font-size:20px;line-height:1.2;margin:0}
.mc-meta{margin:0;font-size:13px;color:var(--text-2)}
.mc-row{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:10px}
.mc-price{font:700 20px/1 var(--serif)}
.mc-soon{opacity:.6;cursor:default}
.mc-note{font-size:13px;color:var(--text-2);margin:10px 0 40px}
@media (max-width:800px){.mc-in-wrap{grid-template-columns:minmax(0,1fr)}.mc-head{border-right:0;border-bottom:4px solid #e8b32a;padding:28px 22px}.mc-card{flex-basis:46%}.mc-card:first-child{border-left:0}.mc-in{padding:12px 12px 14px}.mc-card .hed{font-size:17px}.mc-row{flex-wrap:wrap}.mc-row .btn{padding:10px 16px;font-size:12px}.mc-nav{width:38px;height:38px;font-size:24px;top:32%}}
.sl-shopblock{padding-bottom:8px}
.sl-feat{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr);border:2px solid var(--border-strong);background:var(--tertiary)}
.sl-hero{min-height:420px;background:var(--surface) center/cover no-repeat;position:relative}
.sl-badge{position:absolute;left:16px;top:16px;background:var(--secondary);color:#fff;font-size:11px;letter-spacing:.12em;padding:7px 11px}
.sl-body{padding:36px 40px;display:grid;align-content:center;gap:10px}
.sl-body .kicker{color:var(--secondary);font-size:12px;letter-spacing:.12em}
.sl-body .hed{font-size:clamp(36px,4vw,48px);line-height:1.05;letter-spacing:-.02em}
.sl-tagline{margin:0;font:italic 400 20px/1.4 var(--serif);color:var(--text-2)}
.sl-body .dek{font-size:16px;line-height:1.65}
.sl-sync{display:flex;gap:8px;align-items:center;margin:6px 0;padding:10px 12px;background:var(--surface);border-left:4px solid #5e8e3e;font-size:13px;color:var(--text-2)}
.sl-sync svg{width:16px;height:18px;flex:none}
.sl-body .share{display:flex;gap:12px;flex-wrap:wrap;margin-top:6px}
.sl-event{display:flex;align-items:center;gap:20px;margin-top:20px;border:2px solid var(--border-subtle);background:#f5fcfe;padding:18px 22px}
.sl-date{border:2px solid var(--border-strong);background:#fff;text-align:center;width:64px;flex:none;display:grid}
.sl-date span{background:var(--secondary);color:#fff;font-size:11px;letter-spacing:.12em;padding:3px 0}
.sl-date b{font:700 28px/1.3 var(--serif)}
.sl-event .hed{font-size:20px;line-height:1.25}
.sl-event p{margin:2px 0 0;font-size:14px;line-height:1.5;color:var(--text-2)}
.sl-event .btn{margin-left:auto;white-space:nowrap}
.sl-label{margin-top:48px}
.sl-chips{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 20px}
.sl-chips button{font:inherit;font-size:12px;letter-spacing:.12em;text-transform:uppercase;background:#fff;color:var(--text);border:2px solid var(--border-strong);padding:8px 14px;cursor:pointer;min-height:40px}
.sl-chips button.on,.sl-chips button:hover{background:var(--primary);color:#fff}
.sl-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:20px}
.sl-card{border:2px solid var(--border-subtle);background:#fff;display:flex;flex-direction:column;min-width:0}
.sl-card:hover{border-color:var(--border-strong)}
.sl-card[hidden]{display:none}
.navbar .navgroup a{letter-spacing:.1em}
@media (min-width:1241px) and (max-width:1399px){.navbar .navgroup a,.navbar .navbtn{padding-inline:5px}}
@media (min-width:1400px){.navbar .navgroup a{padding-inline:10px}}
/* drop-down groups in the main menu (placed by NAV_JS, fixed so the scrolling strip never clips them) */
.navbar .navdrop{display:flex;align-items:center;gap:6px;padding:15px 12px 13px;border:0;background:none;color:var(--text);font:inherit;font-size:11.5px;letter-spacing:.1em;text-transform:inherit;cursor:pointer;white-space:nowrap}
.navbar .navdrop:hover,.navbar .navdrop[aria-expanded=true]{color:var(--secondary)}
.navbar .navdrop.on{background:var(--secondary);color:#fff}
.navdrop .caret{width:0;height:0;border-left:4px solid transparent;border-right:4px solid transparent;border-top:5px solid currentColor;transition:transform .15s}
.navdrop[aria-expanded=true] .caret{transform:rotate(180deg)}
.navmenu{position:fixed;z-index:60;min-width:200px;display:grid;background:var(--tertiary);border:1px solid var(--border-subtle);border-top:3px solid var(--secondary);box-shadow:0 14px 30px -12px rgba(0,0,0,.25);padding:6px 0}
.navmenu[hidden]{display:none}
.navmenu a{display:block;padding:11px 18px;color:var(--text);text-decoration:none;font-size:12px;letter-spacing:.1em;white-space:nowrap}
.navmenu a:hover,.navmenu a:focus-visible{background:var(--surface);color:var(--secondary)}
.navmenu a.on{color:var(--secondary)}
@media (min-width:900px){.navbar .navgroup a,.navbar .navdrop{padding-inline:16px}}
.nl-short{display:none}
@media (max-width:600px){.nl-long{display:none}.nl-short{display:inline}.navbar .navgroup a,.navbar .navdrop{padding-inline:7px;font-size:10.5px;letter-spacing:.06em}.navbar .navdrop{gap:4px}}
.sl-ph{display:block;aspect-ratio:1/1;background:var(--surface);position:relative;overflow:hidden}
.sl-ph img{width:100%;height:100%;object-fit:cover;display:block}
.sl-card.out .sl-ph img{opacity:.55}
.sl-tag{position:absolute;right:0;top:0;background:var(--primary);color:#fff;font-size:10.5px;letter-spacing:.12em;padding:6px 9px}
.sl-in{padding:14px 16px 16px;display:flex;flex-direction:column;flex:1;gap:2px}
.sl-shop{font-size:10.5px;letter-spacing:.12em;color:var(--text-3)}
.sl-card .hed{font-size:19px;line-height:1.2;margin:2px 0}
.sl-meta{font-size:13px;color:var(--text-2)}
.sl-row{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:auto;padding-top:12px}
.sl-price{font:700 19px/1 var(--serif)}
.sl-join{margin-top:56px}
.sl-join-in{padding:40px;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.4fr);gap:40px;align-items:center}
.sl-join-in p{color:var(--text-2);margin:8px 0 20px}
.sl-steps{margin:0;padding:0;list-style:none;counter-reset:s;display:grid;gap:14px}
.sl-steps li{counter-increment:s;display:grid;grid-template-columns:38px 1fr;gap:4px 16px;padding-bottom:14px;border-bottom:1px solid var(--border-subtle);color:var(--text-2);font-size:14.5px;line-height:1.5}
.sl-steps li:last-child{border-bottom:0}
.sl-steps li::before{content:counter(s);grid-row:1/span 2;width:38px;height:38px;border:2px solid var(--secondary);color:var(--secondary);display:grid;place-items:center;font:700 18px/1 var(--caps)}
.sl-steps b{color:var(--text);display:block}
/* Scent of the day (shop.html and the front page) */
.sod-wrap{padding-block:8px 40px}
.sod{display:grid;grid-template-columns:minmax(0,340px) minmax(0,1fr);gap:0;border:2px solid var(--border-strong);background:var(--surface)}
.sod-ph{display:block;aspect-ratio:1/1;background:var(--tertiary);overflow:hidden;border-right:2px solid var(--border-strong)}
.sod-ph img{width:100%;height:100%;object-fit:cover;display:block}
.sod-body{padding:24px clamp(18px,3vw,36px);display:grid;align-content:center;gap:8px}
.sod-body .script{display:block;font-size:24px;line-height:1.2;margin-bottom:6px;color:var(--secondary)}
.sod-body .retro{font-size:clamp(28px,3.4vw,42px);line-height:1.05;margin:0}
.sod-body .retro a{color:inherit;text-decoration:none}
.sod-body .dek{margin:4px 0 0;font-size:16px;line-height:1.6;max-width:60ch}
.sod-who{margin:0;font-size:14px;color:var(--text-2)}
.sod-buy{display:flex;flex-wrap:wrap;gap:8px;margin-top:6px}
.sod-foot{margin:6px 0 0;font-size:13px;color:var(--text-3)}
.sod-next{font-weight:700;color:var(--text-2)}
@media (max-width:700px){.sod{grid-template-columns:minmax(0,1fr)}.sod-ph{aspect-ratio:4/3;border-right:0;border-bottom:2px solid var(--border-strong)}
  .sod-buy .btn{flex:1 1 140px;justify-content:center;text-align:center}}
@media (max-width:1000px){.sl-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media (max-width:760px){.sl-feat{grid-template-columns:minmax(0,1fr)}.sl-hero{min-height:240px}.sl-body{padding:24px 20px}
  .sl-event{flex-wrap:wrap;gap:14px;padding:16px}.sl-event>div:nth-child(2){flex:1;min-width:0}.sl-event .btn{margin-left:0;width:100%;justify-content:center}
  .sl-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.sl-in{padding:12px}.sl-card .hed{font-size:16.5px}
  .sl-row{flex-direction:column;align-items:stretch}.sl-row .btn{justify-content:center;text-align:center}
  .sl-chips{flex-wrap:nowrap;overflow-x:auto;margin-right:-16px;padding-right:16px}.sl-chips button{white-space:nowrap}
  .sl-join-in{grid-template-columns:minmax(0,1fr);padding:24px 20px;gap:22px}.sl-body .share .btn{flex:1;justify-content:center;white-space:nowrap;padding-inline:12px}}

/* ===== Deep Sea theme (Dec 2026): deep sea blue ink, foam white panels, sunset orange accent. No brown.
   Modern touches: rounded corners, soft shadows, pill buttons and labels, navy bands. ===== */
:root{--primary:#012438;--secondary:#d9531e;--secondary-dk:#b8431a;--secondary-xdk:#963614;--tertiary:#fff;
  --surface:#f5fcfe;--surface-raised:#dbf4fc;--foam:#dbf4fc;
  --text:#0b2233;--text-2:#3e5a6b;--text-3:#6b8393;
  --border-subtle:#e3eff4;--border-medium:#c4dce6;--border-strong:#012438;
  --radius:14px;--radius-sm:8px;--shadow:0 1px 2px rgba(1,36,56,.06),0 10px 28px rgba(1,36,56,.10)}
.caps.kicker,.kicker{color:var(--secondary-dk)}
/* richer orange (Bash, Dec 15): the original #d9531e with a warm gradient on the big orange areas */
:root{--orange-grad:linear-gradient(135deg,#ee6d2f 0%,#d9531e 48%,#b8431a 100%)}
.so-banner,.btn.solid,.navbar .navgroup a.on,.navbar .navdrop.on,.tick-label,.ov .kicker,.bday-cake,.w-play span,.bday-card.add,.sl-badge{background:var(--orange-grad)}
.btn.solid:hover{background:var(--secondary-dk)}
.ov .kicker,.w-slide .kicker,.watch .kicker{color:#fff}
.topbar,footer,.watch{background:var(--primary)}
/* photos and cards: rounded corners */
.photo,.card,.slide,.lead-car,.ov,.w-slide,.give,.goal,.thumb,.bday-card,.nlpop,.about{border-radius:var(--radius);overflow:hidden}
.photo img,.thumb img{border-radius:inherit}
.card,.slide{box-shadow:var(--shadow);border-color:transparent}
/* pills */
.btn,.navcta,.strip .navcta,.tag,.tick-tag,.tab,.ov .kicker,.ov-text .kicker,.w-slide .kicker{border-radius:999px}
input,select,textarea{border-radius:var(--radius-sm)}
.nl-inline,.nl2{border-radius:var(--radius);overflow:hidden}
.nl-inline{border:0;background:linear-gradient(135deg,#012438 0%,#0a3d5c 100%);color:#fff;box-shadow:var(--shadow)}
.nl-inline :is(h2,h3,p,strong,b){color:#fff}.nl-inline a:not(.btn){color:#dbf4fc}
.adbanner,.promo{border-radius:var(--radius);overflow:hidden}
.give{border-radius:var(--radius);border-width:1px;border-color:var(--border-medium);background:var(--surface)}
"""

SEPIA = {"sky": "#ead6ae", "light": "#d8b98a", "mid": "#a97b4f", "dark": "#5b3a22", "paper": "#f6ead2"}


def halftone(uid):
    return (f'<defs><pattern id="ht{uid}" width="4" height="4" patternUnits="userSpaceOnUse">'
            f'<circle cx="2" cy="2" r=".9" fill="{SEPIA["dark"]}"/></pattern></defs>')


def scene(kind, uid):
    c = SEPIA
    windows = lambda x0, x1, y0, y1, dx=12, dy=14: "".join(
        f'<rect x="{x}" y="{y}" width="5" height="8" fill="{c["sky"]}" opacity=".8"/>'
        for x in range(x0, x1, dx) for y in range(y0, y1, dy))
    if kind == "main":
        art = f"""<rect width="300" height="190" fill="{c['sky']}"/>
<rect x="128" y="86" width="14" height="26" fill="{c['mid']}"/><rect x="146" y="78" width="10" height="34" fill="{c['mid']}"/><rect x="158" y="90" width="16" height="22" fill="{c['mid']}"/>
<polygon points="0,190 300,190 172,112 128,112" fill="{c['light']}"/>
<polygon points="0,22 128,98 128,114 0,182" fill="{c['mid']}"/><polygon points="300,14 172,98 172,114 300,184" fill="{c['dark']}"/>
{''.join(f'<line x1="{x}" y1="{22 + x*0.59:.0f}" x2="{x}" y2="{182 - x*0.53:.0f}" stroke="{c["dark"]}" stroke-width="2"/>' for x in (34, 70, 100))}
{''.join(f'<line x1="0" y1="{y}" x2="128" y2="{98 + (y-22)*0.21:.0f}" stroke="{c["sky"]}" stroke-width="2" stroke-dasharray="5 6" opacity=".7"/>' for y in (50, 80, 110, 140))}
{''.join(f'<line x1="300" y1="{y}" x2="172" y2="{98 + (y-14)*0.19:.0f}" stroke="{c["sky"]}" stroke-width="2" stroke-dasharray="5 6" opacity=".55"/>' for y in (44, 76, 108, 140))}
<path d="M0 168l110-52M300 172l-112-56" stroke="{c['sky']}" stroke-width="3"/>
<line x1="70" y1="152" x2="70" y2="112" stroke="{c['dark']}" stroke-width="3"/><circle cx="70" cy="108" r="5" fill="{c['paper']}" stroke="{c['dark']}" stroke-width="2"/>
<line x1="236" y1="160" x2="236" y2="114" stroke="{c['sky']}" stroke-width="3"/><circle cx="236" cy="110" r="5" fill="{c['paper']}"/>
<path d="M150 170h58v-12l-10-10h-30l-8 10h-10z" fill="{c['dark']}"/><circle cx="160" cy="172" r="7" fill="{c['dark']}" stroke="{c['sky']}" stroke-width="2"/><circle cx="198" cy="172" r="7" fill="{c['dark']}" stroke="{c['sky']}" stroke-width="2"/>"""
    elif kind == "carrousel":
        horses = "".join(f'<g fill="{c["dark"]}"><ellipse cx="{x}" cy="{118 + (i % 2) * 8}" rx="12" ry="6"/><path d="M{x+9} {114 + (i % 2) * 8}l8-10 4 3-6 9z"/>'
                         f'<path d="M{x-8} {122 + (i % 2) * 8}l-3 10M{x+6} {122 + (i % 2) * 8}l3 10" stroke="{c["dark"]}" stroke-width="2.5"/></g>'
                         for i, x in enumerate(range(82, 230, 36)))
        art = f"""<rect width="300" height="190" fill="{c['sky']}"/><rect y="150" width="300" height="40" fill="{c['light']}"/>
<circle cx="30" cy="120" r="26" fill="{c['mid']}"/><circle cx="276" cy="116" r="30" fill="{c['mid']}"/>
<polygon points="50,84 150,34 250,84" fill="{c['dark']}"/><rect x="146" y="14" width="3" height="22" fill="{c['dark']}"/><path d="M149 14l14 5-14 5z" fill="{c['mid']}"/>
{''.join(f'<circle cx="{x}" cy="86" r="9" fill="{c["mid"]}"/>' for x in range(58, 250, 17))}
<rect x="50" y="84" width="200" height="8" fill="{c['dark']}"/>
{''.join(f'<line x1="{x}" y1="92" x2="{x}" y2="150" stroke="{c["dark"]}" stroke-width="3"/>' for x in range(64, 244, 36))}
{horses}<rect x="44" y="146" width="212" height="8" fill="{c['dark']}"/>"""
    elif kind == "reformatory":
        art = f"""<rect width="300" height="190" fill="{c['sky']}"/><rect y="158" width="300" height="32" fill="{c['light']}"/>
<rect x="26" y="96" width="248" height="64" fill="{c['mid']}"/>
<polygon points="20,98 60,74 100,98" fill="{c['dark']}"/><polygon points="200,98 240,74 280,98" fill="{c['dark']}"/>
<rect x="66" y="66" width="30" height="94" fill="{c['mid']}"/><polygon points="62,68 81,30 100,68" fill="{c['dark']}"/>
<rect x="204" y="66" width="30" height="94" fill="{c['mid']}"/><polygon points="200,68 219,30 238,68" fill="{c['dark']}"/>
<rect x="128" y="44" width="44" height="116" fill="{c['mid']}"/><polygon points="122,46 150,6 178,46" fill="{c['dark']}"/>
{windows(34, 62, 106, 156)}{windows(104, 126, 106, 156)}{windows(178, 200, 106, 156)}{windows(240, 270, 106, 156)}
{windows(72, 94, 76, 156, 12, 16)}{windows(210, 232, 76, 156, 12, 16)}{windows(134, 170, 56, 150, 12, 16)}
<rect x="140" y="132" width="20" height="28" rx="10" fill="{c['dark']}"/>
<path d="M150 190l-6-30h12z" fill="{c['paper']}"/>"""
    else:  # park fountain
        art = f"""<rect width="300" height="190" fill="{c['sky']}"/><rect y="120" width="300" height="70" fill="{c['light']}"/>
<circle cx="40" cy="90" r="38" fill="{c['mid']}"/><circle cx="84" cy="70" r="30" fill="{c['dark']}" opacity=".85"/>
<circle cx="258" cy="84" r="40" fill="{c['mid']}"/><circle cx="214" cy="66" r="26" fill="{c['dark']}" opacity=".85"/>
<path d="M120 190l20-60h20l20 60z" fill="{c['paper']}" opacity=".6"/>
<ellipse cx="150" cy="150" rx="64" ry="14" fill="{c['dark']}"/><ellipse cx="150" cy="146" rx="58" ry="10" fill="{c['sky']}"/>
<rect x="144" y="104" width="12" height="44" fill="{c['dark']}"/><ellipse cx="150" cy="106" rx="30" ry="7" fill="{c['dark']}"/>
<rect x="146" y="78" width="8" height="28" fill="{c['dark']}"/><ellipse cx="150" cy="80" rx="16" ry="4" fill="{c['dark']}"/>
<path d="M150 74c-6-14-18-16-26-4M150 74c6-14 18-16 26 4M126 106c-10 4-16 16-18 30M174 106c10 4 16 16 18 30" fill="none" stroke="{c['paper']}" stroke-width="2.5"/>
<line x1="104" y1="160" x2="104" y2="118" stroke="{c['dark']}" stroke-width="3"/><circle cx="104" cy="114" r="5" fill="{c['paper']}" stroke="{c['dark']}" stroke-width="2"/>
<line x1="196" y1="160" x2="196" y2="118" stroke="{c['dark']}" stroke-width="3"/><circle cx="196" cy="114" r="5" fill="{c['paper']}" stroke="{c['dark']}" stroke-width="2"/>"""
    return (f'<svg viewBox="0 0 300 190" aria-hidden="true">{halftone(uid)}{art}'
            f'<rect width="300" height="190" fill="url(#ht{uid})" opacity=".14"/></svg>')


POSTCARDS = [("main", "Main Street, looking south"), ("carrousel", "The carrousel downtown"),
             ("reformatory", "The old Reformatory"), ("park", "Central Park fountain")]


def skyline():
    """Silhouette of downtown: storefront blocks, the carrousel, the courthouse dome, the Reformatory towers."""
    shapes = []
    x = 0
    for w, h in [(70, 70), (46, 96), (80, 60), (54, 110), (60, 84)]:
        shapes.append(f'<rect x="{x}" y="{160-h}" width="{w}" height="{h}"/><rect x="{x-3}" y="{160-h-6}" width="{w+6}" height="8"/>')
        x += w + 4
    # carrousel tent
    shapes.append('<path d="M330 160v-46h120v46zM318 116l72-46 72 46zM388 70v-22l18 6-18 6"/>')
    x = 470
    for w, h in [(58, 76), (40, 120), (72, 66)]:
        shapes.append(f'<rect x="{x}" y="{160-h}" width="{w}" height="{h}"/><rect x="{x-3}" y="{160-h-6}" width="{w+6}" height="8"/>')
        x += w + 4
    # courthouse with dome
    shapes.append('<path d="M650 160V96h130v64zM640 98l75-26 75 26zM690 74a25 25 0 0 1 50 0zM712 50h6v10h-6z"/>')
    # reformatory: central tower and wings with pointed roofs
    shapes.append('<path d="M800 160V102h70v58zM800 104l35-30 35 30zM880 160V60h52v100zM874 62l32-42 32 42zM942 160V102h70v58zM942 104l35-30 35 30z"/>')
    x = 1022
    for w, h in [(60, 88), (44, 64), (70, 100)]:
        shapes.append(f'<rect x="{x}" y="{160-h}" width="{w}" height="{h}"/><rect x="{x-3}" y="{160-h-6}" width="{w+6}" height="8"/>')
        x += w + 4
    return f'<svg class="skyline" viewBox="0 0 1200 160" preserveAspectRatio="xMidYMax meet" aria-hidden="true" fill="currentColor">{"".join(shapes)}</svg>'


ART = {
    "good": '<circle cx="50" cy="50" r="16"/><path d="M50 18v-8M50 90v-8M18 50h-8M90 50h-8M27 27l-6-6M79 79l-6-6M27 73l-6 6M79 21l-6 6"/>',
    "hoods": '<path d="M8 86h84M16 86V52l20-16 20 16v34M56 86V44l18-14 18 14v42M28 86V68h16v18M66 58h16M66 70h16"/>',
    "biz": '<path d="M12 86h76M18 86V44h64v42M12 44l8-24h60l8 24M12 44c0 6 6 10 12 10s12-4 12-10c0 6 6 10 14 10s14-4 14-10c0 6 6 10 12 10s12-4 12-10M42 86V64h16v22"/>',
    "sales": '<path d="M52 12h34v34L46 86 12 52z"/><circle cx="72" cy="26" r="5"/><path d="M34 58l12 12M42 50l12 12"/>',
    "seniors": '<path d="M50 84S16 64 16 38c0-12 9-20 19-20 7 0 12 4 15 9 3-5 8-9 15-9 10 0 19 8 19 20 0 26-34 46-34 46z"/>',
    "life": '<path d="M50 88V48M50 48c-10-2-20-12-20-26 12 0 20 10 20 26zM50 48c10-2 20-12 20-26-12 0-20 10-20 26zM50 66c-8 0-16-6-18-16 10 0 16 6 18 16zM50 66c8 0 16-6 18-16-10 0-16 6-18 16z"/>',
    "vote": '<path d="M14 54h72v34H14zM30 54V18h40v36M40 36l8 8 14-16"/>',
    "sports": '<path d="M30 14h40v22c0 12-9 22-20 22S30 48 30 36zM30 22H16c0 14 6 20 14 20M70 22h14c0 14-6 20-14 20M50 58v12M36 88h28M40 88l3-18h14l3 18"/>',
    "research": '<path d="M38 12h24M42 12v28L18 82c-2 4 1 8 5 8h54c4 0 7-4 5-8L58 40V12M28 66h44"/>',
    "students": '<path d="M18 12h44l16 16v60H18zM62 12v16h16M30 44h36M30 56h36M30 68h22M58 84l22-22 6 6-22 22h-6z"/>',
}


def fb_share(url):
    return "https://www.facebook.com/sharer/sharer.php?u=" + urllib.request.quote(url, safe="")


def ago(dt):
    hours = int((datetime.now(timezone.utc) - dt).total_seconds() // 3600)
    if hours < 1:
        return "Just now"
    if hours < 24:
        return f"{hours}h ago"
    return dt.strftime("%b %-d")


def page_url(cfg, s):
    return f"{cfg['site_url'].rstrip('/')}/s/{s['id']}.html"


def post_media(cfg, s):
    """The framed post image, for services that post the feed to Facebook or Instagram."""
    if not s.get("post_image"):
        return ""
    url = e(cfg["site_url"].rstrip("/") + "/" + s["post_image"])
    return f'<enclosure url="{url}" type="image/jpeg" length="0"/>'


def render_feed(cfg, stories):
    site = cfg["site_url"].rstrip("/")
    items = "".join(f"""<item><title>{e(s['title'])}</title><link>{e(page_url(cfg, s))}</link>
<guid isPermaLink="false">{s['id']}</guid><category>{e(SECTION_NAMES[s['section']])}</category>
<pubDate>{email.utils.format_datetime(s['date'])}</pubDate>
<description>{e(s['summary'] + ' (via ' + s['source'] + ')')}</description>{post_media(cfg, s)}</item>""" for s in stories[:50])
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>{e(cfg['site_name'])}</title><link>{e(site)}/</link>
<description>{e(cfg['tagline'])}</description>{items}</channel></rss>"""


FB_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 8h3V4h-3c-2.8 0-4 1.7-4 4.3V10H7v4h3v8h4v-8h3l1-4h-4V8.6c0-.4.3-.6 1-.6z"/></svg>'


def logo(name="logo-horizontal.svg"):
    """Inline one of the outlined logo files from brand/ (made by tools/make_logo.py)."""
    # The logo files carry a content-credentials block (about 10 KB of base64) that browsers never draw; inlined five times
    # it made every page heavier and showed up as junk text in text-only readers, so it is dropped here.
    svg = re.sub(r"<metadata>.*?</metadata>", "", (BRAND / name).read_text(), flags=re.S)
    return svg.replace('xmlns="http://www.w3.org/2000/svg" ', "").replace(' xmlns:c2pa="http://c2pa.org/manifest"', "")


def script_json(data, **kw):
    """JSON for inside a <script> tag. "<", ">" and "&" are written as \\u escapes, so text such as a story title can't
    close the tag or start HTML (json.dumps alone leaves "</script>" as it is)."""
    return (json.dumps(data, **kw).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def jsonld(data):
    """Structured data for search engines; "</" is escaped so text can't close the script tag."""
    return ('<script type="application/ld+json">' + json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
            + "</script>")


# Other ways people type the name, so Google shows "Sunny Mansfield" as the site name in results.
ALT_NAMES = ["SunnyMansfield", "SunnyMansfield.com", "Sunny Mansfield Ohio"]


def mailing_address(cfg, sep=", "):
    """The publisher's mailing address from config.json, on one line (or joined by sep)."""
    return sep.join(cfg.get("mailing_address") or ["Ofgeneration, LLC", "Mansfield, OH"])


def mailing_postal(cfg):
    lines = cfg.get("mailing_address") or []
    m = re.match(r"(.+),\s*([A-Z]{2})\s+(\d{5})", lines[-1]) if len(lines) >= 3 else None
    if not m:
        return {"@type": "PostalAddress", "addressLocality": "Mansfield", "addressRegion": "OH", "addressCountry": "US"}
    return {"@type": "PostalAddress", "streetAddress": ", ".join(lines[1:-1]), "addressLocality": m.group(1),
            "addressRegion": m.group(2), "postalCode": m.group(3), "addressCountry": "US"}


def publisher(cfg):
    site = cfg["site_url"].rstrip("/")
    org = {"@type": "NewsMediaOrganization", "@id": f"{site}/#org", "name": cfg["site_name"], "alternateName": ALT_NAMES,
           "url": f"{site}/", "logo": {"@type": "ImageObject", "url": f"{site}/brand/icon-512.png", "width": 512, "height": 512},
           "image": f"{site}/og.png",
           "address": mailing_postal(cfg),
           "description": "Curated positive local news from Mansfield and Richland County, Ohio, written by the people who live here.",
           "areaServed": [{"@type": "City", "name": "Mansfield, Ohio"}, {"@type": "AdministrativeArea", "name": "Richland County, Ohio"}],
           "publishingPrinciples": f"{site}/rules.html#rules", "correctionsPolicy": f"{site}/about.html#corrections",
           "contactPoint": {"@type": "ContactPoint", "contactType": "editorial", "email": cfg["submit_email"], "url": f"{site}/contact.html"},
           "email": cfg["submit_email"], "parentOrganization": {"@type": "Organization", "name": "Ofgeneration LLC"}}
    same = [u for _, u in social_links(cfg)]
    if same:
        org["sameAs"] = same
    return org


# Swap any story photo that fails to load for the sunny drawing. It sits in <head> so it's listening before images load.
# A shelter dog's big photo falls back to its thumbnail; a dog whose photo won't load at all is taken off the page.
PHOTO_FALLBACK = ("""document.addEventListener('error',ev=>{const i=ev.target;if(i.tagName!=='IMG'||!i.closest('.photo'))return;
 if(i.dataset.thumb&&!i.dataset.tried){i.dataset.tried=1;i.src=i.dataset.thumb;return}
 const dog=i.closest('.dogcard,.dogday-wrap');if(dog){dog.remove();return}
 const a=document.createElement('span');a.className='art';a.innerHTML='<svg viewBox="0 0 100 100" aria-hidden="true">"""
                  + ART["good"] + """</svg>';i.replaceWith(a)},true);""")


# Pages that never carry AdSense: forms, sign-ups, rules and legal pages. Google's policies don't allow ads on screens
# without publisher content or ones used mainly for navigation or forms, and reviewers count them as low-value.
NO_AD_PAGES = {"submit.html", "birthdays.html", "shoutouts.html", "rules.html", "contact.html", "privacy.html", "terms.html", "link.html",
               "send-a-story.html", "write.html", "giveaway.html", "given.html", "connect.html", "advertise.html", "admin.html", "404.html",
               "partners.html", "start.html", "search.html", "saved.html", "design.html"}


def ads_allowed(url, index=True):
    """AdSense goes only on pages with real content that search engines may index."""
    return bool(index) and urllib.parse.urlparse(url).path.rsplit("/", 1)[-1] not in NO_AD_PAGES


def google_head(cfg, ads=True):
    """Search Console's ownership tag, the Google tag for Google Ads and Analytics, and the AdSense script, when config.json has them.
    google_tag can hold several IDs separated by commas, like "G-XXXX, AW-1234". ads=False leaves the AdSense script out."""
    out = ""
    if cfg.get("google_site_verification"):
        out += f'\n<meta name="google-site-verification" content="{e(cfg["google_site_verification"])}">'
    ids = [x.strip() for x in (cfg.get("google_tag") or "").split(",") if x.strip()]
    if ids:
        # Editors' own visits (this browser signed into admin.html once) are tagged internal, and the Analytics
        # "Internal Traffic" data filter drops them, so checking the site doesn't inflate the numbers.
        configs = "".join(f"gtag('config',{json.dumps(i)},T);" for i in ids)
        out += (f'\n<script async src="https://www.googletagmanager.com/gtag/js?id={e(ids[0])}"></script>'
                f"<script>window.dataLayer=window.dataLayer||[];function gtag(){{dataLayer.push(arguments)}}"
                f"var T={{}};try{{if(localStorage.getItem('sm-editor')==='1')T={{traffic_type:'internal'}}}}catch(x){{}}"
                f"gtag('js',new Date());{configs}"
                # Google Ads "Newsletter signup" conversion, fired by the page script when beehiiv sends a new
                # subscriber back with ?subscribed=1 (config.json "google_ads_signup", like "AW-123/AbC").
                + (f"window.SM_SIGNUP={json.dumps(cfg['google_ads_signup'])};" if cfg.get("google_ads_signup") else "")
                + "</script>")
    out += visit_counter(cfg)
    pub = adsense_pub(cfg)
    if pub and ads:
        out += (f'\n<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-{e(pub)}" '
                f'crossorigin="anonymous"></script>')
    return out


def visit_counter(cfg):
    """Our own page-view counter for the live reach chart on the Advertise page: one count per page per browser tab,
    sent to the count_view function in Supabase. No cookies and nothing about the visitor, only the page address.
    Robots, link previews and the admin page don't count."""
    if not backend_on(cfg):
        return ""
    conf = json.dumps({"u": cfg["supabase_url"].rstrip("/") + "/rest/v1/rpc/count_view", "k": cfg["supabase_anon_key"]})
    return ("\n<script>(()=>{try{const C=" + conf + ";let p=location.pathname.replace(/index\\.html$/,'')||'/';"
            "if(/admin\\.html$/.test(p)||localStorage.getItem('sm-editor')==='1'||navigator.webdriver||/bot|crawl|spider|slurp|preview|facebookexternalhit|lighthouse|headless/i.test(navigator.userAgent))return;"
            "const send=q=>fetch(C.u,{method:'POST',keepalive:true,headers:{apikey:C.k,Authorization:'Bearer '+C.k,'Content-Type':'application/json'},"
            "body:JSON.stringify({p:q.slice(0,200)})}).catch(()=>{});"
            "if(!sessionStorage.getItem('sm-src')){const u=(new URLSearchParams(location.search).get('utm_source')||'').toLowerCase();"
            "let r='';try{r=document.referrer?new URL(document.referrer).hostname:''}catch(x){}"
            "const h=u+' '+r;const src=/facebook|fb\\.com|fb\\.me/.test(h)?'facebook':/instagram/.test(h)?'instagram':/threads\\./.test(h)?'threads':"
            "/bsky/.test(h)?'bluesky':/(^|\\.)(t\\.co|x\\.com|twitter\\.com)$/.test(r)?'x':/google\\./.test(h)?'google':/bing\\.|duckduckgo|yahoo\\./.test(h)?'other-search':"
            "/^push/.test(u)?'push':/beehiiv|newsletter|email/.test(h)?'newsletter':r&&r!==location.hostname?'other-sites':'direct';"
            "sessionStorage.setItem('sm-src',src);send('/_from/'+src)}"
            # paid ads: one view per ad per page load, and every click (the monthly sponsor report counts these)
            "const adv=()=>new Set([...document.querySelectorAll('[data-ad]')].map(a=>a.dataset.ad)).forEach(a=>send('/_ad/'+a+'/view'));"
            "document.readyState==='loading'?document.addEventListener('DOMContentLoaded',adv):adv();"
            "document.addEventListener('click',ev=>{const a=ev.target.closest('[data-ad]');if(a)send('/_ad/'+a.dataset.ad+'/click')},true);"
            "const k='sm-v:'+p;if(sessionStorage.getItem(k))return;sessionStorage.setItem(k,'1');send(p)}catch(x){}})()</script>")


def adsense_pub(cfg):
    """The AdSense publisher ID from config.json ("ca-pub-123..." or "pub-123..."), as "pub-123...", or "" when unset or malformed."""
    raw = (cfg.get("adsense_client") or "").strip()
    m = re.fullmatch(r"(?:ca-)?(pub-\d{10,20})", raw)
    return m.group(1) if m else ""


def fb_pages_meta(cfg):
    """fb:pages ties the site to the Facebook Page, so Page insights credit link clicks and Facebook can show the Page
    (and its verified badge) on our link previews."""
    pid = cfg.get("facebook_page_id")
    return f'<meta property="fb:pages" content="{e(pid)}">' if pid else ""


def head(cfg, title, desc, url, image=None, kind="website", data=None, index=True):
    """kind is the og:type; data is JSON-LD for the page; index=False keeps a page out of search results."""
    image = image or cfg["site_url"].rstrip("/") + "/og.png"
    robots = "max-image-preview:large,max-snippet:-1" if index else "noindex,follow"
    return f"""<title>{e(title)}</title>
<meta name="claude:viewport-fit-sides" content="cover">
<meta name="description" content="{e(desc)}">
<meta name="robots" content="{robots}"><link rel="canonical" href="{e(url)}">
<meta name="theme-color" content="#012438">
{fb_pages_meta(cfg)}<meta property="og:type" content="{kind}"><meta property="og:site_name" content="{e(cfg['site_name'])}"><meta property="og:locale" content="en_US">
<meta property="og:title" content="{e(title)}"><meta property="og:description" content="{e(desc)}">
<meta property="og:url" content="{e(url)}"><meta property="og:image" content="{e(image)}"><meta property="og:image:alt" content="{e(title)}">{'<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">' if "/og/" in image else ""}
<meta name="twitter:card" content="summary_large_image"><meta name="twitter:title" content="{e(title)}">
<meta name="twitter:description" content="{e(desc)}"><meta name="twitter:image" content="{e(image)}"><meta name="twitter:image:alt" content="{e(title)}">
{jsonld(data) if data else ""}
<link rel="icon" type="image/svg+xml" href="/brand/mark.svg"><link rel="icon" type="image/png" sizes="192x192" href="/brand/icon-192.png">
<link rel="apple-touch-icon" href="/brand/apple-touch-icon.png">{push.head_tags(cfg)}{google_head(cfg, ads_allowed(url, index))}
<link rel="alternate" type="application/rss+xml" title="{e(cfg['site_name'])}" href="{e(cfg['site_url'].rstrip('/'))}/feed.xml">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="{FONTS}" media="print" onload="this.media='all'"><noscript><link rel="stylesheet" href="{FONTS}"></noscript>
<style>{CSS}</style>
<script>{PHOTO_FALLBACK}</script>"""


def img_src(src):
    return src if src.startswith("https://") else "/" + src  # sample photos live under /assets


def photo(s):
    src = s.get("image") or ""
    src = src if src.startswith("https://") else "/" + src  # sample photos live under /assets
    inner = (f'<img src="{e(src)}" alt="{e(s["title"])}" loading="lazy" decoding="async" referrerpolicy="no-referrer">' if s.get("image")
             else f'<span class="art"><svg viewBox="0 0 100 100" aria-hidden="true">{ART[s["section"]]}</svg></span>')
    play = '<span class="play"></span>' if s.get("video") else ""
    return f'<a class="photo" href="{e(s["link"])}"{target(s)} tabindex="-1" aria-hidden="true">{inner}{play}</a>'


def kicker(s):
    kind = (s.get("student") or {}).get("Story type")  # Student Voices posts say what kind: CTE Spotlight, Athlete's View...
    return f'<span class="caps kicker">{e(s.get("label") or SECTION_NAMES[s["section"]])}{" · " + e(kind) if kind else ""}</span>'


def meta(s):
    by = f'By {e(s["source"])} · <span class="tag">Community</span>' if s.get("community") else e(s["source"])
    return f'<div class="meta"><span>{by}</span><span>{ago(s["date"])}</span></div>'


def share(cfg, s, read=False):
    url = page_url(cfg, s)
    out = (f'<a class="btn fb" href="{e(fb_share(url))}" target="_blank" rel="noopener">{FB_ICON}Share</a>'
           f'<button class="textbtn" type="button" data-copy="{e(url)}">Copy link</button>'
           f'<button class="textbtn savebtn" type="button" data-save="{e(s["id"])}" data-u="{e(url)}" aria-pressed="false">Save</button>')
    if read and s.get("community") and s.get("more"):
        out += f'<a class="textbtn" href="{e(s["more"])}" target="_blank" rel="noopener nofollow ugc">Read more</a>'
    elif read and not s.get("community"):
        out += f'<a class="textbtn" href="{e(s["link"])}" target="_blank" rel="noopener">Read at {e(s["source"])}</a>'
    return f'<div class="share">{out}</div>'


def target(s):
    return "" if s.get("community") and "/s/" in s["link"] else ' target="_blank" rel="noopener"'


def hed(s, tag="h3"):
    return f'<{tag} class="hed"><a href="{e(s["link"])}"{target(s)}>{e(s["title"])}</a></{tag}>'


def lead(cfg, s, media=None, tag="h2", full=False):
    dek = f'<p class="dek">{e(s["summary"])}</p>' if s["summary"] else ""
    if full and s.get("body"):  # story page: show the whole submitted article, not the 400-character teaser
        dek = '<div class="dek body">' + "".join(f"<p>{e(p)}</p>" for p in s["body"]) + "</div>"
    elif full and not s.get("community") and s.get("link"):
        # Outside news: the feed only gives us a short excerpt, and we can't republish the whole article,
        # so send readers to the original with a clear button instead of a dead-end "…".
        dek += (f'<p class="readfull"><span>This is a short preview from {e(s["source"])}.</span>'
                f'<a class="btn" href="{e(s["link"])}" target="_blank" rel="noopener">Read the full story at {e(s["source"])} &rarr;</a></p>')
    return f'<article class="lead">{media or photo(s)}{kicker(s)}{hed(s, tag)}{dek}{meta(s)}{share(cfg, s, read=True)}</article>'


def brief(s):
    return f'<article class="brief"><div>{kicker(s)}{hed(s)}<div style="margin-top:8px">{meta(s)}</div></div>{photo(s)}</article>'


def card(cfg, s, front=False):
    dek = f'<p class="dek">{e(s["summary"])}</p>' if s["summary"] else ""
    flag = ' data-front="1"' if front else ""
    return (f'<article class="card" data-sec="{s["section"]}"{flag}>{photo(s)}{kicker(s)}{hed(s)}{dek}{meta(s)}'
            f'{share(cfg, s)}</article>')


# Main menu, in the order most news sites use: home, then the reading sections (most visited first),
# then the community marketplace grouped together, then giving. About, Join the team and Advertise
# sit in the top bar, where readers expect "about the paper" links; Submit news is the button.
# Five top items so the whole menu fits; the rest sit in small drop-down lists.
NAV = [("front", "Front page"),
       ("News", [("events.html", "Events"), ("sports.html", "Sports"), ("students.html", "Student Voices"), ("watch.html", "Watch Mansfield"), ("roundup/", "Sunny Roundup")]),
       ("shoutouts.html", "Shout-Outs"),
       ("Marketplace", [("businesses.html", "Businesses"), ("shop.html", "Shop Local"), ("jobs.html", "Jobs"), ("homes.html", "Homes"),
                        ("free.html", "Free Stuff"), ("design.html", "Design Services")]),
       ("Community", [("someone-you-should-know.html", "Someone You Should Know"), ("celebrations.html", "Celebrations of Life"),
                      ("pets.html", "Adopt-a-Paw"), ("fundraisers.html", "Donate")])]
NAV_ALIAS = {"roundup": "roundup/", "index.html": "front", "birthdays.html": "shoutouts.html", "write.html": "students.html", "send-a-story.html": "students.html"}


def shoutout_banner(cfg, site):
    """The top banner beside the logo while the A1 spot is unsold: flat orange and cream, every kind of shout-out."""
    kinds = "Birthdays · Anniversaries · Congrats · Thank-yous · New babies · In memory"
    return (f'<aside class="adrow" aria-label="From Sunny Mansfield"><a class="so-banner" href="{e(site)}/shoutouts.html">'
            f'<span class="so-plus" aria-hidden="true">+</span><span class="so-btext">'
            f'<span class="caps so-kinds">{e(kinds)}</span><span class="so-big">Send a shout-out</span>'
            f'<span class="caps so-sub">Free · On the site and Facebook</span></span></a></aside>')


SHORT_LABEL = {"Marketplace": '<span class="nl-long">Marketplace</span><span class="nl-short">Market</span>'}  # phones
NAV_JS = r"""<script>(()=>{const bs=[...document.querySelectorAll('.navbar .navdrop')];if(!bs.length)return;let open=null,t=0;
const fine=matchMedia('(hover:hover) and (pointer:fine)');
function place(b,m){const r=b.getBoundingClientRect();m.style.top=r.bottom+'px';const w=m.offsetWidth;m.style.left=Math.max(8,Math.min(r.left,innerWidth-w-8))+'px'}
function close(){if(!open)return;open.b.setAttribute('aria-expanded','false');open.m.hidden=true;open=null}
function show(b){const m=document.getElementById(b.getAttribute('aria-controls'));if(open&&open.b===b)return;close();m.hidden=false;place(b,m);b.setAttribute('aria-expanded','true');open={b,m}}
bs.forEach(b=>{const m=document.getElementById(b.getAttribute('aria-controls'));
 b.addEventListener('click',()=>{open&&open.b===b&&!fine.matches?close():show(b)});
 [b,m].forEach(x=>{x.addEventListener('pointerenter',()=>{if(!fine.matches)return;clearTimeout(t);show(b)});
  x.addEventListener('pointerleave',()=>{if(!fine.matches)return;t=setTimeout(close,220)})})});
document.addEventListener('click',ev=>{if(open&&!ev.target.closest('.navdrop,.navmenu'))close()});
document.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&open){const b=open.b;close();b.focus()}});
addEventListener('resize',close);addEventListener('scroll',()=>{if(open)place(open.b,open.m)},{passive:true});
const ng=document.querySelector('.navbar .navgroup');if(ng)ng.addEventListener('scroll',close,{passive:true})})();</script>"""


def masthead(cfg, site, stories, quote=None, current=""):
    now = datetime.now(timezone.utc)
    today = f'<span class="dow">{now.strftime("%A")}, </span>{now.strftime("%B %-d, %Y")}'
    current = NAV_ALIAS.get(current, current)
    on = lambda key: ' class="on" aria-current="page"' if key == current else ""
    href = lambda key: f'{e(site)}/{"" if key == "front" else key}'
    links = menus = ""
    for n, (key, val) in enumerate(NAV):
        if isinstance(val, str):
            label = '<span class="nl-long">Front page</span><span class="nl-short">Home</span>' if key == "front" else e(val)
            links += f'<a href="{href(key)}"{on(key)}>{label}</a>'
            continue
        here = any(k == current for k, _ in val)
        items = "".join(f'<a href="{href(k)}"{on(k)}>{e(t)}</a>' for k, t in val)
        links += (f'<button class="navdrop{" on" if here else ""}" type="button" aria-expanded="false" aria-controls="nav-{n}">'
                  f'{SHORT_LABEL.get(key, e(key))}<span class="caret" aria-hidden="true"></span></button>')
        menus += f'<div class="navmenu caps" id="nav-{n}" hidden>{items}</div>'  # outside the strip, so its fade mask can't hide it
    ad = banner(cfg, "A1").replace('class="wrap adrow"', 'class="adrow"', 1)
    if not ad:  # no paid top banner yet: our two-color Shout-Outs banner
        ad = shoutout_banner(cfg, site)
    week = sum(1 for s in stories if s["date"] > now - timedelta(days=7))  # the paper keeps three weeks; say only this week's
    return f"""<header>
<div class="topbar"><div class="wrap topbar-in"><span class="caps">{today}</span>
<span class="caps topbar-mid">{week} good {"story" if week == 1 else "stories"} this week · Free · Updated all day</span>
<nav class="caps toplinks" aria-label="About the paper"><button class="navbtn" type="button" data-about>About</button>
<a href="{e(site)}/start.html"{on("start.html")}>Start here</a><a href="{e(site)}/rules.html"{on("rules.html")}>Join the team</a>{f'<a href="{e(site)}/advertise.html"{on("advertise.html")}>Advertise</a>' if ads_open(cfg) else ""}
<a class="topshare" href="{e(fb_share(site + '/'))}" target="_blank" rel="noopener" aria-label="Share the paper on Facebook">{FB_ICON}<span>Share the paper</span></a></nav></div></div>
<div class="wrap plate">
<a class="logo" href="{e(site)}/" aria-label="{e(cfg['site_name'])} home">{logo("logo-retro.svg")}</a>
<div class="plate-ad">{ad}</div>
</div>
<nav class="navbar" aria-label="Main"><div class="wrap strip caps">
<div class="navgroup">{links}</div>
<a class="navsaved{' on' if current == 'saved.html' else ''}" href="{e(site)}/saved.html" aria-label="Saved stories" title="Saved stories">{BOOKMARK_ICON}<span class="savedn" data-saved-count hidden></span></a>
<a class="navsearch{' on' if current == 'search.html' else ''}" href="{e(site)}/search.html" aria-label="Search the site" title="Search">{SEARCH_ICON}</a>
<a class="navcta" href="{e(site)}/submit.html"{' aria-current="page"' if current == "submit.html" else ""}>Submit news</a></div></nav>{menus}
</header>{NAV_JS}
<aside class="about" id="about" role="dialog" aria-labelledby="about-h" hidden>
<button class="close" type="button" data-about-close aria-label="Close">&times;</button>
<span class="script">Welcome, neighbor!</span><h2 class="hed" id="about-h">Why Sunny Mansfield?</h2>
<p><b>Created for the people. Written by the people.</b></p>
<p>Sunny Mansfield is a curated local media outlet that focuses on highlighting the positive side of Mansfield and Richland County: neighbors helping neighbors, new shops opening, students and athletes winning, lives worth celebrating, and the events that bring us together.</p>
<ul><li><b>Curated, not crowded.</b> We hand-pick the good news from local outlets and neighbors, and every story links back to its original source.</li>
<li><b>Uplifting, always.</b> We skip crime, crashes and arguing. There's plenty of that elsewhere.</li>
<li><b>Written with neighbors.</b> Students, business owners, churches and mentors all add stories, and an editor reviews every post.</li>
<li><b>Made to share.</b> Every story has a Share button. One share can make someone's day.</li></ul>
<div class="share"><button class="btn solid" type="button" data-about-close>Start reading</button><a class="textbtn" href="{e(site)}/submit.html">Share good news</a></div>
</aside>{newsletter_pop(cfg)}"""


def memories(cfg):
    real = cfg.get("postcards") or []
    if real:
        cards = "".join(f'<figure class="postcard"><img src="{e(p["image"])}" alt="{e(p["caption"])}" loading="lazy">'
                        f'<figcaption>{e(p["caption"])}</figcaption></figure>' for p in real[:4])
    else:
        cards = "".join(f'<figure class="postcard">{scene(k, i)}<figcaption>{e(cap)}</figcaption></figure>'
                        for i, (k, cap) in enumerate(POSTCARDS))
    return f"""<section class="wrap" aria-labelledby="mem-h"><div class="candy"><div class="candy-in memories">
<div class="greet" id="mem-h"><span class="script">Greetings from</span><span class="retro">Mansfield</span></div>
<div class="postcards">{cards}</div>
<p>Postcards and snapshots from around town. Got an old photo in a shoebox? <a class="link" href="{e(cfg['site_url'].rstrip('/'))}/submit.html">Send it in</a></p>
</div></div></section>"""


def biz_url(cfg, b):
    return f"{cfg['site_url'].rstrip('/')}/b/{b['slug']}.html"


def civic(cfg, businesses):
    site = cfg["site_url"].rstrip("/")
    more = (f'<a class="slide flyer add" href="{e(site)}/submit.html#spotlight"><span class="flyer-img"><span class="plus">+</span></span>'
            f'<span class="hed">Spotlight your business</span><span class="dek">Free for Richland County businesses</span></a>')
    cards = "".join(biz_card(cfg, b).replace('<article class="card"', '<article class="card slide"', 1) for b in businesses[:12])
    return rail("Shop local", cards + more, f'<a class="link" href="{e(site)}/businesses.html">See all</a>', rid="shops", kind="sec")


def newsletter_pop(cfg):
    """The weekly email sign-up as a pop-up, in the same look as the welcome email: the full-color logo,
    then the pitch and beehiiv's form (people confirm by email before they're added).
    beehiiv's form only loads when the pop-up opens, so pages stay fast."""
    nl = cfg.get("newsletter") or {}
    if not nl.get("page"):
        return ""
    form = (f'<div class="nl-form" data-form="{e(nl["beehiiv_form"])}"></div>' if nl.get("beehiiv_form") else
            f'<a class="btn solid" href="{e(nl["page"])}" target="_blank" rel="noopener">Subscribe</a>')
    day = f'every {e(nl["day"])}' if nl.get("day") else "a week"
    g = giveaway_open(cfg)
    if g:
        end = datetime.strptime(g["ends"], "%Y-%m-%d")
        rules = f'{cfg["site_url"].rstrip("/")}/giveaway.html'
        return (f'<dialog class="nlpop" id="nlpop" aria-labelledby="nl-h"><div class="nl2">'
                f'<button class="close" type="button" data-nl-close aria-label="Close">&times;</button>'
                f'<div class="nl-top"><span class="nl-logo" role="img" aria-label="{e(cfg["site_name"])}">{logo("logo-retro.svg")}</span>'
                f'<span class="script">Win a $50 gift card</span></div>'
                f'<div class="nl-body"><h2 class="nl-hed" id="nl-h" tabindex="-1" autofocus>Subscribe free for a chance to win.</h2>'
                f'<p class="nl-sub">Everyone subscribed by {end:%B} {end.day} is entered to win {e(g["prize"])}. Plus one short, free email {day} with the best of Mansfield and Richland County.</p>'
                f'{form}<p class="nl-fine">We\'ll email you once to confirm. Unsubscribe anytime. Ohio, 18+. <a class="link" href="{e(rules)}">Rules</a></p>'
                f'<button class="textbtn nl-no" type="button" data-nl-close>No thanks</button></div></div></dialog>'
                + newsletter_thanks(cfg, g))
    return (f'<dialog class="nlpop" id="nlpop" aria-labelledby="nl-h"><div class="nl2">'
            f'<button class="close" type="button" data-nl-close aria-label="Close">&times;</button>'
            f'<div class="nl-top"><span class="nl-logo" role="img" aria-label="{e(cfg["site_name"])}">{logo("logo-retro.svg")}</span>'
            f'<span class="script">Good news is on the way</span></div>'
            f'<div class="nl-body"><h2 class="nl-hed" id="nl-h" tabindex="-1" autofocus>Good news, straight to your inbox.</h2>'
            f'<p class="nl-sub">One short, free email {day} with the best of Mansfield and Richland County.</p>'
            f'<ul class="nl-list"><li><span class="nl-ico" aria-hidden="true">&#9728;</span>The week\'s best good news</li>'
            f'<li><span class="nl-ico" aria-hidden="true">&#9733;</span>Things to do this weekend</li></ul>'
            f'{form}<p class="nl-fine">We\'ll email you once to confirm. Unsubscribe anytime.</p>'
            f'<button class="textbtn nl-no" type="button" data-nl-close>No thanks</button></div></div></dialog>')


def newsletter_thanks(cfg, g):
    """After someone subscribes (beehiiv sends them back with ?subscribed=1): you're entered, now pass it on.
    Sharing is never an entry or a requirement (Facebook's rules for promotions), just a nice thing to do for a friend."""
    site = cfg["site_url"].rstrip("/")
    share = f"{site}/giveaway.html?utm_source=facebook&utm_medium=share&utm_campaign=subscriber-share"
    text_link = f"{site}/giveaway.html?utm_source=friend&utm_medium=share&utm_campaign=subscriber-share"
    fb = "https://www.facebook.com/sharer/sharer.php?u=" + urllib.parse.quote(share, safe="")
    end = datetime.strptime(g["ends"], "%Y-%m-%d")
    return (f'<dialog class="nlpop" id="nlthanks" aria-labelledby="nlt-h"><div class="nl2">'
            f'<button class="close" type="button" data-nlt-close aria-label="Close">&times;</button>'
            f'<div class="nl-top"><span class="nl-logo" role="img" aria-label="{e(cfg["site_name"])}">{logo("logo-retro.svg")}</span>'
            f'<span class="script">You\'re entered!</span></div>'
            f'<div class="nl-body"><h2 class="nl-hed" id="nlt-h" tabindex="-1">Thanks for subscribing.</h2>'
            f'<p class="nl-sub">Your first Sunny Mansfield Weekly lands soon. Know someone who\'d love {e(g["prize"])}? '
            f'Send them the giveaway before {end:%B} {end.day}.</p>'
            f'<div class="share"><a class="btn solid" href="{e(fb)}" target="_blank" rel="noopener" data-nlt-fb>Share on Facebook</a>'
            f'<button class="btn" type="button" data-nlt-send data-url="{e(text_link)}">Text a friend</button></div>'
            f'<p class="nl-fine">Sharing is optional and doesn\'t change your chances.</p>'
            f'<button class="textbtn nl-no" type="button" data-nlt-close>Maybe later</button></div></div></dialog>')


def newsletter_inline(cfg):
    """A sign-up box under every story. Its button opens the newsletter pop-up, which loads beehiiv's form."""
    if not (cfg.get("newsletter") or {}).get("page"):
        return ""
    g = giveaway_open(cfg)
    if g:
        end = datetime.strptime(g["ends"], "%Y-%m-%d")
        rules = f'{cfg["site_url"].rstrip("/")}/giveaway.html'
        return (f'<aside class="nl-inline" aria-label="Email newsletter giveaway"><span class="script">Win a $50 gift card</span>'
                f'<p class="nl-in-hed">Subscribe free by {end:%B} {end.day} for a chance to win {e(g["prize"])}.</p>'
                f'<p class="nl-in-sub">Every subscriber is entered, and you get one short, free email a week with Mansfield\'s good news. '
                f'Ohio, 18+. <a class="link" href="{e(rules)}">Rules</a></p>'
                f'<button class="btn solid" type="button" data-nl>Enter free</button></aside>')
    return ('<aside class="nl-inline" aria-label="Email newsletter"><span class="script">Like good news?</span>'
            '<p class="nl-in-hed">Get Mansfield\'s good news in your inbox every Thursday.</p>'
            '<p class="nl-in-sub">One short, free email with the week\'s best stories and things to do. Unsubscribe anytime.</p>'
            '<button class="btn solid" type="button" data-nl>Get the free email</button></aside>')


NL_ORANGE, NL_INK, NL_CREAM, NL_MUTED = "#D9531E", "#012438", "#F5FCFE", "#3E5A6B"


def make_newsletter_issue(cfg, out, stories, flyers=(), funds=(), listings=(), jobs=(), birthdays=(), dogs=()):
    """This week's newsletter, built from the site's own sections, in two forms:
    newsletter/issue.html, a branded email-style page to read or paste into beehiiv, and
    newsletter/issue.json, the same issue as beehiiv editor blocks so it can be loaded into a draft in one step.
    Empty sections are left out."""
    site = cfg["site_url"].rstrip("/")
    canon = (cfg.get("canonical_url") or site).rstrip("/")
    absu = lambda u: u if not u or u.startswith("http") else canon + ("" if u.startswith("/") else "/") + u
    now = datetime.now(timezone.utc)
    week = now - timedelta(days=7)
    today = eastern().date()
    utm = lambda u: u + ("&" if "?" in u else "?") + "utm_source=newsletter" if u.startswith(canon) else u
    short = lambda t, n=170: t if len(t) <= n else t[:n - 10].rsplit(" ", 1)[0] + "…"
    sections = []  # (heading, [items]); item = dict(title, url, text, image, kicker, button)

    news = [x for x in stories if x["section"] != "life" and x["date"] >= week]
    news.sort(key=lambda x: (not x.get("image"), -x["date"].timestamp()))
    if news:
        sections.append(("This week's good news", [
            {"title": x["title"], "url": utm(canon + f"/s/{x['id']}.html"), "text": short(" ".join((x.get("summary") or "").split())),
             "image": absu(x.get("image") or "") if i == 0 else "", "kicker": x.get("source") or ""} for i, x in enumerate(news[:5])]))
    dayof = lambda f: f["day"].date() if isinstance(f["day"], datetime) else f["day"]
    called_off = lambda f: re.match(r"\W*(cancel|postpone|call(ed)? off)", (f.get("title") or "") + " " + (f.get("summary") or ""), re.I) or \
        re.match(r"\W*(cancel|postpone)", f.get("summary") or "", re.I)
    soon = sorted((f for f in flyers if f.get("day") and today <= dayof(f) <= today + timedelta(days=9) and not called_off(f)), key=dayof)
    if soon:
        sections.append(("Coming up around town", [
            {"title": f["title"], "url": utm(canon + event_url(f)), "kicker": f["day"].strftime("%a, %b %-d") + (" · " + f["town"] if f.get("town") else ""),
             "text": short(" ".join((f.get("summary") or "").split()), 140)} for f in soon[:5]]))
    dog = dog_of_the_day(dogs)
    if dog:
        about = " · ".join(v for v in (dog.get("breed"), dog.get("age"), dog.get("sex")) if v)
        sections.append(("Adopt-a-Paw: dog of the week", [
            {"title": f"Meet {dog['name']}", "url": dog["url"], "image": (dog.get("big") or dog.get("image") or "").replace("h_1000", "h_600"),
             "text": (about + ". " if about else "") + f"{dog['name']} is waiting at the {(cfg.get('shelter') or {}).get('name', 'Richland County Dog Shelter')} for a family.",
             "button": f"Meet {dog['name']}"}]))
    if funds:
        sections.append(("Neighbors helping neighbors", [
            {"title": f["title"], "url": utm(canon + fund_url(f)), "kicker": f.get("town") or "Richland County",
             "text": short(" ".join((f.get("summary") or "").split()), 140)} for f in list(funds)[:3]]))
    fresh = [x for x in listings if x["date"] >= week][:4]
    if fresh:
        sections.append(("Free stuff", [
            {"title": x["title"], "url": utm(canon + f"/free/{x['id']}.html"), "kicker": x.get("town") or "Richland County",
             "text": short(x["summary"], 120)} for x in fresh]))
    hiring = [j for j in jobs if j["date"] >= week][:4]
    if hiring:
        sections.append(("Now hiring", [
            {"title": j["title"], "url": utm(canon + f"/jobs/{j['id']}.html"),
             "kicker": " · ".join(v for v in (j["employer"], j.get("pay"), j.get("town")) if v), "text": ""} for j in hiring]))
    cakes = [b for b in birthdays][:8]
    if cakes:
        sections.append(("Birthday shout-outs", [
            {"title": "Happy birthday, " + ", ".join(b["name"] for b in cakes[:-1]) + (" and " if len(cakes) > 1 else "") + cakes[-1]["name"] + "!",
             "url": utm(canon + "/birthdays.html"), "text": "Want to surprise someone? Send a free birthday shout-out.", "button": "Send a shout-out"}]))

    # Once the subscriber giveaway is over, every issue asks readers to pass the newsletter on (free, no beehiiv plan needed).
    g = (cfg.get("newsletter") or {}).get("giveaway") or {}
    nl = ((cfg.get("newsletter") or {}).get("page") or "").rstrip("/")
    if nl and not (g.get("live") and g.get("ends", "") >= today.isoformat()):
        sections.append(("Pass it on", [
            {"title": "Know someone who'd love good news from Mansfield?", "url": f"{nl}/subscribe?utm_source=newsletter&utm_medium=email&utm_campaign=pass-it-on",
             "text": "Forward this email to a neighbor, a friend who moved away or anyone who could use some good news. "
                     "It's free, it comes once a week, and they can sign up in ten seconds.", "button": "Share the sign-up link"}]))

    header = canon + "/brand/email-weekly.png"
    week_of = (today - timedelta(days=today.weekday())).strftime("%B %-d, %Y")
    intro = "Hi neighbor! Here's the good news from around Mansfield and Richland County this week."
    addr = mailing_address(cfg)

    # 1. The email-style page (inline styles and tables, so it also pastes cleanly)
    F = "font-family:Georgia,'Times New Roman',serif;"
    S = "font-family:Helvetica,Arial,sans-serif;"
    btn = lambda label, url: (f'<p style="margin:14px 0 4px"><a href="{e(url)}" style="{S}display:inline-block;background:{NL_ORANGE};color:#fff;'
                              f'text-decoration:none;font-weight:700;font-size:15px;padding:12px 22px">{e(label)}</a></p>')
    rows = []
    for head, items in sections:
        rows.append(f'<h2 style="{S}font-size:13px;letter-spacing:2px;text-transform:uppercase;color:{NL_ORANGE};margin:34px 0 4px;'
                    f'padding-top:18px;border-top:2px solid {NL_INK}">{e(head)}</h2>')
        for it in items:
            img = (f'<a href="{e(it["url"])}"><img src="{e(it["image"])}" alt="{e(it["title"])}" width="560" '
                   f'style="display:block;width:100%;max-width:560px;height:auto;margin:12px 0 4px;border:0"></a>') if it.get("image") else ""
            kick = f'<p style="{S}font-size:12px;letter-spacing:1px;text-transform:uppercase;color:{NL_MUTED};margin:14px 0 2px">{e(it["kicker"])}</p>' if it.get("kicker") else ""
            text = f'<p style="{S}font-size:15px;line-height:1.55;color:{NL_INK};margin:4px 0 0">{e(it["text"])}</p>' if it.get("text") else ""
            title = f'<h3 style="{F}font-size:20px;line-height:1.25;margin:{"6px" if kick else "14px"} 0 0"><a href="{e(it["url"])}" style="color:{NL_INK};text-decoration:none">{e(it["title"])}</a></h3>'
            rows.append(img + kick + title + text + (btn(it["button"], it["url"]) if it.get("button") else ""))
    body = "\n".join(rows) or f'<p style="{S}">No new posts this week yet.</p>'
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>{e(cfg["site_name"])} weekly · Week of {e(week_of)}</title></head>
<body style="margin:0;background:#e6f2f7"><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:{NL_CREAM};border:2px solid {NL_INK}">
<tr><td><a href="{e(utm(canon + '/'))}"><img src="{e(header)}" alt="{e(cfg['site_name'])}: good news, every week" width="600" style="display:block;width:100%;height:auto;border:0"></a></td></tr>
<tr><td style="padding:8px 24px 28px">
<p style="{S}font-size:12px;letter-spacing:2px;text-transform:uppercase;color:{NL_MUTED};margin:18px 0 6px">Week of {e(week_of)}</p>
<p style="{S}font-size:16px;line-height:1.55;color:{NL_INK};margin:0">{e(intro)}</p>
{body}
<div style="margin-top:34px;padding:22px;background:{NL_ORANGE};color:#fff;text-align:center">
<p style="{F}font-size:22px;margin:0 0 6px;color:#fff">Got good news?</p>
<p style="{S}font-size:15px;margin:0 0 14px;color:#fff">Tell us about a neighbor, a new shop or a big win. It's free.</p>
<a href="{e(utm(canon + '/submit.html'))}" style="{S}display:inline-block;background:#fff;color:{NL_ORANGE};font-weight:700;text-decoration:none;padding:12px 22px">Share good news</a></div>
<p style="{S}font-size:12px;line-height:1.6;color:{NL_MUTED};text-align:center;margin:26px 0 0">{e(cfg["site_name"])} · {e(addr)}</p>
</td></tr></table></td></tr></table></body></html>"""

    # 2. The same issue as beehiiv editor blocks
    txt = lambda t, **m: {"type": "text", "text": t, **({"marks": [{"type": k, "attrs": v} if v else {"type": k} for k, v in m.items()]} if m else {})}
    para = lambda *c: {"type": "paragraph", "content": list(c)} if c else {"type": "paragraph"}
    image = lambda src, url, alt: {"type": "imageBlock", "attrs": {"src": src, "url": url, "alt": alt, "width": "100%", "align": "center",
                                                                   "isUploaded": False, "allowExternal": True, "source": "url"},
                                   "content": [{"type": "figcaption"}]}
    button = lambda label, url: {"type": "button", "attrs": {"href": url, "target": "_blank", "alignment": "center", "size": "large", "isCustom": True,
                                                             "customBackgroundColor": NL_ORANGE, "customTextColor": "#FFFFFF"},
                                 "content": [txt(label)]}
    doc = [image(header, utm(canon + "/"), cfg["site_name"] + ": good news, every week"),
           para(txt(f"Week of {week_of}", bold=None)), para(txt(intro))]
    for head, items in sections:
        doc.append({"type": "horizontalRule"})
        doc.append({"type": "heading", "attrs": {"level": 2}, "content": [txt(head)]})
        for it in items:
            if it.get("image"):
                doc.append(image(it["image"], it["url"], it["title"]))
            if it.get("kicker"):
                doc.append(para(txt(it["kicker"], italic=None)))
            doc.append({"type": "heading", "attrs": {"level": 3}, "content": [txt(it["title"], link={"href": it["url"], "target": "_blank"})]})
            if it.get("text"):
                doc.append(para(txt(it["text"])))
            if it.get("button"):
                doc.append(button(it["button"], it["url"]))
    doc += [{"type": "horizontalRule"}, {"type": "heading", "attrs": {"level": 2, "textAlign": "center"}, "content": [txt("Got good news?")]},
            {"type": "paragraph", "attrs": {"textAlign": "center"}, "content": [txt("Tell us about a neighbor, a new shop or a big win. It's free.")]},
            button("Share good news", utm(canon + "/submit.html"))]
    bits = [{"This week's good news": "The week's good news", "Coming up around town": "things to do",
             "Neighbors helping neighbors": "neighbors helping neighbors", "Now hiring": "local jobs"}.get(h, "") for h, _ in sections]
    if dog:
        bits.insert(2, f"{dog['name']} from Adopt-a-Paw")
    bits = [b for b in bits if b]
    preview = (", ".join(bits[:3]) + " and more.") if bits else intro
    meta = {"subject": f"Good news from Mansfield: week of {week_of.rsplit(',', 1)[0]}", "preview": preview[:1].upper() + preview[1:], "week_of": week_of,
            "sections": [h for h, _ in sections], "doc": {"type": "doc", "content": doc}}
    folder = out / "newsletter"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "issue.html").write_text(html)
    (folder / "issue.json").write_text(json.dumps(meta, ensure_ascii=False, default=str))
    return meta


# ---------------------------------------------------------------------------------------------------------------------
# The Sunny Roundup: one original weekly article that walks through the week's good news, with photos.
# Each build writes roundup/this-week.json. Every Sunday evening .github/workflows/roundup.yml saves that file into
# roundups/<date>.json in the repository, so past roundups stay up after their stories leave the front page.
# An editor can add an "editor_note" (a paragraph or two in their own words) to a saved file; it leads the article.
ROUNDUPS = HERE / "roundups"
ROUNDUP_SECTIONS = [("good", "Good news"), ("sports", "Sports"), ("students", "Student Voices"), ("hoods", "Around the neighborhoods"),
                    ("biz", "Local business"), ("seniors", "Seniors")]
ROUNDUP_PER_SECTION = 5


def roundup_this_week(cfg, stories):
    """This week's roundup: stories from the last 7 days that have a photo (no story shows without one), grouped by section.
    Neighbors' own posts link to their page here; outside news links straight to the original reporting, so a saved
    roundup keeps working after the story's preview page on this site is gone."""
    canon = (cfg.get("canonical_url") or cfg["site_url"]).rstrip("/")
    now = datetime.now(timezone.utc)
    week = [s for s in stories if s["section"] not in ("life", "sales") and s["date"] >= now - timedelta(days=7)]
    short = lambda t, n=220: t if len(t) <= n else t[:n - 10].rsplit(" ", 1)[0] + "…"
    items = []
    for key, _ in ROUNDUP_SECTIONS:
        got = [s for s in week if s["section"] == key and s.get("image")]
        got.sort(key=lambda s: (not s.get("community"), -s["date"].timestamp()))  # neighbors' posts first, then newest
        for s in got[:ROUNDUP_PER_SECTION]:
            img = s["image"] if s["image"].startswith("https://") else f"{canon}/{s['image'].lstrip('/')}"
            items.append({"section": key, "title": s["title"], "source": s.get("source") or "",
                          "url": f"{canon}/s/{s['id']}.html" if s.get("community") else s["link"],
                          "summary": short(" ".join((s.get("summary") or "").split())), "image": img,
                          "community": bool(s.get("community")), "date": s["date"].date().isoformat()})
    counts = {k: sum(1 for s in week if s["section"] == k) for k, _ in ROUNDUP_SECTIONS}
    out = {"date": eastern().date().isoformat(), "total": len(week), "neighbors": sum(1 for s in week if s.get("community")),
           "counts": {k: v for k, v in counts.items() if v}, "items": items}
    if (poll := polls.roundup_block(cfg.get("polls"), cfg.get("poll_results") or [])):
        out["poll"] = poll  # the newsletter's "Weekly poll" block
    return out


def load_roundups():
    """Saved roundups, newest first. A file that won't parse, or has no items, is skipped."""
    out = []
    for path in sorted(ROUNDUPS.glob("*.json"), reverse=True) if ROUNDUPS.is_dir() else []:
        try:
            r = json.loads(path.read_text())
        except ValueError:
            note(f"Roundup {path.name}: skipped (not valid JSON)")
            continue
        if r.get("items"):
            r["date"] = r.get("date") or path.stem
            out.append(r)
    return out


def roundup_url(cfg, r):
    return f"{cfg['site_url'].rstrip('/')}/roundup/{r['date']}.html"


def roundup_title(r):
    day = datetime.fromisoformat(r["date"])
    return f"The Sunny Roundup: Mansfield's Good News for the Week of {day.strftime('%B %-d, %Y')}"


def roundup_intro(r):
    """A few plain sentences about the week, written from the numbers, so every roundup opens differently."""
    names = dict(ROUNDUP_SECTIONS)
    total, neighbors = r.get("total") or len(r["items"]), r.get("neighbors") or 0
    first = f"{total} good {'story' if total == 1 else 'stories'} came out of Mansfield and Richland County this week"
    first += f", and {neighbors} of them {'was' if neighbors == 1 else 'were'} sent in by neighbors." if neighbors else "."
    ranked = sorted((r.get("counts") or {}).items(), key=lambda kv: -kv[1])
    parts = [f"{names[k].lower()} ({v})" for k, v in ranked if k in names]
    mix = ""
    if len(parts) > 1:
        mix = f"The biggest share was {parts[0]}, followed by " + (", ".join(parts[1:-1]) + " and " if len(parts) > 2 else "") + parts[-1] + "."
    elif parts:
        mix = f"All of it was {parts[0].rsplit(' (', 1)[0]}."
    return [first, mix, "Here are the highlights with photos. Tap a headline for the full story."]


def roundup_slide(cfg, r):
    """The newest roundup as the first card of the Good News shelf, for the week after it comes out."""
    top = r["items"][0]
    return (f'<article class="card slide roundup-card" data-sec="good"><a class="photo" href="{e(roundup_url(cfg, r))}" tabindex="-1" aria-hidden="true">'
            f'<img src="{e(top["image"])}" alt="" loading="lazy" referrerpolicy="no-referrer"></a>'
            f'<span class="caps kicker">Sunny Roundup</span><h3 class="hed"><a href="{e(roundup_url(cfg, r))}">{e(roundup_title(r))}</a></h3>'
            f'<p class="dek">{e(roundup_intro(r)[0])}</p><div class="meta"><span>By {e(cfg["site_name"])}</span></div></article>')


def render_roundup_page(cfg, r, roundups, stories):
    site = cfg["site_url"].rstrip("/")
    url, title = roundup_url(cfg, r), roundup_title(r)
    names = dict(ROUNDUP_SECTIONS)
    note_html = "".join(f"<p>{e(p.strip())}</p>" for p in (r.get("editor_note") or "").split("\n\n") if p.strip())
    intro = "".join(f"<p>{e(p)}</p>" for p in roundup_intro(r) if p)
    blocks = []
    for key, name in ROUNDUP_SECTIONS:
        its = [i for i in r["items"] if i["section"] == key]
        if not its:
            continue
        cards = "".join(
            f'<article class="card"><a class="photo" href="{e(i["url"])}"{"" if i.get("community") else " target=\"_blank\" rel=\"noopener\""} tabindex="-1" aria-hidden="true">'
            f'<img src="{e(i["image"])}" alt="{e(i["title"])}" loading="lazy" referrerpolicy="no-referrer"></a>'
            f'<span class="caps kicker">{e(i["source"])}{" · Community" if i.get("community") else ""}</span>'
            f'<h3 class="hed"><a href="{e(i["url"])}"{"" if i.get("community") else " target=\"_blank\" rel=\"noopener\""}>{e(i["title"])}</a></h3>'
            + (f'<p class="dek">{e(i["summary"])}</p>' if i.get("summary") else "") + "</article>" for i in its)
        blocks.append(f'<section class="wrap latest"><h2 class="label">{e(name)}</h2><div class="grid">{cards}</div></section>')
    older = [o for o in roundups if o["date"] != r["date"]][:6]
    more = ("".join(f'<li><a class="link" href="{e(roundup_url(cfg, o))}">{e(roundup_title(o))}</a></li>' for o in older))
    more = (f'<section class="wrap latest"><h2 class="label">Earlier roundups</h2><ul class="roundup-list">{more}</ul>'
            f'<p><a class="link" href="{e(site)}/roundup/">All roundups</a></p></section>') if more else ""
    inner = f"""<section class="wrap pagehead roundup-head"><span class="script">Sunny Roundup</span><h1 class="retro sm">Good News for the Week of {datetime.fromisoformat(r["date"]).strftime("%B %-d")}</h1>
<p class="caps watch-meta">By {e(cfg["site_name"])} &middot; {datetime.fromisoformat(r["date"]).strftime("%B %-d, %Y")}</p>
<div class="intro">{('<h2 class="caps kicker">From the editor</h2>' + note_html) if note_html else ""}{intro}</div>
<div class="share"><a class="btn fb" href="{e(fb_share(url))}" target="_blank" rel="noopener">{FB_ICON}Share on Facebook</a>
<button class="textbtn" type="button" data-copy="{e(url)}">Copy link</button></div></section>
{"".join(blocks)}
{newsletter_inline(cfg)}
{more}
{submit_band(cfg, site)}"""
    desc = " ".join(roundup_intro(r)[:2])
    data = [{"@context": "https://schema.org", "@type": "NewsArticle", "headline": title[:110], "description": desc, "url": url,
             "mainEntityOfPage": url, "datePublished": r["date"], "dateModified": r["date"], "inLanguage": "en-US",
             "articleSection": "Sunny Roundup", "author": {"@id": f"{site}/#org"}, "publisher": publisher(cfg),
             "image": [r["items"][0]["image"]], "contentLocation": {"@type": "Place", "name": "Richland County, Ohio"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Sunny Roundup", f"{site}/roundup/"), (title, url)])]
    return shell(cfg, f"{title} · {cfg['site_name']}", desc, url, inner, stories, image=r["items"][0]["image"], data=data)


def render_roundup_index(cfg, roundups, stories):
    site = cfg["site_url"].rstrip("/")
    about = "Every Sunday, the week's good news from Mansfield and Richland County in one place, with photos."
    if roundups:
        cards = "".join(roundup_slide(cfg, r).replace(' slide roundup-card', ' roundup-card', 1) for r in roundups)
        body = f'<section class="wrap latest"><h2 class="label">Every roundup</h2><div class="grid">{cards}</div></section>'
    else:
        body = '<section class="wrap latest"><p class="intro">The first roundup comes out this Sunday evening.</p></section>'
    inner = f"""{page_title("Every Sunday", "The Sunny Roundup", e(about))}
{body}
{newsletter_inline(cfg)}"""
    data = hub_data(cfg, "The Sunny Roundup", "roundup/", about)
    return shell(cfg, f"The Sunny Roundup · {cfg['site_name']}", about, f"{site}/roundup/", inner, stories, data=data,
                 index=bool(roundups))


def write_roundups(cfg, stories, out, rebase=lambda t: t):
    """roundup/this-week.json (saved on Sundays by the roundup workflow), a page per saved roundup and the archive page."""
    folder = out / "roundup"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "this-week.json").write_text(json.dumps(roundup_this_week(cfg, stories), ensure_ascii=False, indent=1))
    roundups = load_roundups()
    for r in roundups:
        (folder / f"{r['date']}.html").write_text(rebase(render_roundup_page(cfg, r, roundups, stories)))
    (folder / "index.html").write_text(rebase(render_roundup_index(cfg, roundups, stories)))
    return roundups


# ---------------------------------------------------------------------------------------------------------------------
# Search: a magnifying glass in the menu bar opens search.html, which searches search.json in the reader's browser
# (no search service, nothing sent anywhere). Rebuilt every run, so it always matches what's on the site.
SEARCH_ICON = ('<svg viewBox="0 0 24 24" aria-hidden="true" width="18" height="18"><circle cx="10.5" cy="10.5" r="6.5" fill="none" '
               'stroke="currentColor" stroke-width="2.4"/><path d="M15.5 15.5 21 21" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/></svg>')
SEARCH_CSS = """
.searchbox{display:flex;gap:8px;max-width:680px;margin:0 auto 8px}
.searchbox input{flex:1;min-width:0;min-height:48px;padding:0 14px;border:2px solid var(--text);border-radius:0;font:500 17px/1.3 var(--sans);background:#fff}
.searchbox input:focus{outline:3px solid var(--secondary);outline-offset:1px}
.search-count{max-width:680px;margin:6px auto 18px;color:var(--muted,#3e5a6b);font:600 13px/1.4 var(--sans)}
.search-results{list-style:none;margin:0 auto;padding:0;max-width:680px}
.search-results li{display:grid;grid-template-columns:96px 1fr;gap:14px;padding:14px 0;border-top:1px solid var(--border-subtle)}
.search-results li.noimg{grid-template-columns:1fr}
.search-results img{width:96px;height:72px;object-fit:cover;display:block;background:#eee}
.search-results .hed{font-size:18px;margin:2px 0 4px}.search-results .hed a{color:inherit;text-decoration:none}
.search-results .hed a:hover{text-decoration:underline}
.search-results p{margin:0;font-size:14px;line-height:1.5}
.search-results mark{background:#ffe1c9;color:inherit}
"""
SEARCH_JS = r"""<script>(()=>{const box=document.getElementById('q'),list=document.getElementById('results'),count=document.getElementById('count');
let all=[];const norm=t=>(t||'').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g,'');
const esc=t=>(t||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const mark=(t,ws)=>{let h=esc(t);ws.forEach(w=>{if(w.length>1)h=h.replace(new RegExp('('+w.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+')','gi'),'<mark>$1</mark>')});return h};
function run(){const q=box.value.trim(),ws=norm(q).split(/\s+/).filter(Boolean);
 history.replaceState(null,'',q?'?q='+encodeURIComponent(q):location.pathname);
 if(!ws.length){list.innerHTML='';count.textContent=all.length?'Search '+all.length+' stories, events, businesses and jobs.':'';return}
 const hits=all.map(x=>{const t=norm(x.t),b=norm(x.t+' '+x.k+' '+x.s+' '+x.x);if(!ws.every(w=>b.includes(w)))return null;
  return [x,ws.filter(w=>t.includes(w)).length]}).filter(Boolean).sort((a,b)=>b[1]-a[1]||(b[0].n||0)-(a[0].n||0)).slice(0,60);
 count.textContent=hits.length?(hits.length===60?'Top 60 results':hits.length+' result'+(hits.length===1?'':'s'))+' for \u201c'+q+'\u201d':'Nothing found for \u201c'+q+'\u201d. Try fewer or shorter words.';
 list.innerHTML=hits.map(([x])=>'<li'+(x.i?'':' class="noimg"')+'>'+(x.i?'<a href="'+esc(x.u)+'" tabindex="-1" aria-hidden="true"><img src="'+esc(x.i)+'" alt="" loading="lazy" referrerpolicy="no-referrer"></a>':'')
  +'<div><span class="caps kicker">'+esc(x.k)+(x.d?' \u00b7 '+esc(x.d):'')+'</span><h2 class="hed"><a href="'+esc(x.u)+'">'+mark(x.t,ws)+'</a></h2>'
  +(x.x?'<p>'+mark(x.x,ws)+'</p>':'')+'</div></li>').join('')}
let t=0;box.addEventListener('input',()=>{clearTimeout(t);t=setTimeout(run,120)});
document.getElementById('searchform').addEventListener('submit',ev=>{ev.preventDefault();run()});
box.value=new URLSearchParams(location.search).get('q')||'';
fetch(document.getElementById('searchform').dataset.index).then(r=>r.json()).then(d=>{all=d;run()}).catch(()=>{count.textContent='Search is unavailable right now. Please try again in a minute.'})})();</script>"""


def search_index(cfg, stories, flyers=(), businesses=(), jobs=()):
    """Everything worth finding, newest first: stories, upcoming and recent events, business spotlights and jobs."""
    site = cfg["site_url"].rstrip("/")
    short = lambda t, n=180: (lambda t: t if len(t) <= n else t[:n - 10].rsplit(" ", 1)[0] + "…")(" ".join((t or "").split()))
    pic = lambda src: img_src(src) if src else ""
    when = lambda d: d.strftime("%b %-d, %Y") if d else ""
    out = []
    for s in stories:
        if not s.get("image"):
            continue  # no story shows without a photo
        out.append({"t": s["title"], "u": page_url(cfg, s), "k": s.get("label") or SECTION_NAMES.get(s["section"], "Good News"),
                    "s": s.get("source") or "", "x": short(s.get("summary")), "i": pic(s["image"]), "d": when(s["date"]),
                    "n": int(s["date"].timestamp())})
    for f in flyers:
        day = f.get("day")
        stamp = int(datetime.combine(day if not isinstance(day, datetime) else day.date(), datetime.min.time()).timestamp()) if day else 0
        out.append({"t": f["title"], "u": site + event_url(f), "k": "Event" + (f" · {f['town']}" if f.get("town") else ""), "s": "",
                    "x": short(f.get("summary")), "i": pic(f.get("image")), "d": when(day), "n": stamp})
    for b in businesses:
        if b.get("sample"):
            continue
        out.append({"t": b["name"], "u": biz_url(cfg, b), "k": "Business spotlight", "s": b.get("neighborhood") or "",
                    "x": short(b.get("what")), "i": pic(b.get("image")), "d": "", "n": 0})
    for j in jobs:
        out.append({"t": j["title"], "u": job_url(cfg, j), "k": "Job", "s": " ".join(v for v in (j.get("employer"), j.get("town")) if v),
                    "x": " · ".join(v for v in (j.get("employer"), j.get("pay"), j.get("town")) if v), "i": "", "d": when(j.get("date")),
                    "n": int(j["date"].timestamp()) if j.get("date") else 0})
    return out


def render_search(cfg, stories):
    site = cfg["site_url"].rstrip("/")
    inner = f"""{page_title("Find it", "Search Sunny Mansfield", "Stories, events, local businesses and jobs from around Mansfield and Richland County.")}
<section class="wrap"><form class="searchbox" id="searchform" role="search" data-index="{e(site)}/search.json" action="{e(site)}/search.html">
<label class="vh" for="q">Search</label><input id="q" name="q" type="search" placeholder="Try Shelby, football, bakery…" autocomplete="off" autofocus>
<button class="btn solid" type="submit">Search</button></form>
<p class="search-count" id="count" role="status" aria-live="polite"></p><ul class="search-results" id="results"></ul></section>
<style>{SEARCH_CSS}</style>"""
    return shell(cfg, f"Search · {cfg['site_name']}", "Search good news, events, local businesses and jobs on Sunny Mansfield.",
                 f"{site}/search.html", inner, stories, extra=SEARCH_JS, index=False)


# Saved stories and home town. Anyone can tap Save (kept in their browser); readers who sign in on saved.html get them on
# every device (Supabase table reader_prefs, schema.sql). The front page puts "Good news from <your town>" first.
BOOKMARK_ICON = ('<svg viewBox="0 0 24 24" aria-hidden="true" width="18" height="18"><path d="M6 3h12v18l-6-4.5L6 21z" fill="none" '
                 'stroke="currentColor" stroke-width="2.3" stroke-linejoin="round"/></svg>')
SAVE_CSS = """
.navbar .navsaved{align-self:center;position:relative;display:inline-flex;align-items:center;justify-content:center;width:44px;height:44px;
  margin-left:auto;flex:none;color:var(--text)}
.navbar .navsaved+.navsearch{margin-left:0}
.navbar .navsaved:hover,.navbar .navsaved.on{color:var(--secondary)}
.navsaved .savedn{position:absolute;top:5px;right:3px;min-width:16px;height:16px;padding:0 4px;border-radius:8px;corner-shape:squircle;background:var(--secondary);
  color:#fff;font:700 10px/16px var(--sans);text-align:center}
.savebtn[aria-pressed="true"]{color:var(--secondary)}
.mytown .rail-head .link{margin-left:auto}
"""
SAVE_JS = r"""<script>(()=>{const K='sm-saved';
const get=()=>{try{const a=JSON.parse(localStorage.getItem(K)||'[]');return Array.isArray(a)?a:[]}catch(_){return[]}};
const put=a=>{try{localStorage.setItem(K,JSON.stringify(a.slice(0,200)));localStorage.setItem('sm-saved-at',String(Date.now()))}catch(_){}};
function mark(){const ids=new Set(get().map(x=>x.id));
 document.querySelectorAll('[data-save]').forEach(b=>{const on=ids.has(b.dataset.save);b.setAttribute('aria-pressed',on);b.textContent=on?'Saved':'Save'});
 document.querySelectorAll('[data-saved-count]').forEach(c=>{c.textContent=ids.size||'';c.hidden=!ids.size})}
function info(b){const a=b.closest('article');const h=a&&a.querySelector('.hed');const img=a&&a.querySelector('img');const k=a&&a.querySelector('.kicker');
 return {id:b.dataset.save,t:((h&&h.textContent)||document.title).trim().slice(0,200),u:b.dataset.u||location.href,
  i:img?img.getAttribute('src'):'',k:k?k.textContent.trim().slice(0,60):'',at:Date.now()}}
window.smSaved={get,put,mark};
document.addEventListener('click',ev=>{const b=ev.target.closest('[data-save]');if(!b)return;ev.preventDefault();
 const a=get(),i=a.findIndex(x=>x.id===b.dataset.save);
 if(i>=0){a.splice(i,1);put(a);mark();window.smSay&&smSay('Removed from your saved stories.')}
 else{a.unshift(info(b));put(a);mark();window.smSay&&smSay('Saved. Tap the bookmark at the top of any page to read it later.')}});
mark();
const shelves=document.getElementById('shelves');
// Picked for you: the topics this reader opens most (counted in this browser only, never sent anywhere) and the
// newest stories on those topic pages they haven't read yet. Needs a few story visits before it shows.
const tp=document.querySelector('[data-topic]');
if(tp){try{const c=JSON.parse(localStorage.getItem('sm-topics')||'{}');c[tp.dataset.topic]=(c[tp.dataset.topic]||0)+1;
 localStorage.setItem('sm-topics',JSON.stringify(c));const s=JSON.parse(localStorage.getItem('sm-seen')||'[]');
 s.unshift(location.pathname);localStorage.setItem('sm-seen',JSON.stringify([...new Set(s)].slice(0,300)))}catch(_){}}
if(shelves){let c={},seen=[];try{c=JSON.parse(localStorage.getItem('sm-topics')||'{}');seen=JSON.parse(localStorage.getItem('sm-seen')||'[]')}catch(_){}
 const tops=Object.entries(c).filter(x=>x[1]>=2).sort((a,b)=>b[1]-a[1]).slice(0,2).map(x=>x[0]);
 if(tops.length)Promise.all(tops.map(t=>fetch((window.SM_BASE||'')+'/topics/'+t+'.html').then(r=>r.ok?r.text():'').catch(()=>''))).then(pages=>{
  const got=[],hrefs=new Set();pages.forEach(h=>{if(!h)return;const d=new DOMParser().parseFromString(h,'text/html');
   d.querySelectorAll('.latest .grid article.card').forEach(a=>{const l=a.querySelector('a[href]'),href=l?new URL(l.getAttribute('href'),location.href).pathname:'';
    if(a.querySelector('img')&&href&&!hrefs.has(href)&&!seen.includes(href)){hrefs.add(href);got.push(a)}})});
  if(got.length<3)return;
  const box=document.createElement('section');box.className='wrap railbox sec mytown';
  box.innerHTML='<div class="rail-head"><h2 class="label">Picked for you</h2><span class="hint">From what you read here. Kept on this device only.</span>'
   +'<div class="rail-nav"><button class="arrow" type="button" data-d="-1" aria-label="Back"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg></button>'
   +'<button class="arrow" type="button" data-d="1" aria-label="Next"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg></button></div></div><div class="rail" tabindex="0"></div>';
  const rail=box.querySelector('.rail');got.slice(0,10).forEach(a=>{a.classList.add('slide');rail.appendChild(document.importNode(a,true))});
  box.querySelectorAll('[data-d]').forEach(b=>b.onclick=()=>rail.scrollBy({left:rail.clientWidth*.9*b.dataset.d,behavior:'smooth'}));
  shelves.prepend(box);mark()})}
const town=(localStorage.getItem('sm-town')||'').trim();
if(town&&shelves){const slug=town.toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'');
 fetch((window.SM_BASE||'')+'/town/'+slug+'.html').then(r=>r.ok?r.text():'').then(h=>{if(!h)return;
  const d=new DOMParser().parseFromString(h,'text/html');const g=d.querySelector('.latest .grid'),cards=g?[...g.querySelectorAll('article.card')].filter(c=>c.querySelector('img')).slice(0,10):[];if(!cards.length)return;
  const box=document.createElement('section');box.className='wrap railbox sec mytown';
  box.innerHTML='<div class="rail-head"><h2 class="label"></h2><a class="link" href="'+(window.SM_BASE||'')+'/saved.html#town">Change town</a>'
   +'<div class="rail-nav"><button class="arrow" type="button" data-d="-1" aria-label="Back"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg></button>'
   +'<button class="arrow" type="button" data-d="1" aria-label="Next"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg></button></div></div><div class="rail" tabindex="0"></div>';
  box.querySelector('h2').textContent='Good news from '+town;const rail=box.querySelector('.rail');
  cards.forEach(c=>{c.classList.add('slide');rail.appendChild(document.importNode(c,true))});
  box.querySelectorAll('[data-d]').forEach(b=>b.onclick=()=>rail.scrollBy({left:rail.clientWidth*.9*b.dataset.d,behavior:'smooth'}));
  shelves.prepend(box);mark()}).catch(()=>{})}
})();</script>"""
CSS += SAVE_CSS
# Smooth (G2, curvature-continuous) corners: corner-shape:squircle sits next to each border-radius. A squircle with the
# same radius looks tighter than a circular arc, so browsers that draw squircles get a larger radius here to keep the
# corners looking the same size. Browsers without corner-shape keep the plain rounded corners above.
CSS += """@supports (corner-shape:squircle){.adbanner.promo.hot,.bday-card,.so-tile{border-radius:26px}.checks li::before{border-radius:4px}}
"""


def eased_scrim(rgb="1,18,28", top=0.0, bottom=0.85, angle="to bottom"):
    """A photo scrim that eases in (ease-in-out curve) instead of a straight two-stop fade, so there is no hard band
    where the darkening starts. Stops from the classic "scrim gradient" curve."""
    curve = ((0, 0), (8.1, .013), (15.5, .049), (22.5, .104), (29, .175), (35.3, .259), (41.2, .352), (47.1, .45),
             (52.9, .55), (58.8, .648), (64.7, .741), (71, .825), (77.5, .896), (84.5, .951), (91.9, .987), (100, 1))
    stops = ",".join(f"rgba({rgb},{top + (bottom - top) * a:.3f}) {p}%" for p, a in curve)
    return f"linear-gradient({angle},{stops})"


# Design polish (Bash, Dec 15 2026, from the "17 design polish tips" list). Each rule names the tip it serves.
CSS += f"""
/* 4 + 10: one hue for every neutral. Small grey text is a navy tint, dark enough to read (5:1 on the paper) */
:root{{--text-3:#52707f;--scrim:{eased_scrim()};--scrim-deep:{eased_scrim(bottom=.92)};
  --shadow-sm:0 4px 18px rgba(1,24,38,.4);--shadow-pop:0 14px 30px -12px rgba(1,36,56,.3)}}
.ov{{background:#0a2232}}.w-media{{background:radial-gradient(circle at 75% 25%,rgba(217,83,30,.55),transparent 55%),linear-gradient(135deg,#0a3d5c,#011a29)}}
.so-tile{{background:linear-gradient(160deg,var(--tertiary) 0%,#fee8d8 100%)}}
/* 16: shadows tinted with the navy, never plain black */
.navbar{{box-shadow:0 2px 0 rgba(1,36,56,.04)}}.navmenu{{box-shadow:var(--shadow-pop)}}.w-play span{{box-shadow:var(--shadow-sm)}}
.lc-nav{{background:rgba(1,24,38,.55)}}
/* 6: eased gradients over photos (no visible band where the dark starts) */
.ov-text{{background:var(--scrim)}}.watch .ov-text{{background:var(--scrim-deep)}}
/* 7: slashed zeros in code (addresses, keys), and long addresses wrap instead of pushing the page sideways */
code,kbd,pre,samp{{font-variant-numeric:slashed-zero;font-feature-settings:"zero" 1;overflow-wrap:anywhere}}
/* 9: highlights stick out: selected text and search matches in the brand orange */
::selection{{background:var(--secondary);color:#fff}}
.search-results mark,mark{{background:#fde0cc;color:var(--primary);font-weight:700;border-radius:3px;box-shadow:0 0 0 2px #fde0cc}}
/* 11: keep the focus ring. On navy areas it flips to a white ring so it still shows, and scroll rails keep theirs */
.topbar :focus-visible,footer :focus-visible,.nl-inline :focus-visible,.watch :focus-visible,.ov :focus-visible,.so-banner:focus-visible{{box-shadow:0 0 0 2px var(--primary),0 0 0 4px #fff}}
.bdays .rail:focus-visible{{box-shadow:var(--ring)}}
/* 12: nothing scrolls sideways on a phone */
body{{overflow-wrap:break-word}}input[type=file]{{max-width:100%;box-sizing:border-box}}.fld{{grid-template-columns:minmax(0,1fr)}}.box{{min-width:0}}.admin .box{{box-sizing:border-box}}
@media (max-width:600px){{.so-cats{{grid-template-columns:repeat(2,minmax(0,1fr))}}}}
/* 13: no thin, tiny text: nothing under 11px */
@media (max-width:700px){{.so-kinds,.so-sub{{font-size:11px;letter-spacing:.08em}}}}
@media (max-width:600px){{.navbar .navgroup a,.navbar .navdrop{{font-size:11px}}}}
.flabel,.ftag,.goal-k,.fund .tagline,.tick-tag,.w-share,.thumb .kicker,.story-facts dt,.give .fund .cause,.sl-shop,.sl-tag{{font-size:11px}}
@media (max-width:600px){{.flabel,.ftag{{font-size:11px}}}}
/* 1: fewer alignment lines: the Share button lines up with the headline instead of starting its own edge */
.w-share{{margin-left:0;margin-top:6px}}.watch .ov-meta{{display:grid;justify-items:start}}
/* 3: the Watch timer bar moves with transform, so it runs at full frame rate instead of stepping */
.w-bar{{width:100%;transform:scaleX(0);transform-origin:left}}.w-bar.run{{animation:wbar2 10s linear forwards}}
@keyframes wbar2{{to{{transform:scaleX(1)}}}}
/* 5: button labels stay on one line */
.btn,.navcta,.so-chip,.bday-gift{{white-space:nowrap}}
.readfull .btn{{white-space:normal;text-wrap:balance}}
.watch-main{{grid-template-columns:minmax(0,1fr)}}.fc-text{{min-width:0}}@media (max-width:480px){{.follow-card{{flex-wrap:wrap;padding:16px}}}}  /* "Read the full story at ..." names the source; it may wrap on a phone */
.box{{grid-template-columns:minmax(0,1fr)}}
/* 15: full-height panels use the small viewport height, so phone toolbars never cover them */
.about{{max-height:calc(100svh - 48px)}}.nlpop{{max-height:calc(100svh - 32px)}}
/* 17: hang the quote marks: an opening quote sits in the margin so the letters line up with the text below */
.wu-body .hq,.dek.body .hq,.ov .hed .hq,.tcard .hed .hq,.thumb .hed .hq,.card .hed .hq,.midcard .hed .hq,.watch-main h1.hed .hq,.legaltext .hq{{margin-left:-.42em}}
"""

HANG_RE = re.compile(r'(<(?:p|h[1-4]|blockquote|figcaption|q)\b[^>]*>(?:<a\b[^>]*>)?)(“|‘|&quot;|&#x27;)')


def hang_quotes(html):
    """Wrap an opening quote mark at the start of a paragraph or headline in <span class="hq"> so CSS can hang it in
    the margin. Scripts are left alone."""
    parts = re.split(r"(<script\b.*?</script>)", html, flags=re.S | re.I)
    return "".join(p if p[:7].lower() == "<script" else HANG_RE.sub(r'\1<span class="hq">\2</span>', p) for p in parts)
SAVE_JS = SAVE_JS.replace("mark();\nconst shelves=", "mark();\ndocument.addEventListener('click',ev=>{const b=ev.target.closest('[data-mytown]');if(!b)return;"
                          "try{localStorage.setItem('sm-town',b.dataset.mytown)}catch(_){}window.smSay&&smSay(b.dataset.mytown+' good news will come first on the front page.')});\nconst shelves=", 1)


def render_saved(cfg, stories):
    """saved.html: the reader's saved stories and home town, with an optional sign-in that keeps them on every device."""
    site = cfg["site_url"].rstrip("/")
    conf = json.dumps({"url": cfg["supabase_url"].rstrip("/"), "key": cfg["supabase_anon_key"]})
    towns = "".join(f'<option value="{e(t)}">{e(t)}</option>' for t, _ in TOWNS)
    buttons = social_buttons(cfg)
    signin = (f'<div class="box" id="sv-in" hidden><h2 class="hed">Keep them on every device</h2>'
              f'<p class="hint">Sign in and your saved stories and town follow you to your phone, tablet and computer. We only keep your list and your town.</p>'
              f'<div class="socialrow" data-oauth-box>{buttons}<p class="hint" data-oauth-msg role="status"></p></div></div>'
              f'<div class="box" id="sv-out" hidden><p class="hint">Signed in as <b id="sv-who"></b>. Your saved stories and town are kept on every device. '
              f'<button class="textbtn" type="button" id="sv-signout">Sign out</button></p></div>') if buttons and backend_on(cfg) else ""
    inner = f"""{page_title("Read it later", "Your saved stories", "Tap Save on any story to keep it here. Pick your town and its good news comes first on the front page.")}
<section class="wrap admin saved-page">
<div class="box" id="town"><h2 class="hed">Your town</h2><p class="hint">We'll put its good news at the top of the front page.</p>
<p><select id="sv-town" aria-label="Your town"><option value="">No town picked</option>{towns}</select></p></div>
{signin}
<p class="search-count" id="sv-count" role="status"></p><ul class="search-results" id="sv-list"></ul>
</section><style>{SEARCH_CSS}</style>"""
    script = (f'<script src="{SB_JS}"></script>' if signin else "") + f"""<script>(async()=>{{const S=window.smSaved;if(!S)return;
const $=i=>document.getElementById(i),list=$('sv-list'),count=$('sv-count'),pick=$('sv-town');
const esc=t=>String(t||'').replace(/[&<>"]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]));
const safe=u=>/^(https?:)?\\/\\//.test(u||'')||/^\\//.test(u||'')?u:'';
function draw(){{const a=S.get();count.textContent=a.length?a.length+' saved '+(a.length===1?'story':'stories'):'Nothing saved yet. Tap Save on any story and it shows up here.';
 list.innerHTML=a.map(x=>'<li'+(x.i?'':' class="noimg"')+'>'+(x.i?'<a href="'+esc(safe(x.u))+'" tabindex="-1" aria-hidden="true"><img src="'+esc(safe(x.i))+'" alt="" loading="lazy" referrerpolicy="no-referrer"></a>':'')
  +'<div>'+(x.k?'<span class="caps kicker">'+esc(x.k)+'</span>':'')+'<h2 class="hed"><a href="'+esc(safe(x.u))+'">'+esc(x.t)+'</a></h2>'
  +'<button class="textbtn" type="button" data-drop="'+esc(x.id)+'">Remove</button></div></li>').join('');S.mark()}}
pick.value=localStorage.getItem('sm-town')||'';
let sync=async()=>{{}};
pick.onchange=()=>{{try{{pick.value?localStorage.setItem('sm-town',pick.value):localStorage.removeItem('sm-town')}}catch(_){{}}
 window.smSay&&smSay(pick.value?pick.value+' good news will come first on the front page.':'Town cleared.');sync()}};
list.addEventListener('click',ev=>{{const b=ev.target.closest('[data-drop]');if(!b)return;S.put(S.get().filter(x=>x.id!==b.dataset.drop));draw();sync()}});
draw();
if(!window.supabase||!$('sv-in'))return;
const C={conf};const sb=supabase.createClient(C.url,C.key);
{OAUTH_JS}
let user=null;
sync=async()=>{{if(!user)return;const row={{user_id:user.id,town:localStorage.getItem('sm-town')||null,saved:S.get(),updated_at:new Date().toISOString()}};
 const {{error}}=await sb.from('reader_prefs').upsert(row);if(error)console.warn('sync',error.message)}};
async function show(){{const s=(await sb.auth.getSession()).data.session;user=s&&s.user;$('sv-in').hidden=!!user;$('sv-out').hidden=!user;
 if(!user)return;$('sv-who').textContent=user.email||'your account';
 const {{data}}=await sb.from('reader_prefs').select('town,saved').eq('user_id',user.id).maybeSingle();
 if(data){{const mine=S.get(),seen=new Set(mine.map(x=>x.id));const both=mine.concat((data.saved||[]).filter(x=>x&&x.id&&!seen.has(x.id)));
  both.sort((a,b)=>(b.at||0)-(a.at||0));S.put(both);
  if(!localStorage.getItem('sm-town')&&data.town){{localStorage.setItem('sm-town',data.town);pick.value=data.town}}draw()}}
 sync()}}
$('sv-signout').onclick=async()=>{{await sb.auth.signOut();show()}};
sb.auth.onAuthStateChange(()=>setTimeout(show,0));show()}})()</script>"""
    return shell(cfg, f"Saved stories · {cfg['site_name']}", "Your saved Sunny Mansfield stories and your home town.",
                 f"{site}/saved.html", inner, stories, extra=script, index=False)


def submit_band(cfg, site):
    return f"""<section class="wrap" id="submit"><div class="candy"><div class="candy-in submit">
<div><span class="script">Hey neighbor!</span><h2 class="retro sm">Got good news?</h2>
<p>Ribbon cuttings, 100th birthdays, block parties, garage sales and kids doing great things. Neighbors, students, shops and mentors all post here.</p></div>
<div class="share" id="subscribe"><a class="btn solid" href="{e(site)}/submit.html">Submit good news</a><a class="btn" href="{e(site)}/birthdays.html#form">Birthday shout-out</a><a class="btn" href="{e(site)}/feed.xml" target="_blank" rel="noopener">Subscribe by RSS</a></div>
</div></div></section>"""


def report_link(cfg, s=None):
    """A mailto that names the post, so a takedown request reaches an editor with what they need."""
    subject = f"Report or remove: {s['title']}" if s else "Report or remove a post"
    body = f"Post: {s['link']}\n\nWhat should we fix or take down, and why?\n" if s else "Link to the post:\n\nWhat should we fix or take down, and why?\n"
    return f"mailto:{cfg['submit_email']}?subject={urllib.parse.quote(subject[:150])}&body={urllib.parse.quote(body)}"


SOCIAL = [("Facebook", "facebook_page"), ("Instagram", "instagram"), ("Threads", "threads"), ("Bluesky", "bluesky"), ("X", "x")]


def social_links(cfg):
    """(name, address) for each social account in config.json; blank ones are skipped."""
    return [(n, cfg[k]) for n, k in SOCIAL if cfg.get(k)]


def follow_links(cfg):
    """A "Follow us" line in the footer for the social pages config.json lists; nothing when none are set."""
    links = social_links(cfg)
    if not links:
        return ""
    return ('<nav class="legal follow">Follow us on ' +
            "".join(f'<a href="{e(u)}" rel="me noopener" target="_blank">{e(n)}</a>' for n, u in links) + "</nav>\n")


VERIFIED_ICON = ('<svg class="vbadge" viewBox="0 0 24 24" role="img" aria-label="Verified"><path fill="#1877F2" d="M12 1.5l2.6 1.9 3.2-.2 1 3.1 2.7 1.8-1 3.1 1 3.1-2.7 1.8-1 3.1-3.2-.2L12 22.5l-2.6-1.9-3.2.2-1-3.1-2.7-1.8 1-3.1-1-3.1 2.7-1.8 1-3.1 3.2.2z"/>'
                 '<path fill="#fff" d="M10.6 15.6l-3.2-3.2 1.4-1.4 1.8 1.8 4.6-4.6 1.4 1.4z"/></svg>')


def follow_card(cfg):
    """A "Follow Sunny Mansfield on Facebook" card under each story. Most people who see our Facebook posts don't
    follow the Page yet (94% of views in Nov 2026), and many of them tap through to a story page, so this is where
    a follow is easiest to ask for. The blue badge shows only while config.json says facebook_verified (it comes with
    the Meta One subscription; set it to false if that's canceled). Nothing when no Facebook Page is set."""
    fb = cfg.get("facebook_page")
    if not fb:
        return ""
    badge = VERIFIED_ICON if cfg.get("facebook_verified") else ""
    ig = (f'<a class="textbtn" href="{e(cfg["instagram"])}" target="_blank" rel="me noopener">Instagram too</a>'
          if cfg.get("instagram") else "")
    return (f'<aside class="follow-card" aria-label="Follow us on Facebook"><img class="fc-logo" src="/brand/icon-192.png" alt="" width="56" height="56" loading="lazy">'
            f'<div class="fc-text"><p class="fc-name">{e(cfg["site_name"])}{badge}</p>'
            f'<p class="fc-dek">Good news from Mansfield in your feed every day. Follow the Page so you never miss it.</p>'
            f'<div class="share"><a class="btn fb" href="{e(fb)}" target="_blank" rel="me noopener" data-follow-fb>{FB_ICON}Follow on Facebook</a>{ig}</div></div></aside>')


def newsletter_link(cfg):
    page = (cfg.get("newsletter") or {}).get("page")
    return f'<a href="{e(page)}" target="_blank" rel="noopener" data-nl>Email newsletter</a>' if page else ""


def join_in(cfg):
    """The footer's "Join in" column: every way to take part, in one place (our take on a newspaper's
    "Services & Membership" list, minus paywalls and accounts)."""
    site = cfg["site_url"].rstrip("/")
    items = [("start.html", "Start here"), ("submit.html", "Share good news"), ("submit.html#flyer", "Post an event"),
             ("submit.html#job", "Post a job"), ("submit.html#free", "Give away free stuff"), ("shoutouts.html", "Shout-Outs"),
             ("partners.html", "Become a Sunny Partner"), ("rules.html", "Join the team"), ("write.html", "Student writers"),
             ("design.html", "Design for your business")]
    if ads_open(cfg):
        items.append(("advertise.html", "Advertise"))
    links = "".join(f'<a href="{e(site)}/{h}">{e(t)}</a>' for h, t in items)
    return (f'<nav class="legal joinin" aria-label="Join in"><span class="script">Join in!</span>{links}{newsletter_link(cfg)}</nav>')


def footer(cfg):
    site = cfg["site_url"].rstrip("/")
    return f"""<footer>{skyline().replace('class="skyline"', 'class="sky"')}<div class="wrap">
<span class="logo">{logo("logo-retro-reverse.svg")}</span>
<p>We share headlines, short summaries and source photos, and every story links to the original reporting.
Please read and support Richland Source, the Mansfield News Journal and our other local outlets.</p>
<span class="caps">Updated {datetime.now(timezone.utc).strftime('%b %-d, %Y')}</span></div>
{sponsor_strip(cfg)}
<div class="wrap credit"><span class="script">Made in Mansfield</span> <span>by <a href="{e(site)}/design.html">Ofgeneration LLC</a></span>
{follow_links(cfg)}{push.footer_button(cfg)}<nav class="legal towns">Good news in {" ".join(f'<a href="{e(town_url(cfg, t))}">{e(t)}</a>' for t, _ in TOWNS)}</nav>
{join_in(cfg)}
<nav class="legal"><a href="{e(site)}/about.html">About</a><a href="{e(site)}/contact.html">Contact</a><a href="{e(site)}/privacy.html">Privacy</a><a href="{e(site)}/terms.html">Terms</a><a href="{e(site)}/rules.html#rules">Sunny rules</a><a href="{e(site)}/link.html">Link to us</a><a href="{e(report_link(cfg))}">Report or remove a post</a></nav>
<small>&copy; {datetime.now(timezone.utc).year} Ofgeneration LLC. All rights reserved. {e(cfg['site_name'])} is a publication of Ofgeneration LLC.
Stories from other outlets belong to their publishers.</small>
<small class="addr">{e(mailing_address(cfg, " · "))}</small></div></footer>{push.page_bits(cfg)}"""


SCRIPT = ("""<script>
(()=>{const PAGE=9;const tabs=[...document.querySelectorAll('.sections .tab')];
const cards=[...document.querySelectorAll('.grid .card')];const empty=document.querySelector('.grid .empty');
const more=document.getElementById('more');const label=document.querySelector('#latest .label');
let current='all',limit=PAGE;
function store(k,v){try{if(v===undefined)return localStorage.getItem(k);localStorage.setItem(k,v)}catch(_){return null}}
const shelves=document.getElementById('shelves');const latest=document.getElementById('latest');
function render(){let n=0,shown=0;if(shelves&&latest){const all=current==='all';shelves.hidden=!all;latest.hidden=all}
 cards.forEach(c=>{const match=current==='all'?!c.dataset.front:c.dataset.sec===current;n+=match;
  const on=match&&shown<limit;shown+=on;c.hidden=!on});
 if(empty)empty.hidden=n>0;if(more){more.hidden=shown>=n;more.textContent=`Show ${Math.min(PAGE,n-shown)} more stories`}}
function show(sec,scroll){sec=(sec||'').toLowerCase();const t=tabs.find(x=>x.dataset.sec===sec)||tabs[0];if(!t)return;
 current=t.dataset.sec;limit=PAGE;tabs.forEach(x=>x.setAttribute('aria-pressed',x===t));
 if(label)label.firstChild.textContent=current==='all'?'More good news':t.firstChild.textContent.trim();render();
 if(scroll)document.getElementById('latest').scrollIntoView({behavior:'smooth',block:'start'})}
tabs.forEach(t=>t.addEventListener('click',()=>{show(t.dataset.sec,true);history.replaceState(null,'','#'+t.dataset.sec)}));
if(more)more.addEventListener('click',()=>{limit+=PAGE;render()});
document.querySelectorAll('[data-show]').forEach(b=>b.addEventListener('click',()=>{show(b.dataset.show,true);history.replaceState(null,'','#'+b.dataset.show)}));
document.querySelectorAll('.railbox').forEach(box=>{const r=box.querySelector('.rail');const bs=box.querySelectorAll('.arrow');
 const upd=()=>{bs[0].disabled=r.scrollLeft<4;bs[1].disabled=r.scrollLeft+r.clientWidth>=r.scrollWidth-4};
 bs.forEach(b=>b.addEventListener('click',()=>r.scrollBy({left:+b.dataset.dir*r.clientWidth*.9,behavior:'smooth'})));
 r.addEventListener('scroll',upd,{passive:true});addEventListener('resize',upd);upd();
 // Gentle auto-scroll: one card every few seconds while the shelf is on screen, paused while someone is using it.
 if(matchMedia('(prefers-reduced-motion: reduce)').matches||r.scrollWidth<=r.clientWidth+4)return;
 let hold=false,seen=false,rest=0;const stop=()=>{rest=Date.now()+12000};
 ['pointerenter','focusin','touchstart','wheel'].forEach(ev=>box.addEventListener(ev,()=>{hold=true;stop()},{passive:true}));
 ['pointerleave','focusout'].forEach(ev=>box.addEventListener(ev,()=>{hold=false},{passive:true}));bs.forEach(b=>b.addEventListener('click',stop));
 new IntersectionObserver(es=>{seen=es[0].isIntersecting},{threshold:.4}).observe(r);
 setInterval(()=>{if(hold||!seen||Date.now()<rest||document.hidden)return;const c=r.firstElementChild;if(!c)return;
  const step=c.getBoundingClientRect().width+parseFloat(getComputedStyle(r).columnGap||0);
  r.scrollTo({left:r.scrollLeft+r.clientWidth>=r.scrollWidth-4?0:r.scrollLeft+step,behavior:'smooth'})},4500)});
const h=decodeURIComponent(location.hash.slice(1));show(tabs.some(x=>x.dataset.sec===h)?h:'all',false);
const ng=document.querySelector('.navbar .navgroup');
if(ng){const fade=()=>{ng.classList.toggle('fade-l',ng.scrollLeft>4);ng.classList.toggle('fade-r',ng.scrollLeft+ng.clientWidth<ng.scrollWidth-4)};
 const cur=ng.querySelector('.on');if(cur&&ng.scrollWidth>ng.clientWidth)ng.scrollLeft=cur.offsetLeft-(ng.clientWidth-cur.offsetWidth)/2;
 fade();ng.addEventListener('scroll',fade,{passive:true});addEventListener('resize',fade)}
const about=document.getElementById('about');
if(about){const seen=store('aboutSeen');if(!seen&&!/admin\.html/.test(location.pathname))setTimeout(()=>about.hidden=false,4000);
 document.addEventListener('click',ev=>{if(ev.target.closest('[data-about]')){about.hidden=false;about.querySelector('.btn').focus()}
  if(ev.target.closest('[data-about-close]')){about.hidden=true;store('aboutSeen','1')}});
 document.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&!about.hidden){about.hidden=true;store('aboutSeen','1')}})}
const nlpop=document.getElementById('nlpop');
if(nlpop&&nlpop.showModal){const box=nlpop.querySelector('.nl-form');const DAY=864e5;
 const load=()=>{if(!box||box.dataset.on)return;box.dataset.on=1;const sc=document.createElement('script');sc.async=true;
  sc.src='https://subscribe-forms.beehiiv.com/v3/loader.js';sc.dataset.beehiivForm=box.dataset.form;box.appendChild(sc)};
 const open=()=>{if(nlpop.open)return;load();nlpop.showModal();document.getElementById('nl-h').focus()};
 const snooze=days=>store('nlSnooze',String(Date.now()+days*DAY));
 if(/[?&]subscribed=1/.test(location.search)){snooze(3650);const thx=document.getElementById('nlthanks');
  if(thx){setTimeout(()=>{if(!document.querySelector('dialog[open]')){thx.showModal();document.getElementById('nlt-h').focus()}},400);
   thx.addEventListener('click',async ev=>{if(ev.target.closest('[data-nlt-close]')||ev.target===thx){thx.close();return}
    if(ev.target.closest('[data-nlt-fb]')&&window.gtag)gtag('event','share',{method:'facebook',content_type:'newsletter'});
    const b=ev.target.closest('[data-nlt-send]');if(!b)return;const url=b.dataset.url,msg='A free weekly email with Mansfield\'s good news: ';
    if(window.gtag)gtag('event','share',{method:'text',content_type:'newsletter'});
    if(navigator.share){try{await navigator.share({text:msg,url})}catch(_){}return}
    try{await navigator.clipboard.writeText(msg+url);say('Link copied. Paste it in a text to a friend.')}catch(_){location.href='sms:?&body='+encodeURIComponent(msg+url)}})}
  else setTimeout(()=>say("You're subscribed! Watch your inbox for good news."),300);
  // Count the signup once per browser: Google Ads conversion plus an Analytics sign_up event.
  if(window.gtag&&!store('nlCounted')){store('nlCounted','1');gtag('event','sign_up',{method:'newsletter'});
   if(window.SM_SIGNUP)gtag('event','conversion',{send_to:window.SM_SIGNUP})}}
 document.addEventListener('click',ev=>{const t=ev.target.closest('[data-nl]');if(t){ev.preventDefault();open();return}
  if(ev.target.closest('[data-nl-close]')||ev.target===nlpop){nlpop.close();snooze(14)}});
 nlpop.addEventListener('cancel',()=>snooze(14));
 // Typing in beehiiv's form moves focus into its frame: count that as signed up (or trying), and don't ask again for a while.
 addEventListener('blur',()=>{if(nlpop.open&&document.activeElement&&document.activeElement.tagName==='IFRAME')snooze(60)});
 // Ask once on its own, after 20 seconds or halfway down the page. New visitors see the About pop-out first,
 // so for them the clock starts when they close it (15 seconds later, or halfway down the page).
 const due=!(+store('nlSnooze')>Date.now())&&!/admin\.html/.test(location.pathname);
 if(due){let done=false,t0=store('aboutSeen')?Date.now()-5000:0;
  const go=()=>{if(done||!t0||document.querySelector('dialog[open]')||(about&&!about.hidden))return;done=true;open()};
  const met=()=>{if(t0)return;t0=Date.now();setTimeout(go,15000)};
  document.addEventListener('click',ev=>{if(ev.target.closest('[data-about-close]'))met()});
  document.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&about&&!about.hidden)met()},true);
  if(t0)setTimeout(go,20000);
  document.addEventListener('mouseout',ev=>{if(!ev.relatedTarget&&ev.clientY<=0&&!done&&!document.querySelector('dialog[open]')&&!(about&&!about.hidden)){done=true;open()}});
  addEventListener('scroll',()=>{if(t0&&Date.now()-t0>2000&&scrollY>(document.documentElement.scrollHeight-innerHeight)*.5)go()},{passive:true})}}
const toast=document.getElementById('toast');let timer;
function say(msg){if(!toast)return;toast.textContent=msg;toast.hidden=false;clearTimeout(timer);timer=setTimeout(()=>toast.hidden=true,3600)}window.smSay=say;
function shared(){const now=new Date();const week=now.getFullYear()+'-'+Math.floor((now-new Date(now.getFullYear(),0,1))/6048e5);
 let d={};try{d=JSON.parse(store('shares')||'{}')}catch(_){}if(d.week!==week)d={week,n:0};d.n++;store('shares',JSON.stringify(d));
 return d.n<3?`Thanks for spreading good news! ${d.n} of 3 shares this week.`:d.n===3?'Three shares this week. You are an official Sunny Spreader!':`Shared ${d.n} stories this week. Mansfield thanks you!`}
document.addEventListener('click',ev=>{
 if(ev.target.closest('.btn.fb')){say(shared());return}
 const b=ev.target.closest('[data-copy]');if(!b)return;
 const label=b.textContent;const done=t=>{b.textContent=t;setTimeout(()=>b.textContent=label,1800)};
 if(navigator.clipboard){navigator.clipboard.writeText(b.dataset.copy).then(()=>{done('Copied');say(b.dataset.said||'Link copied. Paste it into a post, a text or a group chat.')},()=>done('Copy failed'))}});
})();
</script>""")
SCRIPT += SAVE_JS  # Save buttons, the saved count on the bookmark and the home-town shelf (saved.html)


ARROWS = ('<div class="rail-nav"><button class="arrow" type="button" data-dir="-1" aria-label="Back">'
          '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg></button>'
          '<button class="arrow" type="button" data-dir="1" aria-label="Next">'
          '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg></button></div>')


FIRST_POST = {  # what an empty spot asks for: label, where the form is, button, examples
    "good": ("Good News", "submit.html", "Share good news", "A birthday, a big win, a neighbor who went above and beyond."),
    "sports": ("Sports", "submit.html#athlete", "Spotlight an athlete", "A signing day, a personal best, a team that never quit."),
    "hoods": ("Neighborhoods", "submit.html", "Share your street", "A block party, a cleanup, a street that came together."),
    "biz": ("Local Business", "submit.html#spotlight", "Spotlight a business", "A grand opening, an anniversary, a new hire you're proud of."),
    "sales": ("Garage Sales", "submit.html", "Post your sale", "Garage, yard, porch and rummage sales around Richland County."),
    "seniors": ("Seniors", "submit.html", "Share a story", "A 100th birthday, a retiree who still volunteers, a veteran's story."),
    "free": ("Free Stuff", "submit.html#free", "Give something away", "A dresser you don't need, outgrown kids' clothes, extra garden tomatoes. Free only."),
    "homes": ("Homes", "submit.html#home", "List a home free", "A house or apartment for rent or sale in Richland County. Price up front, replies stay private."),
    "jobs": ("Now hiring", "submit.html#job", "Post a job free", "Hiring at your shop, church, school or nonprofit? Neighbors are looking."),
    "funds": ("Fundraisers", "submit.html#fundraiser", "Share a fundraiser", "Medical bills, team trips, fire recovery and special causes."),
    "events": ("Local events", "submit.html#flyer", "Post your flyer", "Concerts, fish fries, festivals, games and church suppers."),
    "birthday": ("Birthdays", "birthdays.html#form", "Send a shout-out", "Know someone celebrating? We'll wish them a happy birthday here and on Facebook, free."),
    "shoutout": ("Shout-Outs", "shoutouts.html#form", "Send a shout-out", "An anniversary, a big win, a thank-you, a new baby or someone you miss."),
    "students": ("Student Voices", "submit.html#student", "Write for Student Voices", "A CTE program spotlight, a yearbook throwback, a game from an athlete's eyes."),
    "pets": ("Adopt-a-Paw", "submit.html", "Send your adoption story", "Adopted a dog from the Richland County shelter? Send us your adoption story and a photo."),
    "watch": ("Watch Mansfield", "submit.html", "Send us your video", "A podcast, a local show, a highlight reel. Mansfield made, Mansfield watched."),
    "sysk": ("Someone You Should Know", "submit.html#nominate", "Nominate someone", "A coach, a teacher, a volunteer, a mentor: a neighbor Mansfield should know."),
}


def first_post(cfg, key, block=False):
    """An empty spot: the Sunny Mansfield logo and a 'Be the first to post!' button to the right form."""
    site = cfg["site_url"].rstrip("/")
    what, href, cta, examples = FIRST_POST[key]
    inner = (f'<span class="first-logo"><img src="/brand/logo-retro.svg" alt="Sunny Mansfield" width="220" height="80" loading="lazy"></span>'
             f'<span class="caps kicker">{e(what)}</span><span class="hed">Be the first to post!</span>'
             f'<span class="dek">{e(examples)}</span><span class="btn solid sm">{e(cta)}</span>')
    if block:
        return f'<div class="first-wrap"><a class="first" href="{e(site)}/{href}">{inner}</a></div>'
    return f'<a class="slide first" href="{e(site)}/{href}">{inner}</a>'


def rail(title, items, more="", rid="", kind=""):
    """A swipeable row of cards with arrow buttons, like a magazine shelf."""
    head = f'<div class="rail-head"><h2 class="label">{title}</h2>{more}{ARROWS}</div>'
    ident = f' id="{rid}"' if rid else ""
    return (f'<section class="wrap railbox {kind}"{ident}>{head}'
            f'<div class="rail" tabindex="0">{items}</div></section>')


def event_url(f):
    return f"/e/{f['id']}.html"  # site-relative, so rebase() and sub-folder sites keep working


def flyer_card(f):
    """A flyer on a shelf: the picture, date and town, title and a three-line teaser. It all opens the event's page."""
    when = f["day"].strftime("%a, %b %-d") if f.get("day") else "Coming up"
    img = (f'<img src="{e(img_src(f["image"]))}" alt="Flyer: {e(f["title"])}" loading="lazy" decoding="async" referrerpolicy="no-referrer">'
           if f.get("image") else f'<span class="art"><svg viewBox="0 0 100 100" aria-hidden="true">{ART["good"]}</svg></span>')
    dek = f'<p class="dek">{e(" ".join(f["summary"].split()))}</p>' if f.get("summary") else ""
    page = event_url(f)
    return (f'<article class="slide flyer"><a class="flyer-img" href="{e(page)}" tabindex="-1" aria-hidden="true">{img}</a>'
            f'<span class="caps kicker">{e(when)}{" · " + e(f["town"]) if f.get("town") else ""}</span>'
            f'<h3 class="hed"><a href="{e(page)}">{e(f["title"])}</a></h3>{dek}'
            f'<a class="caps more-link" href="{e(page)}">Event details <span aria-hidden="true">&rsaquo;</span></a></article>')


def listing_card(x, cfg):
    img = (f'<img src="{e(img_src(x["image"]))}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">' if x.get("image")
           else f'<span class="art"><svg viewBox="0 0 100 100" aria-hidden="true">{ART["sales"]}</svg></span>')
    given = bool(x.get("given"))
    price = '<span class="price">Given away</span>' if given else '<span class="price">Free</span>'
    how = '<span class="muted">Found a new home</span>' if given else reply_button(cfg, x, "Message the giver")
    cat = x.get("cat") or "other"
    search = e(f'{x["title"]} {x["summary"]} {x.get("town") or ""}'.lower())
    url = free_url(cfg, x)
    photos = f' <span class="caps kicker">{len(x["gallery"])} photos</span>' if x.get("gallery") else ""
    grey = ' style="opacity:.55;filter:grayscale(1)"' if given else ""
    return (f'<article class="slide listing{" given" if given else ""}" id="l-{x["id"]}" data-cat="{cat}" data-q="{search}"{grey}><a class="photo" href="{e(url)}" tabindex="-1" aria-hidden="true">{img}{price}</a>'
            f'<span class="caps kicker">{e(MARKET_CAT_NAMES.get(cat, ""))} · {e(x.get("town") or "Richland County")} · {ago(x["date"])}</span>{photos}'
            f'<h3 class="hed"><a href="{e(url)}">{e(x["title"])}</a></h3>' + (f'<p class="hint">Posted by {e(x["by"])}</p>' if x.get("by") else "") + f'<p class="dek">{e(clip(" ".join(tidy_paragraph(x["summary"], 10**6)), 220))}</p>'
            f'<div class="share">{how}<a class="btn sm" href="{e(url)}">Details</a></div></article>')


def clip(t, n):
    t = " ".join((t or "").split())
    return t if len(t) <= n else t[:n - 10].rsplit(" ", 1)[0] + "…"


def render_given(cfg, stories):
    """given.html: where the poster's "mark it given away" email link lands. It checks the link and greys the post out."""
    site = cfg["site_url"].rstrip("/")
    conf = json.dumps({"url": cfg["supabase_url"], "key": cfg["supabase_anon_key"]})
    inner = f"""<section class="wrap pagehead"><span class="script">Free Stuff</span><h1 class="retro sm">Given away</h1>
<p class="intro" id="g-msg">Checking your link…</p><p><a class="btn" href="{e(site)}/free.html">See all free stuff</a></p></section>"""
    script = f"""<script src="{SB_JS}"></script><script>(async()=>{{const C={conf};const m=document.getElementById('g-msg');
const q=new URLSearchParams(location.search),id=q.get('id'),t=q.get('t');if(!id||!t){{m.textContent='This link is missing something. Open it straight from the email.';return}}
try{{const sb=supabase.createClient(C.url,C.key);const {{data,error}}=await sb.functions.invoke('given',{{body:{{action:'mark',id,t}}}});
 if(error){{let x='';try{{x=(await error.context.json()).error}}catch(_){{}}throw new Error(x||error.message)}}
 m.textContent='Done! Your post now shows as given away. It comes off the site in a few days. Thanks for passing it on.'}}
catch(err){{m.textContent='We could not mark it: '+(err.message||err)}}}})()</script>"""
    return shell(cfg, f"Given away · {cfg['site_name']}", "Mark a Free Stuff post as given away.", f"{site}/given.html",
                 inner, stories, extra=script, index=False)


def render_connect(cfg, stories):
    """connect.html: the sign-in and "allow" page Supabase sends people to when they add the Sunny Mansfield connector
    in Muse (Meta's assistant) or another AI app. Supabase Auth's OAuth server passes ?authorization_id=...; we sign the
    person in with their Sunny Mansfield password, show which app is asking, and approve or deny. See BACKEND.md, step 11."""
    site = cfg["site_url"].rstrip("/")
    conf = json.dumps({"url": cfg["supabase_url"].rstrip("/"), "key": cfg["supabase_anon_key"]})
    muse = cfg["supabase_url"].rstrip("/") + "/functions/v1/muse"
    inner = f"""{page_title("Contributors", "Connect an app", "Let an AI assistant like Muse post stories to Sunny Mansfield for you.")}
<section class="wrap admin">
<div class="box" id="c-login" hidden><span class="caps kicker">Step 1</span><h2 class="hed">Sign in to Sunny Mansfield</h2>
{f'<div class="socialrow" data-oauth-box>{social_buttons(cfg)}<p class="hint" data-oauth-msg role="status"></p></div><p class="hint">Or use the email and password Sunny Mansfield set up for you.</p>' if social_on(cfg) else '<p class="hint">Use the email and password Sunny Mansfield set up for you.</p>'}
<form class="logform" id="c-form"><input type="email" id="c-email" placeholder="you@example.com" aria-label="Your email" autocomplete="username" required>
<input type="password" id="c-pass" placeholder="password" aria-label="Password" autocomplete="current-password" required>
<button class="btn solid" type="submit" id="c-btn">Sign in</button></form></div>
<div class="box" id="c-ask" hidden><span class="caps kicker">Step 2</span><h2 class="hed"><span id="c-app">An app</span> wants to post for you</h2>
<p class="hint">Signed in as <b id="c-who"></b>. If you allow it, it can post stories to Sunny Mansfield under your name, list your stories and take
them down. It can't see anyone else's posts or change your password. You can disconnect it any time in the app.</p>
<p><button class="btn solid" type="button" id="c-yes">Allow</button> <button class="btn" type="button" id="c-no">Don't allow</button>
<button class="textbtn" type="button" id="c-out">Not you? Sign out</button></p></div>
<p class="formmsg" id="c-msg">Loading…</p>
<div class="box" id="c-about"><span class="caps kicker">For Muse and other AI apps</span><h2 class="hed">The official Sunny Mansfield connector</h2>
<p class="hint">Sunny Mansfield runs its own connector so contributors can post stories by asking an AI assistant like Muse. Its address is
<b><code>{e(muse)}</code></b>. That address is Sunny Mansfield's own backend (Supabase), and this page is where you sign in to it.</p>
<p class="hint">To add it in Muse, send this in a chat in your own words: "Add a custom connector called Sunny Mansfield, URL {e(muse)}, OAuth sign-in."
Muse then opens this page so you can sign in and tap Allow.</p></div>
<p class="hint">Only people Sunny Mansfield has set up can connect. Want to post stories? <a href="{e(site)}/contact.html">Get in touch</a>.</p>
</section>"""
    script = f"""<script src="{SB_JS}"></script><script>(async()=>{{const C={conf};const sb=supabase.createClient(C.url,C.key);
const $=i=>document.getElementById(i),msg=$('c-msg'),id=new URLSearchParams(location.search).get('authorization_id');
if(!id||!/^[\w-]{{8,100}}$/.test(id)){{msg.textContent='';return}}
async function call(method,body){{const s=(await sb.auth.getSession()).data.session;const r=await fetch(C.url+'/auth/v1/oauth/authorizations/'+encodeURIComponent(id)+(body?'/consent':''),
 {{method,headers:{{apikey:C.key,Authorization:'Bearer '+s.access_token,'Content-Type':'application/json'}},body:body?JSON.stringify(body):undefined}});
 const j=await r.json().catch(()=>({{}}));if(!r.ok)throw new Error(j.msg||j.message||j.error_description||('error '+r.status));return j}}
async function show(){{const s=(await sb.auth.getSession()).data.session;$('c-login').hidden=!!s;$('c-ask').hidden=true;
 if(!s){{msg.textContent='';return}}msg.textContent='Checking the request…';
 try{{const d=await call('GET');if(d.redirect_url&&!d.client){{location.assign(d.redirect_url);return}}
  $('c-app').textContent=(d.client&&(d.client.name||d.client.client_name))||'An app';$('c-who').textContent=s.user.email;$('c-ask').hidden=false;msg.textContent=''}}
 catch(err){{msg.textContent='This request has expired or was already used. Go back to the app and connect again. ('+err.message+')'}}}}
async function decide(action){{$('c-yes').disabled=$('c-no').disabled=true;msg.textContent=action==='approve'?'Connecting…':'Cancelling…';
 try{{const d=await call('POST',{{action}});if(d.redirect_url){{location.assign(d.redirect_url);return}}msg.textContent='Done. You can go back to the app.'}}
 catch(err){{msg.textContent='Something went wrong: '+err.message;$('c-yes').disabled=$('c-no').disabled=false}}}}
$('c-form').addEventListener('submit',async ev=>{{ev.preventDefault();$('c-btn').disabled=true;
 const {{error}}=await sb.auth.signInWithPassword({{email:$('c-email').value.trim(),password:$('c-pass').value}});$('c-btn').disabled=false;
 if(error){{msg.textContent='Could not sign in: '+error.message;return}}show()}});
{OAUTH_JS}
$('c-yes').onclick=()=>decide('approve');$('c-no').onclick=()=>decide('deny');$('c-out').onclick=async()=>{{await sb.auth.signOut();show()}};
show()}})()</script>"""
    return shell(cfg, f"Connect an app · {cfg['site_name']}", "Let an AI assistant post stories to Sunny Mansfield for you.",
                 f"{site}/connect.html", inner, stories, extra=script, index=False)


def free_url(cfg, x):
    return f'{cfg["site_url"].rstrip("/")}/free/{x["id"]}.html'


def render_free_page(cfg, x, stories):
    """Its own page for a Free Stuff post: every photo, the whole note, a private reply button and share links."""
    site = cfg["site_url"].rstrip("/")
    url = free_url(cfg, x)
    cat = MARKET_CAT_NAMES.get(x.get("cat") or "other", "")
    facts = "".join(f"<dt>{k}</dt><dd>{e(v)}</dd>" for k, v in (("Price", "Free"), ("Posted by", x.get("by")), ("Category", cat),
                    ("Where", x.get("town") or "Richland County"), ("Posted", x["date"].strftime("%B %-d, %Y"))) if v)
    photo_html = (f'<span class="photo"><img src="{e(img_src(x["image"]))}" alt="{e(x["title"])}" referrerpolicy="no-referrer"></span>'
                  if x.get("image") else "")
    body = "".join(f"<p>{e(p)}</p>" for p in paragraphs(x.get("body") or x["summary"]))
    gallery = ""
    if x.get("gallery"):
        pics = [p if p.startswith("https://") else "/" + p for p in x["gallery"]]
        tiles = "".join(f'<a class="gal-tile" href="{e(p)}" data-gal="{i}" aria-label="Photo {i + 1} of {len(pics)}">'
                        f'<img src="{e(p)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer"></a>' for i, p in enumerate(pics))
        gallery = (f'<section class="wrap gallery" aria-labelledby="gal-h"><h2 class="label" id="gal-h">Photos ({len(pics)})</h2>'
                   f'<div class="gal-grid{" gal-acc" if 3 <= len(pics) <= 7 else ""}">{tiles}</div></section>{GALLERY_VIEWER}')
    given = bool(x.get("given"))
    banner = ('<section class="wrap"><p class="note"><b>Given away.</b> This found a new home. Thanks for passing it on!</p></section>' if given else "")
    how = '<span class="muted">Found a new home</span>' if given else reply_button(cfg, x, "Message the giver")
    mine = ("" if given or not x.get("pid") or not backend_on(cfg) else
            f'<p class="hint">Is this yours and it\'s gone? <button class="textbtn" type="button" id="given-btn" data-id="{e(x["pid"])}">Mark as given away</button>'
            f' <span id="given-msg" role="status" aria-live="polite"></span></p>')
    inner = f"""{banner}<section class="wrap pagehead"><span class="script">{"Given away" if given else "Free to a good home"}</span><h1 class="retro sm">{e(x["title"])}</h1>
<p class="intro">{"Posted by " + e(x["by"]) + " · " if x.get("by") else ""}{e(cat)} · {e(x.get("town") or "Richland County")} · {ago(x["date"])}</p></section>
<style>.freebody{{max-width:680px}}.freebody p{{font-size:17px;line-height:1.7;margin:0 0 16px}}
.freebody .photo{{display:block;margin:0 0 20px}}.freebody .photo img{{width:100%;max-height:460px;object-fit:cover;border:3px solid #012438;display:block}}</style>
<section class="wrap jobpage"><div class="freebody">{photo_html}{body}</div>
<aside class="box"><dl class="facts">{facts}</dl><div class="share">{how}
<a class="btn fb sm" href="{e(fb_share(url))}" target="_blank" rel="noopener">{FB_ICON}Share</a>
<button class="textbtn" type="button" data-copy="{e(url)}">Copy link</button></div>
<p class="hint">{e(REPLY_NOTE)}</p>{mine}</aside></section>{gallery}
<section class="wrap latest"><p class="note"><a class="link" href="{e(site)}/free.html">All free stuff</a> · <a class="link" href="{e(site)}/submit.html#free">Give something away</a> ·
<a class="link" href="{e(report_link(cfg, {"title": x["title"], "link": url}))}">Report this post</a></p></section>"""
    data = [breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Free Stuff", f"{site}/free.html"), (x["title"], url)])]
    return shell(cfg, f"Free: {x['title']}, {x.get('town') or 'Richland County'} OH · {cfg['site_name']}",
                 f"Free in {x.get('town') or 'Richland County'}, Ohio: {clip(x['summary'], 140)}", url, inner, stories,
                 image=img_src(x["image"]) if (x.get("image") or "").startswith("https://") else None, data=data, extra=reply_box(cfg) + (GIVEN_JS if mine else ""))


# "Mark as given away" on a Free Stuff page: emails the poster a one-tap link (the "given" Supabase function).
# reply_box has already loaded supabase-js and the site's public key.
GIVEN_JS = """<script>(()=>{const b=document.getElementById('given-btn');if(!b||!window.supabase)return;const m=document.getElementById('given-msg');
b.onclick=async()=>{b.disabled=true;m.textContent='Sending…';
 try{const sb=supabase.createClient(SBCONF.url,SBCONF.key);const {error}=await sb.functions.invoke('given',{body:{action:'send',id:b.dataset.id}});
  if(error){let t='';try{t=(await error.context.json()).error}catch(_){}throw new Error(t||error.message)}
  m.textContent='We emailed the poster a link. Once they tap it, this post shows as given away.'}
 catch(e){m.textContent='Could not send: '+(e.message||e);b.disabled=false}}})()</script>"""


def reply_button(cfg, x, label):
    """Opens the private reply box. The poster's email never reaches the page; the reply function looks it up."""
    if not x.get("pid") or not backend_on(cfg):
        return f'<span class="muted">Replies open soon</span>'
    return (f'<button class="btn solid sm" type="button" data-reply="{e(x["pid"])}" data-title="{e(x["title"])}">'
            f'{label}</button>')


def job_url(cfg, j):
    return f'{cfg["site_url"].rstrip("/")}/jobs/{j["id"]}.html'


def job_card(cfg, j, slide=False):
    facts = " · ".join(e(v) for v in (j.get("type"), j.get("town") or "Richland County", ago(j["date"])) if v)
    pay = f'<span class="pay">{e(j["pay"])}</span>' if j.get("pay") else ""
    dek = j["summary"] if len(j["summary"]) < 180 else j["summary"][:170].rsplit(" ", 1)[0] + "…"
    search = e(f'{j["title"]} {j["employer"]} {j["summary"]} {j.get("town") or ""}'.lower())
    return (f'<article class="{"slide " if slide else ""}job" id="j-{j["id"]}" data-type="{e(slug(j.get("type") or "other"))}" data-q="{search}">'
            f'<span class="caps kicker">{facts}</span><h3 class="hed"><a href="{e(job_url(cfg, j))}">{e(j["title"])}</a></h3>'
            f'<p class="employer">{e(j["employer"])}{pay}</p><p class="dek">{e(dek)}</p>'
            f'<div class="share">{reply_button(cfg, j, "Reply privately")}<a class="btn sm" href="{e(job_url(cfg, j))}">Details</a></div></article>')


REPLY_NOTE = ("Your message, name and email go straight to the person who posted. We never show their email to you or yours "
              "to anyone else, and we keep only a scrambled record for 30 days to stop spam.")


def reply_box(cfg):
    """The private reply form for Free Stuff and jobs. It calls the "reply" Supabase function, which emails the poster."""
    if not backend_on(cfg):
        return ""
    conf = json.dumps({"url": cfg["supabase_url"], "key": cfg["supabase_anon_key"]})
    site = cfg["site_url"].rstrip("/")
    return f"""<dialog class="replybox" id="reply" aria-labelledby="reply-h"><form class="sunny" id="reply-form" novalidate>
<button class="close" type="button" data-reply-close aria-label="Close">&times;</button>
<span class="caps kicker">Private reply</span><h2 class="hed wide" id="reply-h">Reply</h2>
<label class="fld"><span class="caps">Your name *</span><input name="name" maxlength="100" required autocomplete="name"></label>
<label class="fld"><span class="caps">Your email *</span><input name="email" type="email" maxlength="200" required autocomplete="email"><span class="hint">They answer you here.</span></label>
<label class="fld wide"><span class="caps">Message *</span><textarea name="message" rows="5" minlength="10" maxlength="3000" required></textarea></label>
<label class="hp" aria-hidden="true">Leave this empty<input name="hp" tabindex="-1" autocomplete="off"></label>
<p class="hint wide">{e(REPLY_NOTE)} Never send money, gift cards, your Social Security number or bank details to someone you haven't met. <a class="link" href="{e(site)}/privacy.html" target="_blank">Privacy</a></p>
<div class="wide submitrow"><button class="btn solid" type="submit">Send</button><span class="formmsg" role="status" aria-live="polite"></span></div>
</form></dialog>
<script src="{SB_JS}"></script><script>window.SBCONF={conf};
(()=>{{const C={conf};const sb=supabase.createClient(C.url,C.key);const d=document.getElementById('reply');const f=document.getElementById('reply-form');
const msg=f.querySelector('.formmsg');let post=null;
document.addEventListener('click',ev=>{{const b=ev.target.closest('[data-reply]');if(b){{post=b.dataset.reply;
 document.getElementById('reply-h').textContent='Reply about: '+b.dataset.title;msg.textContent='';f.hidden=false;d.showModal();f.name.focus();return}}
 if(ev.target.closest('[data-reply-close]')||ev.target===d)d.close()}});
f.addEventListener('submit',async ev=>{{ev.preventDefault();if(!f.reportValidity())return;const btn=f.querySelector('[type=submit]');
 if(f.hp.value){{d.close();return}}btn.disabled=true;msg.textContent='Sending…';
 try{{const {{data,error}}=await sb.functions.invoke('reply',{{body:{{post_id:post,name:f.name.value.trim(),email:f.email.value.trim(),message:f.message.value.trim()}}}});
  if(error){{let t='';try{{t=(await error.context.json()).error}}catch(_){{}}throw new Error(t||error.message)}}
  f.reset();msg.textContent='Sent! Watch your email for their answer.'}}
 catch(err){{msg.textContent='Could not send: '+(err.message||err)}}finally{{btn.disabled=false}}}});}})();
</script>"""


# Every place an ad can go. The Advertise page and the media kit read this list.
# config.json "ads" entries name a spot: {"spot": "A1", "name": ..., "image": ..., "link": ..., "until": "2026-12-31"}
AD_SPOTS = [
    {"spot": "A1", "name": "Top banner", "where": "Every page, right under the menu", "kind": "banner",
     "size": "1456 x 180 px (shows at 728 x 90), plus 640 x 200 px for phones", "price": "$150 to $300 a month"},
    {"spot": "A2", "name": "Front page carousel card", "where": "Inside the story carousels on the front page", "kind": "card",
     "size": "1200 x 800 px photo, a name and one short line", "price": "$50 to $100 a month"},
    {"spot": "A3", "name": "Section sponsor", "where": "“Presented by” on one section shelf, like Sports or Seniors", "kind": "logo",
     "size": "Logo, 600 x 200 px PNG with a see-through background", "price": "$75 to $150 a month"},
    {"spot": "A4", "name": "Story page banner", "where": "Under the story on every story page", "kind": "banner",
     "size": "1456 x 180 px, plus 640 x 200 px for phones", "price": "$75 to $150 a month"},
    {"spot": "A5", "name": "Sports page sponsor", "where": "Top of the Sports page, above athlete spotlights and brackets", "kind": "banner",
     "size": "1456 x 180 px, plus 640 x 200 px for phones", "price": "$75 to $150 a month"},
    {"spot": "A6", "name": "Events sponsor", "where": "A flyer-sized card in the Local events carousel", "kind": "flyer",
     "size": "1080 x 1350 px (4:5), like a flyer", "price": "$50 to $100 a month"},
    {"spot": "A7", "name": "Free Stuff sponsor", "where": "On the Free Stuff page and its front page carousel", "kind": "card",
     "size": "1200 x 800 px photo, a name and one short line", "price": "$25 to $50 a month"},
    {"spot": "A8", "name": "Featured business", "where": "First card in the front page's Local Business shelf and the top of the Businesses page",
     "kind": "card", "size": "1200 x 800 px photo, the business name and one short line", "price": "$25 a week or $79 a month"},
    {"spot": "S1", "name": "Sponsored social post", "where": "One post on our Facebook and Instagram, marked as a paid partnership", "kind": "social",
     "size": "1080 x 1350 px image or we design it from your photos", "price": "$25 to $75 a post"},
]
AD_SPOT = {s["spot"]: s for s in AD_SPOTS}
# While ads are paused, each spot keeps its size and shows one of our own promos instead.
# (script, headline, line, link, button). Banners use their spot; cards take turns through PROMO_CARDS.
PROMO = {
    "A4": ("Pass it on!", "Know a neighbor doing great things?", "Tell us in a few lines and add a photo.", "submit.html", "Submit good news"),
    "A5": ("Game on!", "Spotlight an athlete", "A big game, a personal best, a kid who never quits.", "submit.html#athlete", "Spotlight an athlete"),
}
# "Now hiring?" rides only at the end of the Now hiring shelf, never in Free Stuff or the news shelves.
JOB_PROMO = ("Now hiring?", "Post a job free", "Applicants reply without seeing your email.", "submit.html#job", "Post a job")
PROMO_CARDS = [
    ("Free to a good home", "Give away free stuff", "Neighbors message you privately.", "submit.html#free", "Give something away"),
    ("Shop local!", "Get a free business spotlight", "Your own page with your photo and story.", "submit.html#spotlight", "Get a spotlight"),
    ("What's happening?", "Post your event flyer", "It rides the front page until the big day.", "submit.html#flyer", "Post a flyer"),
]


def promo_banner(cfg, spot):
    site = cfg["site_url"].rstrip("/")
    script, title, line, href, cta = PROMO[spot]
    hot = ""
    return (f'<aside class="wrap adrow" aria-label="From Sunny Mansfield"><a class="adbanner promo{hot}" href="{e(site)}/{href}">'
            f'<span class="ptext"><span class="script">{e(script)}</span><span class="retro">{e(title)}</span>'
            f'<span class="adtext">{e(line)}</span></span><span class="btn solid sm">{e(cta)}</span></a></aside>')


def promo_card(cfg, i, flyer=False, card=None):
    site = cfg["site_url"].rstrip("/")
    script, title, line, href, cta = card or PROMO_CARDS[i % len(PROMO_CARDS)]
    if flyer:
        return (f'<a class="slide flyer add evad promo" href="{e(site)}/{href}"><span class="flyer-img"><span class="script">{e(script)}</span></span>'
                f'<span class="hed">{e(title)}</span><span class="dek">{e(line)}</span></a>')
    return (f'<a class="slide ad house promo" href="{e(site)}/{href}"><span class="script">{e(script)}</span>'
            f'<span class="hed">{e(title)}</span><span class="dek">{e(line)}</span><span class="btn solid sm">{e(cta)}</span></a>')

# Packages for the Advertise page and the media kit. Founding sponsor prices, per month unless noted.
AD_TIERS = [
    {"name": "Neighbor", "price": "$49", "per": "a month", "best": "Shops, salons, food trucks and side businesses",
     "gets": ["A front page carousel card (A2) or a Free Stuff card (A7)", "Your name in the sponsor thank-you on every page",
              "One shout-out on our Facebook page each month"]},
    {"name": "Main Street", "price": "$129", "per": "a month", "best": "Restaurants, gyms, dealers and service businesses", "pick": True,
     "gets": ["Everything in Neighbor", "\u201cPresented by\u201d sponsor of one section (A3)", "One sponsored post a month on Facebook and Instagram (S1)",
              "A featured business page with photos and hours"]},
    {"name": "Hometown Hero", "price": "$279", "per": "a month", "best": "Banks, hospitals, insurance and bigger local brands",
     "gets": ["Everything in Main Street", "Top banner on every page (A1), shared with up to two other sponsors",
              "Story page banner (A4)", "Two sponsored posts a month"]},
    {"name": "Presenting Partner", "price": "$499", "per": "a month", "best": "One business that wants to own the paper",
     "gets": ["Everything in Hometown Hero", "The top banner all to yourself", "\u201cFive good things, presented by\u201d on the weekly roundup post",
              "Four sponsored posts a month", "First choice of the Sports sponsorship"]},
]
AD_SPECIALS = [
    ("Sports season sponsor", "$399 a season", "Top of the Sports page (A5) and \u201cBrackets presented by\u201d for one sports season."),
    ("Events sponsor", "$69 a month", "A flyer-sized card in the Local events carousel (A6)."),
    ("Sponsored social post", "$49 a post", "One post on Facebook and Instagram, marked as a paid partnership. We can design it for you (S1)."),
    ("Featured business", "$25 a week", "The first card in the front page's Local Business shelf and the top of the Businesses page, marked Sponsored (A8)."),
    ("Boost a flyer or listing", "$15 a week", "Pin an event flyer, garage sale or Free Stuff listing to the front of its carousel."),
]
AD_DEALS = ["Pay for 3 months, save 10%. Pay for 12 months, save 20%.", "Nonprofits, churches and schools save 25%.",
            "Founding sponsors (the first 10) keep their price for a full year.", "Business spotlights and community posts are always free."]


def ads_open(cfg):
    """False hides every "Advertise here" placeholder and the Advertise page. Paid ads in config still show."""
    return cfg.get("ads_open", True)


def ads_for(cfg, spot, section=None):
    """Paid ads running now in one spot. Ads without a spot are carousel cards (A2)."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return [a for a in cfg.get("ads") or [] if (a.get("spot") or "A2") == spot and a.get("link")
            and (not a.get("until") or a["until"] >= today) and (not section or a.get("section") == section)]


def ad_key(a, spot=None):
    """How a paid ad counts its own views and clicks: "/_ad/<spot>/<name>/view" and ".../click" rows in page_views
    (tools/sponsor_report.py reads them for the monthly sponsor report)."""
    return f'{a.get("spot") or spot or "A2"}/{slug(a.get("name") or "ad")[:60]}'


def ad_attr(a, spot=None):
    return f' data-ad="{e(ad_key(a, spot))}"'


def banner(cfg, spot, i=0):
    """A wide ad, or a branded "Advertise here" placeholder until one is sold."""
    site = cfg["site_url"].rstrip("/")
    ads = ads_for(cfg, spot)
    if ads:
        a = ads[i % len(ads)]
        small = f'<source media="(max-width:600px)" srcset="{e(a["image_mobile"])}">' if a.get("image_mobile") else ""
        return (f'<aside class="wrap adrow" aria-label="Advertisement"><span class="caps adlabel">Advertisement</span>'
                f'<a class="adbanner" href="{e(a["link"])}" target="_blank" rel="noopener sponsored"{ad_attr(a, spot)}>'
                f'<picture>{small}<img src="{e(a["image"])}" alt="{e(a.get("alt") or a["name"])}" loading="lazy"></picture></a></aside>')
    if not ads_open(cfg):
        return promo_banner(cfg, spot) if spot in PROMO else ""
    s = AD_SPOT[spot]
    script, text = s.get("house", ("Advertise here!", "Put your business in front of neighbors who love Mansfield."))
    return (f'<aside class="wrap adrow" aria-label="Advertising space"><a class="adbanner house" href="{e(site)}/advertise.html#spots">'
            f'<span class="script">{script}</span><span class="adtext">{text}</span>'
            f'<span class="caps adspot">Spot {spot} · {e(s["name"])}</span></a></aside>')


def sponsor_tag(cfg, section, site):
    ads = ads_for(cfg, "A3", section)
    if ads:
        a = ads[0]
        mark = f'<img src="{e(a["image"])}" alt="{e(a["name"])}">' if a.get("image") else e(a["name"])
        return (f'<a class="sponsortag" href="{e(a["link"])}" target="_blank" rel="noopener sponsored"{ad_attr(a, "A3")}>'
                f'<span class="caps">Presented by</span>{mark}</a>')
    if not ads_open(cfg):
        return ""
    return f'<a class="sponsortag house caps" href="{e(site)}/advertise.html#spots">Sponsor this section</a>'


def sponsor_strip(cfg):
    site = cfg["site_url"].rstrip("/")
    seen, names = set(), []
    for a in cfg.get("ads") or []:
        if a["name"] not in seen and ads_for(cfg, a.get("spot") or "A2"):
            seen.add(a["name"])
            names.append(f'<a href="{e(a["link"])}" target="_blank" rel="noopener sponsored">{e(a["name"])}</a>')
    if names:
        return f'<div class="wrap sponsors"><span class="caps">Thank you to our sponsors</span>{" · ".join(names)}</div>'
    if not ads_open(cfg):
        return ""
    return (f'<div class="wrap sponsors"><span class="caps">Founding sponsors wanted</span>'
            f'<a href="{e(site)}/advertise.html">Your business could be the first name here</a></div>')


SHIELD = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l8 3v6c0 4.5-3.4 8.2-8 9-4.6-.8-8-4.5-8-9V6z"/><path d="M12 8v5M12 16v.5"/></svg>'
FUND_SHORT = ("<b>Posted by neighbors, not by us.</b> Sunny Mansfield and Ofgeneration LLC don't run, verify or endorse these fundraisers, "
              "and we never handle the money. Give only if you trust the organizer, and never send gift cards or wire money.")
FUND_FACTS = [
    ("Community submissions", "Fundraisers are posted by neighbors. Sunny Mansfield and Ofgeneration LLC don't run, endorse or "
     "verify them, and aren't connected to the people or causes asking."),
    ("We never touch the money", "Donations go straight to the fundraising site, like GoFundMe. We don't collect, hold or pass along "
     "any money, and we get nothing from your gift."),
    ("No promises", "An editor gives each post a quick look before it appears, but we can't confirm who is asking, how much is "
     "needed or how the money will be spent. Giving is your choice and your risk."),
    ("Not tax advice", "Your gift may not be tax-deductible. Ask the organizer or the fundraising site."),
    ("Give safely", "Use trusted sites, give to people and groups you know, and never send gift cards, wire transfers, crypto or "
     "cash-app payments to someone you don't know."),
    ("Something wrong?", "Report it and we'll take it down while we look into it."),
]


def money(v):
    """Turn a goal like 5000 or "5000" into "$5,000"; leave anything wordier alone."""
    digits = v.replace(",", "").replace("$", "").strip()
    return f"${int(digits):,}" if digits.isdigit() else v


def fund_url(f):
    return f"/give/{f['id']}.html"  # site-relative, so rebase() and sub-folder sites keep working


def fund_card(cfg, f):
    """A fundraiser on a shelf: picture and goal, title, a three-line teaser, Donate and Share. The rest is on its page."""
    page = fund_url(f)
    img = (f'<img src="{e(img_src(f["image"]))}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">' if f.get("image")
           else f'<span class="art"><svg viewBox="0 0 100 100" aria-hidden="true">{ART["seniors"]}</svg></span>')
    goal = (f'<span class="goal"><span class="goal-k">Goal</span><span class="goal-v{" long" if len(money(f["goal"])) > 6 else ""}">{e(money(f["goal"]))}</span>'
            f'<span class="goal-k">needed</span></span>') if f.get("goal") else ""
    when = f' · Until {f["day"].strftime("%b %-d")}' if f.get("day") else ""
    cause = f'<span class="cause">{e(f["cause"])}</span>' if f.get("cause") else ""
    give = (f'<a class="btn solid sm" href="{e(f["link"])}" target="_blank" rel="noopener nofollow ugc">Donate</a>' if f.get("link") else "")
    site = cfg["site_url"].rstrip("/")
    share = f'<a class="btn fb sm" href="{e(fb_share(site + page))}" target="_blank" rel="noopener">{FB_ICON}Share</a>'
    by = f'<span class="muted">Organized by {e(f["by"])}</span>' if f.get("by") else ""
    dek = f'<p class="dek">{e(" ".join((f.get("summary") or "").split()))}</p>' if f.get("summary") else ""
    return (f'<article class="slide listing fund" id="f-{f["id"]}"><a class="photo" href="{e(page)}" tabindex="-1" aria-hidden="true">{img}{goal}</a>'
            f'<span class="caps kicker">{e(f.get("town") or "Richland County")}{when}</span>{cause}'
            f'<h3 class="hed"><a href="{e(page)}">{e(f["title"])}</a></h3>{dek}'
            f'<a class="caps more-link" href="{e(page)}">Read the full story <span aria-hidden="true">&rsaquo;</span></a>{by}'
            f'<span class="tagline">Community post · Not verified by us</span>'
            f'<div class="share">{give}{share}</div></article>')


def ad_card(cfg, ad=None, spot="A2", i=0):
    site = cfg["site_url"].rstrip("/")
    if ad:
        text = f'<span class="dek">{e(ad["text"])}</span>' if ad.get("text") else ""
        return (f'<a class="slide ad" href="{e(ad["link"])}" target="_blank" rel="noopener sponsored"{ad_attr(ad, spot)}>'
                f'<span class="photo"><img src="{e(ad["image"])}" alt="{e(ad["name"])}" loading="lazy"></span>'
                f'<span class="caps sponsor">Sponsor</span><span class="hed">{e(ad["name"])}</span>'
                f'{text}</a>')
    if not ads_open(cfg):
        return promo_card(cfg, i)
    return (f'<a class="slide ad house" href="{e(site)}/advertise.html#spots"><span class="caps sponsor">Spot {spot}</span>'
            f'<span class="script">Advertise here!</span><span class="hed">Reach neighbors who love Mansfield</span>'
            f'<span class="btn solid sm">See ad spots</span></a>')


def featured_card(cfg, slide=True):
    """The paid Featured business spot (A8): a photo card marked Sponsored, first in the Local Business shelf and on top of
    the Businesses page. Sold by the week; add it to config.json "ads" with "spot": "A8", a name, link, image, text and "until".
    Unsold, it shows nothing (while ads are paused) or an "Advertise here" card (while ads_open is on), only in business spots."""
    site = cfg["site_url"].rstrip("/")
    ads = ads_for(cfg, "A8")
    cls = "slide ad featured" if slide else "card ad featured"
    if ads:
        a = ads[(eastern().date().toordinal()) % len(ads)]  # two sponsors in the same week take turns by day
        if not slide:  # on the Businesses page it sits in the card grid, so it's a regular card
            link = f'href="{e(a["link"])}" target="_blank" rel="noopener sponsored"{ad_attr(a, "A8")}'
            return (f'<article class="card featured"><a class="photo" {link} tabindex="-1" aria-hidden="true"><img src="{e(a["image"])}" '
                    f'alt="{e(a["name"])}" loading="lazy"></a><span class="caps kicker">Featured business · Sponsored</span>'
                    f'<h3 class="hed"><a {link}>{e(a["name"])}</a></h3>' + (f'<p class="dek">{e(a["text"])}</p>' if a.get("text") else "") + "</article>")
        text = f'<span class="dek">{e(a["text"])}</span>' if a.get("text") else ""
        return (f'<a class="{cls}" href="{e(a["link"])}" target="_blank" rel="noopener sponsored"{ad_attr(a, "A8")}>'
                f'<span class="photo"><img src="{e(a["image"])}" alt="{e(a["name"])}" loading="lazy"></span>'
                f'<span class="caps sponsor">Featured business · Sponsored</span><span class="hed">{e(a["name"])}</span>{text}</a>')
    if not ads_open(cfg):
        return ""
    return (f'<a class="{cls} house" href="{e(site)}/advertise.html#spots"><span class="caps sponsor">Spot A8</span>'
            f'<span class="script">Feature your business!</span><span class="hed">First in line for neighbors who shop local</span>'
            f'<span class="btn solid sm">See ad spots</span></a>')


def slide(cfg, s):
    return card(cfg, s).replace('<article class="card"', '<article class="card slide"', 1)


def quote_of_the_day(path=HERE / "quotes.csv"):
    """The current quote from quotes.csv. Columns can be named quote, author, date and hashtags (any order),
    or just quote then author with no header row."""
    from zoneinfo import ZoneInfo
    if not path.exists():
        return None
    rows = [r for r in csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig"))) if any(c.strip() for c in r)]
    if not rows:
        return None
    names = [c.strip().lower() for c in rows[0]]
    col = lambda *keys: next((i for i, n in enumerate(names) if n in keys), None)
    qi, ai, di = col("quote", "text", "quotes"), col("author", "by", "who", "name", "said by"), col("date")
    ti = col("suggested hashtags", "hashtags", "tags")
    if qi is None:
        qi, ai, di, ti = 0, 1 if len(rows[0]) > 1 else None, None, None
    else:
        rows = rows[1:]
    get = lambda r, i: r[i].strip() if i is not None and i < len(r) else ""
    quotes = [{"text": get(r, qi), "author": get(r, ai), "tags": get(r, ti),
               "date": parse_day(get(r, di)) if di is not None and get(r, di) else None}
              for r in rows if get(r, qi)]
    if not quotes:
        return None
    # Two quotes a day, at 8 a.m. and 8 p.m. Eastern, walking down the list in date order (file order if undated).
    quotes.sort(key=lambda q: q["date"] or datetime.max.replace(tzinfo=timezone.utc))
    start = (quotes[0]["date"] or datetime(2026, 10, 22, tzinfo=timezone.utc)).date()
    now = datetime.now(ZoneInfo("America/New_York"))
    turn = now.replace(hour=20 if now.hour >= 20 or now.hour < 8 else 8, minute=0, second=0, microsecond=0)
    if now.hour < 8:
        turn -= timedelta(days=1)
    recent = []
    for back in range(2):  # this turn and the one before, so the Facebook feed always has something new to find
        at = turn - timedelta(hours=12 * back)
        n = (at.date() - start).days * 2 + (at.hour == 20)
        recent.append({**quotes[n % len(quotes)], "at": at})
    return {**recent[0], "recent": recent}


def pinned(stories, headlines):
    """The story an editor picked as the headline, if it's still on the site."""
    for h in sorted(headlines, key=lambda h: h["date"], reverse=True)[:1]:
        for s in stories:
            if (h["link"] and h["link"] == s["link"]) or s["title"].strip().lower() == h["title"].strip().lower():
                return s
    return None


def shelf_order(rails, funds, events):
    """Good News, then local causes, then Sports, then local events, then the rest of the sections."""
    out = []
    for k, html_ in rails:
        out.append(html_)
        if k == "good":
            out.append(funds)
            funds = ""
        if k == "sports":
            out.append(events)
            events = ""
    return "".join(out) + funds + events  # if a section is empty today, its neighbor still shows, just lower down


def tv_embed(url):
    """Turn a podcast or video link into (kind, source URL, thumbnail, player height in px).
    kind is "youtube" (16:9 video), "frame" (an audio player from the host), "audio" (a plain audio file) or ""."""
    url = (url or "").strip()
    m = re.search(r'<iframe[^>]+src="([^"]+)"', url)  # a pasted embed code from any host
    if m:
        h = re.search(r'height="(\d+)', url)
        src = html.unescape(m.group(1))
        kind, _, thumb, _ = tv_embed(src)
        if kind in ("youtube", "video"):
            return kind, tv_embed(src)[1], thumb, 0
        if kind:
            return kind, tv_embed(src)[1], thumb, int(h.group(1)) if h else tv_embed(src)[3]
        w = re.search(r'width="(\d+)', url)
        video = h and w and int(h.group(1)) >= 200 and int(w.group(1)) > int(h.group(1))  # wide and tall: a video player
        return ("video" if video else "frame"), src, "", int(h.group(1)) if h else 200
    m = re.search(r"(?:youtube(?:-nocookie)?\.com/(?:watch\?(?:.*&)?v=|embed/|shorts/|live/)|youtu\.be/)([\w-]{11})", url)
    if m:
        vid = m.group(1)
        return "youtube", f"https://www.youtube-nocookie.com/embed/{vid}?autoplay=1&rel=0", f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", 0
    m = re.search(r"vimeo\.com/(?:video/)?(\d+)", url)
    if m:
        return "video", f"https://player.vimeo.com/video/{m.group(1)}", "", 0
    if re.search(r"facebook\.com/(.+/videos/|share/[rv]/|reel/|watch)|fb\.watch/", url):
        fb = facebook_video(url)  # short share links are followed to the video they open
        if not fb:  # Facebook wouldn't say which video a short link opens; its player shows "Video unavailable" for those
            return "fblink", url, "", 0
        return "video", ("https://www.facebook.com/plugins/video.php?show_text=false&autoplay=true&href="
                         + urllib.parse.quote(fb, safe="")), "", 0
    m = re.search(r"open\.spotify\.com/(?:embed/)?(episode|show)/(\w+)", url)
    if m:
        return "frame", f"https://open.spotify.com/embed/{m.group(1)}/{m.group(2)}", "", 232
    m = re.search(r"(?:anchor\.fm|creators\.spotify\.com/pod/show|podcasters\.spotify\.com/pod/show)/([\w-]+)/episodes/([\w-]+)", url)
    if m:
        return "frame", f"https://anchor.fm/{m.group(1)}/embed/episodes/{m.group(2)}", "", 161
    m = re.search(r"podcasts\.apple\.com(/[^?#]+)(\?[^#]*)?", url)
    if m:
        ep = "i=" in (m.group(2) or "")
        return "frame", f"https://embed.podcasts.apple.com{m.group(1)}{m.group(2) or ''}", "", 175 if ep else 450
    if re.search(r"(?:^|//)(?:www\.|m\.)?soundcloud\.com/", url):
        return "frame", "https://w.soundcloud.com/player/?visual=true&url=" + urllib.parse.quote(url.split("?")[0], safe=""), "", 300
    m = re.search(r"buzzsprout\.com/(\d+)/(?:episodes/)?(\d+)", url)
    if m:
        return "frame", f"https://www.buzzsprout.com/{m.group(1)}/{m.group(2)}?client_source=small_player&iframe=true", "", 200
    m = re.search(r"podbean\.com/(?:ew|e|player-v2/\?i=)/?(pb-[\w-]+|[\w-]+-pb)", url)
    if m:
        pid = m.group(1)
        pid = pid if pid.endswith("-pb") else pid[3:] + "-pb"
        return "frame", f"https://www.podbean.com/player-v2/?i={pid}&share=1&download=1&skin=1&btn-skin=7", "", 150
    if re.search(r"\.(mp3|m4a|aac|ogg|oga|opus|wav)(\?|$)", url, re.I):
        return "audio", url, "", 0
    return "", "", "", 0


YT_FEED = "https://www.youtube.com/feeds/videos.xml?channel_id="
YT_PLAYLIST_FEED = "https://www.youtube.com/feeds/videos.xml?playlist_id="


def youtube_info(url):
    """Title and channel name for a YouTube link, from YouTube's public oEmbed endpoint ({} if it can't be reached)."""
    try:
        _, body = fetch("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe=""), limit=20_000)
        return json.loads(body)
    except Exception as exc:
        note(f"Watch Mansfield: no title for {url} ({exc})")
        return {}


def channel_videos(channel_id, count):
    """The newest videos on a YouTube channel, from its public RSS feed (newest first)."""
    if not channel_id or count <= 0:
        return []
    # The channel's "UULF" playlist is its Videos tab (long-form only, no Shorts or live streams). If that feed can't
    # be read, fall back to the full channel feed and skip anything that links to /shorts/.
    body = ""
    for feed in (YT_PLAYLIST_FEED + "UULF" + channel_id[2:], YT_FEED + channel_id):
        try:
            _, body = fetch(feed.replace(" ", ""), limit=600_000)
            if "<entry>" in body:
                break
        except Exception as exc:
            note(f"Watch Mansfield: feed unavailable ({exc})")
    out = []
    entries = [x for x in re.findall(r"<entry>(.*?)</entry>", body, re.S) if "/shorts/" not in x]
    for entry in entries[:count]:
        vid = re.search(r"<yt:videoId>([\w-]{11})</yt:videoId>", entry)
        title = re.search(r"<title>(.*?)</title>", entry, re.S)
        author = re.search(r"<author>\s*<name>(.*?)</name>", entry, re.S)
        about = re.search(r"<media:description>(.*?)</media:description>", entry, re.S)
        when = re.search(r"<published>(.*?)</published>", entry)
        if vid:
            out.append({"url": f"https://www.youtube.com/watch?v={vid.group(1)}",
                        "title": html.unescape(title.group(1)).strip() if title else "",
                        "host": html.unescape(author.group(1)).strip() if author else "",
                        "writeup": html.unescape(about.group(1)).strip() if about else "",
                        "date": when.group(1).strip() if when else ""})
    return out


def load_watch(watch, sample=False):
    """watch.json -> the video list for Watch Mansfield: hand-picked links first, then the newest channel videos.
    A plain YouTube link is enough; the headline and channel name are filled in from YouTube."""
    picks = watch.get("videos") or watch.get("tv") or []  # "tv" is the old station.json name
    picks = [{"url": x} if isinstance(x, str) else dict(x) for x in ([picks] if isinstance(picks, (str, dict)) else picks)]
    picks = [x for x in picks if (x.get("url") or "").strip()]
    if not sample:
        for x in picks:
            if tv_embed(x["url"])[0] == "youtube" and not (x.get("title") and x.get("host")):
                info = youtube_info(x["url"])
                x.setdefault("title", info.get("title", ""))
                x["title"] = x["title"] or info.get("title", "")
                x["host"] = x.get("host") or info.get("author_name", "")
        seen = {youtube_id(x["url"]) for x in picks}
        picks += [v for v in channel_videos(watch.get("channel_id", ""), int(watch.get("from_channel") or 0))
                  if youtube_id(v["url"]) not in seen]
    if picks:
        note(f"Watch Mansfield: {len(picks)} videos")
    return picks


def watch_entries(videos):
    """Videos for the Watch Mansfield slot; entries without a playable video link are skipped.
    YouTube previews use the video's own thumbnail (the HD one, falling back to the standard one)."""
    out = []
    for x in videos:
        kind, src, thumb, _ = tv_embed(x.get("url", ""))
        if kind in ("youtube", "video", "fblink"):
            url = (x.get("url") or "").strip()
            # Link previews use a real frame from the video, never a title card (see make_watch_images).
            still = video_still(url) if "facebook" in url + src else ""
            thumb = x.get("image") or (thumb.replace("/hqdefault.jpg", "/maxresdefault.jpg") if thumb else "")
            vid = youtube_id(url) or slug(x.get("title") or url)[:48].strip("-") or f"video-{len(out) + 1}"
            # A Facebook reel is a tall, phone-shaped video: a wide frame zoomed it in and cut off most of the picture
            # (Nikki Thorpe, December 2026), so reels get a tall player and Facebook is asked for the tall size.
            tall = kind == "video" and "facebook" in src and bool(x.get("tall") or is_reel(url))
            if tall:
                src = src.replace("show_text=false&", "show_text=false&width=360&height=640&", 1)
            out.append({**x, "kind": kind, "src": src, "tall": tall, "thumb": thumb, "still": still, "href": x.get("link") or (url if url.startswith("http") else ""),
                        "id": vid, "page": f"watch/{vid}.html"})
    return out


def make_watch_images(videos, out):
    """watch/<id>.jpg: each video's preview inside the Watch Mansfield frame, sized for Facebook link previews."""
    try:
        from posts import load_photo, watch_image
    except ImportError as exc:
        note(f"Watch images: skipped ({exc})")
        return set()
    made = set()
    (out / "watch").mkdir(parents=True, exist_ok=True)
    for v in videos:
        photo = None
        for src in ([v["still"]] if v.get("still") else []) + ([v["thumb"], v["thumb"].replace("maxresdefault", "hqdefault")] if v["thumb"] else []):
            photo = load_photo(src, UA)
            if photo and photo.width > 200:  # YouTube answers a missing maxres picture with a tiny placeholder
                break
            photo = None
        try:
            watch_image(v.get("title") or "Watch Mansfield", v.get("host") or "", photo).save(
                out / "watch" / f"{v['id']}.jpg", quality=86, optimize=True, progressive=False)
            made.add(v["id"])
        except Exception as exc:
            note(f"Watch image for {v['id']}: {exc}")
    if made:
        note(f"Watch images: {len(made)} made")
    return made


def render_watch_index(cfg, videos, stories):
    """watch.html: every Watch Mansfield video in one big carousel (10 seconds each), then all of them as tiles."""
    site = cfg["site_url"].rstrip("/")
    tiles = "".join(f'<a class="watch-tile" href="{e(watch_url(cfg, v))}"><span class="w-media">'
                    + (f'<img src="{e(img_src(v["thumb"]))}" alt="" loading="lazy" onerror="{THUMB_FALLBACK}">' if v["thumb"] else "")
                    + f'<span class="w-play" aria-hidden="true"><span></span></span></span><span class="caps kicker">{e(v.get("host") or "Watch Mansfield")}</span>'
                    f'<span class="hed">{e(v.get("title") or "")}</span></a>' for v in videos)
    body = (f'<section class="wrap watch-hub">{watch_card(cfg, videos).replace("class=\"ov watch\"", "class=\"ov watch big\"", 1)}</section>'
            f'<section class="wrap watch-more">{section_head(f"All videos ({len(videos)})")}<div class="watch-grid">{tiles}</div></section>{WATCH_JS}'
            if videos else f'<section class="wrap latest">{first_post(cfg, "watch", block=True)}</section>')
    inner = f"""{page_title("Mansfield made", "Watch Mansfield", "Podcasts, shows and videos from people in Mansfield and Richland County. Tap any video to watch, and share the ones you love.")}
{body}
<section class="wrap latest"><p class="note" style="text-align:center">Have a Mansfield show, podcast or video? <a class="link" href="{e(site)}/submit.html">Send it to us</a> and we may feature it here.</p></section>"""
    data = {"@context": "https://schema.org", "@type": "CollectionPage", "name": "Watch Mansfield", "url": f"{site}/watch.html",
            "hasPart": [video_ld(cfg, v) for v in videos if v.get("date")]}
    return shell(cfg, f"Watch Mansfield: local videos and podcasts · {cfg['site_name']}",
                 "Podcasts, shows and videos made by people in Mansfield and Richland County, Ohio. Local interviews, sports talk, "
                 "music and stories from around town, all in one place.", f"{site}/watch.html", inner, stories, data=data)


def video_ld(cfg, v, image=None):
    """VideoObject fields Google needs for a video result: name, description, thumbnailUrl, uploadDate, embedUrl."""
    site = cfg["site_url"].rstrip("/")
    data = {"@type": "VideoObject", "name": v.get("title") or "Watch Mansfield", "description": watch_desc(v),
            "thumbnailUrl": [image or (v["thumb"] if (v.get("thumb") or "").startswith("https://") else site + "/og.png")],
            "embedUrl": v["src"].split("?")[0], "url": watch_url(cfg, v), "publisher": {"@id": f"{site}/#org"}}
    if v.get("date"):
        data["uploadDate"] = v["date"]
    if v.get("url", "").startswith("http"):
        data["contentUrl"] = v["url"]
    return data


def watch_url(cfg, v):
    return f"{cfg['site_url'].rstrip('/')}/{v['page']}"


def watch_desc(v):
    text = " ".join((v.get("writeup") or "").split())
    if not text:
        return f"Watch \u201c{v.get('title') or 'this video'}\u201d{' from ' + v['host'] if v.get('host') else ''} on Watch Mansfield, local videos from Mansfield and Richland County, Ohio."
    return text if len(text) <= 220 else text[:217].rsplit(" ", 1)[0] + "\u2026"


BULLET = re.compile(r"^(?:[✅✔☑•▪▸►➡→–—*\-]|\U0001F449|\U0001F539|\U0001F538|\d{1,2}[.)])\s*")
TIMESTAMP = re.compile(r"^\(?((?:\d{1,2}:)?\d{1,2}:\d{2})\)?\s*[-–—:]?\s*")
LEAD_SYMBOLS = re.compile(r"^[^\w\"'(]+")
URL = re.compile(r"(https?://[^\s<]+[^\s<.,;:!?)\]'\"])")


def linkify(text):
    """Escape a line and turn bare links into real ones."""
    out, last = [], 0
    for m in URL.finditer(text):
        out.append(e(text[last:m.start()]))
        href = m.group(1)
        label = re.sub(r"^https?://(www\.)?", "", href)
        out.append(f'<a href="{e(href)}" target="_blank" rel="noopener nofollow ugc">{e(label[:48] + ("…" if len(label) > 48 else ""))}</a>')
        last = m.end()
    return "".join(out) + e(text[last:])


def seconds(stamp):
    n = 0
    for part in stamp.split(":"):
        n = n * 60 + int(part)
    return n


YEAR_ITEM = re.compile(r"(?<![\w$,])((?:19|20)\d{2}):\s+")
ABBREV = re.compile(r"^(?:(?:[A-Z]\.)+|Mr\.|Mrs\.|Ms\.|Dr\.|St\.|Jr\.|Sr\.|Rev\.|No\.|Jan\.|Feb\.|Aug\.|Sept\.|Oct\.|Nov\.|Dec\.|Ave\.|Rd\.)$")


def sentences(text):
    """Split a paragraph into sentences without breaking on 'U.S.' or 'Dr.'."""
    out, cur = [], []
    for w in text.split():
        cur.append(w)
        if re.search(r"[.!?][\"”’)]?$", w) and not ABBREV.match(w):
            out.append(" ".join(cur)); cur = []
    if cur:
        out.append(" ".join(cur))
    return out


def tidy_wall(text, size=320):
    """Break a long pasted paragraph into short ones, and turn an inline timeline
    ("milestones include: 1975: ... 1987: ...") into its own list."""
    lines = []
    for raw in (text or "").replace("\r", "").split("\n"):
        line = raw.strip()
        if len(line) < 400 or BULLET.match(line):
            lines.append(raw)
            continue
        tail = []
        hits = list(YEAR_ITEM.finditer(line))
        if len(hits) >= 2:
            starts = [m.start() for m in hits] + [len(line)]
            head, items = line[:starts[0]], [line[a:b].strip() for a, b in zip(starts, starts[1:])]
            last = sentences(items[-1])
            if len(last) > 1:
                items[-1], tail = last[0], [" ".join(last[1:])]
            line = head
            items = ["• " + x for x in items]
        else:
            items = []
        sents = sentences(line)
        intro = sents.pop() if sents and sents[-1].endswith(":") and items else None
        paras, para = [], []
        for x in sents:
            para.append(x)
            if len(" ".join(para)) >= size:
                paras.append(" ".join(para)); para = []
        if para:
            if paras and len(" ".join(para)) < size // 3:  # no one-line orphan at the end
                paras[-1] += " " + " ".join(para)
            else:
                paras.append(" ".join(para))
        for x in paras:
            lines += [x, ""]
        if intro:
            lines.append(intro)
        lines += items + [""] if items else []
        for t in tail:
            lines += tidy_wall(t, size).split("\n") + [""]
    return "\n".join(lines)


def format_writeup(text, video_url=""):
    """Turn a YouTube description into a tidy episode write-up: section labels (lines like "IN THIS EPISODE:"),
    real bullet lists (lines starting with a check mark, dash or number, with the lead phrase in bold), clickable
    timestamps, links and a row of hashtags."""
    vid = youtube_id(video_url)
    blocks, items, tags = [], [], []
    loose = []  # short plain lines right after a section label, shown as a list (like "KEY MOMENTS:")

    def flush():
        nonlocal items, loose
        if loose and len(loose) >= 2:
            items = [f"<li>{linkify(x)}</li>" for x in loose] + items
        elif loose:
            blocks.extend(f"<p>{linkify(x)}</p>" for x in loose)
        if items:
            blocks.append('<ul class="wu-list">' + "".join(items) + "</ul>")
        items, loose = [], []

    after_label = False
    for raw in tidy_wall(text).split("\n"):
        line = raw.strip()
        if not line:
            if loose and not after_label:
                flush()
            continue
        words = line.split()
        if all(w.startswith("#") for w in words):
            tags += [w for w in words if len(w) > 1]
            continue
        bare = LEAD_SYMBOLS.sub("", line).strip()
        letters = re.sub(r"[^A-Za-z]", "", bare)
        is_label = (bare and len(bare) <= 60 and len(bare.split()) <= 7 and not BULLET.match(line)
                    and (bare.endswith(":") or (letters.isupper() and len(letters) > 3)) and not URL.search(bare))
        if is_label:
            flush()
            label = bare.rstrip(":").strip()
            label = label.capitalize() if label.isupper() else label
            blocks.append(f'<h3 class="wu-label">{e(label)}</h3>')
            after_label = True
            continue
        ts = TIMESTAMP.match(line)
        if (ts and len(line) > len(ts.group(0))) or BULLET.match(line):
            if loose:
                flush()
            after_label = False
        if ts and len(line) > len(ts.group(0)):
            stamp = ts.group(1)
            chip = (f'<a class="wu-ts" href="https://www.youtube.com/watch?v={vid}&amp;t={seconds(stamp)}s" target="_blank" rel="noopener">{stamp}</a>'
                    if vid else f'<span class="wu-ts">{stamp}</span>')
            items.append(f"<li class=\"has-ts\">{chip}<span>{linkify(line[ts.end():])}</span></li>")
            continue
        bullet = BULLET.match(line)
        if bullet:
            body = line[bullet.end():].strip()
            lead = re.match(r"^(.{3,70}?)\s+[–—-]\s+(.+)$", body) or re.match(r"^([^:]{3,60}):\s+(.+)$", body)
            html_ = (f"<strong>{linkify(lead.group(1))}</strong> \u2013 {linkify(lead.group(2))}" if lead else linkify(body))
            items.append(f"<li>{html_}</li>")
            continue
        short = len(line) <= 140 and not URL.search(line)
        if short and ((after_label and not line.endswith((".", "!", "?"))) or (loose and not line.endswith("."))):
            if items:
                flush()
            loose.append(line)
            continue
        flush()
        after_label = False
        blocks.append(f"<p>{linkify(line)}</p>")
    flush()
    if tags:
        blocks.append('<p class="wu-tags">' + "".join(f"<span>{e(t)}</span>" for t in dict.fromkeys(tags)) + "</p>")
    return "".join(blocks)


def nice_date(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).strftime("%B %-d, %Y")
    except (ValueError, AttributeError):
        return ""


WRITEUP_JS = """<script>(()=>{const c=document.querySelector('.wu-card');if(!c)return;const b=c.querySelector('.wu-more');const body=c.querySelector('.wu-body');
if(body.scrollHeight<=body.clientHeight+40){c.classList.add('open');b.hidden=true;return}
b.addEventListener('click',()=>{const o=c.classList.toggle('open');b.textContent=o?'Show less':'Show the full description';b.setAttribute('aria-expanded',o)})})()</script>"""


def render_watch_page(cfg, v, videos, stories, has_image):
    """A page for one Watch Mansfield video, laid out like an episode page: the player in its Watch Mansfield frame,
    the title, show name and date, Share buttons, then an 'About this episode' card with the formatted write-up.
    'More from Watch Mansfield' sits beside it. Sharing to Facebook shows the framed picture (watch/<id>.jpg)."""
    site = cfg["site_url"].rstrip("/")
    url = watch_url(cfg, v)
    title = v.get("title") or "Watch Mansfield"
    writeup = format_writeup(v.get("writeup") or "", v.get("url", "")) or f"<p>{e(watch_desc(v))}</p>"
    when = nice_date(v.get("date", ""))
    meta_bits = [b for b in (e(v.get("host") or ""), when) if b]
    source = (f'<a class="btn" href="{e(v["href"])}" target="_blank" rel="noopener">Watch on '
              f'{"YouTube" if "youtu" in v["href"] else "the original site"}</a>') if v["href"] else ""
    others = [o for o in videos if o is not v][:6]
    more = (f'<aside class="watch-aside">{section_head("More from Watch Mansfield")}<div class="watch-list">'
            + "".join(f'<a class="watch-row" href="{e(watch_url(cfg, o))}"><span class="w-media">'
                      + (f'<img src="{e(img_src(o["thumb"]))}" alt="" loading="lazy" onerror="{THUMB_FALLBACK}">' if o["thumb"] else "")
                      + f'</span><span><span class="hed">{e(o.get("title") or "")}</span><span class="caps host">{e(o.get("host") or "")}</span></span></a>'
                      for o in others) + f'</div><a class="explore" href="{e(site)}/watch.html">All videos <span aria-hidden="true">&rsaquo;</span></a></aside>') if others else ""
    image = f"{site}/{v['page'][:-5]}.jpg" if has_image else None
    data = {"@context": "https://schema.org", **video_ld(cfg, v, image)}
    inner = f"""<section class="wrap watch-layout{"" if others else " solo"}"><article class="watch-main">
{watch_card(cfg, [v], solo=True)}
<header class="watch-head"><a class="caps kicker" href="{e(site)}/watch.html">Watch Mansfield</a><h1 class="hed">{e(title)}</h1>
{f'<p class="caps watch-meta">{" &middot; ".join(meta_bits)}</p>' if meta_bits else ""}
<div class="share"><a class="btn fb" href="{e(fb_share(url))}" target="_blank" rel="noopener">{FB_ICON}Share on Facebook</a>{source}
<button class="textbtn" type="button" data-copy="{e(url)}">Copy link</button></div></header>
<section class="wu-card" aria-labelledby="wu-h"><h2 class="wu-head" id="wu-h">About this episode</h2>
<div class="wu-body">{writeup}</div><button class="wu-more" type="button" aria-expanded="false">Show the full description</button></section>
<p class="note watch-pitch">Have a Mansfield show, podcast or video? <a class="link" href="{e(site)}/submit.html">Send it to us</a> and we may feature it on Watch Mansfield.</p>
</article>{more}</section>{WATCH_JS}{WRITEUP_JS}"""
    return shell(cfg, f"{title} · Watch Mansfield · {cfg['site_name']}", watch_desc(v), url, inner, stories,
                 image=image, data=data)


THUMB_FALLBACK = "if(this.src.includes('maxresdefault'))this.src=this.src.replace('maxresdefault','hqdefault');else this.remove()"


def watch_card(cfg, videos, solo=False):
    """Watch Mansfield: one hero spot that rotates through local videos every 10 seconds, each titled with its headline.
    The player loads only when a reader taps Play, and the rotation stops while a video plays."""
    slides = []
    for i, v in enumerate(videos):
        title = e(v.get("title") or "Watch Mansfield")
        # maxresdefault doesn't exist for every video, so fall back to hqdefault, then to the plain dark card.
        img = f'<img src="{e(img_src(v["thumb"]))}" alt="" onerror="{THUMB_FALLBACK}">' if v["thumb"] else ""
        hed_link = title if solo else f'<a href="{e(watch_url(cfg, v))}">{title}</a>'
        fb = f'<a class="w-share" href="{e(fb_share(watch_url(cfg, v)))}" target="_blank" rel="noopener" aria-label="Share {title} on Facebook">{FB_ICON}Share</a>'
        host = f'<span class="ov-meta">{e(v.get("host") or "")}{"" if solo else fb}</span>'
        play = (f'<a class="w-play" href="{e(v["src"])}" target="_blank" rel="noopener" aria-label="Watch {title} on Facebook"><span></span></a>'
                if v.get("kind") == "fblink" else  # a video we can't embed opens on Facebook instead
                f'<button class="w-play" type="button" data-tv="{e(v["src"])}" aria-label="Play {title}"><span></span></button>')
        slides.append(f'<div class="w-slide{" tall" if v.get("tall") else ""}"{"" if i == 0 else " hidden"}><div class="w-media">{img}{play}</div>'
                      f'<div class="ov-text"><span class="caps kicker">Watch Mansfield</span><h3 class="hed">{hed_link}</h3>{host}</div></div>')
    n = len(videos)
    CUR = ' aria-current="true"'
    dots = ("".join(f'<button type="button" data-go="{i}" aria-label="Video {i + 1} of {n}"{CUR if i == 0 else ""}></button>'
                    for i in range(n)) if n > 1 else "")
    extra = f'<div class="w-dots">{dots}</div><span class="w-bar" aria-hidden="true"></span>' if n > 1 else ""
    if solo:
        return f'<div class="ov watch solo{" tall" if videos[0].get("tall") else ""}">{"".join(slides)}</div>'
    return (f'<article class="ov watch" id="watch" role="region" aria-roledescription="carousel" aria-label="Watch Mansfield videos">'
            f'{"".join(slides)}{extra}</article>')


WATCH_JS = """<script>/* Watch Mansfield: a new video every 10 seconds (the orange bar is the timer); players load only on Play */
(()=>{const w=document.querySelector('.watch');if(!w)return;const slides=[...w.querySelectorAll('.w-slide')];
const dots=[...w.querySelectorAll('[data-go]')];const bar=w.querySelector('.w-bar');let i=0,saved=null;
function stop(){if(saved){saved.box.innerHTML=saved.html;saved=null;w.classList.remove('playing')}}
function restart(){if(!bar)return;bar.classList.remove('run');void bar.offsetWidth;bar.classList.add('run')}
function go(k){stop();i=(k+slides.length)%slides.length;slides.forEach((s,n)=>s.hidden=n!==i);
 dots.forEach((d,n)=>n===i?d.setAttribute('aria-current','true'):d.removeAttribute('aria-current'));restart()}
dots.forEach(d=>d.addEventListener('click',()=>go(+d.dataset.go)));
if(bar){bar.addEventListener('animationend',()=>go(i+1));restart()}
w.addEventListener('click',ev=>{const b=ev.target.closest('[data-tv]');if(!b)return;const box=b.parentNode;
 saved={box,html:box.innerHTML};const f=document.createElement('iframe');f.src=b.dataset.tv;f.title=b.getAttribute('aria-label').replace('Play ','');
 f.allow='autoplay; clipboard-write; encrypted-media; picture-in-picture; fullscreen';f.allowFullscreen=true;
 box.replaceChildren(f);w.classList.add('playing');bar&&bar.classList.remove('run')});
})();</script>"""


def section_head(title, link="", tag="h2", hid=""):
    """A section label with an 'Explore all' style link on the right, like a magazine rule."""
    ident = f' id="{hid}"' if hid else ""
    return f'<div class="mag-head"><{tag} class="mag-label"{ident}>{title}</{tag}>{link}</div>'


def ticker(stories):
    """The 'Good news' flash bar: one headline at a time behind an orange label, with back and next arrows."""
    if not stories:
        return ""
    ON = ' class="on"'
    items = "".join(f'<li{"" if i else ON}><a href="{e(s["link"])}"{target(s)}><span class="tick-tag">{e(s.get("label") or SECTION_NAMES[s["section"]])}</span>'
                    f'{e(s["title"])}</a></li>' for i, s in enumerate(stories))
    return (f'<div class="wrap ticker" role="region" aria-label="Good news now"><span class="tick-label">Good news</span>'
            f'<ul class="tick-list">{items}</ul><div class="tick-nav"><button type="button" data-tick="-1" aria-label="Previous headline">&lsaquo;</button>'
            f'<button type="button" data-tick="1" aria-label="Next headline">&rsaquo;</button></div></div>')


TICKER_JS = """<script>(()=>{const t=document.querySelector('.ticker');if(!t)return;const li=[...t.querySelectorAll('.tick-list li')];let i=0,timer;
const go=d=>{li[i].classList.remove('on');i=(i+d+li.length)%li.length;li[i].classList.add('on')};
t.querySelectorAll('[data-tick]').forEach(b=>b.addEventListener('click',()=>{go(+b.dataset.tick);start()}));
const calm=matchMedia('(prefers-reduced-motion: reduce)').matches;
function start(){clearInterval(timer);if(!calm&&li.length>1)timer=setInterval(()=>go(1),5000)}
t.addEventListener('mouseenter',()=>clearInterval(timer));t.addEventListener('mouseleave',start);
t.addEventListener('focusin',()=>clearInterval(timer));start()})()</script>"""


def overlay(s, big=False):
    """A photo card with the section tag and headline laid over the picture."""
    return (f'<article class="ov{" big" if big else ""}">{photo(s)}<div class="ov-text">{kicker(s)}{hed(s, "h2" if big else "h3")}'
            f'<span class="ov-meta">{e(s["source"])} · {ago(s["date"])}</span></div></article>')


def first_photo(html_):
    """Load the first photo in this bit of page right away and ahead of the others: it's what the reader sees first."""
    return html_.replace('loading="lazy"', 'fetchpriority="high"', 1)


STORE_STORY = re.compile(r"supply (co\.? )?store is open", re.I)  # the one-off story the permanent store slide replaces


def store_slide(m):
    """A permanent slide in the top stories carousel for our own store, Mansfield Supply Co. (merch.json "front_slide").
    It links straight to the store and never ages out like a story does. Only while the store is live."""
    f = m.get("front_slide") or {}
    if not (m.get("live") and m.get("store_url") and f.get("image") and f.get("title")):
        return ""
    url = m["store_url"]
    link = f' href="{e(url)}" target="_blank" rel="noopener"'
    return (f'<article class="ov big"><a class="photo"{link} tabindex="-1" aria-hidden="true">'
            f'<img src="{e(f["image"])}" alt="{e(f.get("alt") or f["title"])}" loading="lazy" decoding="async"></a>'
            f'<div class="ov-text"><span class="caps kicker">{e(f.get("kicker") or "Shop local")}</span>'
            f'<h2 class="hed"><a{link}>{e(f["title"])}</a></h2>'
            f'<span class="ov-meta">{e(f.get("meta") or url.split("//")[-1])} · Shop now &rsaquo;</span></div></article>')


def lead_carousel(stories):
    """The big lead spot as a carousel: the headline story first, then a few more photo stories. Swipe on a phone,
    arrows and dots everywhere, and it moves on by itself every 7 seconds (not while a reader hovers, touches or tabs in)."""
    if len(stories) < 2:
        return overlay(stories[0], True)
    n = len(stories)
    CUR = ' aria-current="true"'
    slides = "".join((s if isinstance(s, str) else overlay(s, True)).replace('<article class="ov big">',
                     f'<article class="ov big" role="group" aria-roledescription="slide" aria-label="{i + 1} of {n}">', 1)
                     for i, s in enumerate(stories))
    dots = "".join(f'<button type="button" data-lc="{i}" aria-label="Story {i + 1} of {n}"{CUR if i == 0 else ""}></button>' for i in range(n))
    return (f'<div class="lead-car" role="region" aria-roledescription="carousel" aria-label="Top stories">'
            f'<div class="lc-track">{slides}</div>'
            f'<div class="lc-nav"><button type="button" class="lc-arrow" data-lcs="-1" aria-label="Previous story">&lsaquo;</button>'
            f'<div class="lc-dots">{dots}</div>'
            f'<button type="button" class="lc-arrow" data-lcs="1" aria-label="Next story">&rsaquo;</button></div></div>')


LEAD_JS = """<script>/* Top stories carousel: swipe, arrows, dots, and a new story every 7 seconds */
(()=>{const c=document.querySelector('.lead-car');if(!c)return;const t=c.querySelector('.lc-track');const slides=[...t.children];
const dots=[...c.querySelectorAll('[data-lc]')];let i=0,timer,held=false;
const calm=matchMedia('(prefers-reduced-motion: reduce)').matches;
function go(k,smooth=true){i=(k+slides.length)%slides.length;t.scrollTo({left:slides[i].offsetLeft,behavior:smooth&&!calm?'smooth':'auto'})}
function mark(){const k=Math.round(t.scrollLeft/(t.clientWidth||1));if(k===i&&dots[k]&&dots[k].hasAttribute('aria-current'))return;
 i=Math.min(Math.max(k,0),slides.length-1);dots.forEach((d,n)=>n===i?d.setAttribute('aria-current','true'):d.removeAttribute('aria-current'))}
let raf;t.addEventListener('scroll',()=>{cancelAnimationFrame(raf);raf=requestAnimationFrame(mark)},{passive:true});
function start(){clearInterval(timer);if(!calm&&!held)timer=setInterval(()=>{if(!document.hidden)go(i+1)},7000)}
function hold(){held=true;clearInterval(timer)}function free(){held=false;start()}
dots.forEach(d=>d.addEventListener('click',()=>{go(+d.dataset.lc);start()}));
c.querySelectorAll('[data-lcs]').forEach(b=>b.addEventListener('click',()=>{go(i+ +b.dataset.lcs);start()}));
c.addEventListener('mouseenter',hold);c.addEventListener('mouseleave',free);
c.addEventListener('focusin',hold);c.addEventListener('focusout',free);
t.addEventListener('touchstart',hold,{passive:true});t.addEventListener('touchend',()=>setTimeout(free,4000),{passive:true});
addEventListener('resize',()=>go(i,false));start()})()</script>"""


def hero(top, two, watch="", more=()):
    side = f'<div class="hero-side">{watch}{"".join(overlay(s) for s in two)}</div>' if two or watch else ""
    # The lead photo is the biggest thing on the first screen, so it loads first instead of waiting its turn (faster LCP).
    return f'<section class="wrap hero{"" if side else " solo"}">{first_photo(lead_carousel([top, *more]))}{side}</section>'


def thumb(s):
    return f'<article class="thumb">{photo(s)}<div>{kicker(s)}{hed(s)}<span class="tdate">{ago(s["date"])}</span></div></article>'


def trend_card(s):
    dek = f'<p class="dek">{e(s["summary"])}</p>' if s["summary"] else ""
    return f'<article class="tcard">{photo(s)}{kicker(s)}{hed(s)}{meta(s)}{dek}</article>'


def mid_card(s):
    return f'<article class="midcard">{photo(s)}{kicker(s)}{hed(s)}{meta(s)}</article>'


def magazine(cfg, top, also, videos=(), tabs="", more=()):
    """Front page, NewsFlash style: a three-spot hero (lead story, Watch Mansfield videos, one more story), then
    'Trending today' and 'Around Richland County' beside a 'Recent news' sidebar."""
    watch = watch_card(cfg, videos) if videos else ""
    k = 1 if watch else 2
    two, big, lst, row, side = also[:k], also[k:k + 1], also[k + 1:k + 5], also[k + 5:k + 8], also[k + 8:k + 13]
    explore = '<a class="explore" href="#shelves">Explore all <span aria-hidden="true">&rsaquo;</span></a>'
    filters = f'<nav class="sections" aria-label="Sections">{tabs}</nav>' if tabs else explore
    trend = (f'{section_head("Trending today", filters)}<div class="trend">{trend_card(big[0])}'
             f'<div class="trend-list">{"".join(thumb(s) for s in lst)}</div></div>') if big else ""
    around = (f'{section_head("Around Richland County", explore)}<div class="around">{"".join(mid_card(s) for s in row)}</div>') if row else ""
    recent = f'{section_head("Recent news")}<div class="side-list">{"".join(thumb(s) for s in side)}</div>' if side else ""
    return (f'{hero(top, two, watch, more)}<section class="wrap nf"><div class="nf-col">{trend}{around}</div>'
            f'<aside class="nf-side">{recent}</aside></section>{WATCH_JS if watch else ""}{LEAD_JS if more else ""}{TICKER_JS}')


def render_index(cfg, stories, businesses, flyers, listings, funds=(), headlines=(), quote=None, jobs=(), birthdays=(), dogs=(), shops=(),
                 roundups=()):
    site = cfg["site_url"].rstrip("/")
    lives = [s for s in stories if s["section"] == "life"]  # Celebrations of Life: their own shelf, and the headline if pinned
    everything, stories = stories, [s for s in stories if s["section"] != "life"]
    # The front page leads with the editor's pick, or else the newest story with a photo; the rest stay newest first.
    # The two hero spots beside it lay the headline over the picture, so they also take the newest photo stories.
    pick = pinned(everything, headlines) or next((s for s in stories if s.get("image")), None)
    rest = [s for s in stories if s is not pick]
    store = store_slide(load_merch())
    hero_ok = (lambda s: not STORE_STORY.search(s["title"])) if store else (lambda s: True)  # no store story beside its own slide
    lives = [s for s in lives if s is not pick]  # a pinned Celebration of Life leads the page, so it isn't repeated in its shelf
    beside = [s for s in rest if s.get("image") and hero_ok(s)][:2]
    # The lead spot rotates: the pick first, then up to four more photo stories (photos only, never a placeholder).
    more = [s for s in rest if s.get("image") and s not in beside and hero_ok(s)][:4] if pick else []
    news = ([pick] if pick else []) + beside + [s for s in rest if s not in beside and s not in more]
    top, also = (news[0], news[1:15]) if news else (None, [])
    front_ids = {s["id"] for s in ([top] if top else []) + also + more}
    counts = {k: sum(1 for s in stories if s["section"] == k) for k, _ in SECTIONS}
    tabs = f'<button class="tab" type="button" data-sec="all">All <span class="n">{len(stories)}</span></button>' + "".join(
        f'<button class="tab" type="button" data-sec="{k}">{e(n)} <span class="n">{counts[k]}</span></button>'
        for k, n in SECTIONS if counts[k])
    note = ""
    front = ""
    if top:
        # The store slide is always second in the top stories carousel, right after the lead story.
        front = magazine(cfg, top, also, watch_entries(cfg.get("watch") or []), tabs, ([store] if store else []) + more)
    grid = "".join(card(cfg, s, front=s["id"] in front_ids) for s in stories)
    ads = ads_for(cfg, "A2")
    # News shelves get a paid ad or an "Advertise here" spot, never one of our own promos (they belong in their own sections).
    ad_at = lambda i: ad_card(cfg, ads[i % len(ads)] if ads else None, i=i // 3) if ads or ads_open(cfg) else ""
    sale_ads = ads_for(cfg, "A7")
    events_ad = ads_for(cfg, "A6")
    rails = []
    for i, (k, name) in enumerate(SECTIONS):
        items = [s for s in stories if s["section"] == k][:12]
        if not items:
            continue  # empty sections stay off the front page until their first post (their own pages still ask for one)
        slides = [slide(cfg, s) for s in items]
        fresh = roundups[0] if roundups and (eastern().date() - datetime.fromisoformat(roundups[0]["date"]).date()).days < 7 else None
        if k == "good" and fresh:  # the newest Sunny Roundup leads the Good News shelf for the week after it comes out
            slides.insert(0, roundup_slide(cfg, fresh))
        if k == "biz" and (feat := featured_card(cfg)):
            slides.insert(0, feat)  # the paid Featured business spot leads its own shelf, never another one
        if i % 3 == 1:
            if (ad := ad_at(i)):
                slides.insert(min(3, len(slides)), ad)  # one sponsor spot every few shelves
        see = f'{sponsor_tag(cfg, k, site)}<button class="link" type="button" data-show="{k}">See all {counts[k]}</button>'
        rails.append((k, rail(e(name), "".join(slides), see, kind="sec")))
        if k == "good" and (people := [s for s in stories if is_sysk(s)]):  # Someone You Should Know right under Good News
            ask = (f'<a class="slide first" href="{e(site)}/submit.html#nominate"><span class="first-logo"><img src="/brand/logo-retro.svg" '
                   f'alt="" width="220" height="80" loading="lazy"></span><span class="caps kicker">{e(SYSK_NAME)}</span>'
                   f'<span class="hed">Know someone?</span><span class="dek">{e(FIRST_POST["sysk"][3])}</span>'
                   f'<span class="btn solid sm">Nominate someone</span></a>')
            rails.append(("sysk", rail(e(SYSK_NAME), "".join(slide(cfg, s) for s in people[:12]) + ask,
                                       f'<a class="link" href="{e(site)}/{SYSK_PAGE}">See all {len(people)}</a>', rid="sysk", kind="sec sysk")))
        if k == "good" and lives:  # Celebrations of Life right under Good News
            rails.append(("life", rail("Celebrations of Life", "".join(slide(cfg, s) for s in lives[:12]),
                                       f'<a class="link" href="{e(site)}/celebrations.html">See all</a>', kind="sec life")))
    ev_ad = (f'<a class="slide flyer evad" href="{e(events_ad[0]["link"])}" target="_blank" rel="noopener sponsored"{ad_attr(events_ad[0], "A6")}><span class="flyer-img">'
             f'<img src="{e(events_ad[0]["image"])}" alt="{e(events_ad[0]["name"])}" loading="lazy"></span><span class="caps sponsor">Sponsor</span>'
             f'<span class="hed">{e(events_ad[0]["name"])}</span></a>') if events_ad else (
        f'<a class="slide flyer add evad" href="{e(site)}/advertise.html#spots"><span class="flyer-img"><span class="script">Advertise<br>here!</span></span>'
        f'<span class="hed">Sponsor local events</span><span class="dek">Spot A6</span></a>') if ads_open(cfg) else ""  # no unrelated promo in Local events
    flyer_cards = [flyer_card(f) for f in flyers]
    if ev_ad:
        flyer_cards.insert(min(2, len(flyer_cards)), ev_ad)
    events = rail("Local events", "".join(flyer_cards) + (
        f'<a class="slide flyer add" href="{e(site)}/submit.html#flyer"><span class="flyer-img"><span class="plus">+</span></span>'
        f'<span class="hed">Post your flyer</span><span class="dek">Free for community events</span></a>'), rid="events", kind="flyers")
    if not flyers:
        events = ""  # no flyers yet: leave the shelf off the front page
    funds_rail = (f'<section class="wrap givebox" id="donate"><div class="rail-head"><h2 class="label">Donate</h2>'
                  f'<a class="link" href="{e(site)}/fundraisers.html">See all</a></div><div class="give"><div class="give-top">'
                  f'<div><span class="script">Neighbors helping neighbors</span><h2 class="retro sm">Donate to local causes</h2>'
                  f'<p>Medical bills, team trips, fire recovery and special causes shared by people in Richland County.</p></div>'
                  f'<div class="share"><a class="btn solid sm" href="{e(site)}/fundraisers.html">See all {len(funds)}</a>'
                  f'<a class="btn sm" href="{e(site)}/submit.html#fundraiser">Share a fundraiser</a></div></div>'
                  + rail("Fundraisers", "".join(fund_card(cfg, f) for f in funds[:12])).replace('class="wrap railbox ', 'class="railbox ')
                  + f'<p class="give-note">{SHIELD}<span>{FUND_SHORT} <a class="link" href="{e(site)}/fundraisers.html#before-you-give">Read before you give</a></span></p>'
                  f'</div></section>') if funds else ""
    market = rail("Free Stuff", "".join(listing_card(x, cfg) for x in listings[:12]) + ad_card(cfg, sale_ads[0] if sale_ads else None, "A7", i=0),
                  f'<a class="link" href="{e(site)}/free.html">See all</a>', kind="sales") if listings else ""
    market += rail("Now hiring", "".join(job_card(cfg, j, slide=True) for j in jobs[:12]) + promo_card(cfg, 0, card=JOB_PROMO),
                   f'<a class="link" href="{e(site)}/jobs.html">See all</a>', kind="jobs") if jobs else ""
    market += funds_rail  # Donate sits under Now hiring, near the bottom
    home = {"@context": "https://schema.org", "@graph": [
        publisher(cfg),
        {"@type": "WebSite", "@id": f"{site}/#site", "name": cfg["site_name"], "alternateName": ALT_NAMES, "url": f"{site}/",
         "inLanguage": "en-US", "description": "Good news, events and things to do in Mansfield and Richland County, Ohio.",
         "about": [{"@type": "City", "name": "Mansfield", "containedInPlace": {"@type": "State", "name": "Ohio"}},
                   {"@type": "AdministrativeArea", "name": "Richland County, Ohio"}],
         "publisher": {"@id": f"{site}/#org"}},
        {"@type": "ItemList", "name": "Today's good news", "itemListElement": [
            {"@type": "ListItem", "position": i, "url": page_url(cfg, s), "name": s["title"]}
            for i, s in enumerate([s for s in news if s.get("community")][:10], 1)]}]}
    return f"""{head(cfg, f"{cfg['site_name']} | Good News & Things to Do in Mansfield, Ohio",
                 "Good news from Mansfield, Ohio and Richland County: events and things to do, high school sports, "
                 "shop-local spotlights, free stuff and jobs. Updated daily.", site + '/', data=home)}
<div class="sheet"><div class="stripes" aria-hidden="true"></div>
{masthead(cfg, site, stories, current="front")}
<main><h1 class="vh">{e(cfg['site_name'])}: good news from Mansfield and Richland County, Ohio</h1>{note}{ticker(news[:10])}{front}
{f'<div class="wrap">{newsletter_inline(cfg)}</div>' if giveaway_open(cfg) else ""}
{merch_block(cfg, load_merch())}
{birthday_rail(cfg, birthdays)}
{happy_tails_box(cfg, dogs)}
{civic(cfg, businesses) if cfg.get("shop_local_shelf") else ""}
<div id="shelves">{shelf_order(rails, "", events)}</div>
{market}
<section class="wrap latest" id="latest" hidden><h2 class="label">More good news</h2>
<div class="grid">{grid}<p class="empty" hidden>Nothing here this week yet. Know a story? <a class="link" href="{e(site)}/submit.html">Submit it</a></p></div>
<div class="more-row"><button class="btn" type="button" id="more" hidden>Show more stories</button></div></section>
{submit_band(cfg, site)}
<div class="stripes" aria-hidden="true"></div>
</main>
{footer(cfg)}
</div>
<div class="toast" id="toast" role="status" aria-live="polite" hidden></div>
{SCRIPT}{SHOP_JS}{reply_box(cfg) if listings or jobs else ""}"""


def shell(cfg, title, desc, url, inner, stories, image=None, extra="", data=None, index=True):
    site = cfg["site_url"].rstrip("/")
    page = url.split("#")[0].rstrip("/")
    page = "front" if page == site else page.rsplit("/", 1)[-1]
    body = f"""<div class="sheet"><div class="stripes" aria-hidden="true"></div>{masthead(cfg, site, stories, current=page)}<main>
{inner}<div class="stripes" aria-hidden="true"></div></main>{footer(cfg)}</div>
<div class="toast" id="toast" role="status" aria-live="polite" hidden></div>"""
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">"
            f"{head(cfg, title, desc, url, image, data=data, index=index)}</head><body>{body}{SCRIPT}{extra}</body></html>")


SB_JS = "https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2.45.4/dist/umd/supabase.min.js"

# "Continue with Google / Facebook" (Supabase Auth social providers). A button only shows once its provider is turned on
# in Supabase and listed in config.json "social_login" (like ["google", "facebook"]). See BACKEND.md, step 12.
OAUTH_PROVIDERS = {
    "google": ("Google", '<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="#EA4335" d="M24 9.5c3.5 0 6.6 1.2 9.1 3.6l6.8-6.8C35.8 2.4 30.3 0 24 0 14.6 0 6.6 5.4 2.7 13.3l7.9 6.1C12.5 13.6 17.8 9.5 24 9.5z"/><path fill="#4285F4" d="M46.1 24.5c0-1.6-.1-3.1-.4-4.5H24v9h12.4c-.5 2.9-2.2 5.3-4.6 6.9l7.7 6c4.5-4.1 7.1-10.2 6.6-17.4z"/><path fill="#FBBC05" d="M10.5 28.6c-.5-1.4-.8-3-.8-4.6s.3-3.2.8-4.6l-7.9-6.1C1 16.6 0 20.2 0 24s1 7.4 2.7 10.7l7.8-6.1z"/><path fill="#34A853" d="M24 48c6.5 0 11.9-2.1 15.9-5.8l-7.7-6c-2.1 1.4-4.9 2.3-8.2 2.3-6.2 0-11.5-4.2-13.4-9.9l-7.9 6.1C6.6 42.6 14.6 48 24 48z"/></svg>'),
    "facebook": ("Facebook", '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="#1877F2" d="M24 12a12 12 0 1 0-13.9 11.9v-8.4h-3V12h3V9.4c0-3 1.8-4.7 4.5-4.7 1.3 0 2.7.2 2.7.2v3h-1.5c-1.5 0-2 .9-2 1.9V12h3.4l-.5 3.5h-2.9v8.4A12 12 0 0 0 24 12z"/></svg>'),
}


def social_on(cfg):
    return [k for k in cfg.get("social_login") or [] if k in OAUTH_PROVIDERS] if backend_on(cfg) else []


def social_preview(cfg):
    """Providers still waiting on approval (config "social_login_preview"): their buttons are on the page but hidden
    unless the address has ?preview=<provider>, so a reviewer (like Meta's App Review) can try them."""
    on = social_on(cfg)
    return [k for k in cfg.get("social_login_preview") or [] if k in OAUTH_PROVIDERS and k not in on] if on else []


def social_buttons(cfg):
    """The "Continue with ..." buttons, or "" while no provider is on."""
    btn = lambda k, extra="": (f'<button class="btn social" type="button" data-oauth="{k}"{extra}>{OAUTH_PROVIDERS[k][1]}'
                               f'<span>Continue with {OAUTH_PROVIDERS[k][0]}</span></button>')
    return ("".join(btn(k) for k in social_on(cfg))
            + "".join(btn(k, f' data-oauth-preview="{k}" hidden') for k in social_preview(cfg)))


def social_names(cfg):
    return " or ".join(OAUTH_PROVIDERS[k][0] for k in social_on(cfg))


# Starts a Google/Facebook sign-in and comes back to the same page. Whatever was typed in the form is kept in this tab
# (sessionStorage, never photos or passwords) and filled back in on return. Needs a client named sb.
OAUTH_JS = r"""document.addEventListener('click',async ev=>{const b=ev.target.closest('[data-oauth]');if(!b)return;b.disabled=true;
 const f=b.closest('form[id]');if(f){const keep={};f.querySelectorAll('[name]').forEach(x=>{if(x.type==='file'||x.type==='password'||x.name==='hp'||x.readOnly)return;
  if(x.type==='radio'){if(x.checked)keep[x.name]=x.value;return}keep[x.name]=x.type==='checkbox'?x.checked:x.value});
  try{sessionStorage.setItem('sm-draft:'+f.id,JSON.stringify(keep))}catch(_){}}
 const {error}=await sb.auth.signInWithOAuth({provider:b.dataset.oauth,options:{redirectTo:location.href.split('#')[0]}});
 if(error){b.disabled=false;const m=(b.closest('[data-oauth-box]')||document).querySelector('[data-oauth-msg]');if(m)m.textContent='Could not start that sign-in: '+error.message}});
document.querySelectorAll('form[id]').forEach(f=>{let d=null;try{d=JSON.parse(sessionStorage.getItem('sm-draft:'+f.id)||'null');sessionStorage.removeItem('sm-draft:'+f.id)}catch(_){}
 if(!d)return;for(const [k,v] of Object.entries(d)){f.querySelectorAll('[name="'+k.replace(/"/g,'')+'"]').forEach(x=>{if(x.type==='radio')x.checked=x.value===v;else if(x.type==='checkbox')x.checked=!!v;else x.value=v})}});
{const pv=new URLSearchParams(location.search).get('preview');if(pv)document.querySelectorAll('[data-oauth-preview]').forEach(b=>{if(b.dataset.oauthPreview===pv)b.hidden=false})}
if(/[#&]error_description=/.test(location.hash)){const m=document.querySelector('[data-oauth-msg]');const why=decodeURIComponent((location.hash.match(/error_description=([^&]*)/)||[])[1]||'').replace(/\+/g,' ');
 if(m)m.textContent='That sign-in did not work: '+why;history.replaceState(null,'',location.pathname+location.search)}"""
EXTRA_SECTIONS = ["Fundraiser", "Athlete Spotlight", "Business Spotlight", "Event Flyer", "Free Stuff", "Job", "Home for Rent or Sale"]
PRIVATE_REPLY = ["Free Stuff", "Job", "Home for Rent or Sale"]  # people answer these through the reply form, so the poster's email is required


def field(name, label, kind="text", req=False, hint="", show=None, opts=None, extra=None, wide=False, consent=None, need=False,
          multiple=False):
    """One labeled input. show = sections it appears for; extra = label to fold it into the summary;
    consent = label to keep it in the private consent record that only editors see;
    need = required, but only when its section shows it (browsers can't check hidden required fields)."""
    attrs = f' name="{name}" id="f-{name}"' + (" required" if req else "") + (" data-need" if need else "")
    if extra:
        attrs += f' data-extra="{e(extra)}"'
    if consent:
        attrs += f' data-consent="{e(consent)}"'
    if kind == "checkbox":
        vis = f' data-for="{e("|".join(show))}" hidden' if show else ""
        return f'<label class="check wide"{vis}><input type="checkbox" value="Yes"{attrs}> <span>{label}</span></label>'
    if kind == "select":
        ctl = f'<select{attrs}><option value="">Choose one</option>' + "".join(
            f'<option>{e(o)}</option>' for o in opts) + "</select>"
    elif kind == "textarea":
        ctl = f'<textarea{attrs} rows="5" maxlength="2000"></textarea>'
    elif kind == "file":
        ctl = f'<input type="file" accept="image/jpeg,image/png,image/webp,image/gif"{attrs}{" multiple" if multiple else ""}>'
    elif kind == "url":  # plain text so "sunnymansfield.com" is accepted; https:// is added for them
        ctl = f'<input type="text" inputmode="url" autocapitalize="off" spellcheck="false" placeholder="sunnymansfield.com" data-url{attrs}>'
    else:
        ctl = f'<input type="{kind}"{attrs}' + (' maxlength="200"' if kind == "text" else "") + ">"
    vis = f' data-for="{e("|".join(show))}" hidden' if show else ""
    cls = "fld wide" if wide or kind == "textarea" else "fld"
    hint = f'<span class="hint">{hint}</span>' if hint else ""
    return f'<label class="{cls}"{vis}><span class="caps">{label}{" *" if req else ""}</span>{ctl}{hint}</label>'


def sunny_form(cfg, fid, section, fields, button, title_tpl="", signin=False, verify=False):
    """verify=True: after sending, the sender types a 6-digit code we email them (the "verify" function).
    signin=True: the verified-contributor box (Google/Facebook, password or email link).
    signin="social": a Google/Facebook-only box; on a verify form, signing in skips the emailed code."""
    on = backend_on(cfg)
    sign = ""
    social = social_buttons(cfg)
    who_line = """<p class="hint" data-in hidden>Signed in as <b data-who></b>. <button class="textbtn" type="button" data-signout>Sign out</button></p>"""
    if signin == "social" and social:
        if verify:
            head, why = "Skip the email code", f"Tap Continue with {social_names(cfg)} and you're done: no code to type, and your email is never shown."
        else:
            head, why = "Save a step", f"Tap Continue with {social_names(cfg)} and we fill in your email for you. It is never shown on the site."
        sign = f"""<div class="signin fld wide" data-oauth-box><span class="caps">{head}</span>
<p class="hint" data-out>{why}</p>{who_line}
<div class="row" data-out>{social}</div><p class="hint" data-oauth-msg role="status" aria-live="polite"></p></div>"""
    elif signin == True:
        intro = (f"One tap with {social_names(cfg)} and you're signed in, no password to remember. If that email is on our "
                 "verified list, your posts go live on their own. Have a password from your editor? That works too." if social else
                 "Sign in with the email and password your editor gave you, and your posts go live on their own.")
        sign = f"""<div class="signin fld wide" data-oauth-box><span class="caps">{f"Verified contributor? Sign in with {social_names(cfg)}" if social else "Verified contributor?"}</span>
<p class="hint" data-out>{intro}</p>{who_line}
{f'<div class="row" data-out>{social}</div><p class="hint" data-oauth-msg role="status" aria-live="polite"></p>' if social else ""}<div class="row" data-out><input type="email" placeholder="you@example.com" data-signin-email aria-label="Email to sign in" autocomplete="username">
<input type="password" placeholder="password" data-signin-pass aria-label="Password" autocomplete="current-password">
<button class="btn sm" type="button" data-signin>Sign in</button></div>
<p class="hint" data-out>No password? <button class="textbtn" type="button" data-signin-link>Email me a sign-in link</button></p></div>"""
    closed = "" if on else '<p class="formnote">Submissions open soon. Until then, email <b>' + e(cfg["submit_email"]) + "</b>.</p>"
    check = ("""<div class="verify" hidden><span class="script">Almost done!</span><h2 class="hed">Check your email</h2>
<p>We sent a 6-digit code to <b data-v-email></b>. Type it here to send your shout-out to our editors.</p>
<div class="row"><input inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="123456" data-v-code aria-label="6-digit code">
<button class="btn solid" type="button" data-v-check>Confirm</button></div>
<p class="formmsg" data-v-msg role="status" aria-live="polite"></p>
<p class="hint">No email after a minute? Check your spam folder, or <button class="textbtn" type="button" data-v-resend>email me a new code</button>.</p></div>""" if verify else "")
    return f"""<form class="sunny" id="{fid}" data-section="{e(section)}" data-title="{e(title_tpl)}"{" data-verify=\"1\"" if verify else ""} novalidate>
{sign}{"".join(fields)}
<label class="hp" aria-hidden="true">Leave this empty<input name="hp" tabindex="-1" autocomplete="off"></label>
<label class="check wide"><input type="checkbox" required name="agree" value="Yes" data-consent="Agreed to rules, terms (version 2026-11-26), photo permission and OK from people named"> <span>I'm responsible for what I post, and I agree to the <a class="link" href="{e(cfg['site_url'].rstrip('/'))}/rules.html#rules" target="_blank">Sunny rules</a> and <a class="link" href="{e(cfg['site_url'].rstrip('/'))}/terms.html" target="_blank">terms</a>, have permission to share any photo I add, and everyone named or pictured said it's OK (a parent or guardian for anyone under 18). <a class="link" href="{e(cfg['site_url'].rstrip('/'))}/privacy.html" target="_blank">Privacy</a></span></label>
<div class="wide submitrow"><button class="btn solid" type="submit"{"" if on else " disabled"}>{button}</button><span class="formmsg" role="status" aria-live="polite"></span></div>
{closed}</form>
<div class="thanks" hidden><span class="script">Thank you!</span><h2 class="hed">Got it.</h2><p data-thanks></p>
<button class="btn" type="button" data-again>Send another</button></div>{check}"""


def form_script(cfg):
    if not backend_on(cfg):
        return ""
    conf = json.dumps({"url": cfg["supabase_url"], "key": cfg["supabase_anon_key"]})
    return f"""<script src="{SB_JS}"></script><script>
(()=>{{const C={conf};const sb=supabase.createClient(C.url,C.key);
const COLS=['section','title','summary','link','name','role','business','town','event_date','price','email','consent'];
const PRIVATE={json.dumps(PRIVATE_REPLY)};
// Re-draw photos before upload: drops the hidden location (GPS) and camera details phones save in them, and shrinks big ones.
async function clean(file){{let bmp;try{{bmp=await createImageBitmap(file,{{imageOrientation:'from-image'}})}}catch(_){{throw new Error('We could not read that photo. Try a JPG or PNG.')}}
 const k=Math.min(1,2000/Math.max(bmp.width,bmp.height));const c=document.createElement('canvas');c.width=Math.round(bmp.width*k);c.height=Math.round(bmp.height*k);
 c.getContext('2d').drawImage(bmp,0,0,c.width,c.height);const type=file.type==='image/png'?'image/png':'image/jpeg';
 const blob=await new Promise(r=>c.toBlob(r,type,0.86));if(!blob)throw new Error('We could not read that photo. Try a JPG or PNG.');return blob}}
let who=null;
function syncSign(){{document.querySelectorAll('[data-out]').forEach(x=>x.hidden=!!who);document.querySelectorAll('[data-in]').forEach(x=>x.hidden=!who);
 document.querySelectorAll('[data-who]').forEach(x=>x.textContent=who||'');document.querySelectorAll('input[name=email]').forEach(x=>{{if(who){{x.value=who;x.readOnly=true}}else x.readOnly=false}})}}
sb.auth.getSession().then(r=>{{who=r.data.session?.user?.email||null;syncSign()}});
sb.auth.onAuthStateChange((_,s)=>{{who=s?.user?.email||null;syncSign()}});
/*OAUTH*/
document.addEventListener('click',async ev=>{{
 const b=ev.target.closest('[data-signin],[data-signin-link]');if(b){{const box=b.closest('.signin');const em=box.querySelector('[data-signin-email]').value.trim();const msg=box.querySelector('[data-out].hint');
  if(!/^\S+@\S+\.\S+$/.test(em)){{msg.textContent='Type your email first.';return}}b.disabled=true;let error;
  if(b.hasAttribute('data-signin')){{const pw=box.querySelector('[data-signin-pass]').value;if(!pw){{msg.textContent='Type your password, or use the email link.';b.disabled=false;return}}
   ({{error}}=await sb.auth.signInWithPassword({{email:em,password:pw}}));msg.textContent=error?'Could not sign in: '+error.message:''}}
  else{{({{error}}=await sb.auth.signInWithOtp({{email:em,options:{{emailRedirectTo:location.href.split('#')[0],shouldCreateUser:false}}}}));
   msg.textContent=error?'Could not send the link: '+error.message:'Check your email for the sign-in link, then come back here.'}}
  b.disabled=false;return}}
 if(ev.target.closest('[data-signout]')){{await sb.auth.signOut();return}}
 const a=ev.target.closest('[data-again]');if(a){{const t=a.closest('.thanks');t.hidden=true;t.previousElementSibling.hidden=false;return}}}});
function fixUrls(f){{f.querySelectorAll('[data-url]').forEach(x=>{{const v=x.value.trim();if(v&&!/^https?:\/\//i.test(v))x.value='https://'+v.replace(/^\/+/,'')}})}}
document.addEventListener('focusout',ev=>{{if(ev.target.matches&&ev.target.matches('[data-url]'))fixUrls(ev.target.form)}});
function showFor(f){{const sec=f.dataset.section||(f.section?f.section.value:'');f.querySelectorAll('[data-for]').forEach(x=>x.hidden=!x.dataset.for.split('|').includes(sec))}}
document.querySelectorAll('form.sunny').forEach(f=>{{showFor(f);f.addEventListener('change',ev=>{{if(ev.target.name==='section')showFor(f)}});
 f.addEventListener('submit',async ev=>{{ev.preventDefault();const msg=f.querySelector('.formmsg');const btn=f.querySelector('[type=submit]');
  fixUrls(f);if(!f.reportValidity())return;
  const val=n=>{{const x=f.querySelector('[name='+n+']');return x&&!x.closest('[hidden]')?(x.type==='checkbox'?x.checked:x.value.trim()):null}};
  const sec=f.dataset.section||val('section');
  const missing=[...f.querySelectorAll('[data-need]')].find(x=>!x.closest('[hidden]')&&(x.type==='checkbox'?!x.checked:!x.value.trim()));
  if(missing){{msg.textContent=missing.type==='checkbox'?'Please check the box that starts \u201c'+missing.nextElementSibling.textContent.slice(0,30)+'\u2026\u201d.':'Please fill in '+missing.closest('label').querySelector('.caps').textContent.replace(' *','')+'.';missing.focus();return}}
  if(PRIVATE.includes(sec)&&!/^\S+@\S+\.\S+$/.test(val('email')||'')){{msg.textContent='Add your email so people can reply. It is never shown on the site.';f.email.focus();return}}
  const pub=[val('title'),val('summary')].join(' ');const pii=/(\(?\d{{3}}\)?[\s.-]?\d{{3}}[\s.-]?\d{{4}})|([\w.+-]+@[\w-]+\.[\w.-]+)/.test(pub);
  if(pii&&PRIVATE.includes(sec)){{msg.textContent='Please take your phone number or email out of the post. People reply through the site, so you stay private.';return}}
  if(pii&&!f.dataset.piiOk){{f.dataset.piiOk=1;msg.textContent='Heads up: there is a phone number or email in your post, and it will be public. Take it out, or press Send again to keep it.';return}}
  if(sec==='Home for Rent or Sale'&&/\\b(no (kids|children|families)|adults only|singles only|couples only|perfect for (a )?(single|couple)|(christians?|whites?|americans?) only|no (wheelchairs?|disabled)|english speakers? only)\\b/i.test(pub)){{msg.textContent='Fair housing laws don\u2019t allow preferences about who can live there (like no kids or adults only). Please describe the home instead.';return}}
  if(sec==='Free Stuff'&&/\$\s?\d|\\b(obo|or best offer|for sale|asking|venmo|cash ?app|zelle|paypal)\\b|^\\s*(wanted|wtb|iso)\\b|\\b(wanted|wtb|iso)\\s*:/im.test(pub)){{msg.textContent='Free Stuff is free only. Please take out any price, trade or payment app.';return}}
  if(val('minor')===''){{msg.textContent='Please tell us if the athlete is under 18.';f.minor.focus();return}}
  if(val('minor')==='Yes'&&(!val('guardian')||!val('guardian_ok'))){{msg.textContent='For an athlete under 18, add the parent or guardian name and check that they said OK.';f.guardian.focus();return}}
  if(val('s_minor')==='Yes'&&!val('s_guardian')){{msg.textContent='If you are under 18, add your parent or guardian\u2019s name. Only editors see it.';f.s_guardian.focus();return}}
  const thanks=f.nextElementSibling;
  const done=text=>{{f.reset();delete f.dataset.piiOk;showFor(f);syncSign();f.hidden=true;thanks.querySelector('[data-thanks]').textContent=text;thanks.hidden=false;thanks.scrollIntoView({{behavior:'smooth',block:'center'}})}};
  if(f.hp.value){{done('Thanks!');return}}
  const fd=new FormData(f);const row={{}};const extras=[];const consent=[];
  f.querySelectorAll('[name]').forEach(el=>{{if(el.closest('[hidden]')||(el.type==='checkbox'&&!el.checked))return;const v=(el.type==='file'?'':String(el.value||'').trim());if(!v)return;
   if(el.dataset.consent)consent.push(el.dataset.consent+': '+v);else if(el.dataset.extra)extras.push(el.dataset.extra+': '+v);else if(COLS.includes(el.name))row[el.name]=v}});
  if(consent.length)row.consent=consent.join('\\n');
  if(f.dataset.section)row.section=f.dataset.section;
  if(extras.length)row.summary=[row.summary,...extras].filter(Boolean).join('\\n');
  if(f.dataset.title)row.title=f.dataset.title.replace(/\{{(\w+)\}}/g,(_,k)=>String(fd.get(k)||'').trim()).slice(0,200);
  btn.disabled=true;msg.textContent='Sending…';
  try{{const files=fd.getAll('photo').filter(x=>x&&x.size).slice(0,10);
   if(files.length&&!f.querySelector('[name=photo]').closest('[hidden]')){{
    if(files.some(x=>x.size>6*1024*1024))throw new Error('A photo is over 6 MB. Try a smaller one.');
    const urls=[];for(const [k,file] of files.entries()){{
     msg.textContent=files.length>1?'Uploading photo '+(k+1)+' of '+files.length+'…':'Uploading photo…';const pic=await clean(file);const ext=pic.type==='image/png'?'png':'jpg';
     const rid=(self.crypto&&crypto.randomUUID)?crypto.randomUUID():Date.now().toString(36)+'-'+Math.random().toString(36).slice(2,12);const path=new Date().getFullYear()+'/'+rid+'.'+ext;
     const up=await sb.storage.from('photos').upload(path,pic,{{contentType:pic.type}});if(up.error)throw up.error;
     urls.push(sb.storage.from('photos').getPublicUrl(path).data.publicUrl)}}
    row.photo_url=urls.join('\\n')}}
   if(f.dataset.verify)row.id=uuid();
   let {{error}}=await sb.from('submissions').insert(row);
   if(error&&/consent/.test(error.message||'')){{delete row.consent;({{error}}=await sb.from('submissions').insert(row))}}  // until the consent column exists
   if(error)throw error;
   if(f.dataset.verify&&who){{try{{const r=await vcall({{action:'signed_in',id:row.id}});if(r&&r.verified){{msg.textContent='';
    done('Confirmed with your sign-in, no code needed. Your shout-out is in the review queue. Once an editor approves it, it shows on their birthday.');return}}}}catch(_){{}}}}  // else fall back to the emailed code
   if(f.dataset.verify){{let why='';try{{await vcall({{action:'send',id:row.id,email:row.email}})}}catch(x){{why=x.message||String(x)}}
    msg.textContent='';delete f.dataset.piiOk;showVerify(f,row.id,row.email,why);return}}
   msg.textContent='';done(f.dataset.section==='Join the team'?'Your application is in. An editor will email you soon.':
    f.dataset.section==='Advertise'?'We will get back to you within two business days.':
    sec==='Birthday'?'Your shout-out is in the review queue. Once an editor approves it, it shows on their birthday.':
    sec==='Job'?'Your job is in the review queue. Once an editor approves it, replies come to your email.':
    who?'If you are verified it goes live within 20 minutes. Otherwise an editor will look at it soon.':'It is in the review queue. An editor will look at it soon, usually within a day.')}}
  catch(err){{msg.textContent='Something went wrong: '+(err.message||err)+'. Please try again.'}}
  finally{{btn.disabled=false}}}});}});
/*VERIFY*/
document.querySelectorAll('[data-pick]').forEach(b=>b.addEventListener('click',()=>{{const f=document.getElementById('send');if(!f)return;f.section.value=b.dataset.pick;if(b.dataset.title&&f.elements.title&&!f.elements.title.value)f.elements.title.value=b.dataset.title;showFor(f)}}));
{{const f=document.getElementById('send'),id=location.hash.slice(1),b=id&&/^[\w-]+$/.test(id)&&document.querySelector('#'+id+' [data-pick]');
 if(f&&b){{f.section.value=b.dataset.pick;if(b.dataset.title&&f.elements.title&&!f.elements.title.value)f.elements.title.value=b.dataset.title;showFor(f)}}}}  // submit.html#student arrives with Student Voices already picked
}})();
</script>""".replace("/*VERIFY*/", VERIFY_JS).replace("/*OAUTH*/", OAUTH_JS)


VERIFY_JS = r"""// Email check (birthday shout-outs): the row is saved unverified, we email a code, and a match sends it to the queue.
const uuid=()=>(self.crypto&&crypto.randomUUID)?crypto.randomUUID():'10000000-1000-4000-8000-100000000000'.replace(/[018]/g,c=>(c^crypto.getRandomValues(new Uint8Array(1))[0]&15>>c/4).toString(16));
async function vcall(body){const {data,error}=await sb.functions.invoke('verify',{body});
 if(error){let t='';try{t=(await error.context.json()).error}catch(_){}throw new Error(t||error.message)}return data}
function showVerify(f,id,email,why){const v=f.parentElement.querySelector('.verify');f.hidden=true;v.hidden=false;v.dataset.id=id;v.dataset.email=email;
 v.querySelector('[data-v-email]').textContent=email;v.querySelector('[data-v-code]').value='';
 v.querySelector('[data-v-msg]').textContent=why?why+' Press “email me a new code” to try again.':'';
 v.scrollIntoView({behavior:'smooth',block:'center'});v.querySelector('[data-v-code]').focus({preventScroll:true})}
document.addEventListener('keydown',ev=>{if(ev.key==='Enter'&&ev.target.matches&&ev.target.matches('[data-v-code]')){ev.preventDefault();ev.target.closest('.verify').querySelector('[data-v-check]').click()}});
document.addEventListener('click',async ev=>{const c=ev.target.closest('[data-v-check],[data-v-resend]');if(!c)return;const v=c.closest('.verify');const m=v.querySelector('[data-v-msg]');c.disabled=true;
 try{if(c.hasAttribute('data-v-resend')){await vcall({action:'send',id:v.dataset.id,email:v.dataset.email});m.textContent='New code sent. Check your email.';return}
  const code=v.querySelector('[data-v-code]').value.replace(/\D/g,'');if(code.length!==6){m.textContent='Type the 6-digit code from the email.';return}
  m.textContent='Checking…';await vcall({action:'check',id:v.dataset.id,code});m.textContent='';v.hidden=true;
  const f=v.parentElement.querySelector('form.sunny');const t=f.nextElementSibling;f.reset();showFor(f);syncSign();
  t.querySelector('[data-thanks]').textContent='Confirmed! Your shout-out is in the review queue. Once an editor approves it, it shows on their birthday.';
  t.hidden=false;t.scrollIntoView({behavior:'smooth',block:'center'})}
 catch(err){m.textContent=err.message||String(err)}finally{c.disabled=false}});"""


def form_link(cfg, key, subject):
    return cfg.get(key) or f"mailto:{cfg['submit_email']}?subject=" + urllib.parse.quote(subject)


def page_title(script, title, intro):
    return (f'<section class="wrap pagehead"><span class="script">{script}</span><h1 class="retro sm">{title}</h1>'
            f'<p class="intro">{intro}</p></section>')


BIRTHDAY_STEPS = [
    "Type their name and their birthday. No year, nothing else needed.",
    "Want more? Check \u201cAdd a photo, message or Cash App\u201d to add their picture, a line from you, or their $Cashtag so friends can send a birthday gift.",
    "Confirm it's you: one tap with Continue with Google, or type the 6-digit code we email you. Then an editor approves it. It goes up on our Facebook page on their birthday and stays on the site for two days.",
]


def birthday_cards(birthdays):
    return "".join(
        f'<article class="bday-card" id="bday-{e(b["id"])}">'
        + (f'<img class="bday-photo" src="{e(img_src(b["image"]))}" alt="{e(b["name"])}" loading="lazy" decoding="async" referrerpolicy="no-referrer">'
           if b.get("image") else f'<span class="bday-cake" aria-hidden="true">{CAKE}</span>')
        + f'<span class="caps kicker">{"Happy birthday" if b.get("today", True) else "Happy belated birthday"}</span><h3 class="bday-name">{e(b["name"])}</h3>'
        + (f'<p class="bday-msg">\u201c{e(b["message"])}\u201d</p>' if b["message"] else "")
        + (f'<p class="caps bday-from">\u2014 {e(b["by"])}</p>' if b["by"] else "")
        + (f'<a class="bday-gift" href="https://cash.app/{e(b["cashtag"])}" target="_blank" rel="noopener nofollow">'
           f'\U0001F381 Send a gift · {e(b["cashtag"])}</a>' if b.get("cashtag") else "") + "</article>"
        for b in birthdays)


CAKE = ('<svg viewBox="0 0 48 48"><path d="M24 4c2 3 2 5 0 7-2-2-2-4 0-7z" fill="currentColor"/><path d="M22.5 12h3v8h-3z" fill="currentColor"/>'
        '<path d="M8 22h32v8H8zM6 30h36v12H6z" fill="none" stroke="currentColor" stroke-width="2.5"/>'
        '<path d="M8 26c3 3 5 3 8 0s5-3 8 0 5 3 8 0 5-3 8 0" fill="none" stroke="currentColor" stroke-width="2.5"/></svg>')


def birthday_rail(cfg, birthdays, title="Birthdays", page=False):
    """Birthday shout-outs as a carousel shelf, like the other sections. On the front page it has a See all link
    to birthdays.html; on that page it has a Share link instead. With no birthdays it asks for the first one."""
    site = cfg["site_url"].rstrip("/")
    share = (f'<a class="link" href="{e(fb_share(site + "/birthdays.html"))}" target="_blank" rel="noopener">Share</a>'
             if birthdays else "")
    more = sponsor_tag(cfg, "birthday", site) + (share if page else f'<a class="link" href="{e(site)}/birthdays.html">See all</a>')
    if not birthdays:
        return "" if not page else rail(e(title), first_post(cfg, "birthday"), more, rid="birthdays", kind="sec bdays")
    add = ('' if page else
           f'<a class="slide bday-card add" href="{e(site)}/birthdays.html#form"><span class="plus" aria-hidden="true">+</span>'
           f'<span class="caps kicker">Know a birthday?</span><span class="bday-name">Send a shout-out</span>'
           f'<span class="bday-from caps">Free · On the site and Facebook</span></a>')
    cards = birthday_cards(birthdays).replace('<article class="bday-card"', '<article class="slide bday-card"')
    return rail(e(title), cards + add, more, rid="birthdays", kind="sec bdays")


BIRTHDAY_JS = r"""<script>(()=>{const f=document.getElementById('bday-form');if(!f)return;
const m=f.querySelector('[name=bmonth]'),d=f.querySelector('[name=bday]'),out=f.querySelector('[name=event_date]');
const box=f.querySelector('.bday-extra'),opt=f.querySelector('[name=add_message]');
const tag=f.querySelector('[name=cashtag]'),link=f.querySelector('[name=link]');
function cash(){const t=tag.value.trim().replace(/^\$+/,'');link.value=/^(?=\w*[A-Za-z])\w{1,20}$/.test(t)?'https://cash.app/$'+t:''}
tag.addEventListener('input',cash);
function days(){const mo=m.selectedIndex;const n=mo?new Date(2000,mo,0).getDate():31;const keep=d.value;
 d.innerHTML='<option value="">Day</option>'+Array.from({length:n},(_,i)=>`<option>${i+1}</option>`).join('');if(+keep<=n)d.value=keep;set()}
function set(){const mo=m.selectedIndex,dy=+d.value;out.value=mo&&dy?`2000-${String(mo).padStart(2,'0')}-${String(dy).padStart(2,'0')}`:''}
function toggle(){box.hidden=!opt.checked;if(opt.checked)box.querySelector('textarea').focus()}
m.addEventListener('change',days);d.addEventListener('change',set);opt.addEventListener('change',toggle);
f.addEventListener('reset',()=>setTimeout(()=>{days();cash();box.hidden=true}));days()})();</script>"""

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]

# Shout-Outs tab: birthdays (their own form and Facebook posts on birthdays.html) plus these kinds.
# (key, form label, page name, kicker on the card, icon, examples). Saved as section "Shout-Out", the kind in "role".
SHOUTOUT_CATS = [
    ("anniversary", "Anniversary", "Anniversaries", "Happy anniversary", "\U0001F48D", "Wedding anniversaries, years on the job, a shop turning 10."),
    ("congrats", "Congratulations", "Congratulations", "Congratulations", "\U0001F389", "Graduations, new jobs, promotions, a big win or a goal reached."),
    ("thanks", "Thank you", "Thank-yous", "Thank you", "\U0001F49B", "A neighbor, teacher, nurse or first responder who went above and beyond."),
    ("baby", "New baby", "New babies", "Welcome to the world", "\U0001F476", "Welcome the newest little Mansfielder."),
    ("memory", "Celebration of Life", "Celebrations of Life", "In loving memory", "\U0001F54A️",
     "Remember someone special with a few kind words. These go on the Celebrations of Life page."),
]
SHOUTOUT_CAT = {c[0]: c for c in SHOUTOUT_CATS}
SHOUTOUT_BY_NAME = {**{n.lower(): k for k, n, *_ in SHOUTOUT_CATS}, "in memory": "memory"}  # "In memory": the old name
SHOUTOUT_DAYS = 14  # a shout-out stays on shoutouts.html for two weeks after it is approved


def shoutout_cards(items):
    out = []
    for x in items:
        _, _, _, kick, icon, _ = SHOUTOUT_CAT[x["cat"]]
        pic = (f'<img class="bday-photo" src="{e(img_src(x["image"]))}" alt="{e(x["name"])}" loading="lazy" decoding="async" referrerpolicy="no-referrer">'
               if x.get("image") else f'<span class="bday-cake so-icon" aria-hidden="true">{icon}</span>')
        out.append(f'<article class="bday-card so-card so-{x["cat"]}" id="so-{e(x["id"])}" data-cat="{x["cat"]}">{pic}'
                   f'<span class="caps kicker">{e(kick)}</span><h3 class="bday-name">{e(x["name"])}</h3>'
                   + (f'<p class="bday-msg">“{e(x["message"])}”</p>' if x["message"] else "")
                   + (f'<p class="caps bday-from">— {e(x["by"])}</p>' if x["by"] else "") + "</article>")
    return "".join(out)


SHOUTOUT_JS = r"""<script>(()=>{const chips=[...document.querySelectorAll('[data-so-filter]')];const cards=[...document.querySelectorAll('.so-grid .so-card')];
const none=document.querySelector('.so-none');
function filter(c){chips.forEach(x=>x.setAttribute('aria-pressed',x.dataset.soFilter===c));let n=0;
 cards.forEach(x=>{const on=c==='all'||x.dataset.cat===c;x.hidden=!on;n+=on});if(none)none.hidden=n>0}
chips.forEach(x=>x.addEventListener('click',()=>filter(x.dataset.soFilter)));
const f=document.getElementById('so-form');
function pick(label){if(!f||!label)return;const s=f.querySelector('[name=role]');if(s)s.value=label}
document.querySelectorAll('[data-so-pick]').forEach(a=>a.addEventListener('click',()=>pick(a.dataset.soPick)));
const m=/^#send-(\w+)$/.exec(location.hash);if(m){const a=document.querySelector('[data-so-key="'+m[1]+'"]');if(a)pick(a.dataset.soPick)}})();</script>"""


def render_shoutouts(cfg, birthdays, shoutouts, stories):
    """The Shout-Outs tab: every kind of shout-out in one place. Birthdays keep their own page and form
    (birthdays.html), so their email check and Facebook posts work as before."""
    site = cfg["site_url"].rstrip("/")
    tiles = (f'<a class="so-tile" href="{e(site)}/birthdays.html#form"><span class="so-emoji" aria-hidden="true">\U0001F382</span>'
             f'<span class="hed">Birthdays</span><span class="dek">We wish them a happy birthday here and on Facebook, on their big day.</span>'
             f'<span class="caps more-link">Send one <span aria-hidden="true">&rsaquo;</span></span></a>')
    tiles += "".join(f'<a class="so-tile" href="#form" data-so-pick="{e(label)}" data-so-key="{k}"><span class="so-emoji" aria-hidden="true">{icon}</span>'
                     f'<span class="hed">{e(name)}</span><span class="dek">{e(ex)}</span>'
                     f'<span class="caps more-link">Send one <span aria-hidden="true">&rsaquo;</span></span></a>'
                     for k, label, name, _, icon, ex in SHOUTOUT_CATS)
    bdays = birthday_rail(cfg, birthdays, "Birthdays today") if birthdays else ""
    have = {x["cat"] for x in shoutouts}
    chips = ('<button class="so-chip" type="button" data-so-filter="all" aria-pressed="true">All</button>'
             + "".join(f'<button class="so-chip" type="button" data-so-filter="{k}" aria-pressed="false">{e(name)}</button>'
                       for k, _, name, *_ in SHOUTOUT_CATS if k in have))
    if shoutouts:
        latest = (f'<section class="wrap so-latest" id="shout-outs"><div class="rail-head"><h2 class="label">Latest shout-outs</h2></div>'
                  f'<nav class="so-chips" aria-label="Kinds of shout-outs">{chips}</nav>'
                  f'<div class="bday-grid so-grid">{shoutout_cards(shoutouts)}</div>'
                  f'<p class="muted so-none" hidden>None of these right now. Be the first!</p></section>')
    else:
        latest = (f'<section class="wrap so-latest" id="shout-outs"><div class="rail-head"><h2 class="label">Latest shout-outs</h2></div>'
                  f'{first_post(cfg, "shoutout", block=True)}</section>')
    fields = [
        field("role", "What kind of shout-out?", "select", req=True, opts=[label for _, label, *_ in SHOUTOUT_CATS]),
        field("who", "Who is it for?", req=True, hint="A name as it should appear, like “Tom and Linda Baker”, “Nurse Kelly at OhioHealth” or “Baby Ava Miller”."),
        field("summary", "Your message", "textarea", req=True, hint="A few kind lines, up to 500 characters. It shows with the shout-out.")
        .replace('maxlength="2000"', 'maxlength="500" rows="4"').replace(' rows="5"', ""),
        field("photo", "A photo <span class=\"muted\">(optional)</span>", "file", hint="One JPG or PNG up to 6 MB. Only add a photo you have permission to share."),
        field("name", "From", hint="Who it's from, like “Love, Mom and Dad” or “Your friends at Sample Coffee”."),
        field("email", "Your email", "email", req=True, hint="Only so an editor can reach you about it. Never shown on the site."),
        field("so_ok", "Yes, post it. I know them and they'd be happy with a public shout-out on Sunny Mansfield "
              "(for anyone under 18, I'm their parent or guardian, or have their OK; for a memorial, the family is OK with it).", "checkbox",
              req=True, consent="Person (or family) OK with a public shout-out"),
    ]
    form = sunny_form(cfg, "so-form", "Shout-Out", fields, "Send for review", title_tpl="{who}", signin="social")
    inner = f"""{page_title("Hey neighbor!", "Shout-Outs", "Celebrate the people who make Mansfield shine. Birthdays, anniversaries, big wins, thank-yous, new babies and the people we miss. Free, on the site and our Facebook page, and an editor reviews every one.")}
<section class="wrap so-cats" aria-label="Send a shout-out">{tiles}</section>
{bdays}
{latest}
<section class="wrap formbox" id="form"><h2 class="label">Send a shout-out</h2>
<p class="muted">Birthday? Use the <a class="link" href="{e(site)}/birthdays.html#form">birthday form</a> so it runs on their big day.</p>{form}</section>
<section class="wrap civic"><div class="box"><span class="caps kicker">How it works</span><h2 class="hed">Three quick steps</h2>
<ol class="steps"><li><span class="n">1</span><span>Pick the kind of shout-out and type who it's for.</span></li>
<li><span class="n">2</span><span>Add a few kind words, and a photo if you like.</span></li>
<li><span class="n">3</span><span>An editor approves it. It goes up on our Facebook page and stays on this page for two weeks.</span></li></ol></div>
<div class="box"><span class="caps kicker">Good to know</span><h2 class="hed">Free and kind, always</h2>
<ol class="steps"><li><span class="n">1</span><span>Use the name they go by. For kids, a parent or guardian should send it.</span></li>
<li><span class="n">2</span><span>For a memorial, please make sure the family is OK with it.</span></li>
<li><span class="n">3</span><span>Keep phone numbers, emails and addresses out of your message: it's public. <a class="link" href="{e(site)}/rules.html">All the rules</a></span></li></ol></div></section>"""
    return shell(cfg, f"Shout-Outs · {cfg['site_name']}",
                 "Free shout-outs for Mansfield and Richland County: birthdays, anniversaries, congratulations, thank-yous, new babies and in memory.",
                 f"{site}/shoutouts.html", inner, stories, image=f"{site}/birthday.jpg", extra=form_script(cfg) + SHOUTOUT_JS)



def render_birthdays(cfg, birthdays, stories):
    site = cfg["site_url"].rstrip("/")
    today = birthday_rail(cfg, birthdays, f"Celebrating now · {eastern().strftime('%A, %B %-d')}", page=True)
    month = '<label class="fld"><span class="caps">Birthday *</span><span class="bday-date">' + (
        '<select name="bmonth" id="f-bmonth" required aria-label="Month"><option value="">Month</option>'
        + "".join(f"<option>{m}</option>" for m in MONTHS) + '</select>'
        '<select name="bday" id="f-bday" required aria-label="Day"><option value="">Day</option></select></span>'
        '<span class="hint">Just the month and day. We never ask for the year.</span></label>')
    fields = [
        field("who", "Birthday person\u2019s name", req=True, hint="As it should appear, like \u201cGrandma Rose\u201d or \u201cJake Miller\u201d."),
        month,
        '<input type="hidden" name="event_date">',
        field("add_message", "Add a photo, message or Cash App <span class=\"muted\">(optional)</span>", "checkbox"),
        '<div class="bday-extra wide" hidden>'
        + field("photo", "Their photo", "file", hint="One JPG or PNG up to 6 MB. A clear face shot looks best. Only add a photo you have permission to share.")
        + field("summary", "Your message", "textarea", hint="A line or two, up to 300 characters. It shows with their shout-out.").replace('maxlength="2000"', 'maxlength="300" rows="3"').replace(' rows="5"', "")
        + field("name", "From", hint="Who it's from, like \u201cLove, Mom and Dad\u201d or \u201cThe crew at Sample Coffee\u201d.")
        + field("cashtag", "Their Cash App $Cashtag", hint="Like $JakeMiller. Friends can tap it to send a birthday gift. Only add it if it's theirs (or a parent's, for kids) and they're OK with it.")
          .replace('maxlength="200"', 'maxlength="21" autocapitalize="off" spellcheck="false" placeholder="$Cashtag" pattern="[$]?[A-Za-z0-9_]*[A-Za-z][A-Za-z0-9_]*" title="Letters, numbers or underscores, up to 20, like $JakeMiller"')
        + '<input type="hidden" name="link">'
        + "</div>",
        field("email", "Your email", "email", req=True, hint="Signed in with Google above? You're all set. Otherwise we email you a 6-digit code to make sure it's really you. Never shown on the site."),
        field("bday_ok", "Yes, post it. I know them and they'd be happy with a public birthday shout-out on Sunny Mansfield "
              "and its Facebook page (for anyone under 18, I'm their parent or guardian, or have their OK).", "checkbox",
              req=True, consent="Birthday person OK with a public shout-out"),
    ]
    form = sunny_form(cfg, "bday-form", "Birthday", fields, "Send for review", title_tpl="Happy birthday, {who}!", verify=True, signin="social")
    inner = f"""{page_title("Hey neighbor!", "Birthday shout-outs", "Know someone with a birthday coming up? Send a free shout-out and we'll wish them a happy birthday on the front page and on Facebook, on their big day.")}
{today}
<section class="wrap formbox" id="form"><h2 class="label">Send a birthday shout-out</h2>{form}</section>
<section class="wrap civic"><div class="box"><span class="caps kicker">How it works</span><h2 class="hed">Three quick steps</h2>
<ol class="steps">{"".join(f'<li><span class="n">{i}</span><span>{t}</span></li>' for i, t in enumerate(BIRTHDAY_STEPS, 1))}</ol></div>
<div class="box"><span class="caps kicker">Good to know</span><h2 class="hed">Free, kind and once a year</h2>
<ol class="steps"><li><span class="n">1</span><span>Send it any time before the day. Each shout-out runs once, on their next birthday.</span></li>
<li><span class="n">2</span><span>Use the name they go by. For kids, a parent or guardian should send it.</span></li>
<li><span class="n">3</span><span>Keep it kind and keep phone numbers, emails and addresses out of your message: it's public. <a class="link" href="{e(site)}/rules.html">All the rules</a></span></li></ol></div></section>"""
    image = f"{site}/birthday.jpg"
    return shell(cfg, f"Birthday shout-outs · {cfg['site_name']}",
                 "Send a free birthday shout-out to someone in Mansfield or Richland County. It shows on their birthday.",
                 f"{site}/birthdays.html", inner, stories, image=image, extra=form_script(cfg) + BIRTHDAY_JS)


def render_submit(cfg, stories):
    site = cfg["site_url"].rstrip("/")
    story = "#form"
    paths = [
        ("good", "Share good news", "A ribbon cutting, a 100th birthday, a team win, a garage sale, a neighbor who helps. "
         "Tell us in a few lines and add a photo.", story, "Submit a story", "submit"),
        ("biz", "Spotlight your business", "Free for Richland County businesses. You get your own page on Sunny Mansfield "
         "with your photo, your story and a button people can share.", "#form:Business Spotlight", "Get a spotlight", "spotlight"),
        ("vote", "Post an event flyer", "Concerts, fish fries, fundraisers, festivals, church suppers. Upload your flyer and "
         "it rides the front page carousel until the day of the event.", "#form:Event Flyer", "Post a flyer", "flyer"),
        ("seniors", "Share a fundraiser", "Raising money for a neighbor, a team or a special cause? Post your GoFundMe or "
         "donation link and we'll help spread the word. You're responsible for your fundraiser and how the money is used.", "#form:Fundraiser", "Post a fundraiser", "fundraiser"),
        ("sports", "Spotlight an athlete", "A big game, a personal best, a signing day, a kid who never quits. Send a photo "
         "and a few lines and they get their own page to share.", "#form:Athlete Spotlight", "Spotlight an athlete", "athlete"),
        ("students", "Write for Student Voices", "Students: spotlight a CTE program, share a yearbook throwback or tell us about "
         "the game from the field. Your story gets your byline and its own page. New here? Read the "
         f'<a class="link" href="{site}/write.html">student writer guide</a>.', "#form:Student Voices", "Write a story", "student"),
        ("good", "Nominate someone you should know", "A coach, a teacher, a volunteer, a mentor, the neighbor who keeps the block "
         f'together. Tell us who they are and why Mansfield should meet them, and they could be our next <a class="link" href="{site}/{SYSK_PAGE}">'
         "Someone You Should Know</a> profile.", "#form:Good News|Nomination: ", "Nominate someone", "nominate"),
        ("sales", "Give away free stuff", "Clearing out the garage? Give it to a neighbor. Free only: no prices or trades. "
         "People message you through the site, so your phone and email stay private. Up for 30 days.", "#form:Free Stuff", "Give something away", "free"),
        ("biz", "Post a job", "Hiring in Richland County? Post it free for 30 days. Applicants reply through Sunny Mansfield, "
         "so your email is never shown.", "#form:Job", "Post a job", "job"),
        ("hoods", "List a home for rent or sale", "Renting out a house or apartment, or selling one in Richland County? List it "
         "free for 30 days with the price up front. Professional photos only. People ask about it through the site, so your phone and email stay private.",
         "#form:Home for Rent or Sale", "List a home", "home"),
        ("seniors", "Send a birthday shout-out", "Just their name and birthday, plus a special message if you like. "
         "It shows on the front page and our Facebook page on their big day.", f"{site}/birthdays.html#form", "Send a shout-out", "birthday"),
        ("research", "Join the team", "Aspiring journalists, marketers, students, mentors and motivators. Get verified and "
         "your posts go live on their own.", f"{site}/rules.html#apply", "Apply to join", "join"),
    ]

    def go(href, cta):
        if href.startswith("#form"):
            pick = href.split(":", 1)[1] if ":" in href else "Good News"
            pick, _, title = pick.partition("|")  # "#form:Good News|Nomination: " also starts the headline
            starts = f' data-title="{e(title)}"' if title else ""
            return f'<a class="btn solid" href="#form" data-pick="{e(pick)}"{starts}>{cta}</a>'
        return f'<a class="btn solid" href="{e(href)}">{cta}</a>'
    cards = "".join(f"""<article class="card path" id="{anchor}"><span class="art sm"><svg viewBox="0 0 100 100" aria-hidden="true">{ART[art]}</svg></span>
<h2 class="hed">{title}</h2><p class="dek">{text}</p><div class="share">{go(href, cta)}</div></article>"""
                    for art, title, text, href, cta, anchor in paths)
    labels = [n for _, n in SECTIONS] + EXTRA_SECTIONS
    fields = [
        field("section", "What are you sharing?", "select", True, opts=labels),
        field("title", "Headline", req=True, hint="Short and specific, like \u201cOntario band raises $3,000 with a car wash\u201d."),
        field("summary", "Tell us about it", "textarea", True, "Two to four sentences. Who, what, where, when. "
              "Student Voices stories can run up to 300 words: leave a blank line between paragraphs."),
        field("photo", "Photos or flyer", "file", hint="JPG or PNG up to 6 MB each. Pick up to 10: the first is the main photo and the rest "
              "make a photo gallery on your story's page. Your own photos, or ones you have permission to use.", multiple=True),
        f'<p class="formnote" data-for="{HOME_LABEL}" hidden><b>Professional photos only.</b> {e(HOME_PHOTOS)}</p>',
        field("event_date", "Event date", "date", show=["Event Flyer"]),
        field("category", "Category", "select", show=["Free Stuff"], opts=[n for _, n, _ in MARKET_CATS], extra="Category"),
        field("free_ok", "It's free: no price, trade or \u201cgas money\u201d. It's legal to give away and not recalled, and I'm 18 or older.",
              "checkbox", show=["Free Stuff"], consent="Free item rules OK", need=True),
        field("business", "Employer", show=["Job"], need=True, hint="The business or person hiring."),
        field("jobtype", "Job type", "select", show=["Job"], opts=JOB_TYPES, extra="Type"),
        field("price", "Pay", show=["Job"], hint="Optional, like $16 an hour or $45,000 a year."),
        field("job_ok", "This is a real job in Richland County. Applying is free, it isn't commission-only or a "
              "\u201cbusiness opportunity\u201d, I follow equal-opportunity laws, and I'm 18 or older and allowed to hire for it.",
              "checkbox", show=["Job"], consent="Job rules OK", need=True),
        field("listing", "For rent or for sale?", "select", show=[HOME_LABEL], opts=HOME_KINDS, extra="Listing", need=True),
        field("price", "Price", show=[HOME_LABEL], need=True, hint="Like $950 a month or $149,900. Every listing shows its price."),
        field("beds", "Bedrooms", "select", show=[HOME_LABEL], opts=["Studio", "1", "2", "3", "4", "5+"], extra="Beds"),
        field("baths", "Bathrooms", "select", show=[HOME_LABEL], opts=["1", "1.5", "2", "2.5", "3+"], extra="Baths"),
        field("business", "Listed by", show=[HOME_LABEL], hint="Optional: your name, property manager or real estate agency."),
        field("home_ok", "This home is in Richland County and I own it or I'm allowed to list it. I follow fair housing laws "
              "(no preferences about race, color, religion, sex, disability, family status, national origin, ancestry or military status), "
              "I'll never ask for money before someone sees it in person, any photo I send is a professional photo I have the right to use, "
              "and I'm 18 or older.",
              "checkbox", show=[HOME_LABEL], consent="Home rules OK", need=True),
        field("business", "Business name", show=["Business Spotlight"]),
        field("business", "Special cause", show=["Fundraiser"], hint="Optional. Fundraisers with the same cause, like \u201cBellville flood relief\u201d, are grouped together."),
        field("price", "Goal", show=["Fundraiser"], hint="Optional, like $5,000."),
        field("event_date", "Last day to give", "date", show=["Fundraiser"], hint="Optional. Leave blank and it stays up 90 days."),
        field("sport", "Sport", show=["Athlete Spotlight"], extra="Sport", hint="Like Volleyball or Cross country."),
        field("school", "School or team", show=["Athlete Spotlight"], extra="School"),
        field("grad", "Class of", show=["Athlete Spotlight"], extra="Class of", hint="Graduation year, like 2027."),
        field("minor", "Is this athlete under 18?", "select", show=["Athlete Spotlight"], opts=["No", "Yes"], consent="Under 18"),
        field("guardian", "Parent or guardian's name", show=["Athlete Spotlight"], consent="Parent or guardian",
              hint="Needed if the athlete is under 18. Only editors see it."),
        field("guardian_ok", "Their parent or guardian said it's OK to share this post and photo.", "checkbox",
              show=["Athlete Spotlight"], consent="Parent or guardian OK"),
        field("stype", "Story type", "select", show=["Student Voices"], opts=STUDENT_TYPES, extra="Story type", need=True),
        field("school", "Your school", show=["Student Voices"], extra="School", need=True, hint="Like Mansfield Senior High or Pioneer Career & Technology Center."),
        field("grad", "Class of", show=["Student Voices"], extra="Class of", hint="Your graduation year, like 2027."),
        field("s_minor", "Are you under 18?", "select", show=["Student Voices"], opts=["No", "Yes"], consent="Writer under 18", need=True),
        field("s_guardian", "Parent or guardian's name", show=["Student Voices"], consent="Writer's parent or guardian",
              hint="Needed if you're under 18. Only editors see it."),
        field("advisor", "Teacher or advisor who read it", show=["Student Voices"], consent="Advisor",
              hint="Optional, but it helps. Only editors see it."),
        field("link", "Link for more", "url", hint="Optional: a website, event page or Facebook post. For a fundraiser, the GoFundMe or donation page."),
        field("name", "Your name as it should appear", req=True),
        field("role", "You are a", "select", opts=["Neighbor", "Student reporter", "Student intern", "Business", "Mentor", "Organization"]),
        field("town", "Town or neighborhood"),
        field("email", "Your email", "email", hint="Never shown on the site. Editors use it if they have a question. "
              "For Free Stuff, jobs and homes it's required: replies are sent here."),
    ]
    inner = f"""{page_title("Hey neighbor!", "Got good news?", "Sunny Mansfield is written by the people who live here. Pick what you want to share. It takes about two minutes.")}
<section class="wrap latest"><div class="grid">{cards}</div></section>
<section class="wrap formbox" id="form"><h2 class="label">Send it in</h2>{sunny_form(cfg, "send", "", fields, "Send for review", signin=True)}</section>
<section class="wrap civic"><div class="box"><span class="caps kicker">What happens next</span><h2 class="hed">From your phone to the front page</h2>
<ol class="steps">
<li><span class="n">1</span><span>You fill out the short form above. It goes into our review queue.</span></li>
<li><span class="n">2</span><span>An editor approves it, usually within a day. <b>Verified contributors</b> tap Continue with Google at the top of the form, skip the line and go live within 20 minutes.</span></li>
<li><span class="n">3</span><span>Your story gets its own page with your name on it and a Share button, so friends and family can pass it along on Facebook.</span></li>
</ol></div>
<div class="box"><span class="caps kicker">Before you send</span><h2 class="hed">Three quick rules</h2>
<ol class="steps">
<li><span class="n">1</span><span>Keep it true, kind and local to Richland County.</span></li>
<li><span class="n">2</span><span>Use your own photos, or ones you have permission to share. Ask before posting people, and a parent for kids.</span></li>
<li><span class="n">3</span><span>No attacks, gossip or campaigning. Keep phone numbers, emails and home addresses out of what you write: it's all public. <a class="link" href="{e(site)}/rules.html">All the rules</a></span></li>
</ol></div></section>"""
    return shell(cfg, f"Submit Good News · {cfg['site_name']}",
                 "Share good news from Mansfield and Richland County, Ohio: post an event flyer, spotlight a business or athlete, "
                 "share a fundraiser or job. Free, and an editor reviews every post.",
                 f"{site}/submit.html", inner, stories, extra=form_script(cfg))


def render_rules(cfg, stories):
    site = cfg["site_url"].rstrip("/")
    join = "#apply"
    rules = [
        ("Keep it true.", "Real people, real places and real events. If you didn't see it yourself, link to where it came from."),
        ("Keep it kind.", "We celebrate. No put-downs, gossip, rumors or call-outs, even when someone deserves one."),
        ("Keep it local.", "Mansfield, Ontario, Lexington, Shelby, Bellville, Butler, Lucas, Plymouth and everywhere in Richland County."),
        ("Your words, your photos.", "Write it yourself and use photos you took or have permission to share. Never copy a whole article."),
        ("Ask before you post people.", "Get an OK from anyone pictured or named, and a parent or guardian's OK for anyone under 18."),
        ("Civic, not political.", "Voting dates, forums and how-to are welcome. Endorsements, attack posts and campaign ads are not."),
        ("Honest business.", "Spotlights are free, one a month per business. Jobs must be real and free to apply for. Free Stuff is free. No fake reviews, fake deals or pay-to-win."),
        ("Editors have the last word.", "We may trim for length, fix spelling, or decline a post. We'll fix mistakes fast: just tell us."),
    ]
    rule_items = "".join(f'<li><span class="n">{i}</span><span><b>{a}</b> {b}</span></li>' for i, (a, b) in enumerate(rules, 1))
    roles = [
        ("good", "Community editors", "Review new posts, pick the lead story and keep the paper sunny. A few minutes a day."),
        ("research", "Student reporters and interns", "Aspiring journalists in high school or college. Real bylines for your portfolio and "
         f'college applications, with a mentor to help. Student interns coordinate stories from their school. <a class="link" href="{site}/write.html">Student writer guide</a>'),
        ("biz", "Business correspondents", "Marketers and shop owners who tell the stories of other local businesses, not just their own."),
        ("seniors", "Mentors and motivators", "Teachers, coaches, pastors and leaders who share wins and help new writers grow."),
    ]
    role_cards = "".join(f"""<article class="card role"><span class="art sm"><svg viewBox="0 0 100 100" aria-hidden="true">{ART[a]}</svg></span>
<h3 class="hed">{t}</h3><p class="dek">{d}</p></article>""" for a, t, d in roles)
    inner = f"""{page_title("Good news, by neighbors", "Join the team", "Sunny Mansfield is a free, open paper for the good things happening around Richland County. Anyone can send a story. Verified contributors publish directly.")}
<section class="wrap latest"><h2 class="label">Who we're looking for</h2><div class="grid four">{role_cards}</div></section>
<section class="wrap civic">
<div class="box" id="verify"><span class="caps kicker">Get verified</span><h2 class="hed">How it works</h2>
<ol class="steps">
<li><span class="n">1</span><span><b>Apply.</b> A two-minute form: your name, your town, and what you'd like to cover.</span></li>
<li><span class="n">2</span><span><b>Quick check.</b> An editor confirms you're a real person with a Richland County connection. Under 18? We'll need a parent or guardian's OK.</span></li>
<li><span class="n">3</span><span><b>Post freely.</b> Once verified, tap <b>Continue with Google</b> on the <a class="link" href="{e(site)}/submit.html">submit form</a> and post. Your posts go live on their own within 2 hours, with your name on them. No password to remember.</span></li>
</ol>
<div class="share"><a class="btn solid" href="{e(join)}">Apply to join</a><a class="textbtn" href="{e(site)}/submit.html">Or just send a story</a></div></div>
<div class="box" id="rules"><span class="caps kicker">The Sunny rules</span><h2 class="hed">Eight rules, one idea: lift people up</h2>
<ol class="steps">{rule_items}</ol>
<p class="note">Break the rules and your post comes down. Break them twice and verification is removed.</p></div>
</section>
<section class="wrap formbox" id="apply"><h2 class="label">Apply to join</h2>{sunny_form(cfg, "apply-form", "Join the team", [
        field("name", "Your name", req=True),
        field("email", "Your email", "email", True, "Use your Gmail or Google email if you have one, so you can sign in with one tap. We'll email you when you're verified."),
        field("role", "Role", "select", True, opts=["Community editor", "Student reporter", "Student intern", "Business correspondent", "Mentor and motivator"]),
        field("town", "Town or neighborhood"),
        field("summary", "What would you like to cover?", "textarea", True, "Students: include your school and grade."),
        field("age", "Are you 18 or older?", "select", True, opts=["Yes", "No"], extra="18 or older"),
        field("guardian", "If not: parent or guardian's name and email", extra="Parent or guardian", wide=True),
        field("link", "Portfolio, school paper or social link", "url"),
    ], "Send my application", title_tpl="{name}: {role}")}</section>"""
    return shell(cfg, f"Join the team · {cfg['site_name']}", "Become a verified contributor: editors, student reporters, business correspondents, mentors.",
                 f"{site}/rules.html", inner, stories, extra=form_script(cfg))


LEGAL = {
    "privacy": ("Privacy policy", "What we collect, who sees it, and how to get it removed.", [
        ("Who we are", "Sunny Mansfield is a free community news site published by Ofgeneration LLC in Mansfield, Ohio. "
         "Questions about this policy go to {email}."),
        ("What we collect", "Only what you type into our forms: your name, your email, your town, what you write, any link "
         "or photo you add, and for jobs the employer and pay. Team applications also ask your role and, "
         "for anyone under 18, a parent or guardian's name. If you reply to a Free Stuff or job post, we collect the name, email "
         "and message you type. We don't use tracking cookies, ads trackers or analytics."),
        ("What is public", "Once an editor approves a post, its headline, words, photo, link, the name you give, your role and "
         "town appear on the site, in our RSS feeds, and on our Facebook Page. Photos you upload are stored at a public web "
         "address, so only add photos you're happy to share. Before a photo leaves your device, our form redraws it to strip "
         "out hidden details phones save, like the GPS location where it was taken. Please keep phone numbers, emails and home "
         "addresses out of what you write, because it's public."),
        ("Private replies", "Free Stuff, job and home posts never show the poster's email or phone. People answer through a form, "
         "and we email their name, email address and message to the poster. When the poster writes back, the other person "
         "sees the poster's email address, so only reply to people you're comfortable with. To stop spam we keep a scrambled "
         "(hashed) record of each reply for 30 days, not the message itself."),
        ("What stays private", "Your email address is never published. Only our editors can see it, and we use it only to ask "
         "about your post or reply to you. Team applications and advertising questions are never published."),
        ("Email newsletter", "If you sign up for our weekly email, we collect your email address through beehiiv, our "
         "newsletter service. We email you once to confirm, and every newsletter has an unsubscribe link. We use the address only "
         "to send the newsletter and never sell or share it."),
        ("Who helps us run the site", "Our database and photo storage are hosted by Supabase, the site is hosted by GitHub Pages, "
         "sign-in emails and private replies are sent through Resend, the newsletter is sent through beehiiv, and approved posts are shared to our Facebook Page through Facebook's own posting tools. They process data "
         "only to provide those services. We never sell your information."),
        ("How long we keep it", "Approved posts stay up until they're taken down. Event flyers come down after the event, "
         "Free Stuff, job and home posts after 30 days, and fundraisers after 90 days or their end date. We erase the email address "
         "on Free Stuff, job and home posts 60 days after they're posted. Posts we decline are never published and are deleted "
         "after 30 days. We keep the record of what you agreed to when you posted, as proof of permission."),
        ("Children", "Sunny Mansfield is for a general audience and isn't meant for children under 13 to use on their own. "
         "Posts about anyone under 18 need a parent or guardian's OK. A parent can ask us to remove a post or photo of their "
         "child at any time, and we will."),
        ("Your choices", "Ask us to correct or remove anything you sent, or anything about you, by emailing {email} or using "
         "the \u201cReport or remove a post\u201d link at the bottom of every page. We act on removal requests as fast as we can, "
         "usually the same day, and remove the Facebook copy too."),
        ("Your privacy rights", "We don't sell or share your personal information for money. Wherever you live, you can ask "
         "us what we have about you, ask us to correct or delete it, and opt out of personalized ads as described above. "
         "Email {email} and we'll answer within 30 days."),
        ("Changes", "If we change this policy we'll update this page and the date below."),
    ]),
    "terms": ("Terms of use", "The ground rules for reading and posting on Sunny Mansfield.", [
        ("Using the site", "Sunny Mansfield is free to read. By sending a post you agree to these terms and to the Sunny rules. "
         "You must be 13 or older to send a post, and 18 or older to post Free Stuff or a job."),
        ("What you send", "You keep ownership of what you write and the photos you take. You give Ofgeneration LLC a free, "
         "non-exclusive, worldwide permission to publish, edit for length, clarity and spelling, and share your post on this site, "
         "in our newsletter and feeds, on our social media pages and in promotions for Sunny Mansfield. You can ask us to take it "
         "down at any time. We'll remove it from the site, but copies already shared, sent or saved by others may remain."),
        ("Your promises", "You promise that what you send is true as far as you know, is yours to share, and that you have the "
         "OK of anyone named or pictured, including a parent or guardian's OK for anyone under 18. Don't send anything "
         "hurtful, private, illegal, political campaigning, or copied from someone else."),
        ("Editors decide", "We review posts before they appear, except for verified contributors, and we may decline, edit or "
         "remove any post. \u201cVerified\u201d means an editor confirmed who the contributor is. It doesn't mean every post has been fact-checked."),
        ("Fundraisers, Free Stuff and jobs", "Fundraisers, Free Stuff and jobs are posted by neighbors and employers, not by "
         "us. We don't run, verify or endorse them, we don't handle any money, and we aren't part of any giveaway or hire. We "
         "aren't an employer or staffing agency. Give, pick up and apply with care."),
        ("Free Stuff rules", "Free means free: no prices, trades, deposits or \u201cgas money\u201d. No weapons or ammunition, "
         "alcohol, tobacco or vapes, medicine, live animals, or recalled or unsafe items like expired car seats. You're "
         "responsible for what you give away."),
        ("Job rules", "Only real jobs in or near Richland County. Applying must be free. No commission-only work, \u201cbusiness "
         "opportunities\u201d, multi-level marketing or work-at-home kits, and never ask applicants for a Social Security "
         "number, bank details or money before hiring them. Follow equal-opportunity laws: no preferences based on race, "
         "color, religion, sex, national origin, ancestry, age, disability, military status or other protected traits. "
         "The employer is responsible for the post and every hiring decision."),
        ("Home listing rules", "Only homes in Richland County that you own or are allowed to list, with the real price. "
         "Follow fair housing laws: no preferences or limits based on race, color, religion, sex, disability, family status, "
         "national origin, ancestry or military status. Never ask for a deposit, fee or rent before someone has seen the home "
         "in person. Only professional, listing-quality photos are posted; we may post a listing without its photo. "
         "We don't check listings, handle money or act as a landlord or agent. The person listing is responsible "
         "for the post."),
        ("Private replies", "Use the reply form only to answer the post. No spam, sales pitches or harassment. We may block "
         "anyone who misuses it, and we can't promise every message is delivered."),
        ("Stories from other outlets", "Headlines, short summaries and photos from other news outlets belong to their publishers "
         "and always link back to the original. Publishers who'd like their stories left out can email {email}."),
        ("Neighbor posts are the neighbor's words", "Posts, photos, listings and replies sent in by neighbors, businesses and "
         "employers are their own words. We may review or tidy them, but that doesn't make them ours, and we don't promise they're "
         "accurate or complete."),
        ("Meeting up and picking up", "If you meet someone, pick something up, hand something over or go to an event you found "
         "here, you do it at your own risk. Meet in a public place, bring a friend, and check items yourself. We aren't part of any "
         "exchange and can't settle disputes between users."),
        ("No guarantees", "We work hard to get things right, but the site is provided \u201cas is\u201d and \u201cas available\u201d, "
         "without warranties of any kind. Ofgeneration LLC isn't responsible for posts written by neighbors, businesses or "
         "employers, for anything given away, any event, fundraiser or job, or for other websites we link to."),
        ("Limit on our liability", "To the fullest extent the law allows, Ofgeneration LLC and its owners, editors and volunteers "
         "won't be liable for indirect, incidental or consequential damages, or for any loss arising from posts, listings, replies, "
         "meet-ups or exchanges between users. If we are ever found liable to you, the most we'll owe is $100."),
        ("Your responsibility", "You're responsible for what you post. If something you post breaks these terms or the law and "
         "someone makes a claim against Ofgeneration LLC because of it, you agree to defend us and cover the costs that claim "
         "causes us, including reasonable lawyer's fees."),
        ("Removing posts and accounts", "We may remove any post, end any verified contributor's access, or block anyone from "
         "posting or replying, at any time and for any reason, including posts that break these terms or the Sunny rules."),
        ("Copyright", "If you think something here uses your work without permission, email {email} with a link to it and "
         "what you own. We'll take it down while we look into it."),
        ("Problems and takedowns", "If something here is wrong, hurtful or yours and posted without permission, email {email} "
         "or use the \u201cReport or remove a post\u201d link and we'll look at it right away."),
        ("Ohio law", "These terms are governed by the laws of Ohio. Any dispute about the site will be handled in the state or "
         "federal courts that serve Richland County, Ohio."),
        ("Changes and the fine print", "We may update these terms; the date below shows the latest version, and posting after "
         "a change means you accept it. If any part of these terms can't be enforced, the rest still applies. These terms and "
         "the Sunny rules are the whole agreement between you and us about the site. Last updated November 26, 2026."),
    ]),
}


COUNTER_PRIVACY = ("Each page you open adds one to that page's count for the day, so we can show advertisers honest "
                   "reach numbers on our Advertise page. The count stores only the date, the page address and the number. "
                   "No cookies, no IP address and nothing that says who you are.")
PUSH_PRIVACY = ("If you tap Get alerts and allow notifications, your browser gives us a push address and two keys, and we store "
                "only those, with the date. No name, no email and nothing else about you. We use them to send new Sunny Mansfield "
                "stories, at most two a day and never at night, through your browser maker's push service (Google, Apple, Mozilla "
                "or Microsoft). Tap Alerts on at the bottom of any page, or block notifications in your browser settings, and they stop. "
                "Addresses that stop working are deleted automatically.")
GOOGLE_PRIVACY = ("We advertise Sunny Mansfield on Google and use the Google tag to learn which ads bring readers here. It "
                  "sets cookies that tell Google you visited, which pages you opened and whether you came from one of our ads. "
                  "We see only totals, never who you are, and we don't sell or share anything you type into our forms. Google's "
                  "use of this data is covered by its privacy policy (policies.google.com/privacy). You can turn off "
                  "personalized ads at adssettings.google.com, or block cookies in your browser and the site still works.")


ADSENSE_PRIVACY = ("To help keep Sunny Mansfield free, we show ads from Google AdSense. Google and its partners use cookies to "
                   "show ads, including ads based on your visits to this and other websites. You can turn off personalized ads at "
                   "adssettings.google.com. Google's use of advertising cookies is explained at "
                   "policies.google.com/technologies/ads. You can also opt out of many companies' personalized ads at "
                   "optout.aboutads.info. Ads from Google are labeled, and we don't pick or endorse them. "
                   "Local ads you see in our Advertise spots are sold by us and don't track you.")


def render_about(cfg, stories):
    """about.html: who publishes Sunny Mansfield, what it covers, how stories get here, and how corrections work.
    A real About page is one of the things Google's AdSense reviewers and searchers look for."""
    site = cfg["site_url"].rstrip("/")
    email = f'<a class="link" href="mailto:{e(cfg["submit_email"])}">{e(cfg["submit_email"])}</a>'
    towns = ", ".join(t for t, _ in TOWNS[:-1]) + " and " + TOWNS[-1][0]
    sections = [
        ("What Sunny Mansfield is",
         f"<p>Sunny Mansfield is a free local news site for Mansfield and Richland County, Ohio, that only shares good news. "
         f"We cover {e(towns)}, and the places in between. Created for the people and written by the people, it's where neighbors "
         f"find the wins, openings, events and helping hands that don't always make the headlines.</p>"),
        ("What we cover",
         f'<ul><li><a class="link" href="{e(site)}/">Good news</a> from around the county, every day.</li>'
         f'<li><a class="link" href="{e(site)}/events.html">Events and things to do</a>, posted by the people putting them on.</li>'
         f'<li><a class="link" href="{e(site)}/sports.html">High school sports</a>, athlete spotlights and tournament brackets.</li>'
         f'<li><a class="link" href="{e(site)}/students.html">Student Voices</a>, stories written by local students.</li>'
         f'<li><a class="link" href="{e(site)}/pets.html">Adopt-a-Paw</a>, a dog of the day from the Richland County Dog Shelter.</li>'
         f'<li><a class="link" href="{e(site)}/businesses.html">Local business spotlights</a>, '
         f'<a class="link" href="{e(site)}/fundraisers.html">fundraisers</a>, '
         f'<a class="link" href="{e(site)}/free.html">free stuff</a> and '
         f'<a class="link" href="{e(site)}/jobs.html">local jobs</a>.</li>'
         f'<li><a class="link" href="{e(site)}/birthdays.html">Birthday shout-outs</a> and a weekly email newsletter.</li></ul>'
         f"<p>We skip crime, crashes and political arguments. There's plenty of that elsewhere.</p>"),
        ("Where our stories come from",
         f"<p>Two places. First, neighbors: students, parents, coaches, business owners, churches and nonprofits send posts through "
         f'our <a class="link" href="{e(site)}/submit.html">submit form</a>, and an editor reads every one before it goes up. '
         f"Second, other local outlets: when Richland Source, the Mansfield News Journal or another local newsroom reports good news, "
         f"we share the headline and a short preview and link straight to their story, so they get the visit and the credit. "
         f"We never copy whole articles. Please read and support them.</p>"),
        ("Our standards",
         f'<p>Every post follows the <a class="link" href="{e(site)}/rules.html#rules">Sunny rules</a>: keep it true, keep it kind, '
         f"keep it local, and only share words and photos you have the right to share. Posts about anyone under 18 need a parent or "
         f"guardian's OK. An editor gives every fundraiser a quick look before it appears, but we don't run or verify them, and "
         f"each organizer is responsible for their own fundraiser.</p>"),
        ("Corrections and takedowns",
         f"<p>If we get something wrong, we fix it. If you're in a post and want it changed or taken down, we'll do that too, usually "
         f'the same day. Use the "Report or remove a post" link at the bottom of any page, or email {email}.</p>'),
        ("Advertising",
         f"<p>Sunny Mansfield is free to read. To pay for it, we show ads from Google AdSense, which are labeled, and from time to time "
         f"local sponsors. Advertisers never decide what we cover, and ads are always kept apart from stories. "
         f'Our <a class="link" href="{e(site)}/privacy.html">privacy policy</a> explains how ads use cookies.</p>'),
        ("Who we are",
         f"<p>Sunny Mansfield is published by Ofgeneration LLC, a small company based in Richland County, Ohio. "
         f'Questions, tips or ideas? <a class="link" href="{e(site)}/contact.html">Contact us</a>. '
         f'Want to help? <a class="link" href="{e(site)}/rules.html#apply">Join the team</a> as an editor, student reporter or '
         f"business correspondent.</p>"),
    ]
    body = "".join(f'<h2 class="hed" id="{slug(h)}">{e(h)}</h2>{t}' for h, t in sections).replace(
        'id="corrections-and-takedowns"', 'id="corrections"')
    inner = f"""{page_title("Welcome, neighbor!", "About Sunny Mansfield", "Good news from Mansfield and Richland County, Ohio. Created for the people. Written by the people.")}
<section class="wrap legaltext">{body}</section>"""
    data = [{"@context": "https://schema.org", "@type": "AboutPage", "name": "About Sunny Mansfield", "url": f"{site}/about.html",
             "about": {"@id": f"{site}/#org"}, "isPartOf": {"@id": f"{site}/#site"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), ("About", f"{site}/about.html")])]
    return shell(cfg, f"About Sunny Mansfield · Good News from Mansfield, Ohio",
                 "Sunny Mansfield is a free, good-news-only local news site for Mansfield and Richland County, Ohio. "
                 "Who we are, what we cover, where stories come from and how we fix mistakes.",
                 f"{site}/about.html", inner, stories, data=data)


BADGES = {"featured": ("badge-featured.png", "Featured on Sunny Mansfield"),
          "friend": ("badge-friend.png", "Find good news on Sunny Mansfield")}


def badge_code(cfg, target, kind):
    """The copy-and-paste HTML for a badge that links to target. Absolute URLs, since it lives on other people's sites."""
    site = (cfg.get("canonical_url") or cfg["site_url"]).rstrip("/")
    img, alt = BADGES[kind]
    return (f'<a href="{target}" title="{alt}"><img src="{site}/brand/{img}" alt="{alt}" width="300" height="100"></a>')


def badge_box(cfg, target, kind, intro, more=True):
    site = cfg["site_url"].rstrip("/")
    code = badge_code(cfg, target, kind)
    return f"""<section class="wrap latest badgebox"><div class="wu-card open"><h2 class="wu-head">{intro}</h2><div class="wu-body">
<p><img src="/brand/{BADGES[kind][0]}" alt="{BADGES[kind][1]}" width="300" height="100" loading="lazy"></p>
<p>Paste this code anywhere on your website, like the footer or an "As seen on" section. Not sure how? Send it to whoever runs your site.</p>
<textarea class="badgecode" readonly rows="3" aria-label="Badge code" onclick="this.select()">{e(code)}</textarea>
<div class="share"><button class="btn solid" type="button" data-copy="{e(code)}" data-said="Badge code copied. Paste it into your website.">Copy badge code</button>
{f'<a class="textbtn" href="{e(site)}/link.html">More badges</a>' if more else ""}</div></div></div></section>"""


def render_start(cfg, stories):
    """start.html: what Sunny Mansfield is and every way to use it, for neighbors arriving from Facebook or Google."""
    site = cfg["site_url"].rstrip("/")
    nl = (cfg.get("newsletter") or {}).get("page")
    follow = " ".join(f'<a class="btn sm" href="{e(u)}" rel="me noopener" target="_blank">{e(n)}</a>' for n, u in social_links(cfg))
    ways = [
        ("good", "Read the good news", "New local stories all day: wins, openings, events, helping hands and high school sports from "
         "Mansfield, Ontario, Lexington, Shelby, Bellville and all of Richland County.", f"{site}/", "Front page"),
        ("hoods", "Share your good news", "Anyone can send a story, photo or flyer. An editor gives it a quick look, then it goes up "
         "on the site and our Facebook Page. Add up to 10 photos for a gallery.", f"{site}/submit.html", "Share a story"),
        ("sales", "Things to do", "Event flyers, fundraisers and free stuff from neighbors. Post your own for free.", f"{site}/events.html", "See events"),
        ("biz", "Jobs, homes and local business", "Post a job or a home for free. Replies come through the site, so your phone "
         "and email stay private. Local businesses get a free spotlight.", f"{site}/submit.html#job", "Post for free"),
        ("seniors", "Birthday shout-outs", "Their name and birthday, plus a message if you like. It shows on the front page and "
         "our Facebook Page on their big day.", f"{site}/birthdays.html", "Send a shout-out"),
        ("research", "Become a Sunny Partner", "Schools, churches, nonprofits, teams, clubs and businesses: get verified and your good "
         "news posts on its own, no waiting.", f"{site}/partners.html", "Partner with us"),
    ]
    cards = "".join(f"""<article class="card path"><span class="art sm"><svg viewBox="0 0 100 100" aria-hidden="true">{ART[a]}</svg></span>
<h2 class="hed">{t}</h2><p class="dek">{d}</p><div class="share"><a class="btn solid" href="{e(h)}">{c}</a></div></article>""" for a, t, d, h, c in ways)
    inner = f"""{page_title("Welcome, neighbor!", "Start here", "Sunny Mansfield is a free, positive news site for Mansfield and Richland County, made with the people who live here. No paywall, no account, no bad news. Here's how to get the most out of it.")}
<section class="wrap latest"><div class="grid">{cards}</div></section>
<section class="wrap civic">
<div class="box"><span class="caps kicker">Never miss the good stuff</span><h2 class="hed">Follow along</h2>
<p>Good news lands on our pages every day. Follow us wherever you scroll{", or get the best of the week by email" if nl else ""}.</p>
<div class="share">{follow}{f'<a class="btn solid sm" href="{e(nl)}" target="_blank" rel="noopener" data-nl>Get the newsletter</a>' if nl else ""}</div></div>
<div class="box"><span class="caps kicker">Like an app, for free</span><h2 class="hed">Put Sunny on your home screen</h2>
<ol class="steps"><li><span class="n">1</span><span><b>iPhone:</b> open sunnymansfield.com in Safari, tap Share, then <b>Add to Home Screen</b>.</span></li>
<li><span class="n">2</span><span><b>Android:</b> open it in Chrome, tap the &#8942; menu, then <b>Add to Home screen</b>.</span></li></ol>
<p class="note">The sunrise icon opens straight to today's good news.</p></div>
<div class="box"><span class="caps kicker">Questions</span><h2 class="hed">Need a hand?</h2>
<ul class="reach-top"><li>Is it free? <b>Yes, always.</b> Reading, posting and shout-outs cost nothing.</li>
<li>Something wrong, or you're in a post and want it changed? <a class="link" href="{e(report_link(cfg))}">Tell an editor</a> and we'll fix it fast.</li>
<li>How we decide what runs: <a class="link" href="{e(site)}/rules.html#rules">the Sunny rules</a>.</li>
<li>Anything else: <a class="link" href="{e(site)}/contact.html">contact us</a>.</li></ul></div>
</section>"""
    data = [breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Start here", f"{site}/start.html")])]
    return shell(cfg, f"Start Here: How Sunny Mansfield Works · {cfg['site_name']}",
                 "New to Sunny Mansfield? Free, positive local news for Mansfield and Richland County, Ohio. Read, share your news, "
                 "post events and jobs, send birthday shout-outs and follow along.", f"{site}/start.html", inner, stories, data=data)


PARTNER_TYPES = ["School or PTO", "Church or faith group", "Nonprofit or charity", "Team, league or club", "Local business",
                 "Library, city or county office", "Other group"]


def render_partners(cfg, stories):
    """partners.html: Sunny Partners, our take on a newsroom partner program. Groups get verified so their good news
    posts on its own. Applications land in the admin page's Team applications tab ("Approve and verify")."""
    site = cfg["site_url"].rstrip("/")
    perks = [
        ("Post without waiting", "Once verified, your posts go live on their own within minutes, with your group's name on them."),
        ("Shared on Facebook", "Your stories, events and fundraisers go out on the Sunny Mansfield Facebook Page automatically."),
        ("Your own pages", "Every post gets a page to share, with a photo gallery, and your events show on the Events page."),
        ("A badge for your site", "Show you're a Sunny Partner with a badge that sends neighbors to your good news."),
        ("Free, always", "No fees, no contracts. Just good news from Richland County."),
    ]
    items = "".join(f"<li><b>{t}.</b> {d}</li>" for t, d in perks)
    inner = f"""{page_title("Good news travels together", "Become a Sunny Partner", "Schools, churches, nonprofits, teams, clubs and local businesses: you make the good news happen. Get verified and share it with your neighbors in minutes.")}
<section class="wrap civic">
<div class="box"><span class="caps kicker">What partners get</span><h2 class="hed">Your news, front and center</h2><ul class="reqs">{items}</ul></div>
<div class="box"><span class="caps kicker">How it works</span><h2 class="hed">Three steps</h2>
<ol class="steps"><li><span class="n">1</span><span><b>Apply below.</b> Two minutes: your group, who'll post, and what you'd share.</span></li>
<li><span class="n">2</span><span><b>Quick check.</b> An editor confirms you're the real group with a Richland County connection.</span></li>
<li><span class="n">3</span><span><b>Post freely.</b> Tap <b>Continue with Google</b> on the <a class="link" href="{e(site)}/submit.html">Share your news</a> page with the email you used, and your posts skip the line.</span></li></ol>
<p class="note">Partners follow <a class="link" href="{e(site)}/rules.html#rules">the Sunny rules</a> like everyone else: lift people up.</p></div>
</section>
<section class="wrap formbox" id="apply"><h2 class="label">Apply to be a Sunny Partner</h2>{sunny_form(cfg, "partner-form", "Join the team", [
        field("business", "Group or business name", req=True),
        field("role", "What kind of group?", "select", True, opts=PARTNER_TYPES),
        field("name", "Your name", req=True),
        field("email", "Email you'll post with", "email", True, "Use your Gmail or Google email if you have one, so you can sign in with one tap. We'll email you when you're verified."),
        field("town", "Town"),
        field("summary", "What good news would you share?", "textarea", True, "Games, events, fundraisers, honors, new programs..."),
        field("link", "Website or Facebook page", "url"),
    ], "Send my application", title_tpl="Sunny Partner: {business}")}</section>"""
    data = [breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Sunny Partners", f"{site}/partners.html")])]
    return shell(cfg, f"Become a Sunny Partner · {cfg['site_name']}",
                 "Richland County schools, churches, nonprofits, teams and businesses: get verified and post your good news on "
                 "Sunny Mansfield and our Facebook Page, free.", f"{site}/partners.html", inner, stories, data=data, extra=form_script(cfg))


def render_link(cfg, stories):
    """link.html: badges and a plain text link anyone can put on their website. Every one of these is a vote for the
    site in Google's eyes, so local businesses, schools and groups linking here is how Sunny Mansfield gets found."""
    site = cfg["site_url"].rstrip("/")
    home = (cfg.get("canonical_url") or site).rstrip("/") + "/"
    text = f'<a href="{home}">Sunny Mansfield: good news from Mansfield, Ohio</a>'
    inner = f"""{page_title("Spread the sunshine", "Link to Sunny Mansfield", "Put a badge or a link on your website and help neighbors find the good news in Richland County. It's free, and it takes two minutes.")}
<section class="wrap legaltext">
<h2 class="hed">Who it's for</h2>
<ul><li><b>Businesses we've spotlighted.</b> Use the “Featured on” badge. For a badge that goes straight to your own spotlight, open <a class="link" href="{e(site)}/businesses.html">your business page</a> and copy the code at the bottom.</li>
<li><b>Schools, teams, churches, clubs and nonprofits.</b> Add us to your “Community links” or “Local resources” page with the “Find good news on” badge or the text link.</li>
<li><b>Organizers whose event, fundraiser or story we shared.</b> Link to that page so supporters can find it and share it.</li></ul>
</section>
{badge_box(cfg, home, "featured", "Featured on Sunny Mansfield", more=False)}
{badge_box(cfg, home, "friend", "Find good news on Sunny Mansfield", more=False)}
<section class="wrap latest badgebox"><div class="wu-card open"><h2 class="wu-head">Just a text link</h2><div class="wu-body">
<p>No picture, just words. Works in a footer, a blog post or a “Links” page.</p>
<textarea class="badgecode" readonly rows="2" aria-label="Text link code" onclick="this.select()">{e(text)}</textarea>
<div class="share"><button class="btn solid" type="button" data-copy="{e(text)}" data-said="Link code copied. Paste it into your website.">Copy link code</button></div></div></div></section>
<section class="wrap legaltext"><h2 class="hed">Telling us helps</h2>
<p>Linked to us? <a class="link" href="mailto:{e(cfg['submit_email'])}?subject={urllib.parse.quote('We linked to Sunny Mansfield')}">Let us know</a> and we'll give you a shout-out. Want a free spotlight first? <a class="link" href="{e(site)}/submit.html#spotlight">Tell us about your business</a>.</p></section>"""
    data = [{"@context": "https://schema.org", "@type": "WebPage", "name": "Link to Sunny Mansfield", "url": f"{site}/link.html",
             "isPartOf": {"@id": f"{site}/#site"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Link to us", f"{site}/link.html")])]
    return shell(cfg, f"Link to Us: Badges for Your Website · {cfg['site_name']}",
                 "Free \u201cFeatured on Sunny Mansfield\u201d badges and links for Mansfield and Richland County businesses, schools "
                 "and groups. Copy the code, paste it on your site and help neighbors find good news.", f"{site}/link.html", inner, stories, data=data)


def render_contact(cfg, stories):
    """contact.html: one place for every way to reach the editors."""
    site = cfg["site_url"].rstrip("/")
    mail = cfg["submit_email"]
    email = f'<a class="link" href="mailto:{e(mail)}">{e(mail)}</a>'
    fb = (f'<li><b>Facebook.</b> Message us on our <a class="link" href="{e(cfg["facebook_page"])}" target="_blank" rel="noopener">'
          f'Facebook Page</a>.</li>') if cfg.get("facebook_page") else ""
    ads = (f'<a class="link" href="{e(site)}/advertise.html">See ad spots and prices</a>, or email' if ads_open(cfg) else "Email")
    inner = f"""{page_title("Say hello", "Contact Sunny Mansfield", "Questions, tips, corrections or ideas: we read every message.")}
<section class="wrap legaltext">
<h2 class="hed">Email</h2><p>The fastest way to reach an editor is {email}.</p>
<h2 class="hed">Share good news</h2><p>Have a story, an event, a fundraiser or a business to spotlight? <a class="link" href="{e(site)}/submit.html">Send it with our free form</a>. An editor reviews every post.</p>
<h2 class="hed">Fix or remove a post</h2><p>Spot a mistake, or are you in a post and want it changed or taken down? <a class="link" href="{e(report_link(cfg))}">Tell an editor</a> and we'll fix it fast, usually the same day.</p>
<h2 class="hed">Advertising and sponsorships</h2><p>{ads} {email} with "Advertising" in the subject.</p>
<h2 class="hed">Other ways to reach us</h2><ul>{fb}<li><b>Mail.</b> {e(mailing_address(cfg))}</li></ul>
<p class="hint">Sunny Mansfield is published by Ofgeneration LLC. <a class="link" href="{e(site)}/about.html">About us</a> · <a class="link" href="{e(site)}/privacy.html">Privacy</a> · <a class="link" href="{e(site)}/terms.html">Terms</a></p>
</section>"""
    data = [{"@context": "https://schema.org", "@type": "ContactPage", "name": "Contact Sunny Mansfield", "url": f"{site}/contact.html",
             "about": {"@id": f"{site}/#org"}, "isPartOf": {"@id": f"{site}/#site"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Contact", f"{site}/contact.html")])]
    return shell(cfg, f"Contact Us · {cfg['site_name']}",
                 "Contact the Sunny Mansfield editors: email, mail and Facebook. Share good news, fix or remove a post, or ask about "
                 "advertising in Mansfield and Richland County, Ohio.", f"{site}/contact.html", inner, stories, data=data)


STUDENT_KINDS = [  # story type, line drawing, what it is, its spot in the writer guide
    ("CTE Spotlight", "biz", "A different career-tech program every week: what students learn, build and fix, and how it "
     "connects to jobs right here in Richland County.", "cte-spotlight"),
    ("Yearbook Throwback", "seniors", "Pages from past yearbooks: what school looked like then, who was in the photos and "
     "what's changed since.", "yearbook-throwback"),
    ("Athlete's View", "sports", "Games, practices and seasons told by the athletes who play them. The moments the "
     "scoreboard doesn't show.", "athletes-view"),
    ("School News", "good", "Clubs, band, theater, art shows, service projects, awards and the teachers who go above and beyond.",
     "school-news"),
]


CTE_CLUSTERS = ["Health Science", "Business", "Sales and Marketing", "Finance", "Information Technology",
                "Science, Technology, Engineering and Math (STEM)", "Manufacturing", "Transportation and Logistics",
                "Hospitality and Tourism", "Government", "Law and Public Safety", "Agriculture", "Human Services",
                "Construction", "Education and Training", "Arts, Audio/Visual Technology and Communications"]
CLUSTER_HTML = ('<p><b>The 16 career clusters.</b> Pick the one your program fits, and work through them over the year:</p>'
                '<ol class="clusters">' + "".join(f"<li>{e(c)}</li>" for c in CTE_CLUSTERS) + "</ol>")


def render_students(cfg, stories):
    """students.html: Student Voices, stories written by Richland County students, with a way in for new writers."""
    site = cfg["site_url"].rstrip("/")
    kinds = "".join(f"""<article class="card role"><span class="art sm"><svg viewBox="0 0 100 100" aria-hidden="true">{ART[a]}</svg></span>
<h3 class="hed">{e(k)}</h3><p class="dek">{e(d)}</p><a class="link" href="{e(site)}/write.html#{anchor}">How to write one</a></article>"""
                    for k, a, d, anchor in STUDENT_KINDS)
    mine = [s for s in stories if s["section"] == "students"]
    grid = "".join(card(cfg, s) for s in mine) or first_post(cfg, "students", block=True)
    inner = f"""{page_title("Written by students", "Student Voices", "Stories by Richland County students: the programs, people, games and memories that make our schools great.")}
<section class="wrap latest"><h2 class="label">What students write</h2><div class="grid four">{kinds}</div></section>
<section class="wrap latest"><h2 class="label">Latest from students</h2><div class="grid">{grid}</div></section>
<section class="wrap civic">
<div class="box" id="write"><span class="caps kicker">Students</span><h2 class="hed">Write for Student Voices</h2>
<ol class="steps">
<li><span class="n">1</span><span><b>Read the guide.</b> Five minutes, with a fill-in-the-blank template and a checklist.</span></li>
<li><span class="n">2</span><span><b>Write your story.</b> 150 to 300 words in your own words, plus one good photo.</span></li>
<li><span class="n">3</span><span><b>Send it.</b> No account needed. An editor reads it and it goes up with your name on it.</span></li>
</ol>
<div class="share"><a class="btn solid" href="{e(site)}/write.html">Student writer guide</a><a class="textbtn" href="{e(site)}/send-a-story.html">How to send a story</a></div></div>
<div class="box" id="interns"><span class="caps kicker">Student interns</span><h2 class="hed">Run Student Voices at your school</h2>
<p>Interns are the point of contact for their school. They plan the week's stories with their advisor, help new writers, check each
story before it's sent and share the links once they're live. It's real editing experience for your resume and college applications.</p>
<div class="share"><a class="btn solid" href="{e(site)}/rules.html#apply">Apply to be an intern</a><a class="textbtn" href="{e(site)}/write.html#interns">What interns do</a></div></div>
</section>"""
    about = "Stories written by Richland County, Ohio students: CTE program spotlights, yearbook throwbacks, athletes' own game stories and school news."
    data = [{"@context": "https://schema.org", "@type": "CollectionPage", "name": "Student Voices", "url": f"{site}/students.html",
             "description": about, "isPartOf": {"@id": f"{site}/#site"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Student Voices", f"{site}/students.html")])]
    return shell(cfg, f"Student Voices: Stories by Richland County Students · {cfg['site_name']}", about,
                 f"{site}/students.html", inner, stories, data=data)


def render_write_guide(cfg, stories):
    """write.html: the student writer guide. Plain steps a high schooler can follow from idea to published story."""
    site = cfg["site_url"].rstrip("/")
    mail = cfg["submit_email"]
    email = f'<a class="link" href="mailto:{e(mail)}">{e(mail)}</a>'
    send = f'<a class="link" href="{e(site)}/submit.html#student">the submit form</a>'
    steps = [
        ("Pick your story.", f'Choose one of the <a class="link" href="#story-types">four story types</a> below. Check with your '
         "intern or advisor first so two people don't write the same story."),
        ("Report it.", "Go see it in person. Talk to at least two people. Write down each person's full name and their grade or "
         "job title, and ask how to spell it. Ask: “Can I quote you and use your photo?” Take your photos."),
        ("Write it.", f'Use the <a class="link" href="#template">fill-in-the-blank template</a>. 150 to 300 words, in your own words.'),
        ("Check it.", f'Go through the <a class="link" href="#checklist">checklist</a>, then have your intern or advisor read it.'),
        ("Send it.", f"Open {send}. Student Voices is already picked. Choose your story type, type your headline, paste your story, "
         "add one photo, fill in your school and name, check the \u201cI agree\u201d box and press <b>Send for review</b>. "
         f'No account needed. <a class="link" href="{e(site)}/send-a-story.html">See it in pictures</a>.'),
        ("Share it.", "An editor reads it, usually within a day, and it goes up on its own page with your name and a Share button. "
         "Send the link to your family and post it."),
    ]
    step_items = "".join(f'<li><span class="n">{i}</span><span><b>{a}</b> {b}</span></li>' for i, (a, b) in enumerate(steps, 1))
    kinds = {
        "cte-spotlight": ("CTE Spotlight", "One program a week. Show the community what students learn and make. "
                          "Rotate through the career clusters below so every program gets its turn.", [
            "What is the program called, and what do students learn?",
            "What are students building, fixing or making right now?",
            "Ask a student: why did you pick this program, and what's your favorite project?",
            "Ask the teacher: what do you want the community to know?",
            "What certifications, competitions or jobs does it lead to in Richland County?",
            "Photos: students working with their hands, safety gear on.",
        ]),
        "yearbook-throwback": ("Yearbook Throwback", "One page or photo from a past yearbook, then and now.", [
            "Name the school and the year, like “from the 1994 yearbook.”",
            "What was happening at school and around town that year?",
            "What's the same today, and what's changed?",
            "If you can, find someone from that year (a teacher, alum or family member) and ask what they remember.",
            "Photo: a clear, flat photo of the page with no glare. Only share pages your school says are OK.",
            "Keep it kind: no jokes about anyone's hair, clothes or looks.",
        ]),
        "athletes-view": ("Athlete's View", "Written by an athlete, in your own voice (“I” and “we”).", [
            "Pick one game, practice, moment or teammate.",
            "Give the facts: the sport, the teams, the date, the place and the final score.",
            "What did it feel like? What happened that the crowd didn't see?",
            "Who do you want to thank: coaches, teammates, parents, the student section?",
            "Keep it positive about the other team, the officials and your coaches. No trash talk.",
        ]),
        "school-news": ("School News", "Anything good happening at your school.", [
            "Clubs, band, choir, theater, art shows, service projects, awards, or a teacher or staff member who goes above and beyond.",
            "Answer who, what, when, where and why it matters.",
            "Include at least one quote.",
        ]),
    }
    kind_html = "".join(f'<h3 id="{k}">{e(t)}</h3><p>{e(d)}</p><ul>' + "".join(f"<li>{e(x)}</li>" for x in items) + "</ul>"
                        + (CLUSTER_HTML if k == "cte-spotlight" else "") for k, (t, d, items) in kinds.items())
    check = [
        "It's true, kind and about Richland County.",
        "Every name is spelled right, with a grade or job title.",
        "There's at least one quote, and the person said you could use it.",
        "It's all in your own words. Nothing copied from another website or article.",
        "It's 150 to 300 words, with a blank line between paragraphs.",
        "Everyone in your photo said OK, and a parent said OK for anyone under 18. Ask your advisor to make sure no one pictured "
        "is on your school's “no photos” list.",
        "There are no phone numbers, emails or home addresses in it.",
        "Your intern or advisor read it.",
    ]
    inner = f"""{page_title("Let's write!", "Student writer guide", "Everything you need to write for Sunny Mansfield, in six easy steps. It takes about five minutes to read.")}
<section class="wrap legaltext guide">
<div class="tmpl jump"><b>Quick links</b>
<ul><li><a class="link" href="{e(site)}/submit.html#student">Send a story</a> (no account needed)</li>
<li><a class="link" href="{e(site)}/send-a-story.html">How to send a story, in pictures</a></li>
<li><a class="link" href="{e(site)}/students.html">See Student Voices</a></li>
<li><a class="link" href="{e(site)}/rules.html#apply">Apply to be a verified writer or intern</a></li>
<li><a class="link" href="{e(site)}/rules.html#rules">The Sunny rules</a></li>
<li>Questions: {email}</li></ul></div>
<h2 class="hed" id="steps">Six steps from idea to published</h2>
<ol class="steps">{step_items}</ol>
<h2 class="hed" id="story-types">The four story types</h2>
<p>Pick the one that fits. Each comes with the questions to ask.</p>
{kind_html}
<h2 class="hed" id="template">Fill-in-the-blank template</h2>
<p>Copy this, fill in the brackets, then make it sound like you.</p>
<div class="tmpl">
<p><b>Headline:</b> [Who] [does what]. Under 12 words, like “[School] [program] students [build, win, open or raise something].”</p>
<p><b>Paragraph 1, the opener:</b> Who did what, where and when, in one or two sentences.</p>
<p><b>Paragraph 2, the details:</b> What it looks like, how it works and why it matters.</p>
<p><b>Paragraph 3, a quote:</b> “[Their exact words],” said [full name], a [grade or job title] at [school].</p>
<p><b>Paragraph 4, what's next:</b> What happens next, or how people can see it, help or join.</p>
<p><b>Photo credit:</b> Photo by [name].</p>
</div>
<h2 class="hed" id="checklist">Before you press Send</h2>
<ul class="checks">{"".join(f"<li>{e(x)}</li>" for x in check)}</ul>
<h2 class="hed" id="photos">Photo tips</h2>
<ul><li>Hold your phone sideways.</li>
<li>Get close. Faces and hands at work beat a wide shot of a room.</li>
<li>Shoot near a window or outside, and turn off the flash.</li>
<li>One great photo beats five OK ones. JPG or PNG under 6 MB. The form removes hidden location data for you.</li>
<li>Only use photos you took or have permission to use, and say who took it.</li></ul>
<h2 class="hed" id="headlines">Headline tips</h2>
<ul><li>Say who did what, in under 12 words.</li>
<li>Use an action word: builds, wins, opens, raises, celebrates.</li>
<li>Skip “amazing,” “awesome” and ALL CAPS.</li></ul>
<h2 class="hed" id="interns">For student interns</h2>
<p>Interns keep the stories coming from their school and are the point of contact for Sunny Mansfield. A simple week:</p>
<ul><li><b>Monday:</b> plan the week's stories with your advisor. Aim for one CTE Spotlight every week, plus anything else that's happening.</li>
<li><b>Midweek:</b> check in with your writers and point new ones to this guide.</li>
<li><b>Before sending:</b> read each story against the checklist and make sure every photo has an OK.</li>
<li><b>Friday:</b> make sure the week's stories are sent, then share the links once they're up.</li>
<li><b>New writers:</b> they can send stories right away. Email their names to {email} so we know to watch for them.</li></ul>
<h2 class="hed" id="verified">Writing every week? Get verified</h2>
<p>Verified writers' stories go live on their own, without waiting for an editor. <a class="link" href="{e(site)}/rules.html#apply">Apply here</a>
and choose <b>Student reporter</b> or <b>Student intern</b>. Put your school and grade in your application. If you're under 18,
add a parent or guardian's name and email. Use your Google email (a school Google account works too). Once an editor verifies you, tap <b>Continue with Google</b> at the top of the submit form and your stories go live on their own.</p>
<h2 class="hed" id="advisors">For teachers and advisors</h2>
<ul><li>Every story is read by an editor before it goes up, unless the writer has been verified.</li>
<li>We need a parent or guardian's OK for any writer, or anyone pictured, under 18.</li>
<li>You can ask us to fix or take down any post at any time by emailing {email} or using
“Report or remove a post” at the bottom of any page. We usually act the same day.</li>
<li>See everything students have written on <a class="link" href="{e(site)}/students.html">Student Voices</a>.</li></ul>
<h2 class="hed" id="faq">Questions</h2>
<p><b>How long until my story is up?</b> An editor reads it, usually within a day. Verified writers go live in about 20 minutes.</p>
<p><b>Is my email public?</b> Never. Only editors see it.</p>
<p><b>What shows with my story?</b> Your name the way you typed it, your role, your school and class year, the date, your photo and your words.</p>
<p><b>I made a mistake.</b> Email {email} or use “Report or remove a post” and we'll fix it.</p>
<p><b>My idea isn't on the list.</b> Send it anyway as School News.</p>
<div class="share"><a class="btn solid" href="{e(site)}/submit.html#student">Send your story</a><a class="textbtn" href="{e(site)}/students.html">See Student Voices</a></div>
</section>"""
    desc = ("How Richland County students write for Sunny Mansfield: six easy steps, four story types (CTE Spotlight, Yearbook "
            "Throwback, Athlete's View, School News), a fill-in-the-blank template and a checklist.")
    data = [{"@context": "https://schema.org", "@type": "WebPage", "name": "Student writer guide", "url": f"{site}/write.html",
             "description": desc, "isPartOf": {"@id": f"{site}/#site"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Student Voices", f"{site}/students.html"),
                         ("Student writer guide", f"{site}/write.html")])]
    return shell(cfg, f"Student Writer Guide: Write for Sunny Mansfield", desc, f"{site}/write.html", inner, stories, data=data)


PICTURE_STEPS = [  # assets/guide/step-N.jpg, captured from the real form
    "Open the student writer guide and tap <b>Send a story</b>.",
    "Or, on the Submit page, tap <b>Write a story</b> on the Student Voices card.",
    "<b>Student Voices</b> is already picked. Type your headline and paste your story. Leave a blank line between paragraphs.",
    "Add one photo, pick your <b>story type</b>, and type your <b>school</b> and class year.",
    "Under 18? Choose <b>Yes</b> and add a parent or guardian's name. Add the teacher or advisor who read it. Only editors see these.",
    "Type your name the way it should appear, choose <b>Student reporter</b>, add your email, check <b>I agree</b> and press <b>Send for review</b>.",
    "You'll see <b>Got it.</b> Your story is in the review queue. An editor reads it, usually within a day.",
    "Once it's approved, your story gets its own page with your name, school and a Share button. Send the link to family and friends.",
]


def render_send_pictures(cfg, stories):
    """send-a-story.html: the submit form, step by step, in screenshots. For students, interns and advisors."""
    site = cfg["site_url"].rstrip("/")
    figs = "".join(f'<figure class="picstep"><figcaption><span class="n">{i}</span>{t}</figcaption>'
                   f'<img src="/assets/guide/step-{i}.jpg" alt="Step {i}" width="390" loading="{"eager" if i < 3 else "lazy"}"></figure>'
                   for i, t in enumerate(PICTURE_STEPS, 1))
    inner = f"""{page_title("Step by step", "How to send a story", "Sending a Student Voices story takes about two minutes. Here's every step, in pictures.")}
<section class="wrap"><div class="picsteps">{figs}</div>
<div class="share picshare"><a class="btn solid" href="{e(site)}/submit.html#student">Send your story</a><a class="textbtn" href="{e(site)}/write.html">Student writer guide</a></div></section>"""
    desc = "How Richland County students send a story to Sunny Mansfield's Student Voices, step by step with pictures of the form."
    data = [{"@context": "https://schema.org", "@type": "WebPage", "name": "How to send a story", "url": f"{site}/send-a-story.html",
             "description": desc, "isPartOf": {"@id": f"{site}/#site"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Student Voices", f"{site}/students.html"),
                         ("How to send a story", f"{site}/send-a-story.html")])]
    return shell(cfg, f"How to Send a Student Voices Story, Step by Step · {cfg['site_name']}", desc,
                 f"{site}/send-a-story.html", inner, stories, data=data)


def render_legal(cfg, stories, kind):
    site = cfg["site_url"].rstrip("/")
    title, desc, parts = LEGAL[kind]
    email = f'<a class="link" href="mailto:{e(cfg["submit_email"])}">{e(cfg["submit_email"])}</a>'
    if kind == "privacy" and (cfg.get("google_tag") or adsense_pub(cfg)):
        what = ("Google's measurement and advertising cookies, described below," if adsense_pub(cfg)
                else "Google's measurement tag, described below,")
        parts = [(h, t.replace("We don't use tracking cookies, ads trackers or analytics.",
                               f"We use {what} and no other trackers.")) for h, t in parts]
        extra = ([("Google ads and measurement", GOOGLE_PRIVACY)] if cfg.get("google_tag") else []) + \
                ([("Ads on this site", ADSENSE_PRIVACY)] if adsense_pub(cfg) else [])
        parts[2:2] = extra
    if kind == "privacy" and backend_on(cfg):
        parts = list(parts)
        parts[2:2] = [("Our visit counter", COUNTER_PRIVACY)] + ([("Good news alerts", PUSH_PRIVACY)] if push.enabled(cfg) else [])
    parts = list(parts) + [("Contact us", "Email {email}, or write to us at {address}.")]
    body = "".join(f'<h2 class="hed">{e(h)}</h2><p>{e(t).replace("{address}", mailing_address(cfg)).replace("{email}", email)}</p>'
                   for h, t in parts)
    inner = f"""{page_title("The fine print", title, desc)}
<section class="wrap legaltext">{body}<p class="hint">Last updated December 2, 2026.</p></section>"""
    return shell(cfg, f"{title} · {cfg['site_name']}", desc, f"{site}/{kind}.html", inner, stories)


def giveaway_cfg(cfg):
    """The newsletter giveaway from config (newsletter.giveaway: prize, starts, ends, draw_by, live).
    This keeps the rules page up; use giveaway_open() for anything that asks people to enter."""
    g = (cfg.get("newsletter") or {}).get("giveaway") or {}
    return g if g.get("live") and g.get("prize") and g.get("ends") else None


def giveaway_open(cfg):
    """The giveaway, but only while people can still enter (through its end date, Eastern). After that the
    "Enter free" boxes and pop-up switch back to the plain newsletter versions on their own (December 2026)."""
    g = giveaway_cfg(cfg)
    return g if g and g["ends"] >= eastern().strftime("%Y-%m-%d") else None


def render_giveaway(cfg, stories):
    """Official rules for the newsletter giveaway. Entering = being subscribed to the free weekly email."""
    g = giveaway_cfg(cfg)
    site = cfg["site_url"].rstrip("/")
    nl = ((cfg.get("newsletter") or {}).get("page") or "").rstrip("/")
    join = f"{nl}/subscribe?utm_source=site&utm_medium=giveaway&utm_campaign=giveaway-rules"
    day = lambda d: datetime.strptime(d, "%Y-%m-%d").strftime("%B %-d, %Y")
    starts, ends = day(g.get("starts") or g["ends"]), day(g["ends"])
    draw = day(g.get("draw_by") or g["ends"])
    sponsor = mailing_address(cfg)
    email = f'<a class="link" href="mailto:{e(cfg["submit_email"])}">{e(cfg["submit_email"])}</a>'
    rules = [
        ("No purchase necessary", "No purchase or payment of any kind is needed to enter or win. Buying anything does not improve your chances."),
        ("Sponsor", f"The giveaway is run by Sunny Mansfield's publisher, {sponsor}. Facebook and Meta do not sponsor, endorse or run it."),
        ("Who can enter", "Legal residents of Ohio who are 18 or older. Employees and owners of Ofgeneration, LLC and their households can't win. Void where prohibited."),
        ("How to enter", f"Be subscribed to the free Sunny Mansfield Weekly email at 11:59 PM Eastern on {ends}. Sign up free at any time from {starts} to then; people who were already subscribed are entered too. One entry per person, whatever the number of email addresses."),
        ("The prize", f"One winner gets {g['prize']} (approximate value $50). No cash substitute unless the prize can't be delivered as described. Taxes, if any, are the winner's."),
        ("Picking the winner", f"One winner is picked at random from all eligible subscribers by {draw}. Odds depend on how many people enter."),
        ("Telling the winner", "We email the winner at the address they subscribed with. If they don't reply within 7 days, or aren't eligible, we pick another winner at random. With the winner's OK we may share their first name and town."),
        ("Your email", "We use your email to send the Weekly and to contact you if you win. You can unsubscribe at any time with one click; you stay entered only while you're subscribed. See our privacy policy."),
        ("The fine print", "We may cancel or change the giveaway if something outside our control stops it from running fairly, and we'll say so on this page. Questions: email {email}."),
    ]
    body = "".join(f'<h2 class="hed">{e(h)}</h2><p>{e(t).replace("{email}", email)}</p>' for h, t in rules)
    inner = f"""{page_title("Win a gift card", "Sunny Mansfield giveaway rules", f"Subscribe free to the Sunny Mansfield Weekly by {ends} for a chance to win {g['prize']}.")}
<section class="wrap legaltext"><div class="share"><a class="btn solid" href="{e(join)}">Subscribe free to enter</a></div>{body}</section>"""
    return shell(cfg, f"Win {g['prize']} · {cfg['site_name']}",
                 f"Subscribe free to the Sunny Mansfield Weekly by {ends} for a chance to win. Every subscriber is entered. Official rules inside.",
                 f"{site}/giveaway.html", inner, stories, image=f"{site}/giveaway-share.jpg")


def biz_card(cfg, b):
    img = (f'<img src="{e(b["image"])}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">' if b.get("image")
           else f'<span class="art"><svg viewBox="0 0 100 100" aria-hidden="true">{ART["biz"]}</svg></span>')
    return (f'<article class="card"><a class="photo" href="{e(biz_url(cfg, b))}" tabindex="-1" aria-hidden="true">{img}</a>'
            f'<span class="caps kicker">{e(b.get("neighborhood") or "Richland County")}</span>'
            f'<h3 class="hed"><a href="{e(biz_url(cfg, b))}">{e(b["name"])}</a></h3><p class="dek">{e(b["what"])}</p>'
            f'<div class="share"><a class="btn fb" href="{e(fb_share(biz_url(cfg, b)))}" target="_blank" rel="noopener">{FB_ICON}Share</a>'
            f'<a class="textbtn" href="{e(biz_url(cfg, b))}">See their page</a></div></article>')


def render_businesses(cfg, businesses, stories):
    site = cfg["site_url"].rstrip("/")
    cards = "".join(biz_card(cfg, b) for b in businesses)
    feat = featured_card(cfg, slide=False)
    feat = f'<section class="wrap latest" style="margin-top:32px"><h2 class="label">Featured business</h2><div class="grid">{feat}</div></section>' if feat else ""
    price = AD_SPOT["A8"]["price"].split(" or ")[0]
    if not ads_for(cfg, "A8"):  # unsold: one quiet line on how to get it, on this page only
        feat += (f'<section class="wrap"><p class="note">Want your business featured at the top of this page and first in the front page\'s '
                 f'Local Business shelf? It\'s {e(price)}, marked Sponsored. Email <a class="link" href="mailto:{e(cfg.get("submit_email") or "hello@sunnymansfield.com")}'
                 f'?subject=Featured%20business">{e(cfg.get("submit_email") or "hello@sunnymansfield.com")}</a>.</p></section>')
    inner = f"""{page_title("Shop local", "Business spotlights", "Every Richland County business can have a free page here. Share your favorites, and tell them you saw them on Sunny Mansfield.")}
<section class="wrap"><p class="note">Money spent at a local shop stays in Richland County: it pays neighbors' wages, sponsors Little League
teams and keeps Main Street lights on. These spotlights are free, written with the owners, and never paid placements. Know a business
that deserves one? <a class="link" href="{e(site)}/submit.html#spotlight">Tell us about it</a>.</p></section>
{feat}
<section class="wrap latest"><div class="grid">{cards}</div>
<div class="more-row"><a class="btn solid" href="{e(site)}/submit.html#spotlight">Spotlight your business</a></div></section>"""
    return shell(cfg, f"Local Business Spotlights in Mansfield, Ohio · {cfg['site_name']}",
                 "Free spotlights for local shops, restaurants and services in Mansfield and Richland County, Ohio. "
                 "Find a new favorite and support your neighbors.",
                 f"{site}/businesses.html", inner, stories, data=hub_data(cfg, "Business spotlights", "businesses.html"))


def render_business(cfg, b, businesses, stories):
    site = cfg["site_url"].rstrip("/")
    img = (f'<span class="photo"><img src="{e(b["image"])}" alt="{e(b["name"])}" referrerpolicy="no-referrer"></span>'
           if b.get("image") else f'<span class="photo"><span class="art"><svg viewBox="0 0 100 100" aria-hidden="true">{ART["biz"]}</svg></span></span>')
    visit = f'<a class="textbtn" href="{e(b["link"])}" target="_blank" rel="noopener">Visit their website</a>' if b.get("link") else ""
    by = f'<div class="meta"><span>Spotlight by {e(b["by"])}</span></div>' if b.get("by") else ""
    others = "".join(biz_card(cfg, o) for o in [o for o in businesses if o is not b][:3])
    inner = f"""<section class="wrap front" style="grid-template-columns:minmax(0,1fr)"><article class="lead bizhero">{img}
<span class="caps kicker">Business spotlight · {e(b.get("neighborhood") or "Richland County")}</span><h1 class="hed">{e(b["name"])}</h1>
<p class="dek">{e(b["what"])}</p>{by}
<div class="share"><a class="btn fb" href="{e(fb_share(biz_url(cfg, b)))}" target="_blank" rel="noopener">{FB_ICON}Share this business</a>{visit}</div></article></section>
<section class="wrap latest">{f'<h2 class="label">More local businesses</h2><div class="grid">{others}</div>' if others else ""}
<div class="more-row"><a class="btn" href="{e(site)}/businesses.html">See all businesses</a></div></section>
{"" if b.get("sample") else badge_box(cfg, biz_url(cfg, b), "featured", f"Is {e(b['name'])} yours? Add this badge to your website so customers can read your spotlight.")}"""
    image = b["image"] if (b.get("image") or "").startswith("https://") else None
    place = {"@context": "https://schema.org", "@type": "LocalBusiness", "name": b["name"], "description": b["what"],
             "url": b.get("link") or biz_url(cfg, b), "image": image or f"{site}/og.png",
             "address": {"@type": "PostalAddress", "addressLocality": b.get("neighborhood") or "Mansfield",
                         "addressRegion": "OH", "addressCountry": "US"}}
    town = b.get("neighborhood") or "Richland County"
    crumbs = breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Business spotlights", f"{site}/businesses.html"),
                          (b["name"], biz_url(cfg, b))])
    return shell(cfg, f"{b['name']} in {town}, Ohio · Local business spotlight · {cfg['site_name']}",
                 f"{b['name']}, a local business in {town}, Ohio. {b['what']}"[:300], biz_url(cfg, b), inner, stories, image,
                 data=[place, crumbs], index=not b.get("sample"))


SHOP_FIRST = 12  # products shown before the See all button
SHOP_KINDS = [("candle", "Candles"), ("melt", "Wax melts"), ("class", "Classes"), ("other", "More")]


def shop_kind(title, product_type):
    t = f"{title} {product_type}".lower()
    if re.search(r"\b(class|workshop|experience|pour(ing)? party)\b", t):
        return "class"
    if "melt" in t:
        return "melt"
    if "candle" in t:
        return "candle"
    return "other"


def shopify_products(domain):
    """A Shopify store's public catalog (/products.json), newest first. Raises if the store can't be read."""
    _, text = fetch(f"https://{domain}/products.json?limit=250", limit=5_000_000)
    items = []
    for p in json.loads(text).get("products", []):
        variants = p.get("variants") or [{}]
        prices = sorted(float(v.get("price") or 0) for v in variants)
        body = re.sub(r"<[^>]+>", " ", p.get("body_html") or "")
        size = re.search(r"(\d{1,2}(?:\.\d)?)\s*(?:-\s*)?(?:oz|ounce)", f'{p.get("handle", "")} {p.get("title", "")} {body}', re.I)
        imgs = p.get("images") or []
        items.append({"title": p.get("title", "").strip(), "handle": p.get("handle", ""),
                      "kind": shop_kind(p.get("title", ""), p.get("product_type", "")),
                      "size": f"{size.group(1)} oz" if size else "", "price": f"{prices[0]:.2f}",
                      "price_max": f"{prices[-1]:.2f}" if prices[-1] != prices[0] else "",
                      "available": any(v.get("available", True) for v in variants),
                      "image": imgs[0]["src"] if imgs else ""})
    return [x for x in items if x["title"] and x["handle"]]


def load_shops(sample):
    """Shops from shops.json. Shopify stores refresh their products on every build; the saved list is the fallback."""
    path = HERE / "shops.json"
    shops = json.loads(path.read_text()).get("shops", []) if path.exists() else []
    for s in shops:
        s.setdefault("slug", slug(s["name"]))
        s["synced"] = None
        if s.get("shopify") and not sample:
            try:
                live = shopify_products(s["shopify"])
                if live:
                    s["products"], s["synced"] = live, datetime.now(timezone.utc)
            except Exception as exc:
                note(f"Shop Local: couldn't refresh {s['name']} from Shopify ({exc}); using the saved products")
        for p in s.get("products", []):
            p.setdefault("kind", shop_kind(p.get("title", ""), ""))
    return shops


def shop_link(shop, handle=""):
    """Where a Buy button goes: the shop's Collabs/affiliate link when there is one, otherwise the normal store page."""
    if handle and (shop.get("collab_links") or {}).get(handle):
        return shop["collab_links"][handle], True
    if not handle and shop.get("collab_url"):
        return shop["collab_url"], True
    base = shop.get("store_url") or f'https://{shop.get("shopify", "")}'
    url = base.rstrip("/") + (f"/products/{handle}" if handle else "")
    params = (shop.get("link_params") or "").lstrip("?&")
    return (url + ("&" if "?" in url else "?") + params if params else url), bool(params)


def shop_img(src, width=600):
    if "cdn.shopify.com" in src and "width=" not in src:
        src += ("&" if "?" in src else "?") + f"width={width}"
    return src


def shop_price(p):
    fmt = lambda v: f"${float(v):,.2f}".replace(".00", "")
    return fmt(p["price"]) + (f"–{fmt(p['price_max'])}" if p.get("price_max") else "")


def shop_product_card(shop, p):
    url, paid = shop_link(shop, p["handle"])
    rel = "sponsored noopener" if paid else "noopener"
    meta = " · ".join(x for x in [dict(SHOP_KINDS).get(p["kind"], "").rstrip("s") if p["kind"] != "other" else "", p.get("size")] if x)
    img = (f'<img src="{e(shop_img(p["image"]))}" alt="{e(p["title"])}" loading="lazy" decoding="async" referrerpolicy="no-referrer">' if p.get("image")
           else f'<span class="art"><svg viewBox="0 0 100 100" aria-hidden="true">{ART["biz"]}</svg></span>')
    tag = '<span class="sl-tag caps">Sold out</span>' if not p.get("available", True) else ""
    buy = (f'<a class="btn sm solid" href="{e(url)}" target="_blank" rel="{rel}">Buy</a>' if p.get("available", True)
           else f'<a class="btn sm" href="{e(url)}" target="_blank" rel="{rel}">See it</a>')
    return (f'<article class="sl-card{" out" if tag else ""}" data-kind="{e(p["kind"])}"><a class="sl-ph" href="{e(url)}" target="_blank" rel="{rel}" tabindex="-1" aria-hidden="true">{img}{tag}</a>'
            f'<div class="sl-in"><span class="caps sl-shop">{e(shop["name"])}</span><h3 class="hed"><a href="{e(url)}" target="_blank" rel="{rel}">{e(p["title"])}</a></h3>'
            f'{f"<span class=sl-meta>{e(meta)}</span>" if meta else ""}<div class="sl-row"><span class="sl-price">{e(shop_price(p))}</span>{buy}</div></div></article>')


def shop_event(shop, ev):
    try:
        day = datetime.strptime(ev["date"], "%Y-%m-%d")
    except (KeyError, ValueError):
        return ""
    if day.date() < datetime.now(timezone.utc).date() - timedelta(days=1):
        return ""
    url, paid = shop_link(shop, ev.get("handle", ""))
    when = f'{day.strftime("%A, %B")} {day.day}'
    return (f'<div class="sl-event"><div class="sl-date"><span class="caps">{day.strftime("%b")}</span><b>{day.day}</b></div>'
            f'<div><h3 class="hed">{e(ev["title"])}</h3><p>{e(when)} · {e(ev.get("where") or shop["name"])}. {e(ev.get("about", ""))}</p></div>'
            f'<a class="btn sm" href="{e(url)}" target="_blank" rel="{"sponsored noopener" if paid else "noopener"}">Save a seat</a></div>')


def scent_key(title):
    """One key per scent, so the 6 oz and 11 oz candles and the wax melt of the same scent count as one scent."""
    t = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\b(wax melts?|candles?|\d+(\.\d)?\s*(oz|ounce)s?)\b", "", t)
    return re.sub(r"[^a-z]", "", t)


def shop_scents(shop):
    """A shop's scents, each with every product that comes in it (candles first, biggest last), in a fixed order."""
    groups = {}
    for p in shop.get("products", []):
        if p["kind"] in ("candle", "melt") and p.get("available", True) and scent_key(p["title"]):
            groups.setdefault(scent_key(p["title"]), []).append(p)
    out = []
    for k in sorted(groups):
        items = sorted(groups[k], key=lambda p: (p["kind"] != "candle", float(p.get("price") or 0)))
        name = re.sub(r"\s*\b(wax melts?|candles?)\b\s*", " ", next((p["title"] for p in items if p["kind"] == "candle"), items[0]["title"]), flags=re.I).strip()
        out.append({"key": k, "name": name, "items": items, "image": next((p["image"] for p in items if p.get("image")), ""),
                    "note": (shop.get("scent_notes") or {}).get(k, "")})
    return out


def scent_of_the_day(shops, day=None):
    """One scent a day from the featured shop, the same on the site and on Facebook. Goes through every scent
    before repeating, and only picks scents that are in stock today."""
    shop = next((s for s in sorted(shops, key=lambda s: not s.get("featured")) if shop_scents(s)), None)
    if not shop:
        return None
    scents = shop_scents(shop)
    day = day or eastern().date()
    pick = scents[day.toordinal() % len(scents)]
    nxt = scents[(day.toordinal() + 1) % len(scents)]
    return {**pick, "shop": shop, "tomorrow": nxt["name"] if nxt is not pick else "", "count": len(scents),
            "url": shop_link(shop, pick["items"][0]["handle"])[0], "page": f'shop.html#scent-of-the-day'}


def scent_for_post(shops, day):
    """The day's scent, flattened for the Facebook post in posts.py."""
    sc = scent_of_the_day(shops, day)
    if not sc:
        return None
    shop = sc["shop"]
    return {"name": sc["name"], "note": sc["note"], "image": sc["image"], "options": scent_options(sc), "url": sc["url"],
            "shop": shop["name"], "maker_line": shop.get("maker_line", ""), "count": sc["count"]}


def scent_options(sc):
    """'6 oz candle $24.98 · 11 oz candle $34.98 · Wax melt $10'"""
    return " · ".join(f'{(p.get("size") + " candle") if p["kind"] == "candle" and p.get("size") else ("Candle" if p["kind"] == "candle" else "Wax melt")} {shop_price(p)}'
                      for p in sc["items"])


def scent_block(cfg, sc, front=False):
    """Scent of the day: the scent's photo, a few honest lines about it, and a Buy button for each size it comes in."""
    if not sc:
        return ""
    site = cfg["site_url"].rstrip("/")
    shop = sc["shop"]
    paid = any(shop_link(shop, p["handle"])[1] for p in sc["items"])
    rel = "sponsored noopener" if paid else "noopener"
    buys = "".join(f'<a class="btn sm{" solid" if i == 0 else ""}" href="{e(shop_link(shop, p["handle"])[0])}" target="_blank" rel="{rel}">'
                   f'{e(("Candle " + p["size"]) if p["kind"] == "candle" and p.get("size") else ("Candle" if p["kind"] == "candle" else "Wax melt"))} · {e(shop_price(p))}</a>'
                   for i, p in enumerate(sc["items"]))
    who = f'From <b>{e(shop["name"])}</b>' + (f', {e(shop["maker_line"])}.' if shop.get("maker_line") else ".")
    img = (f'<a class="sod-ph" href="{e(sc["url"])}" target="_blank" rel="{rel}" tabindex="-1" aria-hidden="true">'
           f'<img src="{e(shop_img(sc["image"], 700))}" alt="{e(sc["name"])} by {e(shop["name"])}" loading="lazy" decoding="async" referrerpolicy="no-referrer"></a>') if sc.get("image") else ""
    more = (f'<a class="link" href="{e(site)}/shop.html#{e(shop["slug"])}">See all {e(shop["name"])}\'s scents</a>' if front
            else (f'<span class="sod-next">Tomorrow: {e(sc["tomorrow"])}</span>' if sc.get("tomorrow") else ""))
    script = "Shop local!" if front else "Today's pick"
    dek = f'<p class="dek">{e(sc["note"])}</p>' if sc.get("note") else ""
    return (f'<section class="wrap sod-wrap" id="scent-of-the-day"><h2 class="label">Scent of the day</h2><article class="sod">{img}'
            f'<div class="sod-body"><span class="script">{e(script)}</span>'
            f'<h3 class="retro sm"><a href="{e(sc["url"])}" target="_blank" rel="{rel}">{e(sc["name"])}</a></h3>{dek}'
            f'<p class="sod-who">{who}</p><div class="sod-buy">{buys}</div>'
            f'<p class="sod-foot">A new scent every day, {sc["count"]} in all. {more}</p></div></article></section>')




def load_merch():
    """Our own merch (merch.json): the Mansfield Supply Co. x Sunny Mansfield block on shop.html."""
    path = HERE / "merch.json"
    m = json.loads(path.read_text()) if path.exists() else {}
    m["products"] = [x for x in m.get("products", []) if x.get("image") and x.get("price")]  # no photo or price, no listing
    return m


def merch_block(cfg, m):
    """Mansfield Supply Co. x Sunny Mansfield: our own merch, at the top of shop.html. Buttons link to the store only once it's live."""
    if not m.get("products"):
        return ""
    site = cfg["site_url"].rstrip("/")
    live = bool(m.get("live"))
    cards = "".join(
        f'''<article class="mc-card"><a class="mc-ph"{f' href="{e(x["url"])}" target="_blank" rel="noopener"' if live else ""}><img src="{e(x["image"])}" alt="{e(x.get("alt") or x["name"])}" loading="lazy" width="900" height="1125"></a>
<div class="mc-in"><h3 class="hed">{e(x["name"])}</h3><p class="mc-meta">{e(x.get("detail", ""))}</p>
<div class="mc-row"><span class="mc-price">${float(x["price"]):,.2f}</span>{f'<a class="btn solid" href="{e(x["url"])}" target="_blank" rel="noopener">Shop now</a>' if live else '<span class="btn mc-soon" aria-disabled="true">Opening soon</span>'}</div></div></article>'''
        for x in m["products"])
    lines = "".join(f"<p>{e(t)}</p>" for t in m.get("lines", []))
    return f'''<section class="wrap mc" id="merch"><div class="mc-in-wrap">
<div class="mc-head">{f'<img class="mc-logo" src="{e(m["logo"])}" alt="Mansfield Supply Co." width="900" height="402">' if m.get("logo") else ""}
<span class="caps mc-x">× Sunny Mansfield</span>{f'<h2 class="mc-hl">{e(m["headline"])}</h2>' if m.get("headline") else ""}<div class="mc-lines">{lines}</div><p class="caps mc-sign">{e(m.get("sign_off", ""))}</p>
<div class="share">{f'<a class="btn solid" href="{e(m["store_url"])}" target="_blank" rel="noopener">Visit Mansfield Supply Co.</a>' if live else ""}<a class="btn fb" href="{e(fb_share(f"{site}/shop.html#merch"))}" target="_blank" rel="noopener">{FB_ICON}Share</a></div></div>
<div class="mc-car"><div class="mc-grid" tabindex="0" aria-label="Mansfield Supply Co. products">{cards}</div>
<button class="mc-nav prev" type="button" aria-label="Previous">&#8249;</button><button class="mc-nav next" type="button" aria-label="Next">&#8250;</button></div></div>
<p class="mc-note">Printed to order and shipped by our print partner. Checkout happens on the Mansfield Supply Co. store.</p></section>'''


def render_shop(cfg, shops, stories):
    site = cfg["site_url"].rstrip("/")
    blocks, any_paid = [], False
    for shop in sorted(shops, key=lambda s: not s.get("featured")):
        goods = [p for p in shop.get("products", []) if p["kind"] != "class"]
        goods.sort(key=lambda p: (not p.get("available", True), ["candle", "melt", "other"].index(p["kind"]) if p["kind"] in ("candle", "melt", "other") else 3))
        any_paid = any_paid or bool(shop.get("collab_url") or shop.get("collab_links") or shop.get("link_params"))
        visit, paid = shop_link(shop)
        kinds = [(k, label, sum(1 for p in goods if p["kind"] == k)) for k, label in SHOP_KINDS if k != "class"]
        kinds = [x for x in kinds if x[2]]
        chips = ("" if len(kinds) < 2 else f'<div class="sl-chips caps" role="group" aria-label="Show"><button type="button" class="on" data-kind="">All {len(goods)}</button>'
                 + "".join(f'<button type="button" data-kind="{k}">{label} {n}</button>' for k, label, n in kinds) + "</div>")
        synced = (f'Synced from Shopify · {len(goods)} items · updated {shop["synced"].strftime("%B")} {shop["synced"].day}' if shop.get("synced")
                  else f'From their Shopify store · {len(goods)} items')
        img = shop.get("image") or next((p["image"] for p in goods if p.get("image")), "")
        events = "".join(shop_event(shop, ev) for ev in shop.get("events", []))
        blocks.append(f"""<section class="wrap sl-shopblock" id="{e(shop["slug"])}">
<h2 class="label">{"Featured shop" if shop.get("featured") else "Local shop"}</h2>
<article class="sl-feat"><div class="sl-hero"{f' style="background-image:url({e(shop_img(img, 1200))})"' if img else ""}><span class="caps sl-badge">{e(shop.get("badge") or "Made in Ohio")}</span></div>
<div class="sl-body"><span class="caps kicker">{" · ".join(e(x) for x in (shop.get("category") or "Local shop", shop.get("origin"), shop.get("town") or "Ohio") if x)}</span>
<h2 class="hed">{e(shop["name"])}</h2>{f'<p class="sl-tagline">{e(shop["tagline"])}</p>' if shop.get("tagline") else ""}
<p class="dek">{e(shop.get("about", ""))}</p>
<p class="sl-sync"><svg viewBox="0 0 18 20" aria-hidden="true"><path d="M15.4 3.9c0-.1-.1-.2-.2-.2l-1.6-.1-1.2-1.2c-.1-.1-.3-.1-.4 0l-.6.2C11 1.5 10.3.6 9.2.6h-.1C8.8.2 8.4 0 8.1 0 5.5 0 4.3 3.2 3.9 4.9l-1.8.6c-.6.2-.6.2-.6.7L0 17.7l11.3 2.1 6.1-1.3S15.4 4 15.4 3.9z" fill="#5e8e3e"/></svg>{e(synced)}</p>
<div class="share"><a class="btn solid" href="{e(visit)}" target="_blank" rel="{"sponsored noopener" if paid else "noopener"}">Visit the shop</a>
<a class="btn fb" href="{e(fb_share(f"{site}/shop.html#{shop['slug']}"))}" target="_blank" rel="noopener">{FB_ICON}Share</a></div></div></article>
{events}
<h2 class="label sl-label">From {e(shop["name"])}</h2>{chips}
<div class="sl-grid">{"".join(shop_product_card(shop, p).replace('<article class="sl-card', '<article hidden class="sl-card more' if i >= SHOP_FIRST else '<article class="sl-card', 1) for i, p in enumerate(goods))}</div>
{f'<div class="more-row"><button class="btn" type="button" data-sl-all>See all {len(goods)} items</button></div>' if len(goods) > SHOP_FIRST else ""}</section>""")
    note_text = ("Some Buy links are affiliate links: if you buy, the shop may share a small thank-you with Sunny Mansfield, at no extra cost to you."
                 if any_paid else "Sunny Mansfield doesn't take a cut. Every Buy button goes straight to the shop's own checkout.")
    inner = f"""{page_title("Buy from your neighbors!", "Shop local", "Gifts made right here in Ohio, straight from local makers. Tap any item to buy it on the shop's own store, so the money goes to them.")}
{merch_block(cfg, load_merch())}
{scent_block(cfg, scent_of_the_day(shops))}
{"".join(blocks)}
<section class="wrap"><p class="note">{e(note_text)}</p></section>
<section class="wrap sl-join"><div class="candy"><div class="candy-in sl-join-in">
<div><span class="script">Hey, local makers!</span><h2 class="retro sm">Sell on Sunny</h2>
<p>Have a Shopify store? Bring it to Sunny Mansfield readers. It's free to list, and your products stay up to date on their own.</p>
<a class="btn solid" href="{e(site)}/contact.html">Add your shop</a></div>
<ol class="sl-steps"><li><b>Send us your store link.</b> That's all we need to start.</li>
<li><b>Your products show up on their own.</b> New items, prices and sold-out tags update every few minutes.</li>
<li><b>Neighbors buy from you directly.</b> Checkout happens on your own store, so the money goes straight to you.</li></ol>
</div></div></section>"""
    return shell(cfg, f"Shop Local: Gifts from Ohio Makers · {cfg['site_name']}",
                 "Shop gifts from local Ohio makers on Sunny Mansfield. Every Buy button goes straight to the shop's own store.",
                 f"{site}/shop.html", inner, stories, extra=SHOP_JS, data=hub_data(cfg, "Shop local", "shop.html"))


SHOP_JS = """<script>
(function(){var g=document.querySelector('.mc-grid');if(!g)return;var car=g.parentNode,t=null,paused=false;
function step(d){var c=g.querySelector('.mc-card');if(!c)return;var w=c.getBoundingClientRect().width;
if(d>0&&g.scrollLeft+g.clientWidth>=g.scrollWidth-4){g.scrollTo({left:0});return}
if(d<0&&g.scrollLeft<=4){g.scrollTo({left:g.scrollWidth});return}g.scrollBy({left:d*w})}
car.querySelector('.prev').addEventListener('click',function(){step(-1)});car.querySelector('.next').addEventListener('click',function(){step(1)});
['mouseenter','touchstart','focusin'].forEach(function(ev){car.addEventListener(ev,function(){paused=true},{passive:true})});
car.addEventListener('mouseleave',function(){paused=false});
if(!(window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches))t=setInterval(function(){if(!paused&&!document.hidden)step(1)},3500)})();
document.querySelectorAll('.sl-shopblock').forEach(function(sec){
var all=sec.querySelector('[data-sl-all]'),grid=sec.querySelector('.sl-grid');
function show(k){grid.querySelectorAll('.sl-card').forEach(function(c){c.hidden=k?c.getAttribute('data-kind')!==k:(!!all&&c.classList.contains('more'))})}
if(all)all.addEventListener('click',function(){all.parentNode.remove();all=null;show('')});
var g=sec.querySelector('.sl-chips');if(g)g.addEventListener('click',function(ev){var b=ev.target.closest('button');if(!b)return;
g.querySelectorAll('button').forEach(function(x){x.classList.toggle('on',x===b)});var k=b.getAttribute('data-kind');
if(k&&all){all.parentNode.remove();all=null}show(k)})});
</script>"""


def parse_bracket(text):
    """Rounds of games from lines like "Semifinals" and "Madison 3 vs Ontario 1"."""
    rounds = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        sides = re.split(r"\s+vs\.?\s+", line, maxsplit=1, flags=re.I)
        if len(sides) < 2:
            rounds.append({"name": line.rstrip(":"), "games": []})
            continue
        if not rounds:
            rounds.append({"name": "", "games": []})
        game = []
        for side in sides:
            star = "*" in side
            side = side.replace("*", "").strip()
            m = re.fullmatch(r"(.*?)\s+\(?(\d{1,3})\)?", side)
            name, score = (m.group(1), int(m.group(2))) if m else (side, None)
            game.append({"name": name or "TBD", "score": score, "won": star})
        a, b = game
        if not (a["won"] or b["won"]) and a["score"] is not None and b["score"] is not None and a["score"] != b["score"]:
            (a if a["score"] > b["score"] else b)["won"] = True
        rounds[-1]["games"].append(game)
    return [r for r in rounds if r["games"]]


def render_bracket(cfg, b):
    rounds = parse_bracket(b["text"])
    if not rounds:
        return ""
    cols = []
    for r in rounds:
        games = "".join(
            '<div class="game">' + "".join(
                f'<div class="team{" won" if t["won"] else ""}"><span>{e(t["name"])}</span>'
                f'<b>{"" if t["score"] is None else t["score"]}</b></div>' for t in g) + "</div>"
            for g in r["games"])
        cols.append(f'<div class="round"><h4 class="caps">{e(r["name"])}</h4><div class="games">{games}</div></div>')
    last = rounds[-1]["games"]
    champ = next((t["name"] for t in last[0] if t["won"]), "") if len(last) == 1 else ""
    if champ:
        cols.append(f'<div class="round champ"><h4 class="caps">Champion</h4><div class="games"><div class="trophy">'
                    f'<svg viewBox="0 0 100 100" aria-hidden="true">{ART["sports"]}</svg><span class="hed">{e(champ)}</span>'
                    f'</div></div></div>')
    more = f'<a class="link" href="{e(b["link"])}" target="_blank" rel="noopener">Full details</a>' if b.get("link") else ""
    return (f'<article class="bracketbox" id="b-{b["id"]}"><div class="rail-head"><h3 class="hed">{e(b["title"])}</h3>{more}</div>'
            f'<div class="bracket" tabindex="0" style="--rounds:{len(cols)}">{"".join(cols)}</div>'
            f'<span class="caps muted">Updated {ago(b["date"])}</span></article>')


def athlete_card(cfg, s):
    f = s.get("athlete") or {}
    line = " · ".join(x for x in (f.get("Sport"), f.get("School"), f"Class of {f['Class of']}" if f.get("Class of") else "") if x)
    html = card(cfg, s).replace('<article class="card"', '<article class="card slide athlete"', 1)
    return html.replace(kicker(s), f'<span class="caps kicker sport">{e(line)}</span>', 1) if line else html


def render_sports(cfg, stories, brackets):
    site = cfg["site_url"].rstrip("/")
    athletes = [s for s in stories if s.get("athlete") is not None]
    news = [s for s in stories if (s["section"] == "sports" and s.get("athlete") is None)
            or (s.get("student") or {}).get("Story type") == "Athlete's View"]
    add = (f'<a class="slide flyer add" href="{e(site)}/submit.html#athlete"><span class="flyer-img"><span class="plus">+</span></span>'
           f'<span class="hed">Spotlight an athlete</span><span class="dek">Free. Parents, coaches and teammates welcome.</span></a>')
    spot = rail("Athlete spotlights", "".join(athlete_card(cfg, s) for s in athletes) + add, rid="athletes", kind="athletes")
    boxes = "".join(render_bracket(cfg, b) for b in brackets) or (
        '<p class="empty">Tournament brackets show up here during the playoffs. Coaches and boosters can send results to '
        f'<a class="link" href="{e(site)}/submit.html">Submit news</a>.</p>')
    grid = "".join(card(cfg, s) for s in news) or first_post(cfg, "sports", block=True)
    inner = f"""{page_title("Go team!", "Sports", "Wins, personal bests, signing days and the kids who never quit. Richland County athletes, cheered on by their neighbors.")}
{banner(cfg, "A5")}
{spot}
<section class="wrap latest" id="brackets"><h2 class="label">Brackets</h2>{boxes}</section>
<section class="wrap latest"><h2 class="label">Sports news</h2><div class="grid">{grid}</div></section>
<section class="wrap latest"><p class="note" style="text-align:center">Student athletes: tell us about the game from the field. 
<a class="link" href="{e(site)}/write.html#athletes-view">Write an Athlete's View</a></p></section>"""
    return shell(cfg, f"Richland County High School Sports · {cfg['site_name']}",
                 "Richland County, Ohio high school sports: athlete spotlights, signing days, playoff brackets and good sports news "
                 "from Mansfield, Ontario, Lexington, Madison, Clear Fork and more.",
                 f"{site}/sports.html", inner, stories, data=hub_data(cfg, "High school sports", "sports.html"))


PAW = ('<circle cx="30" cy="36" r="8"/><circle cx="46" cy="24" r="8"/><circle cx="64" cy="26" r="8"/><circle cx="76" cy="42" r="8"/>'
       '<path d="M52 46c-12 0-24 14-24 26 0 8 6 12 13 12 5 0 7-3 11-3s6 3 11 3c7 0 13-4 13-12 0-12-12-26-24-26z"/>')


def dog_photo(d, size=500):
    big = (d.get("big") or "").replace("h_1000", f"h_{size}")
    inner = (f'<img src="{e(big or d["image"])}" alt="{e(d["name"])}, an adoptable {e(d["breed"] or "dog")}" loading="lazy" '
             f'referrerpolicy="no-referrer"' + (f' data-thumb="{e(d["image"])}"' if big else "") + '>'
             if d.get("image") else f'<span class="art"><svg viewBox="0 0 100 100" aria-hidden="true">{PAW}</svg></span>')
    return f'<a class="photo" href="{e(d["url"])}" target="_blank" rel="noopener" tabindex="-1" aria-hidden="true">{inner}</a>'


def dog_line(d):
    return " · ".join(x for x in (d.get("age"), d.get("sex"), d.get("breed")) if x)


def dog_card(cfg, d, day=False):
    """An adoptable dog, built like a fundraiser card: photo (with a Dog of the day badge on today's dog), age and sex,
    breed tag, name, a two-line note, Meet link, and Adopt and Share buttons."""
    shelter = (cfg.get("shelter") or {}).get("name", "Richland County Dog Shelter")
    big = (d.get("big") or "").replace("h_1000", "h_600")
    img = (f'<img src="{e(big or d["image"])}" alt="{e(d["name"])}, an adoptable {e(d.get("breed") or "dog")}" loading="lazy" '
           f'referrerpolicy="no-referrer"' + (f' data-thumb="{e(d["image"])}"' if big else "") + '>'
           if d.get("image") else f'<span class="art"><svg viewBox="0 0 100 100" aria-hidden="true">{PAW}</svg></span>')
    badge = ('<span class="goal"><span class="goal-k">Dog of</span><span class="goal-v">the day</span>'
             '<span class="goal-k">Meet me!</span></span>') if day else ""
    url = e(d["url"])
    who = " · ".join(x for x in (d.get("age"), d.get("sex")) if x) or "Adoptable"
    breed = f'<span class="cause">{e(d["breed"])}</span>' if d.get("breed") else ""
    return (f'<article class="slide listing fund dogcard"><a class="photo" href="{url}" target="_blank" rel="noopener" tabindex="-1" aria-hidden="true">{img}{badge}</a>'
            f'<span class="caps kicker">{e(who)}</span>{breed}'
            f'<h3 class="hed"><a href="{url}" target="_blank" rel="noopener">{e(d["name"])}</a></h3>'
            f'<p class="dek">{e(d["name"])} is waiting at the {e(shelter)} for a family.</p>'
            f'<a class="caps more-link" href="{url}" target="_blank" rel="noopener">Meet {e(d["name"])} <span aria-hidden="true">&rsaquo;</span></a>'
            f'<span class="tagline">{e(shelter)}</span>'
            f'<div class="share"><a class="btn solid sm" href="{url}" target="_blank" rel="noopener">Adopt</a>'
            f'<a class="btn fb sm" href="{e(fb_share(d["url"]))}" target="_blank" rel="noopener">{FB_ICON}Share</a></div></article>')


def dogs_in_order(dogs):
    """Today's dog of the day first, then the rest in the shelter's order."""
    d = dog_of_the_day(dogs)
    return ([d] if d else []) + [x for x in dogs if x is not d]


def shelter_note(cfg):
    shelter = cfg.get("shelter") or {}
    link = (f' <a class="link" href="{e(shelter["page"])}" target="_blank" rel="noopener">See the shelter\'s page</a> for visiting hours and how to adopt.'
            if shelter.get("page") else "")
    return (f'<p class="give-note"><svg class="paw" viewBox="0 0 100 100" aria-hidden="true">{PAW}</svg><span><b>Every dog here is at the '
            f'{e(shelter.get("name", "Richland County Dog Shelter"))}.</b> Photos and details come from the shelter\'s adoption listings.{link}</span></p>')


def happy_tails_box(cfg, dogs):
    """The front page's Adopt-a-Paw spot, laid out like the Donate box: the shelter's dogs on a shelf, dog of the day first."""
    site = cfg["site_url"].rstrip("/")
    if not dogs:
        return ""
    cards = "".join(dog_card(cfg, d, day=i == 0) for i, d in enumerate(dogs_in_order(dogs)[:12]))
    return (f'<section class="wrap givebox" id="happy-tails"><div class="rail-head"><h2 class="label">Adopt-a-Paw</h2>'
            f'<a class="link" href="{e(site)}/pets.html">See all</a></div><div class="give"><div class="give-top">'
            f'<div><span class="script">Meet your new best friend!</span><h2 class="retro sm">Adopt a shelter dog</h2>'
            f'<p>A new dog of the day every morning from the Richland County Dog Shelter. Can\'t adopt? A share might reach the right home.</p></div>'
            f'<div class="share"><a class="btn solid sm" href="{e(site)}/pets.html">See all {len(dogs)}</a>'
            f'<a class="btn sm" href="{e(site)}/submit.html">Share an adoption story</a></div></div>'
            + rail("Waiting for a home", cards).replace('class="wrap railbox ', 'class="railbox ')
            + shelter_note(cfg) + '</div></section>')


def series_cta(cfg, key):
    site = cfg["site_url"].rstrip("/")
    label, href, button, examples = FIRST_POST[key]
    return (f'<section class="wrap latest"><p class="note" style="text-align:center">{e(examples)} '
            f'<a class="link" href="{e(site)}/{href}">{e(button)}</a></p></section>')


def series_others(cfg, key):
    site = cfg["site_url"].rstrip("/")
    links = " · ".join(f'<a class="link" href="{e(site)}/{page}">{e(name)}</a>' for k, page, name, _, _ in SERIES if k != key)
    return f'<section class="wrap latest"><p class="note" style="text-align:center">More daily series: {links}</p></section>'


def render_series(cfg, key, items, stories, dogs=()):
    site = cfg["site_url"].rstrip("/")
    _, page, name, script, about = next(x for x in SERIES if x[0] == key)
    grid = "".join(card(cfg, s) for s in items) or first_post(cfg, key, block=True)
    top = ""
    if key == "pets":
        shelter = cfg.get("shelter") or {}
        d = dog_of_the_day(dogs)
        if d:
            top = (f'<section class="wrap latest dogday-wrap"><h2 class="label">Dog of the day</h2><article class="dogday">{dog_photo(d, 900)}'
                   f'<div><span class="caps kicker">{e(dog_line(d))}</span><h3 class="hed"><a href="{e(d["url"])}" target="_blank" rel="noopener">Meet {e(d["name"])}</a></h3>'
                   f'<p class="dek">{e(d["name"])} is waiting at the {e(shelter.get("name", "Richland County Dog Shelter"))} for a family. '
                   f'Share this post and you might help {e(d["name"])} find a home today.</p>'
                   f'<div class="share"><a class="btn solid" href="{e(d["url"])}" target="_blank" rel="noopener">Adopt {e(d["name"])}</a>'
                   f'<a class="btn fb" href="{e(fb_share(d["url"]))}" target="_blank" rel="noopener">{FB_ICON}Share</a></div></div></article></section>')
            top += (f'<section class="wrap givebox"><div class="give"><div class="give-top"><div><span class="script">Neighbors helping dogs</span>'
                    f'<h2 class="retro sm">Waiting for a home ({len(dogs)})</h2></div></div>'
                    f'<div class="grid dogs">{"".join(dog_card(cfg, x) for x in dogs)}</div>{shelter_note(cfg)}</div></section>')
    head_label = "Happy endings and shelter news"
    inner = f"""{page_title(script, e(name), e(about))}
{top}
<section class="wrap latest"><h2 class="label">{head_label}</h2><div class="grid">{grid}</div></section>
{series_cta(cfg, key)}
{series_others(cfg, key)}"""
    data = [{"@context": "https://schema.org", "@type": "CollectionPage", "name": name, "url": f"{site}/{page}",
             "description": about, "isPartOf": {"@id": f"{site}/#site"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), (name, f"{site}/{page}")])]
    return shell(cfg, f"{name} · {cfg['site_name']}", about, f"{site}/{page}", inner, stories, data=data)


def render_fund_page(cfg, f, funds, stories):
    """One fundraiser: the full picture, goal, dates and organizer, Donate and Share, the story formatted like
    the story pages, the before-you-give note and a Report link, with more local causes beside it."""
    site = cfg["site_url"].rstrip("/")
    url = f"{site}{fund_url(f)}"
    img = (f'<div class="event-flyer"><img src="{e(img_src(f["image"]))}" alt="{e(f["title"])}" referrerpolicy="no-referrer"></div>'
           if f.get("image") else "")
    about = format_writeup(f.get("summary") or "") or "<p>Details coming soon.</p>"
    facts = [("Goal", money(f["goal"])) if f.get("goal") else None,
             ("Until", f["day"].strftime("%B %-d, %Y")) if f.get("day") else None,
             ("Where", f"{f.get('town') or 'Richland County'}, Ohio"),
             ("Organized by", f["by"]) if f.get("by") else None]
    facts = "".join(f"<div><dt>{k}</dt><dd>{e(v)}</dd></div>" for k, v in filter(None, facts))
    give = (f'<a class="btn solid" href="{e(f["link"])}" target="_blank" rel="noopener nofollow ugc">Donate</a>' if f.get("link") else "")
    cause = f'<span class="cause">{e(f["cause"])}</span>' if f.get("cause") else ""
    others = [o for o in funds if o is not f][:6]
    rows = "".join(f'<a class="watch-row event-row" href="{e(fund_url(o))}"><span class="w-media">'
                   + (f'<img src="{e(img_src(o["image"]))}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">' if o.get("image") else "")
                   + f'</span><span><span class="caps kicker">{e("Goal " + money(o["goal"]) if o.get("goal") else (o.get("town") or "Richland County"))}</span>'
                   f'<span class="hed">{e(o["title"])}</span></span></a>' for o in others)
    aside = (f'<aside class="watch-aside">{section_head("More local causes")}<div class="watch-list">{rows}</div>'
             f'<a class="explore" href="{e(site)}/fundraisers.html">All fundraisers <span aria-hidden="true">&rsaquo;</span></a></aside>') if rows else ""
    report = f"mailto:{cfg['submit_email']}?subject={urllib.parse.quote('Report fundraiser: ' + f['title'])}"
    inner = f"""<section class="wrap watch-layout event-layout{"" if aside else " solo"}"><article class="watch-main">
<div class="event-top">{img}<header class="watch-head"><a class="caps kicker" href="{e(site)}/fundraisers.html">Donate to local causes</a>{cause}<h1 class="hed">{e(f["title"])}</h1>
<dl class="story-facts event-facts">{facts}</dl>
<div class="share">{give}<a class="btn fb" href="{e(fb_share(url))}" target="_blank" rel="noopener">{FB_ICON}Share on Facebook</a>
<button class="textbtn" type="button" data-copy="{e(url)}">Copy link</button></div></header></div>
<section class="wu-card open" aria-labelledby="fu-h"><h2 class="wu-head" id="fu-h">About this fundraiser</h2><div class="wu-body">{about}</div></section>
<p class="give-note">{SHIELD}<span>{FUND_SHORT} <a class="link" href="{e(site)}/fundraisers.html#before-you-give">Read before you give</a></span></p>
<p class="note story-note">Community post, not verified by us. Raising money for a neighbor? <a class="link" href="{e(site)}/submit.html#fundraiser">Share a fundraiser</a>.
Something wrong? <a class="link" href="{e(report)}">Report this fundraiser</a>.</p>
</article>{aside}</section>"""
    desc = " ".join((f.get("summary") or f["title"]).split())
    desc = desc if len(desc) <= 200 else desc[:197].rsplit(" ", 1)[0] + "\u2026"
    image = f["image"] if (f.get("image") or "").startswith("https://") else None
    title = f"{f['title']}{' · Goal ' + money(f['goal']) if f.get('goal') else ''} · {cfg['site_name']}"
    data = [breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Local fundraisers", f"{site}/fundraisers.html"), (f["title"], url)])]
    return shell(cfg, title, desc, url, inner, stories, image=image, data=data)


def render_fundraisers(cfg, funds, stories):
    site = cfg["site_url"].rstrip("/")
    groups = {}
    for f in funds:
        groups.setdefault(f["cause"].lower() if f["cause"] else "", []).append(f)
    named = [(fs[0]["cause"], fs) for k, fs in groups.items() if k and len(fs) > 1]
    rest = [f for f in funds if not f["cause"] or len(groups[f["cause"].lower()]) < 2]
    blocks = "".join(f'<section class="wrap latest causebox"><span class="script">Special cause</span><h2 class="label">{e(name)}</h2>'
                     f'<p class="hint">{len(fs)} fundraisers for this cause</p><div class="grid market-grid">{"".join(fund_card(cfg, f) for f in fs)}</div></section>'
                     for name, fs in named)
    more = "".join(fund_card(cfg, f) for f in rest)
    if more:
        blocks += f'<section class="wrap latest"><h2 class="label">{"More fundraisers" if named else "Fundraisers"}</h2><div class="grid market-grid">{more}</div></section>'
    if not funds:
        blocks = f'<section class="wrap latest">{first_post(cfg, "funds", block=True)}</section>'
    inner = f"""{page_title("Neighbors helping neighbors", "Donate to local causes", "Medical bills, team trips, fire recovery, school projects and special causes. Give if you can, and share if you can't.")}
<section class="wrap"><div class="more-row" style="margin:0 0 8px"><a class="btn solid" href="{e(site)}/submit.html#fundraiser">Share a fundraiser</a></div>
<p class="give-note">{SHIELD}<span>{FUND_SHORT} <a class="link" href="#before-you-give">Read before you give</a></span></p></section>
{blocks}
<section class="wrap latest" id="before-you-give"><h2 class="label">Read before you give</h2>
<ul class="givefacts">{"".join(f"<li><b>{t}</b>{d}</li>" for t, d in FUND_FACTS[:-1])}
<li><b>{FUND_FACTS[-1][0]}</b>{FUND_FACTS[-1][1]} Email <a class="link" href="mailto:{e(cfg['submit_email'])}">{e(cfg['submit_email'])}</a>.</li></ul>
<p class="note">Sunny Mansfield is a publication of Ofgeneration LLC. Fundraiser listings are provided as a free community service, as is, with no warranty.
Each organizer is responsible for their own fundraiser, its claims and its use of funds.</p></section>"""
    return shell(cfg, f"Local Fundraisers in Mansfield, Ohio · {cfg['site_name']}",
                 "Fundraisers and special causes from Mansfield and Richland County neighbors: medical bills, team trips, fire "
                 "recovery and school projects. Give if you can, share if you can't.",
                 f"{site}/fundraisers.html", inner, stories, data=hub_data(cfg, "Local fundraisers", "fundraisers.html"))


def render_celebrations(cfg, lives, stories):
    """celebrations.html: Celebration of Life shout-outs plus posts an editor moved to Celebration Of Life."""
    site = cfg["site_url"].rstrip("/")
    posts = [s for s in stories if s["section"] == "life"]
    with_photo = [s for s in posts if s.get("image")]
    carousel = rail("Remembering", "".join(slide(cfg, s) for s in with_photo[:16]), kind="sec life") if with_photo else ""
    notes = (f'<section class="wrap"><h2 class="label">In loving memory</h2><div class="bday-grid so-grid" style="margin-bottom:32px">{shoutout_cards(lives)}</div></section>'
             if lives else "")
    grid = (f'<section class="wrap latest"><h2 class="label">Celebrations of Life</h2><div class="grid">{"".join(card(cfg, s) for s in posts)}</div></section>'
            if posts else "")
    empty = "" if (lives or posts) else '<section class="wrap"><p class="empty">No celebrations of life posted right now.</p></section>'
    inner = f"""{page_title("With love", "Celebrations of Life", "Remembering the neighbors who made Richland County home.")}
{carousel}{notes}{grid}{empty}
<section class="wrap"><p class="note" style="text-align:center">Want to remember someone special? <a class="link" href="{e(site)}/shoutouts.html#form">Send a shout-out</a>
and pick <b>Celebration of Life</b>. An editor reviews every one.</p></section>"""
    data = [breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Celebrations of Life", f"{site}/celebrations.html")])]
    return shell(cfg, f"Celebrations of Life · {cfg['site_name']}", "Remembering Mansfield and Richland County neighbors.",
                 f"{site}/celebrations.html", inner, stories, data=data)


# ---- Someone You Should Know: weekly profiles of neighbors (Dec 2026). The best-read posts of their first week, so
# they get their own page, a front page shelf and a Nominate button. A post joins the series by its headline.
SYSK_NAME, SYSK_PAGE = "Someone You Should Know", "someone-you-should-know.html"
SYSK_RX = re.compile(r"^\s*someone you should know\b", re.I)
SYSK_ABOUT = ("The neighbors who make Mansfield and Richland County better: coaches, teachers, volunteers, mentors "
              "and the people quietly holding it all together.")


def is_sysk(s):
    return bool(s.get("community") and s["section"] != "life" and SYSK_RX.match(s.get("title") or ""))


def sysk_who(s):
    """'Someone You Should Know: Stan Jefferson' -> 'Stan Jefferson' (the headline itself if there's no name after it)."""
    rest = SYSK_RX.sub("", s["title"]).lstrip(" :\u2014\u2013-").strip()
    return rest or s["title"]


def sysk_nominate(cfg, cls="btn solid"):
    site = cfg["site_url"].rstrip("/")
    return f'<a class="{cls}" href="{e(site)}/submit.html#nominate">Nominate someone</a>'


def render_sysk(cfg, stories):
    """someone-you-should-know.html: every profile, newest first, the latest one large, and a Nominate button."""
    site = cfg["site_url"].rstrip("/")
    people = [s for s in stories if is_sysk(s)]
    lead = ""
    if people:
        p = people[0]
        img = (f'<a class="photo" href="{e(p["link"])}" tabindex="-1" aria-hidden="true"><img src="{e(img_src(p["image"]))}" alt="" '
               f'referrerpolicy="no-referrer"></a>') if p.get("image") else ""
        lead = (f'<section class="wrap latest"><h2 class="label">Meet this week\'s neighbor</h2><article class="dogday sysk-lead">{img}'
                f'<div><span class="caps kicker">{e(SYSK_NAME)}</span><h3 class="hed"><a href="{e(p["link"])}">{e(sysk_who(p))}</a></h3>'
                f'<p class="dek">{e(p["summary"])}</p>'
                f'<div class="share"><a class="btn solid" href="{e(p["link"])}">Read the profile</a>'
                f'<a class="btn fb" href="{e(fb_share(p["link"]))}" target="_blank" rel="noopener">{FB_ICON}Share</a></div></div></article></section>')
    grid = (f'<section class="wrap latest"><h2 class="label">Everyone we\'ve met ({len(people)})</h2>'
            f'<div class="grid">{"".join(card(cfg, s) for s in people)}</div></section>') if len(people) > 1 else ""
    empty = "" if people else f'<section class="wrap latest">{first_post(cfg, "sysk", block=True)}</section>'
    inner = f"""{page_title("Neighbors worth knowing", e(SYSK_NAME), e(SYSK_ABOUT))}
<section class="wrap"><div class="more-row" style="margin:0 0 8px">{sysk_nominate(cfg)}</div></section>
{lead}{grid}{empty}
<section class="wrap civic"><div class="box"><span class="caps kicker">Know someone?</span><h2 class="hed">Nominate a neighbor</h2>
<ol class="steps">
<li><span class="n">1</span><span>Tell us who they are and why Mansfield should know them, in a few lines.</span></li>
<li><span class="n">2</span><span>Add a photo if you have one (ask them first).</span></li>
<li><span class="n">3</span><span>An editor reaches out, and they could be our next profile.</span></li>
</ol><div class="share">{sysk_nominate(cfg)}</div></div></section>"""
    data = [{"@context": "https://schema.org", "@type": "CollectionPage", "name": SYSK_NAME, "url": f"{site}/{SYSK_PAGE}",
             "description": SYSK_ABOUT, "isPartOf": {"@id": f"{site}/#site"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), (SYSK_NAME, f"{site}/{SYSK_PAGE}")])]
    image = next((p["image"] for p in people if (p.get("image") or "").startswith("https://")), None)
    return shell(cfg, f"{SYSK_NAME} · {cfg['site_name']}", SYSK_ABOUT, f"{site}/{SYSK_PAGE}", inner, stories, image=image, data=data)


def town_items(name, stories, businesses, funds):
    good = [s for s in stories if s["section"] != "life" and name in story_towns(s)]
    shops = [b for b in businesses if not b.get("sample") and towns_of(b.get("neighborhood"), b["name"], b["what"])[:1] == [name]]
    causes = [f for f in funds if name in towns_of(f.get("town"), f["title"], f["summary"])]
    return good, shops, causes


# A town page with only a story or two and no shops or causes is thin; it stays out of search (and ads) until it fills up.
MIN_TOWN_STORIES = 3


def render_town(cfg, name, about, stories, businesses, funds):
    site = cfg["site_url"].rstrip("/")
    good, shops, causes = town_items(name, stories, businesses, funds)
    grid = "".join(card(cfg, s) for s in good) or f'<p class="empty">No {e(name)} stories this week yet. Know one? Send it in.</p>'
    shop = (f'<section class="wrap latest"><h2 class="label">Shop local in {e(name)}</h2><div class="grid">'
            + "".join(biz_card(cfg, b) for b in shops) + "</div></section>") if shops else ""
    give = (f'<section class="wrap latest"><h2 class="label">{e(name)} causes</h2><div class="grid">'
            + "".join(fund_card(cfg, f) for f in causes) + "</div></section>") if causes else ""
    others = " · ".join(f'<a class="link" href="{e(town_url(cfg, t))}">{e(t)}</a>' for t, _ in TOWNS if t != name)
    desc = (f"Good news from {name}, Ohio, {about}: community wins, local businesses, high school sports and neighbors "
            f"helping neighbors, updated all day by {cfg['site_name']}.")
    inner = f"""{page_title("Good news in", f"{e(name)}, Ohio", f"The latest positive stories from {e(name)}, {e(about)}. Shared by neighbors and gathered from local news, updated all day.")}
<section class="wrap latest"><h2 class="label">Good news from {e(name)}</h2><div class="grid">{grid}</div>
<p class="note" style="text-align:center">Something good happening in {e(name)}? <a class="link" href="{e(site)}/submit.html">Share it with your neighbors</a>.</p>
<p class="note" style="text-align:center"><button class="btn" type="button" data-mytown="{e(name)}">Make {e(name)} my town</button></p></section>
{shop}{give}
<section class="wrap latest"><p class="note" style="text-align:center">More Richland County towns: {others}</p></section>"""
    data = [{"@context": "https://schema.org", "@type": "CollectionPage", "name": f"Good news in {name}, Ohio",
             "url": town_url(cfg, name), "about": {"@type": "Place", "name": f"{name}, Ohio"},
             "isPartOf": {"@id": f"{site}/#site"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), (f"Good news in {name}", town_url(cfg, name))])]
    return shell(cfg, f"Good News in {name}, Ohio · {cfg['site_name']}", desc, town_url(cfg, name), inner, stories,
                 data=data, index=len(good) >= MIN_TOWN_STORIES or bool(shops or causes))


# Topic pages (insights.py): one per topic Jev sorts stories into, for Google searches like "things to do in Mansfield".
MIN_TOPIC_STORIES = 3  # fewer than this and the page stays out of search until it fills up


def render_topic(cfg, key, stories):
    site = cfg["site_url"].rstrip("/")
    name, desc, _ = insights.TOPICS[key]
    good = [s for s in stories if s["section"] != "life" and insights.topic_of(s) == key][:48]
    url = f"{site}/topics/{key}.html"
    grid = "".join(card(cfg, s) for s in good) or '<p class="empty">Nothing here this week yet. Know a story? Send it in.</p>'
    others = " · ".join(f'<a class="link" href="{e(site)}/topics/{k}.html">{e(v[0])}</a>' for k, v in insights.TOPICS.items() if k != key)
    inner = f"""{page_title(e(name), "in Mansfield, Ohio", e(desc) + ". Shared by neighbors and gathered from local news, updated all day.")}
<section class="wrap latest"><div class="grid">{grid}</div>
<p class="note" style="text-align:center">Something good to share? <a class="link" href="{e(site)}/submit.html">Send it in</a>.</p></section>
<section class="wrap latest"><p class="note" style="text-align:center">More topics: {others} · <a class="link" href="{e(site)}/this-weekend.html">This weekend</a></p></section>"""
    data = [{"@context": "https://schema.org", "@type": "CollectionPage", "name": f"{name} in Mansfield, Ohio", "url": url,
             "about": {"@type": "Place", "name": "Mansfield, Ohio"}, "isPartOf": {"@id": f"{site}/#site"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), (name, url)])]
    return shell(cfg, f"{name} in Mansfield, Ohio · {cfg['site_name']}", f"{desc}, from {cfg['site_name']}.", url, inner, stories,
                 data=data, index=len(good) >= MIN_TOPIC_STORIES), len(good)


def render_this_weekend(cfg, flyers, stories, now=None):
    """Things to do in Mansfield this weekend: event flyers dated Friday to Sunday, plus this week's event stories."""
    site = cfg["site_url"].rstrip("/")
    fri, sun = insights.this_weekend(now)
    dayof = lambda f: f["day"].date() if isinstance(f["day"], datetime) else f["day"]
    events = sorted((f for f in flyers if f.get("day") and fri <= dayof(f) <= sun), key=dayof)
    week = (now or datetime.now(timezone.utc)) - timedelta(days=7)
    news = [s for s in stories if s["section"] != "life" and insights.topic_of(s) == "events" and s["date"] >= week][:12]
    span = f"{fri.strftime('%B %-d')} to {sun.strftime('%-d')}" if fri.month == sun.month else f"{fri.strftime('%B %-d')} to {sun.strftime('%B %-d')}"
    rail = (f'<div class="rail">{"".join(flyer_card(f) for f in events)}</div>' if events
            else f'<p class="empty">No events posted for this weekend yet. Hosting one? <a class="link" href="{e(site)}/submit.html">Add your flyer</a>, it\'s free.</p>')
    more = (f'<section class="wrap latest"><h2 class="label">Coming up around town</h2><div class="grid">'
            + "".join(card(cfg, s) for s in news) + "</div></section>") if news else ""
    url = f"{site}/this-weekend.html"
    inner = f"""{page_title("This weekend", "in Mansfield, Ohio", f"Things to do in Mansfield and Richland County, {e(span)}. Free to post your event.")}
<section class="wrap latest flyers"><h2 class="label">Events {e(span)}</h2>{rail}</section>{more}
<section class="wrap latest"><p class="note" style="text-align:center"><a class="link" href="{e(site)}/events.html">All upcoming events</a> · <a class="link" href="{e(site)}/topics/events.html">Things to do</a></p></section>"""
    data = [{"@context": "https://schema.org", "@type": "CollectionPage", "name": "Things to do in Mansfield, Ohio this weekend",
             "url": url, "about": {"@type": "Place", "name": "Mansfield, Ohio"}, "isPartOf": {"@id": f"{site}/#site"}}]
    return shell(cfg, f"Things to Do in Mansfield, Ohio This Weekend ({span}) · {cfg['site_name']}",
                 f"Things to do in Mansfield and Richland County, Ohio this weekend, {span}: events, festivals, music and more.",
                 url, inner, stories, data=data, index=bool(events or news))


def event_data(cfg, f):
    site = cfg["site_url"].rstrip("/")
    town = f.get("town") or "Mansfield"
    day = f["day"].strftime("%Y-%m-%d")
    ev = {"@context": "https://schema.org", "@type": "Event", "name": f["title"], "startDate": day, "endDate": day,
          "eventStatus": "https://schema.org/EventScheduled",
          "eventAttendanceMode": "https://schema.org/OfflineEventAttendanceMode",
          "location": {"@type": "Place", "name": f"{town}, Ohio", "address": {"@type": "PostalAddress",
                       "addressLocality": town, "addressRegion": "OH", "addressCountry": "US"}},
          "url": f"{site}{event_url(f)}", "description": " ".join((f.get("summary") or f["title"]).split())[:500]}
    if (f.get("image") or "").startswith("https://"):
        ev["image"] = [f["image"]]
    if f.get("by"):
        ev["organizer"] = {"@type": "Organization", "name": f["by"]}
    return ev


def calendar_link(cfg, f):
    """Google Calendar 'add event' link for an all-day event on the flyer's date."""
    if not f.get("day"):
        return ""
    d0 = f["day"].strftime("%Y%m%d")
    d1 = (f["day"] + timedelta(days=1)).strftime("%Y%m%d")
    q = urllib.parse.urlencode({"action": "TEMPLATE", "text": f["title"], "dates": f"{d0}/{d1}",
                                "location": f"{f.get('town') or 'Mansfield'}, Ohio",
                                "details": f"{cfg['site_url'].rstrip('/')}{event_url(f)}"})
    return "https://calendar.google.com/calendar/render?" + q


def render_event_page(cfg, f, flyers, stories):
    """One event: the whole flyer (not cropped), date, town, Share and Add to calendar, then 'About this event'
    formatted like the story pages, with 'More local events' beside it."""
    site = cfg["site_url"].rstrip("/")
    url = f"{site}{event_url(f)}"
    when = f["day"].strftime("%A, %B %-d, %Y") if f.get("day") else "Date to be announced"
    img = (f'<div class="event-flyer"><img src="{e(img_src(f["image"]))}" alt="Flyer: {e(f["title"])}" referrerpolicy="no-referrer"></div>'
           if f.get("image") else "")
    about = format_writeup(f.get("summary") or "") or "<p>Details coming soon.</p>"
    cal = calendar_link(cfg, f)
    more_info = (f'<a class="btn" href="{e(f["link"])}" target="_blank" rel="noopener nofollow ugc">More info</a>' if f.get("link") else "")
    others = [o for o in flyers if o is not f][:6]
    rows = "".join(f'<a class="watch-row event-row" href="{e(event_url(o))}"><span class="w-media">'
                   + (f'<img src="{e(img_src(o["image"]))}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">' if o.get("image") else "")
                   + f'</span><span><span class="caps kicker">{e(o["day"].strftime("%a, %b %-d") if o.get("day") else "Coming up")}</span>'
                   f'<span class="hed">{e(o["title"])}</span></span></a>' for o in others)
    aside = (f'<aside class="watch-aside">{section_head("More local events")}<div class="watch-list">{rows}</div>'
             f'<a class="explore" href="{e(site)}/events.html">All events <span aria-hidden="true">&rsaquo;</span></a></aside>') if rows else ""
    data = event_data(cfg, f) if f.get("day") else None
    inner = f"""<section class="wrap watch-layout event-layout{"" if aside else " solo"}"><article class="watch-main">
<div class="event-top">{img}<header class="watch-head"><a class="caps kicker" href="{e(site)}/events.html">Local events</a><h1 class="hed">{e(f["title"])}</h1>
<dl class="story-facts event-facts"><div><dt>When</dt><dd>{e(when)}</dd></div><div><dt>Where</dt><dd>{e(f.get("town") or "Richland County")}, Ohio</dd></div></dl>
<div class="share"><a class="btn fb" href="{e(fb_share(url))}" target="_blank" rel="noopener">{FB_ICON}Share on Facebook</a>
{f'<a class="btn solid" href="{e(cal)}" target="_blank" rel="noopener">Add to calendar</a>' if cal else ""}{more_info}
<button class="textbtn" type="button" data-copy="{e(url)}">Copy link</button></div></header></div>
<section class="wu-card open" aria-labelledby="ev-h"><h2 class="wu-head" id="ev-h">About this event</h2><div class="wu-body">{about}</div></section>
<p class="note story-note">Posted by the people putting it on. Putting on an event? <a class="link" href="{e(site)}/submit.html#flyer">Post your flyer free</a>.
Something wrong? <a class="link" href="mailto:{e(cfg['submit_email'])}?subject={urllib.parse.quote('Event: ' + f['title'])}">Tell an editor</a>.</p>
</article>{aside}</section>"""
    desc = " ".join((f.get("summary") or f"{f['title']}, {when}").split())
    desc = desc if len(desc) <= 200 else desc[:197].rsplit(" ", 1)[0] + "\u2026"
    image = f["image"] if (f.get("image") or "").startswith("https://") else None
    return shell(cfg, f"{f['title']} · {when} · {cfg['site_name']}", desc, url, inner, stories, image=image, data=data)


def render_events(cfg, flyers, stories):
    site = cfg["site_url"].rstrip("/")
    today = datetime.now(timezone.utc).date()
    weekend_end = today + timedelta(days=(6 - today.weekday()) % 7)  # through Sunday
    dated = [f for f in flyers if f.get("day")]
    now_ = [f for f in dated if f["day"].date() <= weekend_end]
    later = [f for f in dated if f["day"].date() > weekend_end] + [f for f in flyers if not f.get("day")]
    grid = lambda xs: '<div class="grid events">' + "".join(flyer_card(f) for f in xs) + "</div>"
    block = lambda label, xs, empty: (f'<section class="wrap latest"><h2 class="label">{label}</h2>'
                                      + (grid(xs) if xs else empty) + "</section>")
    inner = f"""{page_title("What's happening", "Things to do in Mansfield", "Concerts, fish fries, festivals, games, church suppers and fundraisers around Mansfield and Richland County, Ohio, posted by the people putting them on.")}
{block("This weekend in Richland County", now_, '<p class="empty">Nothing posted for this weekend yet.</p>' if later else first_post(cfg, "events", block=True))}
{block("Coming up", later, '<p class="empty">No upcoming events posted yet.</p>' if now_ else "")}
<section class="wrap latest"><p class="note" style="text-align:center">Putting on an event? <a class="link" href="{e(site)}/submit.html#flyer">Post your flyer free</a> and it rides the front page until the big day.</p></section>"""
    data = [event_data(cfg, f) for f in dated] + [breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Events", f"{site}/events.html")])]
    return shell(cfg, f"Things to Do in Mansfield, Ohio This Weekend · Events · {cfg['site_name']}",
                 "Local events in Mansfield and Richland County, Ohio this weekend and coming up: concerts, festivals, "
                 "fish fries, games and fundraisers, posted by neighbors.", f"{site}/events.html", inner, stories, data=data)


def check_seo(out):
    """Flag pages search engines can't read well: broken structured data, a missing title, canonical or H1, or a
    sitemap pointing at pages that weren't built. The site still publishes; problems show as warnings on the run."""
    problems = []
    pages = [p for p in out.rglob("*.html") if p.name != "artifact.html" and p.parent.name != "newsletter"]  # the email copy isn't for search
    for p in pages:
        t = p.read_text()
        for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', t, re.S):
            try:
                json.loads(block)
            except ValueError as exc:
                problems.append(f"{p.relative_to(out)}: bad structured data ({exc})")
        for what, pat in (("title", r"<title>[^<]+</title>"), ("canonical", r'rel="canonical"'), ("description", r'name="description" content="[^"]+')):
            if not re.search(pat, t):
                problems.append(f"{p.relative_to(out)}: no {what}")
        if len(re.findall(r"<h1[ >]", t)) != 1:
            problems.append(f"{p.relative_to(out)}: {len(re.findall(r'<h1[ >]', t))} H1 headings")
    base = (out / "robots.txt").read_text().split("Sitemap: ")[1].split("/sitemap.xml")[0]
    for loc in re.findall(r"<loc>([^<]+)</loc>", (out / "sitemap.xml").read_text()):
        path = html.unescape(loc)[len(base):].lstrip("/") or "index.html"
        if not (out / urllib.parse.urlparse(path).path).exists():
            problems.append(f"sitemap lists {loc}, which wasn't built")
    listed = {re.sub(r"(^|/)$", r"\1index.html", urllib.parse.urlparse(html.unescape(l)).path.lstrip("/"))
              for l in re.findall(r"<loc>([^<]+)</loc>", (out / "sitemap.xml").read_text())}  # a folder address means its index.html
    prefix = urllib.parse.urlparse(base).path.strip("/")
    for p in pages:
        rel = str(p.relative_to(out))
        if p.name == "404.html" or re.search(r'name="robots" content="noindex', p.read_text()):
            continue
        if (f"{prefix}/{rel}" if prefix else rel) not in listed:
            problems.append(f"{rel} can be found by search engines but isn't in the sitemap")
    for p in problems[:40]:
        print(("::warning::" if os.environ.get("GITHUB_ACTIONS") else "  SEO: ") + p, file=sys.stderr)
    if not problems:
        note(f"SEO check: {len(pages)} pages OK")


def ping_indexnow(cfg, stories, flyers):
    """Tell Bing (and through it ChatGPT search) about new pages right away instead of waiting for a crawl."""
    key = cfg.get("indexnow_key")
    if not key:
        return
    site = cfg["site_url"].rstrip("/")
    cutoff = datetime.now(timezone.utc) - timedelta(days=2)
    urls = [f"{site}/", f"{site}/events.html"] + [page_url(cfg, s) for s in stories if indexable(s) and s["date"] > cutoff]
    body = json.dumps({"host": urllib.parse.urlparse(site).netloc, "key": key, "keyLocation": f"{site}/{key}.txt",
                       "urlList": urls[:200]}).encode()
    try:
        req = urllib.request.Request("https://api.indexnow.org/indexnow", data=body,
                                     headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            note(f"IndexNow: sent {len(urls)} pages ({r.status})")
    except Exception as exc:
        note(f"IndexNow: skipped ({exc})")


def render_market(cfg, listings, stories):
    site = cfg["site_url"].rstrip("/")
    ads = ads_for(cfg, "A7")
    counts = {k: sum(1 for x in listings if x.get("cat") == k) for k, _, _ in MARKET_CATS}
    groups = [("Categories", [k for k, _, _ in MARKET_CATS])]
    side = "".join(f'<div class="catgroup"><h3 class="caps">{g}</h3><ul>' + "".join(
        f'<li><a href="#cat={k}" data-cat="{k}">{e(MARKET_CAT_NAMES[k])}<span class="n">{counts[k] or ""}</span></a></li>' for k in keys)
        + "</ul></div>" for g, keys in groups)
    rows = "".join(listing_card(x, cfg) for x in listings)
    empty = '<div class="empty" id="m-empty"' + (" hidden" if listings else "") + '>' + first_post(cfg, "free", block=True) + '</div>'
    inner = f"""{free_hero(site, len(listings))}
<section class="wrap market">
<aside class="catside" aria-label="Categories"><a class="btn solid" href="{e(site)}/submit.html#free">Give something away</a>
<a class="allcat" href="#" data-cat="all">Everything free <span class="n">{len(listings)}</span></a>{side}</aside>
<div class="marketmain">
<div class="mtools"><input type="search" id="m-search" placeholder="Search Free Stuff" aria-label="Search free stuff">
<div class="viewtog" role="group" aria-label="View"><button type="button" class="tab" data-view="list" aria-pressed="true">List</button><button type="button" class="tab" data-view="grid" aria-pressed="false">Photos</button></div></div>
<h2 class="label" id="m-head">Everything free</h2>
<div class="mlist" id="m-list">{rows}</div>{empty}
{f'<div class="madwrap">{mad}</div>' if (mad := ad_card(cfg, ads[0] if ads else None, "A7", i=0)) else ""}
<p class="note">Your phone and email are never shown. Tap Message the giver and they write back to you. Pick up in daylight, bring a friend, and never pay a "fee" for something listed as free. Sunny Mansfield doesn't check items. Report a listing: {e(cfg['submit_email'])}</p>
</div></section>
<script>(()=>{{const list=document.getElementById('m-list');const items=[...list.children];const q=document.getElementById('m-search');
const head=document.getElementById('m-head');const empty=document.getElementById('m-empty');let cat='all';
function go(){{const t=q.value.trim().toLowerCase();let n=0;items.forEach(el=>{{const ok=(cat==='all'||el.dataset.cat===cat)&&(!t||el.dataset.q.includes(t));el.hidden=!ok;n+=ok}});
 const a=document.querySelector('.catside [data-cat="'+cat+'"]');head.textContent=cat==='all'?'Everything free':a?a.firstChild.textContent:'Listings';
 document.querySelectorAll('.catside [data-cat]').forEach(x=>x.setAttribute('aria-current',x.dataset.cat===cat?'true':'false'));empty.hidden=n>0}}
function fromHash(){{const m=location.hash.match(/cat=(\w+)/);cat=m?m[1]:'all';go()}}
document.querySelectorAll('.catside [data-cat]').forEach(a=>a.addEventListener('click',ev=>{{ev.preventDefault();cat=a.dataset.cat;history.replaceState(null,'',cat==='all'?location.pathname:'#cat='+cat);go();
 if(innerWidth<800)head.scrollIntoView({{behavior:'smooth'}})}}));
q.addEventListener('input',go);window.addEventListener('hashchange',fromHash);fromHash();
document.querySelectorAll('[data-view]').forEach(b=>b.addEventListener('click',()=>{{list.classList.toggle('grid',b.dataset.view==='grid');
 document.querySelectorAll('[data-view]').forEach(x=>x.setAttribute('aria-pressed',x===b))}}));}})();</script>"""
    return shell(cfg, f"Free Stuff in Mansfield, Ohio · {cfg['site_name']}",
                 "Free furniture, clothes, firewood, tools and more from neighbors in Mansfield and Richland County, Ohio. Everything is free.",
                 f"{site}/free.html", inner, stories, extra=reply_box(cfg), data=hub_data(cfg, "Free Stuff", "free.html"))


# Line drawings for the Free Stuff header, in the same style as ART.
FREE_ART = {
    "couch": '<path d="M14 72V50c0-5 4-8 8-8h56c4 0 8 3 8 8v22M24 42V32c0-4 3-7 7-7h38c4 0 7 3 7 7v10M14 72h72M20 72v8M80 72v8M28 58h44"/>',
    "bike": '<circle cx="26" cy="64" r="15"/><circle cx="74" cy="64" r="15"/><path d="M26 64l14-24h26l8 24M40 40l12 24h22M34 32h12M60 32h10l-4 8"/>',
    "blocks": '<path d="M14 86V62h26v24zM40 86V62h26v24zM27 62V38h26v24zM24 74h6M50 74h6M37 50h6"/>',
    "plant": '<path d="M32 86h36l-4-24H36zM50 62V34M50 46c-12 0-20-8-20-20 12 0 20 8 20 20zM50 38c10 0 18-8 18-18-10 0-18 8-18 18z"/>',
    "camera": '<path d="M14 34h18l6-10h24l6 10h18v46H14z"/><circle cx="50" cy="57" r="14"/>',
    "message": '<path d="M14 24h72v46H44L28 84V70H14z"/><path d="M30 40h40M30 53h26"/>',
    "porch": '<path d="M10 46l40-30 40 30M18 40v46h64V40M40 86V62h20v24M26 86V70M74 86V70"/>',
}


def free_hero(site, n):
    """The Free Stuff page opener: says plainly what it is and asks people to give something away."""
    art = lambda k: f'<svg viewBox="0 0 100 100" aria-hidden="true">{FREE_ART[k]}</svg>'
    tiles = "".join(f'<span class="ftile">{art(k)}<span class="ftag">Free</span><span class="flabel">{t}</span></span>'
                    for k, t in (("couch", "Couches"), ("bike", "Bikes"), ("blocks", "Toys"), ("plant", "Plants")))
    steps = "".join(f'<li>{art(k)}<span><b>{a}</b> {b}</span></li>' for k, a, b in (
        ("camera", "Snap a photo and post it.", "Takes two minutes. An editor gives it a quick look."),
        ("message", "Neighbors message you privately.", "Your phone and email are never shown."),
        ("porch", "Set it out or hand it off.", "Pick who gets it. No money ever changes hands.")))
    browse = f'<a class="btn" href="#m-list">See what\'s free ({n})</a>' if n else ""
    return f"""<section class="wrap freehero"><div class="fcopy"><span class="script">Neighbor to neighbor</span>
<h1 class="retro sm">Free Stuff</h1>
<p class="flead">Got something you don't need? Give it to a neighbor who does.</p>
<p class="intro">Free Stuff is Richland County's giveaway board. Post the couch, crib, bike or garden extras you're done with, and a neighbor picks it up. Everything here is free: no prices, no trades, no selling. Selling belongs on Marketplace. This is neighbors helping neighbors.</p>
<div class="share"><a class="btn solid" href="{e(site)}/submit.html#free">Give something away</a>{browse}</div></div>
<div class="ftiles" aria-hidden="true">{tiles}</div>
<ol class="fsteps">{steps}</ol></section>"""


def render_moved(cfg, stories, path, name):
    """An old address that now lives somewhere else. Sends people on and stays out of search."""
    site = cfg["site_url"].rstrip("/")
    inner = f"""{page_title("We moved", name, "This page has a new home.")}
<section class="wrap" style="text-align:center"><p><a class="btn solid" href="{e(site)}/{path}">Go to {e(name)}</a></p></section>
<script>location.replace({json.dumps(site + "/" + path)})</script>"""
    return shell(cfg, f"{name} · {cfg['site_name']}", f"{name} has moved.", f"{site}/{path}", inner, stories, index=False)


def render_not_found(cfg, stories):
    """404.html. GitHub Pages shows it for any address that doesn't exist, at that same address, so it stays on
    sunnymansfield.com. Every link points at the paper's own domain, and anyone who lands on the github.io copy is
    sent over to the same page on sunnymansfield.com."""
    site = cfg["site_url"].rstrip("/")
    home = (cfg.get("canonical_url") or site).rstrip("/")
    base = urllib.parse.urlparse(site).path.rstrip("/")
    grid = "".join(card(cfg, s) for s in stories[:3])
    latest = (f'<section class="wrap latest"><h2 class="label">The latest good news</h2><div class="grid">{grid}</div></section>'
              if grid else "")
    inner = f"""{page_title("Oops!", "We couldn't find that page", "The link may be old, or the story may have rolled off the front page. There's plenty of good news waiting for you.")}
<section class="wrap" style="text-align:center"><p><a class="btn solid" href="{e(home)}/">Go to the front page</a>
<a class="btn" href="{e(home)}/submit.html">Share your news</a></p>
<p class="note">Looking for something special? Try <a class="link" href="{e(home)}/sports.html">sports</a>,
<a class="link" href="{e(home)}/events.html">events</a>, <a class="link" href="{e(home)}/businesses.html">local businesses</a>
or <a class="link" href="{e(home)}/jobs.html">jobs</a>.</p></section>
{latest}"""
    bounce = ""
    if urllib.parse.urlparse(home).hostname and not urllib.parse.urlparse(home).hostname.endswith("github.io"):
        # A visitor on user.github.io/sunny-mansfield/... goes to the same page on the custom domain.
        bounce = (f"<script>if(/\\.github\\.io$/.test(location.hostname)){{var p=location.pathname;"
                  f"var b={json.dumps(base)};if(b&&p.indexOf(b)===0)p=p.slice(b.length);"
                  f"location.replace({json.dumps(home)}+(p||'/')+location.search+location.hash)}}</script>")
    return shell(cfg, f"Page not found · {cfg['site_name']}", "We couldn't find that page on Sunny Mansfield.",
                 f"{home}/404.html", inner, stories, extra=bounce, index=False)


def job_data(cfg, j):
    """JobPosting structured data, so the job can show up in Google's job search."""
    site = cfg["site_url"].rstrip("/")
    kinds = {"Full-time": "FULL_TIME", "Part-time": "PART_TIME", "Seasonal": "TEMPORARY", "Temporary": "TEMPORARY",
             "Internship": "INTERN"}
    d = {"@context": "https://schema.org", "@type": "JobPosting", "title": j["title"],
         "description": "<p>" + e(j["summary"]).replace("\n", "<br>") + "</p>", "datePosted": j["date"].strftime("%Y-%m-%d"),
         "validThrough": j["until"].strftime("%Y-%m-%dT23:59:00+00:00"), "url": job_url(cfg, j), "directApply": True,
         "hiringOrganization": {"@type": "Organization", "name": j["employer"]},
         "jobLocation": {"@type": "Place", "address": {"@type": "PostalAddress", "addressLocality": j.get("town") or "Mansfield",
                                                        "addressRegion": "OH", "addressCountry": "US"}},
         "identifier": {"@type": "PropertyValue", "name": cfg["site_name"], "value": j["id"]}}
    if j.get("type") in kinds:
        d["employmentType"] = kinds[j["type"]]
    if j.get("image"):
        d["image"] = img_src(j["image"])
    return [d, breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Jobs", f"{site}/jobs.html"), (j["title"], job_url(cfg, j))])]


JOB_SAFETY = ("Real jobs never charge you to apply, send you a check to cash, or ask for your Social Security number or bank "
              "details before an interview. Sunny Mansfield doesn't check employers or hire for them.")


def render_job_page(cfg, j, stories):
    site = cfg["site_url"].rstrip("/")
    facts = "".join(f"<dt>{k}</dt><dd>{e(v)}</dd>" for k, v in (("Employer", j["employer"]), ("Type", j.get("type")),
                    ("Pay", j.get("pay")), ("Where", j.get("town") or "Richland County"),
                    ("Posted", j["date"].strftime("%B %-d, %Y")), ("Open until", j["until"].strftime("%B %-d, %Y"))) if v)
    apply = (f'<a class="btn sm" href="{e(j["link"])}" target="_blank" rel="noopener nofollow ugc">Apply on their site</a>'
             if j.get("link") else "")
    body = "".join(f"<p>{e(p)}</p>" for p in j["summary"].split("\n") if p.strip())
    inner = f"""<section class="wrap pagehead"><span class="script">Now hiring</span><h1 class="retro sm">{e(j["title"])}</h1>
<p class="intro">{e(j["employer"])} · {e(j.get("town") or "Richland County")}</p></section>
<section class="wrap jobpage"><div class="legaltext">{body}</div>
<aside class="box"><dl class="facts">{facts}</dl><div class="share">{reply_button(cfg, j, "Reply privately")}{apply}</div>
<p class="hint">{e(REPLY_NOTE)}</p></aside></section>
<section class="wrap latest"><p class="note safenote">{SHIELD}<span>{e(JOB_SAFETY)} <a class="link" href="{e(report_link(cfg, {"title": j["title"], "link": job_url(cfg, j)}))}">Report this job</a> · <a class="link" href="{e(site)}/jobs.html">All local jobs</a></span></p></section>"""
    return shell(cfg, f"{j['title']} at {j['employer']}, {j.get('town') or 'Richland County'} OH · {cfg['site_name']}",
                 f"{j['title']} at {j['employer']} in {j.get('town') or 'Richland County'}, Ohio. {j['summary'][:110]}",
                 job_url(cfg, j), inner, stories, data=job_data(cfg, j), extra=reply_box(cfg))


def render_jobs(cfg, jobs, stories):
    site = cfg["site_url"].rstrip("/")
    types = [t for t in JOB_TYPES if any(j.get("type") == t for j in jobs)]
    tabs = "".join(f'<button class="tab" type="button" data-jt="{slug(t)}" aria-pressed="false">{t}</button>' for t in types)
    cards = "".join(job_card(cfg, j) for j in jobs)
    inner = f"""{page_title("Now hiring", "Jobs in Richland County", "Local jobs posted by Mansfield-area employers. Free to post, free to apply. Reply privately: nobody's email is shown on the site.")}
<section class="wrap jobs"><div class="mtools"><input type="search" id="j-search" placeholder="Search jobs" aria-label="Search jobs">
<a class="btn solid" href="{e(site)}/submit.html#job">Post a job</a></div>
<div class="qtabs" role="group" aria-label="Job type"><button class="tab" type="button" data-jt="all" aria-pressed="true">All jobs</button>{tabs}</div>
<div class="joblist" id="j-list">{cards}</div>
<div class="empty" id="j-empty"{" hidden" if jobs else ""}>{first_post(cfg, "jobs", block=True)}</div>
<p class="note safenote">{SHIELD}<span>{e(JOB_SAFETY)} Report a job: {e(cfg['submit_email'])}</span></p></section>
<script>(()=>{{const items=[...document.getElementById('j-list').children];const q=document.getElementById('j-search');let t='all';
function go(){{const s=q.value.trim().toLowerCase();let n=0;items.forEach(el=>{{const ok=(t==='all'||el.dataset.type===t)&&(!s||el.dataset.q.includes(s));el.hidden=!ok;n+=ok}});
 document.getElementById('j-empty').hidden=n>0||!items.length;document.querySelectorAll('[data-jt]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.jt===t))}}
document.querySelectorAll('[data-jt]').forEach(b=>b.addEventListener('click',()=>{{t=b.dataset.jt;go()}}));q.addEventListener('input',go)}})();</script>"""
    data = [{"@context": "https://schema.org", "@type": "ItemList", "name": "Jobs in Richland County, Ohio", "itemListElement": [
        {"@type": "ListItem", "position": i, "url": job_url(cfg, j), "name": j["title"]} for i, j in enumerate(jobs[:30], 1)]},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Jobs", f"{site}/jobs.html")])]
    return shell(cfg, f"Jobs in Mansfield, Ohio & Richland County · {cfg['site_name']}",
                 "Local jobs in Mansfield, Ontario, Lexington, Shelby, Bellville and Richland County, Ohio. Full-time, part-time "
                 "and seasonal work posted by local employers. Free to apply.", f"{site}/jobs.html", inner, stories, data=data,
                 extra=reply_box(cfg))


# ---- Homes for rent or sale, posted by owners and agents through the submit form ----
HOME_LABEL = "Home for Rent or Sale"
HOME_DAYS = 30
HOME_KINDS = ["For rent", "For sale"]
HOME_SAFETY = ("Never pay a deposit, application fee or rent before you've seen the home in person and met the owner or agent. "
               "Scammers copy real listings and ask for money by wire, gift card or payment app.")
HOME_PHOTOS = ("We only post professional, listing-quality photos with homes: sharp, bright and showing the home itself. "
               "If a photo doesn't meet that bar, we'll post the listing without it or ask for a better one.")
HOME_DISCLAIMER = ("Home listings are posted by owners and agents, not by Sunny Mansfield. We don't inspect homes or verify "
                   "listings, prices, photos or availability. We aren't a landlord, real estate agent or broker, we don't handle "
                   "any money, and we're not part of any rental or sale. Check every detail yourself before you sign or pay anything.")
CAMERA = ('<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/></svg>')
FAIR_HOUSING = ("Every home here is offered under the Fair Housing Act: no listing may prefer or exclude anyone because of race, "
                "color, religion, sex, disability, family status, national origin, ancestry or military status.")
HOME_ART = '<path d="M10 52L50 16l40 36M20 44v42h60V44M42 86V62h16v24"/>'


def home_price(text):
    """The number in a typed price, for sorting: '$950 a month' -> 950, '$149,900' -> 149900, '150k' -> 150000."""
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(k\b)?", (text or "").replace("$", ""), re.I)
    if not m:
        return None
    n = float(m.group(1).replace(",", ""))
    return int(n * 1000 if m.group(2) else n)


def home_price_label(h, short=False):
    n = h.get("amount")
    if not n:
        return h.get("price") or "Ask"
    monthly = h.get("kind") == "For rent"
    return f"${n:,}" + (("/mo" if short else " a month") if monthly else "")


def home_facts(h):
    beds = h.get("beds")
    beds = "Studio" if beds == "Studio" else (f"{beds} bed" if beds else "")
    baths = f"{h['baths']} bath" if h.get("baths") else ""
    return " · ".join(x for x in (beds, baths, h.get("town") or "Richland County") if x)


def home_url(cfg, h):
    return f'{cfg["site_url"].rstrip("/")}/homes/{h["id"]}.html'


def home_card(cfg, h):
    img = (f'<img src="{e(img_src(h["image"]))}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">' if h.get("image")
           else f'<span class="art"><svg viewBox="0 0 100 100" aria-hidden="true">{HOME_ART}</svg></span>')
    search = e(f'{h["title"]} {h["summary"]} {h.get("town") or ""}'.lower())
    return (f'<article class="card home" id="h-{h["id"]}" data-kind="{slug(h.get("kind") or "other")}" data-price="{h.get("amount") or 0}" '
            f'data-date="{int(h["date"].timestamp())}" data-q="{search}">'
            f'<a class="photo" href="{e(home_url(cfg, h))}" tabindex="-1" aria-hidden="true">{img}<span class="price">{e(home_price_label(h, True))}</span></a>'
            f'<span class="caps kicker">{e(h.get("kind") or "Home")} · {e(home_facts(h))}</span>'
            f'<h3 class="hed"><a href="{e(home_url(cfg, h))}">{e(h["title"])}</a></h3>'
            f'<div class="share">{reply_button(cfg, h, "Ask about it")}<a class="btn sm" href="{e(home_url(cfg, h))}">Details</a></div></article>')


def render_homes(cfg, homes, stories):
    site = cfg["site_url"].rstrip("/")
    cards = "".join(home_card(cfg, h) for h in homes)
    tabs = "".join(f'<button class="tab" type="button" data-hk="{slug(k)}" aria-pressed="false">{k}</button>' for k in HOME_KINDS)
    inner = f"""{page_title("Home sweet home", "Homes for Rent or Sale", "Houses and apartments for rent or sale around Mansfield and Richland County, posted by local owners and agents. Free to post. Ask about a home privately: nobody's email or phone is shown.")}
<section class="wrap jobs"><div class="mtools"><input type="search" id="h-search" placeholder="Search homes" aria-label="Search homes">
<select id="h-sort" aria-label="Sort homes"><option value="new">Newest first</option><option value="low">Lowest price</option><option value="high">Highest price</option></select>
<a class="btn solid" href="{e(site)}/submit.html#home">List a home</a></div>
<div class="qtabs" role="group" aria-label="Rent or sale"><button class="tab" type="button" data-hk="all" aria-pressed="true">All homes</button>{tabs}</div>
<p class="note safenote homephotos">{CAMERA}<span><b>Professional photos only.</b> {e(HOME_PHOTOS)}</span></p>
<div class="grid homes" id="h-list">{cards}</div>
<div class="empty" id="h-empty"{" hidden" if homes else ""}>{first_post(cfg, "homes", block=True)}</div>
<p class="note safenote">{SHIELD}<span><b>Disclaimer:</b> {e(HOME_DISCLAIMER)} {e(HOME_SAFETY)} {e(FAIR_HOUSING)} Report a listing: {e(cfg['submit_email'])}</span></p></section>
<script>(()=>{{const box=document.getElementById('h-list');const items=[...box.children];const q=document.getElementById('h-search');const so=document.getElementById('h-sort');let t='all';
function go(){{const s=q.value.trim().toLowerCase();let n=0;const k=so.value;
 items.sort((a,b)=>k==='new'?b.dataset.date-a.dataset.date:k==='low'?(+a.dataset.price||1e12)-(+b.dataset.price||1e12):b.dataset.price-a.dataset.price).forEach(el=>box.appendChild(el));
 items.forEach(el=>{{const ok=(t==='all'||el.dataset.kind===t)&&(!s||el.dataset.q.includes(s));el.hidden=!ok;n+=ok}});
 document.getElementById('h-empty').hidden=n>0||!items.length;document.querySelectorAll('[data-hk]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.hk===t))}}
document.querySelectorAll('[data-hk]').forEach(b=>b.addEventListener('click',()=>{{t=b.dataset.hk;go()}}));q.addEventListener('input',go);so.addEventListener('change',go)}})();</script>"""
    data = [{"@context": "https://schema.org", "@type": "ItemList", "name": "Homes for rent or sale in Richland County, Ohio", "itemListElement": [
        {"@type": "ListItem", "position": i, "url": home_url(cfg, h), "name": h["title"]} for i, h in enumerate(homes[:30], 1)]},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Homes", f"{site}/homes.html")])]
    return shell(cfg, f"Homes for Rent or Sale in Mansfield, Ohio · {cfg['site_name']}",
                 "Houses and apartments for rent or sale in Mansfield, Ontario, Lexington, Shelby, Bellville and Richland County, "
                 "Ohio, posted by local owners and agents.", f"{site}/homes.html", inner, stories, data=data, extra=reply_box(cfg))


def render_home_page(cfg, h, stories):
    site = cfg["site_url"].rstrip("/")
    facts = "".join(f"<dt>{k}</dt><dd>{e(v)}</dd>" for k, v in (("Price", home_price_label(h)), ("Listing", h.get("kind")),
                    ("Bedrooms", h.get("beds")), ("Bathrooms", h.get("baths")), ("Where", h.get("town") or "Richland County"),
                    ("Listed by", h.get("by")), ("Posted", h["date"].strftime("%B %-d, %Y"))) if v)
    more = (f'<a class="btn sm" href="{e(h["link"])}" target="_blank" rel="noopener nofollow ugc">See the full listing</a>'
            if h.get("link") else "")
    photo_html = (f'<span class="photo"><img src="{e(img_src(h["image"]))}" alt="{e(h["title"])}" referrerpolicy="no-referrer"></span>'
                  if h.get("image") else "")
    body = "".join(f"<p>{e(p)}</p>" for p in h["summary"].split("\n") if p.strip())
    inner = f"""<section class="wrap pagehead"><span class="script">{e(h.get("kind") or "Home")}</span><h1 class="retro sm">{e(home_price_label(h))}</h1>
<p class="intro">{e(h["title"])} · {e(home_facts(h))}</p></section>
<section class="wrap jobpage"><div class="legaltext">{photo_html}{body}</div>
<aside class="box"><dl class="facts">{facts}</dl><div class="share">{reply_button(cfg, h, "Ask about it")}{more}
<a class="btn fb sm" href="{e(fb_share(home_url(cfg, h)))}" target="_blank" rel="noopener">{FB_ICON}Share</a></div>
<p class="hint">{e(REPLY_NOTE)}</p></aside></section>
<section class="wrap latest"><p class="note safenote">{SHIELD}<span><b>Disclaimer:</b> {e(HOME_DISCLAIMER)} {e(HOME_SAFETY)} {e(FAIR_HOUSING)} <a class="link" href="{e(report_link(cfg, {"title": h["title"], "link": home_url(cfg, h)}))}">Report this listing</a> · <a class="link" href="{e(site)}/homes.html">All homes</a></span></p></section>"""
    data = [breadcrumbs([("Sunny Mansfield", f"{site}/"), ("Homes", f"{site}/homes.html"), (h["title"], home_url(cfg, h))])]
    return shell(cfg, f"{home_price_label(h)}: {h['title']}, {h.get('town') or 'Richland County'} OH · {cfg['site_name']}",
                 f"{h.get('kind') or 'Home'} in {h.get('town') or 'Richland County'}, Ohio: {home_price_label(h)}, {home_facts(h)}. {h['summary'][:100]}",
                 home_url(cfg, h), inner, stories, image=img_src(h["image"]) if (h.get("image") or "").startswith("https://") else None,
                 data=data, extra=reply_box(cfg))


AD_RULES = [
    ("Labeled, always.", "Every ad says Advertisement or Sponsor. Ads never look like stories, and sponsors never decide what we cover."),
    ("Local and family friendly.", "We welcome Richland County businesses, nonprofits, churches, schools and events. No alcohol, tobacco, vaping, "
     "cannabis, gambling, weapons, adult content, payday or title loans, or get-rich offers."),
    ("True and fair.", "No false claims, fake buttons, before-and-after health promises or prices you won't honor."),
    ("Political and issue ads.", "Accepted only with a clear \u201cPaid for by\u201d line, as Ohio law requires, and only for local "
     "races and issues. We may decline any political ad."),
    ("Your files.", "JPG or PNG, under 1 MB, at the sizes listed. Keep words big and few; most people read on a phone. "
     "Send a short description of the image for people who use screen readers."),
    ("A working link.", "Every ad links to your website, Facebook page, menu or event page. The page must load on a phone."),
    ("Timing.", "Send files three business days before your start date. Ads run by the month and stop on the last day you paid for."),
    ("Payment.", "Prepaid by the month, cancel any time before the next month. Founding sponsor prices are locked in for a year."),
    ("Our call.", "We can turn down or take down any ad that doesn't fit these rules. If we take one down, we refund the unused days."),
]


# What the same reach costs elsewhere, for the "What it's worth" part of Live reach. Checked November 2026; update yearly.
MARKET = {
    "cpm": 11.62, "cpm_low": 8, "cpm_high": 14, "cpc": 0.60,
    "sources": [("Facebook ads average CPM $11.62, 2026 (Neal Schaffer)", "https://nealschaffer.com/facebook-ads-cost-calculator/"),
                ("US Meta CPM $8 to $14 across placements, 2026 (Stackmatix)", "https://stackmatix.com/blog/facebook-ads-costs-what-to-expect-2026"),
                ("Facebook traffic campaigns $0.60 per click, 2026 (WordStream via Single Grain)", "https://singlegrain.com/blog-posts/facebook-ads-cost")],
}


def spot_price(code):
    """(low, high) monthly price of an ad spot, read from its price text like "$150 to $300 a month"."""
    x = next((a for a in AD_SPOTS if a["spot"] == code), None)
    nums = [int(n) for n in re.findall(r"\$(\d+)", x["price"])] if x else []
    return (nums[0], nums[-1]) if nums else None


def facebook_posts():
    """Facebook posts in the last 30 days from social.json, which the nightly GitHub workflow tools/fb_count_posts.py updates. None if missing."""
    try:
        fb = json.loads((HERE / "social.json").read_text())["facebook"]
        today = eastern().date()
        days = {datetime.strptime(k, "%Y-%m-%d").date(): int(v) for k, v in fb["days"].items()}
        recent = {d: v for d, v in days.items() if timedelta(0) <= today - d < timedelta(days=30)}
        if not recent:
            return None
        span = min(30, (max(recent) - min(recent)).days + 1)  # today's posts are counted tonight, so stop at the last counted day
        updated = datetime.fromisoformat(fb["updated"]).strftime("%B %-d")
        return {"posts": sum(recent.values()), "span": span, "per_day": round(sum(recent.values()) / span), "updated": updated}
    except Exception:
        return None


REACH_PENDING = [
    ("Facebook reach, clicks and reactions", "Facebook won't share per-post numbers for the Page yet (it answers "
     "\u201cinsights not available\u201d). That usually lifts once the Page has about 100 followers, or the Page access key "
     "may need the read_insights permission. Checked November 24, 2026; the daily workflow can add them once Facebook allows it."),
    ("Facebook followers", "Needs a direct Facebook access key for the Page. The Page access key used for posting can read it; it isn't shown here yet."),
    ("Facebook posts before November 20, 2026", "The nightly \u201cCount Facebook posts\u201d GitHub workflow (about 11:50 p.m.) reads the "
     "Page's posts from the last few days, so the count starts November 20 and builds up from there. It runs nightly because the Page "
     "posts about 5 to 10 times a day: a weekly run would only see the last few days."),
    ("Instagram, Threads, Bluesky and X posts and followers", "Not connected yet. Visits that come from these apps are counted "
     "below; their own numbers need each app's access key."),
    ("Google Analytics reports", "Analytics (G-X41ZCEZNXY) collects everything from the day the tag went live, but its reports stay "
     "in analytics.google.com. Showing them here needs a Google service account with read access to the property."),
    ("Google Search Console", "Search clicks and impressions stay in search.google.com/search-console. Showing them here needs "
     "the same kind of Google service account, added as a user on the property."),
    ("History before November 24, 2026", "Our own counter started that day, so the chart has nothing earlier. Facebook and "
     "Search Console have their own history in their apps."),
]


def live_reach(cfg, stories, admin=False):
    """'Live reach' on the Advertise page: real page views from our own counter (Supabase count_view), drawn in the
    reader's browser straight from the database, so the numbers are never typed in by hand."""
    if not backend_on(cfg):
        return ""
    site = cfg["site_url"].rstrip("/")
    now = datetime.now(timezone.utc)
    month = [s for s in stories if s["date"] > now - timedelta(days=30)]
    neighbors = sum(1 for s in month if s.get("community"))
    fb_line = ""
    social = facebook_posts()
    if social:
        fb_line = (f'<li><b>{social["posts"]:,}</b> posts on our <a class="link" href="{e(cfg["facebook_page"])}" target="_blank" rel="noopener">Facebook Page</a> '
                   f'in the last {social["span"]} days, about {social["per_day"]} a day (counted daily, last on {social["updated"]})</li>')
    names = {"/": "Front page"}
    for path, _, _ in PAGES:
        if path:
            names["/" + path] = path.replace(".html", "").replace("-", " ").capitalize()
    for s in stories[:300]:
        names[urllib.parse.urlparse(page_url(cfg, s)).path] = s["title"]
    conf = script_json({"url": cfg["supabase_url"].rstrip("/") + "/rest/v1/", "key": cfg["supabase_anon_key"], "names": names,
                       "m": {k: v for k, v in MARKET.items() if k != "sources"},
                       "spots": [{"code": c, "name": n, "where": w, "price": spot_price(c)} for c, n, w in
                                 [("A1", "Top banner", "all"), ("A4", "Story page banner", "story")] if spot_price(c)]})
    sources = "; ".join(f'<a class="link" href="{e(u)}" target="_blank" rel="noopener">{e(t)}</a>' for t, u in MARKET["sources"])
    pending = ""
    if admin:
        pending = ('<div class="box reach-pending"><span class="caps kicker">Not captured yet</span><h3 class="hed">What\'s missing, and why</h3><ul>'
                   + "".join(f"<li><b>{e(t)}.</b> {e(d)}</li>" for t, d in REACH_PENDING) + "</ul></div>")
    preview = ('<p class="hint"><b>Editors only for now.</b> This is the reach section we plan to show advertisers. It stays here until the '
               'numbers have grown; nothing on this tab is on the public site.</p>') if admin else ""
    return f"""<section class="wrap latest reach" id="reach">{preview}{pending}<h2 class="label">Grow with us</h2>
<p class="reach-lede"><b>Sunny Mansfield is new, local and growing every week, and we'd rather show you than tell you.</b>
Every number here comes live from our own page counter each time this page loads. Nothing is typed in by hand, rounded up or guessed,
so you can watch us grow, and grow right along with us.</p>
<p class="reach-lede">Get in early: founding sponsors lock in today's price for a full year. As the numbers climb, your cost per view keeps falling.</p>
<div class="reach-tiles" id="reach-tiles"><p class="hint">Loading live numbers…</p></div>
<div class="reach-bar" role="group" aria-label="Time range"><button type="button" class="tab" data-range="30" aria-pressed="true">30 days</button>
<button type="button" class="tab" data-range="90" aria-pressed="false">90 days</button><button type="button" class="tab" data-range="0" aria-pressed="false">All</button></div>
<figure class="reach-chart"><figcaption class="caps kicker">Page views per day</figcaption><div id="reach-plot" class="reach-plot"></div>
<div class="reach-tip" id="reach-tip" hidden></div></figure>
<details class="reach-table"><summary>See the numbers as a table</summary><div id="reach-rows"></div></details>
<h3 class="hed" style="margin:26px 0 6px">Where we're headed, and what it's worth</h3>
<p class="hint">Live math on the same numbers: what this many views would cost as Facebook ads, where the next month is heading,
and what each ad spot works out to per 1,000 views today. Locked-in founding prices get cheaper per view as we grow.</p>
<div class="reach-tiles" id="reach-worth"></div><div id="reach-spots"></div>
<h3 class="hed" style="margin:26px 0 6px">Where readers come from, last 30 days</h3>
<p class="hint">Counted once per visit: did they tap a link on Facebook, Instagram or another site, find us on Google, or come straight here?</p>
<div id="reach-src"></div>
<div class="reach-cols"><div><h3 class="hed">Most read, last 30 days</h3><ol id="reach-top" class="reach-top"></ol></div>
<div><h3 class="hed">Growing every day</h3><ul class="reach-top"><li><b>{len(month)}</b> good news stories in the last 30 days</li>
<li><b>{neighbors}</b> of them posted by neighbors</li>{fb_line or f'<li>New stories every 15 minutes, posted to our <a class="link" href="{e(cfg["facebook_page"])}" target="_blank" rel="noopener">Facebook Page</a> every day</li>'}</ul></div></div>
<p class="note"><b>How we count:</b> each time someone opens a page, that page's count for the day goes up by one (once per visit, so
refreshing doesn't add more). Robots, link previews and our own admin page are left out. No cookies and nothing about who visited is stored,
only the date, the page and the number. Counting started in November 2026, so the chart grows from there. We also run Google Analytics
and can share those reports with any advertiser who asks.<br><b>Market prices</b> are published averages, not quotes: {sources}.
A projection is the straight-line trend of recent days carried forward, so it can be wrong in either direction.</p></section>
<style>
.reach-lede{{max-width:62ch}}.reach-pending{{margin:0 0 22px}}.reach-pending li{{margin:8px 0}}.reach-tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:18px 0}}
.reach-tile{{background:#fff;border:3px solid #012438;padding:14px 16px}}.reach-tile b{{display:block;font-size:34px;line-height:1.1;color:#012438;font-variant-numeric:tabular-nums}}
.reach-tile span{{font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:#6b8393}}.reach-tile small{{display:block;margin-top:4px;color:#3e5a6b}}
.reach-bar{{display:flex;gap:8px;margin:8px 0}}.reach-chart{{position:relative;margin:0;background:#fff;border:3px solid #012438;padding:14px 12px 6px}}
.reach-plot svg{{display:block;width:100%;height:auto}}.reach-tip{{position:absolute;pointer-events:none;background:#012438;color:#f5fcfe;padding:6px 10px;font-size:13px;white-space:nowrap;transform:translate(-50%,-110%)}}
.reach-cols{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:24px;margin-top:22px}}.reach-top{{padding-left:20px}}.reach-top li{{margin:6px 0}}
.reach-srcrow{{display:grid;grid-template-columns:110px 1fr 70px;gap:10px;align-items:center;margin:6px 0;font-variant-numeric:tabular-nums}}
.reach-srcbar{{height:14px;background:#dbf4fc}}.reach-srcbar i{{display:block;height:100%;background:#d9531e;border-radius:0 4px 4px 0;corner-shape:squircle}}
.reach-spot{{border-left:4px solid #d9531e;background:#fff;padding:10px 14px;margin:8px 0}}
.reach-table summary{{cursor:pointer;margin:12px 0;font-weight:700}}.reach-table table{{border-collapse:collapse;font-variant-numeric:tabular-nums}}.reach-table td,.reach-table th{{padding:3px 14px 3px 0;text-align:left}}
</style>
<script>(()=>{{const C={conf};const H={{apikey:C.key,Authorization:'Bearer '+C.key}};const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
const n=x=>Number(x).toLocaleString('en-US');const ymd=d=>d.toISOString().slice(0,10);
const nice=s=>new Date(s+'T12:00:00').toLocaleDateString('en-US',{{month:'short',day:'numeric'}});
const today=()=>{{const t=new Date(new Date().toLocaleString('en-US',{{timeZone:'America/New_York'}}));return ymd(new Date(Date.UTC(t.getFullYear(),t.getMonth(),t.getDate())))}};
let days=[],range=30;
function fill(rows){{if(!rows.length)return[];const m=Object.fromEntries(rows.map(r=>[r.day,r.views]));const out=[];
 for(let d=new Date(rows[0].day+'T00:00:00Z');ymd(d)<=today();d.setUTCDate(d.getUTCDate()+1))out.push({{day:ymd(d),views:m[ymd(d)]||0}});return out}}
const sum=a=>a.reduce((t,r)=>t+r.views,0);
function tiles(){{const t=$('reach-tiles');if(!days.length){{t.innerHTML='<p class="hint">Counting just started. Check back tomorrow for the first full day.</p>';return}}
 const last=k=>days.slice(-k),prev=k=>days.slice(-2*k,-k);const full=days.slice(0,-1);
 const tile=(v,l,sm)=>`<div class="reach-tile"><b>${{v}}</b><span>${{l}}</span>${{sm?`<small>${{sm}}</small>`:''}}</div>`;
 const k=days.length>=60?30:days.length>=14?7:0;let growth='';
 if(k){{const a=sum(last(k)),b=sum(prev(k));const pct=b?Math.round((a-b)/b*100):null;
  growth=tile(pct===null?'New':(pct>=0?'+':'')+pct+'%',`Growth, last ${{k}} days`,`${{n(a)}} views vs ${{n(b)}} the ${{k}} days before`)}}
 else growth=tile(n(days.length),'Days counted so far',`Since ${{nice(days[0].day)}}. Growth shows after two full weeks.`);
 const best=full.length?full.reduce((x,r)=>r.views>x.views?r:x,full[0]):days[0];
 t.innerHTML=tile(n(sum(last(7))),'Page views, last 7 days')+tile(n(sum(last(30))),'Page views, last 30 days')+
  tile(n(Math.round(sum(last(Math.min(30,days.length)))/Math.min(30,days.length))),'Average per day')+growth+
  tile(n(best.views),'Best day',nice(best.day)+(best.day===days[days.length-1].day?' (today so far)':''))}}
function chart(){{const p=$('reach-plot'),tip=$('reach-tip');const d=range?days.slice(-range):days;
 if(d.length<2){{p.innerHTML='<p class="hint">The chart appears after the first two days of counting.</p>';$('reach-rows').innerHTML='';return}}
 const W=640,Hh=220,L=44,R=12,T=10,B=26;const max=Math.max(4,...d.map(r=>r.views));const step=Math.pow(10,Math.floor(Math.log10(max)));
 const top=Math.ceil(max/step)*step;const x=i=>L+(W-L-R)*i/(d.length-1),y=v=>T+(Hh-T-B)*(1-v/top);
 let g='';for(let k=0;k<=2;k++){{const v=Math.round(top*k/2);g+=`<line x1="${{L}}" x2="${{W-R}}" y1="${{y(v)}}" y2="${{y(v)}}" stroke="#d5e7ee" stroke-width="1"/><text x="${{L-6}}" y="${{y(v)+4}}" text-anchor="end" font-size="11" fill="#6b8393">${{n(v)}}</text>`}}
 const lab=[0,Math.floor((d.length-1)/2),d.length-1].map(i=>`<text x="${{x(i)}}" y="${{Hh-6}}" text-anchor="${{i?i===d.length-1?'end':'middle':'start'}}" font-size="11" fill="#6b8393">${{nice(d[i].day)}}</text>`).join('');
 const pts=d.map((r,i)=>`${{x(i).toFixed(1)}},${{y(r.views).toFixed(1)}}`).join(' ');
 p.innerHTML=`<svg viewBox="0 0 ${{W}} ${{Hh}}" role="img" aria-label="Page views per day, ${{nice(d[0].day)}} to ${{nice(d[d.length-1].day)}}">${{g}}${{lab}}
 <polygon points="${{L}},${{y(0)}} ${{pts}} ${{x(d.length-1)}},${{y(0)}}" fill="#d9531e" opacity=".08"/><polyline points="${{pts}}" fill="none" stroke="#d9531e" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
 <line id="rx" y1="${{T}}" y2="${{y(0)}}" stroke="#012438" stroke-width="1" visibility="hidden"/><circle id="rd" r="5" fill="#d9531e" stroke="#fff" stroke-width="2" visibility="hidden"/>
 <rect x="${{L}}" y="0" width="${{W-L-R}}" height="${{Hh}}" fill="transparent" id="rh"/></svg>`;
 const svg=p.querySelector('svg'),rx=svg.querySelector('#rx'),rd=svg.querySelector('#rd');
 const move=ev=>{{const b=svg.getBoundingClientRect();const cx=((ev.touches?ev.touches[0].clientX:ev.clientX)-b.left)*W/b.width;
  const i=Math.max(0,Math.min(d.length-1,Math.round((cx-L)/(W-L-R)*(d.length-1))));const X=x(i),Y=y(d[i].views);
  rx.setAttribute('x1',X);rx.setAttribute('x2',X);rd.setAttribute('cx',X);rd.setAttribute('cy',Y);rx.style.visibility=rd.style.visibility='visible';
  tip.hidden=false;tip.innerHTML=`<b>${{n(d[i].views)}}</b> views · ${{nice(d[i].day)}}${{i===d.length-1?' (today so far)':''}}`;
  tip.style.left=(X*b.width/W+12)+'px';tip.style.top=(Y*b.height/Hh+14)+'px'}};
 const out=()=>{{tip.hidden=true;rx.style.visibility=rd.style.visibility='hidden'}};
 const h=svg.querySelector('#rh');h.addEventListener('mousemove',move);h.addEventListener('touchmove',move,{{passive:true}});h.addEventListener('touchstart',move,{{passive:true}});
 h.addEventListener('mouseleave',out);h.addEventListener('touchend',()=>setTimeout(out,1500));
 $('reach-rows').innerHTML='<table><tr><th>Day</th><th>Page views</th></tr>'+d.slice().reverse().map(r=>`<tr><td>${{nice(r.day)}}</td><td>${{n(r.views)}}</td></tr>`).join('')+'</table>'}}
document.querySelectorAll('[data-range]').forEach(b=>b.addEventListener('click',()=>{{range=+b.dataset.range;
 document.querySelectorAll('[data-range]').forEach(x=>x.setAttribute('aria-pressed',x===b));chart()}}));
const $$=x=>'$'+(x>=100?Math.round(x).toLocaleString('en-US'):x.toFixed(2));
function trend(){{const d=days.slice(0,-1).slice(-30);if(d.length<14)return null;const k=d.length,mx=(k-1)/2,my=sum(d)/k;
 let a=0,b=0;d.forEach((r,i)=>{{a+=(i-mx)*(r.views-my);b+=(i-mx)*(i-mx)}});const slope=b?a/b:0;let t=0;
 for(let i=k;i<k+30;i++)t+=Math.max(0,my+slope*(i-mx));return Math.round(t)}}
function worth(S){{const all=S.all||0,m=C.m,box=$('reach-worth');if(!all){{box.innerHTML='<p class="hint">Fills in once the first views are counted.</p>';return}}
 const tile=(v,l,sm)=>`<div class="reach-tile"><b>${{v}}</b><span>${{l}}</span>${{sm?`<small>${{sm}}</small>`:''}}</div>`;
 const fb=S.facebook||0,next=trend();
 const visits=Object.keys(SRC).reduce((t,k)=>t+(S[k]||0),0);
 box.innerHTML=(visits?tile($$(visits*m.cpc),'Market value, last 30 days',`What ${{n(visits)}} visits would cost to buy as Facebook ad clicks at $${{m.cpc.toFixed(2)}} each. Every visit is someone who chose to open the site, so it's priced like a click, not a scrolled-past ad view.`)
  :tile($$(all*m.cpm/1000),'Market value, last 30 days',`What ${{n(all)}} page views would cost as Facebook ad views at $${{m.cpm_low}} to $${{m.cpm_high}} per 1,000 (about $${{m.cpm}} on average)`))+
  tile(next===null?'Soon':n(next),'Projected views, next 30 days',next===null?'Needs two full weeks of counting first.':`If the trend of the last ${{Math.min(30,days.length-1)}} days holds`)+
  (fb?tile($$(fb*m.cpc),'Facebook visits, as ad clicks',`${{n(fb)}} visits from Facebook at $${{m.cpc.toFixed(2)}} per click`):'');
 if(days.length<15){{$('reach-spots').innerHTML='<p class="hint">What each ad spot costs per 1,000 views shows after two full weeks of counting. Before that, a monthly price divided by a few days of views gives silly numbers.</p>';return}}
 $('reach-spots').innerHTML=C.spots.map(sp=>{{const v=sp.where==='story'?(S.story||0):all;const base=next!==null&&sp.where==='all'?next:v;
  if(!base)return '';const lo=sp.price[0]/base*1000,hi=sp.price[1]/base*1000;
  return `<p class="reach-spot"><b>${{esc(sp.name)}} (${{sp.code}})</b>: $${{sp.price[0]}} to $${{sp.price[1]}} a month, seen on ${{n(base)}} ${{sp.where==='story'?'story page ':''}}views
  ${{next!==null&&sp.where==='all'?'(projected next 30 days)':'(last 30 days)'}}. That's <b>${{$$(lo)}} to ${{$$(hi)}} per 1,000 views</b>, compared with about $${{m.cpm}} on Facebook.</p>`}}).join('')}}
const SRC={{facebook:'Facebook',instagram:'Instagram',threads:'Threads',bluesky:'Bluesky',x:'X',google:'Google search','other-search':'Other search',newsletter:'Newsletter',push:'Alerts','other-sites':'Other websites',direct:'Direct / typed in'}};
function sources(S){{const rows=Object.keys(SRC).filter(k=>S[k]).map(k=>[SRC[k],S[k]]).sort((a,b)=>b[1]-a[1]);const top=rows.length?rows[0][1]:0;
 $('reach-src').innerHTML=rows.length?rows.map(([l,v])=>`<div class="reach-srcrow"><span>${{l}}</span><span class="reach-srcbar"><i style="width:${{Math.max(2,v/top*100)}}%"></i></span><b>${{n(v)}}</b></div>`).join(''):'<p class="hint">Fills in as visits are counted.</p>'}}
Promise.all([fetch(C.url+'reach_daily?select=day,views&order=day.asc',{{headers:H}}).then(r=>r.ok?r.json():Promise.reject(r.status)),
 fetch(C.url+'reach_summary?select=k,views',{{headers:H}}).then(r=>r.ok?r.json():[]).catch(()=>[])])
 .then(([rows,sm])=>{{days=fill(rows);tiles();chart();const S=Object.fromEntries(sm.map(r=>[r.k,r.views]));worth(S);sources(S)}})
 .catch(()=>{{$('reach-tiles').innerHTML='<p class="hint">Live numbers are unavailable right now. Please try again in a minute.</p>'}});
fetch(C.url+'reach_pages?select=path,views&order=views.desc&limit=5',{{headers:H}}).then(r=>r.ok?r.json():[]).then(rows=>{{
 $('reach-top').innerHTML=rows.length?rows.map(r=>`<li><a class="link" href="${{esc(r.path)}}">${{esc(C.names[r.path]||r.path)}}</a>: ${{n(r.views)}} ${{r.views===1?'view':'views'}}</li>`).join(''):'<li>Fills in as people read.</li>'}}).catch(()=>{{}});
}})();</script>"""


def render_ads_soon(cfg, stories):
    """Stand-in while advertising is paused, so old links don't 404. Kept out of search."""
    site = cfg["site_url"].rstrip("/")
    inner = f"""{page_title("Coming soon", "Advertising is paused", "We're not selling ad spots right now. Local businesses can still share news, deals and events for free.")}
<section class="wrap" style="text-align:center"><p><a class="btn solid" href="{e(site)}/submit.html">Share your news</a></p>
<p class="note">Questions? Email <a href="mailto:{e(cfg['submit_email'])}">{e(cfg['submit_email'])}</a>.</p></section>"""
    return shell(cfg, f"Advertising · {cfg['site_name']}", "Advertising on Sunny Mansfield is paused for now.",
                 f"{site}/advertise.html", inner, stories, index=False)


def render_advertise(cfg, stories):
    site = cfg["site_url"].rstrip("/")
    spots = "".join(f"""<article class="spot"><span class="code">Spot {x['spot']}</span><h3>{e(x['name'])}</h3>
<p>{e(x['where'])}.</p><p class="hint">{e(x['size'])}</p><span class="price">{e(x['price'])}</span></article>""" for x in AD_SPOTS)
    rules = "".join(f"<li><b>{t}</b> {d}</li>" for t, d in AD_RULES)
    tiers = "".join(f"""<article class="tier{' pick' if t.get('pick') else ''}">{'<span class="caps picked">Most popular</span>' if t.get('pick') else ''}
<h3>{e(t['name'])}</h3><p class="cost"><b>{t['price']}</b> {t['per']}</p><p class="hint">{e(t['best'])}</p>
<ul>{''.join(f'<li>{e(g)}</li>' for g in t['gets'])}</ul><a class="btn{' solid' if t.get('pick') else ''} sm" href="#ask">Choose {e(t['name'])}</a></article>""" for t in AD_TIERS)
    specials = "".join(f'<article class="spot"><h3>{e(n)}</h3><p>{e(d)}</p><span class="price">{e(pr)}</span></article>' for n, pr, d in AD_SPECIALS)
    deals = "".join(f"<li>{e(d)}</li>" for d in AD_DEALS)
    kit = (f'<a class="btn" href="{e(site)}/brand/Sunny-Mansfield-Media-Kit.pdf" download>Download the media kit (PDF)</a>'
           if (HERE / "brand" / "Sunny-Mansfield-Media-Kit.pdf").exists() else "")
    inner = f"""{page_title("Shop local!", "Advertise with us", "Put your business in front of neighbors who read, share and shop local. Every ad is labeled, and sponsors never decide what we cover.")}
<section class="wrap latest" id="spots"><h2 class="label">Ad spots</h2><div class="spots">{spots}</div>
<div class="more-row"><a class="btn solid" href="#ask">Ask about a spot</a>{kit}</div>
<p class="note" style="text-align:center">Prices are founding sponsor rates. Every paid sponsor is also thanked by name at the bottom of every page. Business spotlights and community posts are always free.</p></section>
<section class="wrap latest" id="packages"><h2 class="label">Packages</h2><div class="tiers">{tiers}</div>
<h3 class="hed" style="margin:32px 0 12px">Specialty spots</h3><div class="spots">{specials}</div>
<ul class="deals">{deals}</ul></section>
<section class="wrap latest" id="requirements"><h2 class="label">Ad requirements</h2><ul class="reqs">{rules}</ul></section>
<section class="wrap formbox" id="ask"><h2 class="label">Ask about advertising</h2>{sunny_form(cfg, "ask-form", "Advertise", [
        field("business", "Business name", req=True),
        field("name", "Your name", req=True),
        field("email", "Email", "email", True),
        field("contact", "Phone", "tel"),
        field("interest", "Interested in", "select", opts=[f"{t['name']} package" for t in AD_TIERS] + [n for n, _, _ in AD_SPECIALS] + [f"{x['spot']}: {x['name']}" for x in AD_SPOTS] + ["Not sure yet"], extra="Interested in"),
        field("summary", "Anything else?", "textarea", hint="Dates you'd like, and whether you need help making the ad."),
    ], "Send", title_tpl="Ad inquiry: {business}")}</section>"""
    return shell(cfg, f"Advertise · {cfg['site_name']}", "Ad spots, prices and requirements for advertising on Sunny Mansfield.",
                 f"{site}/advertise.html", inner, stories, extra=form_script(cfg))


# ---------- Design services from Ofgeneration LLC, the company that publishes Sunny Mansfield ----------
# Prices and contact details live in config.json "design_services". A blank price shows "Custom quote",
# so the page never shows a made-up number. Inquiries land in the admin Ads tab as "Design inquiry: <business>".
DESIGN_SERVICES = [
    {"key": "website", "name": "Website redesign", "pick": True,
     "best": "For businesses whose site is out of date, hard to use on a phone, or missing the basics.",
     "gets": ["A fast site that works on phones first", "Hours, address, map, phone and menu where people look for them",
              "Online ordering or a shop when you need one (Shopify, Square and more)",
              "Set up so Google can find you: titles, descriptions and photo alt text",
              "Your own social links, photos and story, not template filler"]},
    {"key": "branding", "name": "Logo and branding",
     "best": "For new businesses, or ones ready for a fresh look.",
     "gets": ["A logo in full color, one color and reversed", "Colors and fonts that work together",
              "Files for signs, shirts, menus and the web", "A one-page brand guide so everything matches"]},
    {"key": "social", "name": "Social media graphics",
     "best": "For businesses that post on Facebook and Instagram and want to look sharp doing it.",
     "gets": ["Profile picture and cover photo sized for each platform", "Post and story templates you can reuse",
              "Graphics for specials, events and holidays", "Flyers that look good printed or posted"]},
]
# Sites we've built, shown as "Recent work" on design.html. Images are real screenshots in assets/services/.
DESIGN_WORK = [
    ("work-sunny.jpg", "Sunny Mansfield", "The site you're on: a daily good-news paper for Richland County, with its own logo, Facebook graphics and newsletter.", ""),
    ("work-droptable.jpg", "Drop Table", "A free coding course told through a rare-sneaker shop in Atlanta, with its own characters and story.", "https://bashfromohio.github.io/droptable/"),
    ("work-tally.jpg", "Tally", "A grading helper for teachers that works inside Google Classroom.", ""),
    ("work-spark.jpg", "SPARK Digital", "A year-round platform that keeps high school students connected to mentors, careers and opportunities.", ""),
]
DESIGN_STEPS = [
    ("Tell us what you need.", "Fill in the form below. It takes two minutes."),
    ("We take a look.", "We review your current site and social pages and get back to you within two business days with ideas and a price."),
    ("We build it together.", "You see drafts along the way, and nothing goes live until you say it's right."),
    ("You own it.", "Your files, your domain and your accounts stay yours."),
]


def design_cfg(cfg):
    d = cfg.get("design_services") or {}
    return {"company": d.get("company") or "Ofgeneration LLC", "email": d.get("email") or "", "phone": d.get("phone") or "",
            "prices": d.get("prices") or {}, "price_note": d.get("price_note") or ""}


def render_design(cfg, stories):
    site = cfg["site_url"].rstrip("/")
    d = design_cfg(cfg)
    tiers = ""
    for s in DESIGN_SERVICES:
        price = (d["prices"].get(s["key"]) or "").strip()
        cost = f'<p class="cost"><b>{e(price)}</b></p>' if price else '<p class="cost"><b style="font-size:24px">Custom quote</b></p>'
        tiers += (f'<article class="tier{" pick" if s.get("pick") else ""}">'
                  f'{"<span class=" + chr(34) + "caps picked" + chr(34) + ">Most asked for</span>" if s.get("pick") else ""}'
                  f'<h3>{e(s["name"])}</h3>{cost}<p class="hint">{e(s["best"])}</p>'
                  f'<ul>{"".join(f"<li>{e(g)}</li>" for g in s["gets"])}</ul>'
                  f'<a class="btn{" solid" if s.get("pick") else ""} sm" href="#ask">Ask about {e(s["name"].lower())}</a></article>')
    steps = "".join(f"<li><b>{e(t)}</b> {e(x)}</li>" for t, x in DESIGN_STEPS)
    work = ""
    for img, name, about, url in DESIGN_WORK:
        if not (HERE / "assets" / "services" / img).exists():
            continue
        pic = f'<img src="/assets/services/{img}" alt="The {e(name)} website" loading="lazy" width="960" height="527">'
        link = f'<a class="link" href="{e(url)}" target="_blank" rel="noopener">Visit {e(name)}</a>' if url else ""
        work += f'<article class="work">{pic}<h3>{e(name)}</h3><p>{e(about)}</p>{link}</article>'

    reach = []
    if d["email"]:
        reach.append(f'email <a class="link" href="mailto:{e(d["email"])}?subject=Design%20services">{e(d["email"])}</a>')
    if d["phone"]:
        reach.append(f'call <a class="link" href="tel:{e(re.sub(r"[^0-9+]", "", d["phone"]))}">{e(d["phone"])}</a>')
    reach = f'<p class="note" style="text-align:center">Rather talk first? {(lambda t: t[:1].upper() + t[1:])(" or ".join(reach))}.</p>' if reach else ""
    note = f'<p class="note" style="text-align:center">{e(d["price_note"])}</p>' if d["price_note"] else ""
    inner = f"""{page_title("Look as good as you are", "Design services for local businesses", f"Websites, logos and social media graphics from {e(d['company'])}, the Mansfield company behind Sunny Mansfield. Built for Richland County businesses, at small-business prices.")}
<section class="wrap"><p style="max-width:68ch;margin:0 auto 24px;font-size:16px;line-height:1.7;color:var(--text-2)">We see a lot of great local businesses whose websites don't do them justice: no hours, no address, a menu that's
hard to find, or photos that won't load on a phone. Customers check your site before they visit. We'll help it say what makes you worth the trip.
Sunny Mansfield itself is our work, from the logo to the site you're reading now.</p></section>
<section class="wrap latest" id="services"><h2 class="label">What we do</h2><div class="tiers">{tiers}</div>{note}
<div class="more-row"><a class="btn solid" href="#ask">Get a free look at your site</a></div></section>
<section class="wrap latest" id="work"><h2 class="label">Recent work</h2><div class="workgrid">{work}</div></section>
<section class="wrap latest" id="how"><h2 class="label">How it works</h2><ul class="reqs">{steps}</ul></section>
<section class="wrap formbox" id="ask"><h2 class="label">Ask about design work</h2>{sunny_form(cfg, "design-form", "Advertise", [
        field("business", "Business name", req=True),
        field("name", "Your name", req=True),
        field("email", "Email", "email", True),
        field("contact", "Phone", "tel"),
        field("link", "Current website or Facebook page", "url"),
        field("interest", "What do you need?", "select", opts=[s["name"] for s in DESIGN_SERVICES] + ["More than one of these", "Not sure yet"], extra="Design service"),
        field("budget", "Budget", "select", opts=["Under $500", "$500 to $1,500", "$1,500 to $5,000", "Over $5,000", "Not sure yet"], extra="Budget"),
        field("when", "When do you need it?", "select", opts=["As soon as possible", "Within a month", "In the next few months", "Just exploring"], extra="Timeline"),
        field("summary", "Tell us about your business", "textarea", hint="What you sell, what you like or don't like about your current look, and anything you've seen that you love."),
    ], "Send", title_tpl="Design inquiry: {business}")}{reach}</section>"""
    return shell(cfg, f"Website, Logo and Social Media Design in Mansfield, Ohio · {cfg['site_name']}",
                 f"Website redesigns, logos and branding, and social media graphics for Mansfield and Richland County businesses, from {d['company']}.",
                 f"{site}/design.html", inner, stories, extra=form_script(cfg))


# ---------- Admin "Goals" tab: where the site stands against the $75K-a-month goal ----------
# Rough planning numbers, not measurements. Replace them with real ones as they come in
# (AdSense shows your real RPM once it's approved). Everything live on the tab comes from the database.
GOALS = {
    "monthly_goal": 75000,
    "adsense_rpm": (2, 10),          # rough display-ad earnings per 1,000 page views for a US local site
    "sponsor_per_sub": (10, 20),     # rough yearly newsletter sponsor income per subscriber, once sponsors are selling
    "views_ladder": [1000, 5000, 10000, 25000, 50000, 100000, 250000, 500000, 1000000, 2500000],
    "news_ladder": [100, 1000, 5000, 10000, 25000, 50000],
    "originals_ladder": [10, 30, 60, 100, 200],
    "news_steps": {100: "proof people outside your circle want it", 1000: "enough to pitch a first newsletter sponsor",
                   5000: "steady sponsor income is realistic"},
}


def newsletter_count():
    """Newsletter subscribers: live from beehiiv when BEEHIIV_API_KEY is set (a GitHub secret), else social.json."""
    key = os.environ.get("BEEHIIV_API_KEY", "").strip()
    pub = os.environ.get("BEEHIIV_PUBLICATION_ID", "pub_5144e321-f3e4-4ec9-9169-ecf21300b73a").strip()
    if key:
        try:
            req = urllib.request.Request(f"https://api.beehiiv.com/v2/publications/{pub}?expand[]=stats",
                                         headers={"Authorization": f"Bearer {key}", "User-Agent": "sunny-mansfield"})
            st = json.loads(urllib.request.urlopen(req, timeout=20).read())["data"]["stats"]
            print(f"  Newsletter: {st.get('active_subscriptions')} subscribers (live from beehiiv)", file=sys.stderr)
            return {"subscribers": int(st.get("active_subscriptions") or 0), "open_rate": st.get("average_open_rate"),
                    "click_rate": st.get("average_click_rate"), "updated": eastern().strftime("%Y-%m-%d"), "live": True}
        except Exception as ex:
            print(f"  Newsletter: beehiiv lookup failed ({ex}); using social.json")
    try:
        n = json.loads((HERE / "social.json").read_text())["newsletter"]
        return {**n, "live": False}
    except Exception:
        return None


def goals_panel(cfg, stories):
    """The admin Goals tab. Build-time facts (stories, Facebook, newsletter, ad spots) go in as JSON;
    page views and the review queue are read live in the editor's browser."""
    now = datetime.now(timezone.utc)
    month = [s for s in stories if s["date"] > now - timedelta(days=30)]
    originals = sum(1 for s in month if s.get("community"))
    fb = facebook_posts()
    spots = [(s["spot"], s["name"], spot_price(s["spot"])) for s in AD_SPOTS if s["spot"] != "S1" and spot_price(s["spot"])]
    data = {"goal": GOALS["monthly_goal"], "rpm": GOALS["adsense_rpm"], "sps": GOALS["sponsor_per_sub"],
            "vl": GOALS["views_ladder"], "nl": GOALS["news_ladder"], "ol": GOALS["originals_ladder"],
            "nsteps": GOALS["news_steps"], "originals": originals, "feed": len(month) - originals,
            "fb": fb, "news": newsletter_count(), "spots": [{"code": c, "name": n, "price": p} for c, n, p in spots],
            "sold": len(cfg.get("ads") or []), "ads_open": bool(cfg.get("ads_open")),
            "adsense": bool(cfg.get("adsense_client")), "giveaway": giveaway_open(cfg),
            "today": eastern().strftime("%Y-%m-%d"),
            "url": cfg["supabase_url"].rstrip("/") + "/rest/v1/", "key": cfg["supabase_anon_key"]}
    js = GOALS_JS.replace("__DATA__", script_json(data))
    return f"""<div id="goals-ed" hidden><style>{GOALS_CSS}</style>
<div class="box gl-hero"><span class="caps kicker">The big goal</span><h2 class="hed">$75,000 a month from sunnymansfield.com</h2>
<div id="gl-hero"><p class="hint">Loading…</p></div></div>
<h3 class="hed gl-h">Where the money will come from</h3>
<p class="hint">Each way the site can earn, what it brings in today, and what it would take to get there. Estimates are labeled; live numbers update every time you open this tab.</p>
<div id="gl-engines" class="gl-grid"></div>
<h3 class="hed gl-h">Next milestones</h3><div id="gl-miles"></div>
<h3 class="hed gl-h">This week's focus</h3><ol id="gl-focus" class="gl-focus"></ol>
<h3 class="hed gl-h">Content and review, last 30 days</h3><div id="gl-queue" class="reach-tiles"></div><div id="gl-reasons"></div>
<p class="hint gl-note">How these numbers work: page views and visits come from the site's own counter. Newsletter subscribers come from beehiiv
(<span id="gl-newsrc"></span>). Ad prices come from the Advertise page. The AdSense earnings rate (${GOALS["adsense_rpm"][0]} to ${GOALS["adsense_rpm"][1]} per 1,000 views)
and newsletter sponsor value (${GOALS["sponsor_per_sub"][0]} to ${GOALS["sponsor_per_sub"][1]} per subscriber a year) are rough planning guesses. Swap them for real numbers in <code>GOALS</code> in build.py once AdSense and sponsors are live.</p>
<script>{js}</script></div>"""


GOALS_CSS = """
.gl-h{margin:28px 0 6px}.gl-hero .big{font-size:40px;font-weight:700;color:#012438;font-variant-numeric:tabular-nums}
.gl-bar{height:14px;border:3px solid #012438;background:#fff;margin:8px 0;position:relative}.gl-bar i{display:block;height:100%;background:#d9531e;min-width:2px}
.gl-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px;margin:14px 0}
.gl-card{background:#fff;border:3px solid #012438;padding:14px 16px}.gl-card h4{margin:0 0 4px;font-size:18px}
.gl-card .now{font-size:26px;font-weight:700;color:#012438;font-variant-numeric:tabular-nums}.gl-card p{margin:6px 0;font-size:15px;color:#3e5a6b}
.gl-tag{display:inline-block;font-size:11px;letter-spacing:.08em;text-transform:uppercase;padding:2px 6px;border:2px solid #012438;margin-left:6px;vertical-align:middle}
.gl-mile{margin:12px 0}.gl-mile .row1{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap}.gl-mile small{color:#3e5a6b}
.gl-focus li{margin:8px 0;max-width:70ch}.gl-note{margin-top:26px}.gl-reasons li{margin:4px 0}
"""

GOALS_JS = r"""
window.SMgoals=async function(sb){const D=__DATA__,$=id=>document.getElementById(id);
const n=x=>Math.round(x).toLocaleString('en-US'),$$=x=>'$'+(x>=1000?n(x):x>=100?Math.round(x):x.toFixed(2));
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const bar=p=>`<div class="gl-bar" role="img" aria-label="${Math.round(p)} percent"><i style="width:${Math.min(100,Math.max(0,p))}%"></i></div>`;
const next=(v,l)=>l.find(x=>x>v)||l[l.length-1],prev=(v,l)=>[0,...l].filter(x=>x<=v).pop();
const H={apikey:D.key,Authorization:'Bearer '+D.key};
let views=0,visits=0,daily=[];
try{const sm=await fetch(D.url+'reach_summary?select=k,views',{headers:H}).then(r=>r.ok?r.json():[]);
 const S=Object.fromEntries(sm.map(r=>[r.k,r.views]));views=S.all||0;
 visits=['facebook','instagram','threads','bluesky','x','google','other-search','newsletter','push','other-sites','direct'].reduce((t,k)=>t+(S[k]||0),0);
 daily=await fetch(D.url+'reach_daily?select=day,views&order=day.asc',{headers:H}).then(r=>r.ok?r.json():[])}catch(x){}
const days=daily.filter(r=>r.views>0),span=days.length?Math.max(1,Math.round((Date.parse(D.today)-Date.parse(days[0].day))/864e5)+1):0;
const last7=daily.slice(-8,-1).reduce((t,r)=>t+r.views,0),prev7=daily.slice(-15,-8).reduce((t,r)=>t+r.views,0);
const pace=span&&span<30?views/span*30:views;  // what a full month looks like at today's pace
const subs=D.news?D.news.subscribers:0;
// Income today: only what is actually coming in. Nothing is sold yet, so this stays honest at $0 until it changes.
const income=0;
$('gl-hero').innerHTML=`<p><span class="big">${$$(income)}</span> <span class="hint">of ${$$(D.goal)} a month</span></p>${bar(income/D.goal*100)}
<p class="hint">No income yet: AdSense is ${D.adsense?'set up and waiting for approval':'not set up'}, ${D.sold?D.sold+' ad spot(s) sold':'no ad spots sold'}, and the newsletter and store aren't selling yet.
That's expected for a site this new. The useful number right now is the audience, because every income source below grows from it.</p>`;
// Engines
const [r1,r2]=D.rpm,needLo=D.goal/r2*1000,needHi=D.goal/r1*1000;
const spotLo=D.spots.reduce((t,s)=>t+s.price[0],0),spotHi=D.spots.reduce((t,s)=>t+s.price[1],0);
const [s1,s2]=D.sps,newsLo=subs*s1/12,newsHi=subs*s2/12;
const card=(t,tag,now,lines)=>`<div class="gl-card"><h4>${t}<span class="gl-tag">${tag}</span></h4><div class="now">${now}</div>${lines.map(l=>`<p>${l}</p>`).join('')}</div>`;
$('gl-engines').innerHTML=
 card('Display ads (AdSense)',D.adsense?'Waiting for approval':'Not set up',`${$$(views*r1/1000)} to ${$$(views*r2/1000)}`,
  [`What last 30 days' ${n(views)} page views <i>would</i> earn at an estimated $${r1} to $${r2} per 1,000 views.`,
   `<b>To reach $75K from ads alone:</b> about ${n(needLo/1e6*10)/10}M to ${n(needHi/1e6*10)/10}M page views a month, roughly ${n(needLo/Math.max(views,1))}× today. Ads alone won't get there, but they grow with every visitor.`])+
 card('Local ad spots',D.ads_open?'Open':'Paused',`${$$(spotLo)} to ${$$(spotHi)}`,
  [`A month's income if each of the ${D.spots.length} spots on the Advertise page sells once, at today's founding prices. ${D.sold?D.sold+' sold so far.':'None sold yet.'}`,
   `Prices can rise as views grow. At 25,000 views a month the top banner's $300 is about $12 per 1,000 views, in line with Facebook.`])+
 card('Newsletter sponsors','Building the list',`${n(subs)} subscribers`,
  [subs?`Worth roughly ${$$(newsLo)} to ${$$(newsHi)} a month once sponsors are selling (est. $${s1} to $${s2} per subscriber a year).`:'Waiting for the first subscriber count.',
   `<b>To reach $75K from the newsletter alone:</b> about ${n(D.goal*12/s2)} to ${n(D.goal*12/s1)} subscribers, more than a third of Richland County. Sponsors usually start paying around 1,000 to 5,000.`])+
 card('Online store','Planned','Not open',['Print-on-demand merch and local makers\' goods on a separate Shopify store.','Store income depends on traffic too: more readers, more shoppers.']);
// Milestones
const mile=(label,v,ladder,unit,note)=>{const a=prev(v,ladder),b=next(v,ladder),p=b>a?(v-a)/(b-a)*100:100;
 return `<div class="gl-mile"><div class="row1"><b>${label}</b><span>${n(v)} ${unit} → next goal <b>${n(b)}</b></span></div>${bar(v/b*100)}<small>${note(b,v)}</small></div>`};
const growth=prev7?Math.round((last7-prev7)/prev7*100):null;
$('gl-miles').innerHTML=
 mile('Page views, last 30 days',views,D.vl,'views',(b,v)=>`${span&&span<30?`Counting for ${span} days so far; a full month at this pace is about ${n(pace)}. `:''}${growth!==null?`Last 7 days: ${n(last7)} views, ${growth>=0?'up':'down'} ${Math.abs(growth)}% from the week before.`:'Week-over-week change shows after two weeks of counting.'}`)+
 mile('Visits, last 30 days',visits,D.vl.map(x=>Math.round(x/2)),'visits',()=>`People who opened the site (one person reading three stories is one visit and three views).`)+
 mile('Newsletter subscribers',subs,D.nl,'',(b)=>`${D.nsteps[b]?n(b)+' is '+D.nsteps[b]+'. ':''}${D.news&&D.news.open_rate?`Open rate ${Math.round(D.news.open_rate)}%, well above the usual 40 to 50%.`:''}`)+
 mile('Original stories, last 30 days',D.originals,D.ol,'stories',()=>`Stories sent in through the site, next to ${n(D.feed)} news stories from other outlets. Originals are what bring people back to sunnymansfield.com instead of the source.`)+
 (D.fb?mile('Facebook posts, last 30 days',D.fb.posts,[100,300,600,900],'posts',()=>`About ${D.fb.per_day} a day. Facebook is the biggest source of visits right now.`):'');
// Focus: plain rules on the numbers, most urgent first
const f=[];
if(subs<100)f.push(`<b>Grow the newsletter to 100.</b> ${D.giveaway?`The giveaway (${esc(D.giveaway.prize)}) runs through ${new Date(D.giveaway.ends+'T12:00').toLocaleDateString('en-US',{month:'long',day:'numeric'})}. Pin it on Facebook and mention it in every post this week.`:'Give people a reason to sign up, like a giveaway or a weekly best-of.'}`);
if(D.originals<30)f.push(`<b>Publish more originals.</b> ${D.originals} this month; aim for one a day. Ask schools, churches, teams and businesses to send stories, and reject posts that miss the who, what, where, when or why so the bar stays high.`);
if(views<5000)f.push(`<b>Get to 5,000 page views a month.</b> Every Facebook post should link back to a story on the site, not to the original outlet.`);
if(!D.sold&&views>=10000)f.push(`<b>Open the ad spots.</b> You have enough reach to pitch founding sponsors.`);
if(!D.sold&&views<10000)f.push(`<b>Line up founding sponsors for later.</b> Keep a list of 10 local businesses to pitch once views pass 10,000 a month.`);
$('gl-focus').innerHTML=f.map(x=>`<li>${x}</li>`).join('');
$('gl-newsrc').textContent=D.news?(D.news.live?'live, checked '+D.news.updated:'last checked '+(D.news.updated||'by hand')):'not counted yet';
// Queue health (editors only, needs the signed-in session)
const since=new Date(Date.now()-30*864e5).toISOString(),SK='("Headline","Hide","Bracket","Link","Join the team","Advertise")';
const cnt=async q=>{const {count}=await q;return count||0};
const base=()=>sb.from('submissions').select('id',{count:'exact',head:true}).not('section','in',SK);
const [waiting,approved,rejected,verified]=await Promise.all([cnt(base().eq('status','pending')),
 cnt(base().eq('status','approved').gte('created_at',since)),cnt(base().eq('status','rejected').gte('created_at',since)),
 cnt(sb.from('verified').select('email',{count:'exact',head:true}))]);
const tile=(v,l,s)=>`<div class="reach-tile"><b>${v}</b><span>${l}</span>${s?`<small>${s}</small>`:''}</div>`;
const tot=approved+rejected;
$('gl-queue').innerHTML=tile(n(waiting),'Waiting for review',waiting?'Clear these first: the Waiting tab.':'All caught up.')+
 tile(n(approved),'Approved')+tile(n(rejected),'Rejected',tot?Math.round(rejected/tot*100)+'% of reviewed posts':'')+
 tile(n(verified),'Verified contributors','Their posts skip review.');
const {data:rs}=await sb.from('submissions').select('review_note').eq('status','rejected').gte('created_at',since).not('review_note','is',null);
const by={};(rs||[]).forEach(r=>{const k=(r.review_note||'').split(': ')[0];by[k]=(by[k]||0)+1});
const top=Object.entries(by).sort((a,b)=>b[1]-a[1]);
$('gl-reasons').innerHTML=top.length?'<p class="caps kicker">Why posts were rejected</p><ul class="gl-reasons">'+top.map(([k,v])=>`<li>${esc(k)}: <b>${v}</b></li>`).join('')+'</ul>':'<p class="hint">Rejection reasons will add up here as editors pick them.</p>'};
"""


def newsletter_panel(cfg, stories):
    """Admin 'Newsletter' tab: a ready-to-paste weekly best-of for beehiiv, built from the last 7 days.
    Originals come first because they bring readers back to sunnymansfield.com; then the best news with photos."""
    now = datetime.now(timezone.utc)
    week = [s for s in stories if s["date"] > now - timedelta(days=7) and s.get("section") != "life"]
    originals = [s for s in week if s.get("community")][:4]
    news = [s for s in week if not s.get("community") and s.get("image")][:6 - min(len(originals), 3)]
    picks = originals + news
    give = (cfg.get("newsletter") or {}).get("giveaway") or {}
    subject = f"This week in Mansfield: {picks[0]['title']}" if picks else "This week in Mansfield"
    items = "".join(
        f'<h3><a href="{e(page_url(cfg, s))}">{e(s["title"])}</a></h3>'
        + (f'<p><img src="{e(s["image"])}" alt="" width="560" style="max-width:100%"></p>' if s.get("image") else "")
        + f'<p>{e((s.get("summary") or "")[:280])}{"…" if len(s.get("summary") or "") > 280 else ""}</p>'
        + f'<p><a href="{e(page_url(cfg, s))}">Read it on Sunny Mansfield &rarr;</a></p>' for s in picks)
    promo = (f'<h3>Win {e(give["prize"])}</h3><p>Every subscriber is entered. Forward this email to a friend so they can sign up too.</p>'
             if giveaway_open(cfg) else "")
    body = (f'<p>Good morning, Mansfield! Here are the stories that made us smile this week.</p>{items}{promo}'
            f'<p>Know someone doing great things? <a href="{e(cfg["site_url"].rstrip("/"))}/submit.html">Tell us about it</a>.</p>')
    reel = f"""<div class="box" style="margin-bottom:16px"><span class="caps kicker">Facebook Reel</span><h2 class="hed">This week's Reel</h2>
<p class="hint">About 30 seconds, made automatically from the week's 7 most-read neighbor stories and their real photos. It refreshes with the site.
It posts to the Sunny Mansfield Facebook Page every Friday evening on its own. To post it yourself, download it and paste the caption.</p>
<video id="reel-v" src="{e(cfg["site_url"].rstrip("/"))}/reel/this-week.mp4" controls playsinline preload="metadata" style="width:100%;max-width:300px;border:3px solid #012438;display:block;margin:10px 0"></video>
<div class="row"><a class="btn sm solid" href="{e(cfg["site_url"].rstrip("/"))}/reel/this-week.mp4" download="sunny-mansfield-this-week.mp4">Download the Reel</a>
<button class="btn sm" type="button" id="reel-cap">Copy caption</button></div>
<p class="hint" id="reel-msg"></p>
<h2 class="hed" style="margin-top:18px">Today's Reel, with a link</h2>
<p class="hint">Today's best neighbor stories as a short Reel. Post it from your phone on the Sunny Mansfield Page: download it, tap Reel,
paste the caption, then use <b>Add link</b> (a Meta One perk, up to 8 Facebook Reels a month) and paste the story link.</p>
<video id="reel-dv" src="{e(cfg["site_url"].rstrip("/"))}/reel/today.mp4" controls playsinline preload="metadata" style="width:100%;max-width:300px;border:3px solid #012438;display:block;margin:10px 0"></video>
<div class="row"><a class="btn sm solid" href="{e(cfg["site_url"].rstrip("/"))}/reel/today.mp4" download="sunny-mansfield-today.mp4">Download today's Reel</a>
<button class="btn sm" type="button" id="reel-dcap">Copy caption</button><button class="btn sm" type="button" id="reel-dlink">Copy story link</button></div>
<p class="hint" id="reel-dmsg"></p>
<script>(()=>{{const site='{e(cfg["site_url"].rstrip("/"))}',v=document.getElementById('reel-dv'),m=document.getElementById('reel-dmsg');let cap='',link='';
v.onerror=()=>{{m.textContent='No Reel today yet: it needs at least 3 neighbor stories with photos from the last few days.'}};
fetch(site+'/reel/today-caption.txt',{{cache:'no-store'}}).then(r=>r.ok?r.text():'').then(t=>{{cap=t}});
fetch(site+'/reel/today-stories.json',{{cache:'no-store'}}).then(r=>r.ok?r.json():[]).then(a=>{{const u=(a[0]||{{}}).url;
if(u){{link=u+(u.includes('?')?'&':'?')+'utm_source=facebook&utm_medium=reel_link&utm_campaign=daily_reel';m.textContent='Link: '+(a[0].title||u)}}}}).catch(()=>{{}});
const cp=(id,get,label)=>{{const b=document.getElementById(id);b.onclick=async()=>{{const t=get();if(!t)return;await navigator.clipboard.writeText(t);b.textContent='Copied';setTimeout(()=>b.textContent=label,1500)}}}};
cp('reel-dcap',()=>cap,'Copy caption');cp('reel-dlink',()=>link||site+'/','Copy story link')}})()</script>
<script>(()=>{{const v=document.getElementById('reel-v'),m=document.getElementById('reel-msg'),b=document.getElementById('reel-cap');let cap='';
v.onerror=()=>{{m.textContent='No Reel this week yet: it needs at least 2 neighbor stories with photos from the last 7 days.'}};
fetch('{e(cfg["site_url"].rstrip("/"))}/reel/caption.txt',{{cache:'no-store'}}).then(r=>r.ok?r.text():'').then(t=>{{cap=t}});
b.onclick=async()=>{{if(!cap)return;await navigator.clipboard.writeText(cap);b.textContent='Copied';setTimeout(()=>b.textContent='Copy caption',1500)}}}})()</script></div>"""
    return f"""<div id="news-ed" hidden>{reel}<div class="box"><span class="caps kicker">Weekly newsletter</span><h2 class="hed">This week's draft</h2>
<p class="hint">Built from the last 7 days ({len(originals)} original{"" if len(originals) == 1 else "s"}, {len(news)} news). Copy it, paste into a new beehiiv post, and edit before sending.
It refreshes every 15 minutes. Originals go first because they bring readers back to the site.</p>
<p><b>Subject:</b> <span id="nl-subject">{e(subject)}</span></p>
<div class="row"><button class="btn sm solid" type="button" id="nl-copy">Copy newsletter</button><button class="btn sm" type="button" id="nl-copy-subj">Copy subject</button></div>
<div id="nl-body" class="nl-body" style="background:#fff;border:3px solid #012438;padding:16px;margin-top:12px;max-width:640px">{body if picks else '<p class="hint">No stories in the last 7 days yet.</p>'}</div>
<script>(()=>{{const cp=async(html,text,b)=>{{try{{await navigator.clipboard.write([new ClipboardItem({{'text/html':new Blob([html],{{type:'text/html'}}),'text/plain':new Blob([text],{{type:'text/plain'}})}})])}}catch(x){{await navigator.clipboard.writeText(text)}}b.textContent='Copied';setTimeout(()=>b.textContent=b.id==='nl-copy'?'Copy newsletter':'Copy subject',1500)}};
document.getElementById('nl-copy').onclick=e=>{{const n=document.getElementById('nl-body');cp(n.innerHTML,n.innerText,e.target)}};
document.getElementById('nl-copy-subj').onclick=e=>{{const t=document.getElementById('nl-subject').textContent;cp(t,t,e.target)}}}})()</script></div></div>"""


def jev_panel(cfg, stories, known=()):
    """The admin page's Jev tab: stories ranked by how likely they are to be shared, sponsor leads (stories that feature
    a local business) and story leads (people worth their own feature). Built from insights.py on every build."""
    news = [s for s in stories if s["section"] != "life"]
    scored = [s for s in news if s.get("share") is not None]
    if not scored:
        body = ('<p class="hint">Jev hasn\'t scored any stories yet. Once the <b>TYPESAFE_API_KEY</b> GitHub secret is set, '
                'this fills in on the next build (within 15 minutes).</p>')
        return f'<div id="jev-ed" hidden><div class="box"><span class="caps kicker">Jev</span><h2 class="hed">Story scores and leads</h2>{body}</div></div>'

    def row(s, extra=""):
        url = page_url(cfg, s) if s.get("id") else s.get("link") or ""
        when = eastern(s["date"]).strftime("%b %-d") if s.get("date") else ""
        return (f'<li><a class="link" href="{e(url)}">{e(s["title"])}</a> <span class="hint">{e(s.get("source") or "")} · {e(when)}'
                f'{" · posted by a neighbor" if s.get("community") else ""}{extra}</span></li>')

    top = sorted(scored, key=lambda s: -(s.get("share") or 0))[:25]
    peak = cfg.get("facebook_peak_hours") or []
    peak_txt = (" and ".join(datetime(2000, 1, 1, h).strftime("%-I %p") for h in peak) + " Eastern") if peak else "no set times"
    share = "".join(row(s, f' · <b>{s["share"]:.1f}</b> of 3') for s in top)
    leads = insights.sponsor_leads(news, known)
    biz = "".join(row(s, (" · mentions " + ", ".join(e(n) for n in s["known"])) if s["known"] else "") for s in leads[:40]) \
        or '<li class="hint">None right now.</li>'
    ideas = "".join(row(s, f' · {round(s["lead"] * 100)}%') for s in insights.story_leads(news)[:25]) or '<li class="hint">None right now.</li>'
    topics = {}
    for s in news:
        topics[insights.topic_of(s)] = topics.get(insights.topic_of(s), 0) + 1
    chips = " · ".join(f'<a class="link" href="/topics/{k}.html">{e(insights.TOPICS[k][0])}</a> {n}'
                       for k, n in sorted(topics.items(), key=lambda kv: -kv[1]) if k in insights.TOPICS)
    return f"""<div id="jev-ed" hidden>
<div class="box"><span class="caps kicker">Jev · share scores</span><h2 class="hed">Most likely to be shared</h2>
<p class="hint">Jev scores every story from 0 to 3 on how likely Mansfield people are to share it. Neighbor stories scoring {insights.PEAK_SHARE:.1f} or more
go to Facebook at the next peak hour ({e(peak_txt)}; change them in config.json "facebook_peak_hours"). Everything else still posts as usual.</p><ol>{share}</ol></div>
<div class="box"><span class="caps kicker">Jev · sponsor leads</span><h2 class="hed">Stories that feature a local business</h2>
<p class="hint">Businesses in the news are good people to tell "you were featured on Sunny Mansfield." This is a list for you only; nothing is sent to anyone.</p><ul>{biz}</ul></div>
<div class="box"><span class="caps kicker">Jev · story leads</span><h2 class="hed">People worth their own story</h2>
<p class="hint">News-feed stories that mention a person, group or effort that could carry a Sunny Mansfield feature of their own. What people type into the weekly poll is sorted into story leads in your poll results email.</p><ul>{ideas}</ul></div>
<div class="box"><span class="caps kicker">Jev · topics</span><h2 class="hed">Topic pages</h2><p class="hint">{chips or "None yet."} · <a class="link" href="/this-weekend.html">This weekend</a></p></div>
</div>"""


def render_admin(cfg, stories, headline=None, known=()):
    site = cfg["site_url"].rstrip("/")
    if not backend_on(cfg):
        inner = (page_title("Editors only", "Admin", "The review queue isn't connected yet. Follow BACKEND.md in the repository, "
                            "then send the project URL and anon key to whoever builds the site."))
        return shell(cfg, f"Admin · {cfg['site_name']}", "Editors only.", f"{site}/admin.html", inner, stories, index=False)
    conf = json.dumps({"url": cfg["supabase_url"], "key": cfg["supabase_anon_key"]})
    news = [s for s in stories if s["section"] != "life"][:40]

    def pick_row(s):
        src = s.get("image") or ""
        src = src if src.startswith("https://") else ("/" + src if src else "")
        img = f'<img src="{e(src)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">' if src else ""
        now = s is headline
        btn = ('<span class="caps kicker">Headline now</span>' if now else
               f'<button class="btn sm solid" type="button" data-head="{e(json.dumps({"title": s["title"], "link": s["link"]}))}">Make headline</button>')
        if s.get("community"):
            btn += '<span class="hint">Posted through the site: take it down under Approved.</span>'
        else:
            btn += (f'<button class="btn sm ghost" type="button" data-hide="{e(json.dumps({"title": s["title"], "link": s["link"]}))}">'
                    'Remove from site</button>')
        return (f'<article class="qitem pick{" on" if now else ""}"><span class="qphoto">{img}</span><div class="qbody">'
                f'<span class="caps kicker">{e(s.get("label") or SECTION_NAMES[s["section"]])} · {e(s["source"])}</span><h3 class="hed">{e(s["title"])}</h3>'
                f'<div class="share">{btn}</div></div></article>')
    current = (f'Right now the headline is <b>{e(headline["title"])}</b>, picked by an editor.' if headline
               else "Right now the site picks the headline on its own: the newest story with a photo.")
    picker = f"""<div id="headline-ed" hidden><div class="box"><span class="caps kicker">Front page</span><h2 class="hed">Pick the headline</h2>
<p class="hint">{current} Your pick stays at the top until you pick another one or the story leaves the site. Changes show within 15 minutes.</p>
<div class="share"><button class="btn sm" type="button" id="head-auto">Go back to automatic</button></div>
<h2 class="hed" style="margin-top:20px">Remove a news story</h2>
<p class="hint">Don't want a news-feed story on the site, for example because neighbors already posted their own story about it? Tap <b>Remove from site</b> on it below.
It comes off the site within 15 minutes and won't be posted to Facebook after that. If Facebook already posted it, delete that post on Facebook too.
The site also skips a news story by itself when it matches a story posted through the site the same week.</p>
<div id="hidden-list"></div></div>
<div class="queue" style="margin-top:16px">{"".join(pick_row(s) for s in news)}</div></div>"""
    inner = f"""{page_title("Editors only", "Review queue", "Approve posts to put them on the site. Approved posts appear within 20 minutes.")}
<section class="wrap admin">
<div class="box" id="login"><span class="caps kicker">Sign in</span><h2 class="hed">Editor sign-in</h2>
<p class="hint">Use the email and password set up for you in Supabase{f", or {social_names(cfg)} with the same email" if social_on(cfg) else ""}. Only emails on the admin list can review posts.</p>
{f'<div class="socialrow" data-oauth-box>{social_buttons(cfg)}<p class="hint" data-oauth-msg role="status"></p></div>' if social_on(cfg) else ""}<form class="logform" id="login-form"><input type="email" id="login-email" placeholder="you@example.com" aria-label="Your email" autocomplete="username" required>
<input type="password" id="login-pass" placeholder="password" aria-label="Password" autocomplete="current-password">
<button class="btn solid" type="submit" id="login-btn">Sign in</button></form>
<p class="hint">No password yet? <button class="textbtn" type="button" id="login-link">Email me a sign-in link</button></p>
<p class="formmsg" id="login-msg"></p></div>
<div id="desk" hidden>
<div class="deskbar"><nav class="sections" aria-label="Queue"><div class="qtabs">
<button class="tab" type="button" data-q="goals">Goals</button>
<button class="tab" type="button" data-q="pending">Waiting <span class="n"></span></button>
<button class="tab" type="button" data-q="apps">Team applications <span class="n"></span></button>
<button class="tab" type="button" data-q="ads">Ad inquiries <span class="n"></span></button>
<button class="tab" type="button" data-q="approved">Approved</button>
<button class="tab" type="button" data-q="headline">Headline &amp; remove</button>
<button class="tab" type="button" data-q="brackets">Brackets</button>
<button class="tab" type="button" data-q="rejected">Rejected</button>
<button class="tab" type="button" data-q="verified">Verified people</button>
<button class="tab" type="button" data-q="reach">Reach</button>
<button class="tab" type="button" data-q="newsletter">Newsletter</button>
<button class="tab" type="button" data-q="jev">Jev</button></div></nav>
<div class="row"><p class="hint">Signed in as <b id="me"></b>. <button class="textbtn" type="button" id="logout">Sign out</button></p>
<input type="password" id="pw-new" placeholder="new password" aria-label="New password" autocomplete="new-password" style="flex:0 1 200px">
<button class="btn sm" type="button" id="pw-btn">Set password</button></div></div>
<div id="addv" class="row" hidden><input type="email" id="v-email" placeholder="email to verify" aria-label="Email to verify"><input id="v-name" placeholder="name" aria-label="Name">
<button class="btn sm solid" type="button" id="v-add">Add verified person</button></div>
<div id="bracket-ed" class="box" hidden><span class="caps kicker">Sports page</span><h2 class="hed" id="b-head">New bracket</h2>
<form class="sunny" id="b-form" novalidate><input type="hidden" id="b-id">
<label class="fld wide"><span class="caps">Name *</span><input id="b-title" maxlength="200" required placeholder="Division III District Volleyball 2026"></label>
<label class="fld wide"><span class="caps">Games *</span><textarea id="b-text" rows="12" maxlength="2000" required placeholder="Semifinals&#10;Madison 3 vs Ontario 1&#10;Lexington 2 vs Shelby 3&#10;Final&#10;Madison vs Shelby"></textarea>
<span class="hint">Type a round name on its own line, then one game per line with "vs" in the middle. Add scores after each team when they're in. The higher score wins, or put * after the winner's name.</span></label>
<label class="fld wide"><span class="caps">Link for more</span><input id="b-link" inputmode="url" placeholder="Optional: OHSAA or school page"></label>
<div class="wide submitrow"><button class="btn solid" type="submit">Publish bracket</button><button class="btn" type="button" id="b-new">Start a new one</button></div></form></div>
<div id="link-ed" class="box"><span class="caps kicker">Add news</span><h2 class="hed">Post a news link</h2>
<p class="hint">Found a good story the feeds missed? Paste its address. The site reads the headline, summary and photo from the article and posts it as news within 15 minutes, linking to the original. Some sites block that, so typing a headline and a line of summary always works.</p>
<form class="sunny" id="l-form" novalidate>
<label class="fld wide"><span class="caps">Article link *</span><input id="l-url" inputmode="url" autocapitalize="off" spellcheck="false" placeholder="https://www.richlandsource.com/..." required></label>
<label class="fld"><span class="caps">Section</span><select id="l-sec"><option value="">Pick for me</option>{"".join(f"<option>{e(n)}</option>" for _, n in SECTIONS)}</select></label>
<label class="fld"><span class="caps">Headline</span><input id="l-title" maxlength="200" placeholder="Optional"></label>
<label class="fld wide"><span class="caps">Summary</span><textarea id="l-sum" rows="3" maxlength="400" placeholder="Optional: leave blank to use the article's"></textarea></label>
<div class="wide submitrow"><button class="btn solid" type="submit" id="l-btn">Post it</button><span class="formmsg" id="l-msg" role="status" aria-live="polite"></span></div></form></div>
{picker}{goals_panel(cfg, stories)}{newsletter_panel(cfg, stories)}{jev_panel(cfg, stories, known)}<div id="reach-ed" hidden>{live_reach(cfg, stories, admin=True)}</div><div id="list" class="queue"></div></div>
<p class="formmsg" id="desk-msg"></p></section>"""
    script = f"""<script src="{SB_JS}"></script><script>
(()=>{{const C={conf};const sb=supabase.createClient(C.url,C.key);const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
const REASONS=['Missing the basics: who, what, where, when or why','Not clear who is behind it or how to reach them','Reads like an ad or promotion','Not about the Mansfield area','Already covered or a duplicate','Photo or wording not fit to publish','Could not be checked'];
const SPECIAL=['Join the team','Advertise'];const NOTQ='("Join the team","Advertise","Bracket","Headline","Hide")';let me=null,q='goals';
const say=t=>{{$('desk-msg').textContent=t}};
$('login-form').onsubmit=async ev=>{{ev.preventDefault();const em=$('login-email').value.trim(),pw=$('login-pass').value;
 if(!em||!pw){{$('login-msg').textContent='Type your email and password.';return}}$('login-btn').disabled=true;
 const {{data,error}}=await sb.auth.signInWithPassword({{email:em,password:pw}});$('login-btn').disabled=false;
 if(error){{$('login-msg').textContent='Could not sign in: '+error.message;return}}$('login-msg').textContent='';start(data.session)}};
$('login-link').onclick=async()=>{{const em=$('login-email').value.trim();if(!em){{$('login-msg').textContent='Type your email first.';return}}
 const {{error}}=await sb.auth.signInWithOtp({{email:em,options:{{emailRedirectTo:location.href.split('#')[0],shouldCreateUser:false}}}});
 $('login-msg').textContent=error?'Could not send: '+error.message:'Check your email for the sign-in link.'}};
$('pw-btn').onclick=async()=>{{const pw=$('pw-new').value;if(pw.length<8){{say('Use at least 8 characters.');return}}
 const {{error}}=await sb.auth.updateUser({{password:pw}});$('pw-new').value='';say(error?'Could not change it: '+error.message:'Password saved. Use it to sign in from now on.')}};
$('logout').onclick=()=>sb.auth.signOut().then(()=>location.reload());
{OAUTH_JS}
async function start(s){{if(me&&s&&s.user.email===me)return;if(!s){{$('login').hidden=false;$('desk').hidden=true;return}}
 me=s.user.email;const {{data}}=await sb.from('admins').select('email').limit(1);
 if(!data||!data.length){{$('login').hidden=false;$('login-msg').textContent=me+' is not on the admin list.';return}}
 $('login').hidden=true;$('desk').hidden=false;$('me').textContent=me;try{{localStorage.setItem('sm-editor','1')}}catch(x){{}};load()}}
sb.auth.getSession().then(r=>start(r.data.session));sb.auth.onAuthStateChange((_,s)=>{{if(s&&!me)start(s)}});
function base(){{return sb.from('submissions').select('*').order('created_at',{{ascending:false}}).limit(200)}}
let NOV=false;const ok=x=>NOV?x:x.or('section.neq.Birthday,verified_at.not.is.null');  // unconfirmed birthday shout-outs wait for their code
const QUERIES={{pending:()=>ok(base().eq('status','pending').not('section','in',NOTQ)),brackets:()=>base().eq('section','Bracket').neq('status','rejected'),
 apps:()=>base().eq('section','Join the team').neq('status','rejected'),ads:()=>base().eq('section','Advertise').eq('status','pending'),
 approved:()=>base().eq('status','approved').not('section','in',NOTQ),rejected:()=>base().eq('status','rejected')}};
async function counts(){{for(const [k,f] of [['pending',()=>ok(sb.from('submissions').select('id',{{count:'exact',head:true}}).eq('status','pending').not('section','in',NOTQ))],
 ['apps',()=>sb.from('submissions').select('id',{{count:'exact',head:true}}).eq('section','Join the team').eq('status','pending')],
 ['ads',()=>sb.from('submissions').select('id',{{count:'exact',head:true}}).eq('section','Advertise').eq('status','pending')]]){{
 const {{count}}=await f();document.querySelector(`[data-q="${{k}}"] .n`).textContent=count||''}}}}
const MOVABLE={json.dumps([n for _, n in SECTIONS] + [LIFE_LABEL, 'Free Stuff'])};  // Free Stuff: things given away, not write-ups
const NO5W=['Birthday','Shout-Out','Join the team','Advertise','Bracket','Headline','Hide','Link'];
// Basics check: a quick look for who, what, where, when and why in a post. A hint for the editor, not a verdict.
function basics(r){{if(NO5W.includes(r.section))return null;const t=`${{r.title||''}} ${{r.summary||''}}`;
 const nm=[r.name,r.business].filter(x=>x&&x.trim().length>2).map(x=>x.trim().toLowerCase());const who=nm.some(x=>t.toLowerCase().includes(x))||/\\b(led|hosted|organi[sz]ed|presented|sponsored|founded|coached|run|started) by [A-Z0-9]/.test(t)||/\\b(pastor|coach|principal|mayor|director|owner|founder|president|chef|teacher|officer|chief|dr\\.|rev\\.) [A-Z][a-z]+/i.test(t);
 const what=(r.title||'').trim().length>=12&&(r.summary||'').trim().length>=100;
 const where=!!r.town||/\\b(Mansfield|Ontario|Lexington|Shelby|Bellville|Lucas|Butler|Crestline|Galion|Ashland|Richland|Madison|Plymouth|Shiloh)\\b|\\b(street|st\\.|avenue|ave\\.?|road|rd\\.?|drive|park|church|school|center|centre|hall|library|field|gym|stadium|downtown)\\b/i.test(t);
 const when=!!r.event_date||/\\b(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|sept?(ember)?|oct(ober)?|nov(ember)?|dec(ember)?|monday|tuesday|wednesday|thursday|friday|saturday|sunday|today|tonight|tomorrow|yesterday|this (week|weekend|month)|last (week|weekend))\\b|\\b\\d{{1,2}}\\/\\d{{1,2}}|\\b\\d{{1,2}}(:\\d{{2}})?\\s?(a\\.?m|p\\.?m)\\b|\\b20\\d\\d\\b/i.test(t);
 const why=(r.summary||'').length>=220||/\\b(because|so that|to help|to raise|in order to|celebrat\\w*|honou?r\\w*|benefit\\w*|support\\w*|thanks to|award\\w*|won|first|record|milestone|mission|goal)\\b/i.test(t);
 return {{who,what,where,when,why}}}}
function basicsHtml(b){{if(!b)return '';const miss=Object.keys(b).filter(k=>!b[k]);
 return `<p class="hint basics">${{miss.length?'<b>Basics check:</b> ':'<b>Basics check:</b> all there. '}}${{Object.entries(b).map(([k,v])=>`<span style="margin-right:8px;${{v?'':'color:#b3261e;font-weight:700'}}">${{v?'✓':'✗'}} ${{k[0].toUpperCase()+k.slice(1)}}</span>`).join('')}}${{miss.length?`<br>Looks like it's missing the ${{miss.join(', ')}}. Ask the sender or reject with a reason.`:''}}</p>`}}
function item(r){{const when=new Date(r.created_at).toLocaleString();
 const facts=[['Section',r.section],['By',r.name],['Role',r.role],['Town',r.town],['Business',r.business],[r.section==='Birthday'?'Birthday':'Event date',r.section==='Birthday'&&r.event_date?new Date(r.event_date+'T12:00').toLocaleDateString('en-US',{{month:'long',day:'numeric'}}):r.event_date],['Price',r.price],['Contact',r.contact],['Email',r.email],['Email check',r.section==='Birthday'?(r.verified_at?'Confirmed with a code':'Not confirmed'):''],['Consent',r.consent&&r.consent.split('\\n').join(' · ')],['Sent',when],['Status',r.status+(r.reviewed_by?' by '+r.reviewed_by:'')+(r.given_at?' · given away':'')],['Reason',r.review_note]].filter(x=>x[1]);
 const link=/^https?:\/\//i.test(r.link||'')?`<a class="link" href="${{esc(r.link)}}" target="_blank" rel="noopener">Open link</a>`:'';
 const btn=(a,t,c='')=>`<button class="btn sm ${{c}}" type="button" data-act="${{a}}" data-id="${{r.id}}">${{t}}</button>`;
 let acts='';if(r.section==='Join the team')acts=r.status==='approved'?btn('welcome','Send welcome email again'):btn('verify-approve','Approve and verify','solid')+btn('reject','Decline');
 else if(r.section==='Bracket')acts=btn('edit-bracket','Edit','solid');
 else if(r.status!=='approved')acts=btn('approve','Approve','solid')+btn('reject','Reject')+(r.email?btn('verify-approve','Approve and verify sender'):'');
 else acts=btn('reject','Take down')+(r.section==='Free Stuff'&&!r.given_at?btn('given','Mark given away'):'');acts+=btn('delete','Delete','ghost');
 if(MOVABLE.includes(r.section))acts+=`<label class="hint" style="display:inline-flex;gap:6px;align-items:center">Move to <select class="mv" data-id="${{r.id}}" aria-label="Move to section">${{MOVABLE.map(x=>`<option${{x===r.section?' selected':''}}>${{esc(x)}}</option>`).join('')}}</select></label>`;
 return `<article class="qitem" data-row='${{esc(JSON.stringify({{email:r.email,name:r.name,role:r.role,title:r.title,summary:r.summary,link:r.link,photo:r.photo_url}}))}}'>
 ${{r.photo_url?`<span class="qphoto"><img src="${{esc(r.photo_url.split(/\\s+/)[0])}}" alt="">${{r.photo_url.trim().split(/\\s+/).length>1?`<span class="caps kicker">${{r.photo_url.trim().split(/\\s+/).length}} photos</span>`:''}}</span>`:''}}
 <div class="qbody"><span class="caps kicker">${{esc(r.section)}}</span><h3 class="hed">${{esc(r.title)}}</h3><p class="qtext">${{esc(r.summary||'')}}</p>
 ${{r.status!=='approved'?basicsHtml(basics(r)):''}}<dl class="facts">${{facts.map(([k,v])=>`<dt>${{k}}</dt><dd>${{esc(v)}}</dd>`).join('')}}</dl>${{link}}<div class="share">${{acts}}</div></div></article>`}}
async function load(){{document.querySelectorAll('[data-q]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.q===q));$('addv').hidden=q!=='verified';$('bracket-ed').hidden=q!=='brackets';$('headline-ed').hidden=q!=='headline';$('reach-ed').hidden=q!=='reach';$('goals-ed').hidden=q!=='goals';$('news-ed').hidden=q!=='newsletter';$('jev-ed').hidden=q!=='jev';$('link-ed').hidden=['reach','goals','newsletter','jev'].includes(q);counts();
 const list=$('list');list.innerHTML=q==='headline'?'':'<p class="hint">Loading…</p>';if(q==='headline'){{hiddenList();return}}if(q==='reach'){{list.innerHTML='';return}}if(q==='newsletter'||q==='jev'){{list.innerHTML='';return}}if(q==='goals'){{list.innerHTML='';try{{window.SMgoals&&window.SMgoals(sb)}}catch(x){{say('Goals could not load: '+x.message)}}return}}
 if(q==='verified'){{const {{data,error}}=await sb.from('verified').select('*').order('added_at',{{ascending:false}});
  if(error){{list.innerHTML='';say(error.message);return}}
  list.innerHTML=data.length?data.map(v=>`<article class="qitem"><div class="qbody"><h3 class="hed">${{esc(v.name||v.email)}}</h3><p class="hint">${{esc(v.email)}} ${{v.role?'· '+esc(v.role):''}}</p>
  <div class="share"><button class="btn sm ghost" type="button" data-unverify="${{esc(v.email)}}">Remove</button></div></div></article>`).join(''):'<p class="hint">Nobody verified yet.</p>';return}}
 let {{data,error}}=await QUERIES[q]();if(error&&/verified_at/.test(error.message||'')){{NOV=true;(({{data,error}}=await QUERIES[q]()))}}  // schema not updated yet
 if(error){{list.innerHTML='';say(error.message);return}}
 list.innerHTML=data.length?data.map(item).join(''):'<p class="hint">All caught up. Nothing waiting here.</p>'}}
async function hiddenList(){{const {{data,error}}=await base().eq('section','Hide');const box=$('hidden-list');if(error){{box.innerHTML='';return}}
 box.innerHTML=data.length?'<p class="caps kicker" style="margin-top:12px">Removed stories</p>'+data.map(r=>`<p class="hint">${{esc(r.title)}}
 <button class="textbtn" type="button" data-unhide="${{r.id}}">Put back</button></p>`).join(''):''}}
document.addEventListener('change',async ev=>{{const m=ev.target.closest('select.mv');if(!m)return;m.disabled=true;
 const {{error}}=await sb.from('submissions').update({{section:m.value}}).eq('id',m.dataset.id);m.disabled=false;
 if(error){{say('Could not move it: '+error.message);return}}const k=m.closest('.qitem').querySelector('.kicker');if(k)k.textContent=m.value;
 say('Moved to '+m.value+'. The site updates in a few minutes; the story keeps the same link.');rebuild()}});
document.addEventListener('click',async ev=>{{const t=ev.target.closest('[data-q]');if(t){{q=t.dataset.q;load();return}}
 const hd=ev.target.closest('[data-hide]');if(hd){{if(!hd.dataset.sure){{hd.dataset.sure=1;hd.textContent='Tap again to remove';return}}
  hd.disabled=true;const p=JSON.parse(hd.dataset.hide);let {{data,error}}=await sb.from('submissions').insert({{section:'Hide',title:p.title.slice(0,200),link:p.link,name:'Sunny Mansfield'}}).select('id');
  if(!error)(({{error}}=await sb.from('submissions').update({{status:'approved',reviewed_at:new Date().toISOString(),reviewed_by:me}}).eq('id',data[0].id)));
  if(error){{say(error.message);hd.disabled=false;return}}hd.closest('.pick').remove();say('Removed. It will be off the site within 15 minutes.');rebuild();hiddenList();return}}
 const uh=ev.target.closest('[data-unhide]');if(uh){{uh.disabled=true;const {{error}}=await sb.from('submissions').delete().eq('id',uh.dataset.unhide);
  if(error){{say(error.message);uh.disabled=false;return}}say('Put back. It will return to the site within 15 minutes if the feed still has it.');rebuild();hiddenList();return}}
 const h=ev.target.closest('[data-head]'),auto=ev.target.closest('#head-auto');
 if(h||auto){{(h||auto).disabled=true;let {{error}}=await sb.from('submissions').delete().eq('section','Headline');let data;
  if(!error&&h){{const p=JSON.parse(h.dataset.head);(({{data,error}}=await sb.from('submissions').insert({{section:'Headline',title:p.title,link:p.link,name:'Sunny Mansfield'}}).select('id')));
   if(!error)(({{error}}=await sb.from('submissions').update({{status:'approved',reviewed_at:new Date().toISOString(),reviewed_by:me}}).eq('id',data[0].id)))}}
  if(error){{say(error.message);(h||auto).disabled=false;return}}
  document.querySelectorAll('.pick.on').forEach(x=>x.classList.remove('on'));
  if(h){{h.closest('.pick').classList.add('on');h.outerHTML='<span class="caps kicker">Headline now</span>'}}
  say(h?'Done. That story will lead the front page within 15 minutes.':'Back to automatic. The newest story with a photo will lead within 15 minutes.');return}}
 const u=ev.target.closest('[data-unverify]');if(u){{const {{error}}=await sb.from('verified').delete().eq('email',u.dataset.unverify);if(error)say(error.message);load();return}}
 const b=ev.target.closest('[data-act]');if(!b)return;const id=b.dataset.id,act=b.dataset.act;const row=JSON.parse(b.closest('.qitem').dataset.row||'{{}}');
 if(act==='edit-bracket'){{$('b-id').value=id;$('b-title').value=row.title||'';$('b-text').value=row.summary||'';$('b-link').value=row.link||'';
  $('b-head').textContent='Edit bracket';$('bracket-ed').scrollIntoView({{behavior:'smooth'}});return}}
 if(act==='delete'&&!b.dataset.sure){{b.dataset.sure=1;b.textContent='Tap again to delete';return}}
 if(act==='reject'&&!b.dataset.sure){{b.dataset.sure=1;b.insertAdjacentHTML('beforebegin',`<span class="rsn-box" style="display:flex;flex-wrap:wrap;gap:6px;width:100%">
  <select class="rsn" aria-label="Reason"><option value="">Pick a reason…</option>${{REASONS.map(x=>`<option>${{esc(x)}}</option>`).join('')}}</select>
  <input class="rsn-note" maxlength="300" placeholder="Note (optional)" aria-label="Note" style="flex:1 1 160px"></span>`);
  b.textContent='Confirm '+b.textContent.toLowerCase();const sel=b.closest('.share').querySelector('.rsn');if(b.closest('.qitem').querySelector('.basics b')&&/missing/.test(b.closest('.qitem').querySelector('.basics').textContent))sel.selectedIndex=1;sel.focus();return}}
 let note=null;if(act==='reject'){{const bx=b.closest('.share'),r1=bx.querySelector('.rsn').value,r2=bx.querySelector('.rsn-note').value.trim();
  if(!r1&&!r2){{say('Pick a reason or type a note first.');return}}note=[r1,r2].filter(Boolean).join(': ').slice(0,500)}}
 b.disabled=true;let error;
 if(act==='welcome'){{const r=await welcome(id,true);say(r);b.disabled=false;return}}
 if(act==='given'){{(({{error}}=await sb.from('submissions').update({{given_at:new Date().toISOString()}}).eq('id',id)));if(!error){{say('Marked given away. It shows greyed out for 3 days, then comes down.');rebuild();load();return}}}}
 else if(act==='delete'){{(({{error}}=await sb.from('submissions').delete().eq('id',id)));
  const paths=(row.photo||'').split(/\\s+/).map(u=>(u.match(/\/object\/public\/photos\/(.+)$/)||[])[1]).filter(Boolean).map(decodeURIComponent);
  if(!error&&paths.length)await sb.storage.from('photos').remove(paths)}}
 else{{if(act==='verify-approve'&&row.email){{({{error}}=await sb.from('verified').upsert({{email:row.email.toLowerCase(),name:row.name,role:row.role}}));}}
  if(!error){{const upd={{status:act==='reject'?'rejected':'approved',reviewed_at:new Date().toISOString(),reviewed_by:me}};if(act==='reject')upd.review_note=note;
   (({{error}}=await sb.from('submissions').update(upd).eq('id',id)));
   if(error&&/review_note/.test(error.message||'')){{delete upd.review_note;(({{error}}=await sb.from('submissions').update(upd).eq('id',id)));if(!error)say('Rejected, but the reason was not saved: run the updated schema.sql in Supabase.')}}}}}}
 if(error){{say(error.message);b.disabled=false;return}}if(!/not saved/.test($('desk-msg').textContent)||act!=='reject')say(act==='reject'?'Done. It will not appear on the site. Reason saved.':act==='delete'?'Deleted.':b.closest('.qitem').querySelector('.kicker').textContent==='Birthday'?'Approved. It will show on their birthday (and on Facebook that morning).':'Approved. It will be on the site within 20 minutes.');
 if(act==='verify-approve'&&b.closest('.qitem').querySelector('.kicker').textContent==='Join the team')say('Approved and verified. '+await welcome(id,false));
 rebuild();load()}});
// Email a newly approved team member: they're in, a sign-in link, how to post (the "welcome" function, which also
// gives them a login so the sign-in link works). Sent once per person unless "again" is set.
async function welcome(id,again){{const {{data,error}}=await sb.functions.invoke('welcome',{{body:{{id,again}}}});
 if(error)return 'The welcome email did not send ('+(error.context&&error.context.status===404?'the welcome function is not set up yet':error.message)+').';
 return data&&data.already?'They were already sent a welcome email.':'Welcome email sent.'}}
// Ask the site to rebuild now (the "rebuild" function), a few seconds after the last change, so approvals,
// take-downs and deletes show in about 2 minutes. Without the function the regular 15-minute refresh still runs.
let rbT;function rebuild(){{clearTimeout(rbT);rbT=setTimeout(async()=>{{const {{error}}=await sb.functions.invoke('rebuild');
 if(!error)say('Updating the site now. Changes show in about 2 minutes.')}},8000)}}
function newBracket(){{$('b-form').reset();$('b-id').value='';$('b-head').textContent='New bracket'}}
$('b-new').onclick=newBracket;
$('l-form').onsubmit=async ev=>{{ev.preventDefault();const m=$('l-msg');let url=$('l-url').value.trim();
 if(url&&!/^https?:\\/\\//i.test(url))url='https://'+url;
 if(!/^https?:\\/\\/[^\\s/]+\\.[^\\s]+/i.test(url)){{m.textContent='Paste the full article link.';return}}
 $('l-btn').disabled=true;m.textContent='Posting…';
 let {{data,error}}=await sb.from('submissions').insert({{section:'Link',link:url,title:$('l-title').value.trim()||'{LINK_TITLE}',
  summary:$('l-sum').value.trim()||null,business:$('l-sec').value||null,name:'Sunny Mansfield'}}).select('id');
 if(!error)(({{error}}=await sb.from('submissions').update({{status:'approved',reviewed_at:new Date().toISOString(),reviewed_by:me}}).eq('id',data[0].id)));
 $('l-btn').disabled=false;if(error){{m.textContent='Could not post it: '+error.message;return}}
 $('l-form').reset();m.textContent='Posted. It will be on the front page within 15 minutes. To remove it, find it under Approved and choose Take down.'}};
$('b-form').onsubmit=async ev=>{{ev.preventDefault();const title=$('b-title').value.trim(),text=$('b-text').value.trim();let link=$('b-link').value.trim();
 if(title.length<3||!/ vs /i.test(text)){{say('Give the bracket a name and at least one game with "vs" in it.');return}}
 if(link&&!/^https?:\\/\\//i.test(link))link='https://'+link;
 const fields={{title,summary:text,link:link||null}};const id=$('b-id').value;let error,data;
 if(id)(({{error}}=await sb.from('submissions').update(fields).eq('id',id)));
 else{{(({{data,error}}=await sb.from('submissions').insert({{...fields,section:'Bracket',name:'Sunny Mansfield'}}).select('id')));
  if(!error)(({{error}}=await sb.from('submissions').update({{status:'approved',reviewed_at:new Date().toISOString(),reviewed_by:me}}).eq('id',data[0].id)))}}
 if(error){{say(error.message);return}}newBracket();say('Bracket saved. It will be on the Sports page within 20 minutes.');load()}};
$('v-add').onclick=async()=>{{const em=$('v-email').value.trim().toLowerCase();if(!em)return;
 const {{error}}=await sb.from('verified').upsert({{email:em,name:$('v-name').value.trim()||null}});if(error)say(error.message);else{{$('v-email').value='';$('v-name').value='';load()}}}};
}})();
</script>"""
    return shell(cfg, f"Admin · {cfg['site_name']}", "Editors only.", f"{site}/admin.html", inner, stories, extra=script, index=False)


# Tap a gallery photo to see it big; swipe or use the arrows for the next one. Works without a library.
GALLERY_VIEWER = """<style>
.gallery{margin-top:18px}.gal-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}
.gal-tile{display:block;aspect-ratio:1;overflow:hidden;border:3px solid #012438;background:#dbf4fc}
.gal-tile img{width:100%;height:100%;object-fit:cover;display:block;transition:transform .2s}.gal-tile:hover img{transform:scale(1.04)}
/* Image accordion: on a wide screen, a gallery of 3 to 7 photos is a row of strips; the one under the mouse (or keyboard focus) opens up. */
@media (min-width:760px) and (hover:hover){.gal-acc{display:flex;height:clamp(280px,34vw,400px)}
 .gal-acc .gal-tile{flex:1 1 0;min-width:0;aspect-ratio:auto;transition:flex-grow .55s cubic-bezier(.3,.7,.3,1)}
 .gal-acc .gal-tile:hover img{transform:none}
 .gal-acc .gal-tile:first-child,.gal-acc:hover .gal-tile:hover,.gal-acc .gal-tile:focus-visible{flex-grow:4}
 .gal-acc:hover .gal-tile:first-child:not(:hover),.gal-acc:focus-within .gal-tile:first-child:not(:focus-visible){flex-grow:1}}
@media (prefers-reduced-motion:reduce){.gal-acc .gal-tile{transition:none}}
.gal-view{position:fixed;inset:0;z-index:99;background:rgba(1,20,32,.94);display:flex;align-items:center;justify-content:center}
.gal-view[hidden]{display:none}.gal-view img{max-width:94vw;max-height:84vh;object-fit:contain;border:4px solid #f5fcfe}
.gal-view button{position:absolute;background:#d9531e;color:#fff;border:0;font:700 26px/1 sans-serif;width:48px;height:48px;border-radius:50%;cursor:pointer}
.gal-x{top:14px;right:14px}.gal-prev{left:10px;top:50%}.gal-next{right:10px;top:50%}
.gal-n{position:absolute;bottom:16px;left:0;right:0;text-align:center;color:#f5fcfe;font:700 14px/1 sans-serif;letter-spacing:.1em}
</style><div class="gal-view" id="gal-view" hidden role="dialog" aria-label="Photo viewer"><img alt="">
<button class="gal-x" type="button" aria-label="Close">&times;</button><button class="gal-prev" type="button" aria-label="Previous photo">&lsaquo;</button>
<button class="gal-next" type="button" aria-label="Next photo">&rsaquo;</button><p class="gal-n"></p></div>
<script>(()=>{const v=document.getElementById('gal-view'),im=v.querySelector('img'),n=v.querySelector('.gal-n');
const t=[...document.querySelectorAll('[data-gal]')];let i=0,x0=null;
const show=k=>{i=(k+t.length)%t.length;im.src=t[i].href;n.textContent=(i+1)+' of '+t.length;v.hidden=false};
t.forEach((a,k)=>a.addEventListener('click',ev=>{ev.preventDefault();show(k)}));
v.querySelector('.gal-x').onclick=()=>v.hidden=true;v.querySelector('.gal-prev').onclick=()=>show(i-1);v.querySelector('.gal-next').onclick=()=>show(i+1);
v.addEventListener('click',ev=>{if(ev.target===v)v.hidden=true});
document.addEventListener('keydown',ev=>{if(v.hidden)return;if(ev.key==='Escape')v.hidden=true;if(ev.key==='ArrowLeft')show(i-1);if(ev.key==='ArrowRight')show(i+1)});
v.addEventListener('touchstart',ev=>{x0=ev.touches[0].clientX},{passive:true});
v.addEventListener('touchend',ev=>{if(x0===null)return;const d=ev.changedTouches[0].clientX-x0;if(Math.abs(d)>40)show(i+(d<0?1:-1));x0=null})})();</script>"""


def watch_page_for(cfg, s):
    """Our Watch Mansfield page for a neighbor's post whose link is a video listed in watch.json, else the video
    itself when it's a Facebook or YouTube link, else "". Used when the story page can't play the video inline."""
    more = (s.get("more") or s.get("posted_link") or "").strip()  # a YouTube link is played in place, so "more" is empty
    if not s.get("community") or not more:
        return ""
    key = more.split("?")[0].rstrip("/").lower()
    for v in cfg.get("watch") or []:
        if (v.get("url") or "").split("?")[0].rstrip("/").lower() == key and v.get("page"):
            return cfg["site_url"].rstrip("/") + "/" + v["page"]
    return more if re.search(r"(?i)^https?://((www|m|web)\.)?(facebook\.com|fb\.watch)/(share/[rv]/|reel/|watch|.+/videos/)", more) else ""


BEFORE_AFTER = """<style>
.ba{margin:0 0 18px}.ba-box{position:relative;overflow:hidden;aspect-ratio:3/2;border:3px solid var(--primary,#2e1a10);background:var(--surface,#f3e6cf);--pos:50%;touch-action:pan-y}
.ba-box img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block;filter:sepia(.18) contrast(1.04)}
.ba-box .ba-after{clip-path:inset(0 0 0 var(--pos))}
.ba-line{position:absolute;top:0;bottom:0;left:var(--pos);width:3px;margin-left:-1.5px;background:var(--tertiary,#fbf6ec);pointer-events:none}
.ba-line::after{content:"‹ ›";position:absolute;top:50%;left:50%;transform:translate(-50%,-50%);width:44px;height:44px;
 display:grid;place-items:center;background:var(--primary,#2e1a10);color:var(--tertiary,#fbf6ec);border:3px solid var(--tertiary,#fbf6ec);font:700 22px/1 Georgia,serif}
.ba-tag{position:absolute;top:12px;background:var(--primary,#2e1a10);color:var(--tertiary,#fbf6ec);font:700 11px/1 "Josefin Sans",sans-serif;letter-spacing:.12em;text-transform:uppercase;padding:7px 9px;pointer-events:none}
.ba-tag.b{left:12px}.ba-tag.a{right:12px}
.ba-box input{position:absolute;inset:0;width:100%;height:100%;margin:0;opacity:0;cursor:ew-resize}
.ba-box:has(input:focus-visible){box-shadow:0 0 0 2px var(--tertiary,#fbf6ec),0 0 0 4px var(--primary,#2e1a10)}
.ba figcaption{font:500 12px/1.5 "Libre Franklin",sans-serif;color:var(--text-2,#6f5443);margin-top:6px}
</style><script>document.addEventListener('input',ev=>{const r=ev.target.closest('.ba-box input');if(r)r.parentNode.style.setProperty('--pos',r.value+'%')})</script>"""


def before_after(cfg, s):
    """A Before / After slider for a story, when config.json lists one under "before_after" with this story's id
    (the part of its page address after /s/), e.g. {"story": "abc123", "before": "https://...", "after": "https://...",
    "caption": "Park Avenue West, 1955 and today"}. Drag (or use the arrow keys) to compare. Both photos must be real."""
    out = ""
    for b in cfg.get("before_after") or []:
        if str(b.get("story") or "") != str(s["id"]) or not b.get("before") or not b.get("after"):
            continue
        src = lambda u: u if u.startswith("https://") else "/" + u.lstrip("/")
        lb, la = b.get("before_label") or "Before", b.get("after_label") or "After"
        cap = f'<figcaption>{e(b["caption"])}</figcaption>' if b.get("caption") else ""
        out += (f'<figure class="ba"><div class="ba-box"><img src="{e(src(b["before"]))}" alt="{e(lb)}: {e(b.get("caption") or s["title"])}" '
                f'loading="lazy" decoding="async" referrerpolicy="no-referrer"><img class="ba-after" src="{e(src(b["after"]))}" '
                f'alt="{e(la)}: {e(b.get("caption") or s["title"])}" loading="lazy" decoding="async" referrerpolicy="no-referrer">'
                f'<span class="ba-line"></span><span class="ba-tag b">{e(lb)}</span><span class="ba-tag a">{e(la)}</span>'
                f'<input type="range" min="0" max="100" value="50" aria-label="Slide to compare {e(lb).lower()} and {e(la).lower()}"></div>{cap}</figure>')
    return out + BEFORE_AFTER if out else ""


def render_story_page(cfg, s, stories):
    """A story page, laid out like the Watch Mansfield episode pages: photo or video, headline, byline and date,
    Share buttons, then the story in a card (neighbors' posts are formatted like the episode write-ups: section
    labels, bullet lists, links), with 'More good news' beside it. Rebuilt every run, so old and new posts match."""
    site = cfg["site_url"].rstrip("/")
    image = s["image"] if (s.get("image") or "").startswith("https://") else None
    life = s["section"] == "life"
    # Celebrations of Life only sit next to each other; every other story page shows other good news.
    same = [o for o in stories if o is not s and (o["section"] == "life") == life]
    media = ""
    if s.get("video"):
        media = (f'<div class="photo video"><iframe src="https://www.youtube-nocookie.com/embed/{e(s["video"])}" title="{e(s["title"])}" '
                 f'allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowfullscreen></iframe></div>')
    elif s.get("fb_video"):  # reels are tall, so the player is phone-shaped and centered
        tall = s.get("fb_tall") or "/reel/" in s["fb_video"]
        # autoplay=true starts the clip from the beginning as the page opens (browsers keep it muted until tapped)
        src = ("https://www.facebook.com/plugins/video.php?show_text=false&autoplay=true&"
               + ("width=360&height=640" if tall else "width=720") + "&href=" + urllib.parse.quote(s["fb_video"], safe=""))
        media = (f'<div class="photo video fb{" tall" if tall else ""}"><iframe src="{e(src)}" title="{e(s["title"])}" scrolling="no" '
                 f'allow="autoplay; clipboard-write; encrypted-media; picture-in-picture; web-share" allowfullscreen></iframe></div>')
    elif s.get("community") and "/s/" in s["link"] and s.get("image"):
        src = s["image"] if s["image"].startswith("https://") else "/" + s["image"]
        media = (f'<span class="photo"><img src="{e(src)}" alt="{e(s["title"])}" referrerpolicy="no-referrer"></span>')  # plain photo, no link to its Supabase storage address
    elif s.get("image"):
        media = photo(s)
    media = first_photo(media)
    section = s.get("label") or SECTION_NAMES.get(s["section"], "Celebrations of Life" if life else "Good News")
    by = f'By {e(s["source"])}' if s.get("community") else e(s["source"])
    bits = [by] + ([e(s["role"])] if s.get("community") and s.get("role") else []) + [s["date"].strftime("%B %-d, %Y")]
    facts = s.get("athlete") or s.get("student") or {}
    facts_html = ('<dl class="story-facts">' + "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)}</dd></div>" for k, v in facts.items() if v)
                  + "</dl>") if facts else ""
    if s.get("community") and s.get("body"):
        story = format_writeup("\n".join(s["body"]))
        card_head = "The story"
    else:
        story = f"<p>{linkify(s['summary'])}</p>" if s["summary"] else ""
        card_head = "In brief"
        if s.get("link") and not s.get("community"):
            # Outside news: the feed only gives a short excerpt and we can't republish the article, so point to it clearly.
            story += (f'<div class="readfull"><span>This is a short preview from {e(s["source"])}.</span>'
                      f'<a class="btn solid" href="{e(s["link"])}" target="_blank" rel="noopener">Read the full story at {e(s["source"])} &rarr;</a></div>')
    extra = ""
    if s.get("community") and s.get("more"):
        extra = f'<a class="btn" href="{e(s["more"])}" target="_blank" rel="noopener nofollow ugc">Read more</a>'
    watch = watch_page_for(cfg, s) if not media.startswith('<div class="photo video') else ""
    if watch:  # a video we couldn't embed here: the photo and a button open it on our Watch Mansfield page
        extra = f'<a class="btn solid" href="{e(watch)}">&#9654; Watch the video</a>'
        if image or s.get("image"):
            src = image or "/" + s["image"]
            media = (f'<a class="photo" href="{e(watch)}" aria-label="Watch the video"><img src="{e(src)}" alt="{e(s["title"])}" '
                     f'referrerpolicy="no-referrer"><span class="play"></span></a>')
    gallery = ""
    if s.get("gallery"):
        pics = [p if p.startswith("https://") else "/" + p for p in s["gallery"]]
        tiles = "".join(f'<a class="gal-tile" href="{e(p)}" data-gal="{i}" aria-label="Photo {i + 1} of {len(pics)}">'
                        f'<img src="{e(p)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer"></a>' for i, p in enumerate(pics))
        gallery = (f'<section class="wu-card open gallery" aria-labelledby="gal-h"><h2 class="wu-head" id="gal-h">Photos ({len(pics)})</h2>'
                   f'<div class="gal-grid{" gal-acc" if 3 <= len(pics) <= 7 else ""}">{tiles}</div></section>{GALLERY_VIEWER}')
        extra = f'<a class="btn" href="#gal-h">See all {len(pics)} photos</a>' + extra
    url = page_url(cfg, s)
    sysk = is_sysk(s)
    if sysk:  # a profile sits beside the other profiles, then the rest of the good news
        same = [o for o in same if is_sysk(o)] + [o for o in same if not is_sysk(o)]
    rows = "".join(thumb(o) for o in same[:6])
    more_head, more_page, more_all = (("More people you should know", SYSK_PAGE, f"All of {SYSK_NAME}") if sysk else
                                      ("More Celebrations of Life", "celebrations.html", "All Celebrations of Life") if life else
                                      ("More good news", "", "All stories"))
    aside = (f'<aside class="watch-aside">{section_head(more_head)}<div class="side-list">{rows}</div>'
             f'<a class="explore" href="{e(site)}/{more_page}">{e(more_all)} '
             f'<span aria-hidden="true">&rsaquo;</span></a></aside>') if rows else ""
    kicker = (f'<a class="caps kicker" href="{e(site)}/{SYSK_PAGE}">{e(SYSK_NAME)}</a>' if sysk
              else f'<span class="caps kicker">{e(section)}</span>')
    series_note = (f'<p class="note story-note">Part of our <a class="link" href="{e(site)}/{SYSK_PAGE}">{e(SYSK_NAME)}</a> series. '
                   f'Know a neighbor Mansfield should meet? <a class="link" href="{e(site)}/submit.html#nominate">Nominate them</a>.</p>') if sysk else ""
    towns = town_links(cfg, s).replace('class="wrap note towns"', 'class="note towns story-note"')
    body = f"""<div class="sheet"><div class="stripes" aria-hidden="true"></div>{masthead(cfg, site, stories)}<main>
<section class="wrap watch-layout story-layout{"" if aside else " solo"}"><article class="watch-main">
{media}
<header class="watch-head">{kicker}<h1 class="hed">{e(s["title"])}</h1>
<p class="caps watch-meta">{" &middot; ".join(bits)}{' &middot; <span class="tag">Community</span>' if s.get("community") else ""}</p>
<div class="share"><a class="btn fb" href="{e(fb_share(url))}" target="_blank" rel="noopener">{FB_ICON}Share on Facebook</a>{extra}
<button class="textbtn" type="button" data-copy="{e(url)}">Copy link</button>
<button class="textbtn savebtn" type="button" data-save="{e(s["id"])}" data-u="{e(url)}" aria-pressed="false">Save</button></div></header>
{facts_html}{before_after(cfg, s)}
<section class="wu-card open" aria-labelledby="st-h"><h2 class="wu-head" id="st-h">{card_head}</h2><div class="wu-body">{story}</div></section>
{series_note}{follow_card(cfg)}{newsletter_inline(cfg)}{gallery}{towns}<p class="note story-note report">Spot a mistake, or are you in this post and want it changed or taken down? <a class="link" href="{e(report_link(cfg, s))}">Tell an editor</a> and we'll fix it fast.</p>
</article>{aside}</section>
{banner(cfg, "A4")}
{submit_band(cfg, site)}<div class="stripes" aria-hidden="true"></div></main>{footer(cfg)}</div>
<div class="toast" id="toast" role="status" aria-live="polite" hidden></div>"""
    if not life:  # what this story is about, for the reader's own "Picked for you" shelf (kept in their browser only)
        body += f'<span hidden data-topic="{e(insights.topic_of(s))}"></span>'
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">"
            f"{head(cfg, story_title(cfg, s), story_desc(cfg, s), url, (site + '/' + s['og_image']) if s.get('og_image') else image, 'article', story_data(cfg, s, image), indexable(s))}"
            f"</head><body>{body}{SCRIPT}</body></html>")


# Richland County towns that get their own "good news in ..." page, with a short true description of each.
TOWNS = [
    ("Mansfield", "the county seat of Richland County"), ("Ontario", "a city just west of Mansfield"),
    ("Shelby", "a city in northern Richland County"), ("Lexington", "a village south of Mansfield"),
    ("Bellville", "a village in southern Richland County"), ("Butler", "a village in southeastern Richland County"),
    ("Lucas", "a village southeast of Mansfield"), ("Plymouth", "a village on the Richland and Huron county line"),
    ("Shiloh", "a village in northern Richland County"),
]
TOWN_SURE = {"Mansfield", "Ontario", "Lexington", "Bellville", "Shiloh"}  # the rest are also people's names


def towns_of(*texts):
    """Towns a story is about. Names that are also surnames (Shelby, Lucas, Butler, Plymouth) need a place-like context."""
    text = " ".join(t or "" for t in texts)
    found = []
    for name, _ in TOWNS:
        if name in TOWN_SURE:
            hit = re.search(rf"\b{name}\b", text)
        else:
            hit = re.search(rf"\b(?:in|at|of|from|near|around) {name}\b|\b{name}(?:,? Ohio|,? OH\b| High| City| Schools?\b| Village| Middle| Elementary| Public Library)", text)
        if hit:
            found.append(name)
    return found


def town_url(cfg, name):
    return f"{cfg['site_url'].rstrip('/')}/town/{slug(name)}.html"


def story_towns(s):
    picked = towns_of(s.get("town"), s["title"], s["summary"])
    return [t for t in picked if t != "Mansfield"] + (["Mansfield"] if "Mansfield" in picked else [])


# A neighbor's post shorter than this stays out of search and carries no ads. AdSense reviewers flag a site for
# "low value content" when many ad pages hold only a sentence or two, so short posts still show, just quietly.
MIN_INDEX_WORDS = 120


def post_word_count(s):
    """How many words of the post's own text the story page shows (its write-up, or its summary when it has none)."""
    text = " ".join(s.get("body") or []) if s.get("body") else (s.get("summary") or "")
    return len(re.findall(r"[\w'’-]+", text))


# The quality standard (Bash, Dec 2026): nothing goes on the site without a real photo and a proper write-up, whoever
# posted it. No line-drawing stand-ins. The database (quality_problem() in supabase/schema.sql) won't approve a post
# that misses it; this is the second lock, for anything approved before the rule or pasted in by an editor.
MIN_POST_WORDS = 50   # a neighbor post, story or business spotlight: a real paragraph, not a line or two
MIN_LINK_WORDS = 15   # an editor-pasted link: the article's own summary, more than just its name


def word_count(text):
    return len(re.findall(r"[\w'’-]+", text or ""))


def meets_standard(s):
    """True if a story can show: a photo, and enough words for its kind (feed stories link out to the full article)."""
    if not s.get("image"):
        return False
    if s.get("community"):
        return post_word_count(s) >= MIN_POST_WORDS
    if s.get("picked"):
        return word_count(s.get("summary")) >= MIN_LINK_WORDS
    return True


def enforce_standard(stories, spotlights):
    """Leave out the stories and business spotlights that miss the quality standard, and say which ones."""
    keep = [s for s in stories if meets_standard(s)]
    spots = [b for b in spotlights if b.get("image") and word_count(b.get("what")) >= MIN_POST_WORDS]
    for x in [s for s in stories if s not in keep] + [b for b in spotlights if b not in spots]:
        if x.get("community") or x.get("picked"):
            note(f"Left out (needs a photo and a fuller write-up): {x.get('title') or x.get('name')}")
    return keep, spots


def indexable(s):
    """Only neighbors' own posts with real substance go to search engines. Pages that summarize another outlet's story
    stay out of the index, so Google sees original reporting here and sends people to the outlet for theirs."""
    return bool(s.get("community")) and post_word_count(s) >= MIN_INDEX_WORDS


def town_links(cfg, s):
    names = story_towns(s) if s["section"] != "life" else []
    if not names:
        return ""
    links = " · ".join(f'<a class="link" href="{e(town_url(cfg, t))}">More good news from {e(t)}</a>' for t in names[:3])
    return f'<p class="wrap note towns">{links}</p>'


def story_title(cfg, s):
    """The browser and search title: headline, then where it happened, so local searches match."""
    names = story_towns(s)
    where = f" · {names[0]}, Ohio" if names and s.get("community") else ""
    return f"{s['title']}{where} · {cfg['site_name']}"


def story_desc(cfg, s):
    a = s.get("athlete") or s.get("student") or {}
    facts = ", ".join(x for x in (a.get("School"), a.get("Sport") or a.get("Story type"), f"Class of {a['Class of']}" if a.get("Class of") else "") if x)
    text = s["summary"] or f"Good news from {cfg['site_name']}"
    return (f"{facts}. {text}" if facts else text)[:300]


def story_data(cfg, s, image):
    site = cfg["site_url"].rstrip("/")
    by = (s.get("source") or "").strip()
    art = {"@context": "https://schema.org", "@type": "NewsArticle", "headline": s["title"][:110],
           "description": s["summary"] or s["title"], "url": page_url(cfg, s), "mainEntityOfPage": page_url(cfg, s),
           "datePublished": s["date"].isoformat(), "dateModified": s["date"].isoformat(), "inLanguage": "en-US",
           "articleSection": SECTION_NAMES.get(s["section"], "Good News"),
           "contentLocation": {"@type": "Place", "name": "Richland County, Ohio"},
           "publisher": publisher(cfg), "image": [image or f"{site}/og.png"]}
    names = story_towns(s)
    if names:
        art["contentLocation"] = {"@type": "Place", "name": f"{names[0]}, Ohio"}
    if s.get("community"):
        art["author"] = {"@type": "Person", "name": by} if by and by != cfg["site_name"] else {"@id": f"{site}/#org"}
    else:
        art["isBasedOn"] = s.get("more") or s["link"]
    life = s["section"] == "life"
    crumbs = [("Sunny Mansfield", f"{site}/")]
    if life:
        crumbs.append(("Celebrations of Life", f"{site}/celebrations.html"))
    elif names:
        crumbs.append((f"Good news in {names[0]}", town_url(cfg, names[0])))
    crumbs.append((s["title"], page_url(cfg, s)))
    return [art, breadcrumbs(crumbs)]


def hub_data(cfg, name, path, about=""):
    """CollectionPage and breadcrumbs for a section page, so search engines see how the site is organized."""
    site = cfg["site_url"].rstrip("/")
    return [{"@context": "https://schema.org", "@type": "CollectionPage", "name": name, "url": f"{site}/{path}",
             "description": about, "isPartOf": {"@id": f"{site}/#site"}, "about": {"@type": "Place", "name": "Richland County, Ohio"}},
            breadcrumbs([("Sunny Mansfield", f"{site}/"), (name, f"{site}/{path}")])]


def breadcrumbs(items):
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i, "name": n, "item": u} for i, (n, u) in enumerate(items, 1)]}


LINK_TITLE = "(from link)"  # what the admin saves when the editor leaves the headline blank


def page_meta(page, *names):
    """The first filled-in <meta> tag among names (og:title, description...), from an article's HTML."""
    tags = re.findall(r"<meta\b[^>]*>", page, re.I)
    for n in names:
        for tag in tags:
            if re.search(rf"""(?:property|name)\s*=\s*["']{re.escape(n)}["']""", tag, re.I):
                m = re.search(r'content\s*=\s*"([^"]*)"', tag) or re.search(r"content\s*=\s*'([^']*)'", tag)
                if m and m.group(1).strip():
                    return html.unescape(m.group(1)).strip()
    return ""


def add_links(cfg, stories, links, sample=False):
    """Articles an editor pasted in the admin page. We read the headline, summary, photo and outlet from the
    article itself (its share tags), unless the editor typed their own. They show like any feed story."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=cfg.get("max_age_days", 21))
    seen = {re.sub(r"\W+", "", s["title"].lower())[:60] for s in stories} | {link_key(s["link"]) for s in stories}
    added = []
    for row in links:
        url = full_link(row["link"])
        if not url or row["date"] < cutoff or link_key(url) in seen:
            continue
        title = "" if row["title"] == LINK_TITLE else fix_pasted_title(row["title"])
        summary, image = row["summary"], None
        source = urllib.parse.urlparse(url).netloc.removeprefix("www.")
        if not sample:
            try:
                _, page = fetch(url, limit=1_500_000)
                found = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
                title = title or page_meta(page, "og:title", "twitter:title") or (clean(found.group(1)) if found else "")
                summary = summary or page_meta(page, "og:description", "description", "twitter:description")
                image = page_meta(page, "og:image", "og:image:secure_url", "twitter:image") or None
                source = page_meta(page, "og:site_name") or source
            except Exception as exc:
                note(f"Pasted link {url}: couldn't read it ({exc})")
        if not title:  # the site wouldn't let us read it; make a headline from the address, like "/new-park-opens/"
            parts = urllib.parse.urlparse(url).path.split("/")
            words = re.sub(r"\.\w+$", "", max(parts, key=lambda x: x.count("-")))  # the slug has the most dashes
            words = re.sub(r"[-_]+", " ", re.sub(r"[-_]?\d{5,}$|^\d+[-_]", "", words)).strip()
            title = words[:1].upper() + words[1:] if len(words) > 12 else ""
        if not title:
            note(f"Pasted link {url}: no headline found. Type one in the admin page.")
            continue
        s = {"title": clean(title, 200), "summary": clean(summary, 400), "link": url, "source": source,
             "image": image if image and image.startswith("https://") else None, "photos": True, "date": row["date"],
             "picked": True}
        key = re.sub(r"\W+", "", s["title"].lower())[:60]
        if key in seen:
            continue
        seen |= {key, link_key(url)}
        s["section"] = SECTION_BY_LABEL.get((row["section"] or "").lower()) or classify(s) or "good"
        if s["section"] not in SECTION_NAMES:
            s["section"] = "good"
        s["id"] = hashlib.sha1((s["link"] + s["title"]).encode()).hexdigest()[:10]
        added.append(s)
    if added:
        note(f"Pasted links: {len(added)} stories")
    return sorted(stories + added, key=lambda s: s["date"], reverse=True)


def link_key(url):
    """A link without https://, www. and a trailing slash, so the same article matches however it was typed."""
    url = re.sub(r"^https?://(www\.)?", "", (url or "").strip().lower())
    return re.sub(r"[?#].*$", "", url).rstrip("/") if "news.google." not in url else url


def title_key(title):
    return re.sub(r"\W+", "", (title or "").lower())[:80]


def drop_hidden(stories, hidden):
    """Leave out the stories an editor removed in the admin page (matched by link or headline)."""
    links = {link_key(h["link"]) for h in hidden if h.get("link")}
    titles = {title_key(h["title"]) for h in hidden if h.get("title")}
    keep = [s for s in stories if link_key(s.get("more") or s["link"]) not in links and link_key(s["link"]) not in links
            and title_key(s["title"]) not in titles]
    if len(keep) < len(stories):
        note(f"Removed by editors: {len(stories) - len(keep)} stories")
    return keep


SAME_WORDS = set("the a an and or of for to in on at by with from as is are was were be its it this that his her their our "
                 "your new 2nd 3rd 1st annual mansfield ohio richland county local area".split())


def story_words(text):
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2 and w not in SAME_WORDS}


def drop_feed_duplicates(stories):
    """When neighbors post their own story about something, skip the news-feed article on the same event,
    so the site and the Facebook Page don't run it twice. Same event = most of the shorter headline's words
    in common (at least 3), within a week of each other."""
    ours = [(s, story_words(s["title"])) for s in stories if s.get("community")]
    keep, dropped = [], []
    for s in stories:
        if not s.get("community") and ours:
            words = story_words(s["title"])
            for c, cw in ours:
                both = words & cw
                if (len(both) >= 3 and len(both) >= 0.6 * min(len(words), len(cw))
                        and abs((s["date"] - c["date"]).total_seconds()) < 7 * 86400):
                    dropped.append(f'{s["title"]} (same as "{c["title"]}")')
                    break
            else:
                keep.append(s)
            continue
        keep.append(s)
    # The same article can arrive twice (a feed and a pasted link, or two feeds with slightly different headlines).
    links, once = set(), []
    for s in keep:
        k = link_key(s.get("link")) if s.get("link") and not s.get("community") else None
        if k and k in links:
            dropped.append(f'{s["title"]} (same link as an earlier story)')
            continue
        links.add(k)
        once.append(s)
    keep = once
    for d in dropped:
        note(f"Skipped duplicate: {d}")
    return keep


def video_story_watch(cfg, community, watch_json):
    """The standard path for a neighbor's Facebook video story, so none needs fixing by hand (Myles Bradley, then June
    Burrage, December 2026): a story without a photo gets a Watch Mansfield cover made from its headline, and every
    Facebook video story joins Watch Mansfield right after the hand-picked videos, unless it's already there.
    Returns the stories whose covers still need drawing (make_video_covers, once the output folder exists)."""
    site = cfg["site_url"].rstrip("/")
    covers = []
    for s in community:
        if s.get("fb_video") and not s.get("image"):
            s["image"] = f"{site}/v/{s['id']}.jpg"
            covers.append(s)
    picks = cfg.setdefault("watch", [])
    have = {facebook_video(x.get("url", "")) for x in picks} - {""}
    spot = len([x for x in (watch_json.get("videos") or []) if x])  # right after the hand-picked videos
    for s in sorted(community, key=lambda s: s["date"]):
        if s.get("fb_video") and s["fb_video"] not in have:
            text = (s.get("summary") or "").split("\n")[0]
            picks.insert(min(spot, len(picks)), {"url": s["fb_video"], "title": s["title"], "image": s["image"], "writeup": text,
                                                 "tall": s.get("fb_tall")})
            have.add(s["fb_video"])
    return covers


def make_video_covers(stories, out):
    """v/<id>.jpg: the Watch Mansfield frame with the headline, for Facebook video stories sent in without a photo."""
    if not stories:
        return
    try:
        from posts import watch_image
    except ImportError as exc:
        note(f"Video covers: skipped ({exc})")
        return
    (out / "v").mkdir(parents=True, exist_ok=True)
    for s in stories:
        try:
            watch_image(s["title"], "", None).save(out / "v" / f"{s['id']}.jpg", quality=86, optimize=True, progressive=False)
        except Exception as exc:
            note(f"Video cover for {s['id']}: {exc}")


def merge_community(cfg, stories, community):
    for s in community:
        # A neighbor's post always opens its own page; any outside link becomes a "Read more" button there.
        s["more"], s["link"] = s["link"], page_url(cfg, s)
        if watch_page_for(cfg, s).startswith(cfg["site_url"].rstrip("/") + "/watch/"):
            s["label"] = "Watch Mansfield"  # a neighbor's post about a video that's also on Watch Mansfield
        elif is_sysk(s):
            s["label"] = SYSK_NAME  # its cards say which series it belongs to, wherever they show
    return sorted(stories + community, key=lambda s: s["date"], reverse=True)


PAGES = [("", "daily", "1.0"), ("events.html", "daily", "0.9"), ("sports.html", "daily", "0.8"), ("students.html", "daily", "0.7"), ("write.html", "monthly", "0.5"), ("send-a-story.html", "monthly", "0.4"), ("pets.html", "daily", "0.8"), ("businesses.html", "weekly", "0.8"), ("shop.html", "daily", "0.8"),
         ("fundraisers.html", "daily", "0.7"), ("free.html", "daily", "0.6"), ("jobs.html", "daily", "0.7"), ("homes.html", "daily", "0.7"), ("watch.html", "daily", "0.7"),
         ("submit.html", "monthly", "0.6"), ("birthdays.html", "daily", "0.6"), ("shoutouts.html", "daily", "0.6"), ("celebrations.html", "daily", "0.6"), ("someone-you-should-know.html", "daily", "0.7"), ("rules.html", "monthly", "0.4"), ("about.html", "monthly", "0.5"), ("contact.html", "yearly", "0.4"), ("link.html", "monthly", "0.4"), ("start.html", "monthly", "0.6"), ("partners.html", "monthly", "0.5"),
         ("advertise.html", "monthly", "0.4"), ("design.html", "monthly", "0.5"), ("privacy.html", "yearly", "0.2"), ("terms.html", "yearly", "0.2")]


AI_BOTS = ["GPTBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "Claude-SearchBot", "Claude-User", "PerplexityBot",
           "Perplexity-User", "Google-Extended", "Applebot", "Applebot-Extended", "Bingbot", "DuckAssistBot",
           "Amazonbot", "Meta-ExternalAgent", "MistralAI-User", "YouBot", "CCBot"]


def mark_thin(path):
    """Turn an already-built page into noindex,follow and take the AdSense script off it."""
    t = path.read_text()
    t = re.sub(r'<meta name="robots" content="[^"]*">', '<meta name="robots" content="noindex,follow">', t, count=1)
    t = re.sub(r'\n<script async src="https://pagead2\.googlesyndication\.com/[^"]*" crossorigin="anonymous"></script>', "", t)
    path.write_text(t)


def write_search_files(cfg, stories, businesses, out, towns=(), flyers=(), jobs=(), funds=(), homes=(), videos=(), thin=(), roundups=()):
    """robots.txt, sitemap.xml, news-sitemap.xml and llms.txt: how search engines and AI assistants find the paper.
    thin lists section pages that have nothing posted yet; they stay out of the sitemap."""
    site = cfg["site_url"].rstrip("/")
    now = datetime.now(timezone.utc)
    day = lambda d: d.strftime("%Y-%m-%d")
    urls = [(f"{site}/{p}", day(now), f, pr) for p, f, pr in PAGES if (p != "advertise.html" or ads_open(cfg)) and p not in thin]
    if giveaway_cfg(cfg):
        urls.append((f"{site}/giveaway.html", day(now), "weekly", "0.5"))
    if polls.current(cfg.get("polls")):
        urls.append((f"{site}/{polls.PAGE}", day(now), "weekly", "0.5"))
    urls += [(page_url(cfg, s), day(s["date"]), "weekly", "0.7") for s in stories if indexable(s)]
    urls += [(biz_url(cfg, b), day(now), "monthly", "0.6") for b in businesses if not b.get("sample")]
    urls += [(town_url(cfg, t), day(now), "daily", "0.8") for t in towns]
    urls += [(u, day(now), "daily", "0.7") for u in cfg.get("_topic_urls", [])]  # topic pages with enough stories
    if cfg.get("_weekend_live"):
        urls.append((f"{site}/this-weekend.html", day(now), "daily", "0.7"))
    urls += [(job_url(cfg, j), day(j["date"]), "weekly", "0.6") for j in jobs if j.get("pid")]
    today = eastern().date()
    dayof = lambda f: f["day"].date() if isinstance(f["day"], datetime) else f["day"]
    urls += [(site + event_url(f), day(now), "daily", "0.6") for f in flyers if f.get("day") and dayof(f) >= today]
    urls += [(site + fund_url(f), day(now), "weekly", "0.6") for f in funds if not f.get("day") or dayof(f) >= today]
    urls += [(home_url(cfg, h), day(now), "weekly", "0.5") for h in homes]
    urls += [(watch_url(cfg, v), day(now), "monthly", "0.6") for v in videos]
    if roundups:
        urls.append((f"{site}/roundup/", roundups[0]["date"], "weekly", "0.7"))
        urls += [(roundup_url(cfg, r), r["date"], "monthly", "0.7") for r in roundups]
    (out / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + "".join(
            f"<url><loc>{e(u)}</loc><lastmod>{m}</lastmod><changefreq>{f}</changefreq><priority>{p}</priority></url>\n"
            for u, m, f, p in urls) + "</urlset>\n")
    # Google News only wants articles from the last two days.
    fresh = [s for s in stories if indexable(s) and s["date"] > now - timedelta(days=2)]
    (out / "news-sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">\n'
        + "".join(f"<url><loc>{e(page_url(cfg, s))}</loc><news:news><news:publication><news:name>{e(cfg['site_name'])}</news:name>"
                  f"<news:language>en</news:language></news:publication><news:publication_date>{s['date'].isoformat()}"
                  f"</news:publication_date><news:title>{e(s['title'])}</news:title></news:news></url>\n" for s in fresh)
        + "</urlset>\n")
    welcome = "".join(f"User-agent: {b}\nAllow: /\nDisallow: /admin.html\nDisallow: /newsletter/\n\n" for b in AI_BOTS)
    if adsense_pub(cfg):  # AdSense checks /ads.txt to confirm which ad sellers may sell space on this site
        (out / "ads.txt").write_text(f"google.com, {adsense_pub(cfg)}, DIRECT, f08c47fec0942fa0\n")
    (out / "robots.txt").write_text(f"""# Everyone is welcome to read, index and cite Sunny Mansfield, including AI assistants.
# Neighbors' good news should be easy to find wherever people ask.
{welcome}User-agent: *
Allow: /
Disallow: /admin.html
Disallow: /artifact.html
Disallow: /newsletter/

Sitemap: {site}/sitemap.xml
Sitemap: {site}/news-sitemap.xml
""")
    recent = [s for s in stories if indexable(s)][:15]
    (out / "llms.txt").write_text(f"""# {cfg['site_name']}

> Sunny Mansfield is a curated local media outlet for Mansfield and Richland County, Ohio, that only shares positive news:
> community wins, local businesses, high school sports, events, fundraisers, free stuff and local jobs. It is created for the
> people and written by the people: neighbors, students, shop owners and mentors send stories, and editors review them.
> It skips crime, crashes and political arguments. Published by Ofgeneration LLC in Mansfield, Ohio.

Coverage area: Mansfield, Ontario, Lexington, Shelby, Bellville, Butler, Lucas, Plymouth and all of Richland County, Ohio.
Updated every 15 minutes. Stories from other outlets (Richland Source, Mansfield News Journal and others) are summarized with a
link to the original reporting; neighbors' own posts are original to Sunny Mansfield.

## Sections

- [Front page]({site}/): today's good news, the editor's headline, local business, causes, sports and events
- [Events]({site}/events.html): things to do in Mansfield and Richland County this weekend and coming up
- [Sports]({site}/sports.html): athlete spotlights, tournament brackets and good sports news
- [Student Voices]({site}/students.html): stories written by Richland County students, and the [student writer guide]({site}/write.html)
- [Adopt-a-Paw]({site}/pets.html): adoptable dogs at the Richland County Dog Shelter, a dog of the day, and adoption stories
- [Business spotlights]({site}/businesses.html): free pages for Richland County businesses
- [Fundraisers]({site}/fundraisers.html): local causes posted by neighbors (not run or verified by Sunny Mansfield)
- [Free Stuff]({site}/free.html): things neighbors are giving away, free only
- [Jobs]({site}/jobs.html): local jobs posted by Richland County employers
- [Homes]({site}/homes.html): houses and apartments for rent or sale, posted by local owners and agents

## Towns

""" + "".join(f"- [Good news in {t}, Ohio]({town_url(cfg, t)})\n" for t in towns) + f"""
## How to take part

- [Submit good news]({site}/submit.html)
- [Sunny rules and how verification works]({site}/rules.html)
{f"- [Advertise]({site}/advertise.html)" + chr(10) if ads_open(cfg) else ""}- [About]({site}/about.html) and [contact]({site}/contact.html)
- [Link to us: badges for local websites]({site}/link.html)
- [Privacy policy]({site}/privacy.html) and [terms]({site}/terms.html)
- Contact: {cfg['submit_email']}

## Feeds

- [All stories (RSS)]({site}/feed.xml)
- [Neighbor posts (RSS)]({site}/community.xml)
- [Sitemap]({site}/sitemap.xml)
- [Full text of recent posts and events for AI tools]({site}/llms-full.txt)

## Recent neighbor posts

""" + "".join(f"- [{s['title']}]({page_url(cfg, s)}): {(s['summary'] or '')[:160]}\n" for s in recent))
    full = [f"# {cfg['site_name']}: full text\n\nPositive local news from Mansfield and Richland County, Ohio. "
            f"Generated {now.strftime('%B %-d, %Y at %H:%M UTC')}. Each item links to its page on {site}.\n"]
    soon = [f for f in flyers if f.get("day")]
    if soon:
        full.append("\n## Upcoming events\n")
        full += [f"\n### {f['title']}\n- When: {f['day'].strftime('%A, %B %-d, %Y')}\n- Where: {f.get('town') or 'Richland County'}, Ohio\n"
                 + (f"- Details: {f['link']}\n" if f.get("link") else "") + (f"\n{f['summary']}\n" if f.get("summary") else "")
                 for f in soon]
    full.append("\n## Neighbor posts\n")
    for s in [s for s in stories if indexable(s)][:60]:
        where = ", ".join(story_towns(s)) or "Richland County"
        full.append(f"\n### {s['title']}\n- URL: {page_url(cfg, s)}\n- Published: {s['date'].strftime('%B %-d, %Y')}\n"
                    f"- Section: {SECTION_NAMES.get(s['section'], 'Good News')}\n- Where: {where}, Ohio\n"
                    f"- By: {s.get('source') or cfg['site_name']}\n\n{s['summary']}\n")
    (out / "llms-full.txt").write_text("".join(full))
    if cfg.get("indexnow_key"):
        (out / f"{cfg['indexnow_key']}.txt").write_text(cfg["indexnow_key"])


STORAGE_RE = re.compile(r"https://[a-z0-9]+\.supabase\.co/storage/v1/object/public/[^\s\"'<>()\\]+")


def attach_views(cfg, stories, sample=False):
    """Our own page counter (Supabase reach_* views) for the Facebook posts it powers: each story gets views_week and
    views_today, and the 30-day total goes in cfg["reach_total30"]. Quietly does nothing if the counter isn't there."""
    if sample or not backend_on(cfg):
        return
    key = cfg["supabase_anon_key"]
    base = cfg["supabase_url"].rstrip("/") + "/rest/v1/"
    get = lambda view: json.loads(fetch(base + view, limit=2_000_000, headers={"apikey": key, "Authorization": f"Bearer {key}"})[1])
    try:
        week = {r["path"]: r["views"] for r in get("reach_week?select=path,views")}
        today = {r["path"]: r["views"] for r in get("reach_today?select=path,views")}
        total = next((r["views"] for r in get("reach_summary?select=k,views&k=eq.all")), 0)
    except Exception as exc:
        note(f"Page counter: skipped ({exc})")
        return
    for st in stories:
        path = urllib.parse.urlparse(page_url(cfg, st)).path
        st["views_week"], st["views_today"] = week.get(path, 0), today.get(path, 0)
    cfg["reach_total30"] = total
    note(f"Page counter: {total:,} views in 30 days")


def localize_photos(cfg, out):
    """Copy every Supabase photo the pages use into /photos/, so visitors only ever see our own domain."""
    files = [f for f in out.rglob("*") if f.suffix in (".html", ".xml", ".json", ".txt") and f.is_file()]
    found = set()
    for f in files:
        found.update(STORAGE_RE.findall(f.read_text(errors="ignore")))
    if not found:
        return
    (out / "photos").mkdir(exist_ok=True)
    site = cfg["site_url"].rstrip("/")
    swap, failed = {}, 0
    for url in sorted(found):
        ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
        ext = ext if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif") else ".jpg"
        name = hashlib.sha1(url.encode()).hexdigest()[:16] + ext
        try:
            if not (out / "photos" / name).exists():
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    (out / "photos" / name).write_bytes(resp.read(7_000_000))
            swap[url] = f"{site}/photos/{name}"
        except Exception:
            failed += 1
    for f in files:
        text = f.read_text(errors="ignore")
        new = STORAGE_RE.sub(lambda m: swap.get(m.group(0), m.group(0)), text)
        if new != text:
            f.write_text(new)
    note(f"Photos: copied {len(swap)} community photos to /photos/" + (f" ({failed} failed, left as is)" if failed else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", action="store_true", help="use sample_stories.json instead of live feeds")
    ap.add_argument("--out", default=str(HERE / "site"))
    args = ap.parse_args()
    cfg = json.loads((HERE / "config.json").read_text())
    cfg["canonical_url"] = cfg["site_url"]  # the paper's own domain, from config.json
    cfg["site_url"] = os.environ.get("SITE_URL") or cfg["site_url"]  # set by the GitHub workflow
    watch_file = HERE / "watch.json"
    cfg["watch"] = load_watch(json.loads(watch_file.read_text()), args.sample) if watch_file.exists() else []
    for key in ("supabase_url", "supabase_anon_key"):
        cfg[key] = os.environ.get(key.upper()) or cfg.get(key, "")
    bestof.add_to_menu(cfg, NAV)  # "Best of Mansfield" in the Community menu while a contest is on
    cfg["polls"], cfg["poll_results"] = polls.load(), polls.load_results()  # weekly poll (polls.json, polls/results/)
    polls.add_to_menu(cfg["polls"], NAV)  # "Weekly Poll" in the Community menu
    # Sites served from a sub-folder (like user.github.io/sunny-mansfield) need it on local file paths.
    base = urllib.parse.urlparse(cfg["site_url"]).path.rstrip("/")
    rebase = lambda text: hang_quotes(re.sub(r'(["(])/(assets|brand)/', rf"\1{base}/\2/", text))
    businesses = json.loads((HERE / "businesses.json").read_text())
    stories = collect(cfg, args.sample)
    got = load_submissions(cfg, args.sample)
    covers = video_story_watch(cfg, got["stories"], json.loads(watch_file.read_text()) if watch_file.exists() else {})
    stories = add_links(cfg, stories, got["links"], args.sample)
    stories = merge_community(cfg, stories, got["stories"])
    stories = drop_feed_duplicates(drop_hidden(stories, got["hidden"]))
    if not args.sample:  # the made-up preview posts are short on purpose; the live site always holds to the standard
        stories, got["spotlights"] = enforce_standard(stories, got["spotlights"])
    for x in stories + got["listings"] + got["flyers"]:
        x["title"] = headline_style(x["title"])
    series, series_extra = collect_series(cfg, stories, args.sample)
    insights.add(stories)  # share score, business mention, story lead and topic (nothing without Jev)
    jev.save()
    if jev.available():
        st = jev.stats()
        note(f"Jev: {st['asked']} stories checked, {st['cached']} remembered, {st['failed']} failed (word lists used), "
             f"{st['tokens']:,} tokens")
    else:
        note("Jev: no TYPESAFE_API_KEY, so the word lists decided")
    dogs = fetch_shelter_dogs(cfg, args.sample)
    flyers, listings = got["flyers"], got["listings"]
    # Newest spotlights first; the example businesses only fill in until real ones arrive.
    # The example businesses only show in --sample previews: placeholder pages on the live site read as thin content.
    real = list(reversed(got["spotlights"])) + [b for b in businesses if not b.get("sample")]
    businesses = real + ([b for b in businesses if b.get("sample")][:max(0, 3 - len(real))] if args.sample else [])
    for b in businesses:
        b.setdefault("slug", slug(b["name"]))
    out = Path(args.out)
    (out / "s").mkdir(parents=True, exist_ok=True)
    make_video_covers(covers, out)
    quote = quote_of_the_day()
    shops = load_shops(args.sample)  # Shop Local: read once, used by shop.html, the front page's scent of the day and Facebook
    roundups = load_roundups()
    page = render_index(cfg, stories, businesses, flyers, listings, got["fundraisers"], got["headlines"], quote, got["jobs"],
                        got["birthdays"], dogs, shops, roundups)
    try:
        make_newsletter_issue(cfg, out, stories, flyers, got["fundraisers"], listings, got["jobs"], got["birthdays"], dogs)
    except Exception as exc:  # the newsletter never stops the site from building
        note(f"Newsletter issue: skipped ({exc})")
    (out / "index.html").write_text(rebase(
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">"
        + page.replace('<div class="sheet">', '</head><body><div class="sheet">', 1) + "</body></html>"))
    for folder in ("assets", "brand"):
        shutil.copytree(HERE / folder, out / folder, dirs_exist_ok=True)
    if (HERE / "brand" / "og.png").exists():
        shutil.copy(HERE / "brand" / "og.png", out / "og.png")
    if (HERE / "brand" / "favicon.ico").exists():
        shutil.copy(HERE / "brand" / "favicon.ico", out / "favicon.ico")  # browsers and Google ask for /favicon.ico
    if (HERE / "postcards").is_dir():
        shutil.copytree(HERE / "postcards", out / "postcards", dirs_exist_ok=True)
    # The private preview can't load files, so inline every /assets image and drop the favicon link.
    mime = {"jpg": "jpeg", "webp": "webp", "png": "png"}
    inline = lambda m: (m.group(1) + f"data:image/{mime[m.group(3)]};base64,"
                        + base64.b64encode((HERE / m.group(2)).read_bytes()).decode())
    preview = re.sub(r'(["(])/(assets/[\w./-]+\.(jpg|webp|png))', inline, page).replace('<link rel="icon" type="image/svg+xml" href="/brand/mark.svg">\n', "")
    (out / "artifact.html").write_text(preview)
    try:
        from posts import (make_birthday_invite_image, make_community_feed, make_daily_post, make_giveaway_images, make_post_images,
                           make_quote_feed, make_quote_image, make_series_feed, make_top_story_feed,
                           posted_history, save_posted)
        credit = "sunnymansfield.com"  # the line along the bottom of every post image
        attach_views(cfg, stories, args.sample)
        posted = posted_history(cfg, args.sample, note=note)  # what each Facebook slot featured lately (no repeats)
        make_post_images(stories, out, SECTION_NAMES, UA, credit, outlet_photos=cfg.get("frame_outlet_photos", False), note=note)
        make_daily_post(cfg, stories, businesses, flyers, got["fundraisers"], listings, out, SECTION_NAMES, UA, credit,
                        lambda s: page_url(cfg, s), note=note, posted=posted)
        make_quote_image(quote, out, credit, note=note)
        make_birthday_invite_image(out, credit, note=note)
        make_giveaway_images(cfg, out, note=note)
        make_quote_feed(cfg, quote, out, credit, birthdays=got["birthdays"], note=note, shoutouts=got["shoutouts"] + got["lives"])
        make_top_story_feed(cfg, stories, out, lambda s: page_url(cfg, s), note=note, posted=posted)
        save_posted(posted, out)
        make_community_feed(cfg, stories, flyers, got["fundraisers"], businesses, out, lambda s: page_url(cfg, s), UA, credit, note=note)
        make_series_feed(cfg, series, dogs, out, lambda s: page_url(cfg, s), UA, credit, dog_of_the_day, note=note,
                         homes=[{**h, "price_label": home_price_label(h), "facts": home_facts(h), "url": home_url(cfg, h)} for h in got["homes"]],
                         scent=lambda day: scent_for_post(shops, day))
    except ImportError as exc:
        note(f"Post images: skipped ({exc})")
    for s in stories + series_extra:
        (out / "s" / f"{s['id']}.html").write_text(rebase(render_story_page(cfg, s, stories)))
    write_roundups(cfg, stories, out, rebase)  # the Sunny Roundup: this week's data, saved weeks' pages and the archive
    push.write_files(cfg, stories, out, lambda s: page_url(cfg, s))  # web push alerts: sw.js, manifest, push.json
    for key, page, *_ in SERIES:
        (out / page).write_text(rebase(render_series(cfg, key, series[key], stories, dogs)))
    videos = watch_entries(cfg.get("watch") or [])
    pics = make_watch_images(videos, out)
    for v in videos:
        (out / "watch").mkdir(exist_ok=True)
        (out / v["page"]).write_text(rebase(render_watch_page(cfg, v, videos, stories, v["id"] in pics)))
    (out / "watch.html").write_text(rebase(render_watch_index(cfg, videos, stories)))
    (out / "e").mkdir(exist_ok=True)
    for f in flyers:
        (out / "e" / f"{f['id']}.html").write_text(rebase(render_event_page(cfg, f, flyers, stories)))
    # The quote of the day only goes to Facebook (quotes.xml + quote.jpg from posts.py); the old page sends people home.
    (out / "quote.html").write_text(rebase(render_moved(cfg, stories, "", "Good news")))
    (out / "feed.xml").write_text(render_feed(cfg, stories))
    try:
        from posts import fill_enclosure_lengths
        fill_enclosure_lengths(out, cfg["site_url"])
    except ImportError:
        pass
    (out / "b").mkdir(exist_ok=True)
    for b in businesses:
        (out / "b" / f"{b['slug']}.html").write_text(rebase(render_business(cfg, b, businesses, stories)))
    (out / "businesses.html").write_text(rebase(render_businesses(cfg, businesses, stories)))
    (out / "shop.html").write_text(rebase(render_shop(cfg, shops, stories)))
    (out / "submit.html").write_text(rebase(render_submit(cfg, stories)))
    (out / "birthdays.html").write_text(rebase(render_birthdays(cfg, got["birthdays"], stories)))
    (out / "shoutouts.html").write_text(rebase(render_shoutouts(cfg, got["birthdays"], got["shoutouts"], stories)))
    (out / "rules.html").write_text(rebase(render_rules(cfg, stories)))
    (out / "about.html").write_text(rebase(render_about(cfg, stories)))
    (out / "contact.html").write_text(rebase(render_contact(cfg, stories)))
    (out / "link.html").write_text(rebase(render_link(cfg, stories)))
    (out / "start.html").write_text(rebase(render_start(cfg, stories)))
    (out / "partners.html").write_text(rebase(render_partners(cfg, stories)))
    (out / "students.html").write_text(rebase(render_students(cfg, stories)))
    (out / "write.html").write_text(rebase(render_write_guide(cfg, stories)))
    (out / "send-a-story.html").write_text(rebase(render_send_pictures(cfg, stories)))
    for kind in LEGAL:
        (out / f"{kind}.html").write_text(rebase(render_legal(cfg, stories, kind)))
    if giveaway_cfg(cfg):
        (out / "giveaway.html").write_text(rebase(render_giveaway(cfg, stories)))
    (out / "fundraisers.html").write_text(rebase(render_fundraisers(cfg, got["fundraisers"], stories)))
    (out / "give").mkdir(exist_ok=True)
    for f in got["fundraisers"]:
        (out / "give" / f"{f['id']}.html").write_text(rebase(render_fund_page(cfg, f, got["fundraisers"], stories)))
    (out / "celebrations.html").write_text(rebase(render_celebrations(cfg, got["lives"], stories)))
    (out / SYSK_PAGE).write_text(rebase(render_sysk(cfg, stories)))
    (out / "sports.html").write_text(rebase(render_sports(cfg, stories, got["brackets"])))
    (out / "free.html").write_text(rebase(render_market(cfg, listings, stories)))
    (out / "market.html").write_text(rebase(render_moved(cfg, stories, "free.html", "Free Stuff")))
    (out / "given.html").write_text(rebase(render_given(cfg, stories)))
    if backend_on(cfg):
        (out / "connect.html").write_text(rebase(render_connect(cfg, stories)))
    (out / "free").mkdir(exist_ok=True)
    for x in listings:
        (out / "free" / f"{x['id']}.html").write_text(rebase(render_free_page(cfg, x, stories)))
    (out / "jobs.html").write_text(rebase(render_jobs(cfg, got["jobs"], stories)))
    (out / "jobs").mkdir(exist_ok=True)
    for j in got["jobs"]:
        (out / "jobs" / f"{j['id']}.html").write_text(rebase(render_job_page(cfg, j, stories)))
    (out / "homes.html").write_text(rebase(render_homes(cfg, got["homes"], stories)))
    (out / "homes").mkdir(exist_ok=True)
    for h in got["homes"]:
        (out / "homes" / f"{h['id']}.html").write_text(rebase(render_home_page(cfg, h, stories)))
    (out / "404.html").write_text(rebase(render_not_found(cfg, stories)))
    (out / "advertise.html").write_text(rebase(render_advertise(cfg, stories) if ads_open(cfg) else render_ads_soon(cfg, stories)))
    (out / "design.html").write_text(rebase(render_design(cfg, stories)))
    known = [b["name"] for b in businesses] + [x["name"] for x in shops]  # businesses we already know, for sponsor leads
    (out / "admin.html").write_text(rebase((render_admin(cfg, stories, pinned(stories, got["headlines"]), known))))
    (out / "town").mkdir(exist_ok=True)
    live_towns = []
    for name, about in TOWNS:
        (out / "town" / f"{slug(name)}.html").write_text(rebase(render_town(cfg, name, about, stories, businesses, got["fundraisers"])))
        if any(town_items(name, stories, businesses, got["fundraisers"])):
            live_towns.append(name)
    (out / "events.html").write_text(rebase(render_events(cfg, flyers, stories)))
    (out / "topics").mkdir(exist_ok=True)
    live_topics = []
    for key in insights.TOPICS:
        html_out, n = render_topic(cfg, key, stories)
        (out / "topics" / f"{key}.html").write_text(rebase(html_out))
        if n >= MIN_TOPIC_STORIES:
            live_topics.append(key)
    weekend = render_this_weekend(cfg, flyers, stories)
    cfg["_weekend_live"] = 'content="noindex' not in weekend
    (out / "this-weekend.html").write_text(rebase(weekend))
    cfg["_topic_urls"] = [f"{cfg['site_url'].rstrip('/')}/topics/{k}.html" for k in live_topics]
    # Section pages with nothing posted yet are just a "Be the first to post" box. Keep them out of search and the
    # sitemap, with no ads, until they have listings (Google counts empty pages as thin content).
    today = eastern().date()
    upcoming = [f for f in flyers if f.get("day") and (f["day"].date() if isinstance(f["day"], datetime) else f["day"]) >= today]
    thin = [page for page, items in (("fundraisers.html", got["fundraisers"]), ("free.html", listings), ("jobs.html", got["jobs"]),
                                      ("homes.html", got["homes"]), ("watch.html", videos), ("events.html", upcoming),
                                      ("businesses.html", businesses)) if not items]
    for page in thin:
        mark_thin(out / page)
    bestof.write(cfg, out, stories, shell, SB_JS, rebase)  # Best of Mansfield voting (config.json "best_of")
    polls.write(cfg, cfg.get("polls"), cfg.get("poll_results") or [], out, stories, shell, SB_JS, rebase)  # poll.html
    (out / "saved.html").write_text(rebase(render_saved(cfg, stories)))  # saved stories and home town (the bookmark in the menu bar)
    (out / "search.html").write_text(rebase(render_search(cfg, stories)))  # the magnifying glass in the menu bar
    (out / "search.json").write_text(json.dumps(search_index(cfg, stories, flyers, businesses, got["jobs"]), ensure_ascii=False,
                                                separators=(",", ":")))
    write_search_files(cfg, stories, businesses, out, live_towns, flyers, got["jobs"], got["fundraisers"], got["homes"], videos, thin, roundups)
    localize_photos(cfg, out)
    check_seo(out)
    write_health(out, stories, args.sample)
    if not args.sample and os.environ.get("GITHUB_ACTIONS") and datetime.now(timezone.utc).minute < 15:
        ping_indexnow(cfg, stories, flyers)  # once an hour on the live site
    print(f"Built {len(stories)} stories -> {out}", file=sys.stderr)


def write_health(out, stories, sample):
    """health.json: a small report on this build that tools/health_check.py reads to raise alerts.
    Not linked from the site; it holds no private data."""
    now = datetime.now(timezone.utc)
    newest = max((s["date"] for s in stories if not s.get("community")), default=None)
    skipped = [n for n in NOTES if ": skipped (" in n]
    (out / "health.json").write_text(json.dumps({
        "built": now.isoformat(timespec="seconds"), "sample": bool(sample), "stories": len(stories),
        "community_30d": sum(1 for s in stories if s.get("community") and s["date"] > now - timedelta(days=30)),
        "newest_news_hours": round((now - newest).total_seconds() / 3600, 1) if newest else None,
        "feeds_skipped": skipped, "notes": NOTES[-40:]}, indent=1))


CSS += push.CSS  # the Get alerts button and opt-in card


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        print("::error::Build failed: " + traceback.format_exc()[-700:].replace("\n", " | "), file=sys.stderr)
        raise
