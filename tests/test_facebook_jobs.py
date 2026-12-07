"""Unit checks for the Facebook jobs that replaced the Zapier workflows (no network)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import fb_count_posts as fc  # noqa: E402
import fb_weekly_thanks as wt  # noqa: E402


def test_eastern_day_rolls_back_late_utc_posts():
    assert fc.eastern_day("2026-11-24T01:02:59+0000") == "2026-11-23"
    assert fc.eastern_day("2026-07-04T15:00:00+0000") == "2026-07-04"


def test_merge_keeps_the_higher_count():
    old = json.dumps({"facebook": {"updated": "x", "days": {"2026-12-01": 7, "2026-12-02": 2}}})
    out = json.loads(fc.merge(old, {"2026-12-02": 5, "2026-12-01": 3, "2026-12-03": 1}, "2026-12-03"))
    assert out["facebook"]["days"] == {"2026-12-01": 7, "2026-12-02": 5, "2026-12-03": 1}
    assert out["facebook"]["updated"] == "2026-12-03"
    assert "Zapier" not in out["_how_to"]


def test_thank_you_numbers_only_when_busy():
    quiet = wt.message({"posts": 3, "comments": 2, "reactions": 3, "shares": 0})
    busy = wt.message({"posts": 30, "comments": 12, "reactions": 1500, "shares": 1})
    assert quiet.startswith(wt.OPENING) and "This week you left" not in quiet
    assert "12 comments, 1,500 reactions and 1 share" in busy


def test_week_totals_falls_back_without_comment_permission(monkeypatch):
    calls = []

    def fake_graph(method, path, token, **params):
        calls.append(params["fields"])
        if "comments" in params["fields"]:
            raise RuntimeError("Facebook said: (#10) This endpoint requires the 'pages_read_user_content' permission")
        return {"data": [{"id": "1", "reactions": {"summary": {"total_count": 4}}, "shares": {"count": 2}}]}

    monkeypatch.setattr(wt, "graph", fake_graph)
    from datetime import datetime, timezone
    week = wt.week_totals("p", "t", datetime.now(timezone.utc))
    assert week == {"posts": 1, "comments": 0, "reactions": 4, "shares": 2}
    assert len(calls) == 2


def test_recent_keys_reads_photo_captions(monkeypatch):
    import fb_post

    def fake_graph(method, path, token, **params):
        if path.endswith("/photos"):
            return {"data": [{"name": wt.OPENING + "\n\nTo everyone who commented..."}]}
        return {"data": [{"message": "Something else"}]}

    monkeypatch.setattr(fb_post, "graph", fake_graph)
    from datetime import datetime, timezone
    keys = fb_post.recent_keys("p", "t", datetime.now(timezone.utc))
    assert any(k.startswith(fb_post.key(wt.OPENING)[:60]) for k in keys)
