"""Checks for the Dec 8 automations: welcome emails, the Sunday automation report, and the new-post alert (no network)."""
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import auto  # noqa: E402
import robot_report  # noqa: E402
import welcome_email  # noqa: E402


def test_welcome_only_recent_active(monkeypatch):
    now = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    data = [{"id": "sub_new", "email": "a@example.com", "created": int((now - timedelta(hours=3)).timestamp())},
            {"id": "sub_old", "email": "b@example.com", "created": int((now - timedelta(days=9)).timestamp())}]
    seen = {}

    def fake_http(method, url, headers=None, body=None, timeout=60):
        seen["url"] = url
        return {"data": data}

    monkeypatch.setenv("BEEHIIV_API_KEY", "k")
    monkeypatch.setattr(auto, "http", fake_http)
    subs = welcome_email.new_subscribers(now)
    assert [s["id"] for s in subs] == ["sub_new"]
    assert "status=active" in seen["url"]


def test_welcome_message(tmp_path):
    (tmp_path / "push.json").write_text(json.dumps({"items": [
        {"title": "Kids Plant 100 Trees", "url": "https://sunnymansfield.com/s/abc.html", "image": "https://x/p.jpg"},
        {"title": "No photo", "url": "https://sunnymansfield.com/s/def.html", "image": ""}]}))
    stories = welcome_email.newest_stories(tmp_path)
    assert [s["title"] for s in stories] == ["Kids Plant 100 Trees"]
    subject, html = welcome_email.message(auto.config(), stories)
    assert "Welcome" in subject and "Kids Plant 100 Trees" in html and "submit.html" in html


def test_welcome_dry_run_sends_nothing(monkeypatch, capsys):
    monkeypatch.delenv("EMAIL_SENDING", raising=False)
    monkeypatch.setattr(welcome_email, "new_subscribers", lambda: [{"id": "s1", "email": "jane@example.com", "created": 0}])
    monkeypatch.setattr(auto.Log, "load", lambda self, kind: self)
    welcome_email.main("nowhere")
    out = capsys.readouterr().out
    assert "DRY RUN email to ja***@example.com" in out and "jane@" not in out


def test_robot_report(monkeypatch, capsys, tmp_path):
    def fake_gh(path):
        if path.startswith("actions/workflows?"):
            return {"workflows": [{"id": 1, "name": "Refresh good news", "state": "active"}]}
        if "status=failure" in path:
            return {"total_count": 0}
        if path.startswith("actions/workflows/1/runs"):
            return {"total_count": 670, "workflow_runs": [{"id": 9, "conclusion": "success"}]}
        if path.startswith("actions/runs/9/jobs"):
            return {"jobs": [{"check_run_url": "https://api.github.com/repos/x/y/check-runs/55"}]}
        if path.startswith("check-runs/55/annotations"):
            return [{"message": "Facebook posting (live): 2 due", "annotation_level": "notice"}]
        raise AssertionError(path)

    monkeypatch.setattr(robot_report, "gh", fake_gh)
    monkeypatch.setenv("FB_POSTING", "on")
    monkeypatch.setenv("HAS_FB_PAGE_TOKEN", "true")
    monkeypatch.delenv("EMAIL_SENDING", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_KEY", raising=False)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    robot_report.main()
    text = summary.read_text()
    assert "| Refresh good news | 670 | 0 | success | Facebook posting (live): 2 due |" in text
    assert "**Facebook posts:** on" in text and "test mode (set EMAIL_SENDING to on)" in text
    assert "RESEND_API_KEY" in text and "FB_PAGE_TOKEN (" not in text
    assert "DRY RUN email" in capsys.readouterr().out


@pytest.mark.skipif(not shutil.which("node"), reason="node isn't installed")
def test_notify_email_renders(tmp_path):
    """Runs the notify function's email code under Node (types stripped, the Supabase import and server left out)."""
    src = (ROOT / "supabase/functions/notify/index.ts").read_text()
    src = src.split("Deno.serve(")[0].replace('import { createClient } from "npm:@supabase/supabase-js@2.45.4";', "")
    src = src.replace("Deno.env.get", "((k: string) => undefined as string | undefined)")
    rows = [
        {"id": "1", "created_at": "2026-12-08T00:16:06Z", "section": "Good News", "title": "Ontario Girls Fall to Galion, 62-50",
         "summary": "word " * 120, "photo_url": "https://x/p.jpg", "link": None, "name": "Pat Smith", "email": "pat@example.com",
         "town": "Ontario", "status": "pending", "reviewed_by": None, "words": 120, "quality": None,
         "tone": "Sounds like a loss."},
        {"id": "2", "created_at": "2026-12-08T01:00:00Z", "section": "Good News", "title": "Bake sale & more",
         "summary": "Short one.", "photo_url": "", "link": None, "name": "Lee", "email": "lee@example.com", "town": None,
         "status": "pending", "reviewed_by": None, "words": 2, "quality": "Needs a real photo before it can go on the site.",
         "tone": None},
    ]
    test = tmp_path / "t.ts"
    test.write_text(src + f"\nconst out = email({json.dumps(rows)} as any);\nconsole.log(JSON.stringify(out));\n"
                    f"console.log(JSON.stringify(requestDraft({json.dumps(rows[1])} as any)));\n")
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(test)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out, draft = [json.loads(line) for line in r.stdout.strip().splitlines()]
    assert out["subject"] == "2 new posts on Sunny Mansfield (2 waiting for you)"
    assert "Sounds like a loss." in out["html"] and "Bake sale &amp; more" in out["html"]
    assert "mailto:lee%40example.com?subject=" in out["html"] and out["html"].count("Open the photo and write-up request") == 1
    assert draft["needs"] == 2 and "A real photo" in draft["body"] and "right now it's 2" in draft["body"]
