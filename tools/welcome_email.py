"""Welcome email for new newsletter subscribers (new automation 4, Dec 2026).

After every site refresh, reads the newest active subscribers from beehiiv and sends each one a short welcome from
hello@sunnymansfield.com: what they'll get, the newest neighbor stories with photos, and how to send good news.
Each person is welcomed once (Supabase table automation_log, key "welcome:<beehiiv subscription id>"; no email
address is kept). Only people who subscribed in the last 2 days count, so switching it on never emails the whole list,
and "Pending" subscribers (who never confirmed) are skipped.

If beehiiv's own welcome email is also switched on (beehiiv > Settings > Emails > Welcome email), turn one of them off
so people don't get two.

Settings: secrets BEEHIIV_API_KEY, SUPABASE_SERVICE_KEY and RESEND_API_KEY; variable EMAIL_SENDING = "on" to really send.
Usage: python3 tools/welcome_email.py [site]   (site = the built site folder, for the newest stories; optional)
"""
import json
import os
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402

KIND = "welcome"
WINDOW = timedelta(days=2)
MAX_PER_RUN = 50
PUB = os.environ.get("BEEHIIV_PUBLICATION_ID", "pub_5144e321-f3e4-4ec9-9169-ecf21300b73a")


def new_subscribers(now=None):
    """Active subscribers from the last 2 days, newest first: [{"id", "email", "created"}]."""
    key = os.environ.get("BEEHIIV_API_KEY", "").strip()
    if not key:
        raise RuntimeError("BEEHIIV_API_KEY isn't set")
    now = now or datetime.now(timezone.utc)
    out, page = [], 1
    while page <= 5:
        q = urllib.parse.urlencode({"status": "active", "limit": 100, "page": page, "order_by": "created", "direction": "desc"})
        data = auto.http("GET", f"https://api.beehiiv.com/v2/publications/{PUB}/subscriptions?{q}",
                         {"Authorization": f"Bearer {key}"}).get("data") or []
        fresh = [s for s in data if s.get("email") and now - datetime.fromtimestamp(int(s.get("created") or 0), timezone.utc) <= WINDOW]
        out += fresh
        if len(fresh) < len(data) or len(data) < 100:
            break
        page += 1
    return out


def newest_stories(site, n=3):
    """The newest neighbor stories with photos, from the built site's push.json (same list the phone alerts use)."""
    try:
        items = json.loads((Path(site) / "push.json").read_text())
    except Exception:
        return []
    items = items.get("items", items) if isinstance(items, dict) else items
    base = auto.config()["site_url"].rstrip("/")
    out = []
    for i in items:
        if i.get("image") and i.get("url") and i.get("title"):
            out.append(dict(i, url=i["url"] if i["url"].startswith("http") else base + "/" + i["url"].lstrip("/")))
    return out[:n]


def message(cfg, stories):
    site = cfg["site_url"].rstrip("/")
    utm = "?utm_source=newsletter&utm_medium=email&utm_campaign=welcome"
    fb = cfg.get("facebook_page") or ""
    give = (cfg.get("newsletter") or {}).get("giveaway") or {}
    today = auto.eastern_now().date().isoformat()
    giveaway = ""
    if give.get("live") and give.get("ends", "") >= today:
        ends = datetime.fromisoformat(give["ends"]).strftime("%B %-d")
        giveaway = (f"<p>🎁 <b>You're entered</b> in our drawing for {escape(give.get('prize', 'a gift card'))}. "
                    f"We pick a winner after {escape(ends)} (<a href=\"{site}/giveaway.html\">rules</a>).</p>")
    cards = "".join(
        f'<tr><td style="padding:10px 0;border-top:1px solid #eee"><a href="{escape(s["url"] + utm)}" style="color:#2e1a10;text-decoration:none">'
        f'<img src="{escape(s["image"])}" alt="" width="120" style="float:left;width:120px;margin:0 12px 6px 0;border-radius:6px">'
        f'<b style="font:700 17px/1.3 Georgia,serif">{escape(s["title"])}</b></a></td></tr>'
        for s in stories)
    stories_html = (f'<p style="margin-top:20px"><b>Fresh from your neighbors:</b></p>'
                    f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{cards}</table>') if cards else ""
    body = (f"<p>Hi neighbor,</p>"
            f"<p>Thanks for joining Sunny Mansfield! Every Sunday you'll get the <b>Sunny Roundup</b>: the week's best good news "
            f"from Mansfield and Richland County, the local shops worth a visit, and what's coming up around town. No bad news, ever.</p>"
            f"{giveaway}"
            f"{stories_html}"
            f'<p style="margin-top:20px"><b>Got good news?</b> A new business, a kid who made you proud, a neighbor who helped out: '
            f'<a href="{site}/submit.html{utm}">send it in here</a>. Every story has a real photo and a proper write-up, and it may be featured on the site.</p>'
            + (f'<p>For a daily dose, <a href="{escape(fb)}">follow us on Facebook</a>.</p>' if fb else "")
            + "<p>Have a sunny day,<br>Sunny Mansfield</p>")
    html = auto.email_shell("Welcome to Sunny Mansfield ☀️", body, cfg)
    return "Welcome to Sunny Mansfield ☀️", html


def main(site="site"):
    cfg = auto.config()
    subs = new_subscribers()
    print(f"{len(subs)} active subscriber(s) from the last 2 days")
    if not subs:
        return 0
    log = auto.Log().load(KIND)
    live = auto.is_on("EMAIL_SENDING")
    if live and not log.ok:
        print(f"::warning::Welcome emails paused: can't read automation_log ({log.error}). Run supabase/automations.sql.")
        return 0
    subject, html = message(cfg, newest_stories(site))
    sent = 0
    for s in subs[:MAX_PER_RUN]:
        key = f"welcome:{s['id']}"
        if log.has(key):
            continue
        if auto.send_email(s["email"], subject, html, live=live):
            log.add(key, KIND)
            sent += 1
    print(f"::notice::Welcome emails ({'live' if live else 'dry run'}): {sent} sent")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:2]))
