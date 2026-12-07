"""Growth plan automation 11: the monthly search opportunity finder (.github/workflows/search-opportunities.yml).

Pulls the last 28 days from Google Search Console and finds searches where sunnymansfield.com already shows up on
page 1 bottom or page 2 (average position 8 to 20) with real impressions. A better or new page on those topics is the
cheapest Google traffic there is. It opens a GitHub issue in this repo listing them (no email, nothing public).

Settings: secret GOOGLE_SERVICE_ACCOUNT_JSON (add the service account's email as a user on the Search Console property);
GITHUB_TOKEN comes with the workflow. Without the Google secret it prints a note and stops.
Usage: python3 tools/search_opportunities.py [--print]
"""
import os
import sys
import urllib.parse
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto  # noqa: E402

SITE = os.environ.get("SEARCH_CONSOLE_SITE", "sc-domain:sunnymansfield.com")
MIN_IMPRESSIONS = 10
TOP = 30


def fetch_rows(token, start, end):
    url = f"https://www.googleapis.com/webmasters/v3/sites/{urllib.parse.quote(SITE, safe='')}/searchAnalytics/query"
    got = auto.http("POST", url, {"Authorization": f"Bearer {token}"},
                    {"startDate": str(start), "endDate": str(end), "dimensions": ["query", "page"], "rowLimit": 5000})
    return got.get("rows", [])


def opportunities(rows):
    """Best page per query, kept when it averages position 8-20 with enough impressions; most impressions first."""
    best = {}
    for r in rows:
        q, page = r["keys"]
        if 8 <= r["position"] <= 20 and r["impressions"] >= MIN_IMPRESSIONS:
            if q not in best or r["impressions"] > best[q]["impressions"]:
                best[q] = {"query": q, "page": page, "impressions": int(r["impressions"]), "clicks": int(r["clicks"]),
                           "position": round(r["position"], 1)}
    return sorted(best.values(), key=lambda o: -o["impressions"])[:TOP]


def issue_body(ops, start, end):
    lines = [f"Searches from {start} to {end} where Sunny Mansfield shows up at positions 8 to 20 (bottom of page 1 or page 2). "
             "A fuller page, a guide, or a new story on these topics can move them up to where people click.", "",
             "| Search | Impressions | Clicks | Avg. position | Our page now |", "|---|---:|---:|---:|---|"]
    for o in ops:
        lines.append(f"| {o['query'].replace('|', ' ')} | {o['impressions']:,} | {o['clicks']:,} | {o['position']} | {o['page']} |")
    lines += ["", "Ideas: write an evergreen guide for the top 3, add the search words to the page's title and first "
              "paragraph, and link to the page from newer stories.", "", "_Opened by tools/search_opportunities.py (growth plan automation 11)._"]
    return "\n".join(lines)


def open_issue(title, body):
    repo, token = os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_TOKEN", "")
    if not (repo and token):
        print("(not in GitHub Actions, so no issue opened)\n" + body)
        return
    got = auto.http("POST", f"https://api.github.com/repos/{repo}/issues",
                    {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                    {"title": title, "body": body})
    print(f"Opened issue #{got.get('number')}: {got.get('html_url')}")


def main(print_only=False):
    token = auto.google_token("https://www.googleapis.com/auth/webmasters.readonly")
    if not token:
        print("GOOGLE_SERVICE_ACCOUNT_JSON isn't set yet, so Search Console can't be read. Nothing to do.")
        return 0
    end = auto.eastern_now().date() - timedelta(days=3)   # Search Console data lags 2 to 3 days
    start = end - timedelta(days=27)
    ops = opportunities(fetch_rows(token, start, end))
    if not ops:
        print("No searches at positions 8-20 with enough impressions yet.")
        return 0
    body = issue_body(ops, start, end)
    if print_only:
        print(body)
    else:
        open_issue(f"Search opportunities, {end:%B %Y}: {len(ops)} topics close to page 1", body)
    return 0


if __name__ == "__main__":
    sys.exit(main("--print" in sys.argv))
