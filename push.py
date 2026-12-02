"""Web push alerts: "Get alerts" for new Sunny Mansfield stories, on phones and computers.

Standard Web Push (the Push API with VAPID keys). No third-party push service and no per-subscriber fees.
- The site (this file, called from build.py) writes:
    sw.js                  the service worker that shows each alert and opens the story when it's tapped
    manifest.webmanifest   lets iPhones add the site to the Home Screen, which Apple requires for web alerts
    push.json              the neighbor stories that can go out as alerts (newest first)
  and adds the "Get alerts" button, the opt-in card and their script to every page.
- A reader who taps "Turn on" is saved in Supabase (push_subscribe in supabase/schema.sql). Their browser's
  push address and keys are all we keep: no name, no email.
- The Supabase function supabase/functions/push (run by pg_cron every 15 minutes) reads push.json and sends
  each new story once, 8 a.m. to 9 p.m. Eastern, at most 2 a day, at least 2 hours apart.

config.json "push_public_key" is the VAPID public key (meant to be public). The private key lives only in the
Supabase Vault. Leave push_public_key empty to turn the whole feature off.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from html import escape as e

ALERT_SECTIONS_SKIP = {"sales"}  # garage-sale posts stay on the site; they aren't alert-worthy
WINDOW_DAYS = 7  # an editor may approve a post a few days after it was sent in

BELL = ('<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 22a2.5 2.5 0 0 0 2.45-2h-4.9A2.5 2.5 0 0 0 12 22zm7-6V11a7 '
        '7 0 0 0-5.5-6.84V3a1.5 1.5 0 0 0-3 0v1.16A7 7 0 0 0 5 11v5l-2 2v1h18v-1z"/></svg>')

CSS = """
.pushbtn{display:inline-flex;align-items:center;gap:6px;min-height:44px;padding:0 4px;background:none;border:0;color:inherit;
  font:600 13px/1.6 var(--sans);cursor:pointer;text-decoration:underline;text-underline-offset:3px}
.pushbtn svg{width:16px;height:16px;fill:currentColor}
.pushbtn[aria-pressed="true"]{text-decoration:none}
.pushbtn:focus-visible,.pushask .btn:focus-visible{outline:none;box-shadow:var(--ring)}
.pushask{position:fixed;z-index:19;right:max(16px,env(safe-area-inset-right,0px));bottom:calc(16px + env(safe-area-inset-bottom,0px));
  width:min(360px,calc(100vw - 32px));background:var(--tertiary);color:var(--text);border:2px solid var(--primary);padding:16px 18px 14px}
.pushask[hidden]{display:none}
.pushask .hed{font:700 19px/1.25 var(--serif);margin:0 0 6px;display:flex;gap:8px;align-items:center}
.pushask .hed svg{width:20px;height:20px;fill:var(--secondary);flex:none}
.pushask p{margin:0 0 12px;font-size:15px;line-height:1.5}
.pushask .acts{display:flex;gap:10px;flex-wrap:wrap}
.pushask .acts .btn{flex:1 1 120px}
.pushask .x{position:absolute;top:4px;right:4px;width:44px;height:44px;border:0;background:none;font-size:22px;line-height:1;cursor:pointer;color:var(--text-2)}
.pushask .share-ico{display:inline-block;width:16px;height:16px;vertical-align:-2px}
@media (max-width:520px){.pushask{left:16px;right:16px;width:auto}}
@media print{.pushask{display:none}}
"""

SHARE_ICON = ('<svg class="share-ico" viewBox="0 0 24 24" aria-label="Share" role="img"><path fill="currentColor" d="M12 2l4 4-1.4 1.4L13 '
              '5.8V15h-2V5.8L9.4 7.4 8 6zm-7 9h4v2H7v7h10v-7h-2v-2h4v11H5z"/></svg>')


def enabled(cfg):
    return bool(cfg.get("push_public_key") and cfg.get("supabase_url") and cfg.get("supabase_anon_key"))


def head_tags(cfg):
    """The web app manifest link. iPhones only offer web alerts to sites added to the Home Screen."""
    return '\n<link rel="manifest" href="/manifest.webmanifest">' if enabled(cfg) else ""


def footer_button(cfg):
    if not enabled(cfg):
        return ""
    return (f'<nav class="legal alerts"><button class="pushbtn" type="button" data-push aria-pressed="false">{BELL}'
            '<span>Get alerts</span></button></nav>\n')


def page_bits(cfg):
    """The opt-in card and its script, added once to every page (just before </body>)."""
    if not enabled(cfg):
        return ""
    conf = json.dumps({"key": cfg["push_public_key"], "sb": cfg["supabase_url"].rstrip("/"), "k": cfg["supabase_anon_key"]})
    return f"""<aside class="pushask" id="pushask" role="dialog" aria-labelledby="pushask-h" aria-describedby="pushask-p" hidden>
<button class="x" type="button" data-push-no aria-label="Close">&times;</button>
<h2 class="hed" id="pushask-h">{BELL}<span>Get good news alerts?</span></h2>
<p id="pushask-p">We'll tell you when a new Mansfield story goes up. Two a day at most, never at night. Turn them off any time.</p>
<div class="acts"><button class="btn solid" type="button" data-push-yes>Turn on</button><button class="btn" type="button" data-push-no>Not now</button></div>
</aside>
<script>window.SM_PUSH={conf};
{CLIENT_JS}</script>"""


# Ask only when it's welcome: never on the first page of a first visit, never on top of another pop-up, never at
# page load, and the browser's own permission box only ever opens from a tap on "Turn on" or "Get alerts".
CLIENT_JS = r"""(()=>{const P=window.SM_PUSH;if(!P)return;
const q=s=>document.querySelector(s),qa=s=>[...document.querySelectorAll(s)];
const store=(k,v)=>{try{if(v===undefined)return localStorage.getItem(k);localStorage.setItem(k,v)}catch(_){return null}};
const ua=navigator.userAgent,ios=/iP(hone|od|ad)/.test(ua)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
const standalone=matchMedia('(display-mode: standalone)').matches||navigator.standalone===true;
const can='serviceWorker' in navigator&&'PushManager' in window&&'Notification' in window&&window.isSecureContext;
const install=ios&&!standalone; // iPhone and iPad: web alerts only work once the site is on the Home Screen (iOS 16.4+)
const card=q('#pushask'),DAY=864e5;
function say(m){const t=q('#toast');if(!t)return;t.textContent=m;t.hidden=false;clearTimeout(say.t);say.t=setTimeout(()=>t.hidden=true,6000)}
const key=s=>{s=(s+'='.repeat((4-s.length%4)%4)).replace(/-/g,'+').replace(/_/g,'/');return Uint8Array.from(atob(s),c=>c.charCodeAt(0))};
const rpc=(fn,body)=>fetch(P.sb+'/rest/v1/rpc/'+fn,{method:'POST',headers:{apikey:P.k,Authorization:'Bearer '+P.k,'Content-Type':'application/json'},
 body:JSON.stringify(body)}).then(r=>{if(!r.ok)throw new Error(String(r.status));return r});
const save=s=>{const j=s.toJSON();return rpc('push_subscribe',{sub_endpoint:j.endpoint,sub_p256dh:j.keys.p256dh,sub_auth:j.keys.auth})};
async function current(){if(!can)return null;const r=await navigator.serviceWorker.getRegistration('/');return r?r.pushManager.getSubscription():null}
function paint(on){qa('[data-push]').forEach(b=>{b.setAttribute('aria-pressed',on);b.querySelector('span').textContent=on?'Alerts on (tap to turn off)':'Get alerts'})}
let last=null;
function hide(snooze){if(!card||card.hidden)return;card.hidden=true;if(snooze)store('smPushSnooze',String(Date.now()+snooze*DAY));if(last&&last.focus)last.focus()}
function show(mode){if(!card)return;last=document.activeElement;const h=card.querySelector('.hed span'),p=card.querySelector('p'),yes=card.querySelector('[data-push-yes]'),no=card.querySelector('.acts [data-push-no]');
 if(mode==='ios'){h.textContent='Get alerts on your iPhone';
  p.innerHTML='First add Sunny Mansfield to your Home Screen: tap Share @SHARE@ then <b>Add to Home Screen</b>. Open it from your Home Screen and tap <b>Get alerts</b> at the bottom of the page.';
  yes.hidden=true;no.textContent='Got it'}
 card.hidden=false;(mode==='ios'?no:yes).focus()}
async function on(){
 if(install){show('ios');return}
 if(!can){say("This browser can't get alerts. Chrome, Edge, Firefox and Safari can.");return}
 let perm=Notification.permission;
 if(perm==='default')perm=await Notification.requestPermission();
 if(perm!=='granted'){hide(perm==='denied'?365:30);
  say(perm==='denied'?'Alerts are blocked for this site. Allow notifications for sunnymansfield.com in your browser settings, then tap Get alerts again.':'No problem. Tap Get alerts at the bottom of any page whenever you like.');return}
 try{const r=await navigator.serviceWorker.register('/sw.js',{scope:'/'});await navigator.serviceWorker.ready;
  const s=(await r.pushManager.getSubscription())||(await r.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key(P.key)}));
  await save(s);store('smPushSync',new Date().toDateString());hide(3650);paint(true);
  say("Alerts are on! We'll send new Mansfield stories, 2 a day at most.");if(window.gtag)gtag('event','push_subscribe')}
 catch(err){hide(0);say("Sorry, alerts couldn't be turned on just now. Please try again in a minute.")}}
async function off(){try{const s=await current();if(s){const ep=s.endpoint;await s.unsubscribe();rpc('push_unsubscribe',{sub_endpoint:ep}).catch(()=>{})}}catch(_){}
 store('smPushSnooze',String(Date.now()+3650*DAY));paint(false);say('Alerts are off. Tap Get alerts to turn them back on.');if(window.gtag)gtag('event','push_unsubscribe')}
document.addEventListener('click',ev=>{const b=ev.target.closest('[data-push]');
 if(b){b.getAttribute('aria-pressed')==='true'?off():on();return}
 if(ev.target.closest('[data-push-yes]')){on();return}
 if(ev.target.closest('[data-push-no]'))hide(install?60:30)});
document.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&card&&!card.hidden)hide(30)});
// Already subscribed: show it, and re-send the subscription once a day so the list stays current.
if(can&&Notification.permission==='granted')current().then(s=>{paint(!!s);if(s&&store('smPushSync')!==new Date().toDateString())
 save(s).then(()=>store('smPushSync',new Date().toDateString())).catch(()=>{})}).catch(()=>{});
// The offer, on its own: from the second visit on (third on iPhone, where it takes more steps), once the newsletter
// pop-up has had its turn, after 25 seconds of reading or most of the way down a story.
let visits=+store('smVisits')||0;try{if(!sessionStorage.getItem('smVisit')){sessionStorage.setItem('smVisit','1');store('smVisits',String(++visits))}}catch(_){}
const due=card&&(can||install)&&!(can&&Notification.permission!=='default')&&!(+store('smPushSnooze')>Date.now())
 &&!/admin\.html/.test(location.pathname)&&visits>=(install?3:2)&&(store('nlSnooze')||visits>=4);
if(due){let done=false;const busy=()=>document.querySelector('dialog[open]')||(q('#about')&&!q('#about').hidden);
 const go=()=>{if(done||busy())return;done=true;show(install?'ios':'ask')};setTimeout(go,25000);
 if(/\/s\//.test(location.pathname))addEventListener('scroll',()=>{if(scrollY>(document.documentElement.scrollHeight-innerHeight)*.7)go()},{passive:true})}
})();"""
CLIENT_JS = CLIENT_JS.replace("@SHARE@", SHARE_ICON.replace("'", "\\'"))


SW_JS = r"""// Sunny Mansfield service worker: shows good news alerts and opens the story when one is tapped.
// It doesn't cache pages, so the site always loads fresh.
const SB=%(sb)s,K=%(k)s,KEY=%(key)s;
const key=s=>{s=(s+'='.repeat((4-s.length%%4)%%4)).replace(/-/g,'+').replace(/_/g,'/');return Uint8Array.from(atob(s),c=>c.charCodeAt(0))};
const rpc=(fn,body)=>fetch(SB+'/rest/v1/rpc/'+fn,{method:'POST',headers:{apikey:K,Authorization:'Bearer '+K,'Content-Type':'application/json'},body:JSON.stringify(body)});
self.addEventListener('install',()=>self.skipWaiting());
self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));
self.addEventListener('push',e=>{let d={};try{d=e.data?e.data.json():{}}catch(_){d={body:e.data?e.data.text():''}}
 const o={body:d.body||'',icon:'/brand/icon-192.png',badge:'/brand/push-badge.png',tag:d.tag||'sunny-mansfield',lang:'en',
  timestamp:d.ts||Date.now(),data:{url:d.url||'/'}};if(d.image)o.image=d.image;
 e.waitUntil(self.registration.showNotification(d.title||'Sunny Mansfield',o))});
self.addEventListener('notificationclick',e=>{e.notification.close();let u;
 try{u=new URL(e.notification.data&&e.notification.data.url||'/',self.location.origin)}catch(_){u=new URL('/',self.location.origin)}
 if(u.origin!==self.location.origin)u=new URL('/',self.location.origin);
 u.searchParams.set('utm_source','push');u.searchParams.set('utm_medium','web-push');
 e.waitUntil(clients.matchAll({type:'window',includeUncontrolled:true}).then(list=>{
  for(const c of list){if(c.url.split(/[?#]/)[0]===u.href.split(/[?#]/)[0]&&'focus' in c)return c.focus()}
  return clients.openWindow(u.href)}))});
// Browsers sometimes swap a reader's push address; keep our list in step without asking them again.
self.addEventListener('pushsubscriptionchange',e=>{e.waitUntil((async()=>{
 const s=e.newSubscription||await self.registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key(KEY)});
 const j=s.toJSON();await rpc('push_subscribe',{sub_endpoint:j.endpoint,sub_p256dh:j.keys.p256dh,sub_auth:j.keys.auth});
 if(e.oldSubscription&&e.oldSubscription.endpoint!==j.endpoint)await rpc('push_unsubscribe',{sub_endpoint:e.oldSubscription.endpoint})})())});
"""


def clip(text, n):
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[:n - 1].rsplit(" ", 1)[0].rstrip(",;:.") + "…"


def alert_items(cfg, stories, page_url, now=None):
    """Neighbor stories from the last week, newest first, shaped as alerts."""
    now = now or datetime.now(timezone.utc)
    out = []
    for s in stories:
        if not s.get("community") or s.get("section") in ALERT_SECTIONS_SKIP or s["date"] < now - timedelta(days=WINDOW_DAYS):
            continue
        image = s.get("image") or ""
        out.append({"id": str(s["id"]), "title": clip(s["title"], 90), "body": clip(s.get("summary") or "", 150),
                    "url": page_url(s), "image": image if image.startswith("https://") else "",
                    "date": s["date"].astimezone(timezone.utc).isoformat(timespec="seconds")})
    return sorted(out, key=lambda x: x["date"], reverse=True)[:20]


def write_files(cfg, stories, out, page_url):
    if not enabled(cfg):
        return
    sb, k = cfg["supabase_url"].rstrip("/"), cfg["supabase_anon_key"]
    (out / "sw.js").write_text(SW_JS % {"sb": json.dumps(sb), "k": json.dumps(k), "key": json.dumps(cfg["push_public_key"])})
    (out / "manifest.webmanifest").write_text(json.dumps({
        "id": "/", "name": cfg["site_name"], "short_name": cfg["site_name"], "description": cfg.get("tagline", ""),
        "start_url": "/", "scope": "/", "display": "standalone", "background_color": "#fbf6ec", "theme_color": "#D9531E",
        "icons": [{"src": "/brand/icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "/brand/icon-512.png", "sizes": "512x512", "type": "image/png"}]}, indent=1))
    (out / "push.json").write_text(json.dumps({"built": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                               "items": alert_items(cfg, stories, page_url)}, indent=1))
