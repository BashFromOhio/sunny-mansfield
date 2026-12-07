"""Unit checks for the weekly scoreboard, follow-invite list, search opportunities and Roundup newsletter (no network)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import roundup_to_beehiiv as rb  # noqa: E402
import scoreboard as sb  # noqa: E402
import search_opportunities as so  # noqa: E402

CFG = {"site_url": "https://sunnymansfield.com", "mailing_address": [], "site_name": "Sunny Mansfield", "ads": []}


def test_targets_cover_the_plan_year():
    months = json.loads(sb.TARGETS.read_text())["months"]
    assert months["2027-03"] == {"fb": 1800, "visitors": 9000, "email": 550, "sponsors": 8}
    assert months["2027-12"]["sponsors"] == 34 and len(months) == 13


def test_scoreboard_marks_pace_and_missing_sources():
    snap = {"date": "2027-03-14", "fb": 1900, "visitors": None, "email": 300, "sponsors": 0}
    subject, html = sb.build_email(CFG, snap, {"fb": 1700}, {"fb": 1800, "visitors": 9000, "email": 550, "sponsors": 8})
    assert "✅" in html and "🔴" in html and "not connected" in html and "+200" in html
    assert subject.startswith("Sunny Mansfield scoreboard")


def test_search_opportunities_keeps_positions_8_to_20():
    rows = [{"keys": ["mansfield christmas lights", "/s/a.html"], "position": 11.2, "impressions": 80, "clicks": 1},
            {"keys": ["mansfield christmas lights", "/s/b.html"], "position": 15, "impressions": 20, "clicks": 0},
            {"keys": ["sunny mansfield", "/"], "position": 1.1, "impressions": 500, "clicks": 90},
            {"keys": ["rare search", "/x"], "position": 12, "impressions": 3, "clicks": 0}]
    ops = so.opportunities(rows)
    assert [o["query"] for o in ops] == ["mansfield christmas lights"] and ops[0]["page"] == "/s/a.html"
    assert "| mansfield christmas lights | 80 |" in so.issue_body(ops, "2027-01-01", "2027-01-28")


def test_roundup_newsletter_skips_stories_without_photos_and_adds_sponsor():
    r = {"date": "2026-12-13", "neighbors": 1, "items": [
        {"section": "good", "title": "With photo", "url": "https://sunnymansfield.com/s/a.html", "image": "https://p/1.jpg", "summary": "Hi"},
        {"section": "sports", "title": "No photo", "url": "https://x", "image": "", "summary": ""}]}
    cfg = dict(CFG, ads=[{"spot": "A8", "name": "Joe's Bakery", "link": "https://joe", "until": "2099-01-01"}])
    title, subtitle, html = rb.build(cfg, r)
    assert title == "Sunny Roundup: December 13, 2026"
    assert "With photo" in html and "No photo" not in html and "brought to you by Joe&#x27;s Bakery" in html
    assert "utm_source=newsletter" in html
