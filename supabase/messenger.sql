-- Messenger story tips (Facebook growth automation #19, supabase/functions/messenger).
-- People often send a photo and the words in separate messages, so each sender's recent messages are gathered here
-- until there's a photo and a real write-up; then it becomes a normal pending submission for an editor to review.
-- Only the messenger function (service role) reads or writes it. Run once in the SQL Editor.
create table if not exists public.messenger_tips (
  psid text primary key,              -- the sender's Page-scoped id (not their Facebook profile id)
  text text not null default '',
  photos text[] not null default '{}',
  updated_at timestamptz not null default now(),
  submitted_at timestamptz,
  answered jsonb not null default '{}'::jsonb   -- quick answers already sent (#20), so nobody gets the same one twice a day
);
alter table public.messenger_tips enable row level security;  -- no policies: only the service role can touch it
