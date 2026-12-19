"""The morning Facebook post never features an old story or one already posted (the Lady Tygers story kept coming back)."""
import datetime as dtmod
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import posts

# The daily post changes with the weekday (Friday is the "5 good things" roundup), so these run on a fixed Monday
# morning, when the post features one story. Before this, both "no repeat" tests failed every Friday and blocked deploys.
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=ZoneInfo("America/New_York"))  # a Monday


class FixedNow(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def monday(monkeypatch):
    monkeypatch.setattr(dtmod, "datetime", FixedNow)


def story(sid, days_old, section="sports"):
    when = NOW - timedelta(days=days_old, hours=1)
    return {"id": sid, "title": f"Story {sid}", "section": section, "date": when, "source": "Test", "link": "https://x/",
            "summary": "Something good happened.", "athlete": None}


def run(tmp_path, stories, posted):
    cfg = {"site_url": "https://sunnymansfield.com", "site_name": "Sunny Mansfield"}
    posts.make_daily_post(cfg, stories, [], [], [], [], tmp_path, {}, "test", "sunnymansfield.com",
                          lambda s: f"https://sunnymansfield.com/s/{s['id']}.html", note=lambda *_: None, posted=posted)
    feed = tmp_path / "social.xml"
    return re.search(r"/s/([0-9a-z]+)\.html", feed.read_text()).group(1) if feed.exists() else None


def test_old_story_is_never_the_daily_post(tmp_path):
    assert run(tmp_path, [story("old", 20, "good"), story("old2", 9)], {}) is None


def test_already_posted_story_is_not_posted_again(tmp_path):
    day = (NOW - timedelta(hours=8)).date()
    posted = {f"daily:{day - timedelta(days=10):%Y-%m-%d}": "seen"}
    assert run(tmp_path, [story("seen", 1, "good"), story("new", 2, "good")], posted) == "new"


def test_todays_pick_stays_put(tmp_path):
    day = (NOW - timedelta(hours=8)).date()
    posted = {f"daily:{day:%Y-%m-%d}": "today"}
    assert run(tmp_path, [story("today", 1, "good"), story("other", 0, "good")], posted) == "today"
