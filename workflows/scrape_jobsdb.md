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
- _Document failures here as we hit them_ (rate limits, layout changes, captcha, etc.)
