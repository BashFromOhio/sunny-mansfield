"""Unit checks for the daily reel mode, the Instagram poster and the partner feeds (no network, nothing posted)."""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ig_post  # noqa: E402
import make_reel  # noqa: E402
import auto  # noqa: E402

CFG = {"site_url": "https://sunnymansfield.com", "facebook_page_id": "1"}


def test_caption_swaps_links_for_link_in_bio():
    t = ig_post.ig_caption("Story of the week ☀️\n\n👉 Full story: https://sunnymansfield.com/s/a.html?x=1\n\n#Mansfield")
    assert "https://" not in t and "link in our bio" in t and t.endswith("#Mansfield")


def test_daily_mode_keeps_weekly_reel_unchanged():
    assert make_reel.MODES["week"]["name"] == "this-week" and make_reel.MODES["week"]["slides"] == 7
    assert make_reel.MODES["day"]["name"] == "today" and make_reel.MODES["day"]["slides"] == 5


def test_reel_waits_for_noon_and_uses_weekly_on_sunday(tmp_path):
    (tmp_path / "reel").mkdir()
    for n in ("today.mp4", "today-caption.txt", "this-week.mp4", "caption.txt"):
        (tmp_path / "reel" / n).write_text("Today's good news https://sunnymansfield.com/")
    mon_morning = datetime(2026, 12, 7, 9, tzinfo=auto.EASTERN)
    assert ig_post.todays_reel(tmp_path, CFG, mon_morning) is None
    r = ig_post.todays_reel(tmp_path, CFG, mon_morning.replace(hour=13))
    assert r["kind"] == "reel" and "/reel/today.mp4" in r["url"] and "https://" not in r["caption"]
    sun = ig_post.todays_reel(tmp_path, CFG, datetime(2026, 12, 6, 13, tzinfo=auto.EASTERN))
    assert "/reel/this-week.mp4" in sun["url"]


def test_partner_feeds_are_configured():
    cfg = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())
    partners = [f for f in cfg["feeds"] if f.get("partner")]
    assert len(partners) >= 3 and all(f["url"].startswith("https://") for f in partners)
