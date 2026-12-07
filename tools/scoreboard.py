"""Growth plan automation 3: the weekly scoreboard email (Sunday about 7 p.m. Eastern, .github/workflows/growth-weekly.yml).

Pulls this week's numbers and emails Bash how they stack up against this month's targets in growth/targets.json:
  Site visitors    GA4 (secret GOOGLE_SERVICE_ACCOUNT_JSON; the service account needs Viewer on the GA4 property),
                   or the site's own page-view counter in Supabase until that's set up
  Facebook         followers on the Page (secrets FB_PAGE_ID, FB_PAGE_TOKEN)
  Newsletter       beehiiv active subscribers (secret BEEHIIV_API_KEY)
  Sponsors         ads running now in config.json
  Submissions      what neighbors sent this week, by section (secret SUPABASE_SERVICE_KEY)
Each week's numbers are saved to growth/scoreboard.json, so the email shows the change from last week.
Anything not set up yet shows as "not connected" instead of failing.

Usage: python3 tools/scoreboard.py [--no-save]
"""
import json
import os
import sys
from collections import Counter
from datetime import date, timedelta
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402

GA4_PROPERTY = os.environ.get("GA4_PROPERTY_ID", "565699770")
BEEHIIV_PUB = os.environ.get("BEEHIIV_PUBLICATION_ID", "pub_5144e321-f3e4-4ec9-9169-ecf21300b73a")
HISTORY = auto.HERE / "growth" / "scoreboard.json"
TARGETS = auto.HERE / "growth" / "targets.json"
LABELS = {"fb": "Facebook followers", "visitors": "Site visitors (last 30 days)", "email": "Newsletter readers", "sponsors": "Paying businesses"}


def ga4_users():
    token = auto.google_token("https://www.googleapis.com/auth/analytics.readonly")
    if not token:
        return None
    body = {"dateRanges": [{"startDate": "7daysAgo", "endDate": "yesterday", "name": "week"},
                           {"startDate": "30daysAgo", "endDate": "yesterday", "name": "month"}],
            "metrics": [{"name": "activeUsers"}, {"name": "sessions"}, {"name": "screenPageViews"}]}
    got = auto.http("POST", f"https://analyticsdata.googleapis.com/v1beta/properties/{GA4_PROPERTY}:runReport",
                    {"Authorization": f"Bearer {token}"}, body)
    out = {}
    for row in got.get("rows", []):
        rng = row["dimensionValues"][0]["value"] if row.get("dimensionValues") else "week"
        vals = [int(float(m["value"])) for m in row["metricValues"]]
        out[rng] = {"users": vals[0], "sessions": vals[1], "views": vals[2]}
    return out


def counter_views():
    """Page views from the site's own counter (anon-readable view reach_daily), for when GA4 isn't connected."""
    rows = auto.supabase("reach_daily?select=day,views&order=day.desc&limit=31", service=False)
    today = auto.eastern_now().date()
    week = sum(r["views"] for r in rows if (today - date.fromisoformat(r["day"])).days in range(1, 8))
    month = sum(r["views"] for r in rows if (today - date.fromisoformat(r["day"])).days in range(1, 31))
    return {"week": week, "month": month}


def fb_followers():
    page = os.environ.get("FB_PAGE_ID", "").strip() or auto.config().get("facebook_page_id", "")
    got = auto.fb_graph(page, fields="followers_count,fan_count")
    return int(got.get("followers_count") or got.get("fan_count") or 0)


def beehiiv_subs():
    key = os.environ.get("BEEHIIV_API_KEY", "").strip()
    if not key:
        return None
    got = auto.http("GET", f"https://api.beehiiv.com/v2/publications/{BEEHIIV_PUB}?expand[]=stats", {"Authorization": f"Bearer {key}"})
    return int(got["data"]["stats"].get("active_subscriptions") or 0)


def sponsors_now(cfg):
    today = auto.eastern_now().date().isoformat()
    return len({a.get("name") for a in cfg.get("ads") or [] if a.get("link") and (not a.get("until") or a["until"] >= today)})


def submissions_week():
    since = (auto.eastern_now() - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S")
    rows = auto.supabase(f"submissions?select=section,status&created_at=gte.{since}&limit=2000")
    return Counter(r["section"] for r in rows), sum(1 for r in rows if r["status"] == "approved")


def safe(fn, *a):
    try:
        return fn(*a)
    except Exception as x:
        print(f"  ! {fn.__name__}: {x}")
        return None


def collect(cfg):
    ga = safe(ga4_users)
    snap = {"date": auto.eastern_now().date().isoformat(), "fb": safe(fb_followers), "email": safe(beehiiv_subs),
            "sponsors": sponsors_now(cfg)}
    if ga:
        snap.update(visitors=ga.get("month", {}).get("users"), visitors_week=ga.get("week", {}).get("users"),
                    sessions_week=ga.get("week", {}).get("sessions"), views_week=ga.get("week", {}).get("views"), visitors_source="GA4")
    else:
        cv = safe(counter_views)
        if cv:
            snap.update(views_week=cv["week"], views_month=cv["month"], visitors_source="site counter (page views, not people)")
    sub = safe(submissions_week)
    if sub:
        snap["submissions"], snap["approved"] = dict(sub[0]), sub[1]
    return snap


def fmt(n):
    return "not connected" if n is None else f"{n:,}"


def change(now, before):
    if now is None or before is None:
        return ""
    d = now - before
    return f"{'+' if d >= 0 else ''}{d:,}"


def build_email(cfg, snap, prev, target):
    rows = []
    for k in ("fb", "visitors", "email", "sponsors"):
        now, goal = snap.get(k), (target or {}).get(k)
        pct = f"{100 * now / goal:.0f}% of target" if now is not None and goal else ""
        flag = "" if now is None or not goal else ("✅" if now >= goal else ("🟡" if now >= goal * 0.75 else "🔴"))
        rows.append((LABELS[k], fmt(now), change(now, (prev or {}).get(k)), fmt(goal) if goal else "–", f"{flag} {pct}".strip()))
    extra = []
    if snap.get("visitors_week") is not None:
        extra.append(("Visitors this week (GA4)", fmt(snap["visitors_week"])))
        extra.append(("Sessions / page views this week", f"{fmt(snap.get('sessions_week'))} / {fmt(snap.get('views_week'))}"))
    elif snap.get("views_week") is not None:
        extra.append(("Page views this week (site counter)", fmt(snap["views_week"])))
        extra.append(("Page views, last 30 days (site counter)", fmt(snap.get("views_month"))))
    if snap.get("submissions") is not None:
        sent = ", ".join(f"{v} {k}" for k, v in sorted(snap["submissions"].items(), key=lambda kv: -kv[1])) or "none"
        extra.append(("Sent in by neighbors this week", f"{sum(snap['submissions'].values())} ({sent})"))
        extra.append(("Approved this week", fmt(snap.get("approved"))))
    month = snap["date"][:7]
    html = (f"<p>Here's where Sunny Mansfield stands against the {escape(month)} targets from the 2027 growth plan.</p>"
            + auto.table(rows, ("", "Now", "Week", "Month target", "Pace"))
            + ("<h2 style='font:700 18px Georgia,serif;margin:22px 0 8px'>This week</h2>" + auto.table(extra) if extra else "")
            + "<p style='font-size:13px;color:#7a6a5c'>✅ at or above target · 🟡 within 25% · 🔴 more than 25% behind. "
              "Targets are where each number should be by the end of the month. "
            + (f"Visitors come from {escape(snap.get('visitors_source', ''))}." if snap.get("visitors_source") else "")
            + "</p>")
    return f"Sunny Mansfield scoreboard, week of {snap['date']}", auto.email_shell("Weekly scoreboard", html, cfg)


def main(save=True):
    cfg = auto.config()
    targets = json.loads(TARGETS.read_text())["months"]
    history = json.loads(HISTORY.read_text()) if HISTORY.exists() else {"weeks": []}
    snap = collect(cfg)
    prev = history["weeks"][-1] if history["weeks"] else None
    subject, html = build_email(cfg, snap, prev, targets.get(snap["date"][:7]))
    print(json.dumps(snap, indent=1))
    auto.send_email(auto.owner_email(cfg), subject, html)
    if save:
        history["weeks"] = [w for w in history["weeks"] if w.get("date") != snap["date"]] + [snap]
        HISTORY.write_text(json.dumps(history, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main("--no-save" not in sys.argv))
