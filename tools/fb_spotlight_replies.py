"""Thank people who leave kind comments on the Sunny Mansfield Page, with a like and a reply.

Bash, Dec 20 2026: every kind comment on any of the Page's posts from the last week gets a like (the API only
allows a "like", not a heart) and one short reply that answers what they said, written to sound like a person (no link, no pitch).
Jev decides which comments are kind (word lists as the backup). Spotlight posts (neighbors' stories, athlete and
business spotlights) are only marked as such in the run log.

Never twice: every reply is remembered in the Supabase table automation_log (kind "fb-spotlight-reply", key =
the comment's id), and the Page's own replies under a comment are checked too. If the log can't be read,
nothing is posted. The Page's own comments and replies to replies are skipped.

Settings (GitHub > repo Settings > Secrets and variables > Actions):
  secret   FB_PAGE_ID, FB_PAGE_TOKEN   the same as fb_post.py. To read and answer comments the Page token also
                                       needs pages_read_user_content and pages_manage_engagement.
  variable FB_COMMENT_REPLIES          "on" to really reply. Anything else is a dry run that prints what it would say.
  secret   SUPABASE_SERVICE_KEY        to read and write automation_log

Usage: python3 tools/fb_spotlight_replies.py [--check]
  --check  read the Page and show what it would reply, never post
"""
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import auto  # noqa: E402
import jev  # noqa: E402
from fb_post import graph  # noqa: E402

LOG_KIND = "fb-spotlight-reply"
LIKE_KIND = "fb-comment-like"
MAX_LIKES_PER_RUN = 40
LOOKBACK = timedelta(days=7)   # Spotlight posts this new still get replies
MAX_PER_RUN = 15               # never flood a thread, even when a post goes viral; the rest wait for the next run
# Bash, Dec 21 2026: replies must read sincere and warm: no "Right?", "Couldn't agree more" or anything that could
# sound sarcastic or joking. Plain thank-yous and congratulations only.
# Bash, Dec 20 2026: the old replies ("Thanks for commenting! Know a neighbor... submit at ...") sounded like a bot.
# Replies are now short and answer what the person actually said, like someone from the Page wrote them: no
# submission link and no pitch. The first name is used when Facebook shares it. Several wordings per kind of
# comment, picked by comment id, so the Page doesn't repeat itself word for word.
HEART, PRAY, SUN = "\U0001F49B", "\U0001F64F", "\u2600\ufe0f"
REPLY_KINDS = [
    # (what the comment is, pattern, replies). The first match wins; {n} is ", Marie" or "".
    ("featured", r"\b(me|my|myself|mention(ing|ed)? us|featur(e|ed|ing) us|our (family|team|son|daughter|kids?|business|shop|store))\b",
     ["It was an honor to share your story{n}. Congratulations! " + HEART,
      "Thank you{n}. You truly deserve this, and we're so happy for you " + HEART,
      "We were so glad to share it{n}. Congratulations! " + HEART]),
    ("congrats", r"congrat|proud|way to go|well done|good job|go \w+|bravo|keep it up|deserv",
     ["Thank you for celebrating with us{n}. This is wonderful news " + SUN,
      "We're so happy for them too{n}. Thank you for the kind words " + HEART,
      "Thank you for cheering them on{n}. Moments like this make Mansfield special " + HEART]),
    ("thanks", r"thank|appreciat",
     ["Thank you for reading{n}. We're glad you're here " + HEART,
      "We truly appreciate you{n}. Thank you for the kind words " + SUN,
      "Thank you{n}. It means a lot that you took the time to comment " + HEART]),
    ("love", r"love|beautiful|amazing|awesome|wonderful|incredible|fantastic|sweet|cute|adorable|wow|so cool|nice|great|best",
     ["We're so glad this story brought you joy{n} " + HEART,
      "Thank you{n}. We loved sharing this one " + SUN,
      "We're glad it made you smile{n}. Thank you for reading " + HEART]),
    ("other", r"",
     ["Thank you for the kind words{n} " + HEART,
      "We appreciate you taking the time to comment{n} " + SUN]),
]
# Bash, Dec 20 2026: the replies CAN invite people to pass along good news with the submit link, but only now and
# then, and only on warm thank-you / love / congrats comments (never on the featured person's own comment).
SUBMIT = "sunnymansfield.com/submit.html"
INVITE_KINDS = {"congrats", "thanks", "love"}
INVITE_EVERY = 3   # about 1 in 3 of those replies
INVITES = ["If you ever have good news of your own, pass the word: " + SUBMIT,
           "Got some good news to share? Send it our way at " + SUBMIT,
           "Know someone with good news? We'd love to hear it: " + SUBMIT]
BLESS = re.compile(r"god bless|bless(ings?)? (you|y'all|all)|\bblessed\b")
BLESS_ENDINGS = ["God bless you too " + PRAY, "Blessings right back to you " + PRAY]


def first_name(comment):
    """The commenter's first name when Facebook shares it (it often doesn't), else ""."""
    name = ((comment.get("from") or {}).get("name") or "").strip().split(" ")[0]
    return name if re.fullmatch(r"[A-Za-z][A-Za-z'\-]{1,19}", name) else ""


def reply_for(comment_id, message="", name=""):
    t = (message or "").lower()
    pick = sum(map(ord, comment_id))
    n = f", {name}" if name else ""
    for kind, pat, options in REPLY_KINDS:
        if re.search(pat, t):
            text = options[pick % len(options)].format(n=n)
            break
    if BLESS.search(t):
        ending = BLESS_ENDINGS[pick % len(BLESS_ENDINGS)]
        text = re.sub(r"\s*\W*$", "", text.split(" " + HEART)[0].split(" " + SUN)[0]) + ". " + ending
        return text.replace("!.", "!").replace("?.", "?")
    if kind in INVITE_KINDS and (pick // 7) % INVITE_EVERY == 0:
        text += " " + INVITES[(pick // 3) % len(INVITES)]
    return text


# Backup word lists for kind comments (Jev decides when it's set up). Facebook's API only lets a Page "like" a comment;
# heart reactions can only be given by hand in the app.
POSITIVE = re.compile(r"congrat|proud|love|thank|bless|amazing|awesome|great|beautiful|wonderful|happy|yay|well done|"
                      r"so good|good job|way to go|inspir|incredible|fantastic|outstanding|deserv|go \w+|beautiful|"
                      r"sweet|cute|adorable|wow|bravo|excellent|best|support|keep it up|so cool|nice")
NEGATIVE = re.compile(r"hate|stupid|scam|fake|ugly|worst|terrible|trash|shame|disgust|liar|ridiculous|sucks|wtf|idiot|"
                      r"horrible|awful|garbage|clown|\brip\b|rest in peace|condolence|sorry for|pray for|not\b|n't\b|why\b|\?")
POSITIVE_EMOJI = ["\u2764", "\U0001F64F", "\U0001F389", "\U0001F44F", "\U0001F4AF", "\U0001F970", "\U0001F60D", "\U0001F499",
                  "\U0001F49B", "\U0001F525", "\U0001F64C", "\U0001F44D", "\U0001F973", "\U0001F496", "\U0001F495", "\u263A"]


def is_spotlight(message):
    m = (message or "").lower()
    return ("spotlight" in m or "sunnymansfield.com/b/" in m
            or bool(re.search(r"utm_campaign=community(-video)?\b", m)))


def recent_posts(page, token, now):
    got = graph("GET", f"{page}/posts", token, fields="id,message,created_time", limit=100,
                since=int((now - LOOKBACK).timestamp()))
    return got.get("data", [])


# Jev (TypeSafe) reads each comment and says whether it's kind; the word lists below decide when Jev isn't set up,
# is down, or didn't answer. Answers are cached in .jev-cache.json, so each comment is only asked about once.
JEV_VERSION = "comments-1"
JEV_QUESTIONS = {
    "kind": {"type": "noul",
        "instructions": "Is this Facebook comment kind, warm or supportive toward the post or the people in it "
                        "(congratulations, thanks, praise, pride, love, blessings, cheering someone on)?",
        "criteria": {"true": "Congratulations, thank you, proud of you, God bless, love this, hearts and praise emojis.",
                     "false": "Rude, sarcastic, negative, a complaint, spam, a sad or grieving comment (condolences, RIP), "
                              "or a plain question that needs a real answer."}},
}
JEV_KIND = 0.7


def jev_state(item):
    post, comment = item
    return {"post": ((post.get("message") or "").splitlines() or [""])[0][:200], "comment": (comment.get("message") or "")[:600]}


def kind_flags(items):
    """True/False per (post, comment): Jev's call when it answered, otherwise the word lists."""
    answers = jev.ask_many(items, jev_state, JEV_QUESTIONS, JEV_VERSION)
    jev.save()
    out = []
    for (post, c), a in zip(items, answers):
        p = (a or {}).get("kind")
        out.append(p >= JEV_KIND if isinstance(p, (int, float)) else is_positive(c.get("message")))
    asked = sum(1 for a in answers if a)
    print(f"  kind check: Jev answered {asked} of {len(items)} comment(s), word lists decided the rest")
    return out


def is_positive(text):
    """A kind comment: has a warm word or emoji and nothing unkind. Unsure comments get neither a like nor a reply."""
    t = (text or "").lower()
    if NEGATIVE.search(t):
        return False
    return bool(POSITIVE.search(t)) or any(e in (text or "") for e in POSITIVE_EMOJI)


def page_already_replied(comment_id, page, token):
    got = graph("GET", f"{comment_id}/comments", token, fields="from{id},message", limit=100)
    return any(str((c.get("from") or {}).get("id")) == str(page) for c in got.get("data", []))


def main(check=False):
    now = datetime.now(timezone.utc)
    live = auto.is_on("FB_COMMENT_REPLIES") and not check
    page, token = os.environ.get("FB_PAGE_ID", "").strip(), os.environ.get("FB_PAGE_TOKEN", "").strip()
    print(f"Comment replies and likes. Mode: {'LIVE' if live else 'dry run (set FB_COMMENT_REPLIES=on to reply)'}")
    if not (page and token):
        print("FB_PAGE_ID / FB_PAGE_TOKEN aren't set, so nothing can be read.")
        return 0
    try:
        posts = recent_posts(page, token, now)
    except RuntimeError as x:
        print(f"! couldn't read the Page's posts: {x}")
        return 1
    spot = [p for p in posts if is_spotlight(p.get("message"))]
    print(f"  {len(posts)} post(s) in the last {LOOKBACK.days} days, {len(spot)} Spotlight")
    log, likes = auto.Log().load(LOG_KIND), auto.Log().load(LIKE_KIND)
    if not (log.ok and likes.ok) and live:
        print(f"! couldn't read automation_log ({log.error or likes.error or 'unknown error'}), so nothing this run")
        return 1
    replied, liked, failed, skipped = 0, 0, 0, 0
    items = []  # (post, comment) for every comment by someone else that hasn't been liked and, on Spotlight posts, answered
    for p in posts:
        spotlight = is_spotlight(p.get("message"))
        try:
            comments = graph("GET", f"{p['id']}/comments", token, fields="id,message,from{id,name},created_time",
                             filter="toplevel", order="chronological", limit=100).get("data", [])
        except RuntimeError as x:
            if "pages_read_user_content" in str(x):
                print("! the Page token can't read comments yet: it needs pages_read_user_content and pages_manage_engagement")
                return 1
            print(f"! couldn't read comments on {p['id']}: {x}")
            failed += 1
            continue
        if comments:
            print(f"  {p['id']}{' (Spotlight)' if spotlight else ''}: {len(comments)} comment(s): "
                  f"{(p.get('message') or '').splitlines()[0][:60] if p.get('message') else ''}")
        for c in comments:
            cid = c["id"]
            if str((c.get("from") or {}).get("id")) == str(page) or not (c.get("message") or "").strip():
                continue
            if likes.has(cid) and log.has(cid):
                continue
            items.append((p, c))
    for (p, c), kind in zip(items, kind_flags(items)):
        if not kind:
            continue
        cid = c["id"]
        said = re.sub(r"\s+", " ", c.get("message") or "")[:60]
        if not likes.has(cid) and liked < MAX_LIKES_PER_RUN:
            if not live:
                print(f"  would like \"{said}\"")
                liked += 1
            else:
                try:
                    graph("POST", f"{cid}/likes", token)
                    likes.add(cid, LIKE_KIND)
                    liked += 1
                except Exception as x:
                    print(f"! couldn't like comment {cid}: {x}")
                    failed += 1
        if log.has(cid):
            continue
        if replied >= MAX_PER_RUN:
            skipped += 1
            continue
        try:
            if page_already_replied(cid, page, token):
                if live:
                    log.add(cid, LOG_KIND)
                continue
        except RuntimeError as x:
            print(f"  ! couldn't check replies on comment {cid}: {x}")
            continue
        text = reply_for(cid, c.get("message"), first_name(c))
        if not live:
            print(f"  would reply to \"{said}\" on {p['id']}: {text}")
            replied += 1
            continue
        try:
            log.add(cid, LOG_KIND)  # log first, so a hiccup after posting can't lead to a second reply
            graph("POST", f"{cid}/comments", token, message=text)
            print(f"  replied to \"{said}\" on {p['id']}")
            replied += 1
            time.sleep(3)
        except Exception as x:
            print(f"! couldn't reply to comment {cid}: {x}")
            failed += 1
    print(f"::notice::Comment replies ({'live' if live else 'dry run'}): {len(spot)} Spotlight posts, "
          f"{replied} {'replied' if live else 'would reply'}, {liked} {'liked' if live else 'would like'}, "
          f"{skipped} wait for next run, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(check="--check" in sys.argv))
