// Jev probe: try new Jev questions on sample text without touching the site.
// POST { probe: [{ state, questions, images? }, ...] } -> { answers: [...] }. images: { placeholder: { format, url } }.
// Deploy with Verify JWT off: callers prove themselves with the push_cron_key Vault secret (x-push-key), like notify.
import { createClient } from "npm:@supabase/supabase-js@2.45.4";
import { encodeBase64 } from "jsr:@std/encoding@1/base64";

const json = (b: unknown, s = 200) => new Response(JSON.stringify(b), { status: s, headers: { "Content-Type": "application/json" } });

Deno.serve(async (req) => {
  const sb = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!, { auth: { persistSession: false } });
  const { data: secrets } = await sb.rpc("push_secrets");
  const given = req.headers.get("x-push-key") ?? "";
  if (!secrets?.push_cron_key || given !== secrets.push_cron_key) return json({ error: "not allowed" }, 401);
  const key = Deno.env.get("TYPESAFE_API_KEY");
  if (!key) return json({ error: "TYPESAFE_API_KEY missing" }, 400);
  const { probe = [] } = await req.json().catch(() => ({}));
  const answers = await Promise.all(probe.slice(0, 60).map(async (p: any) => {
    const headers: Record<string, string> = { "Authorization": `Bearer ${key}`, "Content-Type": "application/json" };
    const body: any = { model: Deno.env.get("JEV_MODEL") ?? "jev-latest", state: p.state, questions: p.questions };
    if (p.images) {
      body.assets = {};
      for (const [ph, im] of Object.entries<any>(p.images)) {
        const r = await fetch(im.url);
        body.assets[ph] = { type: "image", format: im.format, data_base64: encodeBase64(new Uint8Array(await r.arrayBuffer())) };
      }
      headers["TypeSafe-Danger-Zone-Images"] = "true";
    }
    const r = await fetch("https://api.typesafe.ai/v1/systemone", { method: "POST", headers, body: JSON.stringify(body) });
    return r.ok ? (await r.json()).answers : { error: `${r.status}: ${(await r.text()).slice(0, 300)}` };
  }));
  return json({ answers });
});
