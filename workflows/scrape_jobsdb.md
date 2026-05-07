# Scrape JobsDB

## Objective
Pull new and updated HK postings from JobsDB into the SQLite store.

## Required inputs
- `config/search_queries.yaml` — list of free-text queries to feed JobsDB search
- `.tmp/jobs.db` exists (run `uv run python -m tools.db migrate` if not)

## Tool
[tools/scrapers/jobsdb.py](../tools/scrapers/jobsdb.py) (added in step 2 of the build plan).

## Run
```bash
uv run python -m tools.runner --source jobsdb --dry-run   # preview
uv run python -m tools.runner --source jobsdb             # commit to SQLite
uv run python -m tools.sync_to_sheets                     # push to Sheet
```

## Expected output
- `scraper_runs` row with `status=success`, `jobs_found > 0`
- New rows visible after sync in the Sheet "Jobs" tab, sorted by `relevance_score` desc

## Verification
- Re-run immediately: `jobs_new=0`, `jobs_unchanged≈total` (proves upsert is idempotent)
- Spot-check 5 random rows against the live JobsDB page

## Known gotchas
- **Cloudflare on the public site, but not on the API.** `https://hk.jobsdb.com/jobs?...` and `/job/{id}` return Cloudflare challenge pages (HTTP 403). The internal SEEK-style API at `https://hk.jobsdb.com/api/jobsearch/v5/search` returns 200 with no challenge. v1 uses the API exclusively.
- **JD text is teaser-only** (~150 chars). Full JD lives behind the Cloudflare-gated detail page. Filtering / scoring runs against title + teaser today; if precision suffers, add a Playwright-backed JD enricher as a follow-up step (`uv pip install -e ".[browser]"` then a second pass that hits each detail URL).
- **Required query params**: `siteKey=HK-Main`, `sourcesystem=houston`. Without them the API still returns 200 but with a different shape.
- **PageSize is fixed at 20** in the API; pagination is 1-based via `page=N`. `totalCount` in the response is reliable; `totalPages` is `null`.
- **Cross-query dupes are common** — many roles match multiple queries. The scraper dedupes by `id` within a single run, and the runner upserts on the canonical key.
- **Same role at multiple IDs** (e.g. company posts identical title twice). Upsert dedupes via `(company, normalized_title, location)`. Expect a small `unchanged` count on first runs.
