"""Jev's read on every story for the editor dashboard (admin page, "Jev" tab) and the growth features:

  share     0-3: how likely Mansfield people are to share it on Facebook. The best go out at peak hours
            (config.json "facebook_peak_hours"); every story still gets posted.
  business  chance it features a specific local business by name: the sponsor lead list (a list only, no outreach).
  lead      chance it mentions a person, group or effort worth its own follow-up story: the story lead list.
  topic     one of TOPICS: the topic pages for Google (topics/<topic>.html) and the reader's own "Picked for you" shelf.
  substance 0-3: how much a reader gets from the page itself. Neighbor pages under THIN_SUBSTANCE stay off Google and carry
            no ads (AdSense turned the site down for "low value content" in Dec 2026).
  event     chance it announces an upcoming event the public can go to. With a date found in the text (event_day), it
            becomes an event on Events and This Weekend (story_events).

One cached Jev request per story (jev.py). Without Jev these are simply missing and everything works as before:
the dashboard says Jev is off, Facebook keeps its usual times, topics fall back to the story's section.
"""
import re
from datetime import date, datetime, timedelta, timezone

import jev

VERSION = "insights-2"
TOPICS = {
    "events": ("Things to do", "Events, festivals, concerts, shows and things to do in Mansfield and Richland County",
               "Events, festivals, concerts, shows, fairs and things to do"),
    "food": ("Food and drink", "Restaurants, bakeries, food trucks, breweries and good eats in Mansfield",
             "Restaurants, cafes, bakeries, food trucks, breweries, recipes or food events"),
    "sports": ("Sports", "Mansfield and Richland County high school, college and youth sports wins and athletes",
               "Sports: games, teams, athletes, coaches"),
    "schools": ("Schools and students", "Students, teachers and schools in Mansfield and Richland County",
                "Schools, students, teachers, graduations, scholarships"),
    "business": ("Local business", "New shops, openings and local businesses in Mansfield, Ohio",
                 "A local business: openings, growth, hiring, owners, shopping"),
    "arts": ("Arts and music", "Art, music, theater and culture in Mansfield, Ohio",
             "Art, music, theater, museums, murals, culture"),
    "outdoors": ("Parks and outdoors", "Parks, trails, gardens and the outdoors around Mansfield, Ohio",
                 "Parks, trails, gardens, nature, outdoor recreation"),
    "helping": ("Neighbors helping", "Volunteers, donations and neighbors helping neighbors in Mansfield",
                "Volunteering, donations, fundraisers, charities, neighbors helping each other"),
    "pets": ("Pets and animals", "Adoptable pets, rescues and animal stories from Mansfield and Richland County",
             "Pets, animals, rescues, shelters, adoptions"),
    "people": ("People and milestones", "Neighbors, milestones, honors and inspiring people from Mansfield",
               "A person or family: honors, milestones, birthdays, anniversaries, inspiring stories"),
}
SECTION_TOPIC = {"sports": "sports", "biz": "business", "students": "schools", "seniors": "people", "sales": "events",
                 "hoods": "people", "good": "people"}
QUESTIONS = {
    "share": {"type": "score", "instructions": "How likely are people in Mansfield, Ohio to share this story on Facebook?",
              "criteria": ["Unlikely: routine or of little local interest",
                           "Some people would share it, mostly those involved",
                           "Many locals would share it: proud, useful or heartwarming",
                           "Likely to spread widely: very proud, emotional, surprising, or about people everyone knows"]},
    "business": {"type": "noul",
                 "instructions": "Does this story feature a specific local business by name (a shop, restaurant, salon, company)?",
                 "criteria": {"false": "No business, or only a hospital, school, government office, church or nonprofit."}},
    "lead": {"type": "noul",
             "instructions": "Does this story mention a local person, group or effort that deserves its own follow-up good-news feature?"},
    "topic": {"type": "choice", "instructions": "Which topic fits this story best?",
              "criteria": {k: v[2] for k, v in TOPICS.items()}},
    "substance": {"type": "score",
                  "instructions": "How much real, original substance does this story give a reader on its own?",
                  "criteria": ["Thin: a line or two, a bare announcement, a flyer caption, or mostly a link elsewhere",
                               "Some: the basics of who and what, but little detail",
                               "Solid: who, what, when, where and why, with real detail",
                               "Rich: a full story with detail, quotes or background a reader can't get elsewhere"]},
    "event": {"type": "noul",
              "instructions": "Does this story announce an upcoming event, on a set date, that the public can attend?",
              "criteria": {"false": "A recap of something that already happened, a private event, an ongoing service, "
                                    "a sale with no set date, or no event at all."}},
}
PEAK_SHARE = 1.7  # stories scoring at least this go out at the next peak hour (about the top quarter in tests)
THIN_SUBSTANCE = 0.8  # neighbor pages Jev scores below this are kept off Google and carry no ads
EVENT_CHANCE = 0.7  # a neighbor story with at least this chance of announcing an event, and a date, goes on Events
INVITE_SHARE = 2.0  # Facebook posts of stories scoring at least this get the "invite people who reacted" nudge


def text_of(s):
    """The story's whole text: neighbor posts keep every paragraph in body (summary is cut short for cards)."""
    body = s.get("body")
    body = " ".join(body) if isinstance(body, list) else (body or "")
    return body if len(body) > len(s.get("summary") or "") else (s.get("summary") or "")


def state(s):
    text = text_of(s)
    return {"source": s.get("source") or "", "headline": s["title"], "text": text[:1500], "words": len(text.split()),
            "photos": 1 + len(s.get("gallery") or []) if s.get("image") else 0}


def add(stories):
    """Put Jev's answers on each story: share, business, lead, topic (or leave them unset without Jev)."""
    todo = [s for s in stories if s.get("section") != "life"]
    for s, a in zip(todo, jev.ask_many(todo, state, QUESTIONS, VERSION)):
        if not a:
            continue
        s["share"] = round((a.get("share") or {}).get("score") or 0, 2)
        s["biz_mention"] = a.get("business") or 0
        s["lead"] = a.get("lead") or 0
        t = a.get("topic") or {}
        if t.get("choice") in TOPICS and (t.get("confidence") or 0) >= 0.4:
            s["topic"] = t["choice"]
        if a.get("substance"):
            s["substance"] = round(a["substance"].get("score") or 0, 2)
        if a.get("event") is not None:
            s["event"] = a["event"]


def thin(s):
    """Jev says this page has too little of its own to offer (unknown without Jev: then the word count decides alone)."""
    return s.get("substance") is not None and s["substance"] < THIN_SUBSTANCE


def topic_of(s):
    return s.get("topic") or SECTION_TOPIC.get(s.get("section"), "people")


def peak_time(date, hours):
    """The first peak hour (Eastern) at or after a story's time, within 2 days. Stable for a given story, so a
    later build gives the same time and nothing double-posts."""
    from zoneinfo import ZoneInfo
    et = date.astimezone(ZoneInfo("America/New_York"))
    for day in range(3):
        d = et + timedelta(days=day)
        for h in sorted(hours):
            at = d.replace(hour=h, minute=0, second=0, microsecond=0)
            if at >= et:
                return at
    return et


def post_time(s, hours):
    """When Facebook should post this story: its own time, or the next peak hour if Jev scored it as very shareable."""
    if hours and (s.get("share") or 0) >= PEAK_SHARE:
        return peak_time(s["date"], hours)
    return s["date"]


def sponsor_leads(stories, known=()):
    """Stories that feature a local business, newest first, with any known business names found in them."""
    names = [n for n in known if n and len(n) > 3]
    out = []
    for s in stories:
        if (s.get("biz_mention") or 0) < 0.6:
            continue
        text = f"{s['title']} {s.get('summary') or ''}".lower()
        out.append({**s, "known": [n for n in names if n.lower() in text]})
    return out


def story_leads(stories):
    """News-feed stories that point to someone worth their own Sunny Mansfield feature (not ones neighbors wrote)."""
    return sorted((s for s in stories if (s.get("lead") or 0) >= 0.8 and not s.get("community")),
                  key=lambda s: -(s.get("lead") or 0))


def this_weekend(now=None):
    """Friday to Sunday of this week (or the coming one, from Monday to Thursday), as dates, Eastern."""
    from zoneinfo import ZoneInfo
    today = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York")).date()
    fri = today + timedelta(days=(4 - today.weekday()) % 7) if today.weekday() < 4 else today - timedelta(days=today.weekday() - 4)
    return fri, fri + timedelta(days=2)


MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_MONTH_DAY = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(20\d\d))?", re.I)
_SLASH = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?\b")


def event_day(text, posted, today=None, ahead=120):
    """The first date in a story's text that is today or later (within `ahead` days), as a date, or None.
    A date without a year is taken in the year the story was posted, or the next one if it had already passed then."""
    today = today or datetime.now(timezone.utc).date()
    base = posted.date() if isinstance(posted, datetime) else posted
    found = []
    for m in _MONTH_DAY.finditer(text or ""):
        found.append((MONTHS[m.group(1).lower()[:3]], int(m.group(2)), int(m.group(3)) if m.group(3) else None))
    for m in _SLASH.finditer(text or ""):
        y = m.group(3)
        found.append((int(m.group(1)), int(m.group(2)), (int(y) + 2000 if len(y) == 2 else int(y)) if y else None))
    days = []
    for mo, d, y in found:
        try:
            day = date(y or base.year, mo, d)
            if not y and day < base - timedelta(days=1):
                day = date(base.year + 1, mo, d)
        except ValueError:
            continue
        if today <= day <= today + timedelta(days=ahead):
            days.append(day)
    return min(days) if days else None


def story_events(stories, flyers, today=None):
    """Neighbor stories Jev says announce an upcoming event, with a date in the text, as event entries shaped like
    flyers (build.py). Skips any whose headline already has a flyer, so nothing shows twice."""
    have = {_norm(f["title"]) for f in flyers}
    out = []
    for s in stories:
        if not s.get("community") or (s.get("event") or 0) < EVENT_CHANCE or not s.get("image"):
            continue
        day = event_day(f"{s['title']} {text_of(s)}", s["date"], today)
        if not day or _norm(s["title"]) in have:
            continue
        out.append({"id": "j" + s["id"][:9], "title": s["title"], "summary": s.get("summary") or "", "image": s["image"],
                    "link": "", "story": s, "day": datetime(day.year, day.month, day.day, tzinfo=timezone.utc),
                    "town": s.get("town") or "", "date": s["date"]})
    return out


def _norm(t):
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def share_scores(stories, url_of):
    """{page path: {"share", "title"}} for every scored story with its own page, for the reels, the morning email
    and the weekly check of Jev against real reads (site/share-scores.json)."""
    out = {}
    for s in stories:
        if s.get("share") is None or not s.get("id"):
            continue
        path = "/" + url_of(s).split("://", 1)[-1].split("/", 1)[-1]
        out[path] = {"share": s["share"], "title": s["title"], "community": bool(s.get("community")),
                     "date": s["date"].strftime("%Y-%m-%d")}
    return out


def agreement(pairs):
    """How well share scores line up with real reads. pairs: [(share, views)]. Returns a dict with the number of
    stories, the rank correlation (-1 to 1) and the average reads of the top quarter by score vs the rest."""
    pairs = [(float(a), float(b)) for a, b in pairs]
    n = len(pairs)
    if n < 8:
        return {"n": n}

    def ranks(xs):
        order = sorted(range(n), key=lambda i: xs[i])
        r = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and xs[order[j + 1]] == xs[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r

    ra, rb = ranks([a for a, _ in pairs]), ranks([b for _, b in pairs])
    ma, mb = sum(ra) / n, sum(rb) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    var = (sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb)) ** 0.5
    top = sorted(pairs, key=lambda p: -p[0])
    q = max(2, n // 4)
    avg = lambda xs: sum(v for _, v in xs) / len(xs) if xs else 0
    return {"n": n, "rho": round(cov / var, 2) if var else 0.0, "top": round(avg(top[:q])), "rest": round(avg(top[q:]))}
