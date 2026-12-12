"""Checks for the fixes from the Dec 2026 security audit (no network)."""
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import build  # noqa: E402
import bestof_post  # noqa: E402
import posts  # noqa: E402


def test_script_json_cannot_close_the_script_tag():
    title = "</script x'><img src=x onerror=alert(1)// &  "
    out = build.script_json({"t": title})
    assert "<" not in out and ">" not in out and "&" not in out and " " not in out
    assert json.loads(out)["t"] == title  # still the same data once the browser reads it


def test_editor_tools_need_the_exact_label():
    assert build.EDITOR_TOOLS == {"hide": "Hide", "headline": "Headline", "link": "Link", "bracket": "Bracket"}
    src = Path(build.__file__).read_text()
    assert 'row["section"] != EDITOR_TOOLS[section]' in src


def test_best_of_posts_only_approved_names_with_votes(monkeypatch):
    rows = [{"category": "Best Coffee", "name": "Not Checked Yet", "votes": 9, "approved": False},
            {"category": "Best Coffee", "name": "Runner Up", "votes": 7, "approved": True},
            {"category": "Best Pizza", "name": "Pizza Place", "votes": 5, "approved": True},
            {"category": "Best Pizza", "name": "One Vote", "votes": 1, "approved": True}]
    monkeypatch.setattr(bestof_post.auto, "supabase", lambda *a, **k: rows)
    by = bestof_post.leaders({"id": "t"})
    assert "Best Coffee" not in by  # an unapproved leader is never skipped over for the runner-up
    assert [r["name"] for r in by["Best Pizza"]] == ["Pizza Place"]


def test_load_photo_refuses_huge_or_odd_files(monkeypatch):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buf, "PNG")
    monkeypatch.setattr(posts, "fetch_limited", lambda src, ua: buf.getvalue())
    assert posts.load_photo("https://example.com/a.png", "ua") is not None
    monkeypatch.setattr(posts, "PHOTO_PIXELS", 50)
    assert posts.load_photo("https://example.com/a.png", "ua") is None
    monkeypatch.setattr(posts, "fetch_limited", lambda src, ua: b"%!PS-Adobe-3.0 EPSF-3.0\n")
    assert posts.load_photo("https://example.com/a.eps", "ua") is None
