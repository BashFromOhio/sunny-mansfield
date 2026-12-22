"""Post the site's ready-made Facebook posts straight to the Sunny Mansfield Page, instead of through Zapier.

Runs in the GitHub workflow right after the site is built and published (so every image is already live).
It reads the posting feeds build.py writes into site/ and posts each item whose time has come:

  social.xml, community.xml, quotes.xml, series.xml  -> photo post (item link = the framed image, description = caption)
  links.xml                                          -> link post  (item link = the page,  description = message)
  videos.xml                                         -> link post  (item link = the Facebook reel or YouTube video, so it plays)

Never twice: every post it makes is remembered in the Supabase table automation_log (kind "fb-post"), and before
posting it also reads the Page's recent posts and skips anything already there (same opening text), which catches
items Zapier posted before. The log matters for video stories: a link post that shares a Facebook reel never shows up
when the Page's posts are read back, so the Page check alone missed it and the Myles Bradley story went out 11 times
on Dec 11 2026 (once every build for the 3 hours it was due). If the log can't be read, video shares wait.

Settings (GitHub > repo Settings > Secrets and variables > Actions):
  secret   FB_PAGE_ID     the Page's numeric ID
  secret   FB_PAGE_TOKEN  a Page access token with pages_manage_posts and pages_read_engagement
  variable FB_POSTING     "on" to really post. Anything else is a dry run that only prints what it would post.
  secret   SUPABASE_SERVICE_KEY  to read and write automation_log (see tools/auto.py)

Usage: python3 fb_post.py site
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))
import auto  # noqa: E402

GRAPH = "https://graph.facebook.com"
FEEDS = [("social.xml", "photo"), ("community.xml", "photo"), ("quotes.xml", "photo"),
         ("series.xml", "photo"), ("links.xml", "link"), ("videos.xml", "link")]
WINDOW = timedelta(hours=3)     # post items that came due in the last 3 hours (GitHub's schedule can run late)
LOOKBACK = timedelta(days=4)    # how far back to look on the Page for an item that's already posted
MAX_PER_RUN = 4                 # never flood the Page, even if many items come due at once
LOG_KIND = "fb-post"            # automation_log rows for posts this script made


def key(text):
    """The opening of a post, with spacing, links and punctuation flattened, to spot one that's already up."""
    t = re.sub(r"https?://\S+", "", text or "").lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()[:90]


# ---- A/B test (Bash approved Dec 22 2026) ----
# Card (A: framed image, link up top, hashtags) vs plain (B: the story's own photo, Tim-style words, link at the end).
# On the test days, neighbors' stories (community.xml "c-" items) post at 7:30 or 8:30 p.m. Eastern instead of their own
# time: the day's first story at 7:30, the second at 8:30, both by this app. Which slot gets which arm swaps each day.
# Stories that say TODAY / TONIGHT / THIS MORNING, extra stories, and stories without their own photo post as before.
# Each test post is saved in automation_log (kind "fb-ab": day, slot, arm, post id, title) to read the results by.
EASTERN = ZoneInfo("America/New_York")
AB_DAYS = ["2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26"]
AB_SLOTS = [(19, 30), (20, 30)]
AB_KIND = "fb-ab"
_URGENT = re.compile(r"^\s*(today|tonight|this morning|this afternoon|this evening|now)\b", re.I)


def ab_arm(day, slot):
    """Day 1: 7:30 = plain (B), 8:30 = card (A); day 2 the other way round; and so on."""
    return "B" if (AB_DAYS.index(day) + slot) % 2 == 0 else "A"


def ab_schedule(entries):
    """entries: (original time, guid, title, has plain photo) for every community.xml item. Returns
    {guid: (slot time, arm, day, slot)} for the stories the test moves into its evening slots."""
    by_day = {}
    for at, guid, title, has_plain in sorted(entries, key=lambda e: e[0]):
        local = at.astimezone(EASTERN)
        day = local.strftime("%Y-%m-%d")
        if day not in AB_DAYS or not guid.startswith("sunny2-c-") or not has_plain or _URGENT.match(title):
            continue
        if (local.hour, local.minute) >= AB_SLOTS[-1]:
            continue  # came in after the last slot: posts at its own time
        by_day.setdefault(day, []).append(guid)
    out = {}
    for day, guids in by_day.items():
        for slot, guid in enumerate(guids[:len(AB_SLOTS)]):
            h, m = AB_SLOTS[slot]
            y, mo, d = map(int, day.split("-"))
            when = datetime(y, mo, d, h, m, tzinfo=EASTERN).astimezone(timezone.utc)
            out[guid] = (when, ab_arm(day, slot), day, slot)
    return out


def already_up(item, seen):
    """True when the Page already has this post: same opening text, or a post that opens with the same headline.
    The headline check catches a story an admin already posted by hand with their own caption (Dec 22 2026: every story
    Tim posted by hand was posted again by this script an hour or three later, and the repeat got a few dozen views)."""
    if key(item["text"]) in seen:
        return True
    head = key(item.get("title", ""))
    return len(head) >= 20 and any(s.startswith(head) for s in seen)


def due_items(folder, now):
    items = []
    for name, kind in FEEDS:
        path = Path(folder) / name
        if not path.exists():
            continue
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError as x:
            print(f"! {name}: can't read ({x})")
            continue
        parsed = []
        for it in root.iter("item"):
            when = (it.findtext("pubDate") or "").strip()
            try:
                parsed.append((parsedate_to_datetime(when), it))
            except (TypeError, ValueError):
                continue
        test = {}
        if name == "community.xml":
            test = ab_schedule([(at, (it.findtext("guid") or "").strip(), (it.findtext("title") or "").strip(),
                                 bool((it.findtext("plainImage") or "").strip())) for at, it in parsed])
        for at, it in parsed:
            guid = (it.findtext("guid") or "").strip()
            ab = test.get(guid)
            if ab:
                at = ab[0]
            if not (now - WINDOW <= at <= now):
                continue
            link, text = (it.findtext("link") or "").strip(), (it.findtext("description") or "").strip()
            if ab and ab[1] == "B":
                link, text = (it.findtext("plainImage") or "").strip(), (it.findtext("plainCaption") or "").strip()
            if link and text:
                items.append({"feed": name, "kind": kind, "at": at, "link": link, "text": text,
                              "title": (it.findtext("title") or "").strip(), "guid": guid,
                              "ab": {"arm": ab[1], "day": ab[2], "slot": ab[3]} if ab else None})
    return sorted(items, key=lambda i: i["at"])


def log_keys(item):
    """What the log remembers an item by: its feed id (stable even if the caption is edited) and its opening text."""
    out = [f"text:{key(item['text'])}"]
    if item.get("guid"):
        out.insert(0, f"guid:{item['guid']}")
    return out


def invisible_on_page(item):
    """Link posts that share a Facebook video don't come back when the Page's posts are read, so only the log
    can tell whether one is already up."""
    return item["kind"] == "link" and "facebook.com" in urllib.parse.urlsplit(item["link"]).netloc.lower()


def graph(method, path, token, **params):
    params["access_token"] = token
    data = urllib.parse.urlencode(params).encode()
    url = f"{GRAPH}/{path}"
    req = (urllib.request.Request(url, data=data, method="POST") if method == "POST"
           else urllib.request.Request(url + "?" + data.decode()))
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as x:
        body = x.read().decode(errors="replace")
        try:
            msg = json.loads(body)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            msg = body[:300]
        raise RuntimeError(f"Facebook said: {msg}") from None


def image_ready(url, tries=6, pause=15):
    """True once the image URL answers 200 with an image. Right after a GitHub Pages deploy the CDN can still
    be serving the old site for a minute, and Facebook then answers "Missing or invalid image file"."""
    for n in range(tries):
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "sunny-mansfield-poster"})
            with urllib.request.urlopen(req, timeout=20) as r:
                if r.status == 200 and r.headers.get("Content-Type", "").startswith("image/"):
                    return True
        except Exception:
            pass
        if n < tries - 1:
            time.sleep(pause)
    return False


def post_photo(page, token, url, caption, tries=3, pause=30):
    """Post a photo, retrying when Facebook couldn't fetch the image yet."""
    image_ready(url)
    for n in range(tries):
        try:
            return graph("POST", f"{page}/photos", token, url=url, caption=caption)
        except RuntimeError as x:
            if "image" not in str(x).lower() or n == tries - 1:
                raise
            time.sleep(pause)


def recent_keys(page, token, now):
    """Opening text of everything the Page posted lately: posts (message) and uploaded photos (caption = name).
    Photo posts are read from /photos too, because a photo's caption doesn't always come back as the post's message."""
    since = int((now - LOOKBACK).timestamp())
    keys = set()
    for path, field in ((f"{page}/posts", "message"), (f"{page}/photos", "name")):
        params = {"fields": f"{field},created_time", "limit": 100, "since": since}
        if path.endswith("/photos"):
            params["type"] = "uploaded"
        try:
            got = graph("GET", path, token, **params)
        except RuntimeError as x:
            print(f"! couldn't read {path.split('/')[-1]}: {x}")
            continue
        rows = got.get("data", [])
        found = [p.get(field, "") for p in rows if p.get(field)]
        oldest = min((p.get("created_time", "") for p in rows), default="")
        print(f"  checked {len(found)} recent {path.split('/')[-1]} on the Page (of {len(rows)}, oldest {oldest})")
        if os.environ.get("FB_DEBUG"):
            for m in found:
                print(f"    {key(m)[:70]}")
        keys |= {key(m) for m in found}
    return keys


def main(folder):
    now = datetime.now(timezone.utc)
    live = os.environ.get("FB_POSTING", "").strip().lower() == "on"
    page, token = os.environ.get("FB_PAGE_ID", "").strip(), os.environ.get("FB_PAGE_TOKEN", "").strip()
    items = due_items(folder, now)
    print(f"{len(items)} item(s) due in the last {WINDOW}. Mode: {'LIVE' if live else 'dry run (set FB_POSTING=on to post)'}")
    if not items:
        return 0
    if not (page and token):
        print("FB_PAGE_ID / FB_PAGE_TOKEN aren't set yet, so nothing can be checked or posted.")
        for i in items:
            print(f"  would post [{i['feed']}] {i['title'][:80]}")
        return 0
    seen = recent_keys(page, token, now)
    log = auto.Log().load(LOG_KIND)
    if not log.ok:
        print(f"! couldn't read automation_log ({log.error or 'unknown error'}); Facebook video shares wait until it works")
    posted, failed, already, later, would = 0, 0, 0, 0, []
    for i in items:
        if already_up(i, seen) or any(log.has(k) for k in log_keys(i)):
            print(f"  already on the Page: [{i['feed']}] {i['title'][:80]}")
            already += 1
            continue
        if invisible_on_page(i) and not log.ok:
            print(f"  later (can't check the log for this video share): [{i['feed']}] {i['title'][:80]}")
            later += 1
            continue
        if posted >= MAX_PER_RUN:
            print(f"  later (limit {MAX_PER_RUN} a run): [{i['feed']}] {i['title'][:80]}")
            continue
        if not live:
            print(f"  would post ({i['kind']}) [{i['feed']}] {i['title'][:80]}")
            would.append(f"[{i['feed']}] {i['title'][:50]}")
            posted += 1
            continue
        if invisible_on_page(i):
            # Write the log first: if saving failed after posting, nothing could tell the next build it's already up.
            try:
                for k in log_keys(i):
                    log.add(k[:300], LOG_KIND)
            except Exception as x:
                print(f"! couldn't save to automation_log, so not posting [{i['feed']}] {i['title'][:80]}: {x}")
                failed += 1
                continue
        try:
            if i["kind"] == "photo":
                r = post_photo(page, token, i["link"], i["text"])
            else:
                r = graph("POST", f"{page}/feed", token, link=i["link"], message=i["text"])
            print(f"  posted [{i['feed']}] {i['title'][:80]} -> {r.get('post_id') or r.get('id')}")
            if i.get("ab"):
                a = i["ab"]
                print(f"  A/B test: arm {a['arm']} ({'plain photo' if a['arm'] == 'B' else 'card'}), {a['day']} slot {a['slot'] + 1}")
                try:
                    log.add(f"{a['day']}|{a['slot']}|{a['arm']}|{r.get('post_id') or r.get('id')}|{i['title'][:150]}", AB_KIND)
                except Exception as x:
                    print(f"! couldn't save the A/B record: {x}")
            seen.add(key(i["text"]))
            for k in log_keys(i):
                try:
                    log.add(k[:300], LOG_KIND)
                except Exception as x:  # the post is up; say so loudly, the Page check and the run summary still guard
                    print(f"! posted but couldn't save to automation_log: {x}")
            posted += 1
            time.sleep(5)
        except RuntimeError as x:
            if "image" in str(x).lower() and now - i["at"] < WINDOW - timedelta(minutes=30):
                # The image still wasn't reachable after retries. The item stays due, so the next build tries again.
                print(f"  later (image not reachable yet): [{i['feed']}] {i['title'][:80]}: {x}")
                later += 1
                continue
            print(f"! couldn't post [{i['feed']}] {i['title'][:80]}: {x}")
            failed += 1
        except Exception as x:  # keep going with the rest; the run fails at the end so GitHub emails the owner
            print(f"! couldn't post [{i['feed']}] {i['title'][:80]}: {x}")
            failed += 1
    print(f"::notice::Facebook posting ({'live' if live else 'dry run'}): {len(items)} due, {already} already on the Page, "
          f"{posted} {'posted' if live else 'would post'}, {later} retry next run, {failed} failed"
          + (f". Would post: {'; '.join(would)[:300]}" if would else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "site"))
