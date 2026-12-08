"""Jev insights (insights.py): share scores, peak-hour Facebook times, sponsor and story leads, topic pages, Picked for you."""
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build  # noqa: E402
import insights  # noqa: E402

ET = ZoneInfo("America/New_York")


def story(title, **kw):
    return {"id": kw.pop("id", title[:8]), "title": title, "summary": kw.pop("summary", ""), "source": "Richland Source",
            "link": "https://example.com/" + title[:5], "section": kw.pop("section", "good"),
            "date": kw.pop("date", datetime(2026, 12, 8, 15, tzinfo=timezone.utc)), **kw}


def test_add_puts_jev_answers_on_stories(monkeypatch):
    a = {"share": {"score": 2.6}, "business": 0.9, "lead": 0.8, "topic": {"choice": "food", "confidence": 0.7}}
    monkeypatch.setattr(insights.jev, "ask_many", lambda items, *x: [a] * len(items))
    s, life = story("Bakery opens"), story("Obit", section="life")
    insights.add([s, life])
    assert s["share"] == 2.6 and s["biz_mention"] == 0.9 and s["lead"] == 0.8 and s["topic"] == "food"
    assert "share" not in life


def test_without_jev_nothing_changes(monkeypatch):
    monkeypatch.setattr(insights.jev, "ask_many", lambda items, *x: [None] * len(items))
    s = story("Bakery opens", section="biz")
    insights.add([s])
    assert "share" not in s and insights.topic_of(s) == "business"
    assert insights.post_time(s, [12, 19]) == s["date"]


def test_shareable_stories_wait_for_the_next_peak_hour():
    morning = datetime(2026, 12, 8, 9, 30, tzinfo=ET)
    s = story("Big win", share=2.4, date=morning)
    assert insights.post_time(s, [12, 19]) == datetime(2026, 12, 8, 12, tzinfo=ET)
    s["date"] = datetime(2026, 12, 8, 20, tzinfo=ET)
    assert insights.post_time(s, [12, 19]) == datetime(2026, 12, 9, 12, tzinfo=ET)
    plain = story("Meeting notes", share=1.2, date=morning)
    assert insights.post_time(plain, [12, 19]) == morning
    assert insights.post_time(s, []) == s["date"]


def test_leads():
    stories = [story("Coney Island Diner turns 100", summary="The downtown diner...", biz_mention=0.9),
               story("Council meets", biz_mention=0.1),
               story("Teacher starts free reading club", lead=0.9),
               story("Neighbor post", lead=0.95, community=True)]
    leads = insights.sponsor_leads(stories, ["Coney Island Diner", "Kingwood"])
    assert [s["title"] for s in leads] == ["Coney Island Diner turns 100"] and leads[0]["known"] == ["Coney Island Diner"]
    assert [s["title"] for s in insights.story_leads(stories)] == ["Teacher starts free reading club"]


def test_this_weekend():
    assert insights.this_weekend(datetime(2026, 12, 8, 15, tzinfo=timezone.utc)) == (date(2026, 12, 11), date(2026, 12, 13))
    assert insights.this_weekend(datetime(2026, 12, 12, 15, tzinfo=timezone.utc)) == (date(2026, 12, 11), date(2026, 12, 13))


def test_admin_tab_and_topic_pages():
    cfg = {"site_url": "https://sunnymansfield.com", "site_name": "Sunny Mansfield", "facebook_peak_hours": [12, 19]}
    assert "TYPESAFE_API_KEY" in build.jev_panel(cfg, [story("No scores yet")])
    stories = [story("Coney Island Diner turns 100", id="a1", share=2.8, biz_mention=0.9, topic="food"),
               story("Teacher starts free reading club", id="a2", share=1.1, lead=0.9, topic="schools")]
    panel = build.jev_panel(cfg, stories, ["Coney Island Diner"])
    assert "Most likely to be shared" in panel and "<b>2.8</b> of 3" in panel and "12 PM and 7 PM Eastern" in panel
    assert "mentions Coney Island Diner" in panel and "Teacher starts free reading club" in panel
    assert panel.index("Coney Island") < panel.index("Teacher starts")
