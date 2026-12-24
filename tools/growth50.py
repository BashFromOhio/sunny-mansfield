"""The Facebook growth automations (Meta One growth plan, Dec 24 2026): 49 jobs that help turn the Page's viewers into
followers. Bash asked for all 50 except #4 (a weekly "Someone You Should Know" post); the plan doc lists what each does.

EVERYTHING IS OFF until it's switched on. Repository variables (Settings > Secrets and variables > Actions > Variables):

  GROWTH_JOBS   which jobs really act: "all", or numbers like "1,3,5-9". Anything not listed is a dry run that only
                prints what it would have posted or emailed, in the Actions log.
  GROWTH_STOP   "on" stops every job at once (#49), whatever GROWTH_JOBS says.

Jobs that post to Facebook also need FB_POSTING "on", the switch the site's own Facebook posts already use, so turning
Facebook posting off still turns all of it off. Emails go to OWNER_EMAIL.

The safety checks (#15, #44, #45, #46, #47) don't post anything: they only hold posts back, so they always run on
every post these jobs make, and on fb_post.py's posts once their number is in GROWTH_JOBS.

Some jobs need more from the Page token than it has today; they say so in the log instead of failing:
  comments (pages_read_user_content): 5 (collecting), 16, 17, 22   ·   comment as the Page (pages_manage_engagement): 6
  insights (read_insights): 33, 34, 42, 48 and the views columns of 35-37   ·   Messenger: 19, 20 (supabase/functions/messenger)
  41 needs Meta's "Page Public Metadata Access" review.   Site jobs 21, 26, 27, 28 are in tools/growth_site.py.

Every job runs inside the site build (update.yml, about every 15 minutes), checks its own time window, and remembers
what it did in the Supabase table automation_log (kind "growth50"), so nothing happens twice.

Usage: python3 tools/growth50.py site [--only 9,11] [--now]
  --only  run just these jobs (still dry run unless switched on)   --now  ignore the time windows (testing)
"""
import base64
import hashlib
import json
import os
import random
import re
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import auto  # noqa: E402

KIND = "growth50"
FOLLOW_LINE = "If you love good news from Mansfield, follow Sunny Mansfield ☀️"
DATA = auto.HERE / "growth"
GRAPH = "https://graph.facebook.com/v25.0"

NAMES = {
    1: "Daily reel auto-post", 2: "Prime-time queue", 3: "Follow line on every photo", 5: "Nominations from comments",
    6: "\"Who's next?\" comment", 7: "Event albums", 8: "Sports fast-track", 9: "Question posts", 10: "Good news you may have missed",
    11: "Weekend roundup", 12: "New shop welcome", 13: "Nightly story reshare", 14: "Seasonal calendar", 15: "Originality guard",
    16: "Comment surge alert", 17: "Question finder", 18: "Invite reminder", 19: "Messenger story tips", 20: "Messenger quick answers",
    21: "Share page for featured people", 22: "Giveaway picker", 23: "Today's events", 24: "Best photos of the week album",
    25: "Follower milestone posts", 26: "Follow bar", 27: "Tracked share buttons", 28: "Follow strip on share images",
    29: "Group share list", 30: "Roundup to Facebook", 31: "Reel collaborator invites", 32: "Weekly welcome post",
    33: "Daily Page stats", 34: "Follows per post", 35: "Series leaderboard", 36: "Best-time finder", 37: "Weak series alert",
    38: "10k pace", 39: "Meta One report", 40: "Reel link clicks", 41: "Local Page watch", 42: "Non-follower share alert",
    43: "Token check", 44: "Repeat photo guard", 45: "Photo credit check", 46: "Caption check", 47: "Daily post limit",
    48: "Unfollow alert", 49: "On/off switches", 50: "Meta One renewal reminder",
}
GUARDS = (15, 44, 45, 46, 47)


# ------------------------------------------------------------------------------------------------ switches (#49)

def parse_jobs(text):
    """ "all" -> every job; "1,3,5-9" -> {1,3,5,6,7,8,9}. Unknown bits are ignored."""
    text = (text or "").strip().lower()
    if text == "all":
        return set(NAMES)
    out = set()
    for part in re.split(r"[,\s]+", text):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2) or m.group(1))
            out |= {n for n in range(a, b + 1) if n in NAMES}
    return out


def enabled(n):
    """True when job n is switched on and nothing has stopped everything. Used by fb_post.py and daily_stats.py too."""
    return not auto.is_on("GROWTH_STOP") and n in parse_jobs(os.environ.get("GROWTH_JOBS"))


# ------------------------------------------------------------------------------------------------ safety checks

BAIT = re.compile(r"\b(share if you|like if you|tag (a|3|three|two|your) friends?|tag someone who|comment yes|type amen|"
                  r"react with|vote with (a )?reaction|like for|share this (post )?(now|to win)|share to win|smash (that|the) like)\b", re.I)
REPEATED_WORD = re.compile(r"\b(\w{2,})\s+\1\b", re.I)
OK_REPEATS = {"had", "that", "bye", "so", "very", "no", "go", "ho", "ha", "rah", "knock", "boo", "yum", "chop"}


def caption_problems(text):
    """#46: bait phrases Facebook demotes, and the commonest slips (a doubled word, a leftover placeholder)."""
    out = []
    if BAIT.search(text or ""):
        out.append(f"engagement bait (\"{BAIT.search(text).group(0)}\")")
    for m in REPEATED_WORD.finditer(text or ""):
        if m.group(1).lower() not in OK_REPEATS:
            out.append(f"doubled word \"{m.group(0)}\"")
            break
    if re.search(r"\{[a-z_]+\}|\bTODO\b|\bTKTK\b|lorem ipsum", text or "", re.I):
        out.append("a leftover placeholder")
    if not (text or "").strip():
        out.append("an empty caption")
    return out


def own_words(text):
    """Words in a caption that are ours: links, hashtags and the follow line don't count."""
    t = re.sub(r"https?://\S+|#\w+", " ", (text or "").replace(FOLLOW_LINE, " "))
    return len(re.findall(r"[A-Za-z']{2,}", t))


def is_ours(url, site):
    host = urllib.parse.urlsplit(url or "").netloc.lower()
    return not host or host.endswith("sunnymansfield.com") or host == urllib.parse.urlsplit(site).netloc.lower()


def originality_problem(image, text, site):
    """#15: someone else's photo needs a real write-up of our own (Meta deprioritizes re-uploads of others' content)."""
    if image and not is_ours(image, site) and own_words(text) < 40:
        return f"someone else's photo with only {own_words(text)} words of our own (needs 40)"
    return ""


def photo_key(url):
    """#44: the same photo under any query string or size suffix."""
    path = urllib.parse.urlsplit(url or "").path.lower()
    path = re.sub(r"[-_](\d{2,4}x\d{2,4}|small|medium|large|thumb)(?=\.\w+$)", "", path)
    return hashlib.sha1(path.encode()).hexdigest()[:16]


# ------------------------------------------------------------------------------------------------ the run

class Run:
    def __init__(self, site, now=None, force=False, only=None):
        self.site = Path(site)
        self.cfg = auto.config()
        self.base = self.cfg.get("site_url", "https://sunnymansfield.com").rstrip("/")
        self.now = (now or auto.eastern_now()).astimezone(auto.EASTERN)
        self.force = force
        self.only = only
        self.page = os.environ.get("FB_PAGE_ID", "").strip() or str(self.cfg.get("facebook_page_id", ""))
        self.token = os.environ.get("FB_PAGE_TOKEN", "").strip()
        self.fb_live = auto.is_on("FB_POSTING")
        self.log = auto.Log().load(KIND)
        self.lines = []
        self.gcfg = self.cfg.get("growth") or {}

    # -- helpers
    def say(self, n, msg):
        line = f"  #{n} {NAMES.get(n, '')}: {msg}"
        print(line)
        self.lines.append(line)

    def on(self, n):
        return enabled(n)

    def window(self, weekdays=None, start=(0, 0), end=(23, 59)):
        """True when now is on one of these weekdays (Monday = 0) between start and end, Eastern. --now skips it."""
        if self.force:
            return True
        if weekdays is not None and self.now.weekday() not in weekdays:
            return False
        return start <= (self.now.hour, self.now.minute) <= end

    def done(self, key):
        return self.log.has(key)

    def mark(self, n, key):
        """Remember a live action. Dry runs remember nothing, so switching a job on later still does its first run."""
        if self.on(n) and self.log.ok:
            self.log.add(key[:300], KIND)

    def can_act(self, n):
        """A live job needs the log (so it never repeats itself)."""
        if self.on(n) and not self.log.ok:
            self.say(n, f"can't read automation_log ({self.log.error[:80]}), so waiting")
            return False
        return True

    def stories(self):
        if not hasattr(self, "_stories"):
            try:
                self._stories = json.loads((self.site / "search.json").read_text())
            except (OSError, ValueError):
                self._stories = []
            for s in self._stories:
                if s.get("i") and not s["i"].startswith("http"):
                    s["i"] = self.base + "/" + s["i"].lstrip("/")
        return self._stories

    def graph(self, method, path, **params):
        from fb_post import graph
        if not (self.page and self.token):
            raise RuntimeError("FB_PAGE_ID / FB_PAGE_TOKEN aren't set")
        return graph(method, path, self.token, **params)

    def email(self, n, subject, html):
        return auto.send_email(auto.owner_email(self.cfg), subject, auto.email_shell(subject, html, self.cfg), live=self.on(n))

    # -- posting, through the safety checks
    def posts_today(self):
        day = self.now.strftime("%Y-%m-%d")
        return sorted(k.split("|")[2] for k in self.log.seen if k.startswith(f"post|{day}|"))

    def check(self, image, text, credit=True):
        """Every safety problem with a post, as plain words. Empty means it can go."""
        problems = caption_problems(text)
        o = originality_problem(image, text, self.base)
        if o:
            problems.append(o)
        if image:
            recent = [k for k in self.log.seen if k.startswith(f"img|{photo_key(image)}|")]
            for k in recent:
                try:
                    if (self.now.date() - date.fromisoformat(k.split("|")[2])).days < 30:
                        problems.append("this photo went out in the last 30 days")
                        break
                except ValueError:
                    pass
        if image and not credit:
            problems.append("no photo credit or source")
        times = self.posts_today()
        limit = int(self.gcfg.get("max_posts_a_day", 6))
        if len(times) >= limit:
            problems.append(f"already {len(times)} growth posts today (limit {limit})")
        elif times and not self.force:
            h, m = map(int, times[-1].split(":"))
            last = self.now.replace(hour=h, minute=m, second=0, microsecond=0)
            if self.now - last < timedelta(minutes=60):
                problems.append("another growth post went out less than an hour ago")
        return problems

    def with_follow_line(self, text):
        if self.on(3) and FOLLOW_LINE not in text:
            tags = re.search(r"\n\n(#\w+(?:\s+#\w+)*)\s*$", text)
            return (text[:tags.start()] + f"\n\n{FOLLOW_LINE}" + text[tags.start():]) if tags else f"{text}\n\n{FOLLOW_LINE}"
        return text

    def publish(self, n, key, text, image=None, link=None, album=None, credit=True):
        """Post to the Page (photo, link, text or album) if job n and FB_POSTING are on and every check passes.
        Returns the new post's id, "" for a dry run or a hold."""
        if self.done(key):
            return ""
        if image or album:
            text = self.with_follow_line(text)
        problems = self.check(image or (album or [None])[0], text, credit)
        if problems:
            self.say(n, "held back: " + "; ".join(problems))
            return ""
        if not (self.on(n) and self.fb_live):
            why = "job off" if not self.on(n) else "FB_POSTING off"
            self.say(n, f"would post ({why}): {text.splitlines()[0][:90]}")
            return ""
        if not self.can_act(n):
            return ""
        if album:
            ids = []
            for url in album[:10]:
                got = self.graph("POST", f"{self.page}/photos", url=url, published="false")
                ids.append(got["id"])
            media = {f"attached_media[{i}]": json.dumps({"media_fbid": x}) for i, x in enumerate(ids)}
            got = self.graph("POST", f"{self.page}/feed", message=text, **media)
        elif image:
            from fb_post import post_photo
            got = post_photo(self.page, self.token, image, text)
        elif link:
            got = self.graph("POST", f"{self.page}/feed", message=text, link=link)
        else:
            got = self.graph("POST", f"{self.page}/feed", message=text)
        pid = got.get("post_id") or got.get("id") or ""
        self.mark(n, key)
        self.mark(n, f"post|{self.now:%Y-%m-%d}|{self.now:%H:%M}|{n}|{pid}")
        for img in ([image] if image else []) + list(album or []):
            self.mark(n, f"img|{photo_key(img)}|{self.now.date().isoformat()}")
        self.say(n, f"posted {pid}")
        return pid

    # -- reading the Page
    def recent_posts(self, days=3, fields="id,message,created_time,permalink_url,full_picture,reactions.summary(total_count),shares"):
        if not hasattr(self, "_posts"):
            self._posts = {}
        if days not in self._posts:
            since = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
            self._posts[days] = self.graph("GET", f"{self.page}/posts", fields=fields, since=since, limit=100).get("data", [])
        return self._posts[days]

    def comments(self, post_id, limit=200):
        """Top-level comments on a post. Needs pages_read_user_content (raises with Facebook's message otherwise)."""
        return self.graph("GET", f"{post_id}/comments", fields="id,message,from,created_time,permalink_url,comments.limit(20){from}",
                          filter="toplevel", limit=limit).get("data", [])

    def followers(self):
        got = self.graph("GET", self.page, fields="followers_count,fan_count")
        return got.get("followers_count") or got.get("fan_count")

    def insights(self, metric, days=7, period="day"):
        """{date: value} for a Page insights metric. Needs read_insights."""
        until = datetime.now(timezone.utc)
        got = self.graph("GET", f"{self.page}/insights", metric=metric, period=period,
                         since=int((until - timedelta(days=days)).timestamp()), until=int(until.timestamp()))
        out = {}
        for row in got.get("data", []):
            for v in row.get("values", []):
                d = (v.get("end_time") or "")[:10]
                val = v.get("value")
                out[d] = sum(val.values()) if isinstance(val, dict) else val
        return out


def needs(perm, x):
    """A friendly line for a missing permission, or the original error."""
    s = str(x)
    if "(#10)" in s or "(#200)" in s or "permission" in s.lower() or "(#100)" in s:
        return f"needs the {perm} permission on the Page token ({s[:90]})"
    return s[:160]


# ------------------------------------------------------------------------------------------------ data files

def load_json(name, default):
    try:
        return json.loads((DATA / name).read_text())
    except (OSError, ValueError):
        return default


def save_github(path, data, message):
    """Save a JSON file to main through the GitHub API (the build's checkout isn't pushed), else locally."""
    text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if repo and token:
        def gh(method, p, body=None):
            req = urllib.request.Request(f"https://api.github.com/repos/{repo}/{p}", method=method,
                                         data=json.dumps(body).encode() if body else None,
                                         headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        sha = None
        try:
            sha = gh("GET", f"contents/{path}?ref=main")["sha"]
        except Exception:
            pass
        body = {"message": message, "branch": "main", "content": base64.b64encode(text.encode()).decode()}
        if sha:
            body["sha"] = sha
        gh("PUT", f"contents/{path}", body)
    else:
        (auto.HERE / path).write_text(text)


def daily_followers():
    """[(date, followers)] from growth/daily.json (the morning stats email saves one a day)."""
    days = load_json("daily.json", {}).get("days", [])
    return [(d["date"], d["fb"]) for d in days if d.get("fb")]


def pace(history, goal=10000):
    """(per day over the last 28 days, days to goal) from [(date, followers)]."""
    if len(history) < 2:
        return None, None
    last_d, last_n = history[-1]
    cutoff = date.fromisoformat(last_d) - timedelta(days=28)
    first = next(((d, n) for d, n in history if date.fromisoformat(d) >= cutoff), history[0])
    days = max(1, (date.fromisoformat(last_d) - date.fromisoformat(first[0])).days)
    per_day = (last_n - first[1]) / days
    left = goal - last_n
    return round(per_day, 1), (None if per_day <= 0 else int(left / per_day + 0.999))


# ================================================================================================= jobs

JOBS = []


def job(n):
    def deco(fn):
        JOBS.append((n, fn))
        return fn
    return deco


# ---------------------------------------------------------------- A. posting

@job(1)
def daily_reel(r):
    """From noon: today's reel (tools/make_reel.py --daily) as a real Facebook reel, through Meta's Reels API."""
    if not r.window(start=(12, 0), end=(22, 0)):
        return
    video, caption = r.site / "reel" / "today.mp4", r.site / "reel" / "today-caption.txt"
    key = f"reel|{r.now:%Y-%m-%d}"
    if not video.exists() or r.done(key):
        return
    text = r.with_follow_line(caption.read_text().strip() if caption.exists() else "Today's good news from Mansfield ☀️")
    problems = caption_problems(text)
    if problems:
        return r.say(1, "held back: " + "; ".join(problems))
    url = f"{r.base}/reel/today.mp4?d={r.now:%Y%m%d}"
    if not (r.on(1) and r.fb_live):
        return r.say(1, f"would post today's reel ({url})")
    if not r.can_act(1):
        return
    start = r.graph("POST", f"{r.page}/video_reels", upload_phase="start")
    vid = start["video_id"]
    req = urllib.request.Request(f"https://rupload.facebook.com/video-upload/v25.0/{vid}", method="POST", data=b"",
                                 headers={"Authorization": f"OAuth {r.token}", "file_url": url})
    with urllib.request.urlopen(req, timeout=120) as resp:
        json.load(resp)
    r.graph("POST", f"{r.page}/video_reels", upload_phase="finish", video_id=vid, video_state="PUBLISHED", description=text)
    r.mark(1, key)
    r.mark(1, f"post|{r.now:%Y-%m-%d}|{r.now:%H:%M}|1|{vid}")
    r.reel_id = vid
    r.say(1, f"posted reel {vid}")


@job(5)
def nominations(r):
    """Wednesday 7:30 PM: ask for nominations in the comments. Sunday 6 PM: email Bash every name people left, with a
    ready-to-paste poll for the site's poll page once Bash picks finalists (and checks they're happy to be named)."""
    week = f"{r.now.isocalendar()[0]}-W{r.now.isocalendar()[1]:02d}"
    ask = (r.gcfg.get("nominate_text") or
           "Who's a Mansfield neighbor who deserves a little recognition? A teacher, a coach, a volunteer, the person "
           "who keeps your street going? Tell us their name and why in the comments, and we may feature them next. ☀️")
    if r.window([2], (19, 30), (23, 0)):
        r.publish(5, f"nominate-post|{week}", ask, image=r.gcfg.get("nominate_image") or None)
    if not r.window([6], (18, 0), (23, 59)) or r.done(f"nominate-email|{week}"):
        return
    try:
        posts = [p for p in r.recent_posts(7) if (p.get("message") or "").startswith(ask[:40])]
        names = []
        for p in posts:
            for c in r.comments(p["id"]):
                if c.get("from", {}).get("id") != r.page and own_words(c.get("message")) >= 2:
                    names.append((c.get("from", {}).get("name") or "Someone", c.get("message", ""), c.get("permalink_url", "")))
    except Exception as x:
        return r.say(5, needs("pages_read_user_content", x))
    if not names:
        return r.say(5, "no nominations this week")
    rows = [(escape(w), escape(m[:300]), f'<a href="{escape(u)}">open</a>' if u else "") for w, m, u in names]
    snippet = json.dumps({"q": "Who should Sunny Mansfield feature next?", "options": ["FINALIST 1", "FINALIST 2", "FINALIST 3"],
                          "why": "Picked from your nominations on Facebook."}, indent=1)
    html = (f"<p>{len(names)} nomination(s) on Facebook this week. Pick up to 5 finalists, check each one is happy to be named, "
            f"then add this to polls.json under \"special\" with next Monday's date to put it on the poll page:</p>"
            + auto.table(rows, ["Nominated by", "What they said", ""]) + f"<pre>{escape(snippet)}</pre>")
    if r.email(5, f"{len(names)} nominations from Facebook this week", html):
        r.mark(5, f"nominate-email|{week}")


@job(6)
def whos_next_comment(r):
    """A first comment on each Someone You Should Know post: who should be next, with the nomination link."""
    try:
        posts = r.recent_posts(2)
    except Exception as x:
        return r.say(6, str(x)[:120])
    link = r.gcfg.get("nominate_link") or f"{r.base}/submit.html"
    for p in posts:
        if "someone you should know" not in (p.get("message") or "").lower() or r.done(f"sysk-comment|{p['id']}"):
            continue
        text = f"Know someone else Mansfield should know? Tell us about them here: {link} ☀️"
        if not r.on(6):
            r.say(6, f"would comment on {p['id']}")
            continue
        if not r.can_act(6):
            return
        try:
            r.graph("POST", f"{p['id']}/comments", message=text)
        except Exception as x:
            return r.say(6, needs("pages_manage_engagement", x))
        r.mark(6, f"sysk-comment|{p['id']}")
        r.say(6, f"commented on {p['id']}")


@job(9)
def question_posts(r):
    """Monday and Thursday at noon: a plain question from growth/questions.json, in order."""
    if not r.window([0, 3], (12, 0), (16, 0)):
        return
    qs = load_json("questions.json", {}).get("questions", [])
    if not qs:
        return r.say(9, "growth/questions.json has no questions")
    n = (r.now.date() - date(2026, 12, 28)).days // 7 * 2 + (1 if r.now.weekday() == 3 else 0)
    r.publish(9, f"question|{r.now:%Y-%m-%d}", qs[n % len(qs)])


@job(10)
def missed_good_news(r):
    """Saturday 10 AM: one neighbor story from a past Sunny Roundup (3+ weeks old) that's worth a second look."""
    if not r.window([5], (10, 0), (14, 0)):
        return
    items = []
    for f in sorted((auto.HERE / "roundups").glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except ValueError:
            continue
        if (r.now.date() - date.fromisoformat(d["date"])).days < 21:
            continue
        items += [i for i in d.get("items", []) if i.get("community") and i.get("image") and len(i.get("summary") or "") > 120]
    items = [i for i in items if not r.done(f"missed|{i['url']}")]
    if not items:
        return r.say(10, "no stories old enough yet (roundups from 3+ weeks ago)")
    i = random.Random(r.now.strftime("%Y%W")).choice(items)
    text = f"In case you missed it ☀️ {i['title']}\n\n{i['summary']}\n\nRead the whole story: {i['url']}"
    pid = r.publish(10, f"missed-post|{r.now:%Y-%m-%d}", text, image=i["image"])
    if pid:
        r.mark(10, f"missed|{i['url']}")


def events_between(r, start, end):
    out = []
    for s in r.stories():
        if (s.get("k") or "").startswith("Event") and s.get("n"):
            d = datetime.fromtimestamp(s["n"], timezone.utc).date()
            if start <= d <= end:
                out.append(s)
    return sorted(out, key=lambda s: s["n"])


@job(11)
def weekend_roundup(r):
    """Friday 3 PM: this weekend's events, with a link to the This Weekend page."""
    if not r.window([4], (15, 0), (18, 0)):
        return
    fri = r.now.date()
    ev = events_between(r, fri, fri + timedelta(days=2))
    if len(ev) < 2:
        return r.say(11, f"only {len(ev)} event(s) this weekend, skipped")
    lines = "\n".join(f"• {s['d'].rsplit(',', 1)[0]}: {s['t']}" for s in ev[:8])
    text = f"Your Mansfield weekend 📅\n\n{lines}\n\nTimes, places and more: {r.base}/this-weekend.html"
    r.publish(11, f"weekend|{fri}", text, link=f"{r.base}/this-weekend.html")


@job(12)
def new_shop_welcome(r):
    """A welcome post the first time a shop appears on the Shop Local page. Shops already there are never announced."""
    try:
        shops = json.loads((auto.HERE / "shops.json").read_text()).get("shops", [])
    except (OSError, ValueError):
        return
    seen = load_json("shops-seen.json", None)
    names = sorted(s["slug"] for s in shops if s.get("slug"))
    if seen is None:  # first run: today's shops are the starting list
        if not r.on(12):
            return r.say(12, f"would save {len(names)} shops as the starting list")
        save_github("growth/shops-seen.json", {"slugs": names}, "Shop Local: starting list for welcome posts")
        return r.say(12, f"saved {len(names)} shops as the starting list")
    for s in shops:
        if s.get("slug") in seen.get("slugs", []):
            continue
        img = s.get("image") or ""
        img = img if img.startswith("http") else (f"{r.base}/{img.lstrip('/')}" if img else None)
        text = (f"Welcome to Shop Local, {s['name']}! 🛍️\n\n{s.get('tagline') or s.get('about') or ''}".strip()
                + f"\n\nSee their shop: {r.base}/shop.html#{s['slug']}")
        if r.publish(12, f"shop|{s['slug']}", text, image=img) or not r.on(12):
            if r.on(12):
                seen.setdefault("slugs", []).append(s["slug"])
                save_github("growth/shops-seen.json", seen, f"Shop Local: welcomed {s['name']}")


@job(13)
def story_reshare(r):
    """9:30 PM: the day's most-reacted post goes to the Page's Facebook Story too."""
    if not r.window(start=(21, 30), end=(23, 30)) or r.done(f"story|{r.now:%Y-%m-%d}"):
        return
    try:
        today = [p for p in r.recent_posts(1) if p.get("full_picture")]
    except Exception as x:
        return r.say(13, str(x)[:120])
    if not today:
        return r.say(13, "no photo posts today")
    best = max(today, key=lambda p: p.get("reactions", {}).get("summary", {}).get("total_count", 0))
    if not r.on(13) or not r.fb_live:
        return r.say(13, f"would share {best['id']} to the Story")
    if not r.can_act(13):
        return
    photo = r.graph("POST", f"{r.page}/photos", url=best["full_picture"], published="false")
    r.graph("POST", f"{r.page}/photo_stories", photo_id=photo["id"])
    r.mark(13, f"story|{r.now:%Y-%m-%d}")
    r.say(13, f"shared {best['id']} to the Story")


@job(14)
def seasonal(r):
    """10 AM on the dates in growth/seasonal.json."""
    if not r.window(start=(10, 0), end=(15, 0)):
        return
    for e in load_json("seasonal.json", {}).get("posts", []):
        if e.get("date") == r.now.strftime("%Y-%m-%d"):
            r.publish(14, f"season|{e['date']}|{e['text'][:30]}", e["text"], image=e.get("image"), link=e.get("link"))


@job(23)
def todays_events(r):
    """8 AM: what's on today, when there are 2 or more events."""
    if not r.window(start=(8, 0), end=(11, 0)):
        return
    ev = events_between(r, r.now.date(), r.now.date())
    if len(ev) < 2:
        return r.say(23, f"{len(ev)} event(s) today, skipped")
    text = "Today in Mansfield ☀️\n\n" + "\n".join(f"• {s['t']}" for s in ev[:8]) + f"\n\nDetails: {r.base}/events.html"
    r.publish(23, f"today-events|{r.now:%Y-%m-%d}", text, image=next((s["i"] for s in ev if s.get("i")), None))


@job(24)
def best_photos_album(r):
    """Sunday 4 PM: an album of the week's best neighbor photos (albums get the most shares on Facebook)."""
    if not r.window([6], (16, 0), (19, 0)):
        return
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).timestamp()
    pics = [s for s in r.stories() if s.get("i") and s.get("n", 0) >= week_ago and s.get("s") in ("", "Sunny Mansfield")
            and is_ours(s["i"], r.base)]
    if len(pics) < 4:
        return r.say(24, f"only {len(pics)} neighbor photos this week, skipped")
    pics = pics[:8]
    text = ("This week's good news in pictures 📸\n\n" + "\n".join(f"• {s['t']}" for s in pics)
            + f"\n\nAll the stories: {r.base}/")
    r.publish(24, f"album|{r.now:%Y-%m-%d}", text, album=[s["i"] for s in pics])


@job(25)
def follower_milestones(r):
    """A thank-you post at a follower milestone, only once Bash approves that number (repo variable GROWTH_MILESTONE_OK)."""
    try:
        n = r.followers()
    except Exception as x:
        return r.say(25, str(x)[:120])
    marks = [m for m in r.gcfg.get("follower_milestones", [1000, 2500, 5000, 10000]) if n and n >= m]
    if not marks:
        return
    m = marks[-1]
    if os.environ.get("GROWTH_MILESTONE_OK", "").strip() != str(m):
        if not r.done(f"milestone-email|{m}"):
            if r.email(25, f"Sunny Mansfield passed {m:,} followers",
                       f"<p>The Page has {n:,} followers. To post a thank-you, set the repo variable GROWTH_MILESTONE_OK to {m}.</p>"):
                r.mark(25, f"milestone-email|{m}")
        return
    text = (f"{m:,} of you now follow Sunny Mansfield. Thank you, neighbors! ☀️\n\nEvery story here comes from people who "
            f"love this town. Keep sending us the good news: {r.base}/submit.html")
    r.publish(25, f"milestone|{m}", text, image=r.gcfg.get("milestone_image") or f"{r.base}/og.png")


@job(30)
def roundup_to_facebook(r):
    """Sunday evening: the week's Sunny Roundup as a link post, once it's saved."""
    if not r.window([6, 0], (18, 30), (23, 59)):
        return
    files = sorted((auto.HERE / "roundups").glob("*.json"))
    if not files:
        return
    d = json.loads(files[-1].read_text())
    if (r.now.date() - date.fromisoformat(d["date"])).days > 2:
        return
    top = "\n".join(f"• {i['title']}" for i in d.get("items", [])[:4])
    text = f"The Sunny Roundup: {d.get('total', 'all')} good things from this week in Mansfield ☀️\n\n{top}\n\nRead it all:"
    url = f"{r.base}/roundup/{d['date']}.html"
    r.publish(30, f"roundup|{d['date']}", f"{text} {url}", link=url)


@job(31)
def reel_collaborators(r):
    """After the daily reel posts: invite the Pages of businesses in it to co-post (config growth.collab_pages)."""
    vid = getattr(r, "reel_id", None)
    pages = r.gcfg.get("collab_pages") or {}
    if not vid or not pages:
        if not pages:
            r.say(31, "no Pages listed in config.json growth.collab_pages yet")
        return
    try:
        stories = json.loads((r.site / "reel" / "today-stories.json").read_text())
    except (OSError, ValueError):
        return
    text = " ".join(json.dumps(s).lower() for s in stories)
    for name, pid in list(pages.items())[:10]:
        if name.lower() in text and not r.done(f"collab|{vid}|{pid}"):
            if not r.on(31):
                r.say(31, f"would invite {name}")
                continue
            r.graph("POST", f"{vid}/collaborators", target_id=pid)
            r.mark(31, f"collab|{vid}|{pid}")
            r.say(31, f"invited {name}")


@job(32)
def weekly_welcome(r):
    """Sunday 5 PM: welcome the neighbors who followed this week (from growth/daily.json), when it's 10 or more."""
    if not r.window([6], (17, 0), (20, 0)):
        return
    h = daily_followers()
    week_ago = (date.fromisoformat(h[-1][0]) - timedelta(days=7)).isoformat() if h else ""
    before = [n for d, n in h if d <= week_ago]
    if not before:
        return
    gained = h[-1][1] - before[-1]
    if gained < 10:
        return r.say(32, f"{gained} new followers this week, skipped")
    text = (f"Welcome to the {gained} neighbors who followed Sunny Mansfield this week! ☀️\n\nHere you'll find the good news "
            f"from Mansfield and Richland County every day. Got some? Send it our way: {r.base}/submit.html")
    r.publish(32, f"welcome|{r.now:%Y-%m-%d}", text, image=r.gcfg.get("welcome_image") or f"{r.base}/og.png")


# ---------------------------------------------------------------- B. engagement

QUESTION = re.compile(r"\?|^\s*(where|when|what time|how (do|can|much)|is (it|there|this)|are (they|you|there)|can (i|we|you)|do (i|you|they))\b", re.I)


@job(16)
def comment_surge(r):
    """An email when a post from the last 2 days gets 15+ comments within an hour (replying early keeps it in feeds)."""
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    try:
        for p in r.recent_posts(2):
            got = r.graph("GET", f"{p['id']}/comments", fields="created_time", filter="stream",
                          order="reverse_chronological", limit=50).get("data", [])
            n = sum(1 for c in got if datetime.strptime(c["created_time"], "%Y-%m-%dT%H:%M:%S%z") >= since)
            key = f"surge|{p['id']}|{r.now:%Y-%m-%d}"
            if n >= 15 and not r.done(key):
                if r.email(16, f"{n} comments in the last hour on a post",
                           f"<p>{escape((p.get('message') or '')[:200])}</p>"
                           f"<p><a href='{escape(p.get('permalink_url', ''))}'>Open it and reply</a></p>"):
                    r.mark(16, key)
    except Exception as x:
        return r.say(16, needs("pages_read_user_content", x))


@job(17)
def question_finder(r):
    """Every 3 hours: comments that ask something and have no reply from the Page yet."""
    if r.now.hour % 3 or r.now.minute >= 15:
        if not r.force:
            return
    found = []
    try:
        for p in r.recent_posts(3):
            for c in r.comments(p["id"]):
                replied = any(x.get("from", {}).get("id") == r.page for x in c.get("comments", {}).get("data", []))
                if (c.get("from", {}).get("id") != r.page and not replied and QUESTION.search(c.get("message") or "")
                        and not r.done(f"q|{c['id']}")):
                    found.append(c)
    except Exception as x:
        return r.say(17, needs("pages_read_user_content", x))
    if not found:
        return
    rows = [(escape(c.get("from", {}).get("name", "")), escape(c.get("message", "")[:300]),
             f'<a href="{escape(c.get("permalink_url", ""))}">reply</a>') for c in found]
    if r.email(17, f"{len(found)} question(s) in the comments", auto.table(rows, ["Who", "Asked", ""])):
        for c in found:
            r.mark(17, f"q|{c['id']}")


@job(18)
def invite_reminder(r):
    """When a post passes 500 views (or 75 reactions without the insights permission): time to invite its reactors."""
    try:
        posts = r.recent_posts(3)
    except Exception as x:
        return r.say(18, str(x)[:120])
    for p in posts:
        if r.done(f"invite|{p['id']}"):
            continue
        views = None
        try:
            got = r.graph("GET", f"{p['id']}/insights", metric="post_media_view")
            views = sum(v.get("value", 0) for row in got.get("data", []) for v in row.get("values", []))
        except Exception:
            pass
        reacts = p.get("reactions", {}).get("summary", {}).get("total_count", 0)
        if (views or 0) >= 500 or (views is None and reacts >= 75):
            what = f"{views:,} views" if views else f"{reacts} reactions"
            if r.email(18, f"Invite reactors now: a post has {what}",
                       f"<p>{escape((p.get('message') or '')[:200])}</p><p><a href='{escape(p.get('permalink_url', ''))}'>"
                       f"Open the post</a>, tap the reactions, and invite people to follow. Facebook only lets you do it by hand.</p>"):
                r.mark(18, f"invite|{p['id']}")


@job(22)
def giveaway_picker(r):
    """Set repo variable GIVEAWAY_POST to a post id: picks one commenter at random (once) and emails you the winner."""
    pid = os.environ.get("GIVEAWAY_POST", "").strip()
    if not pid or r.done(f"giveaway|{pid}"):
        return
    try:
        people = {}
        for c in r.comments(pid, limit=1000):
            who = c.get("from", {})
            if who.get("id") and who["id"] != r.page:
                people.setdefault(who["id"], (who.get("name", ""), c.get("permalink_url", "")))
    except Exception as x:
        return r.say(22, needs("pages_read_user_content", x))
    if not people:
        return r.say(22, "no comments to pick from")
    seed = int(hashlib.sha1(f"{pid}|{len(people)}".encode()).hexdigest(), 16)
    winner = people[sorted(people)[seed % len(people)]]
    if r.email(22, "Giveaway winner picked", f"<p>Out of {len(people)} people who commented, the pick is "
               f"<b>{escape(winner[0])}</b>. <a href='{escape(winner[1])}'>Their comment</a>.</p>"
               f"<p>Each person counted once. Message them through the Page to arrange the prize.</p>"):
        r.mark(22, f"giveaway|{pid}")


@job(29)
def group_share_list(r):
    """9 AM: three of the best new neighbor stories, and which local Facebook groups (growth/groups.json) suit each one."""
    if not r.window(start=(9, 0), end=(11, 0)) or r.done(f"groups|{r.now:%Y-%m-%d}"):
        return
    groups = load_json("groups.json", {}).get("groups", [])
    day_ago = (datetime.now(timezone.utc) - timedelta(days=1)).timestamp()
    new = [s for s in r.stories() if s.get("i") and s.get("n", 0) >= day_ago and s.get("s") in ("", "Sunny Mansfield")][:3]
    if not new:
        return
    rows = []
    for s in new:
        fit = [g for g in groups if not g.get("topics") or any(t.lower() in (s["t"] + " " + s["k"]).lower() for t in g["topics"])]
        rows.append((f'<a href="{escape(s["u"])}">{escape(s["t"])}</a>',
                     ", ".join(f'<a href="{escape(g["url"])}">{escape(g["name"])}</a>' for g in fit[:4]) or "add groups to growth/groups.json"))
    html = ("<p>Post the full story in the group, with the photo, then the link. Check each group's rules first.</p>"
            + auto.table(rows, ["Story", "Groups"]))
    if r.email(29, "3 stories to share in local groups today", html):
        r.mark(29, f"groups|{r.now:%Y-%m-%d}")


# ---------------------------------------------------------------- C. measuring

INSIGHT_METRICS = ["page_follows", "page_daily_follows_unique", "page_daily_unfollows_unique", "page_media_view",
                   "page_post_engagements"]


@job(33)
def daily_page_stats(r):
    """From 6 AM: yesterday's Page numbers saved to growth/page-insights.json."""
    if not r.window(start=(6, 0), end=(23, 0)):
        return
    day = (r.now.date() - timedelta(days=1)).isoformat()
    hist = load_json("page-insights.json", {"days": {}})
    if day in hist["days"] or r.done(f"stats|{day}"):
        return
    row, errors = {}, []
    for m in INSIGHT_METRICS:
        try:
            vals = r.insights(m, days=3)
            v = vals.get(r.now.date().isoformat(), vals.get(day))
            if v is not None:
                row[m] = v
        except Exception as x:
            errors.append(needs("read_insights", x))
    try:
        row["followers"] = r.followers()
    except Exception:
        pass
    if not row:
        return r.say(33, errors[0] if errors else "no numbers")
    if not r.on(33):
        return r.say(33, f"would save {day}: {row}")
    hist["days"][day] = row
    save_github("growth/page-insights.json", hist, f"Page stats, {day}")
    r.mark(33, f"stats|{day}")
    r.say(33, f"saved {day}")


def series_of(message):
    m = (message or "").strip()
    for name in ("Someone You Should Know", "Shop Local Tuesday", "Game day", "Most read this week", "5 good things",
                 "Story of the week", "Neighbor news", "What's happening", "Today in Mansfield", "Your Mansfield weekend",
                 "In case you missed it", "Welcome to Shop Local", "Quote", "Happy birthday", "Shout-out", "The Sunny Roundup"):
        if name.lower() in m[:120].lower():
            return name
    if m.endswith("?") and len(m) < 300:
        return "Question posts"
    return "Neighbor stories" if len(m) > 200 else "Other"


@job(35)
def series_leaderboard(r):
    """Sunday 7 PM: every series ranked by reactions and shares (and views with read_insights), plus #34 and #37."""
    if not r.window([6], (19, 0), (23, 59)) or r.done(f"leaders|{r.now:%Y-%m-%d}"):
        return
    try:
        posts = r.recent_posts(28)
    except Exception as x:
        return r.say(35, str(x)[:120])
    groups = {}
    for p in posts:
        score = p.get("reactions", {}).get("summary", {}).get("total_count", 0) + 3 * p.get("shares", {}).get("count", 0)
        groups.setdefault(series_of(p.get("message")), []).append(score)
    rows = sorted(((k, len(v), round(sum(v) / len(v))) for k, v in groups.items()), key=lambda x: -x[2])
    html = "<p>Last 4 weeks. Score = reactions + 3 × shares, per post.</p>" + auto.table(rows, ["Series", "Posts", "Avg score"])
    weak = [k for k, c, a in rows if c >= 4 and a < int(r.gcfg.get("weak_score", 5))]
    if weak and r.on(37):
        html += f"<p><b>Weak series (#37):</b> {escape(', '.join(weak))} averaged under {r.gcfg.get('weak_score', 5)} for 4+ posts.</p>"
    ins = load_json("page-insights.json", {"days": {}})["days"]
    if ins and r.on(34):
        per_day = []
        for p in posts:
            d = (p.get("created_time") or "")[:10]
            per_day.append(d)
        rows34 = [(d, ins[d].get("page_daily_follows_unique", "?"), per_day.count(d)) for d in sorted(ins)[-7:]]
        html += "<h3>Follows per day vs posts (#34)</h3>" + auto.table(rows34, ["Day", "New follows", "Posts"])
    if r.email(35, "Which Facebook series work best", html):
        r.mark(35, f"leaders|{r.now:%Y-%m-%d}")


@job(36)
def best_times(r):
    """1st of the month: average score by posting hour (Eastern) over 60 days, saved to growth/best-hours.json."""
    if r.now.day != 1 and not r.force:
        return
    month = r.now.strftime("%Y-%m")
    if r.done(f"best-hours|{month}"):
        return
    try:
        posts = r.recent_posts(60)
    except Exception as x:
        return r.say(36, str(x)[:120])
    hours = {}
    for p in posts:
        t = datetime.strptime(p["created_time"], "%Y-%m-%dT%H:%M:%S%z").astimezone(auto.EASTERN)
        hours.setdefault(t.hour, []).append(p.get("reactions", {}).get("summary", {}).get("total_count", 0))
    best = sorted(((h, round(sum(v) / len(v), 1), len(v)) for h, v in hours.items() if len(v) >= 3), key=lambda x: -x[1])
    if not best:
        return
    if not r.on(36):
        return r.say(36, f"would save best hours {[h for h, _, _ in best[:3]]}")
    save_github("growth/best-hours.json", {"month": month, "hours": [{"hour": h, "avg": a, "posts": n} for h, a, n in best]},
                f"Best Facebook hours, {month}")
    r.email(36, "Best Facebook posting hours", auto.table([(f"{h}:00", a, n) for h, a, n in best[:8]], ["Hour (ET)", "Avg reactions", "Posts"]))
    r.mark(36, f"best-hours|{month}")


@job(39)
def meta_one_report(r):
    """1st of the month: follows a day against the 7-a-day pace before Meta One, for the keep-or-cancel call."""
    if (r.now.day != 1 and not r.force) or r.done(f"meta-one|{r.now:%Y-%m}"):
        return
    h = daily_followers()
    per_day, left = pace(h)
    if per_day is None:
        return r.say(39, "not enough history in growth/daily.json")
    keep = per_day >= float(r.gcfg.get("keep_meta_one_at", 20))
    html = (f"<p>Last 28 days: <b>{per_day} new followers a day</b> (before Meta One: about 7). Followers now: {h[-1][1]:,}.</p>"
            f"<p>{'On pace to keep Meta One.' if keep else 'Below the keep line of ' + str(r.gcfg.get('keep_meta_one_at', 20)) + ' a day.'} "
            f"The decision date in the plan is March 24, 2027.</p>")
    if r.email(39, f"Meta One this month: {per_day} follows a day", html):
        r.mark(39, f"meta-one|{r.now:%Y-%m}")


@job(40)
def reel_link_clicks(r):
    """Monday 9 AM: last week's visits from Meta One reel links (GA4, utm_medium=reel_link)."""
    if not r.window([0], (9, 0), (12, 0)) or r.done(f"reel-clicks|{r.now:%Y-%m-%d}"):
        return
    try:
        import scoreboard as sb
        token = auto.google_token("https://www.googleapis.com/auth/analytics.readonly")
        if not token:
            return r.say(40, "GOOGLE_SERVICE_ACCOUNT_JSON isn't set")
        body = {"dateRanges": [{"startDate": "7daysAgo", "endDate": "yesterday"}], "metrics": [{"name": "sessions"}],
                "dimensionFilter": {"filter": {"fieldName": "sessionMedium", "stringFilter": {"value": "reel_link"}}}}
        got = auto.http("POST", f"https://analyticsdata.googleapis.com/v1beta/properties/{sb.GA4_PROPERTY}:runReport",
                        {"Authorization": f"Bearer {token}"}, body)
        n = sum(int(row["metricValues"][0]["value"]) for row in got.get("rows", []))
    except Exception as x:
        return r.say(40, str(x)[:150])
    if r.email(40, f"Reel links brought {n} visits last week", f"<p>{n} visits came from the links on your Meta One reels.</p>"):
        r.mark(40, f"reel-clicks|{r.now:%Y-%m-%d}")


@job(41)
def local_page_watch(r):
    """Monday: follower counts of similar local Pages (config growth.watch_pages). Needs Meta's Page Public Metadata Access."""
    if not r.window([0], (9, 0), (12, 0)) or r.done(f"watch|{r.now:%Y-%m-%d}"):
        return
    pages = r.gcfg.get("watch_pages") or []
    if not pages:
        return r.say(41, "no Pages in config.json growth.watch_pages")
    rows = []
    for pid in pages:
        try:
            got = r.graph("GET", str(pid), fields="name,followers_count")
            rows.append((got.get("name", pid), f"{got.get('followers_count', 0):,}"))
        except Exception as x:
            return r.say(41, needs("Page Public Metadata Access (Meta review)", x))
    if r.email(41, "Similar local Pages this week", auto.table(rows, ["Page", "Followers"])):
        r.mark(41, f"watch|{r.now:%Y-%m-%d}")


def alert_from_insights(r, n, metric, test, subject, body):
    day = (r.now.date() - timedelta(days=1)).isoformat()
    if r.now.hour < 7 or r.done(f"{metric}|{day}"):
        return
    try:
        vals = r.insights(metric, days=10)
    except Exception as x:
        return r.say(n, needs("read_insights", x))
    hit = test(vals, day)
    if hit and r.email(n, subject.format(**hit), body.format(**hit)):
        r.mark(n, f"{metric}|{day}")


@job(42)
def non_follower_alert(r):
    """When the share of views from non-followers drops under 80% (it was 94%): new people aren't finding the Page."""
    def test(_vals, day):
        try:
            got = r.graph("GET", f"{r.page}/insights", metric="page_media_view", period="day", breakdown="is_from_followers")
        except Exception as x:
            r.say(42, needs("read_insights", x))
            return None
        split = {}
        for row in got.get("data", []):
            for v in row.get("values", []):
                if isinstance(v.get("value"), dict):
                    split = v["value"]
        total = sum(split.values()) or 0
        if total < 500:
            return None
        share = round(100 * sum(v for k, v in split.items() if str(k).lower() in ("false", "0", "non_follower")) / total)
        return {"share": share} if share < 80 else None
    alert_from_insights(r, 42, "page_media_view", test, "Only {share}% of views came from new people",
                        "<p>Yesterday {share}% of views were from people who don't follow yet (it was 94% in early December). "
                        "Posts that travel are what bring new followers: lean on photos and Someone You Should Know.</p>")


@job(48)
def unfollow_alert(r):
    """When yesterday's unfollows are 3× the week's average (and at least 5)."""
    def test(vals, day):
        if day not in vals:
            return None
        rest = [v for d, v in vals.items() if d != day] or [0]
        avg = sum(rest) / len(rest)
        return {"n": vals[day], "avg": round(avg, 1)} if vals[day] >= max(5, 3 * avg) else None
    alert_from_insights(r, 48, "page_daily_unfollows_unique", test, "{n} people unfollowed yesterday",
                        "<p>{n} unfollows yesterday, against about {avg} a day this week. Check yesterday's posts for "
                        "anything that turned people off.</p>")


# ---------------------------------------------------------------- D. health

@job(43)
def token_check(r):
    """Once a day: can the Page token still read the Page? An email if not (posting would be failing too)."""
    key = f"token|{r.now:%Y-%m-%d}"
    if r.done(key):
        return
    try:
        r.graph("GET", r.page, fields="id,name")
        r.graph("GET", f"{r.page}/posts", fields="id", limit=1)
    except Exception as x:
        if r.email(43, "The Facebook connection needs attention",
                   f"<p>The site couldn't read the Facebook Page: {escape(str(x)[:300])}</p><p>Facebook posting is probably "
                   "failing too. A new Page token in the GitHub secret FB_PAGE_TOKEN usually fixes it.</p>"):
            r.mark(43, key)
        return
    r.say(43, "Facebook connection OK")


@job(50)
def renewal_reminder(r):
    """3 days before each Meta One charge (config growth.meta_one_renews, the day of the month), with the numbers."""
    day = int(r.gcfg.get("meta_one_renews") or 0)
    if not day:
        return r.say(50, "set config.json growth.meta_one_renews to the day of the month Meta One charges")
    nxt = r.now.date().replace(day=min(day, 28))
    if nxt < r.now.date():
        nxt = (nxt.replace(day=1) + timedelta(days=32)).replace(day=min(day, 28))
    if (nxt - r.now.date()).days != 3 or r.done(f"renew|{nxt}"):
        return
    per_day, _ = pace(daily_followers())
    if r.email(50, "Meta One renews in 3 days ($49.99)",
               f"<p>Meta One charges on {nxt:%B %-d}. Last 28 days: {per_day} new followers a day (about 7 before Meta One). "
               "To cancel: iPhone Settings, your name, Subscriptions.</p>"):
        r.mark(50, f"renew|{nxt}")


# ================================================================================================= main

def main(argv):
    site, only, i = "site", None, 0
    while i < len(argv):
        if argv[i] == "--only" and i + 1 < len(argv):
            only, i = parse_jobs(argv[i + 1]), i + 2
            continue
        if not argv[i].startswith("--"):
            site = argv[i]
        i += 1
    r = Run(site, force="--now" in argv, only=only)
    on = sorted(parse_jobs(os.environ.get("GROWTH_JOBS")))
    print(f"Growth automations: {'STOPPED (GROWTH_STOP is on)' if auto.is_on('GROWTH_STOP') else 'on: ' + (', '.join(map(str, on)) or 'none (all dry run)')}. "
          f"Facebook posting {'on' if r.fb_live else 'off'}.")
    failed = 0
    for n, fn in sorted(JOBS):
        if only and n not in only:
            continue
        try:
            fn(r)
        except Exception as x:  # one job breaking never stops the rest
            failed += 1
            r.say(n, f"failed: {str(x)[:200]}")
    print(f"::notice::Growth automations: {len(r.lines)} notes, {failed} failed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
