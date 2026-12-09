"""Counts the Sunny Mansfield Facebook Page's posts per day and saves them to social.json, for the admin Reach tab.

Replaces the Zapier workflow "Count Facebook posts". Run nightly by .github/workflows/facebook-count-posts.yml,
which commits social.json when it changes. Reads the Page's posts from the last 4 days through the Graph API
(secrets FB_PAGE_ID and FB_PAGE_TOKEN) and keeps the higher count for each day, so a late or missed run loses nothing.

Usage: python3 tools/fb_count_posts.py [--save-to-github] [--late-evening-only]
  --save-to-github     read social.json from main and save the update there through the GitHub API (needs GITHUB_TOKEN
                       with contents: write, and GITHUB_REPOSITORY). Used by the site build, which can't push.
  --late-evening-only  do nothing unless it's 11 p.m. to midnight in Mansfield (the site build calls it every 15 minutes)
"""
import base64
import json
import os
import sys
import urllib.request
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


def github(method, path, body=None):
    req = urllib.request.Request(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}", method=method,
                                 data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                                          "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main(save_to_github=False, late_evening_only=False):
    if late_evening_only and datetime.now(EASTERN).hour != 23:
        print("Post count runs between 11 p.m. and midnight Eastern; not now.")
        return 0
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
    sha = None
    if save_to_github:
        cur = github("GET", "contents/social.json?ref=main")
        sha, old = cur["sha"], base64.b64decode(cur["content"]).decode()
    else:
        old = FILE.read_text() if FILE.exists() else None
    new = merge(old, counted, now.astimezone(EASTERN).strftime("%Y-%m-%d"))
    print(f"Counted {len(times)} post(s) in the last 4 days: {counted}")
    if save_to_github:
        if new == old:
            print("No change.")
            return 0
        day = now.astimezone(EASTERN).strftime("%Y-%m-%d")
        github("PUT", "contents/social.json", {"message": f"Facebook post count, {day}", "branch": "main", "sha": sha,
                                                "content": base64.b64encode(new.encode()).decode()})
        print(f"::notice::Facebook post count saved to social.json: {counted}")
        return 0
    if new != old:
        FILE.write_text(new)
        print("social.json updated.")
    else:
        print("No change.")
    return 0


if __name__ == "__main__":
    sys.exit(main(save_to_github="--save-to-github" in sys.argv, late_evening_only="--late-evening-only" in sys.argv))
