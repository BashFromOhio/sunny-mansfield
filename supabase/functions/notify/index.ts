// New-post alerts for Bash. Run by pg_cron every 5 minutes (see supabase/alerts.sql), only when something new came in.
//
// Emails one message listing every post sent through the site since the last alert: what it is, who sent it, the photo,
// the word count, and whether it's waiting for review or already live (a verified sender's post).
//  - A post that misses the standard (no photo, or under 50 words) comes with a ready-made request to the sender, as a
//    one-tap link that opens it in your own email app. Nothing goes to the sender until you press Send yourself.
//  - A post that reads like a loss or bad news says so (the positivity check in alerts.sql holds those for an editor).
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
};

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
  }
  if ((r.words ?? 0) < MIN_WORDS) {
    needs.push(`- A fuller write-up: a few more sentences on who, what, when, where and why it matters to Mansfield ` +
      `(at least ${MIN_WORDS} words; right now it's ${r.words ?? 0}).`);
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
  const state = live
    ? `<b style="color:#2f7d32">Live now</b> (verified sender)`
    : r.status === "pending" ? `<b style="color:#c05a14">Waiting for you</b>` : esc(r.status);
  const flags: string[] = [];
  if (r.quality) flags.push(`⚠️ ${esc(r.quality)}`);
  if (r.tone) flags.push(`☁️ ${esc(r.tone)}`);
  let ask = "";
  if (r.quality && r.email) {
    const d = requestDraft(r);
    if (d.needs) {
      ask = `<p style="margin:10px 0 0"><a href="${esc(mailto(r.email, d.subject, d.body))}" style="display:inline-block;background:#e8732a;color:#fff;text-decoration:none;padding:9px 14px;border-radius:6px;font-weight:700">Open the photo and write-up request</a></p>
<p style="margin:6px 0 0;font-size:13px;color:#7a6a5c">Opens a draft to ${esc(r.email)} in your email app. Nothing is sent until you press Send.</p>
<details style="margin-top:6px;font-size:13px;color:#555"><summary>Read the draft</summary><pre style="white-space:pre-wrap;font:13px/1.45 Arial,sans-serif">${esc(d.body)}</pre></details>`;
    }
  } else if (r.quality) {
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
  const waiting = rows.filter((r) => r.status === "pending").length;
  const subject = rows.length === 1
    ? `${rows[0].status === "pending" ? "New post to review" : "New post is live"}: ${rows[0].title}`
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

  const { data: rows, error } = await db.rpc("alert_queue");
  if (error) return json({ error: error.message }, 500);
  if (!rows?.length) return json({ sent: 0 });

  const key = Deno.env.get("RESEND_API_KEY");
  if (!key) return json({ error: "RESEND_API_KEY isn't set" }, 500);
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
  return json({ sent: rows.length });
});
