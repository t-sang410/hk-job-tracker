# Scrape CTgoodjobs

## Objective
Pull new and updated HK postings from CTgoodjobs (often Chinese-language) into SQLite.

## Required inputs
- `.tmp/jobs.db` exists
- `config/filter.yaml` — `flag_chinese_required` patterns up to date

## Tool
[tools/scrapers/ctgoodjobs.py](../tools/scrapers/ctgoodjobs.py) (added in step 7 of the build plan).

## Run
```bash
uv run python -m tools.runner --source ctgoodjobs --dry-run
uv run python -m tools.runner --source ctgoodjobs
uv run python -m tools.sync_to_sheets
```

## Expected output
- Postings with Chinese JD text stored as-is (no translation in v1)
- `requires_chinese=TRUE` on rows that explicitly mention Cantonese/Mandarin/中文 as a requirement

## Verification
- Confirm at least one `requires_chinese=TRUE` and at least one `requires_chinese=FALSE` row exist
- Spot-check that requires_chinese matches the JD requirement (not just JD language)

## Known gotchas
- _Document as encountered_
