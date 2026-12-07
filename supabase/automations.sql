-- Growth-plan automations (GitHub Actions in this repo). Paste into Supabase > SQL Editor and click Run. Safe to run again.

-- What the automations already sent, so a repeated or late run never emails anyone twice
-- ("You're featured" notices, sponsor renewal reminders, monthly sponsor reports).
-- Only a key like "featured:<submission id>" is kept, never an email address. Nobody but the service key can read it.
create table if not exists public.automation_log (
  key text primary key check (char_length(key) <= 300),
  kind text not null,
  sent_at timestamptz not null default now()
);
create index if not exists automation_log_kind_idx on public.automation_log (kind, sent_at desc);
alter table public.automation_log enable row level security;  -- no policies: closed to the public

-- Sponsor ads count their own views and clicks as "/_ad/<spot>/<name>/view" and ".../click" rows in page_views
-- (through count_view, like every page). Keep those rows out of the site's reach numbers.
create or replace view public.reach_daily as
  select day, sum(views)::int as views from public.page_views
  where day > (now() at time zone 'America/New_York')::date - 400 and path not like '/\_from/%' and path not like '/\_ad/%'
  group by day;
create or replace view public.reach_pages as
  select path, sum(views)::int as views from public.page_views
  where day > (now() at time zone 'America/New_York')::date - 30 and path not like '/\_from/%' and path not like '/\_ad/%'
  group by path;
create or replace view public.reach_week as
  select path, sum(views)::int as views from public.page_views
  where day > (now() at time zone 'America/New_York')::date - 7 and path not like '/\_from/%' and path not like '/\_ad/%'
  group by path;
create or replace view public.reach_today as
  select path, views from public.page_views
  where day = (now() at time zone 'America/New_York')::date and path not like '/\_from/%' and path not like '/\_ad/%';
create or replace view public.reach_summary as
  with recent as (select path, views from public.page_views
                  where day > (now() at time zone 'America/New_York')::date - 30 and path not like '/\_ad/%')
  select 'all'::text as k, coalesce(sum(views), 0)::int as views from recent where path not like '/\_from/%'
  union all select 'story', coalesce(sum(views), 0)::int from recent where path like '/s/%'
  union all select 'front', coalesce(sum(views), 0)::int from recent where path = '/'
  union all select substring(path from 8), sum(views)::int from recent where path like '/\_from/%' group by path;
