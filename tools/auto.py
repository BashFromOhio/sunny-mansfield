"""Shared helpers for the growth-plan automations (GitHub Actions only, no Zapier).

Every automation that emails or posts outside the repo is a DRY RUN until its repository variable is "on":

  variable  EMAIL_SENDING   "on" to really send emails (featured notices, scoreboard, sponsor reports, reminders)
  variable  FB_POSTING      "on" to really post to Facebook (already used by fb_post.py)
  variable  IG_POSTING      "on" to really post to Instagram
  variable  BEEHIIV_DRAFTS  "on" to really create the weekly beehiiv draft

In a dry run each job prints exactly what it would have sent. A job that breaks fails its run, and GitHub emails
the repo owner about failed runs (Settings > Notifications > Actions), so a broken automation never goes unnoticed.

Secrets they read (GitHub > repo Settings > Secrets and variables > Actions), each only where it's needed:
  RESEND_API_KEY        the same Resend key the Supabase functions use (emails come from hello@sunnymansfield.com)
  SUPABASE_SERVICE_KEY  Supabase > Project Settings > API > service_role key (to read submitters' emails; never published)
  OWNER_EMAIL           where reports and alerts go (a variable or a secret; falls back to config.json submit_email)
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent.parent
EASTERN = ZoneInfo("America/New_York")
UA = "Mozilla/5.0 (sunnymansfield.com automations)"
SENDER = "Sunny Mansfield <hello@sunnymansfield.com>"


def config():
    return json.loads((HERE / "config.json").read_text())


def eastern_now():
    return datetime.now(timezone.utc).astimezone(EASTERN)


def is_on(var):
    """True only when the repository variable `var` is exactly "on" (any case)."""
    return os.environ.get(var, "").strip().lower() == "on"


def owner_email(cfg=None):
    return (os.environ.get("OWNER_EMAIL") or "").strip() or (cfg or config()).get("submit_email", "")


def http(method, url, headers=None, body=None, timeout=60):
    """JSON in, JSON out. Raises RuntimeError with the service's own message on an HTTP error."""
    data = None
    h = {"User-Agent": UA, **(headers or {})}
    if body is not None:
        data = json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as x:
        text = x.read().decode(errors="replace")
        raise RuntimeError(f"{x.code} from {urllib.parse.urlsplit(url).netloc}: {text[:300]}") from None


# ---------------------------------------------------------------------------------------------------- Supabase

def supabase(path, method="GET", body=None, service=True, prefer=None, cfg=None):
    """Call Supabase's REST API. With service=True it uses SUPABASE_SERVICE_KEY (and fails clearly if it's missing)."""
    cfg = cfg or config()
    key = os.environ.get("SUPABASE_SERVICE_KEY", "").strip() if service else cfg["supabase_anon_key"]
    if not key:
        raise RuntimeError("SUPABASE_SERVICE_KEY isn't set")
    # No browser-looking User-Agent: Supabase refuses secret (sb_secret_) keys from anything that looks like a browser
    # ("Forbidden use of secret API key in browser"), which silently paused automation_log and everything that uses it.
    h = {"apikey": key, "Authorization": f"Bearer {key}", "User-Agent": "sunny-mansfield-automations/1.0"}
    if prefer:
        h["Prefer"] = prefer
    return http(method, cfg["supabase_url"].rstrip("/") + "/rest/v1/" + path.lstrip("/"), h, body)


def story_id(row):
    """The site's page id for an approved submission (same formula as build.py): /s/<id>.html, /e/<id>.html ..."""
    import hashlib
    return hashlib.sha1(("community" + row.get("id", "") + str(row.get("created_at", "")) + row["title"]).encode()).hexdigest()[:10]


def first_photo(row):
    photos = [p for p in (row.get("photo_url") or "").split() if p.startswith("https://")]
    return photos[0] if photos else ""


class Log:
    """Remembers what was already sent (Supabase table automation_log, see supabase/automations.sql),
    so a repeated or late run never emails anyone twice. If the table can't be read, live sending stops."""

    def __init__(self):
        self.ok, self.seen, self.error = False, set(), ""

    def load(self, kind):
        try:
            rows = supabase(f"automation_log?select=key&kind=eq.{urllib.parse.quote(kind)}&limit=10000")
            self.seen = {r["key"] for r in rows}
            self.ok = True
        except Exception as x:
            self.error = str(x)
        return self

    def has(self, key):
        return key in self.seen

    def add(self, key, kind):
        supabase("automation_log", "POST", {"key": key, "kind": kind}, prefer="resolution=ignore-duplicates")
        self.seen.add(key)


# ---------------------------------------------------------------------------------------------------- email

def send_email(to, subject, html, text="", live=None, reply_to=None):
    """Send through Resend. A dry run (EMAIL_SENDING not "on") prints the email instead. Returns True if sent."""
    live = is_on("EMAIL_SENDING") if live is None else live
    to = [t for t in ([to] if isinstance(to, str) else to) if t]
    if not to:
        print(f"  (no address) skipped: {subject}")
        return False
    if not live:
        print(f"  DRY RUN email to {', '.join(mask(t) for t in to)}: {subject}")
        if os.environ.get("AUTO_DEBUG"):
            print(text or strip_tags(html))
        return False
    key = os.environ.get("RESEND_API_KEY", "").strip()
    if not key:
        raise RuntimeError("RESEND_API_KEY isn't set, so no email can be sent")
    body = {"from": SENDER, "to": to, "subject": subject, "html": html}
    if text:
        body["text"] = text
    if reply_to:
        body["reply_to"] = reply_to
    http("POST", "https://api.resend.com/emails", {"Authorization": f"Bearer {key}"}, body)
    print(f"  sent email to {', '.join(mask(t) for t in to)}: {subject}")
    return True


def mask(addr):
    """jane.doe@example.com -> ja***@example.com, so run logs on this public repo never show anyone's address."""
    name, _, host = addr.partition("@")
    return (name[:2] + "***@" + host) if host else "***"


def strip_tags(html):
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"<[^>]+>", "", re.sub(r"<(br|/p|/tr|/h\d|/li)[^>]*>", "\n", html)))


def email_shell(title, body_html, cfg=None):
    """A simple branded email: cream page, orange bar, the body, the mailing address."""
    cfg = cfg or config()
    addr = escape(", ".join(cfg.get("mailing_address") or []))
    return f"""<!doctype html><html><body style="margin:0;background:#fbf6ec;font-family:Arial,Helvetica,sans-serif;color:#2e1a10">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;background:#fff;border-radius:10px;overflow:hidden">
<tr><td style="background:#e8732a;color:#fff;padding:18px 24px;font:700 20px Georgia,serif">☀️ Sunny Mansfield</td></tr>
<tr><td style="padding:24px;font-size:16px;line-height:1.55"><h1 style="font:700 24px/1.25 Georgia,serif;margin:0 0 14px">{escape(title)}</h1>
{body_html}</td></tr>
<tr><td style="padding:16px 24px;font-size:12px;color:#7a6a5c;border-top:1px solid #eee">{escape(cfg.get('site_name', 'Sunny Mansfield'))} · {addr}</td></tr>
</table></td></tr></table></body></html>"""


def table(rows, head=None):
    """A plain HTML table for reports."""
    td = 'style="padding:6px 8px;border-bottom:1px solid #eee;vertical-align:top"'
    out = ['<table role="presentation" cellpadding="0" cellspacing="0" style="border-collapse:collapse;width:100%;font-size:14px">']
    if head:
        out.append("<tr>" + "".join(f'<th align="left" {td}>{escape(str(h))}</th>' for h in head) + "</tr>")
    for r in rows:
        out.append("<tr>" + "".join(f"<td {td}>{c if str(c).startswith('<') else escape(str(c))}</td>" for c in r) + "</tr>")
    return "".join(out) + "</table>"


# ---------------------------------------------------------------------------------------------------- Facebook

def fb_graph(path, **params):
    """GET from the Graph API with the Page token (secrets FB_PAGE_ID / FB_PAGE_TOKEN, as fb_post.py uses)."""
    token = os.environ.get("FB_PAGE_TOKEN", "").strip()
    if not token:
        raise RuntimeError("FB_PAGE_TOKEN isn't set")
    params["access_token"] = token
    return http("GET", "https://graph.facebook.com/" + path.lstrip("/") + "?" + urllib.parse.urlencode(params))


# ---------------------------------------------------------------------------------------------------- Google

def google_token(scope):
    """An access token from the service account in GOOGLE_SERVICE_ACCOUNT_JSON (needs `pip install google-auth`).
    Returns "" when it isn't set up yet, so reports can say so instead of failing."""
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        return ""
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request
    creds = service_account.Credentials.from_service_account_info(json.loads(raw), scopes=[scope])
    creds.refresh(Request())
    return creds.token
