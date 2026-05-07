# Add a new scraper

Use this SOP when adding a new source (job board or company ATS).

## Objective
Add a scraper that produces canonical rows for a new source and runs from the unified CLI.

## Required inputs
- The source's URL pattern and any required parameters (search query, board token, etc.)
- A sample HTML or JSON response to commit as a fixture

## Steps
1. Read [tools/scrapers/base.py](../tools/scrapers/base.py) for the `Scraper` protocol and the canonical `RawRow` shape.
2. Add `tools/scrapers/<source>.py`:
   - Class implementing `Scraper.fetch_jobs() -> Iterator[RawRow]`
   - Be polite: rate-limit, set a sane User-Agent, retry on transient errors with backoff
   - Try `httpx` + BeautifulSoup first; only switch to Playwright if the page is JS-rendered or blocks bots
   - If Playwright is needed: `uv pip install -e ".[browser]" && uv run playwright install chromium`
   - For ATS-generic scrapers (Greenhouse/Lever/Workday), iterate `config/companies.yaml` entries with the matching `ats_type`
3. Save one HTML/JSON fixture under `tools/scrapers/fixtures/<source>_sample.html` (or `.json`) so unit tests can run offline.
4. Register the source in [tools/runner.py](../tools/runner.py) (`SCRAPER_REGISTRY` mapping).
5. Add unit tests under `tests/test_<source>.py` covering at least the parser against the fixture.
6. Verify end-to-end:
   - `uv run python -m tools.runner --source <source> --dry-run` — prints rows, writes nothing
   - `uv run python -m tools.runner --source <source>` — populates SQLite
   - Re-run the same command — `jobs_new=0`, `jobs_unchanged≈total` (upsert idempotence check)
   - Spot-check 5 random rows against the live page
7. Commit with message `feat(scraper): add <source> scraper`.

## Edge cases / gotchas
- Sites rate-limit — back off rather than retry-storm. Log the source's tolerance in this file as we learn it.
- Postings without dates → leave `posting_date_text=None`; `tools/normalize.py` will mark `posting_date_estimated`.
- Bilingual JDs (CTgoodjobs especially) → leave the original text; `tools/filter.py` sets `requires_chinese` based on JD content.
- If a site changes layout, the parser should fail loudly (raise) rather than silently produce wrong rows.
