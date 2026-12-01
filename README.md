# jobs-scraper

Nightly tracker for new job postings at companies you want to work for. Pulls
open roles straight from each company's ATS JSON API, diffs against the previous
run, and reports only the **newly-posted** roles.

No dependencies — pure Python 3 standard library, so it runs in CI or
cron with no virtualenv or `pip install`.

## How it works

```
config.json ──▶ adapters ──▶ fetch open roles
                                   │
                  data/state/*.json (last run's snapshot)
                                   │
                                 diff ──▶ new postings ──▶ digest + email
```

- **adapters** (`scraper/adapters.py`) — one per ATS, all returning the same
  normalized job shape (`id`, `title`, `location`, `url`, `updated_at`).
- **store** (`scraper/store.py`) — saves a snapshot per company and diffs the
  next fetch against it. First run for a company is a silent *seed* (no flood).
- **notify** (`scraper/notify.py`) — prints a summary, writes a dated Markdown
  digest to `data/digests/`, and optionally emails it.

## Supported providers

| provider    | API (no auth required)                                          |
|-------------|----------------------------------------------------------------|
| `greenhouse`| `boards-api.greenhouse.io/v1/boards/<slug>/jobs`               |
| `lever`     | `api.lever.co/v0/postings/<slug>?mode=json`                    |
| `eightfold` | `<base_url>/api/apply/v2/jobs?domain=<domain>` (paginated)     |
| `ashby`     | `api.ashbyhq.com/posting-api/job-board/<slug>`                  |

## Usage

```bash
python3 run.py            # fetch → diff → notify → save state
python3 run.py --seed     # capture current state silently (no reporting)
python3 run.py --config other.json --data-dir /tmp/jobs   # overrides
```

Exit code is non-zero if any company failed to fetch (handy for cron alerting).
A failed company never aborts the others — its error is recorded in the digest.

## Live dashboard server (optional)

The dashboard is a static page in `dashboard/` (`index.html`, `app.js`,
`styles.css`); each run writes the data next to it as `dashboard/data.js`. You
can open `dashboard/index.html` directly, and GitHub Pages serves the same
files. On a static copy the Refresh button only reloads the page. To make
Refresh actually re-fetch live, run the local server instead:

```bash
python3 serve.py            # http://127.0.0.1:8787
```

Open that URL (not the file). The Refresh button now POSTs to `/api/refresh`,
which re-runs the full fetch → diff → regenerate pipeline and reloads with fresh
data. Localhost only; stdlib-only, no dependencies.

The **Keywords** pills and the **Remote / Hybrid / Other** dropdown filter the
page in your browser only (saved in localStorage; `config.json` is never
changed). Keywords can only narrow the list: the scraper keeps just the roles
whose titles match `config.json`'s `filters.keywords`, so to track a new kind of
role, add its keyword there. **Reset** goes back to the config list.

## Adding a company

Find the company's ATS and add an entry to `config.json`:

```jsonc
{ "company": "Figma", "provider": "greenhouse", "slug": "figma" }
```

The `slug` is the path segment in the ATS URL. Greenhouse covers most tech
companies; check `boards-api.greenhouse.io/v1/boards/<slug>/jobs` in a browser.
For Eightfold, also provide `domain` and `base_url` (see Netflix in config.json).

## Remote US feed (Ashby, any company)

`dashboard/remote.html` (the **Remote US** link in the nav) lists remote,
US-based roles from *every* company hiring on Ashby, grouped by company, not
only the companies in `config.json`. You can narrow it by keyword, role
(engineering / design / other), seniority and posting date, and expand or
collapse all companies at once. These choices are saved in your browser only.
Role and seniority are guessed from the job title, since Ashby has no
structured level field.

Ashby's API is per company and has no cross-company search, so `remote.py`:

1. **Discovers boards.** It harvests `jobs.ashbyhq.com/<slug>` URLs from the 4
   most recent [Common Crawl](https://index.commoncrawl.org/) indexes, refreshed
   weekly and cached in `data/remote/discovered.json`. The cache is merged with the
   committed seed list `seeds/ashby_slugs.txt`, so a slow or down index never
   empties the feed. Boards that return 404 are skipped for a week.
2. **Scans every board** concurrently (`remote_feed.workers`, default 6) and
   keeps roles with `workplaceType: Remote` and a US location (primary or
   secondary). Ashby's `isRemote` flag is ignored because it's also set on hybrid roles.
   Titles are filtered by `filters.keywords`; set `remote_feed.keywords` to
   override it, or to `[]` to keep every remote US role.
3. **Diffs** against the last scan. A role is **NEW** the day it first appears on
   a board that was already scanned. The first run and newly discovered boards seed
   silently.

```bash
python3 remote.py                              # scan + regenerate remote-data.js
python3 remote.py --limit 50                   # quick test on 50 boards
python3 remote.py --discover --update-seeds    # refresh the committed seed list

python3 remote.py --status            # loaded / not found / failed per board (-v: list all)
python3 remote.py --retry-failed      # re-scan only boards that failed to load
python3 remote.py --recheck-missing   # re-check boards that returned 404
python3 remote.py --only acme,globex  # re-scan specific boards
```

Every board's latest outcome (loaded, not found, or failed with its error) is
recorded in `data/remote/boards.json`. The page's **Ashby boards** strip shows
the same counts, with details and **Retry failed** / **Recheck not found**
buttons when served by `serve.py`. Retries merge into the existing results.
A board that fails keeps its previous roles until it loads again, so a
temporary error never hides roles.

### Salary

Each role shows its pay range when the company publishes one (about two
thirds of roles). There are two sources:

- **Ashby's structured compensation** (`includeCompensation=true`): min/max,
  currency, interval, an equity flag and per-location ranges. Hover the chip
  to see each location range.
- **A range written in the job description**, which many companies add for
  US pay-transparency laws ("The base salary range for this role is $180,000 -
  $220,000"). Only two-number dollar ranges at plausible pay levels count, and
  ranges near words like "salary" or "base" are preferred. Stipends, funding
  amounts and non-USD ranges are ignored. These chips have a dashed outline,
  because they're read from text and worth checking on the posting.

The **Salary** filter keeps roles whose range reaches the chosen yearly USD
amount, so "$150K+" includes $120K–$160K. Hourly rates count as 2,080 hours a
year. Other currencies are shown but never converted, so they only match
"Salary listed". **Highest salary** sorts companies by their top listed
salary.

### Company size (optional)

The **company size** filter (Startup ≤200 employees, Mid-size 201–1,000,
Large 1,000+) uses sizes from People Data Labs' free company dataset. Ashby
doesn't publish company size, and Wikidata covers too few of these companies.
The dataset is CC BY 4.0, has about 37M companies and is updated quarterly.

Sizes are imported locally, and only Ashby companies' sizes are committed, so
CI needs no account, key or download:

1. Download the dataset as CSV from
   [peopledatalabs.com/company-dataset](https://www.peopledatalabs.com/company-dataset).
   It's about 2.4 GB. The file is gzip despite its `.csv.zip` name; leave it
   compressed.
2. Run `python3 remote.py --import-sizes ~/Downloads/free_company_dataset.csv.zip`.
   This takes about 2 minutes. It looks up every Ashby board's website, reads
   the file once and writes `seeds/company_sizes.json` (about 80 KB, ~91% of
   companies covered).
3. Commit `seeds/company_sizes.json`. Re-import when PDL publishes a new
   quarter, or when many newly discovered companies show "Size unknown".

Boards that list a careers subdomain (`careers.quora.com`) fall back to the
root domain. When a domain has several rows, the largest size wins.

**Correcting sizes.** The dataset lags for fast-growing startups. Put
corrections in `seeds/company_size_overrides.json`, which always wins:

```json
{ "perplexity.ai": "1001-5000" }
```

Values must be one of PDL's ranges: `1-10`, `11-50`, `51-200`, `201-500`,
`501-1000`, `1001-5000`, `5001-10000`, `10001+`.

**Fresher sizes via the PDL API (needs a PDL account).** If `PDL_API_KEY` is
set in `.env` or as a repo secret, `remote.py` also looks companies up through
PDL's Company Enrichment API. API results are preferred over the dataset.
They're cached in `data/remote/sizes.json` (180 days), paced to 10 per minute
and capped at `remote_feed.size_lookups_per_month` (default 90). Without a
key this step is skipped.

Company names and domains (used for logos) come from each board's hosted page
and are cached in `data/remote/orgs.json`. With `serve.py`, the page's Refresh
button re-scans all boards, which takes a few minutes.

## Nightly schedule (GitHub Actions)

`.github/workflows/deploy.yml` runs `run.py` daily at 11:07 UTC (7:07am EDT),
then `remote.py` (allowed to fail without blocking the deploy), then publishes
the dashboard to GitHub Pages. Tracker state in `data/` persists
between runs through the Actions cache. Trigger a run on demand from the
Actions tab or with `gh workflow run deploy.yml`.

## Email (optional)

Set these in the environment:

```bash
JOBS_SMTP_HOST=smtp.gmail.com
JOBS_SMTP_PORT=587
JOBS_SMTP_USER=you@gmail.com
JOBS_SMTP_PASS=<Gmail App Password, not your login password>
JOBS_SMTP_TO=you@gmail.com
```

Without these, the digest is still written to `data/digests/` and printed.

## Notes

- `data/` (snapshots, digests, logs) is gitignored — it's local run state.
- Be a polite API citizen: the runner sleeps 1s between companies. These are
  public endpoints with no documented rate limits, but don't hammer them.
