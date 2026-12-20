"""Thank people who comment on Spotlight posts, with a reply from the Sunny Mansfield Page.

Every top-level comment on a recent Spotlight post gets one friendly reply inviting them to nominate someone
who deserves recognition. A Spotlight post is any Page post from the last few days that recognizes someone:
a neighbor's story, athlete or business spotlight (captions whose link has utm_campaign=community,
community-video or spotlight), or any post whose text says "spotlight".

Never twice: every reply is remembered in the Supabase table automation_log (kind "fb-spotlight-reply", key =
the comment's id), and the Page's own replies under a comment are checked too. If the log can't be read,
nothing is posted. The Page's own comments and replies to replies are skipped.

Settings (GitHub > repo Settings > Secrets and variables > Actions):
  secret   FB_PAGE_ID, FB_PAGE_TOKEN   the same as fb_post.py. To read and answer comments the Page token also
                                       needs pages_read_user_content and pages_manage_engagement.
  variable FB_COMMENT_REPLIES          "on" to really reply. Anything else is a dry run that prints what it would say.
  secret   SUPABASE_SERVICE_KEY        to read and write automation_log

Usage: python3 tools/fb_spotlight_replies.py [--check]
  --check  read the Page and show what it would reply, never post
"""
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import auto  # noqa: E402
from fb_post import graph  # noqa: E402

LOG_KIND = "fb-spotlight-reply"
LOOKBACK = timedelta(days=7)   # Spotlight posts this new still get replies
MAX_PER_RUN = 10               # never flood a thread, even when a post goes viral; the rest wait for the next run
SUBMIT = "sunnymansfield.com/submit.html"

# Bash's words (Dec 19 2026): know anyone who needs recognition, feel free to make a submission, we are for the
# people's voices. A few versions, picked by comment, so the Page doesn't repeat itself word for word.
REPLIES = [
    "Thank you for the love! \U0001F49B If you know anyone who deserves some recognition, feel free to send them our way "
    f"at {SUBMIT}. Sunny Mansfield is for the people, and we're here to share your voices. \u2600\ufe0f",
    "Thanks for commenting! Know a neighbor, business or student who deserves a spotlight? Feel free to make a "
    f"submission at {SUBMIT}. We're here for the people and your voices. \u2600\ufe0f",
    "We appreciate you! \U0001F64C Is there someone in Mansfield you think needs some recognition? Submit them at "
    f"{SUBMIT}. This page is for the people, and every voice matters here. \u2600\ufe0f",
]


def is_spotlight(message):
    m = (message or "").lower()
    return ("spotlight" in m or "sunnymansfield.com/b/" in m
            or bool(re.search(r"utm_campaign=community(-video)?\b", m)))


def reply_for(comment_id):
    return REPLIES[sum(map(ord, comment_id)) % len(REPLIES)]


def spotlight_posts(page, token, now):
    got = graph("GET", f"{page}/posts", token, fields="id,message,created_time", limit=100,
                since=int((now - LOOKBACK).timestamp()))
    return [p for p in got.get("data", []) if is_spotlight(p.get("message"))]


def page_already_replied(comment_id, page, token):
    got = graph("GET", f"{comment_id}/comments", token, fields="from{id},message", limit=100)
    return any(str((c.get("from") or {}).get("id")) == str(page) for c in got.get("data", []))


def main(check=False):
    now = datetime.now(timezone.utc)
    live = auto.is_on("FB_COMMENT_REPLIES") and not check
    page, token = os.environ.get("FB_PAGE_ID", "").strip(), os.environ.get("FB_PAGE_TOKEN", "").strip()
    print(f"Spotlight comment replies. Mode: {'LIVE' if live else 'dry run (set FB_COMMENT_REPLIES=on to reply)'}")
    if not (page and token):
        print("FB_PAGE_ID / FB_PAGE_TOKEN aren't set, so nothing can be read.")
        return 0
    try:
        posts = spotlight_posts(page, token, now)
    except RuntimeError as x:
        print(f"! couldn't read the Page's posts: {x}")
        return 1
    print(f"  {len(posts)} Spotlight post(s) in the last {LOOKBACK.days} days")
    log = auto.Log().load(LOG_KIND)
    if not log.ok and live:
        print(f"! couldn't read automation_log ({log.error or 'unknown error'}), so no replies this run")
        return 1
    replied, failed, skipped = 0, 0, 0
    for p in posts:
        try:
            comments = graph("GET", f"{p['id']}/comments", token, fields="id,message,from{id},created_time",
                             filter="toplevel", order="chronological", limit=100).get("data", [])
        except RuntimeError as x:
            if "pages_read_user_content" in str(x):
                print("! the Page token can't read comments yet: it needs pages_read_user_content and pages_manage_engagement")
                return 1
            print(f"! couldn't read comments on {p['id']}: {x}")
            failed += 1
            continue
        print(f"  {p['id']}: {len(comments)} comment(s): {(p.get('message') or '').splitlines()[0][:60]}")
        for c in comments:
            cid = c["id"]
            if str((c.get("from") or {}).get("id")) == str(page) or log.has(cid):
                continue
            if replied >= MAX_PER_RUN:
                skipped += 1
                continue
            try:
                if page_already_replied(cid, page, token):
                    if live:
                        log.add(cid, LOG_KIND)
                    continue
            except RuntimeError as x:
                print(f"  ! couldn't check replies on comment {cid}: {x}")
                continue
            text = reply_for(cid)
            said = re.sub(r"\s+", " ", c.get("message") or "")[:60]
            if not live:
                print(f"  would reply to \"{said}\" on {p['id']}: {text}")
                replied += 1
                continue
            try:
                log.add(cid, LOG_KIND)  # log first, so a hiccup after posting can't lead to a second reply
                graph("POST", f"{cid}/comments", token, message=text)
                print(f"  replied to \"{said}\" on {p['id']}")
                replied += 1
                time.sleep(3)
            except Exception as x:
                print(f"! couldn't reply to comment {cid}: {x}")
                failed += 1
    print(f"::notice::Spotlight replies ({'live' if live else 'dry run'}): {len(posts)} posts, "
          f"{replied} {'replied' if live else 'would reply'}, {skipped} wait for next run, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(check="--check" in sys.argv))
