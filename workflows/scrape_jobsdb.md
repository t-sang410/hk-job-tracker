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
uv run python -m tools.runner --source jobsdb             # commit to SQLite (teaser only)
uv run python -m tools.runner --enrich-jd                 # fetch full JDs via Playwright
                                                          #   for is_relevant=1 rows; populates
                                                          #   deadline / duration / start_date
uv run python -m tools.sync_to_sheets                     # push to Sheet
```

The enrichment pass is opt-in because it's slow (~10s/row, headless chromium
through Cloudflare). It only runs against rows with `jd_full_fetched=0`, so
re-running it after a fresh scrape only enriches the new rows.

Pass `--enrich-all-rows` to also enrich `is_relevant=0` rows (rare — usually
only useful when tuning filter rules).

## Expected output
- `scraper_runs` row with `status=success`, `jobs_found > 0`
- New rows visible after sync in the Sheet "Jobs" tab, sorted by `relevance_score` desc

## Verification
- Re-run immediately: `jobs_new=0`, `jobs_unchanged≈total` (proves upsert is idempotent)
- Spot-check 5 random rows against the live JobsDB page

## Known gotchas
- **Cloudflare on the public site, but not on the API.** `https://hk.jobsdb.com/jobs?...` and `/job/{id}` return Cloudflare challenge pages (HTTP 403). The internal SEEK-style API at `https://hk.jobsdb.com/api/jobsearch/v5/search` returns 200 with no challenge. v1 uses the API exclusively.
- **JD enrichment is a separate pass.** The first scrape (`--source jobsdb`) only stores the API teaser (~150 chars). To get full JDs and surface `deadline` / `duration` / `start_date` in the sheet, run `--enrich-jd` afterwards. Playwright (headless chromium) bypasses the CF challenge cleanly. Each row takes ~10 seconds; `is_relevant=1` only by default. Re-running is idempotent — `jd_full_fetched=1` rows are skipped.
- **Deadline often missing on JobsDB itself.** A spot check showed only ~1 in 5 internship JDs explicitly mention an application deadline. JobsDB has no structured `closingDate` field. Empty `deadline` cells are usually the fault of the posting, not the scraper. Duration shows up more often (titles like "1-year programme", "Summer 2026", or JD body phrases like "10-week internship").
- **Required query params**: `siteKey=HK-Main`, `sourcesystem=houston`. Without them the API still returns 200 but with a different shape.
- **PageSize is fixed at 20** in the API; pagination is 1-based via `page=N`. `totalCount` in the response is reliable; `totalPages` is `null`.
- **Cross-query dupes are common** — many roles match multiple queries. The scraper dedupes by `id` within a single run, and the runner upserts on the canonical key.
- **Same role at multiple IDs** (e.g. company posts identical title twice). Upsert dedupes via `(company, normalized_title, location)`. Expect a small `unchanged` count on first runs.
