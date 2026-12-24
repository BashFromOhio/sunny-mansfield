"""Checks for the Facebook growth automations (tools/growth50.py, tools/growth_site.py and their hooks), no network."""
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import growth50 as g  # noqa: E402
import growth_site as gs  # noqa: E402


def test_switches(monkeypatch):
    assert g.parse_jobs("1,3, 5-7") == {1, 3, 5, 6, 7}
    assert g.parse_jobs("all") == set(g.NAMES)
    assert g.parse_jobs("4") == set()          # #4 was left out on purpose
    assert 4 not in g.NAMES and len(g.NAMES) == 49
    monkeypatch.setenv("GROWTH_JOBS", "all")
    assert g.enabled(9)
    monkeypatch.setenv("GROWTH_STOP", "on")
    assert not g.enabled(9)
    monkeypatch.delenv("GROWTH_STOP")
    monkeypatch.setenv("GROWTH_JOBS", "")
    assert not g.enabled(9)


def test_every_job_has_a_name():
    assert {n for n, _ in g.JOBS} <= set(g.NAMES)


def test_caption_checks():
    assert g.caption_problems("Share if you love Mansfield!")
    assert g.caption_problems("Tag 3 friends who need this")
    assert any("doubled" in p for p in g.caption_problems("We went to the the park"))
    assert not g.caption_problems("Had had a great day? Tell us about the park. ☀️")
    assert not g.caption_problems("A new playground opens Saturday at North Lake Park.")


def test_originality_needs_our_own_words():
    site = "https://sunnymansfield.com"
    assert not g.originality_problem("https://sunnymansfield.com/p/c-1.jpg", "Short", site)
    assert g.originality_problem("https://news.example.com/photo.jpg", "Short caption here", site)
    long = " ".join(["word"] * 45)
    assert not g.originality_problem("https://news.example.com/photo.jpg", long, site)


def test_photo_key_ignores_query_and_size():
    assert g.photo_key("https://x.com/a/pic.jpg?d=1") == g.photo_key("https://x.com/a/pic-1200x800.jpg")


def test_pace():
    hist = [("2026-11-25", 300), ("2026-12-23", 888)]
    per_day, days = g.pace(hist)
    assert per_day == 21.0 and days == int((10000 - 888) / 21 + 0.999)
    assert g.pace([("2026-12-23", 5)]) == (None, None)


class FakeLog:
    def __init__(self):
        self.ok, self.seen, self.error = True, set(), ""

    def has(self, k):
        return k in self.seen

    def add(self, k, kind):
        self.seen.add(k)


def make_run(monkeypatch, tmp_path, now, jobs="all"):
    monkeypatch.setenv("GROWTH_JOBS", jobs)
    monkeypatch.setenv("FB_POSTING", "on")
    monkeypatch.setenv("FB_PAGE_ID", "123")
    monkeypatch.setenv("FB_PAGE_TOKEN", "t")
    monkeypatch.setattr(g.auto.Log, "load", lambda self, kind: FakeLog())
    r = g.Run(tmp_path, now=now)
    calls = []

    def fake_graph(method, path, **params):
        calls.append((method, path, params))
        if path.endswith("/photos") and params.get("published") == "false":
            return {"id": f"ph{len(calls)}"}
        return {"id": f"post{len(calls)}"}
    r.graph = fake_graph
    monkeypatch.setattr("fb_post.post_photo", lambda page, token, url, text: (calls.append(("photo", url, text)) or {"post_id": "p1"}))
    return r, calls


def test_publish_adds_follow_line_and_respects_limits(monkeypatch, tmp_path):
    now = datetime(2027, 1, 4, 12, 0, tzinfo=g.auto.EASTERN)
    r, calls = make_run(monkeypatch, tmp_path, now)
    pid = r.publish(9, "k1", "Nice photo of the park", image="https://sunnymansfield.com/p/a.jpg")
    assert pid and g.FOLLOW_LINE in calls[-1][2]
    # within an hour: held back (#47)
    assert r.publish(9, "k2", "Another one", image="https://sunnymansfield.com/p/b.jpg") == ""
    # same photo a day later: held back (#44)
    r.now = now + timedelta(days=1)
    assert r.publish(9, "k3", "Same photo again", image="https://sunnymansfield.com/p/a.jpg") == ""
    # never twice for the same key
    assert r.publish(9, "k1", "Nice photo of the park", image="https://sunnymansfield.com/p/c.jpg") == ""


def test_publish_dry_run_when_job_off(monkeypatch, tmp_path):
    now = datetime(2027, 1, 4, 12, 0, tzinfo=g.auto.EASTERN)
    r, calls = make_run(monkeypatch, tmp_path, now, jobs="1")
    assert r.publish(9, "k1", "A question?") == "" and not calls


def test_album_posts_photos_then_feed(monkeypatch, tmp_path):
    now = datetime(2027, 1, 3, 16, 30, tzinfo=g.auto.EASTERN)
    r, calls = make_run(monkeypatch, tmp_path, now)
    pid = r.publish(24, "a", "This week in pictures", album=[f"https://sunnymansfield.com/p/{i}.jpg" for i in range(4)])
    assert pid
    assert [c[1] for c in calls].count("123/photos") == 4 and calls[-1][1] == "123/feed"
    assert "attached_media[3]" in calls[-1][2]


def test_question_finder_and_giveaway(monkeypatch, tmp_path):
    now = datetime(2027, 1, 4, 12, 5, tzinfo=g.auto.EASTERN)
    r, _ = make_run(monkeypatch, tmp_path, now)
    r._posts = {3: [{"id": "p1", "message": "x"}]}
    comments = [{"id": "c1", "message": "Where is this?", "from": {"id": "9", "name": "Ann"}},
                {"id": "c2", "message": "Love it", "from": {"id": "8", "name": "Bo"}},
                {"id": "c3", "message": "What time does it start?", "from": {"id": "7", "name": "Cy"},
                 "comments": {"data": [{"from": {"id": "123"}}]}}]
    r.comments = lambda pid, limit=200: comments
    sent = []
    monkeypatch.setattr(r, "email", lambda n, subj, html: sent.append((n, subj, html)) or True)
    g.question_finder(r)
    assert len(sent) == 1 and "Ann" in sent[0][2] and "Cy" not in sent[0][2]
    monkeypatch.setenv("GIVEAWAY_POST", "p1")
    g.giveaway_picker(r)
    g.giveaway_picker(r)
    assert sum(1 for s in sent if s[0] == 22) == 1


def test_prime_schedule(monkeypatch):
    import fb_post
    monkeypatch.setenv("GROWTH_JOBS", "2,8")
    day = datetime(2027, 1, 5, 14, 0, tzinfo=timezone.utc)
    entries = [(day, "sunny2-c-a", "A new mural", "good"), (day + timedelta(hours=1), "sunny2-c-b", "Tonight: concert", "good"),
               (day + timedelta(hours=2), "sunny2-c-c", "State champs!", "sports"), (day + timedelta(hours=3), "sunny2-c-d", "Bake sale", "good"),
               (day + timedelta(hours=4), "sunny2-c-e", "Third story", "good")]
    out = fb_post.prime_schedule(entries)
    assert set(out) == {"sunny2-c-a", "sunny2-c-d"}
    assert out["sunny2-c-a"].astimezone(fb_post.EASTERN).hour == 19


def test_growth_touch(monkeypatch):
    import fb_post
    monkeypatch.setenv("GROWTH_JOBS", "3,7,15,46")
    item = {"kind": "photo", "link": "https://sunnymansfield.com/p/c-1.jpg", "text": "A story\n\n#SunnyMansfield #RichlandCounty",
            "gallery": ["https://sunnymansfield.com/a.jpg", "https://sunnymansfield.com/b.jpg", "https://sunnymansfield.com/c.jpg"]}
    text, album, problems = fb_post.growth_touch(item, "https://sunnymansfield.com")
    assert text.index(g.FOLLOW_LINE) < text.index("#SunnyMansfield") and album[0] == item["link"] and len(album) == 4 and not problems
    monkeypatch.setenv("GROWTH_JOBS", "")
    assert fb_post.growth_touch(item, "https://sunnymansfield.com") == (item["text"], None, [])


def test_share_links_get_tagged():
    html = '<a href="https://www.facebook.com/sharer/sharer.php?u=https%3A%2F%2Fsunnymansfield.com%2Fs%2Fab.html">'
    out = gs.tag_share_links(html)
    assert "utm_source%3Dfacebook" in out and gs.tag_share_links(out) == out


def test_special_poll_week():
    import polls
    P = {"live": True, "start": "2026-12-07", "questions": [{"q": "A", "options": ["x"]}, {"q": "B", "options": ["y"]}],
         "special": {"2026-12-14": {"q": "Who next?", "options": ["Ann", "Bo"]}}}
    assert polls.poll_for(P, date(2026, 12, 14))["q"] == "Who next?"
    assert polls.poll_for(P, date(2026, 12, 21))["q"] == "A"  # the usual list carries on (week 3 of 2 questions)


def test_data_files_are_valid():
    here = Path(__file__).resolve().parent.parent / "growth"
    for name in ("questions.json", "seasonal.json", "groups.json"):
        data = json.loads((here / name).read_text())
        assert data
    for q in json.loads((here / "questions.json").read_text())["questions"]:
        assert not g.caption_problems(q), q
    for p in json.loads((here / "seasonal.json").read_text())["posts"]:
        assert not g.caption_problems(p["text"]), p
