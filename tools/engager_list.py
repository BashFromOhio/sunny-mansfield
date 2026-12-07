"""Growth plan automation 10: the weekly engager follow-up list (Sunday evening, .github/workflows/growth-weekly.yml).

Inviting people who reacted to a post to follow the Page is the fastest follower lever on Facebook (about 1 in 4 accept),
but Facebook hides WHO reacted from every outside tool, so this can't send the invites itself. Instead it emails Bash
the week's 10 most-engaged posts with their counts and a direct link to each, so the invites take a few minutes:
open the post, tap the reaction count, and press "Invite" next to everyone who doesn't follow yet.

Settings: secrets FB_PAGE_ID, FB_PAGE_TOKEN; variable EMAIL_SENDING = "on" to really send (dry run otherwise).
Usage: python3 tools/engager_list.py
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402

TOP = 10
FIELDS = ("id,message,permalink_url,created_time,shares,reactions.summary(true).limit(0),"
          "comments.filter(stream).summary(true).limit(0)")


def week_posts(page, now):
    since = int((now - timedelta(days=7)).timestamp())
    for fields in (FIELDS, FIELDS.replace(",comments.filter(stream).summary(true).limit(0)", "")):
        try:
            got = auto.fb_graph(f"{page}/posts", fields=fields, since=since, limit=100)
            break
        except RuntimeError as x:
            print(f"  ! {x}; trying without comment counts")
    else:
        return []
    out = []
    for p in got.get("data", []):
        r = (p.get("reactions") or {}).get("summary", {}).get("total_count", 0)
        c = (p.get("comments") or {}).get("summary", {}).get("total_count", 0)
        s = (p.get("shares") or {}).get("count", 0)
        out.append({"id": p["id"], "text": " ".join((p.get("message") or "(photo or video)").split())[:110],
                    "url": p.get("permalink_url") or f"https://www.facebook.com/{p['id']}", "reactions": r,
                    "comments": c, "shares": s, "score": r + 2 * c + 3 * s, "when": p.get("created_time", "")[:10]})
    return sorted(out, key=lambda p: -p["score"])


def build_email(cfg, posts):
    rows = [(f'<a href="{escape(p["url"])}">{escape(p["text"])}</a>', p["when"], f'{p["reactions"]:,}', f'{p["comments"]:,}',
             f'{p["shares"]:,}') for p in posts[:TOP]]
    total = sum(p["reactions"] for p in posts)
    html = (f"<p>This week the Page had <b>{len(posts)}</b> posts and <b>{total:,}</b> reactions. Here are the posts most worth "
            "inviting from. For each one: open it, tap the reaction count, and press <b>Invite</b> next to everyone who doesn't "
            "follow the Page yet. About 1 in 4 people accept.</p>"
            + auto.table(rows, ("Post", "Date", "Reactions", "Comments", "Shares"))
            + "<p style='font-size:13px;color:#7a6a5c'>Facebook doesn't let outside tools see who reacted, so the invites "
              "themselves have to be tapped in the Facebook app.</p>")
    return "This week's follow invites: top posts to invite from", auto.email_shell("Invite this week's engagers", html, cfg)


def main():
    cfg = auto.config()
    page = os.environ.get("FB_PAGE_ID", "").strip() or cfg.get("facebook_page_id", "")
    if not os.environ.get("FB_PAGE_TOKEN"):
        print("FB_PAGE_TOKEN isn't set yet; nothing to list")
        return 0
    posts = week_posts(page, datetime.now(timezone.utc))
    for p in posts[:TOP]:
        print(f"  {p['reactions']:>5} reactions {p['comments']:>4} comments {p['shares']:>3} shares  {p['text'][:60]}")
    if not posts:
        print("  no posts this week")
        return 0
    subject, html = build_email(cfg, posts)
    auto.send_email(auto.owner_email(cfg), subject, html)
    return 0


if __name__ == "__main__":
    sys.exit(main())
