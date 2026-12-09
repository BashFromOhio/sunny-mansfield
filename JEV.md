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

## Growth features (insights.py)

Every story also gets one more cached Jev request: a share score from 0 to 3, whether it features a local business, whether
it points to someone worth their own story, and a topic.

- **Admin page, Jev tab**: stories ranked by share score, sponsor leads (stories that feature a local business, with any
  business we already know named), and story leads. It's a list for editors only, and nothing is sent to anyone.
- **Facebook at peak hours**: neighbor stories scoring 1.7 or more post at the next peak hour in `facebook_peak_hours`
  (Eastern, in config.json). Everything else posts as before. The daily and top-story picks prefer higher scores when
  the other things are equal.
- **Topic pages**: `topics/<topic>.html` for each topic, plus `this-weekend.html` (event flyers from Friday to Sunday).
  A page goes in the sitemap once it has 3 stories.
- **Picked for you**: the front page shows a shelf from the topics a reader opens most. The counts live only in that
  reader's browser (localStorage `sm-topics`). Nothing is sent or stored on our side.
- Not built: a personal newsletter (beehiiv's free plan can't send different content to different readers), and
  scanning Facebook comments or group posts (Facebook doesn't let the Page's token read those).

## Jev + Meta One additions (Dec 9 2026)

| What | Where | Rule |
|---|---|---|
| AdSense quality pass | `insights.py` substance score, `build.indexable` | Neighbor pages scoring under 0.8 of 3 stay on the site but are noindex with no ads. Listed on the admin Jev tab. |
| Events from stories | `insights.story_events`, build main | Neighbor story with event chance 0.7+, a photo and a future date in the text (within 120 days) shows on Events, This Weekend and the front-page events shelf, linking back to the story. Not posted to Facebook again. |
| Share scores file | `site/share-scores.json` | `{page path: {share, title, community, date}}` for every scored story. |
| Link-reel pick | `tools/make_reel.py --daily` | Today's reel leads with the highest share score; the admin "Copy story link" uses that story, so Meta One's 8 reel links a month go to the strongest stories. |
| Invite engagers | `tools/daily_stats.py` | Morning email lists yesterday's Facebook posts of stories scoring 2.0+, with links, to use "invite people who reacted". |
| Jev vs reads | `tools/robot_report.py` | Sunday report compares 4 weeks of share scores with page reads (top quarter vs rest, rank match). |

Live probe Dec 9: a 5-word holiday post scored substance 0.01; a full toy-drive announcement 1.79 with event 0.97; a toy-drive thank-you (recap) event 0.02.
