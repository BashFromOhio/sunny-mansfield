// Facebook Messenger for the Sunny Mansfield Page (Facebook growth automations #19 and #20).
//
// #19 Story tips: when someone messages the Page a photo and a few sentences (in one message or several within an hour),
//     it becomes a pending submission on the site, exactly like one sent through submit.html, and waits for an editor.
//     The photo is copied into the site's "photos" storage bucket, because Messenger's own links expire.
// #20 Quick answers: a message that's just "merch" or "newsletter" (words in ANSWERS below) gets the right link back,
//     at most once a day per person. Business Suite's own FAQ already answers submit / advertise / birthdays, so those
//     are left to it; add a word here only if it isn't in the Business Suite FAQ, or both would answer.
//
// Each is OFF until its function secret is "on": MESSENGER_TIPS (#19), MESSENGER_ANSWERS (#20).
// Secrets: FB_APP_SECRET (checks Facebook really sent the webhook), MESSENGER_VERIFY_TOKEN (any phrase you pick, typed
// into the Meta app's webhook setup too), FB_PAGE_TOKEN (a Page token with pages_messaging), and the usual
// SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY that every function gets.
// Deploy with Verify JWT OFF (Facebook can't send a Supabase login). Webhook: Meta app > Webhooks > Page > "messages",
// callback https://<project>.supabase.co/functions/v1/messenger. Then subscribe the Page to the app.
import { createClient } from "npm:@supabase/supabase-js@2.45.4";

const SITE = Deno.env.get("SITE_URL") ?? "https://sunnymansfield.com";
const ON = (name: string) => (Deno.env.get(name) ?? "").trim().toLowerCase() === "on";
const MIN_WORDS = 15;          // enough words to be a story tip and not just "hi"
const GATHER_MS = 60 * 60 * 1000;
const ANSWERS: Record<string, string> = {
  merch: `Mansfield merch from Mansfield Supply Co. is here: ${SITE}/shop.html#merch ☀️`,
  newsletter: `Get Mansfield's good news in your inbox every Thursday, free: ${SITE}/?subscribe=1 ☀️`,
};

async function validSignature(req: Request, body: string): Promise<boolean> {
  const secret = Deno.env.get("FB_APP_SECRET") ?? "";
  const sig = req.headers.get("x-hub-signature-256") ?? "";
  if (!secret || !sig.startsWith("sha256=")) return false;
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(body)));
  const hex = Array.from(mac).map((b) => b.toString(16).padStart(2, "0")).join("");
  return hex === sig.slice(7);
}

async function reply(psid: string, text: string) {
  const token = Deno.env.get("FB_PAGE_TOKEN") ?? "";
  if (!token) return;
  await fetch(`https://graph.facebook.com/v25.0/me/messages?access_token=${encodeURIComponent(token)}`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ recipient: { id: psid }, messaging_type: "RESPONSE", message: { text } }),
  });
}

async function keepPhoto(db: ReturnType<typeof createClient>, url: string): Promise<string> {
  const r = await fetch(url);
  if (!r.ok) return "";
  const type = r.headers.get("content-type") ?? "image/jpeg";
  if (!type.startsWith("image/")) return "";
  const name = `messenger/${crypto.randomUUID()}.${type.includes("png") ? "png" : "jpg"}`;
  const { error } = await db.storage.from("photos").upload(name, new Uint8Array(await r.arrayBuffer()), { contentType: type });
  if (error) return "";
  return db.storage.from("photos").getPublicUrl(name).data.publicUrl;
}

const words = (t: string) => (t.match(/[A-Za-z']{2,}/g) ?? []).length;

Deno.serve(async (req) => {
  const url = new URL(req.url);
  if (req.method === "GET") {  // Facebook's one-time webhook check
    const ok = url.searchParams.get("hub.mode") === "subscribe" &&
      url.searchParams.get("hub.verify_token") === (Deno.env.get("MESSENGER_VERIFY_TOKEN") ?? "\u0000");
    return new Response(ok ? url.searchParams.get("hub.challenge") ?? "" : "no", { status: ok ? 200 : 403 });
  }
  const body = await req.text();
  if (!(await validSignature(req, body))) return new Response("bad signature", { status: 401 });
  const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!);
  const data = JSON.parse(body);
  for (const entry of data.entry ?? []) {
    for (const ev of entry.messaging ?? []) {
      const psid: string = ev.sender?.id ?? "";
      const msg = ev.message;
      if (!psid || !msg || msg.is_echo) continue;
      const text: string = (msg.text ?? "").trim();
      const pics: string[] = (msg.attachments ?? []).filter((a: any) => a.type === "image").map((a: any) => a.payload?.url).filter(Boolean);
      const { data: row } = await db.from("messenger_tips").select("*").eq("psid", psid).maybeSingle();
      const now = Date.now();

      // #20 quick answers
      const word = text.toLowerCase().replace(/[^a-z]/g, "");
      if (ON("MESSENGER_ANSWERS") && ANSWERS[word] && !pics.length) {
        const today = new Date().toISOString().slice(0, 10);
        const answered = (row?.answered ?? {}) as Record<string, string>;
        if (answered[word] !== today) {
          await reply(psid, ANSWERS[word]);
          await db.from("messenger_tips").upsert({ psid, answered: { ...answered, [word]: today }, updated_at: row?.updated_at ?? new Date().toISOString() });
        }
        continue;
      }
      if (!ON("MESSENGER_TIPS")) continue;

      // #19 story tips: gather this sender's messages from the last hour
      const fresh = row && now - new Date(row.updated_at).getTime() < GATHER_MS && !row.submitted_at;
      const kept = await Promise.all(pics.slice(0, 6).map((p) => keepPhoto(db, p)));
      const allText = [fresh ? row.text : "", text].filter(Boolean).join("\n\n").slice(0, 2000);
      const allPhotos = [...(fresh ? row.photos : []), ...kept.filter(Boolean)].slice(0, 9);
      await db.from("messenger_tips").upsert({ psid, text: allText, photos: allPhotos, updated_at: new Date().toISOString(),
        submitted_at: null, answered: row?.answered ?? {} });
      if (allPhotos.length && words(allText) >= MIN_WORDS) {
        const first = allText.split(/[.!?\n]/)[0].trim();
        const title = (first.length >= 3 ? first : "Good news from Messenger").slice(0, 120);
        const { error } = await db.from("submissions").insert({
          section: "Good News", title, summary: allText, photo_url: allPhotos.join(" "), name: "Sent on Messenger",
          consent: "Sent to the Page on Facebook Messenger; editor to confirm photo permission before approving.",
        });
        if (!error) {
          await db.from("messenger_tips").update({ submitted_at: new Date().toISOString() }).eq("psid", psid);
          await reply(psid, "Thank you! ☀️ Your story is with our editors now. If we need anything else we'll message you here.");
        }
      }
      // No "send us a photo" nudge here: Business Suite's own auto reply already greets new messages.
    }
  }
  return new Response("ok");
});
