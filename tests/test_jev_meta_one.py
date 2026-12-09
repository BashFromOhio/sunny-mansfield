"""Jev + Meta One additions: AdSense quality pass, events from neighbor stories, share-score file, the daily reel's
link pick, the morning email's invite list and the weekly Jev-vs-reads check."""
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import build  # noqa: E402
import daily_stats  # noqa: E402
import insights  # noqa: E402
import make_reel  # noqa: E402

POSTED = datetime(2026, 12, 8, 15, tzinfo=timezone.utc)


def neighbor(title, body="", **kw):
    return {"id": kw.pop("id", "abcdef1234"), "title": title, "summary": body[:400], "body": [body], "image": "https://x/p.jpg",
            "section": "good", "community": True, "date": POSTED, "source": "A neighbor", "town": "Mansfield", **kw}


def test_substance_and_event_come_back_from_jev(monkeypatch):
    a = {"share": {"score": 1.0}, "substance": {"score": 0.4}, "event": 0.9}
    monkeypatch.setattr(insights.jev, "ask_many", lambda items, *x: [a] * len(items))
    s = neighbor("Toy drive Saturday", "word " * 200)
    insights.add([s])
    assert s["substance"] == 0.4 and s["event"] == 0.9 and insights.thin(s)


def test_jev_sees_the_whole_neighbor_story():
    s = neighbor("Long one", "word " * 600)
    st = insights.state(s)
    assert st["words"] == 600 and len(st["text"]) == 1500


def test_thin_pages_stay_off_google():
    s = neighbor("Plenty of words", "word " * 200)
    assert build.indexable(s)
    s["substance"] = 0.5
    assert not build.indexable(s)
    s["substance"] = 1.5
    assert build.indexable(s)


def test_event_day():
    today = date(2026, 12, 9)
    assert insights.event_day("Join us Saturday, Dec. 12 at the park", POSTED, today) == date(2026, 12, 12)
    assert insights.event_day("Toy drive on January 9th", POSTED, today) == date(2027, 1, 9)
    assert insights.event_day("Come out 12/19 from 2-4", POSTED, today) == date(2026, 12, 19)
    assert insights.event_day("It happened on December 1", POSTED, today) is None
    assert insights.event_day("No dates here at all", POSTED, today) is None
    assert insights.event_day("Feb 30 is not real", POSTED, today) is None


def test_story_events():
    today = date(2026, 12, 9)
    ev = neighbor("Toy drive at Ocie Hill", "Bring a toy on December 12 to the center.", event=0.9)
    recap = neighbor("Great toy drive", "We collected 300 toys on December 12.", event=0.2, id="bbbbbbbbbb")
    flyer = {"title": "Cookie swap", "day": None, "date": POSTED}
    dup = neighbor("Cookie swap!", "On December 13.", event=0.95, id="cccccccccc")
    got = insights.story_events([ev, recap, dup], [flyer], today)
    assert [g["title"] for g in got] == ["Toy drive at Ocie Hill"]
    assert got[0]["day"].date() == date(2026, 12, 12) and got[0]["id"].startswith("j") and got[0]["story"] is ev


def test_event_page_from_a_story_links_back():
    cfg = json.loads((ROOT / "config.json").read_text())
    s = neighbor("Toy drive", "Bring a toy on December 12.")
    f = {"id": "jabc", "title": "Toy drive", "summary": "Bring a toy", "image": "https://x/p.jpg", "story": s,
         "link": build.page_url(cfg, s), "day": datetime(2026, 12, 12, tzinfo=timezone.utc), "town": "Mansfield", "date": POSTED}
    html = build.render_event_page(cfg, f, [f], [])
    assert "Read the story" in html and "a neighbor&#x27;s story" in html and "nofollow ugc" not in html.split("Read the story")[0][-200:]


def test_share_scores_file():
    s = neighbor("Big win", share=2.4)
    news = {"title": "No id", "share": 1.0, "date": POSTED}
    got = insights.share_scores([s, news], lambda x: f"https://sunnymansfield.com/s/{x['id']}.html")
    assert got == {"/s/abcdef1234.html": {"share": 2.4, "title": "Big win", "community": True, "date": "2026-12-08"}}


def test_daily_reel_leads_with_the_most_shareable(tmp_path):
    (tmp_path / "share-scores.json").write_text(json.dumps({"/s/b.html": {"share": 2.5}, "/s/a.html": {"share": 1.0}}))
    stories = [{"url": "https://sunnymansfield.com/s/a.html", "views": 90}, {"url": "https://sunnymansfield.com/s/b.html", "views": 10},
               {"url": "https://sunnymansfield.com/s/c.html", "views": 50}]
    assert [s["url"][-6:] for s in make_reel.by_share(stories, tmp_path)] == ["b.html", "a.html", "c.html"]
    plain = [{"url": "u1", "views": 5}, {"url": "u2", "views": 3}]
    assert make_reel.by_share(plain, tmp_path / "missing") == plain


def test_invite_list_matches_posts_to_strong_stories():
    scores = {"/s/aa.html": {"share": 2.6, "title": "Mansfield's Own Myles Bradley Heisman Nominee"},
              "/s/bb.html": {"share": 1.2, "title": "Council meeting recap tonight"},
              "/s/cc.html": {"share": 2.1, "title": "Toy drive fills the truck"}}
    posts = [{"message": "MANSFIELD'S OWN MYLES BRADLEY HEISMAN NOMINEE! Read more", "permalink_url": "https://fb/1"},
             {"message": "Council meeting recap tonight", "permalink_url": "https://fb/2"},
             {"name": "Neighbors did it https://sunnymansfield.com/s/cc.html", "link": "https://fb/3"}]
    got = daily_stats.match_posts(posts, scores)
    assert [(t[:8], link) for t, _, link in got] == [("Mansfiel", "https://fb/1"), ("Toy driv", "https://fb/3")]


def test_invite_section_in_email():
    snap = {"date": "2026-12-08", "invite": [("Big win", 2.6, "https://fb/1")]}
    _, html = daily_stats.build_email({"site_url": "https://sunnymansfield.com"}, snap, {})
    assert "Invite people who reacted" in html and "https://fb/1" in html


def test_agreement():
    good = [(s, s * 100 + 5) for s in [0.5, 0.8, 1.0, 1.2, 1.5, 1.9, 2.2, 2.6]]
    got = insights.agreement(good)
    assert got["n"] == 8 and got["rho"] == 1.0 and got["top"] > got["rest"]
    assert insights.agreement([(1, 2)] * 3) == {"n": 3}
