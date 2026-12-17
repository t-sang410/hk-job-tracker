# LLM rerank (Stage 2 of relevance scoring)

## Objective
Re-rank the top-N keyword-passing rows using an LLM call that scores each
posting for **landability** — the probability the candidate would receive an
offer if they applied. The displayed `relevance_score` in the sheet becomes a
blend (`0.3 × keyword + 0.7 × llm`). Stage 1 (keyword filter + score) is
unchanged and still runs on every scrape; Stage 2 is opt-in.

## Required inputs
- `.tmp/jobs.db` populated with relevant rows (`is_relevant=1`)
- `ANTHROPIC_API_KEY` in `.env` (preferred) — or `OPENAI_API_KEY` to fall back to gpt-4o-mini
- Up-to-date `config/candidate.yaml` (copied from [candidate.example.yaml](../config/candidate.example.yaml)) — the candidate profile injected into the LLM system prompt

## One-line run
```bash
.venv/bin/python -m tools.runner --llm-rerank
```

The default cap is the top 200 rows by keyword score. Override with
`--rerank-top-n N` for smoke tests or focused passes:

```bash
.venv/bin/python -m tools.runner --llm-rerank --rerank-top-n 5    # smoke test
```

## What happens
1. SQL: `SELECT * FROM jobs WHERE is_relevant=1 ORDER BY relevance_score DESC LIMIT N`.
2. For each row, check the cache: skip if `jd_hash == llm_jd_hash` and `llm_score IS NOT NULL`.
3. Build prompt (system = candidate profile + JSON schema; user = title / company / dates / JD truncated to ~6 KB).
4. Call Anthropic Claude Haiku 4.5. On no key, fall back to OpenAI `gpt-4o-mini`.
5. Parse the JSON. On malformed output, persist defaults with `reasoning="llm_parse_error"` (no crash).
6. Write 8 columns: `llm_score`, `llm_reasoning`, `llm_deal_breakers`, four `*_fit` enums, `llm_jd_hash`. Commit per row so an interrupted run keeps progress.
7. Log spend at end: `LLM rerank: called=X cached=Y errors=Z cost=$N.NN`.

## Cost
~HK$5–7 per full top-200 pass with Claude Haiku 4.5 at current pricing
(~$1/MTok input, $5/MTok output, ~3 KTok per JD). The cache means a re-run
right after costs ~$0.00 — unchanged JDs aren't re-scored.

## Tuning the multipliers (keyword side)
These run before the LLM and shape what makes the top-200 cut.
1. Edit [config/relevance.yaml](../config/relevance.yaml) under `multipliers:` (`soft_penalties`, `boosts`, `tech_stack_boost`).
2. `.venv/bin/python -m tools.runner --rescore` — recomputes keyword scores in place.
3. Optionally re-run `--llm-rerank` to refresh top-N for the new keyword ordering.

## Tuning the hard filters
1. Edit [config/filter.yaml](../config/filter.yaml) under `hard_filters:` (`requires_experience`, `requires_completed_degree`, `not_internship`, `out_of_window`, `excluded_industries`).
2. `.venv/bin/python -m tools.runner --rescore` — re-applies filters; rows that newly fail get `is_relevant=0` and skip Stage 2.

## Tuning the candidate profile
1. Edit `config/candidate.yaml` (copied from [candidate.example.yaml](../config/candidate.example.yaml)). The `landability_bias` field is the most leveraged knob for steering the LLM's prior.
2. Clear the cache (next section) and rerun `--llm-rerank`.

## Clearing the LLM cache
When you change the candidate profile or the system prompt, existing LLM
results are stale. Invalidate them:

```bash
sqlite3 .tmp/jobs.db "UPDATE jobs SET llm_jd_hash=NULL"
.venv/bin/python -m tools.runner --llm-rerank
```

To clear just one row:
```bash
sqlite3 .tmp/jobs.db "UPDATE jobs SET llm_jd_hash=NULL WHERE upsert_key='<hex>'"
```

## After rerank — sync to sheet
```bash
.venv/bin/python -m tools.sync_to_sheets
```

The `relevance_score` cell is the blend; `keyword_score`, `llm_score`,
`llm_reasoning`, `deal_breakers` show next to it. Re-blending the displayed
score (e.g. trying 0.5/0.5 instead of 0.3/0.7) only requires editing
`KEYWORD_WEIGHT` / `LLM_WEIGHT` in [tools/sheets.py](../tools/sheets.py)
and re-syncing — no LLM re-run needed.

## Edge cases / gotchas
- **Missing API key**: each row logs `WARNING llm_rerank: LLM call failed for <key>: No LLM credentials...` and the run completes with `errors=N called=0`. Add `ANTHROPIC_API_KEY=sk-ant-...` to `.env` and re-run.
- **Parse errors are not call errors**: a malformed JSON response writes `llm_score=0.0` with `llm_reasoning="llm_parse_error"`. Re-running won't retry — the cache treats it as scored. Clear that row's `llm_jd_hash` to retry.
- **JD truncation**: JD is capped at 6,000 chars before send. Pre-extracted `deadline` / `duration` / `start_date` are listed as separate prompt fields so they survive truncation.
- **Cache invalidation key is `jd_hash`**: if a JD changes (re-enrichment fetches different content), the row will be re-LLM'd on the next `--llm-rerank` run automatically.
- **Schema migration**: this feature requires schema v5 (8 new `llm_*` columns). Run `.venv/bin/python -m tools.db migrate` if you see "no such column: llm_score".
