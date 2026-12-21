"""Daily Mansfield Supply Co. product video on the Sunny Mansfield Facebook Page, one product a day in rotation.

The videos are listed in merch.json "videos" (made by tools/make_merch_videos.py, served from sunnymansfield.com).
Each Eastern-time day from 6 p.m. it posts the next video in the list with a caption and the store link. It runs in
every update.yml build, posts at most once a day, and remembers each post in automation_log (kind "fb-merch-video"),
so a repeated or late run never posts twice. If that log can't be read it doesn't post.

Uses the same settings as fb_post.py: secrets FB_PAGE_ID and FB_PAGE_TOKEN, SUPABASE_SERVICE_KEY, and variable
FB_POSTING = "on" to really post (anything else is a dry run that prints the post it would make).

Usage: python3 tools/fb_merch_video.py [--now | --check]
  --now    skip the 6 p.m. time check (still posts at most once a day)
  --check  print today's pick and caption, never post
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from auto import Log  # noqa: E402

HERE = Path(__file__).resolve().parent.parent
EASTERN = ZoneInfo("America/New_York")
SITE = "https://sunnymansfield.com"
POST_HOUR = 18
LOG_KIND = "fb-merch-video"
TAGS = "#MansfieldSupplyCo #SunnyMansfield #MansfieldOhio #RichlandCounty #419"


def pick(videos, day):
    """Rotate through the list, one video per day, the same pick for the whole day."""
    return videos[day.toordinal() % len(videos)]


def caption(v):
    return (f"{v['name']} | Mansfield Supply Co. × Sunny Mansfield\n\n{v['caption']}\n\n"
            f"${float(v['price']):,.2f} at {v['url']}\n\nEst. 1808. Built on grit.\n\n{TAGS}")


def post_video(page, token, file_url, title, description):
    data = urllib.parse.urlencode({"file_url": file_url, "title": title, "description": description,
                                   "access_token": token}).encode()
    req = urllib.request.Request(f"https://graph-video.facebook.com/v19.0/{page}/videos", data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.load(r)
    except urllib.error.HTTPError as x:
        body = x.read().decode(errors="replace")
        try:
            msg = json.loads(body)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            msg = body[:300]
        raise RuntimeError(f"Facebook said: {msg}") from None


def main():
    m = json.loads((HERE / "merch.json").read_text())
    videos = [v for v in m.get("videos", []) if (HERE / "assets" / "merch" / "videos" / f"{v['slug']}.mp4").exists()]
    if not videos:
        print("no product videos yet; nothing to post")
        return
    now = datetime.now(EASTERN)
    v = pick(videos, now.date())
    text = caption(v)
    file_url = f"{SITE}/assets/merch/videos/{v['slug']}.mp4"
    print(f"today's product video ({now:%Y-%m-%d}): {v['slug']} -> {file_url}\n{text}\n")
    if "--check" in sys.argv:
        return
    if "--now" not in sys.argv and now.hour < POST_HOUR:
        print(f"waiting until {POST_HOUR}:00 Eastern")
        return
    key = f"merch-video-{now:%Y-%m-%d}"
    live = os.environ.get("FB_POSTING", "").strip().lower() == "on"
    page, token = os.environ.get("FB_PAGE_ID"), os.environ.get("FB_PAGE_TOKEN")
    if not (live and page and token):
        print("dry run (FB_POSTING isn't on or the Page secrets are missing); not posting")
        return
    log = Log().load(LOG_KIND)
    if not log.ok:
        print(f"! couldn't read automation_log ({log.error or 'unknown error'}); not posting today's product video")
        return
    if log.has(key):
        print("today's product video is already up")
        return
    log.add(key, LOG_KIND)  # remember first, so a crash after posting can't lead to a second post
    res = post_video(page, token, file_url, f"{v['name']} | Mansfield Supply Co.", text)
    print(f"posted {v['slug']}: video {res.get('id')}")


if __name__ == "__main__":
    main()
