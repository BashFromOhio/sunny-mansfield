"""Unit checks for the morning stats email (no network)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import daily_stats as ds  # noqa: E402

CFG = {"site_url": "https://sunnymansfield.com", "mailing_address": [], "site_name": "Sunny Mansfield"}


def test_split_views_leaves_out_admin_ads_and_referrers():
    rows = [("/", 40), ("/s/abc.html", 25), ("/admin.html", 90), ("/_ad/top/Joe/view", 7),
            ("/_from/facebook", 30), ("/_from/google", 4), ("/s/def.html", 5)]
    total, top, refs = ds.split_views(rows)
    assert total == 70
    assert top[0] == ("/", 40) and ("/admin.html", 90) not in top
    assert refs == [("facebook", 30), ("google", 4)]


def test_email_shows_changes_and_missing_sources():
    snap = {"date": "2026-12-09", "fb": 1210, "email": None, "fb_posts": 10, "counter_views": 512,
            "top": [("/s/abc.html", 80)], "refs": [("facebook", 30)], "sent": {"Good news": 2}, "waiting": 3}
    subject, html = ds.build_email(CFG, snap, {"fb": 1200, "email": 19})
    assert subject == "Sunny Mansfield yesterday (2026-12-09)"
    assert "1,210 (+10)" in html and "not connected" in html and "512" in html
    assert "/s/abc.html" in html and "facebook (30)" in html and "Review waiting posts" in html


def test_outside_the_morning_does_nothing(monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(ds.auto, "eastern_now", lambda: datetime(2026, 12, 9, 15, 0, tzinfo=ds.auto.EASTERN))
    monkeypatch.setattr(ds.auto, "Log", lambda: (_ for _ in ()).throw(AssertionError("should not run")))
    assert ds.main() == 0
