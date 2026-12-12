// Best of Mansfield voting (growth plan automation 12). Nominations and votes both need a 6-digit email code, so one
// person can't stuff the ballot: one vote per email, per category, per day (Mansfield time).
//
//   { action: "nominate", category, name, town?, link?, email, newsletter? }  -> emails a code, returns { ticket }
//   { action: "vote", nominee, email, newsletter? }                            -> emails a code, returns { ticket }
//   { action: "confirm", ticket, code }                                        -> does it, returns { ok, kind }
//
// The contest (name, dates, categories) comes from the site's /best-of.json, written by build.py from config.json
// "best_of". Only scrambled (hashed) emails are kept. If the person ticks "send me the Sunny Roundup" and the
// BEEHIIV_API_KEY secret is set, they're added to the newsletter once their email is confirmed.
// Secrets: RESEND_API_KEY (already set for "reply" and "verify"), optional BEEHIIV_API_KEY. Deploy with Verify JWT on.
// Optional TYPESAFE_API_KEY: Jev reads each nomination before it goes live. A joke, insult, spam or something that clearly
// isn't a real local place, business, group or person goes to status 'hidden' instead (unhide it in the Table Editor).
// If Jev is down, nominations go live as before.
import { createClient } from "npm:@supabase/supabase-js@2.45.4";

const SITE = Deno.env.get("SITE_URL") ?? "https://sunnymansfield.com";
const FROM = Deno.env.get("VERIFY_FROM") ?? "Sunny Mansfield <hello@sunnymansfield.com>";
const ORIGINS = [SITE, SITE.replace("https://", "https://www.")];
const PUB = Deno.env.get("BEEHIIV_PUBLICATION_ID") ?? "pub_5144e321-f3e4-4ec9-9169-ecf21300b73a";
const CODE_MINUTES = 15;
const LIMITS = { triesPerCode: 5, sendsPerIpHour: 12, sendsPerEmailDay: 15, nominationsPerEmailDay: 10 };

// Jev's read on a nomination: the chance it's a joke, insult, spam or not a real nominee. null if Jev couldn't answer.
export async function junkChance(name: string, category: string, town: string | null, link: string | null): Promise<number | null> {
  const key = Deno.env.get("TYPESAFE_API_KEY");
  if (!key) return null;
  try {
    const r = await fetch("https://api.typesafe.ai/v1/systemone", {
      method: "POST", signal: AbortSignal.timeout(8000),
      headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
      body: JSON.stringify({
        model: Deno.env.get("JEV_MODEL") ?? "jev-latest",
        state: { contest: "Best of Mansfield (Ohio) readers' choice awards", category, nominee: name, town, link },
        questions: { junk: { type: "noul",
          instructions: "Is this nomination a joke, an insult, offensive, spam, or clearly not a real business, place, group or person?",
          criteria: { false: "A sincere nomination of a real (or plausibly real) local business, place, group or person, even if it doesn't fit the category perfectly." } } },
      }),
    });
    if (!r.ok) return null;
    return (await r.json()).answers.junk.noul;
  } catch {
    return null;
  }
}

const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!);
const SALT = Deno.env.get("RELAY_SALT") ?? Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!.slice(-24);

type Contest = { id: string; title: string; live: boolean; nominate_from: string; nominate_until: string; vote_until: string; categories: string[] };
let cached: { at: number; c: Contest | null } = { at: 0, c: null };

async function contest(): Promise<Contest | null> {
  if (Date.now() - cached.at < 5 * 60e3) return cached.c;
  try {
    const r = await fetch(`${SITE}/best-of.json?v=${Math.floor(Date.now() / 300e3)}`);
    cached = { at: Date.now(), c: r.ok ? await r.json() : null };
  } catch {
    cached = { at: Date.now(), c: null };
  }
  return cached.c;
}

// Today in Mansfield, as YYYY-MM-DD.
function today() {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" }).format(new Date());
}

function phase(c: Contest | null) {
  if (!c || !c.live) return "closed";
  const d = today();
  if (d < c.nominate_from) return "soon";
  if (d <= c.nominate_until) return "nominate";
  if (d <= c.vote_until) return "vote";
  return "closed";
}

function headers(req: Request) {
  const origin = req.headers.get("origin") ?? "";
  return {
    "Access-Control-Allow-Origin": ORIGINS.includes(origin) ? origin : SITE,
    "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Content-Type": "application/json",
  };
}

async function hash(text: string) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(SALT + text));
  return Array.from(new Uint8Array(bytes), (b) => b.toString(16).padStart(2, "0")).join("");
}

function newCode() {
  return String(crypto.getRandomValues(new Uint32Array(1))[0] % 1_000_000).padStart(6, "0");
}

const clean = (v: unknown, n: number) => String(v ?? "").replace(/\s+/g, " ").trim().slice(0, n);
const EMAIL = /^[^\s@]{1,64}@[^\s@]{1,190}\.[a-z]{2,}$/i;
const ago = (ms: number) => new Date(Date.now() - ms).toISOString();
// Nominee names are typed by the public, so they're escaped before they go into the HTML email; otherwise anyone
// could put their own links in an email that comes from our address.
const esc = (s: string) =>
  s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);

async function sendCode(email: string, code: string, what: string) {
  const r = await fetch("https://api.resend.com/emails", {
    method: "POST",
    headers: { Authorization: `Bearer ${Deno.env.get("RESEND_API_KEY")}`, "Content-Type": "application/json" },
    body: JSON.stringify({
      from: FROM, to: [email], subject: `${code} is your Best of Mansfield code`,
      text: `Your code is ${code}. Type it on the Best of Mansfield page to ${what}. It works for ${CODE_MINUTES} minutes.\n\n` +
        `Didn't ask for this? Just ignore this email.\n\nSunny Mansfield`,
      html: `<p>Your code is</p><p style="font:700 32px monospace;letter-spacing:6px">${code}</p><p>Type it on the Best of Mansfield ` +
        `page to ${esc(what)}. It works for ${CODE_MINUTES} minutes.</p><p style="color:#777">Didn't ask for this? Just ignore this email.</p>`,
    }),
  });
  if (!r.ok) console.error("Resend failed", r.status, await r.text());
  return r.ok;
}

async function subscribe(email: string) {
  const key = Deno.env.get("BEEHIIV_API_KEY");
  if (!key) return;
  const r = await fetch(`https://api.beehiiv.com/v2/publications/${PUB}/subscriptions`, {
    method: "POST",
    headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
    body: JSON.stringify({ email, reactivate_existing: false, send_welcome_email: true, utm_source: "best-of-mansfield",
      utm_medium: "website", referring_site: SITE }),
  });
  if (!r.ok) console.error("beehiiv failed", r.status, await r.text());
}

Deno.serve(async (req) => {
  const h = headers(req);
  const reply = (status: number, body: object) => new Response(JSON.stringify(body), { status, headers: h });
  if (req.method === "OPTIONS") return new Response("ok", { headers: h });
  if (req.method !== "POST") return reply(405, { error: "Use POST." });
  let body: Record<string, unknown>;
  try {
    body = await req.json();
  } catch {
    return reply(400, { error: "Something was missing. Please try again." });
  }
  const action = String(body.action ?? "");
  const c = await contest();
  const now = phase(c);
  const ip = await hash("ip:" + (req.headers.get("x-forwarded-for") ?? "").split(",")[0].trim());

  if (action === "nominate" || action === "vote") {
    const email = clean(body.email, 254).toLowerCase();
    if (!EMAIL.test(email)) return reply(400, { error: "Please check your email address." });
    const eh = await hash("email:" + email);
    const [{ count: byIp }, { count: byEmail }] = await Promise.all([
      db.from("bom_tickets").select("id", { count: "exact", head: true }).eq("ip_hash", ip).gte("created_at", ago(3600e3)),
      db.from("bom_tickets").select("id", { count: "exact", head: true }).eq("email_hash", eh).gte("created_at", ago(86400e3)),
    ]);
    if ((byIp ?? 0) >= LIMITS.sendsPerIpHour || (byEmail ?? 0) >= LIMITS.sendsPerEmailDay) {
      return reply(429, { error: "That's a lot of codes. Please try again later." });
    }
    let payload: Record<string, unknown>, what: string;
    if (action === "nominate") {
      if (now !== "nominate") return reply(400, { error: "Nominations aren't open right now." });
      const category = clean(body.category, 80), name = clean(body.name, 80);
      if (!c!.categories.includes(category)) return reply(400, { error: "Please pick a category." });
      if (name.length < 2) return reply(400, { error: "Please type the name you're nominating." });
      if (/[<>]|https?:|www\./i.test(name)) return reply(400, { error: "Please type just the name, without links or symbols like < >." });
      const link = clean(body.link, 300);
      const ins = await db.from("bom_nominees").insert({
        contest: c!.id, category, name, town: clean(body.town, 60) || null,
        link: /^https:\/\/[^\s<>"]+$/i.test(link) ? link : null, nominator_hash: eh,
      }).select("id").maybeSingle();
      if (ins.error) {
        if (ins.error.code === "23505") return reply(409, { error: `${name} is already nominated in ${category}. Find it in the list and vote!` });
        console.error(ins.error);
        return reply(500, { error: "We couldn't save that. Please try again." });
      }
      payload = { nominee: ins.data!.id };
      what = `nominate ${name} for ${category}`;
    } else {
      if (now !== "vote" && now !== "nominate") return reply(400, { error: "Voting isn't open right now." });
      const id = String(body.nominee ?? "");
      if (!/^[0-9a-f-]{36}$/i.test(id)) return reply(400, { error: "Please pick who you're voting for." });
      const { data: n } = await db.from("bom_nominees").select("id, contest, category, name, status").eq("id", id).maybeSingle();
      if (!n || n.status !== "live" || n.contest !== c!.id) return reply(404, { error: "We couldn't find that nominee." });
      const { data: done } = await db.from("bom_votes").select("nominee_id").eq("contest", c!.id).eq("category", n.category)
        .eq("email_hash", eh).eq("day", today()).maybeSingle();
      if (done) return reply(409, { error: `You've already voted in ${n.category} today. Come back tomorrow!` });
      payload = { nominee: id, category: n.category };
      what = `vote for ${n.name}`;
    }
    if (body.newsletter === true) payload.email = email; // kept only until the code is confirmed
    const code = newCode();
    const { data: t, error } = await db.from("bom_tickets").insert({
      kind: action, payload, email_hash: eh, code_hash: await hash("code:" + code), ip_hash: ip,
      expires_at: new Date(Date.now() + CODE_MINUTES * 60e3).toISOString(),
    }).select("id").maybeSingle();
    if (error || !t) return reply(500, { error: "We couldn't send a code. Please try again." });
    if (!(await sendCode(email, code, what))) return reply(502, { error: "We couldn't send the email. Please try again." });
    return reply(200, { ok: true, ticket: t.id });
  }

  if (action === "confirm") {
    const id = String(body.ticket ?? ""), code = clean(body.code, 6);
    if (!/^[0-9a-f-]{36}$/i.test(id) || !/^\d{6}$/.test(code)) return reply(400, { error: "Please type the 6-digit code." });
    const { data: t } = await db.from("bom_tickets").select("*").eq("id", id).maybeSingle();
    if (!t || new Date(t.expires_at).getTime() < Date.now()) return reply(410, { error: "That code has expired. Please start again." });
    if (t.tries >= LIMITS.triesPerCode) return reply(429, { error: "Too many tries. Please start again." });
    if (t.code_hash !== (await hash("code:" + code))) {
      await db.from("bom_tickets").update({ tries: t.tries + 1 }).eq("id", id);
      return reply(400, { error: "That code doesn't match. Check the email and try again." });
    }
    const p = t.payload as Record<string, string>;
    if (t.kind === "nominate") {
      const { count } = await db.from("bom_nominees").select("id", { count: "exact", head: true })
        .eq("nominator_hash", t.email_hash).eq("status", "live").gte("created_at", ago(86400e3));
      if ((count ?? 0) >= LIMITS.nominationsPerEmailDay) return reply(429, { error: "That's plenty of nominations for today. Thank you!" });
      const { data: nom } = await db.from("bom_nominees").select("name, category, town, link").eq("id", p.nominee).maybeSingle();
      const junk = nom ? await junkChance(nom.name, nom.category, nom.town, nom.link) : null;
      const held = junk != null && junk >= 0.85;
      await db.from("bom_nominees").update({ status: held ? "hidden" : "live" }).eq("id", p.nominee).eq("status", "pending");
      if (held) {
        await db.from("bom_tickets").delete().eq("id", id);
        return reply(200, { ok: true, kind: t.kind, held: true });
      }
    } else {
      if (!c) return reply(400, { error: "Voting isn't open right now." });
      const { error } = await db.from("bom_votes").insert({
        contest: c.id, category: p.category, email_hash: t.email_hash, day: today(), nominee_id: p.nominee,
      });
      if (error && error.code === "23505") {
        await db.from("bom_tickets").delete().eq("id", id);
        return reply(409, { error: `You've already voted in ${p.category} today. Come back tomorrow!` });
      }
      if (error) return reply(500, { error: "We couldn't count that vote. Please try again." });
    }
    await db.from("bom_tickets").delete().eq("id", id);
    if (p.email) await subscribe(p.email);
    return reply(200, { ok: true, kind: t.kind });
  }
  return reply(400, { error: "Something was missing. Please try again." });
});
