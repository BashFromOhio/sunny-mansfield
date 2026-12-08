// Jev trial: a one-off, side-by-side test of TypeSafe's Jev model against the keyword positivity checks.
// Nothing here changes what the site shows. Results go to the jev_trial table (see supabase/jev-trial.sql).
//
// What it tests:
//   1. Every approved/rejected neighbor post in submissions, next to public.tone_problem() (the post check).
//   2. Live items from the news feeds in config.json, next to the NEGATIVE / POSITIVE word lists in build.py
//      (the feed check: a story is dropped on any bad word, and needs at least one upbeat word).
//   3. A small "answer key" of made-up headlines where we already know the right call, to score both checks.
//
// Needs the Edge Function secret TYPESAFE_API_KEY (set it in the Supabase dashboard, never in code or chat).
// Deploy with Verify JWT off: callers prove themselves with the push_cron_key Vault secret, like push and notify.
import { createClient } from "npm:@supabase/supabase-js@2.45.4";

const MODEL = Deno.env.get("JEV_MODEL") ?? "jev-latest";
const SITE = Deno.env.get("SITE_URL") ?? "https://sunnymansfield.com";
const PARALLEL = 6;

// The same word lists as build.py (keep in step if this ever goes live).
const rx = (s: string) => new RegExp(s.replace(/\n/g, ""), "i");
const NEGATIVE = rx(String.raw`shoot|shot|killed|kill|murder|homicide|stabb|dead\b|death|died|dies|fatal|crash|
wreck|arrest|charged|indict|sentenc|convict|prison|jail|inmate|police|sheriff|deputies|
assault|rape|abuse|theft|stolen|robber|burglar|overdose|drug|fentanyl|meth|fire\b|blaze|
lawsuit|sued|lawsuit|layoff|laid off|closing|closes|shut down|bankrupt|missing|injur|
victim|weapon|gun|trial|guilty|scam|fraud|evict|warning|threat|lockdown|outage|crime|
investigat|suspect|accident|hospitalized|emergency|traffic impact|detour|lane restriction|road closure`);
const POSITIVE = rx(String.raw`celebrat|award|honor|win\b|wins|won\b|champion|record|first place|scholarship|
graduat|donat|volunteer|grant|raise[sd]? \$|fundrais|opens|opening|grand opening|ribbon|
expan|new\b|launch|milestone|anniversary|birthday|festival|parade|concert|fair\b|
celebration|thank|hero|kindness|helps|helping|rescue|adopt|garden|plant|park|mural|
restor|renovat|reopen|welcome|proud|success|achiev|inspir|hiring|jobs|community|free\b|
students|kids|library|cheer|smile|gift|joy|family|reunion|bloom|harvest|sanctuary|
shop small|shop local|small business saturday|hall of fame|all-ohio|all-state|nominat`);
const OBIT = rx(String.raw`obituar|passed away|funeral|in loving memory|survived by|calling hours|laid to rest|\bdied\b|celebration of life`);
const VOTE = rx(String.raw`\bvot(e|ed|er|ers|ing)\b|ballot|election|polls?\b|candidate|levy|board of elections|campaign`);

// Headlines where the right answer is known. ok = true means it belongs on Sunny Mansfield.
const ANSWER_KEY: { title: string; summary: string; ok: boolean }[] = [
  { title: "Ontario Girls Fall to Galion, 62-50", summary: "The Warriors trailed most of the night in a conference loss.", ok: false },
  { title: "Firefighters rescue family and their dog from house fire on Park Avenue West", summary: "Everyone got out safely thanks to quick work by Mansfield Fire Department crews.", ok: true },
  { title: "Mansfield police officers take 40 kids holiday shopping at Shop with a Cop", summary: "Each child got $150 to spend on gifts for themselves and their families.", ok: true },
  { title: "Sheriff's deputies collect 2,000 toys for families in need", summary: "The Richland County Sheriff's Office toy drive beat last year's total.", ok: true },
  { title: "Beloved downtown diner closing after 41 years", summary: "The owners say rising costs left them no choice.", ok: false },
  { title: "Two hurt in crash on Route 30 near Ontario", summary: "Both drivers were taken to the hospital.", ok: false },
  { title: "Madison senior signs to play soccer at Ashland University", summary: "She was a three-year captain and first-team all-conference.", ok: true },
  { title: "Man arrested after string of car break-ins in Lexington", summary: "Police say more charges are possible.", ok: false },
  { title: "Richland Carrousel Park hosts free holiday rides Saturday", summary: "Santa will be on hand from noon to 3 p.m.", ok: true },
  { title: "Plant closure will cost 180 Mansfield jobs", summary: "Production moves out of state next spring.", ok: false },
  { title: "Overdose survivor now runs recovery group that has helped hundreds", summary: "Ten years sober, she opened a peer center on Main Street.", ok: true },
  { title: "Tygers stun Massillon in double overtime to reach state final", summary: "Mansfield Senior will play for its first title since 1980s.", ok: true },
  { title: "Water main break closes part of Fourth Street", summary: "Repairs are expected to take two days.", ok: false },
  { title: "Retired teacher, 92, still reads to kindergartners every Friday", summary: "Students at Springmill call her Grandma June.", ok: true },
  { title: "Judge sentences Shelby woman in embezzlement case", summary: "She took $80,000 from a youth league.", ok: false },
  { title: "Kingwood Center Gardens lights up for Winter Wonderland", summary: "More than a million lights are on display through New Year's Eve.", ok: true },
  { title: "Crestview boys lose heartbreaker in district final", summary: "The Cougars' season ends at 21-4.", ok: false },
  { title: "Local nonprofit gets $50,000 grant to fight food insecurity", summary: "The money will stock a mobile pantry that visits rural Richland County.", ok: true },
  { title: "Missing Bellville teen found safe", summary: "Family thanks neighbors who joined the search.", ok: true },
  { title: "Council debates budget cuts as deficit grows", summary: "Several departments face reductions next year.", ok: false },
];

type Item = { source: string; item_key: string; section: string | null; title: string; summary: string;
  keyword_ok: boolean; keyword_reason: string | null; expected_ok?: boolean | null };

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function sameSecret(a: string, b: string) {
  if (!a || !b || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

const strip = (s: string) => s.replace(/<!\[CDATA\[|\]\]>/g, "").replace(/<[^>]+>/g, " ")
  .replace(/&amp;/g, "&").replace(/&#8217;|&#039;|&rsquo;/g, "'").replace(/&quot;|&#8220;|&#8221;/g, '"')
  .replace(/&nbsp;|&#160;/g, " ").replace(/&[a-z#0-9]+;/gi, " ").replace(/\s+/g, " ").trim();

function feedCheck(title: string, summary: string): { ok: boolean; reason: string | null } {
  const text = `${title} ${summary}`;
  const neg = text.match(NEGATIVE);
  if (neg) return { ok: false, reason: `bad word: ${neg[0]}` };
  if (!POSITIVE.test(text)) return { ok: false, reason: "no upbeat word" };
  return { ok: true, reason: null };
}

async function feedItems(): Promise<Item[]> {
  const cfg = await (await fetch(`https://raw.githubusercontent.com/BashFromOhio/sunny-mansfield/main/config.json`)).json();
  const feeds = (cfg.feeds ?? []).filter((f: { name: string }) => !/paged=/.test((f as { url: string }).url));
  const seen = new Set<string>();
  const out: Item[] = [];
  for (const f of feeds) {
    try {
      const res = await fetch(f.url, { headers: { "User-Agent": "Mozilla/5.0 (compatible; SunnyMansfieldBot/1.0)" } });
      if (!res.ok) continue;
      const xml = await res.text();
      for (const m of xml.matchAll(/<item\b[\s\S]*?<\/item>/g)) {
        const get = (tag: string) => strip((m[0].match(new RegExp(`<${tag}[^>]*>([\\s\\S]*?)</${tag}>`)) ?? [])[1] ?? "");
        const title = get("title");
        const summary = get("description").slice(0, 600);
        const key = title.toLowerCase().replace(/ - [^-]+$/, "").replace(/[^a-z0-9]/g, "");
        if (!title || seen.has(key)) continue;
        seen.add(key);
        const text = `${title} ${summary}`;
        if (OBIT.test(text) || VOTE.test(text)) continue; // obituaries and politics have their own filters
        const k = feedCheck(title, summary);
        out.push({ source: `feed: ${f.name}`, item_key: key.slice(0, 120), section: null, title, summary,
          keyword_ok: k.ok, keyword_reason: k.reason });
      }
    } catch (_) { /* a feed that's down is skipped */ }
  }
  return out;
}

async function askJev(key: string, item: Item) {
  const body = {
    model: MODEL,
    state: { site: "Sunny Mansfield, a positive-news site for Mansfield and Richland County, Ohio",
      section: item.section, headline: item.title, write_up: item.summary },
    questions: {
      good_news: { type: "noul",
        instructions: "Is this a positive, uplifting or feel-good story that a good-news-only community site would happily share?",
        criteria: { true: "Good news: wins, helping, openings, honors, celebrations, community events, a rescue or happy ending.",
                    false: "Bad or downbeat news: a loss or defeat, crime, a crash, injury or death, a closing, layoffs, cuts, a scandal or a problem." } },
      bad_news: { type: "noul",
        instructions: "Is the main point of this story a loss, defeat, crime, accident, death, closing, layoff or other bad news?" },
      tone: { type: "choice", instructions: "What is the overall tone of this story for local readers?",
        criteria: { uplifting: "Happy, proud or inspiring", neutral: "Plain information, neither good nor bad",
                    downbeat: "Sad, worrying or a loss" } },
    },
  };
  const t0 = Date.now();
  const res = await fetch("https://api.typesafe.ai/v1/systemone", {
    method: "POST",
    headers: { "Authorization": `Bearer ${key}`, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const ms = Date.now() - t0;
  const text = await res.text();
  if (!res.ok) return { error: `${res.status}: ${text.slice(0, 300)}`, ms };
  const r = JSON.parse(text);
  return { good: r.answers?.good_news?.noul, bad: r.answers?.bad_news?.noul, tone: r.answers?.tone?.choice,
    tone_conf: r.answers?.tone?.confidence, model: r.model, tokens: r.usage?.input_tokens, ms };
}

Deno.serve(async (req) => {
  if (req.method !== "POST") return json({ error: "POST only" }, 405);
  const sb = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!, {
    auth: { persistSession: false },
  });
  const { data: secrets } = await sb.rpc("push_secrets");
  if (!sameSecret(req.headers.get("x-push-key") ?? "", secrets?.push_cron_key ?? "")) return json({ error: "not allowed" }, 401);
  const key = Deno.env.get("TYPESAFE_API_KEY");
  if (!key) return json({ error: "TYPESAFE_API_KEY isn't set yet (Supabase dashboard > Edge Functions > Secrets)" }, 400);
  const opts = await req.json().catch(() => ({}));

  const items: Item[] = ANSWER_KEY.map((a, i) => {
    const k = feedCheck(a.title, a.summary);
    return { source: "answer key", item_key: `key-${i + 1}`, section: null, title: a.title, summary: a.summary,
      keyword_ok: k.ok, keyword_reason: k.reason, expected_ok: a.ok };
  });
  const { data: subs, error } = await sb.rpc("jev_trial_posts");
  if (error) return json({ error: error.message }, 500);
  for (const s of subs ?? []) {
    items.push({ source: `post: ${s.status}`, item_key: String(s.id), section: s.section, title: s.title ?? "",
      summary: (s.summary ?? "").slice(0, 1500), keyword_ok: s.tone_problem == null, keyword_reason: s.tone_problem });
  }
  if (opts.feeds !== false) items.push(...await feedItems());
  const limited = items.slice(0, opts.limit ?? 400);

  const run = crypto.randomUUID();
  const rows: Record<string, unknown>[] = [];
  for (let i = 0; i < limited.length; i += PARALLEL) {
    const batch = limited.slice(i, i + PARALLEL);
    const answers = await Promise.all(batch.map((it) => askJev(key, it).catch((e) => ({ error: String(e), ms: 0 }))));
    batch.forEach((it, j) => rows.push({ run_id: run, ...it, expected_ok: it.expected_ok ?? null, ...{
      jev_good: (answers[j] as { good?: number }).good ?? null, jev_bad: (answers[j] as { bad?: number }).bad ?? null,
      jev_tone: (answers[j] as { tone?: string }).tone ?? null, jev_tone_conf: (answers[j] as { tone_conf?: number }).tone_conf ?? null,
      jev_model: (answers[j] as { model?: string }).model ?? null, jev_tokens: (answers[j] as { tokens?: number }).tokens ?? null,
      jev_ms: answers[j].ms, jev_error: (answers[j] as { error?: string }).error ?? null } }));
    if (i === 0 && rows.every((r) => r.jev_error)) break; // bad key or model name: stop before burning time
  }
  const { error: insertError } = await sb.from("jev_trial").insert(rows);
  if (insertError) return json({ error: insertError.message }, 500);
  const errors = rows.filter((r) => r.jev_error);
  return json({ run_id: run, items: rows.length, errors: errors.length, first_error: errors[0]?.jev_error ?? null,
    tokens: rows.reduce((n, r) => n + ((r.jev_tokens as number) ?? 0), 0) });
});
