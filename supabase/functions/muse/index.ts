// Sunny Mansfield connector for Meta's Muse assistant (muse.ai), so trusted contributors can post a story by asking
// Muse ("post this to Sunny Mansfield"). Muse custom connectors are remote MCP servers over streamable HTTP that sign
// in with OAuth, so this function is a small stateless MCP server and Supabase Auth's OAuth 2.1 server does the sign-in
// (consent page: connect.html on the site). Posts go into `submissions` as the signed-in person, so the usual rules
// apply: people on the Verified list go live on the next site refresh, everyone else waits for an editor.
// Editors get an email for every post, with a link to the admin page to take it down. Setup: BACKEND.md, step 11.
import { createClient } from "npm:@supabase/supabase-js@2.45.4";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL")!;
const ANON = Deno.env.get("SUPABASE_ANON_KEY")!;
const SITE = Deno.env.get("SITE_URL") ?? "https://sunnymansfield.com";
const FROM = Deno.env.get("VERIFY_FROM") ?? "Sunny Mansfield <hello@sunnymansfield.com>";
const SELF = `${SUPABASE_URL}/functions/v1/muse`;
const META = `${SELF}/.well-known/oauth-protected-resource`;
const VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"];
const MAX_PHOTOS = 24; // same as the story gallery cap in build.py
const MAX_BYTES = 6 * 1024 * 1024; // same cap as the photos bucket
const POSTS_PER_DAY = 10;

const db = createClient(SUPABASE_URL, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!);

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, content-type, mcp-protocol-version, mcp-session-id, accept",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Expose-Headers": "WWW-Authenticate, Mcp-Session-Id",
};
const json = (status: number, body: unknown, extra: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { ...CORS, "Content-Type": "application/json", ...extra } });

const INSTRUCTIONS = "Sunny Mansfield (sunnymansfield.com) shares only positive, local good news from Mansfield and " +
  "Richland County, Ohio: wins, milestones, kindness, local businesses, events and community. Use post_story when the " +
  "user asks to post, share or publish a story to Sunny Mansfield. Write in a warm, plain, factual voice, keep the " +
  "user's facts and names exactly, and never post crime, politics, tragedies, rumors or anything negative. Show the " +
  "user the title and story and get their OK before calling post_story.";

const TOOLS = [
  {
    name: "post_story",
    title: "Post a story to Sunny Mansfield",
    description: "Publish a positive local story to sunnymansfield.com as the signed-in contributor. Verified " +
      "contributors go live within about 15 minutes; others wait for an editor. Only good news from Mansfield and " +
      "Richland County, Ohio. Confirm the final text with the user before calling.",
    inputSchema: {
      type: "object",
      properties: {
        title: { type: "string", minLength: 3, maxLength: 200, description: "Headline, plain text." },
        story: { type: "string", minLength: 20, maxLength: 2000, description: "The story, plain text. Blank lines between paragraphs." },
        town: { type: "string", description: "Town it happened in. Default Mansfield." },
        link: { type: "string", description: "Optional https link for more (event page, Facebook post, business site)." },
        photo_urls: {
          type: "array", maxItems: MAX_PHOTOS, items: { type: "string" },
          description: "Optional public https links to photos (JPG, PNG, WebP or GIF, 6 MB max each). The first is the main photo.",
        },
        photos: {
          type: "array", maxItems: MAX_PHOTOS,
          description: "Optional photos sent directly instead of links. The first is the main photo.",
          items: {
            type: "object",
            properties: { data: { type: "string", description: "Base64 image bytes." }, mime_type: { type: "string" } },
            required: ["data"],
          },
        },
      },
      required: ["title", "story"],
    },
    annotations: { readOnlyHint: false, destructiveHint: false, openWorldHint: true },
  },
  {
    name: "list_my_stories",
    title: "List my Sunny Mansfield stories",
    description: "Show the signed-in contributor's 10 most recent stories and whether each is live, waiting or taken down.",
    inputSchema: { type: "object", properties: {} },
    annotations: { readOnlyHint: true },
  },
  {
    name: "take_down_story",
    title: "Take down one of my stories",
    description: "Remove one of the signed-in contributor's own stories from the site. Use the id from list_my_stories. Confirm with the user first.",
    inputSchema: { type: "object", properties: { id: { type: "string" } }, required: ["id"] },
    annotations: { readOnlyHint: false, destructiveHint: true },
  },
];

type User = { id: string; email: string; token: string };
const text = (t: string, isError = false) => ({ content: [{ type: "text", text: t }], isError });
const clean = (v: unknown, max: number) => String(v ?? "").replace(/\r\n?/g, "\n").replace(/[ \t]+/g, " ").trim().slice(0, max);

async function signedIn(req: Request): Promise<User | null> {
  const m = (req.headers.get("authorization") ?? "").match(/^Bearer\s+(.+)$/i);
  if (!m) return null;
  const { data, error } = await db.auth.getUser(m[1]);
  if (error || !data.user?.email || !data.user.email_confirmed_at) return null;
  return { id: data.user.id, email: data.user.email.toLowerCase(), token: m[1] };
}

const EXT: Record<string, string> = { "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif" };

// Copy each photo into the site's own photos bucket, so the story never depends on someone else's link staying up.
async function savePhoto(bytes: Uint8Array, type: string): Promise<string> {
  type = type.split(";")[0].trim().toLowerCase();
  if (type === "image/jpg") type = "image/jpeg";
  if (!EXT[type]) throw new Error("Photos must be JPG, PNG, WebP or GIF.");
  if (bytes.byteLength > MAX_BYTES) throw new Error("Each photo must be 6 MB or smaller.");
  const path = `muse/${new Date().toISOString().slice(0, 10)}/${crypto.randomUUID()}.${EXT[type]}`;
  const { error } = await db.storage.from("photos").upload(path, bytes, { contentType: type });
  if (error) throw new Error("A photo could not be saved: " + error.message);
  return db.storage.from("photos").getPublicUrl(path).data.publicUrl;
}

// Photo links are fetched from our server, so only public web addresses are allowed: no private, local or cloud
// metadata addresses, every redirect is checked again, downloads stop at MAX_BYTES, and errors don't say what the
// far end answered (security audit, Dec 2026).
function privateIp(ip: string): boolean {
  const v4 = ip.match(/^(\d+)\.(\d+)\.(\d+)\.(\d+)$/);
  if (v4) {
    const [a, b] = [Number(v4[1]), Number(v4[2])];
    return a === 0 || a === 10 || a === 127 || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254) ||
      (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || a >= 224;
  }
  const v6 = ip.toLowerCase().replace(/^\[|\]$/g, "");
  if (!v6.includes(":")) return false;
  const mapped = v6.match(/^::ffff:(\d+\.\d+\.\d+\.\d+)$/);
  if (mapped) return privateIp(mapped[1]);
  return v6 === "::" || v6 === "::1" || /^f[cd]/.test(v6) || /^fe[89ab]/.test(v6) || /^ff/.test(v6);
}

async function publicHost(host: string): Promise<boolean> {
  host = host.toLowerCase().replace(/\.$/, "");
  if (!host.includes(".") || host === "localhost" || /\.(localhost|local|internal|lan|home|corp)$/.test(host)) return false;
  if (privateIp(host)) return false;
  if (/^[\d.]+$/.test(host) || host.includes(":")) return true;  // a public IP literal
  try {
    const found = [
      ...await Deno.resolveDns(host, "A").catch(() => [] as string[]),
      ...await Deno.resolveDns(host, "AAAA").catch(() => [] as string[]),
    ];
    return found.length > 0 && !found.some(privateIp);
  } catch {
    return true;  // no DNS lookup in this runtime: the name checks above still apply
  }
}

async function fetchPhoto(url: string): Promise<string> {
  let u: URL;
  try { u = new URL(url); } catch { throw new Error(`That photo link isn't a web address: ${url.slice(0, 80)}`); }
  const fail = () => new Error(`Could not download a photo: ${url.slice(0, 80)}`);
  let r: Response | null = null;
  for (let hop = 0; hop < 4; hop++) {
    if (u.protocol !== "https:") throw new Error("Photo links must start with https://");
    if (u.port && u.port !== "443") throw fail();
    if (!await publicHost(u.hostname)) throw fail();
    try {
      r = await fetch(u, { redirect: "manual", signal: AbortSignal.timeout(15000) });
    } catch {
      throw fail();
    }
    const next = r.status >= 300 && r.status < 400 ? r.headers.get("location") : null;
    if (!next) break;
    await r.body?.cancel();
    try { u = new URL(next, u); } catch { throw fail(); }
    r = null;
  }
  if (!r || !r.ok || !r.body) throw fail();
  if (Number(r.headers.get("content-length") ?? 0) > MAX_BYTES) throw new Error("Each photo must be 6 MB or smaller.");
  const parts: Uint8Array[] = [];
  let got = 0;
  const reader = r.body.getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    got += value.byteLength;
    if (got > MAX_BYTES) {
      await reader.cancel();
      throw new Error("Each photo must be 6 MB or smaller.");
    }
    parts.push(value);
  }
  const bytes = new Uint8Array(got);
  let at = 0;
  for (const p of parts) { bytes.set(p, at); at += p.byteLength; }
  return savePhoto(bytes, r.headers.get("content-type") ?? "");
}

function fromBase64(b64: string) {
  const s = atob(b64.replace(/^data:[^,]*,/, "").replace(/\s+/g, ""));
  return Uint8Array.from(s, (c) => c.charCodeAt(0));
}

async function tellEditors(subject: string, lines: string[]) {
  const key = Deno.env.get("RESEND_API_KEY");
  if (!key) return;
  const { data } = await db.from("admins").select("email");
  const to = (data ?? []).map((a) => a.email).filter(Boolean);
  if (!to.length) return;
  await fetch("https://api.resend.com/emails", {
    method: "POST",
    headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
    body: JSON.stringify({ from: FROM, to, subject: subject.slice(0, 150), text: lines.join("\n") }),
  }).catch(() => {});
}

async function postStory(u: User, a: Record<string, unknown>) {
  const title = clean(a.title, 200).replace(/\n+/g, " ");
  const story = clean(a.story, 2000).replace(/\n{3,}/g, "\n\n");
  if (title.length < 3) return text("The story needs a title.", true);
  if (story.length < 20) return text("The story is too short. Add a few sentences.", true);
  let link = clean(a.link, 500);
  if (link && !/^https:\/\//i.test(link)) link = /^http:\/\//i.test(link) ? link.replace(/^http:/i, "https:") : "https://" + link;

  const since = new Date(Date.now() - 864e5).toISOString();
  const { count } = await db.from("submissions").select("id", { count: "exact", head: true })
    .eq("email", u.email).like("consent", "Posted from Muse%").gte("created_at", since);
  if ((count ?? 0) >= POSTS_PER_DAY) return text(`That's ${POSTS_PER_DAY} stories today, the daily limit. Try again tomorrow.`, true);

  const urls = (Array.isArray(a.photo_urls) ? a.photo_urls : []).map(String).filter(Boolean);
  const raw = Array.isArray(a.photos) ? a.photos as { data?: string; mime_type?: string }[] : [];
  if (urls.length + raw.length > MAX_PHOTOS) return text(`Up to ${MAX_PHOTOS} photos per story.`, true);
  const photos: string[] = [];
  try {
    // All at once (order kept), so a full gallery doesn't run past the function's time limit.
    photos.push(...await Promise.all([
      ...raw.filter((p) => p?.data).map((p) => savePhoto(fromBase64(p.data!), p.mime_type ?? "image/jpeg")),
      ...urls.map(fetchPhoto),
    ]));
  } catch (e) {
    return text(`Nothing was posted. ${(e as Error).message}`, true);
  }

  const { data: v } = await db.from("verified").select("name, role").ilike("email", u.email).maybeSingle();
  const row = {
    section: "Good News",
    title,
    summary: story,
    town: clean(a.town, 60) || "Mansfield",
    link: link || null,
    photo_url: photos.length ? photos.join("\n") : null,
    email: u.email,
    name: v?.name ?? null,
    role: v?.role ?? null,
    consent: "Posted from Muse by the signed-in contributor, who confirmed the text and has permission to share the photos.",
  };
  // Insert as the contributor (not the service key), so the on_submit trigger decides live vs. review.
  const asUser = createClient(SUPABASE_URL, ANON, {
    global: { headers: { Authorization: `Bearer ${u.token}` } },
    auth: { persistSession: false, autoRefreshToken: false },
  });
  const { error } = await asUser.from("submissions").insert(row);
  if (error) return text("The site couldn't save the story: " + error.message, true);
  const { data: saved } = await db.from("submissions").select("id, status").eq("email", u.email)
    .eq("title", title).order("created_at", { ascending: false }).limit(1).maybeSingle();
  const live = saved?.status === "approved";

  await tellEditors(`${live ? "New on the site" : "Waiting for review"} from Muse: ${title}`, [
    `${v?.name ?? u.email} posted this from Muse${live ? ". It goes live on the next site refresh (about 15 minutes)." : ". It is waiting in the review queue."}`,
    "",
    title,
    "",
    story,
    "",
    photos.length ? `Photos: ${photos.length}` : "No photos.",
    "",
    `To ${live ? "take it down" : "approve or reject it"}, open ${SITE}/admin.html`,
  ]);

  return text(live
    ? `Posted. "${title}" will be live on ${SITE} within about 15 minutes${photos.length ? `, with ${photos.length} photo${photos.length > 1 ? "s" : ""}` : ""}. Story id: ${saved?.id ?? "unknown"}.`
    : `Sent. "${title}" is waiting for a Sunny Mansfield editor to approve it. Story id: ${saved?.id ?? "unknown"}.`);
}

async function listMine(u: User) {
  const { data } = await db.from("submissions").select("id, title, status, created_at")
    .eq("email", u.email).order("created_at", { ascending: false }).limit(10);
  if (!data?.length) return text("No stories yet.");
  const word: Record<string, string> = { approved: "live", pending: "waiting for review", rejected: "taken down" };
  return text(data.map((s) => `- ${s.title} (${word[s.status] ?? s.status}, ${String(s.created_at).slice(0, 10)}) id: ${s.id}`).join("\n"));
}

async function takeDown(u: User, a: Record<string, unknown>) {
  const id = String(a.id ?? "");
  if (!/^[0-9a-f-]{36}$/i.test(id)) return text("That isn't a story id. Use list_my_stories to find it.", true);
  const { data: s } = await db.from("submissions").select("id, title, email, status").eq("id", id).maybeSingle();
  if (!s || (s.email ?? "").toLowerCase() !== u.email) return text("That isn't one of your stories.", true);
  if (s.status === "rejected") return text(`"${s.title}" is already down.`);
  const { error } = await db.from("submissions").update({
    status: "rejected", reviewed_at: new Date().toISOString(), reviewed_by: "author (Muse)", review_note: "Taken down by the author",
  }).eq("id", id);
  if (error) return text("Couldn't take it down: " + error.message, true);
  await tellEditors(`Taken down from Muse: ${s.title}`, [`${u.email} took down "${s.title}" from Muse.`]);
  return text(`"${s.title}" comes off the site on the next refresh (about 15 minutes).`);
}

async function handle(msg: Record<string, unknown>, u: User) {
  const id = msg.id;
  const params = (msg.params ?? {}) as Record<string, unknown>;
  const ok = (result: unknown) => ({ jsonrpc: "2.0", id, result });
  switch (msg.method) {
    case "initialize": {
      const asked = String(params.protocolVersion ?? "");
      return ok({
        protocolVersion: VERSIONS.includes(asked) ? asked : VERSIONS[1],
        capabilities: { tools: { listChanged: false } },
        serverInfo: { name: "sunny-mansfield", title: "Sunny Mansfield", version: "1.0.0", websiteUrl: SITE },
        instructions: INSTRUCTIONS,
      });
    }
    case "ping":
      return ok({});
    case "tools/list":
      return ok({ tools: TOOLS });
    case "tools/call": {
      const args = (params.arguments ?? {}) as Record<string, unknown>;
      if (params.name === "post_story") return ok(await postStory(u, args));
      if (params.name === "list_my_stories") return ok(await listMine(u));
      if (params.name === "take_down_story") return ok(await takeDown(u, args));
      return { jsonrpc: "2.0", id, error: { code: -32602, message: `Unknown tool: ${params.name}` } };
    }
    default:
      return { jsonrpc: "2.0", id, error: { code: -32601, message: `Method not found: ${msg.method}` } };
  }
}

Deno.serve(async (req) => {
  const path = new URL(req.url).pathname;
  if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });
  // Tells Muse where to sign in (RFC 9728). Linked from the 401 below.
  if (path.endsWith("/.well-known/oauth-protected-resource")) {
    return json(200, {
      resource: SELF,
      authorization_servers: [`${SUPABASE_URL}/auth/v1`],
      bearer_methods_supported: ["header"],
      resource_name: "Sunny Mansfield",
      resource_documentation: SITE,
    });
  }
  if (req.method !== "POST") return json(405, { error: "This connector speaks MCP over POST." }, { Allow: "POST, OPTIONS" });

  const u = await signedIn(req);
  if (!u) {
    return json(401, { error: "Sign in to Sunny Mansfield first." }, {
      "WWW-Authenticate": `Bearer resource_metadata="${META}"`,
    });
  }

  let body: unknown;
  try { body = await req.json(); } catch { return json(400, { jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } }); }
  const batch = Array.isArray(body);
  const msgs = (batch ? body : [body]) as Record<string, unknown>[];
  const out = [];
  for (const m of msgs) {
    if (m && typeof m === "object" && "method" in m && "id" in m) out.push(await handle(m, u));
    // notifications (no id) and responses need no answer
  }
  if (!out.length) return new Response(null, { status: 202, headers: CORS });
  return json(200, batch ? out : out[0]);
});
