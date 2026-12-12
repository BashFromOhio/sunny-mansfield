-- New-post alerts, "needs a photo / fuller write-up" drafts, and the positivity check.
-- Paste into Supabase > SQL Editor and click Run. Safe to run again. Then deploy supabase/functions/notify
-- (Edge Functions > Deploy new function, name "notify", Verify JWT OFF: the cron job proves itself with the
-- push_cron_key Vault secret, the same way the push alerts do).
--
-- What it does:
--  1. Every 5 minutes, the notify function emails Bash each post that came in through the site since the last check:
--     what it is, who sent it, the photo, and whether it's waiting for review or already live.
--  2. When a post misses the standard (no photo, or under 50 words), that email carries a ready-made request to the
--     sender, as a one-tap link that opens it in your own email app. Nothing goes to the sender until you press Send.
--  3. Verified senders' posts no longer go live on their own when they sound like bad news or a loss
--     ("Ontario Girls Fall to Galion, 62-50"). They wait for an editor, and the alert says why.

-- The photo and write-up standard (the same function as in schema.sql; repeated here so this file runs on its own).
create or replace function public.quality_problem(p_section text, p_summary text, p_photo text, p_link text) returns text
language sql immutable set search_path = public as $$
  select case
    when p_section in ('Join the team', 'Advertise', 'Fundraiser', 'Job', 'Home for Rent or Sale', 'Birthday', 'Bracket',
                       'Headline', 'Link', 'Hide', 'Shout-Out', 'Free Stuff', 'Buy & Sell', 'Event Flyer') then null
    when coalesce(p_photo, '') !~* 'https?://\S+' and coalesce(p_link, '') !~* '^https?://(www\.|m\.)?(youtube\.com|youtu\.be)/'
      then 'Needs a real photo before it can go on the site.'
    when coalesce(array_length(regexp_split_to_array(btrim(coalesce(p_summary, '')), '\s+'), 1), 0) < 50
         or btrim(coalesce(p_summary, '')) = ''
      then 'Needs a fuller write-up (at least 50 words) before it can go on the site.'
  end;
$$;

-- The positivity check: a headline or write-up that reads like a loss or bad news. Returns why, or null when it's fine.
-- Celebration Of Life posts and listings that aren't stories are left out.
create or replace function public.tone_problem(p_section text, p_title text, p_summary text) returns text
language sql immutable set search_path = public as $$
  select case
    when p_section in ('Celebration Of Life', 'Join the team', 'Advertise', 'Job', 'Home for Rent or Sale', 'Birthday',
                       'Bracket', 'Headline', 'Link', 'Hide', 'Free Stuff', 'Buy & Sell') then null
    when coalesce(p_title, '') ~* '\m(falls?|fell|loses?|lost|drops?|dropped|stumbles?|stumbled|bows?|bowed|slips?|slipped|falters?|faltered) (to|against)\M'
      or coalesce(p_title, '') ~* '\m(defeated|beaten|edged|upset|routed|blanked|shut out|eliminated|knocked out) by\M'
      or coalesce(p_title, '') ~* '\m(loss(es)? (to|at|against)|falls? short|comes? up short|season ends|winless|losing streak)\M'
      then 'Sounds like a loss. Sunny Mansfield shares wins, so an editor should look first.'
    when coalesce(p_title, '') ~* '\m(killed|murder\w*|homicide|shooting|stabb\w*|fatal\w*|crash\w*|wreck|arrest\w*|charged|indict\w*|sentenced|convicted|overdose\w*|lawsuit|sued|layoffs?|laid off|bankrupt\w*|evict\w*|scam\w*|fraud|lockdown|assault\w*|robbery|burglar\w*|stolen|injured|victims?)\M'
      or coalesce(p_summary, '') ~* '\m(killed|murdered|homicide|shooting|stabbing|stabbed|fatal (crash|accident|shooting)|overdosed?|arrested|indicted)\M'
      then 'Mentions bad news (crime, crashes, layoffs and the like), so an editor should look first.'
  end;
$$;

-- Section labels that change how a post is handled are stored in their exact spelling, whatever case the sender used,
-- so "hide" or "fundraiser" can't slip past the checks below (they compare exact labels) and still be read by the build.
create or replace function public.canonical_section(p text) returns text
language sql immutable set search_path = public as $$
  select coalesce((select l from unnest(array['Join the team', 'Advertise', 'Fundraiser', 'Job', 'Home for Rent or Sale',
                     'Birthday', 'Bracket', 'Headline', 'Link', 'Hide', 'Shout-Out', 'Free Stuff', 'Buy & Sell',
                     'Event Flyer', 'Celebration Of Life']) l
                   where lower(l) = lower(btrim(coalesce(p, ''))) limit 1), p);
$$;

-- New posts always start in review, unless the sender is signed in with a confirmed email on the verified list.
-- Their posts also wait when they miss the quality standard (no photo, or under 50 words) or fail the positivity check.
create or replace function public.on_submit() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  signed_in text := lower(auth.jwt() ->> 'email');
  confirmed text := public.confirmed_email();
begin
  new.section := public.canonical_section(new.section);
  new.status := 'pending';
  new.reviewed_at := null;
  new.reviewed_by := null;
  new.created_at := now();
  new.verified_at := null;  -- only the "verify" Edge Function can mark an email as confirmed
  if signed_in is not null then
    new.email := signed_in;  -- a signed-in sender can't claim someone else's address
    if new.section not in ('Join the team', 'Advertise', 'Fundraiser', 'Job', 'Home for Rent or Sale', 'Birthday', 'Bracket', 'Headline', 'Link', 'Hide')
       and confirmed = signed_in
       and exists (select 1 from verified where lower(email) = confirmed)
       and public.quality_problem(new.section, new.summary, new.photo_url, new.link) is null  -- short or photo-less posts wait for an editor
       and public.tone_problem(new.section, new.title, new.summary) is null then              -- so do losses and bad news
      new.status := 'approved';
      new.reviewed_at := now();
      new.reviewed_by := 'verified';
    end if;
  end if;
  return new;
end $$;
drop trigger if exists submissions_on_submit on public.submissions;
create trigger submissions_on_submit before insert on public.submissions
  for each row execute function public.on_submit();

-- Nobody can approve a post that misses the quality standard, from the admin page or straight from SQL (PR 125's lock;
-- the same as in schema.sql, repeated so this file runs on its own).
create or replace function public.on_approve() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  problem text := public.quality_problem(new.section, new.summary, new.photo_url, new.link);
begin
  if new.status = 'approved' and problem is not null
     and (old.status is distinct from 'approved' or old.summary is distinct from new.summary
          or old.photo_url is distinct from new.photo_url or old.section is distinct from new.section) then
    raise exception 'Can''t approve "%": %', left(new.title, 80), problem using errcode = 'check_violation';
  end if;
  return new;
end $$;
drop trigger if exists submissions_on_approve on public.submissions;
create trigger submissions_on_approve before update on public.submissions
  for each row execute function public.on_approve();

-- Which posts Bash has already been told about. Only the service key can read it.
create table if not exists public.submission_alerts (
  submission_id uuid primary key,
  sent_at timestamptz not null default now()
);
alter table public.submission_alerts enable row level security;  -- no policies: closed to the public

-- The posts to tell Bash about: everything from the last 3 days not alerted yet, with the reasons it falls short.
-- Removal requests ("Hide") and headline picks are editor tools, so they're left out.
create or replace function public.alert_queue() returns table (
  id uuid, created_at timestamptz, section text, title text, summary text, photo_url text, link text, name text,
  email text, town text, status text, reviewed_by text, words int, quality text, tone text
)
language sql stable security definer set search_path = public as $$
  select s.id, s.created_at, s.section, s.title, s.summary, s.photo_url, s.link, s.name, s.email, s.town, s.status,
         s.reviewed_by,
         coalesce(array_length(regexp_split_to_array(nullif(btrim(coalesce(s.summary, '')), ''), '\s+'), 1), 0),
         public.quality_problem(s.section, s.summary, s.photo_url, s.link),
         public.tone_problem(s.section, s.title, s.summary)
  from submissions s
  where s.created_at > now() - interval '3 days'
    and s.section not in ('Hide', 'Headline')
    and not exists (select 1 from submission_alerts a where a.submission_id = s.id)
  order by s.created_at;
$$;
revoke all on function public.alert_queue() from public, anon, authenticated;
grant execute on function public.alert_queue() to service_role;

-- The first run shouldn't email a backlog: mark everything already in the database as told.
insert into public.submission_alerts (submission_id) select id from public.submissions on conflict do nothing;

-- Run the notify function every 5 minutes (needs pg_cron, pg_net and the Vault secrets push_cron_key and project_url,
-- which the push alerts already set up).
create extension if not exists pg_net with schema extensions;
do $$ begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    perform cron.schedule('submission-alerts', '*/5 * * * *', $job$
      select net.http_post(
        url := (select decrypted_secret from vault.decrypted_secrets where name = 'project_url') || '/functions/v1/notify',
        headers := jsonb_build_object('Content-Type', 'application/json',
          'x-push-key', (select decrypted_secret from vault.decrypted_secrets where name = 'push_cron_key')),
        body := '{}'::jsonb, timeout_milliseconds := 60000)
      where exists (select 1 from vault.decrypted_secrets where name = 'push_cron_key')
        and exists (select 1 from public.alert_queue());
    $job$);
  end if;
end $$;
