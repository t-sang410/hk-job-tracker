# Tune filter and relevance scoring

## Objective
Adjust `config/filter.yaml` (is_relevant gate) or `config/relevance.yaml` (scoring weights) safely, without re-scraping.

## Required inputs
- `.tmp/jobs.db` populated with rows
- A specific gripe ("X kind of role keeps showing up", "Y is being filtered when it shouldn't be")

## Steps
1. Inspect example rows for the affected behavior:
   ```bash
   uv run python -c "import sqlite3; c=sqlite3.connect('.tmp/jobs.db'); c.row_factory=sqlite3.Row; \
     [print(dict(r)) for r in c.execute(\"SELECT title, company, filter_reason, relevance_score FROM jobs WHERE filter_reason IS NOT NULL LIMIT 20\")]"
   ```
2. Edit [config/filter.yaml](../config/filter.yaml) or [config/relevance.yaml](../config/relevance.yaml).
3. Re-run filter+score over existing rows (no scrape):
   ```bash
   uv run python -m tools.runner --rescore   # added with the runner in step 2
   ```
4. Spot-check 10 rows to confirm the change does what you expected — without breaking unrelated rows.
5. Sync to Sheet to see updated scores: `uv run python -m tools.sync_to_sheets`.

## Edge cases / gotchas
- Tightening `exclude_titles` can over-filter generic titles. Always check `filter_reason` distribution before/after.
- Score weights are unbounded — use small magnitudes (1–10) so any single rule can't dominate.
- LRU cache: tools/filter.py and tools/score.py memoize loaded rules. After editing yaml, restart the Python process (the runner does this naturally; an interactive session does not).
