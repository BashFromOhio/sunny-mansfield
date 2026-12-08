"""Jev's read on every story for the editor dashboard (admin page, "Jev" tab) and the growth features:

  share     0-3: how likely Mansfield people are to share it on Facebook. The best go out at peak hours
            (config.json "facebook_peak_hours"); every story still gets posted.
  business  chance it features a specific local business by name: the sponsor lead list (a list only, no outreach).
  lead      chance it mentions a person, group or effort worth its own follow-up story: the story lead list.
  topic     one of TOPICS: the topic pages for Google (topics/<topic>.html) and the reader's own "Picked for you" shelf.

One cached Jev request per story (jev.py). Without Jev these are simply missing and everything works as before:
the dashboard says Jev is off, Facebook keeps its usual times, topics fall back to the story's section.
"""
from datetime import datetime, timedelta, timezone

import jev

VERSION = "insights-1"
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
}
PEAK_SHARE = 1.7  # stories scoring at least this go out at the next peak hour (about the top quarter in tests)


def state(s):
    return {"source": s.get("source") or "", "headline": s["title"], "summary": (s.get("summary") or "")[:800]}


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
