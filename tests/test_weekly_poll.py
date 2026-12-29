"""Unit checks for the weekly community poll: rotation, tallies, write-up, Facebook text, newsletter block (no network)."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import polls  # noqa: E402
import roundup_to_beehiiv  # noqa: E402

P = {"live": True, "start": "2026-12-07", "questions": [
    {"q": "What should Mansfield have more of?", "options": ["Food", "Parks"], "other": "Something else", "why": "Because."},
    {"q": "Best night out?", "options": ["Bowling", "Theater"]}]}
CFG = {"site_url": "https://sunnymansfield.com", "supabase_url": "https://x.supabase.co", "supabase_anon_key": "k", "site_name": "Sunny Mansfield"}


def test_rotation_and_weeks():
    assert polls.current(P, date(2026, 12, 6)) is None  # before the first Monday
    p = polls.current(P, date(2026, 12, 13))  # Sunday still belongs to the week of Dec 7
    assert p["id"] == "2026-12-07" and p["n"] == 1 and p["choices"][-1] == "Something else"
    assert polls.current(P, date(2026, 12, 14))["q"] == "Best night out?"
    assert polls.current(P, date(2026, 12, 21))["id"] == "2026-12-21" and polls.current(P, date(2026, 12, 21))["n"] == 3
    assert polls.current(P, date(2026, 12, 21))["q"] == P["questions"][0]["q"]  # starts over
    assert [x["id"] for x in polls.finished(P, date(2026, 12, 22))] == ["2026-12-14", "2026-12-07"]
    assert polls.load(Path("/nonexistent")) is None


def test_tally_folds_unknown_answers_into_other():
    p = polls.current(P, date(2026, 12, 8))
    r = polls.tally(p, [{"choice": "Food", "votes": 6}, {"choice": "Parks", "votes": 3}, {"choice": "<b>spam</b>", "votes": 1}])
    assert r["counts"] == {"Food": 6, "Parks": 3, "Something else": 1} and r["total"] == 10
    assert polls.ranked(r)[0] == ("Food", 6, 60)
    q2 = polls.current(P, date(2026, 12, 15))
    assert polls.tally(q2, [{"choice": "junk", "votes": 4}])["total"] == 0  # no "other": unknown answers are dropped


def test_write_up_meets_the_standard():
    p = polls.current(P, date(2026, 12, 8))
    r = polls.tally(p, [{"choice": "Food", "votes": 12}, {"choice": "Parks", "votes": 8}])
    title, text = polls.write_up(p, r)
    assert '"Food"' in title and len(title) <= 200
    assert len(text.split()) >= 50 and "60%" in text and "20 neighbors" in text


def test_facebook_and_home_and_newsletter():
    p = polls.current(P, date(2026, 12, 15))
    last = polls.tally(polls.current(P, date(2026, 12, 8)), [{"choice": "Parks", "votes": 12}])
    m = polls.fb_message(p, last)
    assert m.startswith("📊 This week's Sunny Mansfield poll: Best night out?") and "Top pick: Parks (100%)" in m
    h = polls.home_box(CFG, P, [last], date(2026, 12, 15))
    assert "poll.html?pick=Bowling#vote" in h and "Tap an answer to vote" in h
    assert "Parks</b> won with 100%" in h
    few = polls.tally(polls.current(P, date(2026, 12, 8)), [{"choice": "Parks", "votes": 1}])
    assert "won with" not in polls.home_box(CFG, P, [few], date(2026, 12, 15))  # "100% of 1 votes" stays off the front page
    assert "last" not in polls.roundup_block(P, [few], date(2026, 12, 15))
    assert polls.home_box(CFG, None, [], date(2026, 12, 15)) == ""
    b = polls.roundup_block(P, [last], date(2026, 12, 20))  # Sunday: shows the question that opens Monday
    assert b["q"] == P["questions"][0]["q"] and b["opens"] == "2026-12-21" and b["last"]["top"] == "Parks"
    r = {"date": "2026-12-20", "items": [], "poll": b}
    _, _, html = roundup_to_beehiiv.build({"site_url": "https://sunnymansfield.com"}, r)
    assert "Weekly poll" in html and "December 27" in html and "Top pick: <b>Parks</b>" in html


def test_page_and_menu():
    inner, script = polls.page(CFG, P, [], date(2026, 12, 8))
    assert 'id="pl-form"' in inner and "Something else" in inner and "rpc('poll_vote'" in script
    nav = [("Community", [("pets.html", "Adopt-a-Paw")])]
    polls.add_to_menu(P, nav)
    polls.add_to_menu(P, nav)
    assert nav[0][1][0] == polls.MENU and len(nav[0][1]) == 2


def test_facebook_switch_off(capsys):
    import poll_weekly
    from datetime import datetime
    poll_weekly.post_facebook({**P, "facebook": False}, [], datetime(2026, 12, 14, 10), True, True)
    assert "posts are off" in capsys.readouterr().out
