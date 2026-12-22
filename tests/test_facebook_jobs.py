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


def _video_feed(tmp_path, when):
    from email.utils import format_datetime
    (tmp_path / "videos.xml").write_text(
        '<?xml version="1.0"?><rss><channel><item><title>Myles Bradley</title>'
        '<link>https://www.facebook.com/watch/?v=123</link><guid>sunny-video-v-abc</guid>'
        f'<pubDate>{format_datetime(when)}</pubDate><description>Mansfield\'s Myles Bradley is an All-American</description>'
        '</item></channel></rss>')


def test_video_share_posts_once(monkeypatch, tmp_path):
    """A shared Facebook reel never comes back from /posts, so only automation_log stops a repeat (Dec 11 2026)."""
    import fb_post
    from datetime import datetime, timedelta, timezone
    _video_feed(tmp_path, datetime.now(timezone.utc) - timedelta(minutes=10))
    store, posts = set(), []

    class FakeLog:
        def __init__(self): self.ok, self.error = True, ""
        def load(self, kind): return self
        def has(self, k): return k in store
        def add(self, k, kind): store.add(k)

    def fake_graph(method, path, token, **params):
        if method == "POST":
            posts.append(params)
            return {"id": "p_1"}
        return {"data": []}  # the Page never shows the shared reel

    monkeypatch.setattr(fb_post, "graph", fake_graph)
    monkeypatch.setattr(fb_post.auto, "Log", FakeLog)
    monkeypatch.setattr(fb_post.time, "sleep", lambda s: None)
    monkeypatch.setenv("FB_POSTING", "on")
    monkeypatch.setenv("FB_PAGE_ID", "p")
    monkeypatch.setenv("FB_PAGE_TOKEN", "t")
    for _ in range(3):
        assert fb_post.main(str(tmp_path)) == 0
    assert len(posts) == 1


def test_video_share_waits_without_log(monkeypatch, tmp_path):
    import fb_post
    from datetime import datetime, timedelta, timezone
    _video_feed(tmp_path, datetime.now(timezone.utc) - timedelta(minutes=10))
    posts = []

    class BrokenLog:
        def __init__(self): self.ok, self.error = False, "no key"
        def load(self, kind): return self
        def has(self, k): return False
        def add(self, k, kind): raise RuntimeError("no key")

    monkeypatch.setattr(fb_post, "graph", lambda m, p, t, **kw: posts.append(kw) if m == "POST" else {"data": []})
    monkeypatch.setattr(fb_post.auto, "Log", BrokenLog)
    monkeypatch.setenv("FB_POSTING", "on")
    monkeypatch.setenv("FB_PAGE_ID", "p")
    monkeypatch.setenv("FB_PAGE_TOKEN", "t")
    assert fb_post.main(str(tmp_path)) == 0
    assert posts == []


def test_spotlight_replies_once_and_skip_page(monkeypatch):
    import fb_spotlight_replies as sr
    assert sr.is_spotlight("Business spotlight: Doc's Deli") and sr.is_spotlight("https://sunnymansfield.com/b/docs.html")
    assert sr.is_spotlight("She Did It\nhttps://sunnymansfield.com/s/x.html?utm_source=facebook&utm_medium=social&utm_campaign=community")
    assert not sr.is_spotlight("Dog of the day https://sunnymansfield.com/pets.html?utm_campaign=post")
    posted = []

    def fake_graph(method, path, token, **params):
        if method == "POST":
            posted.append((path, params.get("message", "")))
            return {"id": "r"}
        if path.endswith("/posts"):
            return {"data": [{"id": "p_1", "message": "Athlete spotlight!"}, {"id": "p_2", "message": "Home of the day"}]}
        if path == "p_1/comments":
            return {"data": [{"id": "c1", "message": "So proud!"}, {"id": "c2", "from": {"id": "PAGE"}, "message": "x"},
                             {"id": "c3", "message": "Love this"}, {"id": "c4", "message": "Congrats!"},
                             {"id": "c5", "message": "This is fake"}]}
        if path == "c4/comments":
            return {"data": [{"from": {"id": "PAGE"}, "message": "thanks"}]}
        return {"data": []}

    class FakeLog:
        ok, error = True, ""

        def load(self, kind):
            self.seen = {"c3"} if kind == sr.LOG_KIND else set()  # c3 already got its reply on an earlier run
            return self

        def has(self, k):
            return k in self.seen

        def add(self, k, kind):
            self.seen.add(k)

    monkeypatch.setattr(sr, "graph", fake_graph)
    monkeypatch.setattr(sr.auto, "Log", FakeLog)
    monkeypatch.setattr(sr.jev, "available", lambda: False)  # word lists decide in this test
    monkeypatch.setenv("FB_PAGE_ID", "PAGE")
    monkeypatch.setenv("FB_PAGE_TOKEN", "t")
    monkeypatch.setenv("FB_COMMENT_REPLIES", "on")
    assert sr.main() == 0
    assert [p for p, _ in posted] == ["c1/likes", "c1/comments", "c3/likes", "c4/likes"]
    assert "thank" in posted[1][1].lower() and "commenting" not in posted[1][1].lower()
    assert len({sr.reply_for(c, "So proud!") for c in ("a", "b", "c")}) >= 2


def test_replies_answer_the_comment_like_a_person():
    import fb_spotlight_replies as sr
    marie = ("Thank you so much for this. How very kind & thoughtful of you to mention little Ole me. "
             "God bless you & all who commented \u2764\ufe0f\U0001F64F")
    name = sr.first_name({"from": {"name": "Marie Williams"}})
    for cid in ("a", "b", "c"):
        text = sr.reply_for(cid, marie, name)
        assert "Marie" in text and "bless" in text.lower()
        assert "http" not in text and "submit" not in text.lower() and "commenting" not in text.lower()
        assert len(text) < 90
    assert sr.first_name({"from": {"id": "1"}}) == "" and sr.first_name({}) == ""
    assert ", " not in sr.reply_for("a", "Love this!", "")


def test_replies_sound_sincere():
    import fb_spotlight_replies as sr
    every = [o for _, _, opts in sr.REPLY_KINDS for o in opts]
    for phrase in ("right?", "couldn't agree", "same here", "lol", "haha", "obviously", "of course"):
        assert not any(phrase in o.lower() for o in every), phrase
    for cid in ("a", "b", "c", "d"):
        assert "?" not in sr.reply_for(cid, "Congrats Doc!!", "Mike").split(sr.SUBMIT)[0].replace("Got some good news to share?", "")


def test_comment_kindness_uses_jev_then_word_lists(monkeypatch):
    import fb_spotlight_replies as sr
    post = {"message": "She Did It"}
    items = [(post, {"message": "Congratulations"}), (post, {"message": "nice try lol"}), (post, {"message": "So proud"})]
    monkeypatch.setattr(sr.jev, "ask_many", lambda its, st, q, v: [{"kind": 0.95}, {"kind": 0.1}, None])
    monkeypatch.setattr(sr.jev, "save", lambda: None)
    assert sr.kind_flags(items) == [True, False, True]  # Jev for the first two, word lists for the third
    assert sr.jev_state(items[0]) == {"post": "She Did It", "comment": "Congratulations"}

def test_replies_sometimes_invite_good_news():
    import fb_spotlight_replies as sr
    ids = [f"{i}_{i * 7}" for i in range(60)]
    thanks = [sr.reply_for(c, "Thank you for sharing this!", "") for c in ids]
    invited = [r for r in thanks if sr.SUBMIT in r]
    assert 0 < len(invited) < len(thanks) / 2           # now and then, not on every reply
    marie = "Thank you for this, so kind to mention little Ole me. God bless you"
    assert not any(sr.SUBMIT in sr.reply_for(c, marie, "Marie") for c in ids)   # never to the featured person


def test_skips_story_an_admin_already_posted_by_hand():
    import fb_post
    hand = fb_post.key("TONIGHT: Kaylen Brooks One Point From 1,000\n\nMansfield Senior junior Kaylen Brooks walks into tonight's game")
    item = {"title": "TONIGHT: Kaylen Brooks One Point From 1,000",
            "text": "TONIGHT: Kaylen Brooks One Point From 1,000 \U0001F4F8 Photos and the full story: https://x.test/s/1.html"}
    assert fb_post.already_up(item, {hand})
    assert not fb_post.already_up(dict(item, title="Dog of the day: Tiana", text="Dog of the day: Tiana"), {hand})

def test_ab_test_moves_stories_to_evening_slots(tmp_path):
    import fb_post
    from email.utils import format_datetime
    from datetime import datetime, timezone

    def item(gid, title, at, plain=True):
        extra = "<plainImage>https://x.test/photo.jpg</plainImage><plainCaption>%s\n\nPlain words.</plainCaption>" % title if plain else ""
        return (f"<item><title>{title}</title><link>https://x.test/card.jpg</link><guid>sunny2-{gid}</guid>"
                f"<pubDate>{format_datetime(at)}</pubDate><description>{title} card words #SunnyMansfield</description>{extra}</item>")
    day = datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc)  # 10 a.m. Eastern
    rss = ("<rss><channel>" + item("c-1", "First Story Of The Day Here", day)
           + item("c-2", "Second Story Of The Day Here", day.replace(hour=16))
           + item("c-3", "TODAY: Pantry Open This Morning", day.replace(hour=14)) + "</channel></rss>")
    (tmp_path / "community.xml").write_text(rss)
    # 10:30 a.m.: only the urgent story is due; the other two wait for the evening
    got = fb_post.due_items(tmp_path, day.replace(minute=30))
    assert [i["guid"] for i in got] == ["sunny2-c-3"] and got[0]["ab"] is None
    # 7:35 p.m. Eastern Dec 23: the first story, as the plain arm (B)
    got = fb_post.due_items(tmp_path, datetime(2026, 12, 24, 0, 35, tzinfo=timezone.utc))
    first = [i for i in got if i["guid"] == "sunny2-c-1"][0]
    assert first["ab"]["arm"] == "B" and first["link"] == "https://x.test/photo.jpg" and "#" not in first["text"]
    assert "sunny2-c-2" not in [i["guid"] for i in got]
    # 8:35 p.m.: the second story, as the card (A)
    got = fb_post.due_items(tmp_path, datetime(2026, 12, 24, 1, 35, tzinfo=timezone.utc))
    second = [i for i in got if i["guid"] == "sunny2-c-2"][0]
    assert second["ab"]["arm"] == "A" and second["link"] == "https://x.test/card.jpg"
    # day 2 swaps the arms
    assert fb_post.ab_arm("2026-12-24", 0) == "A" and fb_post.ab_arm("2026-12-24", 1) == "B"


def test_plain_caption_has_no_hashtags_or_tracking():
    import posts
    cap = posts.plain_caption("Kaylen Brooks One Point From 1,000",
                              "Mansfield Senior junior Kaylen Brooks has 999 career points. He plays tonight at 7.",
                              "https://sunnymansfield.com")
    assert cap.startswith("Kaylen Brooks One Point From 1,000\n\nMansfield Senior junior")
    assert "#" not in cap and "utm_" not in cap and cap.endswith("could use a smile today.")
