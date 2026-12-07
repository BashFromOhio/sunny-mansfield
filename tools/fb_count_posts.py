"""Counts the Sunny Mansfield Facebook Page's posts per day and saves them to social.json, for the admin Reach tab.

Replaces the Zapier workflow "Count Facebook posts". Run nightly by .github/workflows/facebook-count-posts.yml,
which commits social.json when it changes. Reads the Page's posts from the last 4 days through the Graph API
(secrets FB_PAGE_ID and FB_PAGE_TOKEN) and keeps the higher count for each day, so a late or missed run loses nothing.

Usage: python3 tools/fb_count_posts.py
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
from fb_post import graph  # noqa: E402

EASTERN = ZoneInfo("America/New_York")
FILE = HERE / "social.json"
HOW_TO = ("Written once a night by the GitHub workflow 'Count Facebook posts' (tools/fb_count_posts.py). "
          "facebook.days holds how many posts went out on the Sunny Mansfield Facebook Page each day (Eastern time). "
          "The admin Reach tab shows the last 30 days. Safe to edit by hand.")


def eastern_day(created_time):
    """'2026-11-24T01:02:59+0000' -> the day in Mansfield, like '2026-11-23'."""
    return datetime.strptime(created_time, "%Y-%m-%dT%H:%M:%S%z").astimezone(EASTERN).strftime("%Y-%m-%d")


def count(created_times):
    c = {}
    for t in created_times:
        d = eastern_day(t)
        c[d] = c.get(d, 0) + 1
    return c


def merge(old_text, counted, today):
    try:
        days = json.loads(old_text)["facebook"]["days"] if old_text else {}
    except (ValueError, KeyError, TypeError):
        days = {}
    for d, n in counted.items():
        days[d] = max(int(days.get(d, 0)), n)
    kept = dict(sorted(days.items())[-400:])
    return json.dumps({"_how_to": HOW_TO, "facebook": {"updated": today, "days": kept}}, indent=2, ensure_ascii=False) + "\n"


def main():
    page, token = os.environ.get("FB_PAGE_ID", "").strip(), os.environ.get("FB_PAGE_TOKEN", "").strip()
    if not (page and token):
        print("FB_PAGE_ID / FB_PAGE_TOKEN aren't set yet, so nothing can be counted.")
        return 0
    now = datetime.now(timezone.utc)
    since = int((now - timedelta(days=4)).timestamp())
    times, after = [], None
    for _ in range(20):
        params = {"fields": "created_time", "limit": 100, "since": since}
        if after:
            params["after"] = after
        got = graph("GET", f"{page}/posts", token, **params)
        times += [p["created_time"] for p in got.get("data", []) if p.get("created_time")]
        after = (got.get("paging") or {}).get("cursors", {}).get("after")
        if not (got.get("paging") or {}).get("next") or not after:
            break
    counted = count(times)
    old = FILE.read_text() if FILE.exists() else None
    new = merge(old, counted, now.astimezone(EASTERN).strftime("%Y-%m-%d"))
    print(f"Counted {len(times)} post(s) in the last 4 days: {counted}")
    if new != old:
        FILE.write_text(new)
        print("social.json updated.")
    else:
        print("No change.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
