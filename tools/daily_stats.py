"""The morning stats email (replaces the Zapier "Daily Sunny Mansfield stats" idea, Dec 2026).

Every morning from 8 a.m. Eastern, one short email to Bash with yesterday's numbers:
  Site          visitors and page views yesterday (GA4 when GOOGLE_SERVICE_ACCOUNT_JSON is set, otherwise the site's own
                page-view counter), the most-read pages and where readers came from (Supabase page_views)
  Facebook      followers now and the change since the last email, posts that went out yesterday (social.json)
  Newsletter    beehiiv active subscribers now and the change since the last email
  Neighbors     what was sent in yesterday, and how many posts are still waiting for review
  Invite        yesterday's Facebook posts of stories Jev rates very shareable (share-scores.json), each with a direct
                link: the posts worth opening to invite everyone who reacted to follow the Page (a Meta One push;
                Facebook won't let outside tools send those invites)
Anything not set up yet shows as "not connected" instead of failing.

It runs inside the site build (update.yml), which starts every ~15 minutes, because GitHub often skips scheduled runs.
It does nothing outside 8 a.m. to noon Eastern and sends once a day (Supabase automation_log, kind "daily-stats").
Each day's numbers are saved to growth/daily.json (through the GitHub API, like the nightly post count), so the next
email can show the change. Dry run until the repo variable EMAIL_SENDING is "on".

Settings: RESEND_API_KEY, OWNER_EMAIL, EMAIL_SENDING, SUPABASE_SERVICE_KEY, FB_PAGE_ID, FB_PAGE_TOKEN, BEEHIIV_API_KEY,
          GOOGLE_SERVICE_ACCOUNT_JSON (optional), GITHUB_TOKEN + GITHUB_REPOSITORY (to save growth/daily.json).
Usage: python3 tools/daily_stats.py [--now]   (--now skips the 8-to-noon window, still once a day)
"""
import base64
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402
import scoreboard as sb  # noqa: E402

KIND = "daily-stats"
HISTORY = "growth/daily.json"
SKIP_PATHS = ("/admin", "/_from/", "/_ad/")


def ga4_yesterday():
    token = auto.google_token("https://www.googleapis.com/auth/analytics.readonly")
    if not token:
        return None
    body = {"dateRanges": [{"startDate": "yesterday", "endDate": "yesterday"}],
            "metrics": [{"name": "activeUsers"}, {"name": "screenPageViews"}]}
    got = auto.http("POST", f"https://analyticsdata.googleapis.com/v1beta/properties/{sb.GA4_PROPERTY}:runReport",
                    {"Authorization": f"Bearer {token}"}, body)
    vals = [int(float(m["value"])) for m in (got.get("rows") or [{"metricValues": [{"value": 0}, {"value": 0}]}])[0]["metricValues"]]
    return {"users": vals[0], "views": vals[1]}


def page_views(day):
    """[(path, views)] for one Eastern day from the site's own counter."""
    rows = auto.supabase(f"page_views?select=path,views&day=eq.{day}&limit=5000")
    return [(r["path"], int(r["views"])) for r in rows]


def split_views(rows):
    """Total reader views, top pages, top referrers. Leaves out admin pages and the ad / referrer counter rows."""
    pages, refs = Counter(), Counter()
    for path, n in rows:
        if path.startswith("/_from/"):
            refs[path[len("/_from/"):] or "?"] += n
        elif not any(path.startswith(p) for p in SKIP_PATHS):
            pages[path] += n
    return sum(pages.values()), pages.most_common(3), refs.most_common(3)


def submissions(day):
    nxt = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    # Eastern midnight to midnight, written with the offset so PostgREST compares it correctly in winter and summer
    off = auto.eastern_now().strftime("%z")
    off = off[:3] + ":" + off[3:]
    q = urllib.parse.quote
    sent = auto.supabase(f"submissions?select=section&created_at=gte.{q(day + 'T00:00:00' + off)}"
                         f"&created_at=lt.{q(nxt + 'T00:00:00' + off)}&limit=2000")
    waiting = auto.supabase("submissions?select=id&status=eq.pending&limit=2000")
    return Counter(r["section"] for r in sent), len(waiting)


def fb_posts(day):
    try:
        return json.loads((auto.HERE / "social.json").read_text())["facebook"]["days"].get(day)
    except Exception:
        return None


INVITE_SHARE = 2.0  # same bar as insights.INVITE_SHARE
SITE_DIR = Path(os.environ.get("SITE_DIR", "site"))


def share_scores(cfg):
    """{page path: {"share", "title"}} from this build (site/share-scores.json), or the live site's copy."""
    try:
        return json.loads((SITE_DIR / "share-scores.json").read_text())
    except Exception:
        pass
    try:
        url = cfg.get("site_url", "https://sunnymansfield.com").rstrip("/") + "/share-scores.json"
        with urllib.request.urlopen(url, timeout=20) as r:
            return json.load(r)
    except Exception:
        return {}


def _flat(t):
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def match_posts(posts, scores, bar=INVITE_SHARE):
    """Posts whose text links to, or names, a story scoring at least `bar`: [(title, share, permalink)], best first."""
    strong = [(p, v) for p, v in scores.items() if (v.get("share") or 0) >= bar]
    out = []
    for post in posts:
        text = post.get("message") or post.get("name") or ""
        flat = _flat(text)
        for path, v in strong:
            title = _flat(v.get("title"))
            if path in text or (len(title) > 15 and title[:60] in flat):
                out.append((v["title"], v["share"], post.get("permalink_url") or post.get("link") or ""))
                break
    seen, best = set(), []
    for row in sorted(out, key=lambda r: -r[1]):
        if row[0] not in seen:
            seen.add(row[0])
            best.append(row)
    return best[:5]


def invite_posts(cfg, day):
    """Yesterday's Facebook posts of very shareable stories (Eastern day), or None when the Page can't be read."""
    page = os.environ.get("FB_PAGE_ID", "").strip()
    scores = share_scores(cfg)
    if not page or not scores:
        return None
    off = auto.eastern_now().strftime("%z")
    start = datetime.fromisoformat(f"{day}T00:00:00{off[:3]}:{off[3:]}")
    since, until = int(start.timestamp()), int((start + timedelta(days=1)).timestamp())
    posts = []
    for path, fields in ((f"{page}/posts", "message,permalink_url"), (f"{page}/photos", "name,link")):
        params = {"fields": fields, "since": since, "until": until, "limit": 100}
        if path.endswith("/photos"):
            params["type"] = "uploaded"
        try:
            posts += auto.fb_graph(path, **params).get("data", [])
        except Exception:
            continue
    return match_posts(posts, scores)


def collect(day):
    snap = {"date": day, "fb": sb.safe(sb.fb_followers), "email": sb.safe(sb.beehiiv_subs), "fb_posts": fb_posts(day)}
    ga = sb.safe(ga4_yesterday)
    pv = sb.safe(page_views, day)
    if pv is not None:
        total, top, refs = split_views(pv)
        snap.update(counter_views=total, top=top, refs=refs)
    if ga:
        snap.update(visitors=ga["users"], views=ga["views"])
    snap["invite"] = sb.safe(invite_posts, auto.config(), day)
    sub = sb.safe(submissions, day)
    if sub:
        snap["sent"], snap["waiting"] = dict(sub[0]), sub[1]
    return snap


def change(now, before):
    c = sb.change(now, before)
    return f" ({c})" if c and c not in ("+0", "0") else ""


def build_email(cfg, snap, prev):
    site = cfg.get("site_url", "https://sunnymansfield.com").rstrip("/")
    prev = prev or {}
    rows = []
    if snap.get("visitors") is not None:
        rows.append(("Site visitors (GA4)", sb.fmt(snap["visitors"])))
        rows.append(("Page views (GA4)", sb.fmt(snap.get("views"))))
    elif snap.get("counter_views") is not None:
        rows.append(("Page views (site counter)", sb.fmt(snap["counter_views"])))
    else:
        rows.append(("Site visitors", "not connected"))
    rows.append(("Facebook followers", sb.fmt(snap.get("fb")) + change(snap.get("fb"), prev.get("fb"))))
    rows.append(("Facebook posts yesterday", sb.fmt(snap.get("fb_posts"))))
    rows.append(("Newsletter subscribers", sb.fmt(snap.get("email")) + change(snap.get("email"), prev.get("email"))))
    if snap.get("sent") is not None:
        sent = snap["sent"]
        detail = ", ".join(f"{v} {k}" for k, v in sorted(sent.items(), key=lambda kv: -kv[1]))
        rows.append(("Sent in by neighbors", f"{sum(sent.values())}" + (f" ({detail})" if detail else "")))
        rows.append(("Waiting for your review", sb.fmt(snap.get("waiting"))))
    html = auto.table(rows)
    if snap.get("top"):
        items = "".join(f"<li><a href='{escape(site + p)}' style='color:#c45a14'>{escape(p)}</a> · {n:,} views</li>"
                        for p, n in snap["top"])
        html += f"<h2 style='font:700 18px Georgia,serif;margin:22px 0 8px'>Most read yesterday</h2><ul>{items}</ul>"
    if snap.get("refs"):
        html += ("<p style='font-size:14px'>Readers came from: "
                 + escape(", ".join(f"{r} ({n:,})" for r, n in snap["refs"])) + "</p>")
    if snap.get("invite"):
        items = "".join(f"<li><a href='{escape(link)}' style='color:#c45a14'>{escape(title)}</a> · Jev share score {share:.1f} of 3</li>"
                        for title, share, link in snap["invite"] if link)
        if items:
            html += ("<h2 style='font:700 18px Georgia,serif;margin:22px 0 8px'>Invite people who reacted</h2>"
                     "<p style='font-size:14px'>Yesterday's posts of the stories Jev rated most shareable. Open each one, tap the "
                     "reaction count, and press Invite next to everyone who doesn't follow the Page yet.</p>"
                     f"<ul>{items}</ul>")
    if snap.get("waiting"):
        html += f"<p><a href='{escape(site)}/admin.html' style='color:#c45a14'>Review waiting posts</a></p>"
    html += "<p style='font-size:12px;color:#7a6a5c'>Changes are since yesterday's email. Admin page views are left out.</p>"
    return f"Sunny Mansfield yesterday ({snap['date']})", auto.email_shell("Yesterday at Sunny Mansfield", html, cfg)


def github(method, path, body=None):
    req = urllib.request.Request(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}", method=method,
                                 data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                                          "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def load_history():
    """(history dict, sha) from main through the GitHub API when possible, else the local file."""
    if os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY"):
        try:
            cur = github("GET", f"contents/{HISTORY}?ref=main")
            return json.loads(base64.b64decode(cur["content"]).decode()), cur["sha"]
        except Exception as x:
            print(f"  (no saved history yet: {str(x)[:80]})")
            return {"days": []}, None
    f = auto.HERE / HISTORY
    return (json.loads(f.read_text()) if f.exists() else {"days": []}), None


def save_history(history, sha, day):
    text = json.dumps(history, indent=1, ensure_ascii=False) + "\n"
    if os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY"):
        body = {"message": f"Daily stats, {day}", "branch": "main", "content": base64.b64encode(text.encode()).decode()}
        if sha:
            body["sha"] = sha
        github("PUT", f"contents/{HISTORY}", body)
    else:
        (auto.HERE / HISTORY).write_text(text)


def main(now=False):
    east = auto.eastern_now()
    if not now and not 8 <= east.hour < 12:
        print("Morning stats go out between 8 a.m. and noon Eastern; not now.")
        return 0
    day = (east.date() - timedelta(days=1)).isoformat()
    live = auto.is_on("EMAIL_SENDING")
    log = auto.Log().load(KIND)
    if live and not log.ok:
        print(f"::warning::Morning stats: can't read automation_log ({log.error[:100]}), so not sending.")
        return 0
    if log.has(day):
        print(f"Morning stats for {day} already sent.")
        return 0
    cfg = auto.config()
    history, sha = load_history()
    prev = next((d for d in reversed(history.get("days", [])) if d.get("date") != day), None)
    snap = collect(day)
    subject, html = build_email(cfg, snap, prev)
    sent = auto.send_email(auto.owner_email(cfg), subject, html)
    if sent:
        log.add(day, KIND)
        keep = {k: snap.get(k) for k in ("date", "fb", "email", "visitors", "views", "counter_views", "fb_posts", "waiting")}
        history["days"] = ([d for d in history.get("days", []) if d.get("date") != day] + [keep])[-400:]
        try:
            save_history(history, sha, day)
        except Exception as x:
            print(f"  ! couldn't save {HISTORY}: {x}")
    print(f"::notice::Morning stats for {day} ({'sent' if sent else 'dry run'}): "
          f"FB followers {sb.fmt(snap.get('fb'))}, newsletter {sb.fmt(snap.get('email'))}, "
          f"page views {sb.fmt(snap.get('counter_views'))}")
    return 0


if __name__ == "__main__":
    sys.exit(main("--now" in sys.argv))
