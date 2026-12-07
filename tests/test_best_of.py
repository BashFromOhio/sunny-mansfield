"""Unit checks for Best of Mansfield voting: phases, the page and the Facebook posts (no network)."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import bestof  # noqa: E402
import bestof_post  # noqa: E402

C = {"live": True, "id": "t", "title": "Best of Mansfield 2027", "nominate_from": "2027-05-03", "nominate_until": "2027-05-23",
     "vote_until": "2027-06-13", "categories": ["Best Coffee", "Best Pizza"]}
CFG = {"site_url": "https://sunnymansfield.com", "supabase_url": "https://x.supabase.co", "supabase_anon_key": "k", "best_of": C}


def test_phases():
    assert bestof.phase(C, date(2027, 5, 1)) == "soon"
    assert bestof.phase(C, date(2027, 5, 23)) == "nominate"
    assert bestof.phase(C, date(2027, 6, 1)) == "vote"
    assert bestof.phase(C, date(2027, 6, 14)) == "winners"
    assert bestof.contest({"best_of": dict(C, live=False)}) is None


def test_page_has_forms_only_when_nominating():
    inner, script = bestof.page(CFG, C, date(2027, 5, 10))
    assert 'id="bom-nom"' in inner and "Best Pizza" in inner and "functions.invoke('bestof'" in script
    inner, _ = bestof.page(CFG, C, date(2027, 6, 1))
    assert 'id="bom-nom"' not in inner


def test_menu_entry_only_while_live():
    nav = [("Community", [("pets.html", "Adopt-a-Paw")])]
    bestof.add_to_menu({"best_of": dict(C, live=False)}, nav)
    assert nav[0][1][0][0] == "pets.html"
    bestof.add_to_menu(CFG, nav)
    bestof.add_to_menu(CFG, nav)
    assert nav[0][1][0] == ("best-of.html", "Best of Mansfield") and len(nav[0][1]) == 2


def test_facebook_messages():
    by = {"Best Coffee": [{"name": "Bean There", "votes": 9}, {"name": "Brew Crew", "votes": 7}], "Best Pizza": [{"name": "Pie Guys", "votes": 3}]}
    m = bestof_post.message(C, by)
    assert "Best Coffee: Bean There, with Brew Crew close behind" in m and "June 13" in m
    w = bestof_post.message(C, by, winners=True)
    assert "Best Pizza: Pie Guys" in w and "winners" in w
