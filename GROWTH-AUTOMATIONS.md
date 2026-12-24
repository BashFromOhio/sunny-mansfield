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

## Facebook growth automations (added Dec 24, 2026)

49 jobs from the Meta One growth plan, all except #4 (Bash's pick). The plan doc explains each one. Code: `tools/growth50.py` (posting, alerts, measuring, safety), `tools/growth_site.py` (site pieces), hooks in `fb_post.py`, `posts.py`, `tools/daily_stats.py`, `tools/featured_notify.py`, and `supabase/functions/messenger` (#19, #20).

**All off until you list them.** Repository variable `GROWTH_JOBS`: `all`, or numbers like `1,3,9-12`. Anything not listed is a dry run that prints what it would do in the "Facebook growth automations" step of the Actions log. `GROWTH_STOP` = `on` stops them all at once. Posts also need `FB_POSTING` = `on`. Messenger has its own two function secrets (below).

| Needs | Jobs |
|---|---|
| Nothing new | 1-3, 7-15, 18 (uses reactions until insights work), 21, 23-32, 36-40, 43-47, 49, 50 |
| Comments permission (`pages_read_user_content`) | 5 (collecting nominations), 16, 17, 22 |
| Comment as the Page (`pages_manage_engagement`) | 6 |
| Insights (`read_insights`) | 33, 34, 42, 48 (35-37 and 18 use views once it works) |
| Messenger (`pages_messaging`) | 19, 20 |
| Meta's App Review ("Page Public Metadata Access") | 41 |

### Before switching them on

1. **New Page token.** The Meta app now has the extra permissions, but the current `FB_PAGE_TOKEN` was made before them. Make a new never-expiring Page token with pages_manage_posts, pages_read_engagement, pages_show_list, pages_read_user_content, pages_manage_engagement, read_insights and pages_messaging, and replace the `FB_PAGE_TOKEN` secret. (The kind-comment replies, `FB_COMMENT_REPLIES`, need the same token.)
2. **Messenger (#19, #20).** Run `supabase/messenger.sql`. Deploy `supabase/functions/messenger` with Verify JWT **off**. Function secrets: `FB_APP_SECRET` (Meta app > Settings > Basic), `MESSENGER_VERIFY_TOKEN` (any phrase you choose), `FB_PAGE_TOKEN` (the new token), then `MESSENGER_TIPS=on` and/or `MESSENGER_ANSWERS=on`. In the Meta app: Webhooks > Page > subscribe to `messages`, callback `https://kinmrxnnqdzagppmdkjr.supabase.co/functions/v1/messenger`, verify token = your phrase; then subscribe the Page. Business Suite's FAQ already answers submit / advertise / birthdays, so #20 only answers "merch" and "newsletter".
3. **config.json `growth`.** `meta_one_renews` is set to 24 (the plan went active Dec 24); check it against your iPhone's Subscriptions. Fill `collab_pages` (#31) with business names and their Facebook Page ids, and `watch_pages` (#41) if Meta approves the review.
4. **Read one dry run.** Run "Refresh good news" from the Actions tab and read the "Facebook growth automations" step.
5. **Switch on in steps.** Start with `GROWTH_JOBS` = `3,9,11,15,23,29,32,38,43-47,49` (light and safe), then add the rest.

### Things to know

- #5 nominations: Facebook doesn't let apps make poll posts, and asking people to vote with reactions counts as engagement bait. So the Wednesday post asks for names in the comments, and Sunday's email lists them with a poll ready to paste into `polls.json` "special" for next Monday, after you pick finalists and check they're OK being named.
- #2 and #8 move post times; #3 and #7 change posts (a follow line; the card plus the story's photos as an album). Story posts stay cards.
- #10 starts working once the Sunny Roundup archive has stories 3+ weeks old (mid-January).
- #12 saves today's Shop Local list the first time it runs live, so existing shops are never announced.
- Follow invites, Meta One reel links, posting in groups and going Live can't be automated. #18 and #29 tell you when and where to do them.
- `growth/questions.json` (#9), `growth/seasonal.json` (#14) and `growth/groups.json` (#29) are plain lists you can edit.
