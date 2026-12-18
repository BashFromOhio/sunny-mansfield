"""Smoke tests on a freshly built site. GitHub Actions runs these after the build and before deploying,
so a broken build never replaces the live site. Run locally: python3 build.py --sample --out site && pytest -q tests"""
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

SITE = Path(os.environ.get("SITE_DIR", Path(__file__).resolve().parent.parent / "site"))
PAGES = ["index.html", "admin.html", "submit.html", "about.html", "advertise.html", "events.html", "shop.html", "404.html"]


def test_site_was_built():
    assert SITE.is_dir(), f"no built site at {SITE}; run build.py first"


@pytest.mark.parametrize("page", PAGES)
def test_key_pages_exist_and_look_whole(page):
    html = (SITE / page).read_text()
    assert len(html) > 2000, f"{page} is suspiciously small"
    assert "</html>" in html and "<title>" in html, f"{page} looks cut off"


def test_front_page_has_stories():
    html = (SITE / "index.html").read_text()
    assert html.count("/s/") >= 3, "front page links to fewer than 3 stories"


def test_feed_is_valid_xml():
    root = ET.parse(SITE / "feed.xml").getroot()
    assert len(root.findall(".//item")) >= 3


def test_health_report():
    h = json.loads((SITE / "health.json").read_text())
    assert h["stories"] >= 3


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
@pytest.mark.parametrize("page", ["index.html", "admin.html", "submit.html"])
def test_inline_scripts_parse(page, tmp_path):
    """A typo in build.py's JavaScript breaks buttons without breaking the build. Catch it here."""
    html = (SITE / page).read_text()
    for i, js in enumerate(re.findall(r"<script>(.*?)</script>", html, re.S)):
        f = tmp_path / f"{i}.js"
        f.write_text(js)
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, f"{page} script {i}: {r.stderr[:300]}"


def test_live_style_rows_build(monkeypatch):
    """The sample build skips old listings, so feed load_submissions a fresh live-style row of each common kind."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import build as b
    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
    base = {"id": "00000000-0000-0000-0000-000000000001", "when": now, "title": "Test post", "summary": "Line one.\nLine two.",
            "photo": "https://example.com/a.jpg https://example.com/b.jpg", "link": "", "name": "Tester", "role": "",
            "business": "", "town": "Mansfield", "event_date": "", "price": "", "given_at": ""}
    rows = [dict(base, section=s) for s in ("Good News", "Free Stuff", "Event Flyer", "Business Spotlight")]
    rows.append(dict(base, section="Free Stuff", id="00000000-0000-0000-0000-000000000002", given_at=now))
    monkeypatch.setattr(b, "fetch_published", lambda cfg: rows)
    cfg = json.loads((Path(b.HERE) / "config.json").read_text())
    got = b.load_submissions(cfg, False)
    assert len(got["listings"]) == 2 and got["listings"][-1]["given"]
    assert got["stories"]


def test_shop_local_page():
    """Shop Local lists products, and every Buy button goes to a shop, never back to our own site."""
    html = (SITE / "shop.html").read_text()
    assert html.count('class="sl-card') >= 4, "Shop Local shows fewer than 4 products"
    for url in re.findall(r'<a class="btn sm solid" href="([^"]+)"', html):
        assert url.startswith("https://") and "sunnymansfield" not in url, url


def test_shop_links_prefer_collab_links():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import build as b
    shop = {"store_url": "https://example.com", "collab_url": "https://collabs.example/shop",
            "collab_links": {"a": "https://collabs.example/a"}, "link_params": "ref=sunny"}
    assert b.shop_link(shop, "a") == ("https://collabs.example/a", True)
    assert b.shop_link(shop, "b") == ("https://example.com/products/b?ref=sunny", True)
    assert b.shop_link(shop) == ("https://collabs.example/shop", True)
    assert b.shop_link({"store_url": "https://example.com"}, "b") == ("https://example.com/products/b", False)


def test_no_ads_on_thin_or_form_pages():
    """AdSense: no ads on noindex pages (other outlets' previews, empty sections) or on forms and legal pages."""
    forms = {"submit.html", "contact.html", "privacy.html", "terms.html", "rules.html", "admin.html", "404.html"}
    for p in SITE.rglob("*.html"):
        if p.name == "artifact.html" or p.parent.name == "newsletter":
            continue
        t = p.read_text()
        if p.name in forms or re.search(r'name="robots" content="noindex', t):
            assert "adsbygoogle.js" not in t, f"{p.relative_to(SITE)} carries the AdSense script"


def test_no_example_businesses_in_sitemap():
    assert "example" not in (SITE / "sitemap.xml").read_text().lower()


def test_scent_of_the_day_rotates_through_real_products():
    """One in-stock scent a day, candle and melt of the same scent grouped, a different scent the next day."""
    import datetime
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import build as b
    shop = {"name": "S", "slug": "s", "featured": True, "store_url": "https://example.com", "products": [
        {"title": "Caramel Apple", "handle": "ca", "kind": "candle", "size": "6 oz", "price": "24.98", "available": True, "image": ""},
        {"title": "Caramel Apple Wax Melt", "handle": "cam", "kind": "melt", "size": "", "price": "10.00", "available": True, "image": ""},
        {"title": "Lavender", "handle": "lav", "kind": "candle", "size": "11 oz", "price": "34.98", "available": True, "image": ""},
        {"title": "Sold Out Scent", "handle": "so", "kind": "candle", "size": "", "price": "20", "available": False, "image": ""}]}
    d = datetime.date(2026, 12, 1)
    a, c = b.scent_of_the_day([shop], d), b.scent_of_the_day([shop], d + datetime.timedelta(days=1))
    assert a["count"] == 2 and a["name"] != c["name"]
    ca = a if a["name"] == "Caramel Apple" else c
    assert [p["handle"] for p in ca["items"]] == ["ca", "cam"]
    assert ca["url"] == "https://example.com/products/ca"


def test_shop_page_has_scent_of_the_day():
    assert 'id="scent-of-the-day"' in (SITE / "shop.html").read_text()


def test_new_series_slots_never_post_days_before_they_started():
    """A new daily slot must not back-fill the days before its launch (an RSS Zap would post them all at once)."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import posts
    assert posts.SERIES_START["scent"] == "2026-12-01"
    feed = (SITE / "series.xml").read_text()
    assert "sunny-series-scent-2026-11-" not in feed and "sunny-series-shopcall-2026-11-" not in feed


def test_birthday_shout_out_photo_and_cash_app():
    """A shout-out can carry a photo and a Cash App gift link; the form has both fields."""
    page = (SITE / "birthdays.html").read_text()
    assert 'name="cashtag"' in page and 'name="photo"' in page
    if json.loads((SITE / "health.json").read_text()).get("sample"):  # the sample shout-out only exists in --sample builds
        assert 'class="bday-photo"' in page and 'href="https://cash.app/$SampleMaya"' in page


def test_cashtag_link_only_accepts_real_cashtags():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import build
    assert build.CASHTAG_LINK.match("https://cash.app/$Jake_99")
    for bad in ("https://cash.app/$123", "https://cash.app/$a b", "javascript:alert(1)", "https://cash.app/$" + "x" * 21):
        assert not build.CASHTAG_LINK.match(bad)


def test_push_alert_files():
    """Get alerts: the service worker, the web app manifest (needed for iPhone alerts) and the alert list."""
    cfg = json.loads((SITE.parent / "config.json").read_text()) if (SITE.parent / "config.json").exists() else {}
    if not cfg.get("push_public_key"):
        pytest.skip("alerts are off (no push_public_key)")
    sw = (SITE / "sw.js").read_text()
    assert "addEventListener('push'" in sw and "notificationclick" in sw
    m = json.loads((SITE / "manifest.webmanifest").read_text())
    assert m["display"] == "standalone" and any(i["sizes"] == "192x192" for i in m["icons"])
    items = json.loads((SITE / "push.json").read_text())["items"]
    assert all(x["id"] and x["title"] and x["url"].startswith("http") for x in items)
    html = (SITE / "index.html").read_text()
    assert 'rel="manifest"' in html and "data-push" in html and 'id="pushask"' in html


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_service_worker_parses():
    if not (SITE / "sw.js").exists():
        pytest.skip("alerts are off")
    r = subprocess.run(["node", "--check", str(SITE / "sw.js")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[:300]


def test_shout_outs_tab():
    """Shout-Outs is a menu tab with categories; birthdays keep their own page and form; no orange banner up top."""
    home = (SITE / "index.html").read_text()
    assert 'href="/shoutouts.html"' in home or "shoutouts.html" in home
    assert "adbanner promo hot" not in home
    page = (SITE / "shoutouts.html").read_text()
    assert 'data-section="Shout-Out"' in page and "birthdays.html#form" in page
    assert (SITE / "birthdays.html").exists()


def test_shout_out_facebook_post_once_per_shout_out():
    import datetime
    """Each fresh shout-out gets one feed item with a fixed guid at 10 a.m.; old ones don't post."""
    import tempfile
    from zoneinfo import ZoneInfo
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import posts
    now = datetime.datetime(2026, 12, 2, 11, 0, tzinfo=ZoneInfo("America/New_York"))
    xs = [{"id": "a", "cat": "thanks", "name": "Nurse Kelly", "message": "Thank you!", "by": "Jen", "date": now - datetime.timedelta(days=1), "image": None},
          {"id": "b", "cat": "memory", "name": "Old", "message": "", "by": "", "date": now - datetime.timedelta(days=9), "image": None}]
    with tempfile.TemporaryDirectory() as d:
        items = posts.shoutout_items({"site_url": "https://example.com"}, xs, Path(d), "example.com", now)
    assert len(items) == 1 and "sunny-shoutout-a" in items[0][1] and items[0][0].hour == 10


def test_main_menu_groups_every_page_link():
    """The main menu has five top items; every section page is still one tap away in a drop-down."""
    home = (SITE / "index.html").read_text()
    nav = home.split('class="navbar"', 1)[1].split("</header>", 1)[0]
    for page in ["events.html", "sports.html", "students.html", "watch.html", "shoutouts.html", "businesses.html",
                 "shop.html", "jobs.html", "homes.html", "free.html", "pets.html", "fundraisers.html"]:
        assert f'/{page}"' in nav, page
    assert nav.count('class="navdrop') == 3


def test_other_mansfields_and_junk_sources_are_left_out():
    import build
    story = lambda title, source, local=False: {"title": title, "summary": "", "source": source, "local": local,
                                                "tags": [], "link": "https://example.com/a"}
    # A junk score site posting Marshfield vs Mansfield (Massachusetts) football, the story Bash flagged.
    assert build.classify(story("Marshfield vs Mansfield Football Live Updates, Score Championship Game", "Cochrane Eagle")) is None
    # A bare "Mansfield" from an outlet that isn't in Ohio doesn't count; from an Ohio outlet it does.
    assert build.classify(story("Mansfield wins championship celebration", "Some Random Site")) is None
    assert build.classify(story("Mansfield wins championship celebration", "WMFD")) is not None
    assert build.classify(story("Mansfield, Ohio teen wins award", "Yahoo")) is not None


def test_quality_standard_needs_photo_and_write_up():
    """No story, pasted link or business spotlight shows without a real photo and a proper write-up (Dec 2026)."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import build
    long = " ".join(["word"] * build.MIN_POST_WORDS)
    assert build.meets_standard({"community": True, "image": "https://x/p.jpg", "summary": long})
    assert not build.meets_standard({"community": True, "image": None, "summary": long})
    assert not build.meets_standard({"community": True, "image": "https://x/p.jpg", "summary": "The 101 Tea Company"})
    assert not build.meets_standard({"picked": True, "image": None, "summary": long})
    assert not build.meets_standard({"picked": True, "image": "https://x/p.jpg", "summary": "The 101 Tea Company"})
    stories, spots = build.enforce_standard([], [{"name": "Tea", "what": "Tea.", "image": "https://x/p.jpg"},
                                                 {"name": "Diner", "what": long, "image": "https://x/d.jpg"}])
    assert [b["name"] for b in spots] == ["Diner"]


def test_own_site_photo_is_read_from_the_checkout(tmp_path):
    """A just-merged photo isn't on the live site yet during the build, so the Facebook card must not fetch it."""
    import posts
    sample = next((posts.HERE / "assets" / "sample").glob("*.jpg"))
    rel = sample.relative_to(posts.HERE).as_posix()
    assert posts.own_asset(f"https://sunnymansfield.com/{rel}") == sample.resolve()
    assert posts.own_asset(rel) == sample.resolve()
    assert posts.own_asset("https://sunnymansfield.com/assets/../build.py") is None
    assert posts.own_asset(f"https://example.com/{rel}") is None
    assert posts.load_photo(f"https://sunnymansfield.com/{rel}", "test") is not None


def test_someone_you_should_know_feature():
    """The profile series has its own page, a front page shelf, a link back from each profile and a Nominate path."""
    page = (SITE / "someone-you-should-know.html").read_text()
    assert "Someone You Should Know" in page and "submit.html#nominate" in page
    front = (SITE / "index.html").read_text()
    assert 'id="sysk"' in front and "someone-you-should-know.html" in front
    assert 'id="nominate"' in (SITE / "submit.html").read_text()
    profiles = [p for p in (SITE / "s").glob("*.html") if "Part of our" in p.read_text()]
    assert profiles, "no profile page links back to the series"


def test_sysk_matching():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import build as b
    ok = {"community": True, "section": "good", "title": "Someone You Should Know: Stan Jefferson"}
    assert b.is_sysk(ok) and b.sysk_who(ok) == "Stan Jefferson"
    assert b.is_sysk({**ok, "title": "SOMEONE YOU SHOULD KNOW \u2014 Dan Lew"})
    assert not b.is_sysk({**ok, "community": False})  # a news-feed headline never joins the series
    assert not b.is_sysk({**ok, "title": "Five Local Teachers Win Classroom Grants"})
