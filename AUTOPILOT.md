# Social autopilot

The site makes ready-made posts, and its own GitHub workflows post them to the Facebook Page. No Zapier or other posting service is needed.

| Feed | What's in it | Use it for |
|---|---|---|
| `/social.xml` | One ready-made post a day (image, caption, hashtags, link). It switches over at 8 a.m. Eastern. | Your daily Facebook and Instagram post |
| `/feed.xml` | Every new story, each with a framed 1080×1350 image | Optional: posting every story as it arrives |

The daily post follows the weekly rhythm from the social media kit:

| Day | Post |
|---|---|
| Monday | Neighbor news |
| Tuesday | Shop Local Tuesday (newest business spotlight) |
| Wednesday | What's happening (next event flyer) |
| Thursday | Game day (athlete spotlight or sports story) |
| Friday | 5 good things roundup |
| Saturday | Neighbors helping neighbors (newest fundraiser) |
| Sunday | Story of the week |

If a day has nothing to post, for example no event flyers, it posts the best good news story instead.

## How posting works

Everything runs in this repository's GitHub Actions, with the Page access key stored as a repo secret:

| What | Runs | Code |
|---|---|---|
| Every posting feed (`social.xml`, `community.xml`, `quotes.xml`, `series.xml` as photo posts; `links.xml` and `videos.xml` as link posts) | After every scheduled build (every 15 minutes) | `fb_post.py`, step "Post to Facebook" in `update.yml` |
| Sunday thank-you to everyone who engaged that week | Sunday from 2 p.m. Eastern | `tools/fb_weekly_thanks.py`, `facebook-weekly-thanks.yml` |
| Posts-per-day count for the admin Reach tab (`social.json`) | Nightly, 11 p.m. to midnight Eastern | `tools/fb_count_posts.py`, step "Count Facebook posts (nightly)" in `update.yml` |
| Morning stats email to Bash (yesterday's visitors, Facebook followers and posts, newsletter subscribers, submissions) | Daily from 8 a.m. Eastern, once a day | `tools/daily_stats.py`, step "Morning stats email" in `update.yml` |

Both Facebook jobs also run a test on their own whenever their code changes on main (the thank-you test never posts), and every site build re-checks the Sunday thank-you in case GitHub skipped its schedule.

There's no monthly post limit, and GitHub Actions is free for this public repo.

Instagram isn't posted automatically yet (it needs its own access key). Instagram doesn't make links clickable in captions, so add the site link to your Instagram bio.

## Things that can't run on autopilot

Creating the accounts themselves, Google Business Profile and Nextdoor verification, replying to comments and messages, joining Facebook groups,
and Facebook's own tagged "weekly engagement list" shout-out (Facebook hides who commented or reacted from every outside tool) all need a person.

## What each feed posts

| Feed | Posts | Per month |
|---|---|---|
| `/social.xml` | The daily post (weekly rhythm above) | ~30 |
| `/community.xml` | Every story, athlete spotlight, event flyer, fundraiser and business spotlight sent in through the site, once it's approved | varies |
| `/quotes.xml` | Birthday shout-outs and the every-other-day birthday invite. (The quote of the day cards stopped Dec 30 2026: `QUOTE_POSTS_PAUSED` in `posts.py`; the site still shows the quote.) | ~75 + birthdays |
| `/series.xml` | Home of the day and the other daily slots (below). Dog of the day stopped Dec 30 2026. | ~30 to 60 |
| `/links.xml` | The 6 p.m. link post (Trending now or the day's top story) | ~30 |
| `/videos.xml` | Neighbors' video stories, as link posts so the reel or YouTube video plays | varies |

The quote feed also carries the birthday posts, so they post with no extra setup:

- **Each approved birthday shout-out** at 9 a.m. Eastern on the birthday: a framed "Happy Birthday!" image with the name, the optional message and who it's from.
- **An invite to send a shout-out** every other day at noon Eastern: how it works (name, birthday, optional message and from) and the link to `sunnymansfield.com/birthdays.html`. That's about 15 posts a month, plus one per birthday.


`/top.xml` (the best new story each day) is also there if you ever want it instead.

## Daily series feed (`/series.xml`)

Up to two posts a day for the Facebook Page, each with a framed image and a ready caption:

| Time (Eastern) | Post | Where it comes from |
|---|---|---|
| 10 a.m. | Dog of the day (off since Dec 30 2026, `SERIES_PAUSED` in `posts.py`; the site's Adopt-a-Paw page stays) | The Richland County Dog Shelter's adoptable dogs on Adopt-a-Pet (the list on the county's Adoptable Dogs page). A different dog every day until every dog has had a turn. |
| Noon | Home of the day | Homes people list on the site, price first. Starts once the first home is approved. |

The dog of the day posts with the dog's own photo from the shelter listing, credited to the shelter and linked to its adoption page. A new home posts the day after it's approved; when nothing is new, the homes go round recent listings, each at most once a week, and the slot skips the day if there are none.


## Posts powered by our page counter

The site's own page counter (the admin Reach tab) picks some posts. They ride on the feeds above:

| When | Post | Feed |
|---|---|---|
| Friday 8 a.m. | **Most read this week**: the stories Mansfield read most (replaces "5 good things" once at least 3 stories have views) | `/social.xml` |
| Monday 8 a.m. | **Neighbor shout-out**: the most-read story a neighbor posted this week, thanking them by name (otherwise regular neighbor news) | `/social.xml` |
| 6 p.m. | **Trending now**: the story with the most views today (at least 5), otherwise the day's top story | `/links.xml` |
| When it happens | **Thank-you milestone** at 1,000, 2,500, 5,000, 10,000 ... page views in 30 days, each posted only once | `/social.xml` |

## Settings (fb_post.py and the Sunday thank-you)

Repo Settings > Secrets and variables > Actions:

1. Secret `FB_PAGE_ID`: the Page's numeric ID (1388804837653898).
2. Secret `FB_PAGE_TOKEN`: a long-lived Page access token from your own Meta developer app, with `pages_manage_posts`
   and `pages_read_engagement`. Posting to a Page you admin doesn't need Meta's app review.
3. Variable `FB_POSTING` = `on` to really post. Anything else is a dry run: the Actions log lists what it would post.

Before posting, `fb_post.py` checks the Page's recent posts and skips anything already there, so it never double-posts.
If a post fails, the run fails and GitHub emails you.
