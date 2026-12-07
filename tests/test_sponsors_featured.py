"""Unit checks for the sponsor and "You're featured" automations (no network, nothing sent)."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import auto  # noqa: E402
import featured_notify as fn  # noqa: E402
import sponsors  # noqa: E402


def test_story_id_matches_the_build_formula():
    row = {"id": "abc", "created_at": "2026-12-01T10:00:00+00:00", "title": "Hello"}
    import hashlib
    assert auto.story_id(row) == hashlib.sha1(b"communityabc2026-12-01T10:00:00+00:00Hello").hexdigest()[:10]


def test_ad_key_matches_build():
    import re
    build_src = (Path(__file__).resolve().parent.parent / "build.py").read_text()
    assert "def ad_key(a, spot=None):" in build_src and "data-ad" in build_src
    assert sponsors.ad_key({"spot": "A8", "name": "Joe's Bakery & Café"}) == "A8/joe-s-bakery-caf"
    assert sponsors.ad_key({"name": ""}) == "A2/ad"
    assert re.match(r"^/[A-Za-z0-9/_.~-]{0,199}$", "/_ad/" + sponsors.ad_key({"spot": "A1", "name": "x" * 300}) + "/click")


def test_featured_finds_only_built_pages(tmp_path):
    row = {"id": "1", "created_at": "t", "title": "A story"}
    (tmp_path / "s").mkdir()
    assert fn.page_for(tmp_path, row) == ("", "")
    (tmp_path / "s" / f"{auto.story_id(row)}.html").write_text("x")
    assert fn.page_for(tmp_path, row) == (f"/s/{auto.story_id(row)}.html", "story")


def test_featured_message_has_share_buttons():
    cfg = {"site_url": "https://sunnymansfield.com", "mailing_address": [], "site_name": "Sunny Mansfield"}
    subject, html, text = fn.message(cfg, {"title": "Kids paint a mural", "name": "jane@x.com", "photo_url": "https://p/1.jpg"},
                                     "https://sunnymansfield.com/s/abc.html", "story")
    assert "facebook.com/sharer" in html and "sms:" in html and "Hi there" in html and "jane@" not in html


def test_reminders_dry_run(monkeypatch):
    cfg = {"submit_email": "hello@sunnymansfield.com", "mailing_address": [], "ads": [
        {"spot": "A8", "name": "Soon Shop", "link": "https://a", "until": "2027-01-08"},
        {"spot": "A1", "name": "Today Shop", "link": "https://b", "until": "2027-01-01"},
        {"spot": "A2", "name": "Old Shop", "link": "https://c", "until": "2026-12-20"},
        {"spot": "A2", "name": "Forever", "link": "https://d"}]}
    sent = []
    monkeypatch.setattr(auto, "config", lambda: cfg)
    monkeypatch.setattr(auto, "send_email", lambda to, subject, *a, **k: sent.append((to, subject)))
    monkeypatch.setattr(auto.Log, "load", lambda self, kind: self)
    monkeypatch.setenv("SPONSOR_CONTACTS", '{"Soon Shop": "soon@example.com"}')
    monkeypatch.delenv("EMAIL_SENDING", raising=False)
    sponsors.remind(date(2027, 1, 1), write=False)
    subjects = [s for _, s in sent]
    assert ("soon@example.com", "Your Sunny Mansfield ad ends Jan 8") in sent
    assert any(s.startswith("Ends today: Today Shop") for s in subjects)
    assert not any("Old Shop" in s or "Forever" in s for s in subjects)


def test_month_range():
    assert sponsors.month_range(date(2027, 3, 1)) == (date(2027, 2, 1), date(2027, 2, 28))


def test_mask_hides_addresses():
    assert auto.mask("jane.doe@example.com") == "ja***@example.com"
