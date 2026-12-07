"""Growth plan automations 5 and 6: sponsor results reports and renewal reminders.

Sponsors are the config.json "ads" entries ({"spot": "A8", "name": ..., "link": ..., "image": ..., "until": "2027-01-31"}).
Their email addresses are NOT in config.json (this repo is public). They live in the secret SPONSOR_CONTACTS, as JSON:
  {"Joe's Bakery": "joe@example.com", "Main Street Hardware": "owner@example.com"}
A sponsor without an address there is skipped, and Bash still gets every report and reminder.

  python3 tools/sponsors.py remind   daily: 7 days before an ad's "until" date, email the sponsor a renewal note (and Bash);
                                     on the last day, email Bash; the day after, move the ad to "ads_ended" in config.json
                                     (the site already stops showing it on its own) so the list stays tidy
  python3 tools/sponsors.py report   1st of the month: for every ad that ran last month, its views and clicks (counted by the
                                     site in page_views as /_ad/<spot>/<name>/view and /click), plus Facebook reach for any
                                     "facebook_posts": ["<post id>"] listed on the ad; one email per sponsor, a summary to Bash

Each email goes once (Supabase table automation_log). Settings: secrets RESEND_API_KEY, SUPABASE_SERVICE_KEY,
SPONSOR_CONTACTS, FB_PAGE_TOKEN (optional); variables EMAIL_SENDING = "on" to really send, OWNER_EMAIL.
"""
import json
import os
import sys
from datetime import date, timedelta
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402

REMIND_DAYS = 7
SPOT_NAMES = {"A1": "Top banner", "A2": "Front page carousel card", "A3": "Section sponsor", "A4": "Story page banner",
              "A5": "Sports page sponsor", "A6": "Events sponsor", "A7": "Free Stuff sponsor", "A8": "Featured business",
              "S1": "Sponsored social post"}


def slug(text):
    import re
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:60] or "business"


def ad_key(a):
    """Same as build.py's ad_key: how the site labels this ad's view and click counts."""
    return f'{a.get("spot") or "A2"}/{slug(a.get("name") or "ad")[:60]}'


def contacts():
    try:
        return {k.strip().lower(): v.strip() for k, v in json.loads(os.environ.get("SPONSOR_CONTACTS") or "{}").items()}
    except ValueError:
        print("::warning::SPONSOR_CONTACTS isn't valid JSON; only Bash will get emails")
        return {}


def until(a):
    try:
        return date.fromisoformat(a["until"])
    except (KeyError, TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------------------------------- reminders

def remind(today=None, write=True):
    cfg = auto.config()
    today = today or auto.eastern_now().date()
    live = auto.is_on("EMAIL_SENDING")
    who, owner = contacts(), auto.owner_email(cfg)
    print(f"Sponsor reminders for {today}. Mode: {'LIVE' if live else 'dry run (set EMAIL_SENDING=on to send)'}")
    log = auto.Log().load("renewal")
    if live and not log.ok:
        print(f"::warning::Reminders paused: can't read automation_log ({log.error}). Run supabase/automations.sql.")
        return 0
    ended, keep = [], []
    for a in cfg.get("ads") or []:
        end = until(a)
        if not end:
            keep.append(a)
            continue
        left = (end - today).days
        name, spot = a.get("name", "Sponsor"), a.get("spot") or "A2"
        what = f"{SPOT_NAMES.get(spot, spot)} ({spot})"
        if 0 < left <= REMIND_DAYS:
            key = f"renewal:{ad_key(a)}:{end}:soon"
            if not log.has(key):
                to = who.get(name.lower())
                html = (f"<p>Hi {escape(name)} team,</p><p>Thank you for sponsoring Sunny Mansfield! Your <b>{escape(what)}</b> "
                        f"runs through <b>{end:%A, %B %-d}</b>.</p><p>Want to keep it going? Just reply to this email and we'll "
                        f"extend it. Pay for 3 months and save 10%, or 12 months and save 20%.</p><p>Thanks for supporting good news "
                        f"in Mansfield!<br>Sunny Mansfield</p>")
                if to:
                    auto.send_email(to, f"Your Sunny Mansfield ad ends {end:%b %-d}", auto.email_shell("Time to renew?", html, cfg),
                                    live=live, reply_to=owner)
                auto.send_email(owner, f"Renewal: {name} ({spot}) ends {end:%b %-d}" + ("" if to else " (no sponsor email on file)"),
                                auto.email_shell("Sponsor renewal coming up", f"<p><b>{escape(name)}</b>, {escape(what)}, ends "
                                                 f"{end:%A, %B %-d} ({left} day{'s' if left != 1 else ''}). "
                                                 + ("They got a renewal email." if to else
                                                    "Add their address to the SPONSOR_CONTACTS secret so they get reminders.")
                                                 + "</p>", cfg), live=live)
                if live:
                    log.add(key, "renewal")
        elif left == 0:
            key = f"renewal:{ad_key(a)}:{end}:today"
            if not log.has(key):
                auto.send_email(owner, f"Ends today: {name} ({spot})",
                                auto.email_shell("A sponsor's ad ends today", f"<p><b>{escape(name)}</b>, {escape(what)}, ends today. "
                                                 "Tomorrow the site stops showing it and it moves to ads_ended in config.json. "
                                                 "To renew, change its \"until\" date in config.json.</p>", cfg), live=live)
                if live:
                    log.add(key, "renewal")
        if left < 0:
            ended.append(a)
            print(f"  ended {end}: {name} ({spot}) -> ads_ended")
        else:
            keep.append(a)
            print(f"  {name} ({spot}) runs through {end} ({left} days left)")
    if ended and write:
        raw = json.loads((auto.HERE / "config.json").read_text())
        raw["ads"] = keep
        raw["ads_ended"] = (raw.get("ads_ended") or []) + ended
        (auto.HERE / "config.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
        print(f"  moved {len(ended)} ended ad(s) to ads_ended in config.json")
    return 0


# ---------------------------------------------------------------------------------------------------- monthly report

def month_range(today):
    first_this = today.replace(day=1)
    last = first_this - timedelta(days=1)
    return last.replace(day=1), last


def ad_counts(start, end):
    """{ad key: {"view": n, "click": n}} from page_views for start..end (needs SUPABASE_SERVICE_KEY)."""
    rows = auto.supabase(f"page_views?select=path,views&day=gte.{start}&day=lte.{end}&path=like./_ad/*&limit=20000")
    out = {}
    for r in rows:
        parts = r["path"].strip("/").split("/")   # _ad, spot, name, view|click
        if len(parts) == 4 and parts[3] in ("view", "click"):
            k = f"{parts[1]}/{parts[2]}"
            out.setdefault(k, {"view": 0, "click": 0})[parts[3]] += r["views"]
    return out


def fb_reach(post_ids):
    total, seen = 0, False
    for pid in post_ids or []:
        try:
            got = auto.fb_graph(f"{pid}/insights", metric="post_impressions_unique")
            vals = [v["values"][0]["value"] for v in got.get("data", []) if v.get("values")]
            if vals:
                total, seen = total + int(vals[0]), True
        except Exception as x:
            print(f"  ! Facebook reach for {pid}: {x}")
    return total if seen else None


def report(today=None):
    cfg = auto.config()
    today = today or auto.eastern_now().date()
    start, end = month_range(today)
    month = f"{start:%B %Y}"
    live = auto.is_on("EMAIL_SENDING")
    who, owner = contacts(), auto.owner_email(cfg)
    print(f"Sponsor reports for {month}. Mode: {'LIVE' if live else 'dry run (set EMAIL_SENDING=on to send)'}")
    ads = [a for a in (cfg.get("ads") or []) + (cfg.get("ads_ended") or [])
           if (not until(a) or until(a) >= start) and (not a.get("from") or a["from"] <= str(end))]
    if not ads:
        print("  no sponsors ran last month")
        return 0
    try:
        counts = ad_counts(start, end)
    except RuntimeError as x:
        print(f"  can't read ad counts ({x}); reports will show 0")
        counts = {}
    log = auto.Log().load("sponsor-report")
    if live and not log.ok:
        print(f"::warning::Reports paused: can't read automation_log ({log.error}). Run supabase/automations.sql.")
        return 0
    summary = []
    for a in ads:
        k, name, spot = ad_key(a), a.get("name", "Sponsor"), a.get("spot") or "A2"
        c = counts.get(k, {"view": 0, "click": 0})
        rate = f"{100 * c['click'] / c['view']:.1f}%" if c["view"] else "–"
        reach = fb_reach(a.get("facebook_posts"))
        rows = [("Spot", f"{SPOT_NAMES.get(spot, spot)} ({spot})"), ("Times your ad was shown", f"{c['view']:,}"),
                ("Clicks to your site", f"{c['click']:,}"), ("Click rate", rate)]
        if reach is not None:
            rows.append(("People reached on Facebook", f"{reach:,}"))
        summary.append((name, spot, f"{c['view']:,}", f"{c['click']:,}", rate, "yes" if who.get(name.lower()) else "no address"))
        key = f"report:{start:%Y-%m}:{k}"
        to = who.get(name.lower())
        if to and not log.has(key):
            html = (f"<p>Hi {escape(name)} team,</p><p>Here's how your Sunny Mansfield ad did in {month}:</p>{auto.table(rows)}"
                    "<p>Views count each time a neighbor's screen showed your ad (robots and our own editors don't count). "
                    "Clicks are taps through to your link.</p><p>Thank you for supporting good news in Mansfield!<br>Sunny Mansfield</p>")
            if auto.send_email(to, f"Your Sunny Mansfield results for {month}", auto.email_shell(f"{month} results", html, cfg),
                               live=live, reply_to=owner):
                log.add(key, "sponsor-report")
    auto.send_email(owner, f"Sponsor results, {month}",
                    auto.email_shell(f"Sponsor results, {month}", auto.table(summary, ("Sponsor", "Spot", "Views", "Clicks", "Rate", "Emailed"))
                                     + "<p>Sponsors marked “no address” need an entry in the SPONSOR_CONTACTS secret.</p>", cfg), live=live)
    for s in summary:
        print("  " + " | ".join(s))
    return 0


if __name__ == "__main__":
    job = sys.argv[1] if len(sys.argv) > 1 else ""
    if job == "remind":
        sys.exit(remind())
    if job == "report":
        sys.exit(report())
    print(__doc__)
    sys.exit(2)
