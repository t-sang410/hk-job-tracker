# Scrape generic ATS sources (Greenhouse / Lever / Workday)

## Objective
Pull HK postings from every tier-2 company in `config/companies.yaml` whose `ats_type` matches.

## Required inputs
- `config/companies.yaml` populated with at least one entry of the target ATS type
- `.tmp/jobs.db` exists

## Tools
- [tools/scrapers/greenhouse.py](../tools/scrapers/greenhouse.py) — public job board JSON API
- [tools/scrapers/lever.py](../tools/scrapers/lever.py) — `api.lever.co/v0/postings/{org}`
- [tools/scrapers/workday.py](../tools/scrapers/workday.py) — Workday tenant search-jobs endpoint

## Run
```bash
uv run python -m tools.runner --source greenhouse        # all greenhouse-hosted boards
uv run python -m tools.runner --source lever
uv run python -m tools.runner --source workday
uv run python -m tools.runner --source all               # everything
uv run python -m tools.sync_to_sheets
```

## Expected output
- One `scraper_runs` row per source per invocation
- HK-located postings only (each ATS has its own location-filter logic)

## Verification
- Per-company posting counts look plausible; suspiciously large counts mean location filter is broken
- Spot-check 3 companies across different ATS types

## Known gotchas
- Workday tenants vary; the generic scraper handles the most common API shape. Companies with custom integrations should be flagged `ats_type: custom` and given their own scraper.
- Greenhouse/Lever sometimes hide HK postings behind office IDs that aren't named "Hong Kong". Inspect raw responses before assuming a company has zero HK roles.
