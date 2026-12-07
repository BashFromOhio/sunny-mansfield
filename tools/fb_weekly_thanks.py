"""Sunday thank-you post for the people who commented, reacted and shared on the Sunny Mansfield Facebook Page.

Replaces the Zapier workflow "Weekly top engagers shout-out". Run by .github/workflows/facebook-weekly-thanks.yml
on Sunday afternoons. Facebook doesn't let outside tools see WHO commented or reacted (names come back blank),
so the post thanks everyone and uses the week's totals instead of names. The picture is
assets/social/top-engagers.jpg (made once by tools/make_engager_image.py).

It posts only on Sunday from 2 p.m. Eastern (a manual run from the Actions tab skips the time check), and never twice:
it first looks at the Page's recent posts and stops if this week's thank-you is already there.

Uses the same settings as fb_post.py: secrets FB_PAGE_ID and FB_PAGE_TOKEN, and variable FB_POSTING = "on" to really
post (anything else is a dry run that prints the post it would make).

Usage: python3 tools/fb_weekly_thanks.py [--now | --check]
  --now    skip the Sunday-afternoon time check (still posts at most once a week)
  --check  test run: read the Page and show what it would do, never post (runs on every push that changes this job)
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fb_post import graph, key, recent_keys  # noqa: E402

EASTERN = ZoneInfo("America/New_York")
IMAGE = "https://sunnymansfield.com/assets/social/top-engagers.jpg"
MIN_FOR_NUMBERS = 10  # show the week's numbers only when there's something to brag about
OPENING = "Thanks for being a top engager and making it on to our weekly engagement list! 🎉"


def plural(n, one, many):
    return f"{n:,} {one if n == 1 else many}"


def message(week):
    totals = [t for t in (
        plural(week["comments"], "comment", "comments") if week["comments"] else "",
        plural(week["reactions"], "reaction", "reactions") if week["reactions"] else "",
        plural(week["shares"], "share", "shares") if week["shares"] else "",
    ) if t]
    numbers = ""
    if totals and week["comments"] + week["reactions"] >= MIN_FOR_NUMBERS:
        said = totals[0] if len(totals) == 1 else ", ".join(totals[:-1]) + " and " + totals[-1]
        numbers = f"\n\nThis week you left {said} on our posts. 🙌"
    return (OPENING +
            "\n\nTo everyone who commented, reacted and shared this week: you're the reason good Mansfield news reaches more neighbors." +
            numbers +
            "\n\nWant to make next week's list? Comment on a post and tell us what's making you smile. 🧡" +
            "\n\n#SunnyMansfield #MansfieldOhio #RichlandCounty #ThankYou")


def week_totals(page, token, now):
    """The week's comment, reaction and share totals. Comment counts need the pages_read_user_content permission,
    so without it this counts reactions and shares only; with neither, the post simply goes out without numbers."""
    for fields in ("id,comments.filter(stream).summary(true).limit(0),reactions.summary(true).limit(0),shares",
                   "id,reactions.summary(true).limit(0),shares", "id,shares"):
        try:
            return _totals(page, token, now, fields)
        except RuntimeError as x:
            print(f"  (counting without {fields.split(',')[1].split('.')[0]}: {x})")
    return {"posts": 0, "comments": 0, "reactions": 0, "shares": 0}


def _totals(page, token, now, fields):
    got = graph("GET", f"{page}/posts", token, fields=fields, limit=100, since=int((now - timedelta(days=7)).timestamp()))
    week = {"posts": 0, "comments": 0, "reactions": 0, "shares": 0}
    for _ in range(10):
        for p in got.get("data", []):
            week["posts"] += 1
            week["comments"] += (p.get("comments") or {}).get("summary", {}).get("total_count", 0)
            week["reactions"] += (p.get("reactions") or {}).get("summary", {}).get("total_count", 0)
            week["shares"] += (p.get("shares") or {}).get("count", 0)
        after = (got.get("paging") or {}).get("cursors", {}).get("after")
        if not (got.get("paging") or {}).get("next") or not after:
            break
        got = graph("GET", f"{page}/posts", token, fields=fields, limit=100,
                    since=int((now - timedelta(days=7)).timestamp()), after=after)
    return week


def main(force=False, check=False):
    now = datetime.now(timezone.utc)
    local = now.astimezone(EASTERN)
    live = os.environ.get("FB_POSTING", "").strip().lower() == "on" and not check
    force = force or check
    page, token = os.environ.get("FB_PAGE_ID", "").strip(), os.environ.get("FB_PAGE_TOKEN", "").strip()
    print(f"Mode: {'LIVE' if live else 'dry run (set FB_POSTING=on to post)'}. Eastern time: {local:%a %b %-d, %-I:%M %p}")
    if not force and not (local.weekday() == 6 and local.hour >= 14):
        print("Not Sunday afternoon in Mansfield yet, so nothing to do.")
        return 0
    if not (page and token):
        print("FB_PAGE_ID / FB_PAGE_TOKEN aren't set yet, so nothing can be counted or posted.")
        return 0
    opening = key(OPENING)
    if any(k.startswith(opening[:60]) for k in recent_keys(page, token, now)):
        print("::notice::Sunday thank-you: already on the Page this week.")
        return 0
    week = week_totals(page, token, now)
    text = message(week)
    print(f"This week: {week}\n--- post ---\n{text}\n------------")
    if not live:
        print(f"::notice::Sunday thank-you (dry run): would post now. Totals {week}")
        return 0
    r = graph("POST", f"{page}/photos", token, url=IMAGE, caption=text)
    print(f"Posted -> {r.get('post_id') or r.get('id')}")
    return 0


if __name__ == "__main__":
    sys.exit(main(force="--now" in sys.argv, check="--check" in sys.argv))
