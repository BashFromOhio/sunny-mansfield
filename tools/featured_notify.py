"""Growth plan automation 2: the "You're featured" notifier.

When an editor approves a story, flyer or fundraiser and its page is live, the person who sent it gets an email with
the link and one-tap Share buttons (Facebook, text message, copy link). People share stories about themselves, so
every approval brings in their friends.

Runs in update.yml right after each site build is published (so the link always works). Only posts with a photo
get a notice, each person hears once per post (Supabase table automation_log), and only posts approved in the last
3 days count, so turning it on never emails old submitters.

Settings: secrets SUPABASE_SERVICE_KEY and RESEND_API_KEY; variable EMAIL_SENDING = "on" to really send (dry run otherwise).
Texting isn't included: the submit form doesn't collect phone numbers, and texts need a paid SMS service.

Usage: python3 tools/featured_notify.py site
"""
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402
import growth50  # noqa: E402  (growth #21: link to the share page)

KIND = "featured"
WINDOW = timedelta(days=3)
MAX_PER_RUN = 25
# Sections that never get a notice: private, one-off or not a story page.
SKIP = {"birthday", "free stuff", "job", "home for rent or sale", "buy & sell", "bracket", "headline", "link", "hide",
        "join the team", "advertise", "shout-out", "celebration of life"}
PAGES = (("s", "story"), ("e", "event flyer"), ("give", "fundraiser"))


def first_name(name):
    name = (name or "").strip()
    return "" if "@" in name or not name else name.split()[0][:40]


def page_for(site, row):
    sid = auto.story_id(row)
    for folder, kind in PAGES:
        if (Path(site) / folder / f"{sid}.html").exists():
            return f"/{folder}/{sid}.html", kind
    return "", ""


def message(cfg, row, url, kind):
    who = first_name(row.get("name"))
    title = row["title"].strip()
    fb = "https://www.facebook.com/sharer/sharer.php?u=" + urllib.parse.quote(url + "?utm_source=facebook&utm_medium=social&utm_campaign=featured", safe="")
    sms = "sms:?&body=" + urllib.parse.quote(f"Look, we're on Sunny Mansfield! {url}")
    btn = ('display:inline-block;padding:12px 18px;border-radius:999px;font-weight:700;text-decoration:none;margin:4px 6px 4px 0;'
           'color:#fff;background:')
    photo = auto.first_photo(row)
    pic = f'<p><a href="{escape(url)}"><img src="{escape(photo)}" alt="" width="552" style="max-width:100%;border-radius:8px"></a></p>' if photo else ""
    html = (f"<p>{'Hi ' + escape(who) + ',' if who else 'Hi there,'}</p>"
            f"<p>Good news: your {kind} <b>“{escape(title)}”</b> is now live on Sunny Mansfield.</p>{pic}"
            f'<p><a href="{escape(url)}" style="{btn}#d9531e">See it on the site</a></p>'
            f"<p><b>Share it with your people.</b> Stories like yours are how neighbors find out about the good going on around town.</p>"
            f'<p><a href="{escape(fb)}" style="{btn}#1877f2">Share on Facebook</a>'
            f'<a href="{escape(sms)}" style="{btn}#012438">Text it to a friend</a></p>'
            + (f'<p><a href="{escape(cfg["site_url"].rstrip("/") + "/share.html?u=" + urllib.parse.quote(url, safe=""))}">'
               f'Get a ready-made caption to share</a></p>' if growth50.enabled(21) else "")
            + f'<p style="font-size:14px;color:#6b8393">Or copy this link: <a href="{escape(url)}">{escape(url)}</a></p>'
            f'<p>Know someone else doing great things? <a href="{escape(cfg["site_url"].rstrip("/"))}/submit.html">Tell us about them</a>.</p>'
            "<p>Thank you for sending it in!<br>Sunny Mansfield</p>")
    text = (f"{'Hi ' + who if who else 'Hi there'},\n\nGood news: your {kind} \"{title}\" is now live on Sunny Mansfield:\n{url}\n\n"
            f"Share it on Facebook: {fb}\n\nThank you for sending it in!\nSunny Mansfield")
    return "You're on Sunny Mansfield! ☀️", auto.email_shell("You're featured!", html, cfg), text


def main(site):
    cfg = auto.config()
    live = auto.is_on("EMAIL_SENDING")
    print(f"Featured notices. Mode: {'LIVE' if live else 'dry run (set EMAIL_SENDING=on to send)'}")
    since = (datetime.now(timezone.utc) - WINDOW).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        rows = auto.supabase("submissions?select=id,created_at,section,title,photo_url,name,email,reviewed_at"
                             f"&status=eq.approved&reviewed_at=gte.{since}&email=not.is.null&order=reviewed_at.asc&limit=200")
    except RuntimeError as x:
        print(f"  can't read approvals yet ({x}); nothing to do")
        return 0
    log = auto.Log().load(KIND)
    if live and not log.ok:
        print(f"::warning::Featured notices paused: can't read automation_log ({log.error}). Run supabase/automations.sql.")
        return 0
    base, sent = cfg["site_url"].rstrip("/"), 0
    for row in rows:
        key = f"{KIND}:{row['id']}"
        if row["section"].strip().lower() in SKIP or log.has(key) or "@" not in (row.get("email") or ""):
            continue
        if not auto.first_photo(row):
            continue  # no photo, no story on the site, so no notice
        path, kind = page_for(site, row)
        if not path:
            print(f"  not live yet: {row['title'][:70]}")
            continue
        if sent >= MAX_PER_RUN:
            print(f"  later (limit {MAX_PER_RUN} a run): {row['title'][:70]}")
            continue
        subject, html, text = message(cfg, row, base + path, kind)
        if auto.send_email(row["email"], subject, html, text, live=live):
            log.add(key, KIND)
        sent += 1
    print(f"  {sent} notice(s) {'sent' if live else 'would be sent'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "site"))
