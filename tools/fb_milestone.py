"""Thank-you post on the Facebook Page when its views pass a big milestone (200K, 250K, 500K, 1M, ...).

Nothing goes out on its own. Each run reads the Page's views for the last 28 days and, when a new milestone is
passed, prints a notice saying so. The post only goes out once Bash approves that milestone by setting the repo
variable FB_MILESTONE_OK to its number (for example 250000) under GitHub > Settings > Secrets and variables >
Actions > Variables. The image is already on the site (social/fb-milestone-<n>.jpg, made by posts.py).

An approved milestone is posted even if the views can't be read (the Page token may lack read_insights), and
never twice: the script looks back 120 days on the Page for the post first.

Usage: python3 tools/fb_milestone.py site
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fb_post import graph, key  # noqa: E402
from posts import FB_MILESTONES, TAGS, fb_link, short_number  # noqa: E402

SITE = "https://sunnymansfield.com"


def caption(m):
    if m == 200000:
        return ("\u2600\ufe0f 200,000 views in our FIRST MONTH. Thank you, Mansfield!\n\n"
                "A month ago Sunny Mansfield was just an idea: one place for the good news in our town. In our first "
                "month, the stories on this Page were seen more than 200,000 times. Every share, every story you sent in "
                "and every neighbor you tagged made that happen.\n\n"
                "And this was only month one. \U0001F31E More neighbors, more local businesses and more good news are "
                "coming every day.\n\n"
                f"\U0001F449 Got good news? Share it with us: {fb_link(SITE + '/submit.html', 'milestone')}\n\n"
                f"{TAGS} #GoodNews")
    return (f"☀️ {short_number(m)} views. Thank you, Mansfield!\n\n"
            f"In the last 28 days, the good news on this Page was seen more than {m:,} times. Every share, every story "
            f"you send in and every neighbor you tag is how good news gets around Mansfield.\n\n"
            f"Got good news? Share it here: {fb_link(SITE + '/submit.html', 'milestone')}\n\n{TAGS} #GoodNews")


def views_28d(page, token):
    """Total Page views over the last 28 days (sum of daily page_media_view), or None when Facebook won't say."""
    now = datetime.now(timezone.utc)
    try:
        got = graph("GET", f"{page}/insights", token, metric="page_media_view", period="day",
                    since=int((now - timedelta(days=28)).timestamp()), until=int(now.timestamp()))
        rows = got.get("data") or []
        if not rows:
            print("  (page_media_view: Facebook returned no data; the Page token may need read_insights)")
            return None, None
        return sum(int(v.get("value") or 0) for v in rows[0].get("values", [])), "page_media_view, daily sum"
    except Exception as x:
        print(f"  (page_media_view: {x})")
    return None, None


def already_posted(page, token, m):
    marker = key(caption(m))
    since = int((datetime.now(timezone.utc) - timedelta(days=120)).timestamp())
    for path, field in ((f"{page}/posts", "message"), (f"{page}/photos", "name")):
        params = {"fields": field, "limit": 100, "since": since}
        if path.endswith("/photos"):
            params["type"] = "uploaded"
        got = graph("GET", path, token, **params)
        while True:
            if any(key(p.get(field, "")) == marker for p in got.get("data", [])):
                return True
            nxt = got.get("paging", {}).get("next")
            if not nxt:
                break
            import urllib.request
            with urllib.request.urlopen(nxt, timeout=60) as r:
                got = json.load(r)
    return False


def main():
    page, token = os.environ.get("FB_PAGE_ID"), os.environ.get("FB_PAGE_TOKEN")
    live = os.environ.get("FB_POSTING", "").strip().lower() == "on"
    ok = (os.environ.get("FB_MILESTONE_OK") or "").replace(",", "").strip()
    if not (page and token):
        print("FB_PAGE_ID / FB_PAGE_TOKEN aren't set, so nothing to check.")
        return 0
    views, metric = views_28d(page, token)
    passed = [m for m in FB_MILESTONES if views and views >= m]
    if views is not None:
        print(f"Facebook Page views, last 28 days ({metric}): {views:,}")
    approved = int(ok) if ok.isdigit() and int(ok) in FB_MILESTONES else None
    if passed and passed[-1] != approved:
        print(f"::notice::Facebook views passed {passed[-1]:,}. To post the thank-you, set the repo variable "
              f"FB_MILESTONE_OK to {passed[-1]}. Image: {SITE}/social/fb-milestone-{passed[-1]}.jpg")
    if not approved:
        return 0
    if already_posted(page, token, approved):
        print(f"The {approved:,} thank-you is already on the Page.")
        return 0
    if not live:
        print(f"Would post the {approved:,} thank-you (dry run: FB_POSTING isn't on).")
        return 0
    r = graph("POST", f"{page}/photos", token, url=f"{SITE}/social/fb-milestone-{approved}.jpg", caption=caption(approved))
    print(f"::notice::Posted the {approved:,} Facebook views thank-you -> {r.get('post_id') or r.get('id')}")
    return 0


if __name__ == "__main__":
    if "--preview" in sys.argv:
        for m in FB_MILESTONES:
            print(f"--- {m}\n{caption(m)}\n")
        sys.exit(0)
    sys.exit(main())
