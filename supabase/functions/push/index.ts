// Good news alerts (web push). Run by pg_cron every 15 minutes (see "Good news alerts" in supabase/schema.sql).
//
// Reads the site's push.json (new neighbor stories), and sends the newest one nobody has had yet to every
// subscribed browser, through the standard Web Push protocol with our VAPID keys. Rules:
//   - 8 a.m. to 9 p.m. Eastern only, at most 2 alerts a day, at least 2 hours apart
//   - each story once (push_sent), and only stories from the last 2 days
//   - the very first run marks what's already on the site as done, so nobody gets a backlog
//   - addresses the push service says are gone (404/410) are deleted; 5 failures in a row and they're deleted too
// Deploy with Verify JWT off: the cron job proves itself with the push_cron_key Vault secret instead.
import webpush from "npm:web-push@3.6.7";
import { createClient } from "npm:@supabase/supabase-js@2.45.4";

const SITE = Deno.env.get("SITE_URL") ?? "https://sunnymansfield.com";
const VAPID_PUBLIC = "BGzHPa9AsUpJeCps86C9C4e8rXDoVzotJo2qY5ZucOobrSByhgoZFq15jc--jHruxT83oayP0q2hxY7WvwmDgiU";
const CONTACT = "mailto:hello@sunnymansfield.com";
const START_HOUR = 8, END_HOUR = 21, PER_DAY = 2, GAP_HOURS = 2, MAX_AGE_HOURS = 48;
const BATCH = 500, PARALLEL = 50;

type Item = { id: string; title: string; body: string; url: string; image?: string; date: string };
type Sub = { endpoint: string; p256dh: string; auth: string };

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function sameSecret(a: string, b: string) {
  if (!a || !b || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function eastern(d = new Date()) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", hourCycle: "h23",
  }).formatToParts(d).map((p) => [p.type, p.value]));
  return { day: `${parts.year}-${parts.month}-${parts.day}`, hour: +parts.hour };
}

Deno.serve(async (req) => {
  if (req.method !== "POST") return json({ error: "POST only" }, 405);
  const sb = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!, {
    auth: { persistSession: false },
  });
  const { data: secrets, error: secretError } = await sb.rpc("push_secrets");
  if (secretError || !secrets?.push_vapid_private || !secrets?.push_cron_key) {
    return json({ error: "push secrets missing from the Vault" }, 500);
  }
  if (!sameSecret(req.headers.get("x-push-key") ?? "", secrets.push_cron_key)) return json({ error: "not allowed" }, 401);
  webpush.setVapidDetails(CONTACT, VAPID_PUBLIC, secrets.push_vapid_private);

  const res = await fetch(`${SITE}/push.json?t=${Date.now()}`, { headers: { "Cache-Control": "no-cache" } });
  if (!res.ok) return json({ error: `push.json: ${res.status}` }, 502);
  const items: Item[] = ((await res.json()).items ?? []).filter((x: Item) => x?.id && x?.title && x?.url?.startsWith(SITE));

  const { data: sentRows, error: sentError } = await sb.from("push_sent").select("item_id,sent_at,status");
  if (sentError) return json({ error: sentError.message }, 500);
  const done = new Set(sentRows.map((r) => r.item_id));

  // First run ever: what's on the site now is old news to everyone. Mark it done without sending.
  if (sentRows.length === 0) {
    const rows = [{ item_id: "_start", title: "alerts switched on", status: "skipped" },
      ...items.map((x) => ({ item_id: x.id, title: x.title, status: "skipped" }))];
    await sb.from("push_sent").insert(rows);
    return json({ started: true, skipped: items.length });
  }

  const now = new Date(), et = eastern(now);
  if (et.hour < START_HOUR || et.hour >= END_HOUR) return json({ waiting: "quiet hours" });
  const real = sentRows.filter((r) => r.status !== "skipped");
  if (real.filter((r) => eastern(new Date(r.sent_at)).day === et.day).length >= PER_DAY) return json({ waiting: "daily limit" });
  const newest = Math.max(0, ...real.map((r) => +new Date(r.sent_at)));
  if (now.getTime() - newest < GAP_HOURS * 3600e3) return json({ waiting: "spacing" });

  const fresh = items.filter((x) => !done.has(x.id));
  // Stories that waited too long (quiet hours, daily limit) are retired quietly rather than sent late.
  const stale = fresh.filter((x) => now.getTime() - +new Date(x.date) > MAX_AGE_HOURS * 3600e3);
  if (stale.length) await sb.from("push_sent").insert(stale.map((x) => ({ item_id: x.id, title: x.title, status: "skipped" })));
  const item = fresh.find((x) => !stale.includes(x));
  if (!item) return json({ waiting: "nothing new" });

  // Claim it first: the primary key stops an overlapping run from sending the same story twice.
  const { error: claimError } = await sb.from("push_sent").insert({ item_id: item.id, title: item.title, status: "sending" });
  if (claimError) return json({ waiting: "already claimed" });

  const payload = JSON.stringify({
    title: item.title, body: item.body, url: item.url, image: item.image || undefined, tag: `story-${item.id}`, ts: +new Date(item.date),
  });
  const options = { TTL: 6 * 3600, urgency: "normal" as const, topic: "story", timeout: 15000 };
  let delivered = 0, removed = 0, after = "";
  for (;;) {
    // Page by address (not by offset), so addresses deleted along the way don't make anyone get skipped.
    const { data: subs, error } = await sb.from("push_subscriptions").select("endpoint,p256dh,auth")
      .gt("endpoint", after).order("endpoint").limit(BATCH);
    if (error) break;
    const ok: string[] = [], gone: string[] = [], failed: string[] = [];
    for (let i = 0; i < subs.length; i += PARALLEL) {
      await Promise.all((subs as Sub[]).slice(i, i + PARALLEL).map(async (s) => {
        try {
          await webpush.sendNotification({ endpoint: s.endpoint, keys: { p256dh: s.p256dh, auth: s.auth } }, payload, options);
          ok.push(s.endpoint);
        } catch (err) {
          const code = (err as { statusCode?: number }).statusCode;
          (code === 404 || code === 410 ? gone : failed).push(s.endpoint);
          if (code !== 404 && code !== 410) console.warn("push failed", code, String((err as Error).message).slice(0, 200));
        }
      }));
    }
    await sb.rpc("push_report", { ok, gone, failed });
    delivered += ok.length;
    removed += gone.length;
    if (subs.length < BATCH) break;
    after = subs[subs.length - 1].endpoint;
  }
  await sb.from("push_sent").update({ status: "sent", delivered, removed }).eq("item_id", item.id);
  return json({ sent: item.id, delivered, removed });
});
