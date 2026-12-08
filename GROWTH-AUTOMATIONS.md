# Growth plan automations

The 12 automations from the Sunny Mansfield Growth Plan 2027, all built as GitHub Actions in this repo or Supabase functions. None use Zapier.

**Nothing emails or posts outside until you switch it on.** Each one starts as a dry run that only prints what it would have done in the Actions log. You switch a group on with a repository variable (Settings > Secrets and variables > Actions > Variables):

| Variable | Set to `on` to really… |
|---|---|
| `EMAIL_SENDING` | send emails ("You're featured", scoreboard, follow invites, sponsor reports and reminders, the Roundup copy) |
| `FB_POSTING` | post to Facebook (already used by the auto-poster; also the Best of Mansfield posts) |
| `IG_POSTING` | post to Instagram |
| `BEEHIIV_DRAFTS` | create the weekly beehiiv draft (needs a paid beehiiv plan) |

If a run breaks, it fails and GitHub emails you (check Settings > Notifications > Actions is on). No story is ever posted or emailed without a photo.

## What runs when

| # | Automation | When | Code |
|---|---|---|---|
| 1 | Facebook auto-poster | Every build | `fb_post.py` (PR #96) |
| 2 | "You're featured" email to the person who sent a story, with share buttons | After every build, once the page is live | `tools/featured_notify.py` |
| 3 | Weekly scoreboard email against the plan's monthly targets | Sunday ~7 PM | `tools/scoreboard.py`, `growth-weekly.yml` |
| 4 | Sunny Roundup to beehiiv (a draft, or an email ready to paste) | Sunday ~6 PM, after the roundup saves | `tools/roundup_to_beehiiv.py`, `roundup.yml` |
| 5 | Sponsor results report (views and clicks of each ad) | 1st of the month | `tools/sponsors.py report`, `sponsors.yml` |
| 6 | Sponsor renewal reminders; ended ads tidied away | Daily ~9 AM | `tools/sponsors.py remind`, `sponsors.yml` |
| 7 | Partner feeds (schools, colleges, library, Destination Mansfield) | Every build | `config.json` "feeds" (`partner: true`) |
| 8 | Daily reel of the day's top neighbor stories | Every build | `tools/make_reel.py --daily` |
| 9 | Instagram poster (8 AM post and a daily reel) | After every build | `tools/ig_post.py` |
| 10 | Follow-invite list (top posts to invite reactors from) | Sunday ~7 PM | `tools/engager_list.py`, `growth-weekly.yml` |
| 11 | Search opportunities (searches at positions 8 to 20), as a GitHub issue | 2nd of the month | `tools/search_opportunities.py` |
| 12 | Best of Mansfield nominations, voting and Facebook leader posts | While `best_of.live` is true | `bestof.py`, `supabase/functions/bestof`, `tools/bestof_post.py` |
| 13 | Weekly community poll: new question every Monday on poll.html, the front page and Facebook; results saved, emailed to Bash and queued as a results story (needs a real photo to approve) | Daily ~8 AM and 10 AM; Facebook Mon to Wed from 9 AM | `polls.py`, `polls.json`, `tools/poll_weekly.py`, `weekly-poll.yml` |

Times are Eastern. Every workflow also has a "Run workflow" button on the Actions tab.

## One-time setup

**Secrets** (Settings > Secrets and variables > Actions > Secrets):

| Secret | Where to get it | Used by |
|---|---|---|
| `RESEND_API_KEY` | resend.com > API Keys (the same key the Supabase functions use) | all emails |
| `SUPABASE_SERVICE_KEY` | Supabase > Project Settings > API > `service_role` key | featured emails, sponsor reports, scoreboard submissions |
| `SPONSOR_CONTACTS` | JSON of sponsor name to email, like `{"Joe's Bakery": "joe@example.com"}`. Kept out of config.json because this repo is public | sponsor reminders and reports |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Google Cloud > IAM > Service accounts > create one > Keys > JSON. Then add its email as a Viewer in GA4 (Admin > Property access) and as a user in Search Console | scoreboard visitors, search opportunities |
| `IG_USER_ID` | Optional. Found from the Page automatically if the Instagram account is linked to it | Instagram |
| `FB_PAGE_ID`, `FB_PAGE_TOKEN`, `BEEHIIV_API_KEY` | already set up | |

For Instagram, the Page token also needs the `instagram_basic` and `instagram_content_publish` permissions, and the Instagram account must be a Business or Creator account linked to the Facebook Page.

**Variable** `OWNER_EMAIL`: where reports and alerts go. If it's missing they go to hello@sunnymansfield.com.

**Supabase** (SQL Editor > paste > Run):
- `supabase/automations.sql`: the `automation_log` table, so nobody gets the same email twice, and keeps ad view/click counts out of the site's reach numbers. Emails stay paused until it exists.
- `supabase/polls.sql`: voting for the weekly poll (no function to deploy). The poll page shows an error on Vote until it's run.
- `supabase/best-of-mansfield.sql`, then deploy `supabase/functions/bestof` (Edge Functions > Deploy new function, Verify JWT on). Only needed before the first Best of Mansfield contest.

## Turning things on

1. Add the secrets and run the SQL above.
2. Run each workflow once from the Actions tab and read the dry-run log.
3. Set `EMAIL_SENDING`, `IG_POSTING` and `BEEHIIV_DRAFTS` to `on` when you're happy with what they'd send.
4. For Best of Mansfield, set `"live": true` and the dates in config.json `best_of`.

## Notes

- Facebook doesn't let outside tools see who reacted, so the follow invites themselves still have to be tapped in the Facebook app. The Sunday email lists the posts to do it from.
- "You're featured" only emails people whose post was approved in the last 3 days, so switching it on doesn't email old submitters. Texting isn't included: the form doesn't ask for phone numbers, and texts need a paid SMS service.
- Sponsor ads now count their own views and clicks (`/_ad/<spot>/<name>/view` and `/click` in `page_views`). To include a sponsored Facebook post's reach in a report, add `"facebook_posts": ["<post id>"]` to that ad in config.json.
- The daily reel uses only photos neighbors sent in, the same as the weekly reel.

## Added Dec 8, 2026

| # | Automation | When | Code |
|---|---|---|---|
| 13 | New-post alert: an email for every post sent through the site, with the photo, word count and whether it's waiting for you | Every 5 minutes, only when something new came in | `supabase/functions/notify`, `supabase/alerts.sql` |
| 14 | "Needs a photo / fuller write-up" request: posts that miss the standard come with a one-tap draft to the sender. It opens in your own email app, and nothing is sent until you press Send | In the same alert | `supabase/functions/notify` |
| 15 | Positivity check: a verified sender's post that reads like a loss or bad news waits for an editor instead of going live, and the alert says why | When a post is sent | `tone_problem()` in `supabase/alerts.sql` |
| 16 | Welcome email to each new newsletter subscriber, with the newest neighbor stories | Hourly, only people from the last 2 days | `tools/welcome_email.py`, `update.yml` |
| 17 | Sunday automation report: what every workflow did, failures, switches still in test mode, missing secrets | Sunday ~7 PM (also on the run's summary page) | `tools/robot_report.py`, `growth-weekly.yml` |

Setup for 13 to 15: run `supabase/alerts.sql`, then deploy `supabase/functions/notify` with Verify JWT **off** (it uses the push alerts' `push_cron_key`). Alerts go to the `ALERT_EMAIL` function secret, or `REPORT_EMAIL`, or hello@sunnymansfield.com. They use the Resend key the Supabase functions already have, so they work right away.

16 and 17 follow `EMAIL_SENDING` like the other emails. If beehiiv's own welcome email is on, turn one of them off.
