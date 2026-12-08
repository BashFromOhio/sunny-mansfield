"""Growth plan automation 4: Sunny Roundup -> beehiiv draft (Sunday evening, right after roundup.yml saves the week).

Turns roundups/YYYY-MM-DD.json into a ready-to-send newsletter: an intro, the editor's note if there is one, every
story with its photo, headline, two lines and a link, a sponsor block, and a "send us your story" ask. Every story in a
roundup already has a photo (no story is ever shown without one).

  1. It creates a DRAFT post in beehiiv through the API (never sends it; Bash reviews and hits Send).
     beehiiv only allows its "Create post" API on paid plans (Pro and up). If BEEHIIV_DRAFTS isn't on, or beehiiv says no:
  2. It emails Bash the newsletter, ready to copy into a new beehiiv post.

Weekly poll block: the roundup JSON's "poll" (this week's question and last week's top answer), when polls are on.

Sponsor block: config.json "newsletter": {"sponsor": {"name", "link", "image", "text", "until"}} if one is sold, else the
running Featured business (spot A8), else a short Shop Local note.

Settings: secret BEEHIIV_API_KEY; variable BEEHIIV_DRAFTS = "on" to really create the draft; EMAIL_SENDING = "on" for
the fallback email (both dry runs otherwise).
Usage: python3 tools/roundup_to_beehiiv.py roundups/2026-12-13.json
"""
import json
import os
import sys
from datetime import date
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402

PUB = os.environ.get("BEEHIIV_PUBLICATION_ID", "pub_5144e321-f3e4-4ec9-9169-ecf21300b73a")
SECTIONS = {"good": "Good news", "sports": "Sports", "students": "Student Voices", "hoods": "Around the neighborhoods",
            "biz": "Local business", "seniors": "Seniors"}


def sponsor(cfg, day):
    today = day.isoformat()
    s = (cfg.get("newsletter") or {}).get("sponsor")
    if s and s.get("link") and (not s.get("until") or s["until"] >= today):
        return s
    for a in cfg.get("ads") or []:
        if a.get("spot") == "A8" and a.get("link") and (not a.get("until") or a["until"] >= today):
            return a
    return None


def utm(url):
    if "sunnymansfield.com" not in url:
        return url
    return url + ("&" if "?" in url else "?") + "utm_source=newsletter&utm_medium=email&utm_campaign=roundup"


def build(cfg, r):
    day = date.fromisoformat(r["date"])
    site = cfg["site_url"].rstrip("/")
    title = f"Sunny Roundup: {day:%B %-d, %Y}"
    n, neighbors = len(r["items"]), r.get("neighbors", 0)
    subtitle = f"{n} good things from Mansfield and Richland County this week" + (f", {neighbors} sent in by neighbors" if neighbors else "")
    parts = [f"<p>Happy Sunday! Here's the good news from around Mansfield and Richland County this week: {n} stories"
             + (f", and {neighbors} of them came straight from neighbors like you" if neighbors else "") + ".</p>"]
    if r.get("editor_note"):
        parts += [f"<p>{escape(p)}</p>" for p in r["editor_note"].split("\n\n") if p.strip()]
    current = None
    for it in r["items"]:
        if not it.get("image"):
            continue  # never a story without a photo
        if it["section"] != current:
            current = it["section"]
            parts.append(f"<h2>{escape(SECTIONS.get(current, 'Good news'))}</h2>")
        link = utm(it["url"])
        src = f" <i>({escape(it['source'])})</i>" if it.get("source") else ""
        parts.append(f'<p><a href="{escape(link)}"><img src="{escape(it["image"])}" alt="" style="width:100%;max-width:560px;border-radius:8px"></a></p>'
                     f'<h3><a href="{escape(link)}">{escape(it["title"])}</a></h3><p>{escape(it.get("summary") or "")}{src}</p>')
    pl = r.get("poll")  # the weekly community poll (polls.py): this week's question and last week's top answer
    if pl and pl.get("q"):
        last = pl.get("last")
        parts.append("<hr><h2>Weekly poll</h2>"
                     + (f"<p>In our last poll we asked <i>{escape(last['q'])}</i> and {last['total']} neighbors answered. "
                        f"Top pick: <b>{escape(last['top'])}</b> ({last['pct']}%).</p>" if last else "")
                     + f'<p><b>{escape(pl["q"])}</b> <a href="{escape(utm(pl["url"]))}">Vote in 5 seconds</a>, any time through Sunday, {date.fromisoformat(pl["closes"]):%B} {date.fromisoformat(pl["closes"]).day}.</p>')
    sp = sponsor(cfg, day)
    if sp:
        img = f'<p><a href="{escape(sp["link"])}"><img src="{escape(sp["image"])}" alt="{escape(sp["name"])}" style="width:100%;max-width:560px"></a></p>' if sp.get("image") else ""
        parts.append(f"<hr><p><b>This week's Roundup is brought to you by {escape(sp['name'])}.</b></p>{img}"
                     + (f"<p>{escape(sp['text'])}</p>" if sp.get("text") else "")
                     + f'<p><a href="{escape(sp["link"])}">Visit {escape(sp["name"])}</a></p>')
    else:
        parts.append(f'<hr><p><b>Shop local this week.</b> Meet the Mansfield-area makers and shops on our '
                     f'<a href="{utm(site + "/shop.html")}">Shop Local page</a>.</p>')
    parts.append(f'<hr><p><b>Know a neighbor doing great things?</b> <a href="{utm(site + "/submit.html")}">Send us their story</a> '
                 f'and we\'ll share it. Read every story at <a href="{utm(site + "/roundup/" + r["date"] + ".html")}">sunnymansfield.com</a>.</p>')
    return title, subtitle, "".join(parts)


def create_draft(title, subtitle, html):
    key = os.environ.get("BEEHIIV_API_KEY", "").strip()
    if not key:
        raise RuntimeError("BEEHIIV_API_KEY isn't set")
    got = auto.http("POST", f"https://api.beehiiv.com/v2/publications/{PUB}/posts", {"Authorization": f"Bearer {key}"},
                    {"title": title, "subtitle": subtitle, "body_content": html, "status": "draft"})
    return (got.get("data") or {}).get("id", "")


def main(path):
    cfg = auto.config()
    r = json.loads(Path(path).read_text())
    if len([i for i in r.get("items") or [] if i.get("image")]) < 3:
        print("Fewer than 3 stories with photos; no newsletter this week.")
        return 0
    title, subtitle, html = build(cfg, r)
    print(f"{title} — {subtitle}")
    reason = "BEEHIIV_DRAFTS isn't on"
    if auto.is_on("BEEHIIV_DRAFTS"):
        try:
            pid = create_draft(title, subtitle, html)
            print(f"Created beehiiv draft {pid}. Review it in beehiiv and press Send.")
            auto.send_email(auto.owner_email(cfg), f"Ready to review: {title}",
                            auto.email_shell("This week's Roundup is drafted", "<p>The Sunny Roundup draft is waiting in beehiiv "
                                             "(Posts > Drafts). Give it a read and press Send.</p>", cfg))
            return 0
        except RuntimeError as x:
            reason = f"beehiiv said: {x}"
    print(f"No beehiiv draft ({reason}). Emailing the Roundup to Bash to copy in instead.")
    if os.environ.get("AUTO_DEBUG"):
        print(html)
    note = ("<p style='background:#fff4e5;padding:10px;border-radius:6px'>Here's this week's Roundup, ready to copy "
            "(automatic beehiiv drafts need its paid plan's \"Create post\" API). Start a new post in beehiiv, "
            f"use the title <b>{escape(title)}</b> and subtitle <b>{escape(subtitle)}</b>, then paste everything below the line.</p><hr>")
    auto.send_email(auto.owner_email(cfg), f"Copy into beehiiv: {title}", auto.email_shell(title, note + html, cfg))
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
