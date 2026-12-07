"""Growth plan automation 9: the Instagram poster. Runs in update.yml right after each build is published (like fb_post.py).

Posts to the Sunny Mansfield Instagram (a Business or Creator account linked to the Facebook Page):
  - the daily 8 a.m. post from social.xml (the same framed photo and caption as Facebook), once it comes due
  - a reel once a day from noon Eastern: the daily reel (site/reel/today.mp4, tools/make_reel.py --daily), or on
    Sundays the week's top-stories reel (site/reel/this-week.mp4)
Instagram captions can't hold clickable links, so links become "link in bio". Nothing posts without a photo or video.

No state file: before posting it reads the account's recent posts and skips anything already there (same opening text).

Settings (GitHub > repo Settings > Secrets and variables > Actions):
  secret   FB_PAGE_TOKEN  the Page token fb_post.py uses; it also needs instagram_basic and instagram_content_publish
  secret   IG_USER_ID     the Instagram account's ID (optional: found from the Page if missing)
  variable IG_POSTING     "on" to really post. Anything else is a dry run that prints what it would post.

Usage: python3 tools/ig_post.py site
"""
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402
from fb_post import due_items, graph, key  # noqa: E402

REEL_HOUR = 12          # Eastern; reels go out from noon
LOOKBACK = 50           # recent Instagram posts checked for repeats


def ig_caption(text):
    """Instagram doesn't link URLs in captions: swap them for "link in bio" and keep the hashtags."""
    t = re.sub(r"👉\s*(Full story|Read every story|Read it)[^\n]*https?://\S+", "👉 Read it at the link in our bio", text)
    t = re.sub(r"https?://\S+", "(link in bio)", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()[:2200]


def ig_user(token):
    if os.environ.get("IG_USER_ID", "").strip():
        return os.environ["IG_USER_ID"].strip()
    page = os.environ.get("FB_PAGE_ID", "").strip() or auto.config().get("facebook_page_id", "")
    got = graph("GET", page, token, fields="instagram_business_account")
    return (got.get("instagram_business_account") or {}).get("id", "")


def recent_keys(ig, token):
    got = graph("GET", f"{ig}/media", token, fields="caption,timestamp", limit=LOOKBACK)
    return {key(m.get("caption", "")) for m in got.get("data", []) if m.get("caption")}


def wait_ready(container, token, minutes=5):
    for _ in range(minutes * 6):
        st = graph("GET", container, token, fields="status_code").get("status_code")
        if st == "FINISHED":
            return
        if st in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram couldn't process the media ({st})")
        time.sleep(10)
    raise RuntimeError("Instagram took too long to process the media")


def publish(ig, token, item):
    params = {"caption": item["caption"]}
    if item["kind"] == "reel":
        params.update(media_type="REELS", video_url=item["url"], share_to_feed="true")
        if item.get("cover"):
            params["cover_url"] = item["cover"]
    else:
        params["image_url"] = item["url"]
    container = graph("POST", f"{ig}/media", token, **params)["id"]
    wait_ready(container, token)
    return graph("POST", f"{ig}/media_publish", token, creation_id=container).get("id")


def todays_reel(site, cfg, now_et):
    if now_et.hour < REEL_HOUR:
        return None
    name, cap = ("this-week", "caption.txt") if now_et.weekday() == 6 else ("today", "today-caption.txt")
    folder = Path(site) / "reel"
    if not (folder / f"{name}.mp4").exists() or not (folder / cap).exists():
        return None
    base = cfg["site_url"].rstrip("/")
    text = (folder / cap).read_text()
    return {"kind": "reel", "title": f"{name} reel {now_et:%Y-%m-%d}", "url": f"{base}/reel/{name}.mp4?d={now_et:%Y%m%d}",
            "cover": f"{base}/reel/{name}.jpg?d={now_et:%Y%m%d}" if (folder / f"{name}.jpg").exists() else "",
            "caption": ig_caption(text)}


def main(site):
    cfg = auto.config()
    now = datetime.now(timezone.utc)
    live = auto.is_on("IG_POSTING")
    items = [{"kind": "photo", "title": i["title"], "url": i["link"], "caption": ig_caption(i["text"])}
             for i in due_items(site, now) if i["feed"] == "social.xml" and re.search(r"\.jpe?g(\?|$)", i["link"], re.I)]
    reel = todays_reel(site, cfg, now.astimezone(auto.EASTERN))
    if reel:
        items.append(reel)
    print(f"Instagram: {len(items)} item(s) due. Mode: {'LIVE' if live else 'dry run (set IG_POSTING=on to post)'}")
    if not items:
        return 0
    token = os.environ.get("FB_PAGE_TOKEN", "").strip()
    if not token:
        for i in items:
            print(f"  would post ({i['kind']}) {i['title'][:80]}  [FB_PAGE_TOKEN not set]")
        return 0
    try:
        ig = ig_user(token)
    except RuntimeError as x:
        print(f"::warning::Instagram: can't find the account linked to the Page ({x})")
        return 0
    if not ig:
        print("::warning::Instagram: no Instagram account is linked to the Page yet (or the token lacks instagram_basic)")
        return 0
    seen = recent_keys(ig, token)
    failed = 0
    for i in items:
        if key(i["caption"]) in seen:
            print(f"  already on Instagram: {i['title'][:80]}")
            continue
        if not live:
            print(f"  would post ({i['kind']}) {i['title'][:80]}")
            continue
        try:
            pid = publish(ig, token, i)
            seen.add(key(i["caption"]))
            print(f"  posted ({i['kind']}) {i['title'][:80]} -> {pid}")
        except Exception as x:
            print(f"! couldn't post {i['title'][:80]}: {x}")
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "site"))
