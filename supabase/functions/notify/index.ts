// New-post alerts for Bash. Run by pg_cron every 5 minutes (see supabase/alerts.sql), only when something new came in.
//
// Emails one message listing every post sent through the site since the last alert: what it is, who sent it, the photo,
// the word count, and whether it's waiting for review or already live (a verified sender's post).
//  - A post that misses the standard (no photo, or under 50 words) comes with a ready-made request to the sender, as a
//    one-tap link that opens it in your own email app. Nothing goes to the sender until you press Send yourself.
//  - A post that reads like a loss or bad news says so (the positivity check in alerts.sql holds those for an editor).
//  - Jev (TypeSafe's model, if the TYPESAFE_API_KEY secret is set) reads each story post: is it good news, how good is
//    the write-up and what's missing from it, and is the photo a real photo (not a logo, flyer or screenshot; Jev's image
//    support is still experimental, so the photo check only flags). A verified sender's post that Jev says is bad news
//    or too thin is pulled back to the review queue with the reason in review_note. Without Jev nothing changes.
// Each post is alerted once (submission_alerts). Uses the same RESEND_API_KEY secret as "reply" and "verify".
// Deploy with Verify JWT OFF: the cron job proves itself with the push_cron_key Vault secret instead.
import { createClient } from "npm:@supabase/supabase-js@2.45.4";

const SITE = Deno.env.get("SITE_URL") ?? "https://sunnymansfield.com";
const FROM = Deno.env.get("RELAY_FROM") ?? "Sunny Mansfield <hello@sunnymansfield.com>";
const TO = Deno.env.get("ALERT_EMAIL") ?? Deno.env.get("REPORT_EMAIL") ?? "hello@sunnymansfield.com";
const MIN_WORDS = 50;

type Row = {
  id: string; created_at: string; section: string; title: string; summary: string | null; photo_url: string | null;
  link: string | null; name: string | null; email: string | null; town: string | null; status: string;
  reviewed_by: string | null; words: number; quality: string | null; tone: string | null;
  jev?: Jev | null;
};
type Jev = { good: number; bad: number; writeup: number; missing: string[]; photo: number | null; pulled?: string };

// Posts that aren't stories (listings, editor tools) skip Jev, like they skip the quality standard.
const NOT_STORIES = ["Join the team", "Advertise", "Fundraiser", "Job", "Home for Rent or Sale", "Birthday", "Bracket",
  "Headline", "Link", "Hide", "Shout-Out", "Free Stuff", "Buy & Sell", "Event Flyer", "Celebration Of Life"];
const WRITEUP_LEVELS = ["Too thin: a line or two, just a name, or an ad", "Basic: says what it is, with little detail",
  "Good: a real write-up that says who, what and when", "Great: a full story a neighbor would enjoy reading"];
const PARTS: Record<string, [string, string]> = {
  who: ["Does the write-up say who it's about (the people, group or business, by name)?",
    "- Who it's about: the names of the people, group or business."],
  what: ["Does it say clearly what happened or what's happening?", "- What happened, or what's happening, in a sentence or two."],
  when_where: ["Does it say when and where it happened or is happening?", "- When and where it happened (or is happening)."],
  why: ["Does it say why it matters, or what makes it special for Mansfield?", "- Why it matters, or what makes it special for Mansfield."],
};
const PULL = { bad: 0.5, good: 0.4, writeup: 0.75 };
const PHOTO_FLAG = 0.3;  // below this, the alert says the photo may be a logo, flyer or screenshot
const PHOTO_ASK = 0.15;  // below this, the request to the sender asks for a real photo too

async function jevCall(key: string, state: unknown, questions: unknown, assets?: unknown) {
  const headers: Record<string, string> = { Authorization: `Bearer ${key}`, "Content-Type": "application/json" };
  if (assets) headers["TypeSafe-Danger-Zone-Images"] = "true";
  const r = await fetch("https://api.typesafe.ai/v1/systemone", {
    method: "POST", headers, signal: AbortSignal.timeout(20000),
    body: JSON.stringify({ model: Deno.env.get("JEV_MODEL") ?? "jev-latest", state, questions, ...(assets ? { assets } : {}) }),
  });
  if (!r.ok) throw new Error(`Jev ${r.status}: ${(await r.text()).slice(0, 200)}`);
  return (await r.json()).answers;
}

function b64(bytes: Uint8Array) {
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

const PHOTO_MAX = 4_000_000;  // bytes; Jev doesn't take bigger photos
const BATCH = 25;            // posts handled per run; the rest wait for the next run 5 minutes later
const JEV_AT_ONCE = 4;       // Jev calls running at the same time

// Read a response body, giving up (null) as soon as it passes `max` bytes. Reading it all first and checking the size
// after let one giant photo link run the function out of memory on every run (security audit, Dec 2026).
async function readCapped(res: Response, max: number): Promise<Uint8Array | null> {
  if (Number(res.headers.get("content-length") ?? 0) > max || !res.body) {
    await res.body?.cancel();
    return null;
  }
  const parts: Uint8Array[] = [];
  let got = 0;
  const reader = res.body.getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    got += value.byteLength;
    if (got > max) {
      await reader.cancel();
      return null;
    }
    parts.push(value);
  }
  const out = new Uint8Array(got);
  let at = 0;
  for (const p of parts) { out.set(p, at); at += p.byteLength; }
  return out;
}

// Run fn over items, at most `n` at a time.
async function eachLimited<T>(items: T[], n: number, fn: (x: T) => Promise<void>) {
  let next = 0;
  await Promise.all(Array.from({ length: Math.min(n, items.length) }, async () => {
    while (next < items.length) await fn(items[next++]);
  }));
}

// Is the post's first photo a real photo? null when Jev can't look (not a JPG/PNG, too big, or it failed).
// Photos in our own storage are shrunk to 1024px first (Jev turns down very large images).
async function photoCheck(key: string, url: string): Promise<number | null> {
  try {
    const small = url.includes("/storage/v1/object/public/")
      ? url.replace("/storage/v1/object/public/", "/storage/v1/render/image/public/") + "?width=1024&height=1024&resize=contain&quality=80"
      : url;
    const res = await fetch(small, { signal: AbortSignal.timeout(15000) });
    const bytes = await readCapped(res, PHOTO_MAX);
    if (!bytes) return null;
    // Go by the file's first bytes, not its name: a ".jpg" can really be a HEIC or WebP.
    const format = bytes[0] === 0xff && bytes[1] === 0xd8 ? "jpeg" : bytes[0] === 0x89 && bytes[1] === 0x50 ? "png" : null;
    if (!res.ok || !format) return null;
    const a = await jevCall(key, { photo: "post_photo_1" }, {
      real_photo: { type: "noul",
        instructions: "Is this a real photograph of people, a place, an animal or an event?",
        criteria: { true: "A real photo someone took with a camera or phone.",
                    false: "A logo, flyer, poster, screenshot, graphic, clip art, or mostly text." } },
    }, { post_photo_1: { type: "image", format, data_base64: b64(bytes) } });
    return a?.real_photo?.noul ?? null;
  } catch (_) {
    return null;
  }
}

export async function jevRead(key: string, r: Row): Promise<Jev | null> {
  if (NOT_STORIES.includes(r.section)) return null;
  try {
    const questions: Record<string, unknown> = {
      good_news: { type: "noul",
        instructions: "Is this a positive, uplifting or feel-good story that a good-news-only community site would happily share?",
        criteria: { true: "Good news: wins, helping, openings, honors, celebrations, community events, a rescue or happy ending.",
                    false: "Bad or downbeat news: a loss or defeat, crime, a crash, injury or death, a closing, layoffs, cuts, a scandal or a problem." } },
      bad_news: { type: "noul",
        instructions: "Is the main point of this story a loss, defeat, crime, accident, death, closing, layoff or other bad news?" },
      writeup: { type: "score", instructions: "How complete is this write-up as a story for a local news site?", criteria: WRITEUP_LEVELS },
    };
    for (const [k, [q]] of Object.entries(PARTS)) questions[k] = { type: "noul", instructions: q };
    const [a, photo] = await Promise.all([
      jevCall(key, { section: r.section, headline: r.title, write_up: (r.summary ?? "").slice(0, 3000), town: r.town }, questions),
      firstPhoto(r) ? photoCheck(key, firstPhoto(r)) : Promise.resolve(null),
    ]);
    return {
      good: a.good_news.noul, bad: a.bad_news.noul, writeup: a.writeup.score, photo,
      missing: Object.keys(PARTS).filter((k) => (a[k]?.noul ?? 1) < 0.5),
    };
  } catch (_) {
    return null;
  }
}

// Why a verified sender's live post should go back to the queue, or null when it's fine.
export function pullReason(j: Jev | null | undefined) {
  if (!j) return null;
  if (j.bad >= PULL.bad || j.good < PULL.good) return "Jev thinks this reads like bad news or a loss";
  // The photo check only flags (Jev's image reading is still experimental): it never takes a post down on its own.
  if (j.writeup < PULL.writeup) return "Jev thinks the write-up is too thin";
  return null;
}

function weakWriteup(r: Row) {
  return !!r.jev && r.jev.writeup < 1.5 && r.jev.missing.length > 0;
}
function fakePhoto(r: Row) {
  return !!r.jev && r.jev.photo != null && r.jev.photo < PHOTO_ASK;
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const esc = (s: unknown) =>
  String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

function sameSecret(a: string, b: string) {
  if (!a || !b || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function firstPhoto(r: Row) {
  return (r.photo_url ?? "").split(/\s+/).find((p) => p.startsWith("https://")) ?? "";
}

function hasVideo(r: Row) {
  return /^https?:\/\/(www\.|m\.)?(youtube\.com|youtu\.be)\//i.test(r.link ?? "");
}

function when(iso: string) {
  return new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", weekday: "short", hour: "numeric", minute: "2-digit",
  }).format(new Date(iso));
}

// The request to the sender, for a post that misses the standard. Bash sends it from their own email app.
export function requestDraft(r: Row) {
  const first = (r.name ?? "").trim().split(/\s+/)[0] || "there";
  const needs: string[] = [];
  if (!firstPhoto(r) && !hasVideo(r)) {
    needs.push("- A real photo: a picture of the people, the place or the event (one you took, or have permission to share).");
  } else if (fakePhoto(r)) {
    needs.push("- A real photo: the picture you sent looks like a logo, flyer or screenshot. A photo of the people, the place " +
      "or the event works best (one you took, or have permission to share).");
  }
  if ((r.words ?? 0) < MIN_WORDS) {
    needs.push(`- A fuller write-up: a few more sentences on who, what, when, where and why it matters to Mansfield ` +
      `(at least ${MIN_WORDS} words; right now it's ${r.words ?? 0}).`);
  } else if (weakWriteup(r)) {
    needs.push("- A little more in the write-up. It would help to add:", ...r.jev!.missing.map((k) => "  " + PARTS[k][1]));
  }
  const subject = `Your Sunny Mansfield post: one more thing`;
  const body = [
    `Hi ${first},`,
    "",
    `Thank you for sending "${r.title}" to Sunny Mansfield! We'd love to share it with our neighbors.`,
    "",
    "Every story on Sunny Mansfield has a real photo and a proper write-up, so before it can go on the site we need:",
    "",
    ...needs,
    "",
    `Just reply to this email with it, or send the post again at ${SITE}/submit.html.`,
    "",
    "Thanks for spreading good news,",
    "Sunny Mansfield",
    SITE.replace("https://", ""),
  ].join("\n");
  return { subject, body, needs: needs.length };
}

function mailto(to: string, subject: string, body: string) {
  return `mailto:${encodeURIComponent(to)}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
}

export function card(r: Row) {
  const photo = firstPhoto(r);
  const live = r.status === "approved";
  const state = r.jev?.pulled ? `<b style="color:#c05a14">Waiting for you</b> (taken back off the site)` : live
    ? `<b style="color:#2f7d32">Live now</b> (verified sender)`
    : r.status === "pending" ? `<b style="color:#c05a14">Waiting for you</b>` : esc(r.status);
  const flags: string[] = [];
  if (r.quality) flags.push(`⚠️ ${esc(r.quality)}`);
  if (r.tone) flags.push(`☁️ ${esc(r.tone)}`);
  if (r.jev) {
    const j = r.jev;
    const level = WRITEUP_LEVELS[Math.max(0, Math.min(3, Math.round(j.writeup)))].split(":")[0];
    flags.push(`🤖 Jev: ${Math.round(j.good * 100)}% good news · write-up ${esc(level)}` +
      (j.missing.length ? ` (missing ${esc(j.missing.map((k) => k.replace("_", "/")).join(", "))})` : "") +
      (j.photo == null ? "" : j.photo >= PHOTO_FLAG ? " · real photo" : " · photo may be a logo, flyer or screenshot (check it)"));
    if (j.pulled) flags.push(`↩️ <b>Taken off the site for your review:</b> ${esc(j.pulled)}`);
  }
  let ask = "";
  const wantsMore = !!r.quality || weakWriteup(r) || fakePhoto(r);
  if (wantsMore && r.email) {
    const d = requestDraft(r);
    if (d.needs) {
      ask = `<p style="margin:10px 0 0"><a href="${esc(mailto(r.email, d.subject, d.body))}" style="display:inline-block;background:#e8732a;color:#fff;text-decoration:none;padding:9px 14px;border-radius:6px;font-weight:700">Open the photo and write-up request</a></p>
<p style="margin:6px 0 0;font-size:13px;color:#7a6a5c">Opens a draft to ${esc(r.email)} in your email app. Nothing is sent until you press Send.</p>
<details style="margin-top:6px;font-size:13px;color:#555"><summary>Read the draft</summary><pre style="white-space:pre-wrap;font:13px/1.45 Arial,sans-serif">${esc(d.body)}</pre></details>`;
    }
  } else if (wantsMore) {
    ask = `<p style="margin:10px 0 0;font-size:13px;color:#7a6a5c">No email on this post, so there's no one to ask for more.</p>`;
  }
  const words = (r.summary ?? "").trim().split(/\s+/).slice(0, 60).join(" ");
  return `<tr><td style="padding:16px 0;border-top:1px solid #eee">
${photo ? `<img src="${esc(photo)}" alt="" width="160" style="float:right;max-width:40%;margin:0 0 8px 12px;border-radius:6px">` : ""}
<div style="font-size:13px;color:#7a6a5c">${esc(r.section)} · ${esc(when(r.created_at))}</div>
<div style="font:700 18px/1.3 Georgia,serif;margin:2px 0 6px">${esc(r.title)}</div>
<div style="font-size:14px">${state} · from ${esc(r.name || "no name")}${r.email ? ` (${esc(r.email)})` : ""}${r.town ? ` · ${esc(r.town)}` : ""}</div>
<div style="font-size:14px;color:#555;margin-top:6px">${esc(words)}${(r.words ?? 0) > 60 ? "…" : ""} <i>(${r.words ?? 0} words${photo ? "" : ", no photo"})</i></div>
${flags.length ? `<div style="font-size:14px;margin-top:8px">${flags.join("<br>")}</div>` : ""}
${ask}
</td></tr>`;
}

export function email(rows: Row[]) {
  const pending = (r: Row) => r.status === "pending" || !!r.jev?.pulled;
  const waiting = rows.filter(pending).length;
  const subject = rows.length === 1
    ? `${pending(rows[0]) ? "New post to review" : "New post is live"}: ${rows[0].title}`
    : `${rows.length} new posts on Sunny Mansfield${waiting ? ` (${waiting} waiting for you)` : ""}`;
  const html = `<!doctype html><html><body style="margin:0;background:#fbf6ec;font-family:Arial,Helvetica,sans-serif;color:#2e1a10">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;background:#fff;border-radius:10px;overflow:hidden">
<tr><td style="background:#e8732a;color:#fff;padding:18px 24px;font:700 20px Georgia,serif">☀️ New on Sunny Mansfield</td></tr>
<tr><td style="padding:8px 24px 20px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0">${rows.map(card).join("")}</table>
<p style="margin:18px 0 0"><a href="${SITE}/admin.html" style="color:#c05a14;font-weight:700">Open the review queue →</a></p></td></tr>
</table></td></tr></table></body></html>`;
  return { subject, html };
}

Deno.serve(async (req) => {
  if (req.method !== "POST") return json({ error: "POST only" }, 405);
  const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!, {
    auth: { persistSession: false },
  });
  const { data: secrets } = await db.rpc("push_secrets");
  if (!sameSecret(req.headers.get("x-push-key") ?? "", secrets?.push_cron_key ?? "")) return json({ error: "not allowed" }, 401);

  const { data: queue, error } = await db.rpc("alert_queue");
  if (error) return json({ error: error.message }, 500);
  if (!queue?.length) return json({ sent: 0 });
  // A fixed batch per run, so a flood of posts can't push a run past its time or memory limit (and repeat every run).
  const rows = (queue as Row[]).slice(0, BATCH);

  const key = Deno.env.get("RESEND_API_KEY");
  if (!key) return json({ error: "RESEND_API_KEY isn't set" }, 500);

  // Jev reads each story post; a verified sender's live post it flags goes back to the review queue.
  const jevKey = Deno.env.get("TYPESAFE_API_KEY");
  if (jevKey) {
    await eachLimited(rows, JEV_AT_ONCE, async (x) => {
      x.jev = await jevRead(jevKey, x);
      const why = x.status === "approved" && x.reviewed_by === "verified" ? pullReason(x.jev) : null;
      if (why && x.jev) {
        const { error: pullError } = await db.from("submissions")
          .update({ status: "pending", reviewed_at: null, reviewed_by: null, review_note: why })
          .eq("id", x.id).eq("status", "approved");
        if (!pullError) x.jev.pulled = why;
      }
    });
  }
  const { subject, html } = email(rows as Row[]);
  const r = await fetch("https://api.resend.com/emails", {
    method: "POST",
    headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
    body: JSON.stringify({ from: FROM, to: [TO], subject, html }),
  });
  if (!r.ok) return json({ error: `Resend said ${r.status}: ${(await r.text()).slice(0, 200)}` }, 502);

  const { error: logError } = await db.from("submission_alerts")
    .upsert((rows as Row[]).map((x) => ({ submission_id: x.id })), { onConflict: "submission_id", ignoreDuplicates: true });
  if (logError) return json({ error: logError.message, sent: rows.length }, 500);
  return json({ sent: rows.length, waiting: queue.length - rows.length });
});
