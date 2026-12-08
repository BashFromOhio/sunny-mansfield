# Jev: the site's judgment calls

[Jev](https://docs.typesafe.ai) is TypeSafe's model. It answers typed questions, like yes/no or pick-one, with
probabilities. It never writes anything. The old word lists and rules are still in place as the backup: if the key is
missing, or Jev is down or slow, everything works exactly as it did before Jev. A full day costs well under a cent
(about $0.04 per million words read).

## The key (one secret, two places)

1. **Supabase**: an Edge Function secret named `TYPESAFE_API_KEY`. This one is already set. It covers new-post alerts,
   private replies, Best of Mansfield, and the trial and probe functions.
2. **GitHub**: go to Settings > Secrets and variables > Actions, and add a repository secret named `TYPESAFE_API_KEY`
   with the same value. It covers the feed stories in every build and the poll write-ins.

## What Jev decides

| Where | What Jev answers | What happens | Backup without Jev |
|---|---|---|---|
| Feed stories (`build.py`, `jev.py`) | Good news? Bad news? Really Mansfield, Ohio? An obituary, politics or an ad? Which section? | One request per story, cached between runs in `.jev-cache.json`. Kept only if good ≥ 0.6, bad < 0.5, local ≥ 0.6 (for wide searches), and not an obituary, politics, or (≥ 0.8) an ad. Sections come from Jev when it's at least 45% sure. | The `NEGATIVE`/`POSITIVE`/place-name/section word lists |
| Wider town search (`config.json`, `"jev_only": true`) | The same questions | This feed only runs when Jev is on, because it pulls in stories from other Ontarios and Lexingtons that Jev has to sort out | Skipped |
| New neighbor posts (`supabase/functions/notify`) | Good news? Write-up grade (0 to 3) and what's missing (who, what, when/where, why)? Is the photo real? | Shown in the alert email. A verified sender's live post is taken back to the queue, with the reason in `review_note`, when it reads as bad news or its write-up grade is under 0.75. A weak write-up or a fake-looking photo adds Jev's points to the "add more" email draft. The photo check only flags and never takes a post down (Jev's image support is experimental). | The SQL checks `tone_problem` and `quality_problem` |
| Private replies (`supabase/functions/reply`) | Spam or scam? Nasty? | Stopped when Jev is at least 90% sure. The sender is told to email us if it's a mistake. | Sent as before |
| Best of Mansfield nominations (`supabase/functions/bestof`) | A joke, insult, spam or not real? | At least 85% sure means the nomination goes in as `hidden` rather than `live` (unhide it in the Table Editor) | Goes live as before |
| Poll write-ins (`tools/poll_weekly.py`) | Story lead, new idea, same as a listed choice, or junk? | Sorted into groups in the owner email. Junk is counted, never shown. | The plain list |

## Trying new questions

The `jev-probe` Supabase function runs any questions you give it on sample text or images and returns Jev's raw answers.
`jev-trial` re-runs the side-by-side comparison against the word lists and saves the results in the `jev_trial` table.
Both are protected by the `push_cron_key` Vault secret and called with `net.http_post` from the SQL Editor.
