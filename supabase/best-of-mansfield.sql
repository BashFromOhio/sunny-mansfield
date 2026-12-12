-- Best of Mansfield voting (growth plan automation 12). Paste into Supabase > SQL Editor and click Run. Safe to run again.
-- Then deploy supabase/functions/bestof (see GROWTH-AUTOMATIONS.md). The contest itself (name, dates, categories) is set in
-- config.json "best_of"; the site publishes it at /best-of.json and the function reads it from there.
--
-- Privacy: votes keep only a scrambled (hashed) email, never the address. Nobody can read these tables through the API
-- except the public leaderboard view, which shows nominee names and vote counts only.

-- Businesses, places and groups people nominate. A nomination shows once its nominator confirms their email (status 'live').
-- An editor can hide one by setting status to 'hidden' in Supabase > Table Editor.
create table if not exists public.bom_nominees (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now(),
  contest text not null check (char_length(contest) <= 40),
  category text not null check (char_length(category) <= 80),
  name text not null check (char_length(name) between 2 and 80),
  town text check (char_length(town) <= 60),
  link text check (char_length(link) <= 300),
  status text not null default 'pending' check (status in ('pending', 'live', 'hidden')),
  nominator_hash text not null
);
-- The same name can only be nominated once per category (case and spacing ignored).
create unique index if not exists bom_nominees_unique on public.bom_nominees (contest, category, lower(regexp_replace(name, '\s+', ' ', 'g')));
alter table public.bom_nominees enable row level security;  -- no policies: only the bestof function writes here
-- Names come from the public, so none goes into a Facebook post until an editor ticks "approved" in Table Editor.
alter table public.bom_nominees add column if not exists approved boolean not null default false;

-- One vote per email, per category, per day (Mansfield time).
create table if not exists public.bom_votes (
  contest text not null,
  category text not null,
  email_hash text not null,
  day date not null,
  nominee_id uuid not null references public.bom_nominees (id) on delete cascade,
  created_at timestamptz not null default now(),
  primary key (contest, category, email_hash, day)
);
create index if not exists bom_votes_nominee_idx on public.bom_votes (nominee_id);
alter table public.bom_votes enable row level security;  -- no policies: only the bestof function writes here

-- A nomination or vote waiting for its 6-digit email code (15 minutes). The email is kept only until it's confirmed,
-- and only if the person asked for the newsletter; otherwise just its hash.
create table if not exists public.bom_tickets (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  kind text not null check (kind in ('nominate', 'vote')),
  payload jsonb not null,
  email_hash text not null,
  code_hash text not null,
  ip_hash text not null,
  tries int not null default 0
);
create index if not exists bom_tickets_ip_idx on public.bom_tickets (ip_hash, created_at desc);
create index if not exists bom_tickets_email_idx on public.bom_tickets (email_hash, created_at desc);
alter table public.bom_tickets enable row level security;  -- no policies: closed to the public

-- What the Best of Mansfield page reads: live nominees with their vote counts.
create or replace view public.bom_leaderboard as
  select n.contest, n.category, n.id, n.name, n.town, n.link, count(v.nominee_id)::int as votes, n.approved
  from public.bom_nominees n left join public.bom_votes v on v.nominee_id = n.id
  where n.status = 'live'
  group by n.id;
grant select on public.bom_leaderboard to anon, authenticated;

-- Tidy up: unconfirmed nominations and codes go after a day.
create or replace function public.bom_tidy() returns void
language sql security definer set search_path = public as $$
  delete from bom_tickets where expires_at < now() - interval '1 day';
  delete from bom_nominees where status = 'pending' and created_at < now() - interval '1 day';
$$;
revoke all on function public.bom_tidy() from public, anon, authenticated;
do $$ begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    perform cron.schedule('sunny-bom-tidy', '20 8 * * *', 'select public.bom_tidy()');
  end if;
end $$;
