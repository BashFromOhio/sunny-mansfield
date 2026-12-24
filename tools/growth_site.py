"""The site side of the Facebook growth automations (tools/growth50.py). Runs right after build.py, before the tests
and the deploy, and changes the built pages only for the jobs switched on in the repo variable GROWTH_JOBS:

  #21  share.html: a page for people we featured, with their story's photo, a caption ready to copy and one-tap
       Facebook sharing. The "You're featured" email links to it (tools/featured_notify.py).
  #26  a small "Follow us on Facebook" bar once a reader opens their second story (never again for 30 days if closed).
  #27  every Facebook share button on story pages carries utm tags and counts a GA4 "share" event.
  #28  each recent neighbor story gets its own Facebook share picture with a "Follow Sunny Mansfield" strip.

Usage: python3 tools/growth_site.py site
"""
import json
import re
import sys
import urllib.parse
from html import escape as e
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402
import growth50  # noqa: E402

OG_LIMIT = 60   # newest neighbor stories that get a share picture each build


def follow_bar_js(page_url):
    """#26. Counts story pages read in this browser; on the second one, a bar invites the reader to follow."""
    return ("<script>(function(){try{var k='sm_reads',n=+(localStorage.getItem(k)||0)+1;localStorage.setItem(k,n);"
            "var shut=+(localStorage.getItem('sm_fb_bar')||0);if(n<2||Date.now()-shut<2592e6)return;"
            "var b=document.createElement('div');b.className='fbbar';b.setAttribute('role','region');b.setAttribute('aria-label','Follow on Facebook');"
            "b.innerHTML='<span>Like good news? Get it in your feed.</span><a class=\"btn solid sm\" href=\""
            + e(page_url) + "\" target=\"_blank\" rel=\"noopener\" data-fbbar>Follow on Facebook</a>"
            "<button type=\"button\" class=\"close\" aria-label=\"Close\">&times;</button>';"
            "document.body.appendChild(b);b.querySelector('.close').onclick=function(){localStorage.setItem('sm_fb_bar',Date.now());b.remove()};"
            "b.querySelector('[data-fbbar]').onclick=function(){localStorage.setItem('sm_fb_bar',Date.now());"
            "if(window.gtag)gtag('event','follow_click',{method:'facebook',placement:'follow_bar'})};}catch(x){}})();</script>"
            "<style>.fbbar{position:fixed;left:12px;right:12px;bottom:12px;z-index:50;display:flex;gap:10px;align-items:center;"
            "justify-content:center;flex-wrap:wrap;padding:10px 44px 10px 14px;background:#012438;color:#fff;border-radius:12px;"
            "box-shadow:0 6px 24px rgba(1,36,56,.3);font-size:15px;max-width:640px;margin:0 auto}"
            ".fbbar .close{position:absolute;right:8px;top:6px;background:none;border:0;color:#fff;font-size:24px;cursor:pointer}</style>")


SHARE_JS = ("<script>document.addEventListener('click',function(ev){var a=ev.target.closest&&ev.target.closest('a[href*=\"facebook.com/sharer\"]');"
            "if(a&&window.gtag)gtag('event','share',{method:'facebook',content_type:'story',item_id:location.pathname})});</script>")


def tag_share_links(html):
    """#27: add utm tags to the story address inside Facebook share links (so GA4 shows which shares brought readers)."""
    def fix(m):
        u = urllib.parse.unquote(m.group(2))
        if "utm_source=" in u:
            return m.group(0)
        u += ("&" if "?" in u else "?") + "utm_source=facebook&utm_medium=share&utm_campaign=story-share"
        return m.group(1) + urllib.parse.quote(u, safe="")
    return re.sub(r'(https://www\.facebook\.com/sharer/sharer\.php\?u=)([^"&\s]+)', fix, html)


def share_page(cfg):
    """#21: /share.html?u=<story address>. Everything happens in the browser from search.json, so it works for any story."""
    site = cfg["site_url"].rstrip("/")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Share your story · {e(cfg['site_name'])}</title><meta name="robots" content="noindex">
<style>body{{margin:0;font:16px/1.5 Arial,Helvetica,sans-serif;background:#f5fcfe;color:#012438}}main{{max-width:560px;margin:0 auto;padding:22px}}
h1{{font:700 26px/1.2 Georgia,serif}}img{{width:100%;border-radius:10px}}textarea{{width:100%;min-height:120px;font:inherit;padding:10px;border-radius:8px;border:1px solid #9bb}}
.b{{display:inline-block;padding:12px 18px;border-radius:999px;font-weight:700;text-decoration:none;color:#fff;margin:6px 6px 0 0;border:0;cursor:pointer;font-size:16px}}</style></head>
<body><main><h1>Share your story</h1><p id="t">Loading…</p><img id="i" alt="" hidden>
<p><b>A caption you can use</b> (change it however you like):</p><textarea id="c"></textarea>
<p><button class="b" style="background:#012438" id="copy" type="button">Copy caption</button>
<a class="b" style="background:#1877f2" id="fb" href="#" target="_blank" rel="noopener">Share on Facebook</a></p>
<p style="font-size:14px">Tip: copy the caption first, then paste it into the Facebook post.</p>
<p><a href="{e(site)}/">Back to Sunny Mansfield</a></p></main>
<script>(function(){{var u=new URLSearchParams(location.search).get('u')||'';
fetch('{e(site)}/search.json').then(function(r){{return r.json()}}).then(function(all){{
var s=all.find(function(x){{return x.u===u}});if(!s){{document.getElementById('t').textContent='We couldn\\'t find that story.';return}}
document.getElementById('t').textContent=s.t;var i=document.getElementById('i');if(s.i){{i.src=s.i;i.hidden=false}}
var link=u+(u.indexOf('?')<0?'?':'&')+'utm_source=facebook&utm_medium=share&utm_campaign=featured-share';
document.getElementById('c').value='So proud to be on Sunny Mansfield! \\u2600\\ufe0f '+s.t+'\\n\\n'+link;
document.getElementById('fb').href='https://www.facebook.com/sharer/sharer.php?u='+encodeURIComponent(link);
document.getElementById('fb').onclick=function(){{if(window.gtag)gtag('event','share',{{method:'facebook',content_type:'featured'}})}};
document.getElementById('copy').onclick=function(){{navigator.clipboard.writeText(document.getElementById('c').value);this.textContent='Copied!'}};
}})}})();</script></body></html>"""


def og_card(photo_path, out_path):
    """#28: 1200 x 630, the story's photo filling it, a navy strip along the bottom: Follow Sunny Mansfield on Facebook."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    im = ImageOps.exif_transpose(Image.open(photo_path)).convert("RGB")
    im = ImageOps.fit(im, (1200, 630), Image.LANCZOS, centering=(0.5, 0.4))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 560, 1200, 630], fill=(1, 36, 56))
    d.rectangle([0, 556, 1200, 560], fill=(217, 83, 30))
    try:
        f = ImageFont.truetype(str(auto.HERE / "brand" / "fonts" / "Franklin.ttf"), 30)
    except OSError:
        f = ImageFont.load_default()
    text = "☀ Follow Sunny Mansfield on Facebook for daily good news"
    w = d.textlength(text, font=f)
    d.text(((1200 - w) / 2, 576), text, fill=(255, 255, 255), font=f)
    im.save(out_path, quality=84)


def main(site):
    site = Path(site)
    cfg = auto.config()
    jobs = {n for n in (21, 26, 27, 28) if growth50.enabled(n)}
    print(f"Growth site pieces on: {sorted(jobs) or 'none'}")
    if not jobs:
        return 0
    base = cfg["site_url"].rstrip("/")
    if 21 in jobs:
        (site / "share.html").write_text(share_page(cfg))
    stories = []
    try:
        stories = json.loads((site / "search.json").read_text())
    except (OSError, ValueError):
        pass
    og_for = {}
    if 28 in jobs:
        (site / "og").mkdir(exist_ok=True)
        made = 0
        for s in stories:
            if made >= OG_LIMIT:
                break
            img, url = s.get("i") or "", s.get("u") or ""
            m = re.search(r"/s/([0-9a-f]+)\.html$", url)
            path = urllib.parse.urlsplit(img).path.lstrip("/") if growth50.is_ours(img, base) else ""
            if not (m and path and (site / path).is_file()):
                continue
            try:
                og_card(site / path, site / "og" / f"s-{m.group(1)}.jpg")
                og_for[m.group(1)] = f"{base}/og/s-{m.group(1)}.jpg"
                made += 1
            except Exception as x:
                print(f"  #28 share picture for {m.group(1)} skipped: {x}")
        print(f"  #28 made {made} share pictures")
    bar = follow_bar_js(cfg.get("facebook_page", "")) if 26 in jobs and cfg.get("facebook_page") else ""
    changed = 0
    for page in (site / "s").glob("*.html"):
        html = original = page.read_text()
        if 27 in jobs:
            html = tag_share_links(html)
            html = html.replace("</body>", SHARE_JS + "</body>", 1)
        if bar:
            html = html.replace("</body>", bar + "</body>", 1)
        if page.stem in og_for:
            html = re.sub(r'(<meta property="og:image" content=")[^"]*(")', lambda m: m.group(1) + og_for[page.stem] + m.group(2), html, count=1)
            if 'og:image:width' not in html:
                html = html.replace('<meta property="og:image:alt"', '<meta property="og:image:width" content="1200">'
                                    '<meta property="og:image:height" content="630"><meta property="og:image:alt"', 1)
        if html != original:
            page.write_text(html)
            changed += 1
    print(f"  story pages changed: {changed}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "site"))
