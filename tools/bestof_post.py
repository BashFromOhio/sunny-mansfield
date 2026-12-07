"""Best of Mansfield on Facebook (growth plan automation 12): a weekly "who's leading" post while voting is open, and a
winners post once it closes. Run by .github/workflows/best-of-mansfield.yml (Fridays about 6 p.m. Eastern, and daily to
catch the winners). Leaders come from the public bom_leaderboard view; the picture is assets/social/best-of-mansfield.jpg.

Never posts twice (it checks the Page's recent posts first). Dry run until FB_POSTING is "on", like fb_post.py.
Usage: python3 tools/bestof_post.py [--now]
"""
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402
import bestof  # noqa: E402
from fb_post import graph, key, recent_keys  # noqa: E402

IMAGE = "https://sunnymansfield.com/assets/social/best-of-mansfield.jpg"
SHOW = 6   # categories named in a leaders post (the busiest ones)


def leaders(c):
    rows = auto.supabase(f"bom_leaderboard?select=category,name,votes&contest=eq.{c['id']}&order=votes.desc&limit=2000", service=False)
    by = defaultdict(list)
    for r in rows:
        by[r["category"]].append(r)
    return by


def message(c, by, winners=False):
    cats = [k for k in c["categories"] if by.get(k)]
    if winners:
        lines = [f"🏆 The {c['title']} winners are in, picked by your votes:", ""]
        lines += [f"{k}: {by[k][0]['name']}" for k in cats]
        lines += ["", "Congratulations to every nominee, and thank you for voting! Tag a winner below 👇",
                  "", "#BestOfMansfield #Mansfield #MansfieldOhio #ShopLocal"]
        return "\n".join(lines)
    busiest = sorted(cats, key=lambda k: -sum(r["votes"] for r in by[k]))[:SHOW]
    lines = [f"☀️ {c['title']}: who's leading this week?", ""]
    for k in busiest:
        top = by[k][:2]
        lines.append(f"{k}: {top[0]['name']}" + (f", with {top[1]['name']} close behind" if len(top) > 1 else ""))
    end = date.fromisoformat(c["vote_until"])
    lines += ["", f"It's not over! Vote once a day in every category through {end:%B %-d}.",
              "👉 sunnymansfield.com/best-of.html", "", "#BestOfMansfield #Mansfield #MansfieldOhio #ShopLocal"]
    return "\n".join(lines)


def main(force=False):
    cfg = auto.config()
    c = bestof.contest(cfg)
    now_et = auto.eastern_now()
    ph = bestof.phase(c, now_et.date())
    live = auto.is_on("FB_POSTING")
    if not c or ph in ("soon", "closed"):
        print(f"Best of Mansfield: nothing to post (phase {ph}).")
        return 0
    winners = ph == "winners"
    if winners and now_et.date() > date.fromisoformat(c["vote_until"]) + timedelta(days=3):
        print("Best of Mansfield: winners were announced already.")
        return 0
    if not winners and not force and (now_et.weekday() != 4 or now_et.hour < 18):
        print("Best of Mansfield: leaders post goes out Fridays from 6 p.m. Eastern.")
        return 0
    try:
        by = leaders(c)
    except RuntimeError as x:
        print(f"Best of Mansfield: can't read the leaderboard ({x})")
        return 0
    if not any(by.values()):
        print("Best of Mansfield: no nominees with votes yet.")
        return 0
    text = message(c, by, winners)
    print(f"Mode: {'LIVE' if live else 'dry run (set FB_POSTING=on to post)'}\n{text}")
    page, token = os.environ.get("FB_PAGE_ID", "").strip(), os.environ.get("FB_PAGE_TOKEN", "").strip()
    if not (page and token):
        print("FB_PAGE_ID / FB_PAGE_TOKEN aren't set, so nothing was posted.")
        return 0
    if key(text) in recent_keys(page, token, datetime.now(timezone.utc)):
        print("Already on the Page.")
        return 0
    if live:
        r = graph("POST", f"{page}/photos", token, url=IMAGE, caption=text)
        print(f"Posted -> {r.get('post_id') or r.get('id')}")
    return 0


if __name__ == "__main__":
    sys.exit(main("--now" in sys.argv))
