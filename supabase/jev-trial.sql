-- Jev trial (see supabase/functions/jev-trial). Only the service role can read or write these.
create table if not exists public.jev_trial (
  id bigint generated always as identity primary key,
  run_id uuid not null,
  created_at timestamptz not null default now(),
  source text not null,          -- 'answer key', 'post: approved', 'post: rejected', 'feed: <name>'
  item_key text,
  section text,
  title text,
  summary text,
  expected_ok boolean,           -- answer key only: the right call
  keyword_ok boolean not null,   -- what today's word lists say
  keyword_reason text,
  jev_good real,                 -- Jev: chance it's good news (0-1)
  jev_bad real,                  -- Jev: chance its main point is bad news (0-1)
  jev_tone text,
  jev_tone_conf real,
  jev_model text,
  jev_tokens int,
  jev_ms int,
  jev_error text
);
alter table public.jev_trial enable row level security;
revoke all on public.jev_trial from anon, authenticated;

-- Neighbor posts with today's positivity check, for the trial function.
create or replace function public.jev_trial_posts()
returns table (id uuid, status text, section text, title text, summary text, tone_problem text)
language sql stable security definer set search_path = public as $$
  select s.id, s.status, s.section, s.title, s.summary, public.tone_problem(s.section, s.title, s.summary)
  from submissions s where s.status in ('approved', 'rejected') order by s.created_at desc;
$$;
revoke all on function public.jev_trial_posts() from public, anon, authenticated;
grant execute on function public.jev_trial_posts() to service_role;
