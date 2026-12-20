// Welcome email for new team members. The admin page calls this right after an editor presses "Approve and verify"
// on a Join the team application. It:
//  1. makes sure the person has a site login (sign-ups are closed, so without one the "Email me a sign-in link" button
//     and Google sign-in can't let them in), with their email already confirmed and no password;
//  2. emails them through Resend: they're approved, a one-tap sign-in link, how to post, and what a great post needs.
// Each person is welcomed once (automation_log key "team-welcome:<email>"); pass { again: true } to send it again.
// Only signed-in admins can use it. Uses the same RESEND_API_KEY secret as "reply", "verify" and "notify".
import { createClient } from "npm:@supabase/supabase-js@2.45.4";

const SITE = Deno.env.get("SITE_URL") ?? "https://sunnymansfield.com";
const FROM = Deno.env.get("WELCOME_FROM") ?? "Sunny Mansfield <hello@sunnymansfield.com>";
const REPLY_TO = Deno.env.get("REPORT_EMAIL") ?? "hello@sunnymansfield.com";
const ORIGINS = [SITE, SITE.replace("https://", "https://www.")];

const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!);

function headers(req: Request) {
  const origin = req.headers.get("origin") ?? "";
  return {
    "Access-Control-Allow-Origin": ORIGINS.includes(origin) ? origin : SITE,
    "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Content-Type": "application/json",
  };
}

const esc = (s: string) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]!));
const oneLine = (s: unknown, n: number) => String(s ?? "").replace(/[\r\n\t]+/g, " ").trim().slice(0, n);

// The person's login, created if missing. Returns an error message, or null when they can sign in.
async function ensureLogin(email: string): Promise<string | null> {
  const { error } = await db.auth.admin.createUser({ email, email_confirm: true });
  if (!error || /already|registered|exists/i.test(error.message)) return null;
  return error.message;
}

// A one-time sign-in link straight to the submit page (good for about an hour), or "" if Supabase won't make one.
async function signInLink(email: string): Promise<string> {
  const { data, error } = await db.auth.admin.generateLink({
    type: "magiclink", email, options: { redirectTo: `${SITE}/submit.html` },
  });
  if (error) console.error("generateLink failed", error.message);
  return data?.properties?.action_link ?? "";
}

export function welcomeEmail(name: string, role: string, email: string, link: string) {
  const first = oneLine(name, 60).split(" ")[0] || "neighbor";
  const as = role ? ` as a ${oneLine(role, 60).toLowerCase()}` : "";
  const subject = "Welcome to the Sunny Mansfield team!";
  const lines = [
    `Hi ${first},`,
    "",
    `Thank you for offering to help${as}. You're approved, and you're now a verified contributor: ` +
      "the good news you send goes live on Sunny Mansfield right away, without waiting for review.",
    "",
    "How to post:",
    `1. Go to ${SITE}/submit.html`,
    `2. Sign in at the top with this email (${email}): tap "Continue with Google", or tap "Email me a sign-in link" ` +
      "and open the link on the same phone or computer. You stay signed in on that device.",
    "3. Pick a section, fill it in and send it. It shows on the site within about 20 minutes.",
    ...(link ? ["", `Or tap here to sign in now (this link works once, for about an hour): ${link}`] : []),
    "",
    "What makes a great post:",
    "- A real photo you took or have permission to share: the people, the place or the event (not a flyer, logo or screenshot).",
    "- A real write-up: who, what, where and why it matters, in a few sentences (50 words or more).",
    "- Local and positive: Mansfield and Richland County people, places and wins.",
    "",
    "Questions or ideas? Just reply to this email.",
    "",
    "Thanks for helping keep Mansfield sunny,",
    "The Sunny Mansfield team",
  ];
  const text = lines.join("\n");
  const html = `<div style="font-family:Georgia,serif;font-size:16px;line-height:1.55;color:#1d2b3a;max-width:560px">` +
    lines.map((l) => {
      if (!l) return "";
      let h = esc(l).replace(/(https:\/\/[^\s]+)/g, (u) => `<a href="${u}" style="color:#e8732a">${u === esc(link) ? "Sign in now" : u}</a>`);
      if (l.endsWith(":") && !l.startsWith("Or ")) h = `<b>${h}</b>`;
      return `<p style="margin:0 0 6px">${h}</p>`;
    }).join("") + "</div>";
  return { subject, text, html };
}

Deno.serve(async (req) => {
  const h = headers(req);
  const reply = (status: number, body: object) => new Response(JSON.stringify(body), { status, headers: h });
  if (req.method === "OPTIONS") return new Response("ok", { headers: h });
  if (req.method !== "POST") return reply(405, { error: "Use POST." });

  // Check the caller is a signed-in admin, using their own sign-in (not the service key).
  const user = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_ANON_KEY")!, {
    global: { headers: { Authorization: req.headers.get("Authorization") ?? "" } },
  });
  const { data: admin, error: aerr } = await user.rpc("is_admin");
  if (aerr || admin !== true) return reply(403, { error: "Editors only." });

  let body: Record<string, unknown>;
  try { body = await req.json(); } catch { return reply(400, { error: "Something was missing." }); }
  const id = String(body.id ?? "");
  if (!/^[0-9a-f-]{36}$/i.test(id)) return reply(400, { error: "Something was missing." });

  const { data: p } = await db.from("submissions").select("id, section, name, role, email, status").eq("id", id).maybeSingle();
  if (!p || p.section !== "Join the team" || p.status !== "approved" || !p.email) {
    return reply(404, { error: "That isn't an approved team application." });
  }
  const email = String(p.email).trim().toLowerCase();
  const { data: v } = await db.from("verified").select("email").eq("email", email).maybeSingle();
  if (!v) return reply(409, { error: "They aren't on the verified list yet." });

  // Once per person: claim the log key first so two quick taps can't send twice.
  const key = `team-welcome:${email}`;
  if (body.again === true) await db.from("automation_log").delete().eq("key", key);
  const { error: dup } = await db.from("automation_log").insert({ key, kind: "team-welcome" });
  if (dup) return reply(200, { ok: true, already: true });

  const loginErr = await ensureLogin(email);
  if (loginErr) console.error("createUser failed", loginErr);
  const link = loginErr ? "" : await signInLink(email);

  const key2 = Deno.env.get("RESEND_API_KEY");
  const m = welcomeEmail(String(p.name ?? ""), String(p.role ?? ""), email, link);
  const sent = key2 ? await fetch("https://api.resend.com/emails", {
    method: "POST",
    headers: { Authorization: `Bearer ${key2}`, "Content-Type": "application/json" },
    body: JSON.stringify({ from: FROM, to: [email], reply_to: REPLY_TO, subject: m.subject, text: m.text, html: m.html }),
  }) : null;
  if (!sent?.ok) {
    console.error("Resend failed", sent?.status, sent ? await sent.text() : "no RESEND_API_KEY");
    await db.from("automation_log").delete().eq("key", key);
    return reply(502, { error: "Approved, but the welcome email didn't send. Try \"Send welcome email\" again later." });
  }
  return reply(200, { ok: true, login: !loginErr });
});
