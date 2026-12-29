"""Weekly community poll automation (run by .github/workflows/weekly-poll.yml, every morning).

1. Results: for each poll that closed in the last 4 weeks and isn't saved yet, reads its totals from the public
   poll_results view and saves them to polls/results/<id>.json (the workflow commits it, so the site shows them).
2. Results story: for a newly saved poll with at least MIN_STORY votes, adds a "Good News" write-up to the admin
   review queue (status pending, never straight onto the site). Bash's standard applies: it needs a real photo before
   it can be approved (the question's "photo" in polls.json if one is set; otherwise add one). Needs SUPABASE_SERVICE_KEY.
3. Owner email: the results, plus what people typed in "Something else" / "Tell us more" (story leads), to Bash.
   With the TYPESAFE_API_KEY secret, Jev sorts what people typed: story leads first, then new ideas, then answers that
   match a listed choice, and junk or rude notes are left out (counted, never shown). Without it, the plain list as before.
   Dry run until EMAIL_SENDING is "on".
4. Facebook (off while polls.json has "facebook": false; Bash turned it off Dec 28 2026): Monday to Wednesday from 9 a.m. Eastern, posts this week's question (with last week's top answer) to the
   Page once. Dry run until FB_POSTING is "on". --now posts any day.

Usage: python3 tools/poll_weekly.py [--now] [--check]   (--check: print everything, write and post nothing)
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402
import polls  # noqa: E402
import jev  # noqa: E402
from fb_post import graph, key, recent_keys  # noqa: E402

IMAGE = "https://sunnymansfield.com/assets/social/weekly-poll.jpg"
MIN_STORY = 10        # votes a poll needs before it gets a results story
LOOKBACK_WEEKS = 4    # how far back to look for closed polls that aren't saved yet


def photo_url(cfg, poll):
    p = (poll.get("photo") or "").strip()
    if not p:
        return None
    return p if p.startswith("https://") else f"{cfg['site_url'].rstrip('/')}/{p.lstrip('/')}"


def notes(poll_id):
    """What voters typed (editors only). Empty without the service key."""
    if not os.environ.get("SUPABASE_SERVICE_KEY", "").strip():
        return []
    try:
        rows = auto.supabase(f"poll_votes?select=choice,note&poll_id=eq.{poll_id}&note=not.is.null&order=created_at&limit=300")
    except RuntimeError as x:
        print(f"  couldn't read notes: {x}")
        return []
    return [r for r in rows if (r.get("note") or "").strip()]


def save_results(cfg, P, today, check):
    saved = []
    for poll in polls.finished(P, today)[:LOOKBACK_WEEKS]:
        path = polls.RESULTS / f"{poll['id']}.json"
        if path.exists():
            continue
        try:
            rows = auto.supabase(f"poll_results?select=choice,votes&poll_id=eq.{poll['id']}", service=False, cfg=cfg)
        except RuntimeError as x:
            print(f"Poll {poll['id']}: can't read results ({x})")
            continue
        result = polls.tally(poll, rows)
        if not result["total"]:
            print(f"Poll {poll['id']} ({poll['q']}): no votes, nothing saved.")
            continue
        result["saved"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        print(f"Poll {poll['id']} ({poll['q']}): {result['total']} votes -> {path.relative_to(polls.HERE)}")
        for c, v, p in polls.ranked(result):
            print(f"  {p:>3}%  {v:>4}  {c}")
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n")
        saved.append((poll, result))
    return saved


def queue_story(cfg, poll, result, check):
    """Add the results write-up to the review queue as a pending Good News post. Returns a line for the email."""
    if result["total"] < MIN_STORY:
        return f"Only {result['total']} votes, so no results story this week (it takes {MIN_STORY})."
    title, summary = polls.write_up(poll, result)
    photo = photo_url(cfg, poll)
    row = {"section": "Good News", "title": title[:200], "summary": summary[:2000], "photo_url": photo,
           "name": "Sunny Mansfield", "role": "Organization", "town": "Mansfield", "link": f"{cfg['site_url'].rstrip('/')}/{polls.PAGE}"}
    print(f"Results story ({'has a photo' if photo else 'NEEDS A PHOTO'}): {title}\n  {summary}")
    if check or not os.environ.get("SUPABASE_SERVICE_KEY", "").strip():
        return "The results story wasn't queued (dry run or no SUPABASE_SERVICE_KEY). Write-up: " + escape(summary)
    try:
        auto.supabase("submissions", "POST", row, prefer="return=minimal")
    except RuntimeError as x:
        return f"Couldn't queue the results story: {escape(str(x))}"
    if photo:
        return "A results story is waiting in the review queue with its photo. Read it over and approve it."
    return ("A results story is waiting in the review queue. It needs a real photo before it can be approved (your standard): "
            "a photo of a winning spot or of neighbors works well. Put its link in photo_url (Supabase > Table Editor > "
            "submissions), or ask Claude to add it, then approve.")


NOTE_GROUPS = {"lead": "Story leads (someone or something worth covering)", "idea": "New ideas",
               "choice": "Same as one of the listed answers", "junk": "Junk or rude"}


def sort_notes(poll, leads):
    """Jev sorts what people typed into NOTE_GROUPS. Returns {group: [rows]}, or None without Jev (plain list then)."""
    questions = {
        "kind": {"type": "choice", "instructions": "What is this poll write-in?", "criteria": {
            "lead": "A story lead: names a person, group, business or event that a local good-news site could write about",
            "idea": "A real answer or suggestion that isn't one of the listed choices",
            "choice": "Basically the same as one of the listed choices",
            "junk": "Gibberish, a joke, spam, an insult or something rude"}},
    }
    answers = jev.ask_many(leads, lambda r: {"poll_question": poll["q"], "listed_choices": poll.get("options", []),
                                             "picked": r["choice"], "typed": r["note"][:500]}, questions, "poll-notes-1")
    if not any(answers):
        return None
    groups = {k: [] for k in NOTE_GROUPS}
    for r, a in zip(leads, answers):
        groups[((a or {}).get("kind") or {}).get("choice") or "idea"].append(r)
    jev.save()
    return groups


def email_owner(cfg, poll, result, story_line, leads, check):
    rows = polls.ranked(result)
    body = (f"<p><b>{escape(poll['q'])}</b> closed with {result['total']} votes.</p>"
            + auto.table([[escape(c), str(v), f"{p}%"] for c, v, p in rows], ["Answer", "Votes", "Share"])
            + f"<p>{story_line}</p>")
    groups = sort_notes(poll, leads[:300]) if leads else None
    item = lambda r: f"<li><i>{escape(r['choice'])}</i>: {escape(r['note'])}</li>"
    if groups:
        body += "<h3>What people typed (only you see this, sorted by Jev)</h3>"
        for k, label in NOTE_GROUPS.items():
            if k == "junk":
                if groups[k]:
                    body += f"<p><i>{len(groups[k])} junk or rude notes left out.</i></p>"
            elif groups[k]:
                body += f"<h4>{escape(label)} ({len(groups[k])})</h4><ul>" + "".join(item(r) for r in groups[k][:100]) + "</ul>"
    elif leads:
        body += "<h3>What people typed (only you see this)</h3><ul>" + "".join(item(r) for r in leads[:100]) + "</ul>"
    body += f"<p>These numbers are on the site for good at {cfg['site_url'].rstrip('/')}/{polls.PAGE}. They're handy in sponsor pitches.</p>"
    subject = f"Poll results: {poll['q']} ({result['total']} votes)"
    if check:
        print(f"Would email the owner: {subject}")
        return
    auto.send_email(auto.owner_email(cfg), subject, auto.email_shell("Weekly poll results", body, cfg))


def post_facebook(P, results, now_et, force, check):
    if P.get("facebook") is False:
        print("Facebook: weekly poll posts are off (polls.json \"facebook\": false).")
        return
    poll = polls.current(P, now_et.date())
    if not poll:
        return
    if not force and (now_et.weekday() > 2 or (now_et.weekday() == 0 and now_et.hour < 9)):
        print("Facebook: the new poll is posted Monday to Wednesday from 9 a.m. Eastern.")
        return
    last = next((r for r in results if r["id"] == (poll["opens"] - timedelta(days=7)).isoformat()), None)
    text = polls.fb_message(poll, last)
    live = auto.is_on("FB_POSTING") and not check
    print(f"Facebook ({'LIVE' if live else 'dry run'}):\n{text}")
    page, token = os.environ.get("FB_PAGE_ID", "").strip(), os.environ.get("FB_PAGE_TOKEN", "").strip()
    if not (page and token):
        print("FB_PAGE_ID / FB_PAGE_TOKEN aren't set, so nothing was posted.")
        return
    if key(text) in recent_keys(page, token, datetime.now(timezone.utc)):
        print("Already on the Page.")
        return
    if live:
        r = graph("POST", f"{page}/photos", token, url=IMAGE, caption=text)
        print(f"Posted -> {r.get('post_id') or r.get('id')}")


def main(args):
    check, force = "--check" in args, "--now" in args
    cfg = auto.config()
    P = polls.load()
    if not P:
        print("Weekly poll is off (polls.json live: false).")
        return 0
    now_et = auto.eastern_now()
    for poll, result in save_results(cfg, P, now_et.date(), check):
        leads = notes(poll["id"])
        email_owner(cfg, poll, result, queue_story(cfg, poll, result, check), leads, check)
    try:
        post_facebook(P, polls.load_results(), now_et, force, check)
    except RuntimeError as x:
        print(f"! Facebook: {x}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
