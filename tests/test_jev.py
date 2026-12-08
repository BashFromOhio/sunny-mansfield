"""Jev wiring (jev.py): Jev decides when it answered, the word lists decide when it didn't."""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build  # noqa: E402
import jev  # noqa: E402


def story(title, summary="", source="Richland Source", local=True, answer=None):
    s = {"title": title, "summary": summary, "source": source, "link": "https://example.com/x", "tags": [],
         "local": local, "date": datetime.now(timezone.utc)}
    if answer is not None:
        s["jev"] = answer
    return s


def said(good=0.95, bad=0.03, local=0.95, kind="story", section="good", conf=0.8):
    return {"good_news": good, "bad_news": bad, "local": local,
            "kind": {"choice": kind, "confidence": 0.9, "p": {kind: 0.9}},
            "section": {"choice": section, "confidence": conf, "p": {section: conf}}}


def test_word_list_backup_no_longer_trips_on_words_inside_words():
    # "meth" inside "something", "dies" inside "studies", "kill" inside "skills", "trial" inside "industrial"
    assert build.classify(story("Shelby seniors build something special: a brotherhood that wins")) is not None
    assert build.classify(story("Students show off their skills and win at the industrial arts fair")) is not None
    assert build.classify(story("OSU Mansfield honors grads in studies of nursing")) is not None
    assert build.classify(story("Two hurt in crash on Route 30")) is None


def test_jev_rescues_good_stories_the_words_would_drop():
    assert build.classify(story("Firefighters rescue family from house fire", answer=said())) == "good"
    assert build.classify(story("Ashland Elks selects Crestview's Rall as Teen of the Month", answer=said())) == "good"
    assert build.classify(story("Firefighters rescue family from house fire")) is None  # words alone: "fire"


def test_jev_catches_losses_the_words_let_through():
    loss = said(good=0.37, bad=0.71, section="sports")
    assert build.classify(story("Indian Valley tops Shelby to extend Canton Curse", answer=loss)) is None
    assert build.classify(story("Plant closure will cost 180 Mansfield jobs", answer=said(good=0.02, bad=0.97))) is None


def test_obituaries_stay_off_either_way():
    assert build.classify(story("Remembering a coach who touched thousands", answer=said(kind="obituary"))) is None
    assert build.classify(story("John Smith obituary", answer=said())) is None  # the words still catch it


def test_politics_and_adverts():
    assert build.classify(story("Levy backers rally downtown", answer=said(kind="politics"))) is None
    assert build.classify(story("Sponsored: best mattress deals", answer=said(kind="advert"))) is None
    # Words alone drop "voted"; Jev knows a readers' poll isn't politics.
    assert build.classify(story("Coney Island Diner voted best hot dog in Ohio", answer=said(section="biz"))) == "biz"


def test_jev_judges_whether_a_wide_search_story_is_local():
    wide = dict(source="Some Random Site", local=False)
    assert build.classify(story("Mansfield wins championship celebration", **wide, answer=said(local=0.1))) is None
    assert build.classify(story("Hottest ZIP codes in the state", **wide, answer=said(local=0.9))) == "good"
    # The named other-Mansfields list still rules them out
    assert build.classify(story("Mansfield, Texas honors teachers", **wide, answer=said(local=0.9))) is None
    # Without Jev, the place-name rules decide as before
    assert build.classify(story("Mansfield wins championship celebration", **wide)) is None


def test_jev_sorts_sections_and_falls_back_when_unsure():
    assert build.classify(story("Madison signs three to college", answer=said(section="sports"))) == "sports"
    unsure = said(section="seniors", conf=0.2)
    assert build.classify(story("New bakery grand opening downtown", answer=unsure)) == "biz"  # the section rules
    assert build.classify(story("Huge yard sale this weekend", answer=said(good=0.3, section="sales"))) == "sales"
    half_ad = said(section="sales")
    half_ad["kind"] = {"choice": "advert", "confidence": 0.57, "p": {"advert": 0.57, "story": 0.43}}
    assert build.classify(story("Multi-family yard sale on Lexington Ave", answer=half_ad)) == "sales"


def test_without_a_key_nothing_is_asked(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    assert jev.ask_many([1, 2], lambda x: {"x": x}, {}, "v") == [None, None]
    stories = [story("Kids plant a garden")]
    build.jev_check(stories)
    assert stories[0]["jev"] is None and build.classify(stories[0]) == "good"


def test_jev_only_feeds_need_an_answer():
    s = story("Bellville bandstand gets a fresh coat of paint", local=False, source="Google News")
    s["jev_only"] = True
    assert build.classify(s) is None
    s["jev"] = said(section="hoods")
    assert build.classify(s) == "hoods"


def test_new_post_alert_shows_jev_and_asks_for_whats_missing(tmp_path):
    """Runs the notify function's email code under Node with Jev's answers filled in."""
    import json
    import shutil
    import subprocess
    import pytest
    if not shutil.which("node"):
        pytest.skip("node isn't installed")
    root = Path(__file__).resolve().parent.parent
    src = (root / "supabase/functions/notify/index.ts").read_text()
    src = src.split("Deno.serve(")[0].replace('import { createClient } from "npm:@supabase/supabase-js@2.45.4";', "")
    src = src.replace("Deno.env.get", "((k: string) => undefined as string | undefined)")
    base = {"created_at": "2026-12-08T00:16:06Z", "section": "Good News", "photo_url": "https://x/p.jpg", "link": None,
            "name": "Pat Smith", "email": "pat@example.com", "town": "Ontario", "words": 80, "quality": None, "tone": None}
    rows = [
        {**base, "id": "1", "title": "Ontario Girls Fall to Galion", "summary": "word " * 80, "status": "approved",
         "reviewed_by": "verified",
         "jev": {"good": 0.3, "bad": 0.7, "writeup": 2.2, "missing": [], "photo": 0.9,
                 "pulled": "Jev thinks this reads like bad news or a loss"}},
        {**base, "id": "2", "title": "Formed Leadership Advisory", "summary": "word " * 60, "status": "pending",
         "reviewed_by": None, "jev": {"good": 0.5, "bad": 0.02, "writeup": 0.9, "missing": ["what", "why"], "photo": 0.1}},
    ]
    t = tmp_path / "t.ts"
    t.write_text(src + f"\nconst rows = {json.dumps(rows)} as any;\nconsole.log(JSON.stringify(email(rows)));\n"
                 "console.log(JSON.stringify(requestDraft(rows[1])));\n"
                 "console.log(JSON.stringify([pullReason(rows[0].jev), pullReason(rows[1].jev), pullReason(null),"
                 " pullReason({good: 0.9, bad: 0.05, writeup: 2.5, missing: [], photo: null})]));\n")
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(t)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out, draft, reasons = [json.loads(x) for x in r.stdout.strip().splitlines()]
    assert out["subject"] == "2 new posts on Sunny Mansfield (2 waiting for you)"
    assert "Taken off the site for your review" in out["html"] and "30% good news" in out["html"]
    assert "photo may be a logo, flyer or screenshot" in out["html"]
    assert out["html"].count("Open the photo and write-up request") == 1  # only the thin post with the fake photo
    assert "looks like a logo, flyer or screenshot" in draft["body"] and "Why it matters" in draft["body"]
    assert "What happened" in draft["body"] and draft["needs"] > 0
    assert reasons == ["Jev thinks this reads like bad news or a loss", None, None, None]  # 0.9 write-up isn't pulled; photos never are


def test_poll_write_ins_sorted_by_jev(monkeypatch, capsys):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import poll_weekly
    poll = {"q": "What would you like more of?", "options": ["Live music", "Parks"]}
    leads = [{"choice": "Something else", "note": "Ms. Jones at Woodland runs a free reading club, cover her!"},
             {"choice": "Something else", "note": "asdfgh"},
             {"choice": "Something else", "note": "A dog park downtown"}]
    kinds = ["lead", "junk", "idea"]
    monkeypatch.setattr(poll_weekly.jev, "ask_many",
                        lambda items, state_of, q, v: [{"kind": {"choice": k}} for k in kinds])
    monkeypatch.setattr(poll_weekly.jev, "save", lambda: None)
    sent = {}
    monkeypatch.setattr(poll_weekly.auto, "send_email", lambda to, subject, html, *a, **k: sent.update(html=html))
    monkeypatch.setattr(poll_weekly.auto, "owner_email", lambda cfg=None: "owner@example.com")
    cfg = {"site_url": "https://sunnymansfield.com", "site_name": "Sunny Mansfield"}
    result = {"total": 3, "counts": {"Live music": 1, "Parks": 2}}
    monkeypatch.setattr(poll_weekly.polls, "ranked", lambda r: [("Parks", 2, 67), ("Live music", 1, 33)])
    monkeypatch.setattr(poll_weekly.auto, "email_shell", lambda title, body, cfg=None: body)
    poll_weekly.email_owner(cfg, poll, result, "story queued", leads, check=False)
    html = sent["html"]
    assert "Story leads" in html and "reading club" in html and "New ideas" in html and "dog park" in html
    assert "asdfgh" not in html and "1 junk or rude notes left out" in html
    # Without Jev: the plain list, as before
    monkeypatch.setattr(poll_weekly.jev, "ask_many", lambda items, *a: [None] * len(items))
    poll_weekly.email_owner(cfg, poll, result, "story queued", leads, check=False)
    assert "asdfgh" in sent["html"] and "sorted by Jev" not in sent["html"]
