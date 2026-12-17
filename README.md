# HK Job Tracker

Personal aggregator for HK-based summer 2026 internships and short-term roles. Scrapes JobsDB, enriches each posting via Playwright, ranks them through a **two-stage scorer** (keyword filter + LLM landability rerank), and syncs to a Google Sheet I review and annotate.

Built on the **WAT framework** (Workflows / Agents / Tools) — see [CLAUDE.md](CLAUDE.md).

---

## Status

- **Sources live**: JobsDB
- **Sources pending**: CTgoodjobs, Greenhouse-hosted (Jane Street, Optiver, …), Lever, Workday (HSBC, JPM, GS, …), per-company customs
- **Sheet**: see `GOOGLE_SHEET_ID` in `.env`

---

## Setup (one-time)

```bash
# 1. Python 3.12 + uv via Homebrew (this machine has ~/.local owned by root, so
#    we use Homebrew Python explicitly instead of letting uv manage one).
brew install python@3.12 uv

# 2. Venv + deps. PyPI's fastly CDN is throttled to ~20 KB/s from this network,
#    so use the Tsinghua mirror — ~40× faster.
uv venv --python /opt/homebrew/opt/python@3.12/bin/python3.12
.venv/bin/python -m pip install pip
.venv/bin/python -m pip install -r requirements.txt \
    -i https://pypi.tuna.tsinghua.edu.cn/simple --timeout 60

# 3. Playwright browser (only needed for the JD-enrichment pass).
.venv/bin/python -m playwright install chromium

# 4. Migrate the SQLite DB.
.venv/bin/python -m tools.db migrate
```

### Google OAuth (one-time, ~5 min)

1. https://console.cloud.google.com → create or pick a project
2. Enable **Google Sheets API** and **Google Drive API**
3. OAuth consent screen → **Testing** mode → add your own Google account as a test user
4. Credentials → Create OAuth client → **Desktop app** → download the JSON → save as `credentials.json` in the project root
5. First sync (browser opens for consent — click through the "unverified app" warning):

```bash
.venv/bin/python -m tools.sync_to_sheets
```

This creates the "HK Job Tracker" sheet, writes its ID to `.env`, and caches the token in `token.json`. Subsequent syncs are non-interactive.

### Anthropic key (one-time)

Stage 2 of the scorer calls Claude Haiku 4.5 for a landability assessment. Add to `.env`:

```
ANTHROPIC_API_KEY=sk-ant-...
```

Without it, Stage 1 (keyword scoring) still works fine; the LLM columns just stay blank. With only `OPENAI_API_KEY` set, the rerank falls back to `gpt-4o-mini`.

---

## Daily usage

```bash
# Pull fresh JobsDB postings (teaser only, ~30 sec/query × queries in
# config/search_queries.yaml).
.venv/bin/python -m tools.runner --source jobsdb

# Hydrate full JDs and extract deadline/duration/start_date for relevant rows
# (~10 sec/row, headless Chromium through Cloudflare).
.venv/bin/python -m tools.runner --enrich-jd

# Stage 2: rerank the top 200 by keyword score with Claude Haiku
# (~HK$5–7 per pass; cached by jd_hash so re-runs are free).
.venv/bin/python -m tools.runner --llm-rerank

# Push to the sheet (preserves manual `applied`/`not_applying`/`status`/`notes`).
.venv/bin/python -m tools.sync_to_sheets
```

### After tuning config

No re-scrape needed:

```bash
.venv/bin/python -m tools.runner --rescore           # re-apply filter+score+level
.venv/bin/python -m tools.runner --re-extract-jd     # re-run deadline/duration extractors
.venv/bin/python -m tools.runner --llm-rerank        # rerun stage 2 (cached unless jd_hash changed)
.venv/bin/python -m tools.sync_to_sheets
```

---

## Architecture

Three layers per [CLAUDE.md](CLAUDE.md):

- **Workflows** ([workflows/](workflows/)): markdown SOPs — read first, then execute.
- **Tools** ([tools/](tools/)): Python scripts that do the work. Deterministic.
- **Agent**: Claude (or me) — coordinates.

### Pipeline

```
JobsDB API ─► tools/scrapers/jobsdb.py ─► normalize ─► filter ─► level ─► score ─► SQLite
                                                                                       │
                                       Optional second pass (Playwright)              │
                                       tools/scrapers/jobsdb_jd.py ─► extractors ─────┤
                                                                                       │
                                       Stage 2 LLM rerank (top-N by keyword)          │
                                       tools/llm_rerank.py ─► Claude Haiku ───────────┤
                                                                                       │
                                                                                       ▼
                                                  tools/sync_to_sheets.py ─► Google Sheet
```

**SQLite** (`.tmp/jobs.db`) is the source of truth for scraped data. The **sheet** is a view + capture surface for the manual `applied` / `not_applying` / `status` / `notes` columns, which round-trip back into SQLite on every sync.

### Two-stage scoring

- **Stage 1** (keyword) runs on every scrape. `tools/filter.py` applies hard filters (excluded titles, YOE > 1 year, completed-degree requirements, non-internship roles, out-of-window start dates, excluded industries) — failing rows get `is_relevant=0` and skip Stage 2. Survivors get a numeric `relevance_score` from `tools/score.py` (additive keyword sum + duration penalty, then multiplied by soft penalties / boosts / tech-stack bonuses).
- **Stage 2** (LLM) runs on demand via `--llm-rerank`. The top-200 keyword-scoring rows go to Claude Haiku 4.5 with the candidate profile from `config/candidate.yaml` (copy [config/candidate.example.yaml](config/candidate.example.yaml)). The LLM returns a structured landability assessment (score, four `*_fit` enums, reasoning, deal-breakers list). Cached by `jd_hash`.
- The sheet's `relevance_score` cell is **`0.3 × keyword + 0.7 × llm`** when both are set, falling back to keyword alone for non-reranked rows. Re-tuning the blend is a one-line edit in [tools/sheets.py](tools/sheets.py) and a re-sync — no LLM re-run.

---

## Files

```
config/
  filter.yaml          # is_relevant rules + hard_filters (stage 1)
  relevance.yaml       # scoring weights + multipliers block
  search_queries.yaml  # JobsDB search queries
  companies.yaml       # tier-2 companies (skeleton; populated in step 5)
  candidate.example.yaml  # copy to candidate.yaml (git-ignored); injected into the LLM prompt
tools/
  db.py                # schema (v5), migrations, upsert
  normalize.py         # title/location norm, upsert_key, jd_hash, date+salary parsers
  filter.py            # is_relevant + filter_reason + requires_chinese; hard filters
  level.py             # intern / new-grad / 1-2yr / senior-skip / unknown
  score.py             # relevance_score + score_breakdown JSON; soft multipliers
  extractors.py        # deadline / duration / start_date regex; parse_duration_months
  llm_rerank.py        # stage 2 — Anthropic primary, OpenAI fallback, jd_hash cache
  runner.py            # CLI: --source, --dry-run, --rescore, --enrich-jd, --re-extract-jd, --llm-rerank
  sheets.py            # OAuth, sheet auto-create, two-way merge, blended-score render
  sync_to_sheets.py    # CLI wrapper around sheets.sync
  scrapers/
    base.py            # Scraper protocol
    jobsdb.py          # search API
    jobsdb_jd.py       # full-JD enrichment via Playwright
    fixtures/          # captured API/HTML samples for offline parser tests
workflows/             # markdown SOPs (incl. llm_rerank.md)
tests/                 # pytest, 186 tests
.tmp/                  # local-only: SQLite DB, logs (gitignored)
.env                   # API keys + GOOGLE_SHEET_ID + ANTHROPIC_API_KEY (gitignored)
credentials.json       # OAuth client (gitignored)
token.json             # OAuth token (gitignored)
```

---

## Sheet columns

Manual (round-tripped — your edits survive every sync):

- `applied` — boolean checkbox (column A)
- `not_applying` — boolean checkbox (column B; lets you actively dismiss roles without deleting them)
- `status` — free-text ("Applied", "Phone screen", "Rejected", "Offer", …)
- `notes` — free-text

Derived (overwritten on each sync):

`is_relevant`, `relevance_score` (blended 0.3 kw + 0.7 llm), `keyword_score`, `llm_score` (∈ [0, 1]), `llm_reasoning`, `deal_breakers`, `company`, `title`, `level`, `category`, `location`, `posting_date`, `deadline`, `duration`, `start_date`, `requires_chinese`, `salary`, `application_url`, `jd_preview` (300 chars), `source`, `lifecycle_status` (`active` / `stale` / `expired`), `last_seen_date`, `first_seen_date`, `filter_reason`, `upsert_key` (hidden helper)

Four managed filter views are rebuilt on every sync:

- **Active (relevant, not applied, not skipped)** — default review surface; same hidden criteria as below but sorted by **blended** `relevance_score` DESC. Use this when you want the keyword scorer's voice mixed in.
- **By LLM score** — same hidden criteria as Active but sorted by `llm_score` DESC. Use this when you want the LLM's landability judgement to dominate (un-reranked rows fall to the bottom).
- **Applied** — every row where you've ticked the `applied` checkbox
- **Not applying** — every row where you've ticked `not_applying`

A second tab — **Scraper Health** — shows the latest `scraper_runs` row per source (`jobs_found`, `jobs_new`, `errors`, `duration_s`, `status`).

---

## Tuning

| Want to … | Edit |
|---|---|
| change which titles count as relevant | `config/filter.yaml` (`include_titles` / `exclude_titles`) |
| add a new auto-reject rule (industry, completed degree, etc.) | `config/filter.yaml` (`hard_filters:`) |
| change keyword ranking weights | `config/relevance.yaml` |
| change soft-multiplier boosts / penalties | `config/relevance.yaml` (`multipliers:`) |
| update the candidate profile fed to the LLM | `config/candidate.yaml` |
| change the keyword-vs-LLM blend (0.3 / 0.7 default) | `KEYWORD_WEIGHT` / `LLM_WEIGHT` in `tools/sheets.py` |
| add/remove JobsDB queries | `config/search_queries.yaml` |
| reorder columns / add new ones | `JOBS_HEADERS` in `tools/sheets.py` |

`relevance.yaml` weight blocks:

- `title_includes` / `title_excludes`
- `jd_includes` / `jd_excludes` (covers YOE penalties, completed-degree penalties, current-student bonuses)
- `category_priority`, `level_weights`, `company_bonus`
- `duration_penalty` (threshold + per-month-over + cap — knocks roles longer than 4 months down the list)
- `multipliers.soft_penalties` (year-3 only, fluent Mandarin required, sub-6-week internships)
- `multipliers.boosts` (year 2, STEM Internship Scheme, AI/ML primary task)
- `multipliers.tech_stack_boost` (1.05× per distinct stack match, capped at 1.3×)

`filter.yaml` `hard_filters` keys: `requires_experience`, `requires_completed_degree`, `not_internship`, `out_of_window`, `excluded_industries`. See [workflows/llm_rerank.md](workflows/llm_rerank.md) for the LLM-side tuning loop.

After any keyword-side config edit:

```bash
.venv/bin/python -m tools.runner --rescore && .venv/bin/python -m tools.sync_to_sheets
```

After editing `candidate.yaml` (invalidates the LLM cache):

```bash
sqlite3 .tmp/jobs.db "UPDATE jobs SET llm_jd_hash=NULL"
.venv/bin/python -m tools.runner --llm-rerank && .venv/bin/python -m tools.sync_to_sheets
```

---

## Development

```bash
.venv/bin/python -m pytest tests/      # run unit tests
```

**Schema migration**: bump `SCHEMA_VERSION` in [tools/db.py](tools/db.py), add an entry to the `MIGRATIONS` dict (one `ALTER TABLE` per line), update the `SCHEMA` constant for the create path. Run `tools.db migrate` to apply.

**Adding a new scraper**: see [workflows/add_new_scraper.md](workflows/add_new_scraper.md).

---

## Known gotchas

- **PyPI is throttled to ~20 KB/s on this network** (fastly routing). Always pass `-i https://pypi.tuna.tsinghua.edu.cn/simple` to pip; uv has the same problem.
- **`~/.local` is owned by root** on this machine, so uv can't fetch its own Python interpreters there. Workaround: install Python via Homebrew and pass `--python` to `uv venv`. To unblock uv long-term: `sudo chown -R $(whoami):staff ~/.local`.
- **JobsDB Cloudflare**: the search API (`/api/jobsearch/v5/search`) is open, but `/job/{id}` detail pages are gated. JD enrichment uses Playwright headless Chromium, which sails through the interstitial after a ~5.5 sec wait.
- **JobsDB JDs almost never carry an application deadline.** Confirmed across 67 enriched rows. That's a JobsDB content limitation, not a scraping miss — tier-2 ATS scrapers (Greenhouse / Lever / Workday) typically do carry deadlines.
- **OAuth "unverified app" warning** is expected — the OAuth consent screen is in Testing mode. Click "Continue → Advanced → Go to <project> (unsafe)" to proceed.
- **DNS hiccups during enrichment**: a single network blip will fire a burst of `ERR_NAME_NOT_RESOLVED` errors. The retry is non-destructive — failed rows still have `jd_full_fetched=0`, so re-running `--enrich-jd` picks them up.
- **LLM parse errors are not retried**: a malformed JSON response writes `llm_score=0.0` with `llm_reasoning="llm_parse_error"` and the cache treats that row as scored. To retry, clear the row's `llm_jd_hash`: `sqlite3 .tmp/jobs.db "UPDATE jobs SET llm_jd_hash=NULL WHERE upsert_key='<hex>'"`.
- **JD truncation in the LLM prompt**: JDs are capped at 6,000 chars. Pre-extracted `deadline` / `duration` / `start_date` are passed as separate prompt fields so they survive truncation.

---

## Roadmap

- [x] Step 1 — WAT framework skeleton (db, normalize, filter, level, score, configs, workflows, tests)
- [x] Step 2 — JobsDB scraper + unified runner CLI
- [x] Step 3 — Google Sheets two-way sync (OAuth, auto-create, lifecycle status)
- [x] Step 4 — JD enrichment via Playwright (deadline / duration / start_date extractors)
- [x] Score: penalize completed-degree requirements; reward current-student signals
- [x] Score: penalize roles longer than 4 months
- [x] Sheet: `applied` + `not_applying` checkboxes with managed filter views
- [x] Hybrid scorer — Stage 1 hard filters + soft multipliers, Stage 2 Claude-Haiku landability rerank, blended score in sheet
- [ ] Step 5 — Greenhouse generic + populate `companies.yaml` (Jane Street / Optiver / IMC / Citadel / …)
- [ ] Step 6 — Lever generic
- [ ] Step 7 — Workday generic (HSBC / JPM / GS / …)
- [ ] Step 8 — CTgoodjobs scraper
- [ ] Step 9+ — custom scrapers per outlier company

The most-recent build plan lives at `~/.claude/plans/1-what-we-re-scraping-lively-ritchie.md`.
