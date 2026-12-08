-- Weekly community poll (poll.html). Paste into Supabase > SQL Editor and click Run. Safe to run again.
-- No Edge Function needed: the page calls the poll_vote() function below with the public key.
-- The questions live in polls.json in the repository; a poll's id is the Monday its week starts (YYYY-MM-DD).
--
-- Privacy: a vote keeps only a scrambled (hashed) device id and network address, never who voted. What people type in
-- the "Something else" or "Tell us more" boxes (note) is only readable by editors (Table Editor or the service key),
-- never through the public API. The public can only read poll_results: totals per answer.

create table if not exists public.poll_votes (
  poll_id text not null check (poll_id ~ '^\d{4}-\d{2}-\d{2}$'),
  device_hash text not null,
  ip_hash text not null,
  choice text not null check (char_length(choice) between 1 and 80),
  note text check (char_length(note) <= 500),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (poll_id, device_hash)
);
create index if not exists poll_votes_ip_idx on public.poll_votes (poll_id, ip_hash);
alter table public.poll_votes enable row level security;  -- no policies: only poll_vote() writes here, editors read it

-- Totals per answer, for the page, the Facebook post and the results story. No notes, no hashes.
create or replace view public.poll_results as
  select poll_id, choice, count(*)::int as votes
  from public.poll_votes
  group by poll_id, choice;
grant select on public.poll_results to anon, authenticated;

-- Cast (or change) a vote. One vote per device per poll, and at most 25 per network address per poll (a family or an
-- office can all vote, a script can't stuff the box). Only this week's poll (and the day after it closes, for late
-- clocks) takes votes. Returns 'counted' or 'changed'.
create or replace function public.poll_vote(p_poll text, p_choice text, p_device text, p_note text default null)
returns text
language plpgsql security definer set search_path = public as $$
declare
  today date := (now() at time zone 'America/New_York')::date;
  monday date;
  headers json := coalesce(nullif(current_setting('request.headers', true), ''), '{}')::json;
  ip text := split_part(coalesce(headers ->> 'cf-connecting-ip', headers ->> 'x-forwarded-for', headers ->> 'x-real-ip', ''), ',', 1);
  dev text := encode(sha256(convert_to('sunny-poll:' || coalesce(p_device, ''), 'UTF8')), 'hex');
  iph text := encode(sha256(convert_to('sunny-poll-ip:' || btrim(ip), 'UTF8')), 'hex');
  existed boolean;
begin
  if p_poll !~ '^\d{4}-\d{2}-\d{2}$' then raise exception 'Unknown poll.'; end if;
  monday := p_poll::date;
  if extract(isodow from monday) <> 1 or today < monday or today > monday + 7 then
    raise exception 'This poll is closed. Try this week''s question!';
  end if;
  if char_length(coalesce(p_device, '')) < 16 or char_length(p_device) > 80 then raise exception 'Please reload the page and try again.'; end if;
  p_choice := btrim(coalesce(p_choice, ''));
  if char_length(p_choice) < 1 or char_length(p_choice) > 80 then raise exception 'Pick an answer first.'; end if;
  p_note := nullif(left(btrim(coalesce(p_note, '')), 500), '');
  select true into existed from poll_votes where poll_id = p_poll and device_hash = dev;
  if existed then
    update poll_votes set choice = p_choice, note = coalesce(p_note, note), updated_at = now()
      where poll_id = p_poll and device_hash = dev;
    return 'changed';
  end if;
  if (select count(*) from poll_votes where poll_id = p_poll and ip_hash = iph) >= 25 then
    raise exception 'Lots of votes from this network already. Thanks for joining in!';
  end if;
  insert into poll_votes (poll_id, device_hash, ip_hash, choice, note) values (p_poll, dev, iph, p_choice, p_note);
  return 'counted';
end $$;
revoke all on function public.poll_vote(text, text, text, text) from public;
grant execute on function public.poll_vote(text, text, text, text) to anon, authenticated;
