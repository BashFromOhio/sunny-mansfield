"""Best of Mansfield voting page (growth plan automation 12), used by build.py.

The contest is set in config.json:
  "best_of": {"live": true, "id": "2027", "title": "Best of Mansfield 2027",
              "nominate_from": "2027-05-03", "nominate_until": "2027-05-23", "vote_until": "2027-06-13",
              "categories": ["Best Coffee", "Best Pizza", ...]}
Phases (Mansfield dates): before nominate_from "coming soon"; nominate_from..nominate_until people nominate AND vote;
until vote_until voting only; after that the winners show. "live": false hides the page and closes the function.

Writes best-of.html and best-of.json (which the "bestof" Supabase function reads to check dates and categories).
Votes and nominations go through supabase/functions/bestof with a 6-digit email code; see supabase/best-of-mansfield.sql.
"""
import json
from datetime import date, datetime
from html import escape as e
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")


def contest(cfg):
    c = cfg.get("best_of") or {}
    need = ("id", "title", "nominate_from", "nominate_until", "vote_until", "categories")
    return c if c.get("live") and all(c.get(k) for k in need) else None


def phase(c, today=None):
    if not c:
        return "closed"
    d = (today or datetime.now(EASTERN).date()).isoformat()
    if d < c["nominate_from"]:
        return "soon"
    if d <= c["nominate_until"]:
        return "nominate"
    if d <= c["vote_until"]:
        return "vote"
    return "winners"


def nice(d):
    return date.fromisoformat(d).strftime("%A, %B %-d")


def add_to_menu(cfg, nav):
    """Put "Best of Mansfield" first in the Community drop-down while a contest is on."""
    if not contest(cfg):
        return
    for key, val in nav:
        if key == "Community" and isinstance(val, list) and ("best-of.html", "Best of Mansfield") not in val:
            val.insert(0, ("best-of.html", "Best of Mansfield"))


CSS = """
.bom-cats{display:grid;gap:22px;grid-template-columns:repeat(auto-fill,minmax(300px,1fr))}
.bom-cat h3{font:700 20px/1.25 var(--serif);margin:0 0 8px}
.bom-list{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.bom-list li{display:grid;grid-template-columns:28px 1fr auto auto;gap:10px;align-items:center;padding:8px 10px;background:var(--tertiary);border:1px solid var(--border-subtle);border-radius:8px;corner-shape:squircle}
.bom-list .rank{font:700 16px var(--serif);color:var(--secondary);text-align:center}
.bom-list .who b{display:block}.bom-list .who small{color:var(--text-2)}
.bom-list .votes{font:700 14px var(--sans);white-space:nowrap}
.bom-empty{color:var(--text-2);font-size:14px}
.bom-form{display:grid;gap:10px;max-width:520px}
.bom-form input,.bom-form select{font:16px var(--sans);padding:10px 12px;border:1px solid var(--border-subtle);border-radius:8px;corner-shape:squircle;width:100%;box-sizing:border-box}
.bom-form label.check{display:flex;gap:8px;align-items:center;font-size:14px}
.bom-form label.check input{width:auto}
dialog.bom-dlg{border:0;border-radius:12px;corner-shape:squircle;padding:22px;max-width:420px;width:calc(100% - 32px)}
dialog.bom-dlg::backdrop{background:rgba(30,20,10,.55)}
.bom-msg{min-height:1.4em;font-size:14px}
.bom-win{font-size:22px}
@supports (corner-shape:squircle){.bom-list li,.bom-form input,.bom-form select{border-radius:12px}dialog.bom-dlg{border-radius:17px}}
"""


def page(cfg, c, today=None):
    """The inner HTML and script for best-of.html."""
    ph = phase(c, today)
    site = cfg["site_url"].rstrip("/")
    conf = json.dumps({"url": cfg["supabase_url"], "key": cfg["supabase_anon_key"], "contest": c["id"], "phase": ph,
                       "cats": c["categories"]})
    intro = {
        "soon": f"Nominations open {nice(c['nominate_from'])}. Get ready to name your favorite Mansfield-area places!",
        "nominate": f"Nominate your favorite local businesses, places and groups, then vote every day. Nominations close "
                    f"{nice(c['nominate_until'])}; voting runs through {nice(c['vote_until'])}.",
        "vote": f"Nominations are in. Vote for your favorites once a day in every category through {nice(c['vote_until'])}.",
        "winners": "The votes are in! Here are this year's winners, picked by neighbors.",
    }[ph]
    opts = "".join(f'<option>{e(x)}</option>' for x in c["categories"])
    nominate = (f"""<section class="wrap"><div class="box"><span class="caps kicker">Nominate</span><h2 class="hed">Who's the best?</h2>
<p class="hint">Nominate a business, place, team or group (not a private person). We'll email you a code to confirm.</p>
<form class="bom-form" id="bom-nom"><select name="category" required aria-label="Category"><option value="">Pick a category</option>{opts}</select>
<input name="name" required maxlength="80" placeholder="Name of the business or place" aria-label="Name">
<input name="town" maxlength="60" placeholder="Town (optional)" aria-label="Town">
<input name="link" type="url" maxlength="300" placeholder="Website or Facebook page (optional)" aria-label="Link">
<input name="email" type="email" required placeholder="Your email (never shown)" aria-label="Your email" autocomplete="email">
<label class="check"><input type="checkbox" name="newsletter" checked> Also send me the free Sunny Roundup every Sunday</label>
<button class="btn solid" type="submit">Nominate</button><p class="bom-msg" role="status"></p></form></div></section>"""
                if ph == "nominate" else "")
    inner = f"""<section class="wrap pagehead"><span class="script">Vote local</span><h1 class="retro sm">{e(c['title'])}</h1>
<p class="intro">{e(intro)}</p></section>
{nominate}
<section class="wrap"><h2 class="sechead">{'Winners' if ph == 'winners' else 'Leaderboard'}</h2>
<p class="hint">{'One vote per email in each category, every day. Live counts update as votes come in.' if ph in ('nominate', 'vote') else ''}</p>
<div class="bom-cats" id="bom-board"><p class="bom-empty">Loading…</p></div></section>
<dialog class="bom-dlg" id="bom-dlg"><form class="bom-form" id="bom-vote" method="dialog">
<h2 class="hed" id="bom-dlg-title">Vote</h2>
<div data-step="email"><input name="email" type="email" required placeholder="Your email (never shown)" aria-label="Your email" autocomplete="email">
<label class="check"><input type="checkbox" name="newsletter" checked> Also send me the free Sunny Roundup</label>
<button class="btn solid" type="submit">Email me a code</button></div>
<p class="bom-msg" role="status"></p><button class="btn" type="button" data-close>Cancel</button></form></dialog>
<dialog class="bom-dlg" id="bom-code"><form class="bom-form" id="bom-codeform" method="dialog">
<h2 class="hed">Check your email</h2><p class="hint">Type the 6-digit code we just sent you.</p>
<input name="code" inputmode="numeric" pattern="[0-9]{{6}}" maxlength="6" required placeholder="123456" aria-label="Code" autocomplete="one-time-code">
<button class="btn solid" type="submit">Confirm</button><p class="bom-msg" role="status"></p><button class="btn" type="button" data-close>Cancel</button></form></dialog>
<section class="wrap"><p class="note" style="text-align:center">Share the ballot: <a class="link" href="https://www.facebook.com/sharer/sharer.php?u={e(site)}/best-of.html">post it on Facebook</a>
and ask friends to vote for your favorites.</p></section>
<style>{CSS}</style>"""
    script = """<script>(()=>{const C=__CONF__;const sb=supabase.createClient(C.url,C.key);
const $=s=>document.querySelector(s),board=$('#bom-board'),dlg=$('#bom-dlg'),codeDlg=$('#bom-code');let ticket=null,after=null;
const esc=t=>String(t??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const call=async body=>{const {data,error}=await sb.functions.invoke('bestof',{body});if(error){let x='';try{x=(await error.context.json()).error}catch(_){}throw new Error(x||error.message)}return data};
const saved=()=>{try{return localStorage.getItem('sm-bom-email')||''}catch(_){return ''}};
const remember=v=>{try{localStorage.setItem('sm-bom-email',v)}catch(_){}};
async function load(){const {data,error}=await sb.from('bom_leaderboard').select('*').eq('contest',C.contest).order('votes',{ascending:false});
 if(error){board.innerHTML='<p class="bom-empty">The leaderboard is taking a break. Try again in a minute.</p>';return}
 const voting=C.phase==='nominate'||C.phase==='vote';
 board.innerHTML=C.cats.map(cat=>{const rows=(data||[]).filter(r=>r.category===cat);const list=rows.length?rows.slice(0,C.phase==='winners'?3:25).map((r,i)=>
  `<li><span class="rank">${C.phase==='winners'&&i===0?'<span class="bom-win">🏆</span>':i+1}</span><span class="who"><b>${esc(r.name)}</b>${r.town?`<small>${esc(r.town)}</small>`:''}</span>`+
  `<span class="votes">${r.votes.toLocaleString()} vote${r.votes===1?'':'s'}</span>`+
  (voting?`<button class="btn sm solid" type="button" data-vote="${r.id}" data-name="${esc(r.name)}">Vote</button>`:'<span></span>')+'</li>').join('')
  :`<p class="bom-empty">${C.phase==='nominate'?'No nominations yet. Be the first!':'No nominees.'}</p>`;
  return `<div class="bom-cat"><h3>${esc(cat)}</h3><ul class="bom-list">${list}</ul></div>`}).join('')}
function askCode(t,done){ticket=t;after=done;codeDlg.querySelector('.bom-msg').textContent='';codeDlg.querySelector('[name=code]').value='';codeDlg.showModal()}
document.addEventListener('click',ev=>{const v=ev.target.closest('[data-vote]');if(v){dlg.dataset.id=v.dataset.vote;$('#bom-dlg-title').textContent='Vote for '+v.dataset.name;
  dlg.querySelector('[name=email]').value=saved();dlg.querySelector('.bom-msg').textContent='';dlg.showModal()}
 const x=ev.target.closest('[data-close]');if(x)x.closest('dialog').close()});
$('#bom-vote').addEventListener('submit',async ev=>{ev.preventDefault();const f=ev.target,m=f.querySelector('.bom-msg');m.textContent='Sending…';
 try{const email=f.email.value.trim();remember(email);const r=await call({action:'vote',nominee:dlg.dataset.id,email,newsletter:f.newsletter.checked});
  dlg.close();askCode(r.ticket,()=>{load();toast('Vote counted! Come back tomorrow to vote again.')})}catch(err){m.textContent=err.message||err}});
$('#bom-codeform').addEventListener('submit',async ev=>{ev.preventDefault();const f=ev.target,m=f.querySelector('.bom-msg');m.textContent='Checking…';
 try{await call({action:'confirm',ticket,code:f.code.value.trim()});codeDlg.close();after&&after()}catch(err){m.textContent=err.message||err}});
const nom=$('#bom-nom');if(nom){nom.email.value=saved();nom.addEventListener('submit',async ev=>{ev.preventDefault();const f=ev.target,m=f.querySelector('.bom-msg');m.textContent='Sending…';
 try{const email=f.email.value.trim();remember(email);const r=await call({action:'nominate',category:f.category.value,name:f.name.value,town:f.town.value,link:f.link.value,email,newsletter:f.newsletter.checked});
  m.textContent='';askCode(r.ticket,()=>{f.name.value='';f.town.value='';f.link.value='';load();toast('Nominated! Now vote for them, and share the ballot.')})}catch(err){m.textContent=err.message||err}})}
function toast(t){const el=document.getElementById('toast');if(!el){alert(t);return}el.textContent=t;el.hidden=false;setTimeout(()=>el.hidden=true,5000)}
load();if(C.phase!=='winners')setInterval(load,60000)})()</script>""".replace("__CONF__", conf)
    return inner, script


def write(cfg, out, stories, shell, sb_js, rebase=lambda t: t):
    """best-of.json always (the function reads it); best-of.html only while a contest is live."""
    raw = cfg.get("best_of") or {}
    (out / "best-of.json").write_text(json.dumps(
        {k: raw.get(k) for k in ("id", "title", "live", "nominate_from", "nominate_until", "vote_until", "categories")}))
    c = contest(cfg)
    if not c:
        return False
    inner, script = page(cfg, c)
    site = cfg["site_url"].rstrip("/")
    html = shell(cfg, f"{c['title']} · {cfg['site_name']}",
                 f"Nominate and vote for the best local businesses and places in Mansfield and Richland County.",
                 f"{site}/best-of.html", inner, stories, extra=f'<script src="{sb_js}"></script>' + script)
    (out / "best-of.html").write_text(rebase(html))
    return True
