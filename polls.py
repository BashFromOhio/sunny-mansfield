"""Weekly community poll (poll.html), used by build.py and tools/poll_weekly.py.

The questions are in polls.json. A new one opens every Monday and closes Sunday at midnight (Mansfield time); they run
in order from "start" and start over after the last. A poll's id is the date of its Monday (YYYY-MM-DD).

Voting: the page calls the Supabase function poll_vote() with the public key (supabase/polls.sql). Live totals come from
the public poll_results view. After a week closes, tools/poll_weekly.py saves its totals into polls/results/<id>.json,
so past results are part of the site (and the newsletter, the Facebook post and the results story) for good.

What people type in "Something else" or "Tell us more" is never shown on the site; answers that aren't one of the
question's choices count as "Something else".
"""
import json
from datetime import date, datetime, timedelta
from html import escape as e
from urllib.parse import quote
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
EASTERN = ZoneInfo("America/New_York")
RESULTS = HERE / "polls" / "results"
PAGE = "poll.html"
MENU = (PAGE, "Weekly Poll")


def load(path=HERE / "polls.json"):
    """polls.json, or None when it's missing, turned off, or has no questions."""
    try:
        p = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return p if p.get("live") and p.get("start") and p.get("questions") else None


def today_et():
    return datetime.now(EASTERN).date()


def monday_of(d):
    return d - timedelta(days=d.weekday())


def poll_for(P, monday):
    """The poll for the week starting `monday`, or None before the first one."""
    if not P:
        return None
    start = monday_of(date.fromisoformat(P["start"]))
    if monday < start:
        return None
    n = (monday - start).days // 7
    # A one-off question for a given week (like a vote between Facebook nominees, growth #5) replaces that week's usual one.
    special = (P.get("special") or {}).get(monday.isoformat())
    q = dict(special or P["questions"][n % len(P["questions"])])
    q.update(id=monday.isoformat(), n=n + 1, opens=monday, closes=monday + timedelta(days=6))
    q["choices"] = list(q["options"]) + ([q["other"]] if q.get("other") else [])
    return q


def current(P, today=None):
    return poll_for(P, monday_of(today or today_et())) if P else None


def finished(P, today=None):
    """Every poll that has closed, newest first."""
    if not P:
        return []
    out, m = [], monday_of(today or today_et()) - timedelta(days=7)
    while (p := poll_for(P, m)):
        out.append(p)
        m -= timedelta(days=7)
    return out


def tally(poll, rows):
    """Totals for a poll from poll_results rows [{choice, votes}]. Unknown answers count as the "other" choice (or are
    dropped when the question has none). Returns a saved-results dict."""
    counts = {c: 0 for c in poll["choices"]}
    for r in rows:
        c = r.get("choice")
        if c in counts:
            counts[c] += int(r.get("votes") or 0)
        elif poll.get("other"):
            counts[poll["other"]] += int(r.get("votes") or 0)
    return {"id": poll["id"], "q": poll["q"], "choices": poll["choices"], "counts": counts,
            "total": sum(counts.values()), "closes": poll["closes"].isoformat()}


def ranked(result):
    """[(choice, votes, percent)] most votes first (ties keep the question's order)."""
    total = result.get("total") or 0
    order = {c: i for i, c in enumerate(result["choices"])}
    rows = sorted(result["counts"].items(), key=lambda kv: (-kv[1], order.get(kv[0], 99)))
    return [(c, v, round(100 * v / total) if total else 0) for c, v in rows]


def load_results(folder=RESULTS):
    """Saved results, newest first."""
    out = []
    for path in sorted(Path(folder).glob("*.json"), reverse=True) if Path(folder).is_dir() else []:
        try:
            r = json.loads(path.read_text())
        except ValueError:
            continue
        if r.get("counts") and r.get("q"):
            out.append(r)
    return out


def nice(d):
    d = date.fromisoformat(d) if isinstance(d, str) else d
    return f"{d:%B} {d.day}"


def add_to_menu(P, nav):
    """"Weekly Poll" in the Community drop-down while polls are on."""
    if not P:
        return
    for key, val in nav:
        if key == "Community" and isinstance(val, list) and MENU not in val:
            val.insert(0, MENU)


MIN_SHOWN = 10  # last week's result is only shown once this many voted ("100% of 1 votes" looks empty)


def headline(result):
    """'Neighbors picked "Places to eat"' style summary of a result: (top choice, percent) or None."""
    r = ranked(result)
    return (r[0][0], r[0][2]) if r and r[0][1] else None


def write_up(poll, result):
    """The results story: (title, write-up of 50+ words). The editor adds a real photo before approving it."""
    r = [x for x in ranked(result) if x[1]]
    total = result["total"]
    top, votes, pct = r[0]
    title = f"Weekly poll results: {poll['q']} Neighbors picked \"{top}\""
    rest = r[1:4]
    lines = [f"We asked Sunny Mansfield readers \"{poll['q']}\" in our weekly community poll, and {total} neighbors "
             f"answered between {nice(poll['opens'])} and {nice(poll['closes'])}."]
    lines.append(f"The top answer was \"{top}\" with {pct}% of the votes ({votes} of {total}).")
    if rest:
        lines.append("Close behind: " + "; ".join(f"\"{c}\" with {p}%" for c, _, p in rest) + ".")
    if poll.get("why"):
        lines.append(f"Why we asked: {poll['why']}")
    lines.append("Thank you to everyone who voted. Local businesses, groups and event planners: these answers come straight "
                 "from your neighbors, so use them. A new question goes up every Monday at sunnymansfield.com/poll.html. "
                 "Have an idea for a question? Send it to hello@sunnymansfield.com.")
    return title, " ".join(lines)


def fb_message(poll, last=None):
    """Monday's Facebook post: this week's question, and last week's top answer if there was one."""
    lines = [f"📊 This week's Sunny Mansfield poll: {poll['q']}", ""]
    lines += [f"• {c}" for c in poll["options"]] + ([f"• {poll['other']}"] if poll.get("other") else [])
    lines += ["", "Vote in 5 seconds 👉 sunnymansfield.com/poll.html (or tell us in the comments!)"]
    h = headline(last) if last else None
    if h:
        lines += ["", f"Last week we asked \"{last['q']}\" and {last['total']} of you answered. Top pick: {h[0]} ({h[1]}%). "
                      f"Full results on the poll page."]
    lines += ["", "#Mansfield #MansfieldOhio #RichlandCounty #SunnyMansfield"]
    return "\n".join(lines)


def roundup_block(P, results, today=None):
    """What the Sunny Roundup newsletter shows: the question to vote on this week and the latest results."""
    today = today or today_et()
    # The roundup is saved Sunday evening and read during the week, so on Sunday it shows the question that opens Monday.
    poll = poll_for(P, monday_of(today) + timedelta(days=7)) if P and today.weekday() == 6 else current(P, today)
    if not poll:
        return None
    out = {"q": poll["q"], "url": "https://sunnymansfield.com/poll.html", "opens": poll["opens"].isoformat(),
           "closes": poll["closes"].isoformat()}
    if results and results[0].get("total", 0) >= MIN_SHOWN and (h := headline(results[0])):
        out["last"] = {"q": results[0]["q"], "top": h[0], "pct": h[1], "total": results[0]["total"]}
    return out


def bars(result, limit=None):
    rows = ranked(result)[:limit] if limit else ranked(result)
    return "".join(f'<li><span class="pl-bar" style="--w:{p}%"></span><span class="pl-c">{e(c)}</span>'
                   f'<span class="pl-n">{p}%</span></li>' for c, v, p in rows)


def home_box(cfg, P, results=(), today=None):
    """The front page's poll spot, laid out like the Donate and Adopt-a-Paw boxes: the question with its answers as
    one-tap buttons. Each answer is a plain link to poll.html with that answer picked (no script on the front page)."""
    poll = current(P, today)
    if not poll:
        return ""
    site = cfg["site_url"].rstrip("/")
    url = f"{site}/{PAGE}"
    picks = "".join(f'<a class="pl-pick" href="{e(url)}?pick={quote(c)}#vote">{e(c)}</a>' for c in poll["choices"])
    last = ""
    if results and results[0].get("total", 0) >= MIN_SHOWN and (h := headline(results[0])):
        last = (f'<p class="pl-last">Last week, &ldquo;{e(results[0]["q"])}&rdquo; <b>{e(h[0])}</b> won with {h[1]}% of '
                f'{results[0]["total"]} votes. <a class="link" href="{e(url)}#past">See results</a></p>')
    return (f'<section class="wrap givebox pl-home" id="weekly-poll"><div class="rail-head"><h2 class="label">Weekly poll</h2>'
            f'<a class="link" href="{e(url)}">Poll page</a></div><div class="give"><div class="give-top"><div>'
            f'<span class="script">Have your say!</span><h2 class="retro sm">{e(poll["q"])}</h2>'
            f'<p>Tap an answer to vote. Anonymous, one vote per device, closes Sunday, {e(nice(poll["closes"]))}.</p></div></div>'
            f'<div class="pl-picks">{picks}</div>{last}</div></section><style>{HOME_CSS}</style>')


HOME_CSS = """.pl-picks{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:10px}
.pl-pick{display:flex;align-items:center;gap:10px;padding:12px 14px;background:#fff;border:1px solid var(--border-subtle);color:inherit;
text-decoration:none;font-size:16px;line-height:1.25}
.pl-pick::before{content:"";flex:0 0 16px;height:16px;border:2px solid var(--secondary);border-radius:50%;box-sizing:border-box}
.pl-pick:hover,.pl-pick:focus-visible{border-color:var(--secondary);box-shadow:0 0 0 1px var(--secondary) inset}
.pl-pick:hover::before{background:radial-gradient(circle,var(--secondary) 0 3px,transparent 4px)}
.pl-home .pl-last{margin:12px 0 0;font-size:14px;color:var(--text-2)}
.pl-home .give-top .retro{line-height:1.12}
@media (max-width:600px){.pl-picks{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.pl-pick{padding:10px;font-size:15px;gap:8px}}"""


CSS = """
.pl-form{display:grid;gap:10px;max-width:560px}
.pl-opt{display:flex;gap:12px;align-items:center;justify-content:flex-start;text-align:left;padding:12px 14px;background:#fff;border:1px solid var(--border-subtle);cursor:pointer;font-size:17px}
.pl-opt:has(input:checked){border-color:var(--secondary);box-shadow:0 0 0 2px var(--secondary) inset}
.pl-form .pl-opt input[type=radio]{accent-color:var(--secondary);width:20px;height:20px;min-width:0;flex:0 0 20px;margin:0;padding:0}
.pl-opt span{flex:1;text-align:left}
.pl-form textarea,.pl-form input[type=text]{font:16px var(--sans);padding:10px 12px;border:1px solid var(--border-subtle);width:100%;box-sizing:border-box}
.pl-form textarea{min-height:70px}
.pl-msg{min-height:1.4em;font-size:14px}
.pl-bars{list-style:none;margin:0;padding:0;display:grid;gap:8px;max-width:560px}
.pl-bars li{position:relative;display:flex;justify-content:space-between;gap:12px;padding:10px 12px;background:#fff;border:1px solid var(--border-subtle);overflow:hidden}
.pl-bar{position:absolute;inset:0 auto 0 0;width:var(--w);background:rgba(217,83,30,.16)}
.pl-c,.pl-n{position:relative}.pl-n{font-weight:700}
.pl-past{display:grid;gap:22px;grid-template-columns:repeat(auto-fill,minmax(300px,1fr))}
.pl-past h3{font:700 19px/1.3 var(--serif);margin:0 0 4px}.pl-past .hint{margin:0 0 8px}
"""


def page(cfg, P, results, today=None):
    """Inner HTML and script for poll.html."""
    poll = current(P, today)
    site = cfg["site_url"].rstrip("/")
    conf = json.dumps({"url": cfg["supabase_url"], "key": cfg["supabase_anon_key"], "id": poll["id"],
                       "choices": poll["choices"], "other": poll.get("other") or ""})
    opts = "".join(f'<label class="pl-opt"><input type="radio" name="choice" value="{e(c)}" required><span>{e(c)}</span></label>'
                   for c in poll["choices"])
    other = (f'<input type="text" name="other_text" maxlength="200" placeholder="What else? (only our editors see this)" '
             f'aria-label="Something else" hidden>' if poll.get("other") else "")
    note = (f'<textarea name="note" maxlength="500" placeholder="{e(poll["note"])}" aria-label="{e(poll["note"])}"></textarea>'
            if poll.get("note") else "")
    past = "".join(f'<div><h3>{e(r["q"])}</h3><p class="hint">{r["total"]} votes · week of {e(nice(r["id"]))}</p>'
                   f'<ul class="pl-bars">{bars(r)}</ul></div>' for r in results[:12])
    inner = f"""<section class="wrap pagehead"><span class="script">Have your say</span><h1 class="retro sm">Weekly Poll</h1>
<p class="intro">One quick question about life in Mansfield and Richland County, every week. Your answers shape what we cover and
show local businesses and groups what neighbors want. A new question goes up every Monday.</p></section>
<section class="wrap" id="vote"><div class="box"><span class="caps kicker">Poll #{poll['n']} · closes Sunday, {e(nice(poll['closes']))}</span>
<h2 class="hed">{e(poll['q'])}</h2>
<form class="pl-form" id="pl-form">{opts}{other}{note}
<button class="btn solid" type="submit">Vote</button><p class="pl-msg" role="status"></p></form>
<div id="pl-live" hidden><ul class="pl-bars" id="pl-bars"></ul><p class="hint" id="pl-total"></p>
<p><button class="link" type="button" id="pl-change">Change my answer</button> ·
<a class="link" href="https://www.facebook.com/sharer/sharer.php?u={e(site)}/{PAGE}">Share the poll on Facebook</a></p></div>
<p class="hint">Anonymous: we never ask who you are. One vote per device; you can change it until Sunday.</p></div></section>
{f'<section class="wrap" id="past"><h2 class="sechead">Past results</h2><div class="pl-past">{past}</div></section>' if past else ''}
<style>{CSS}</style>"""
    script = """<script>(()=>{const C=__CONF__;const sb=supabase.createClient(C.url,C.key);
const $=s=>document.querySelector(s),form=$('#pl-form'),live=$('#pl-live'),msg=form.querySelector('.pl-msg'),other=form.querySelector('[name=other_text]');
const esc=t=>String(t??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const store=(k,v)=>{try{if(v===undefined)return localStorage.getItem(k);localStorage.setItem(k,v)}catch(_){return null}};
let dev=store('sm-poll-device');if(!dev){dev=(crypto.randomUUID?crypto.randomUUID():String(Math.random()).slice(2)+Date.now()+String(Math.random()).slice(2));store('sm-poll-device',dev)}
const voted='sm-poll-'+C.id;
async function show(){const {data,error}=await sb.from('poll_results').select('choice,votes').eq('poll_id',C.id);
 if(error){$('#pl-total').textContent='Results are taking a break. Try again in a minute.';return}
 const n={};C.choices.forEach(c=>n[c]=0);(data||[]).forEach(r=>{if(r.choice in n)n[r.choice]+=r.votes;else if(C.other)n[C.other]+=r.votes});
 const tot=Object.values(n).reduce((a,b)=>a+b,0),mine=store(voted);
 $('#pl-bars').innerHTML=Object.entries(n).sort((a,b)=>b[1]-a[1]).map(([c,v])=>{const p=tot?Math.round(100*v/tot):0;
  return `<li><span class="pl-bar" style="--w:${p}%"></span><span class="pl-c">${esc(c)}${c===mine?' ✓':''}</span><span class="pl-n">${p}%</span></li>`}).join('');
 $('#pl-total').textContent=`${tot.toLocaleString()} vote${tot===1?'':'s'} so far. Thanks for weighing in!`;form.hidden=true;live.hidden=false}
form.addEventListener('change',()=>{if(other)other.hidden=form.choice.value!==C.other});
form.addEventListener('submit',async ev=>{ev.preventDefault();const choice=form.choice.value;if(!choice){msg.textContent='Pick an answer first.';return}
 const parts=[other&&!other.hidden?other.value.trim():'',form.note?form.note.value.trim():''].filter(Boolean);msg.textContent='Counting…';
 const {error}=await sb.rpc('poll_vote',{p_poll:C.id,p_choice:choice,p_device:dev,p_note:parts.join(' | ')||null});
 if(error){msg.textContent=error.message||'Something went wrong. Try again.';return}
 store(voted,choice);msg.textContent='';show();if(window.gtag)gtag('event','poll_vote',{poll_id:C.id})});
$('#pl-change').addEventListener('click',()=>{live.hidden=true;form.hidden=false});
const pick=new URLSearchParams(location.search).get('pick');const r=pick&&[...form.choice].find(x=>x.value===pick);
if(r){r.checked=true;form.dispatchEvent(new Event('change'))}
if(store(voted)&&!r)show()})()</script>""".replace("__CONF__", conf)
    return inner, script


def write(cfg, P, results, out, stories, shell, sb_js, rebase=lambda t: t, today=None):
    """poll.html while polls are on."""
    poll = current(P, today)
    if not poll:
        return False
    inner, script = page(cfg, P, results, today)
    site = cfg["site_url"].rstrip("/")
    html = shell(cfg, f"Weekly Poll: {poll['q']} · {cfg['site_name']}",
                 f"This week's Sunny Mansfield community poll: {poll['q']} Vote in seconds and see what neighbors in "
                 f"Mansfield and Richland County think.", f"{site}/{PAGE}", inner, stories,
                 extra=f'<script src="{sb_js}"></script>' + script)
    (Path(out) / PAGE).write_text(rebase(html))
    return True
