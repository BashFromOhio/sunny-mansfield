"""The Sunday automation report (new automation 5, Dec 2026). Sunday about 7 p.m. Eastern, in growth-weekly.yml.

One email that says what every automation did this week, so nothing quietly sits in test mode or stops working:
  - each GitHub workflow: how many times it ran, how many runs failed, and the one-line result of its last run
    (the notice/warning lines the jobs write, like "Facebook posting (live): 3 due, 1 already on the Page")
  - the on/off switches (EMAIL_SENDING, FB_POSTING, IG_POSTING, BEEHIIV_DRAFTS) and which secrets are still missing
  - whether supabase/automations.sql has been run (emails stay paused until it is)
  - Facebook posts per day this week (social.json)
  - whether Jev's share scores pick winners: the last 4 weeks of story pages, Jev's score against real reads
    (Supabase page_views), so the peak-hour cutoff (insights.PEAK_SHARE) can be tuned with real numbers
It also goes on the run's summary page on the Actions tab, so it's readable even before EMAIL_SENDING is on.

Settings: GITHUB_TOKEN (given to every workflow; needs `actions: read`), RESEND_API_KEY, OWNER_EMAIL, EMAIL_SENDING.
Usage: python3 tools/robot_report.py
"""
import json
import os
import sys
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import insights  # noqa: E402

REPO = os.environ.get("GITHUB_REPOSITORY", "BashFromOhio/sunny-mansfield")
SWITCHES = [("FB_POSTING", "Facebook posts"), ("EMAIL_SENDING", "All emails"), ("IG_POSTING", "Instagram posts"),
            ("BEEHIIV_DRAFTS", "beehiiv drafts (paid plan only)")]
# Secrets the automations need, and what's waiting on each. The workflow passes "true"/"false" for each, never the value.
SECRETS = [("RESEND_API_KEY", "every email"), ("SUPABASE_SERVICE_KEY", "featured, welcome and sponsor emails"),
           ("SPONSOR_CONTACTS", "sponsor reminders and reports"), ("GOOGLE_SERVICE_ACCOUNT_JSON", "visitor numbers, search tips"),
           ("FB_PAGE_TOKEN", "Facebook"), ("BEEHIIV_API_KEY", "newsletter count, welcome emails")]


def gh(path):
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    h = {"Accept": "application/vnd.github+json", **({"Authorization": f"Bearer {token}"} if token else {})}
    return auto.http("GET", f"https://api.github.com/repos/{REPO}/{path.lstrip('/')}", h)


def workflow_rows(since):
    """[(name, runs, failed, last result, last notes)] for every workflow, from the GitHub API."""
    rows = []
    for w in gh("actions/workflows?per_page=100").get("workflows", []):
        if w.get("state") != "active":
            continue
        q = f"actions/workflows/{w['id']}/runs?per_page=1&created=%3E%3D{since.isoformat()}"
        runs = gh(q)
        failed = gh(q + "&status=failure").get("total_count", 0)
        last = (runs.get("workflow_runs") or [None])[0]
        notes = run_notes(last["id"]) if last else []
        result = "didn't run" if not last else (last.get("conclusion") or last.get("status") or "?")
        rows.append((w["name"], runs.get("total_count", 0), failed, result, notes))
    return sorted(rows, key=lambda r: (-r[2], r[0].lower()))


def run_notes(run_id):
    """The notice and warning lines a run's jobs wrote (::notice::, ::warning::, ::error::)."""
    out = []
    try:
        for job in gh(f"actions/runs/{run_id}/jobs?per_page=20").get("jobs", []):
            check = (job.get("check_run_url") or "").rstrip("/").split("/")[-1]
            if not check:
                continue
            for a in gh(f"check-runs/{check}/annotations?per_page=30"):
                msg = (a.get("message") or "").strip()
                if msg and not msg.startswith("Node.js") and "deprecated" not in msg.lower():
                    out.append(("⚠️ " if a.get("annotation_level") in ("warning", "failure") else "") + msg.splitlines()[0][:200])
    except Exception as x:
        out.append(f"(couldn't read this run's notes: {str(x)[:80]})")
    return out[:6]


def setup_rows():
    rows = []
    for var, what in SWITCHES:
        rows.append((what, "on" if auto.is_on(var) else f"test mode (set {var} to on)"))
    missing = [f"{name} ({what})" for name, what in SECRETS if os.environ.get(f"HAS_{name}", "").lower() != "true"]
    try:
        auto.supabase("automation_log?select=key&limit=1")
        log = "ready"
    except Exception as x:
        if "isn't set" in str(x):
            log = "can't check until SUPABASE_SERVICE_KEY is set"
        else:
            log = "not set up: run supabase/automations.sql" if "automation_log" in str(x) or "404" in str(x) else f"can't check ({str(x)[:60]})"
    rows.append(("Email memory (automation_log)", log))
    return rows, missing


def facebook_week(today):
    days = (json.loads((auto.HERE / "social.json").read_text()).get("facebook") or {}).get("days") or {}
    week = [(today - timedelta(days=i)).isoformat() for i in range(7, 0, -1)]
    return [(d, days.get(d, 0)) for d in week]


def jev_check(cfg, today, weeks=4):
    """Jev's share score vs real reads for story pages from the last few weeks: a dict from insights.agreement plus a
    one-line verdict, or None when the scores or the page counter can't be read."""
    try:
        url = cfg.get("site_url", "https://sunnymansfield.com").rstrip("/") + "/share-scores.json"
        scores = auto.http("GET", url)
    except Exception:
        return None
    since = (today - timedelta(weeks=weeks)).isoformat()
    try:
        rows = auto.supabase(f"page_views?select=path,views&day=gte.{since}&path=like.%2Fs%2F*&limit=20000")
    except Exception:
        return None
    reads = {}
    for r in rows:
        reads[r["path"]] = reads.get(r["path"], 0) + int(r["views"])
    pairs = [(v["share"], reads.get(path, 0)) for path, v in scores.items() if (v.get("date") or "") >= since]
    got = insights.agreement(pairs)
    if got["n"] < 8:
        got["verdict"] = f"Only {got['n']} scored stories with reads so far; the check needs at least 8."
    else:
        lift = got["top"] / got["rest"] if got["rest"] else 0
        good = got["rho"] >= 0.2 and lift >= 1.2
        got["verdict"] = (f"Jev's top quarter averaged {got['top']:,} reads vs {got['rest']:,} for the rest "
                          f"(rank match {got['rho']:+.2f}, {got['n']} stories). "
                          + ("Jev is picking winners; peak-hour posting is worth keeping." if good else
                             "Jev's scores aren't lining up with reads yet; worth a look before trusting peak-hour posting."))
    return got


def main():
    cfg = auto.config()
    today = auto.eastern_now().date()
    since = today - timedelta(days=7)
    try:
        flows = workflow_rows(since)
        flow_error = ""
    except Exception as x:
        flows, flow_error = [], str(x)[:200]
    setup, missing = setup_rows()
    fb = facebook_week(today)
    jev_got = jev_check(cfg, today)

    md = [f"# Sunday automation report, week of {since:%b %-d}", ""]
    md += ["## Workflows", "", "| Workflow | Runs | Failed | Last run | Notes |", "|---|---|---|---|---|"]
    md += [f"| {n} | {r} | {f} | {last} | {'<br>'.join(notes)} |" for n, r, f, last, notes in flows]
    if flow_error:
        md.append(f"Couldn't read the workflow runs: {flow_error}")
    md += ["", "## Switches and setup", ""] + [f"- **{a}:** {b}" for a, b in setup]
    md += [f"- **Missing secret:** {m}" for m in missing]
    md += ["", "## Facebook posts per day", "", " · ".join(f"{d[5:]}: {n}" for d, n in fb)]
    md += ["", "## Is Jev picking winners?", "", jev_got["verdict"] if jev_got else "Couldn't read the share scores or page counter."]
    text = "\n".join(md)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(text + "\n")

    failing = [r for r in flows if r[2]]
    body = []
    if failing:
        body.append(f"<p><b>{len(failing)} workflow(s) failed at least once this week.</b> The Actions tab has the details.</p>")
    else:
        body.append("<p>Every workflow ran without a failure this week.</p>")
    body.append("<h3 style=\"font:700 18px Georgia,serif;margin:18px 0 6px\">Workflows</h3>")
    body.append(auto.table([(n, r, f or "", last, "<div>" + "<br>".join(escape(x) for x in notes) + "</div>" if notes else "")
                            for n, r, f, last, notes in flows], ["Workflow", "Runs", "Failed", "Last run", "Notes"]))
    if flow_error:
        body.append(f"<p>Couldn't read the workflow runs: {escape(flow_error)}</p>")
    body.append("<h3 style=\"font:700 18px Georgia,serif;margin:18px 0 6px\">Switches and setup</h3>")
    body.append(auto.table(setup + [("Missing secret", m) for m in missing]))
    body.append("<h3 style=\"font:700 18px Georgia,serif;margin:18px 0 6px\">Facebook posts per day</h3>")
    body.append(auto.table([[d[5:] for d, _ in fb], [n for _, n in fb]]))
    body.append("<h3 style=\"font:700 18px Georgia,serif;margin:18px 0 6px\">Is Jev picking winners?</h3>")
    jev_line = jev_got["verdict"] if jev_got else "Couldn't read the share scores or page counter."
    body.append(f"<p>{escape(jev_line)}</p>")
    html = auto.email_shell(f"Automation report, week of {since:%B %-d}", "".join(body), cfg)
    subject = f"Sunny Mansfield automations: {'⚠️ ' + str(len(failing)) + ' failing' if failing else 'all good'} (week of {since:%b %-d})"
    auto.send_email(auto.owner_email(cfg), subject, html, text=text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
