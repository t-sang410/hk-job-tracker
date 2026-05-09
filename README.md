# HK Job Tracker

Personal aggregator for HK-based summer 2026 internships and short-term roles. Scrapes JobsDB, enriches each posting via Playwright, ranks by relevance, and syncs to a Google Sheet I review and annotate.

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
3. OAuth consent screen → **Testing** mode → add `your-google-account@example.com` as a test user
4. Credentials → Create OAuth client → **Desktop app** → download the JSON → save as `credentials.json` in the project root
5. First sync (browser opens for consent — click through the "unverified app" warning):

```bash
.venv/bin/python -m tools.sync_to_sheets
```

This creates the "HK Job Tracker" sheet, writes its ID to `.env`, and caches the token in `token.json`. Subsequent syncs are non-interactive.

---

## Daily usage

```bash
# Pull fresh JobsDB postings (teaser only, ~30 sec/query × queries in
# config/search_queries.yaml).
.venv/bin/python -m tools.runner --source jobsdb

# Hydrate full JDs and extract deadline/duration/start_date for relevant rows
# (~10 sec/row, headless Chromium through Cloudflare).
.venv/bin/python -m tools.runner --enrich-jd

# Push to the sheet (preserves manual `applied`/`status`/`notes` cells).
.venv/bin/python -m tools.sync_to_sheets
```

### After tuning config

No re-scrape needed:

```bash
.venv/bin/python -m tools.runner --rescore           # re-apply filter+score+level
.venv/bin/python -m tools.runner --re-extract-jd     # re-run deadline/duration extractors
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
                                                                                       ▼
                                                  tools/sync_to_sheets.py ─► Google Sheet
```

**SQLite** (`.tmp/jobs.db`) is the source of truth for scraped data. The **sheet** is a view + capture surface for the manual `applied` / `status` / `notes` columns, which round-trip back into SQLite on every sync.

---

## Files

```
config/
  filter.yaml          # is_relevant rules
  relevance.yaml       # scoring weights (incl. duration & education penalties)
  search_queries.yaml  # JobsDB search queries
  companies.yaml       # tier-2 companies (skeleton; populated in step 5)
tools/
  db.py                # schema, migrations, upsert
  normalize.py         # title/location norm, upsert_key, jd_hash, date+salary parsers
  filter.py            # is_relevant + filter_reason + requires_chinese
  level.py             # intern / new-grad / 1-2yr / senior-skip / unknown
  score.py             # relevance_score + score_breakdown JSON
  extractors.py        # deadline / duration / start_date regex; parse_duration_months
  runner.py            # CLI: --source, --dry-run, --rescore, --enrich-jd, --re-extract-jd
  sheets.py            # OAuth, sheet auto-create, two-way merge, BOOLEAN data validation
  sync_to_sheets.py    # CLI wrapper around sheets.sync
  scrapers/
    base.py            # Scraper protocol
    jobsdb.py          # search API
    jobsdb_jd.py       # full-JD enrichment via Playwright
    fixtures/          # captured API/HTML samples for offline parser tests
workflows/             # markdown SOPs (one per source + meta-SOPs)
tests/                 # pytest, ~134 tests
.tmp/                  # local-only: SQLite DB, logs (gitignored)
.env                   # API keys + GOOGLE_SHEET_ID (gitignored)
credentials.json       # OAuth client (gitignored)
token.json             # OAuth token (gitignored)
```

---

## Sheet columns

Manual (round-tripped — your edits survive every sync):

- `applied` — boolean checkbox (column A)
- `status` — free-text ("Applied", "Phone screen", "Rejected", "Offer", …)
- `notes` — free-text

Derived (overwritten on each sync):

`is_relevant`, `relevance_score`, `company`, `title`, `level`, `category`, `location`, `posting_date`, `deadline`, `duration`, `start_date`, `requires_chinese`, `salary`, `application_url`, `jd_preview` (300 chars), `source`, `lifecycle_status` (`active` / `stale` / `expired`), `last_seen_date`, `first_seen_date`, `filter_reason`, `upsert_key` (hidden helper)

A second tab — **Scraper Health** — shows the latest `scraper_runs` row per source (`jobs_found`, `jobs_new`, `errors`, `duration_s`, `status`).

---

## Tuning

| Want to … | Edit |
|---|---|
| change which titles count as relevant | `config/filter.yaml` (`include_titles` / `exclude_titles`) |
| change ranking weights | `config/relevance.yaml` |
| add/remove JobsDB queries | `config/search_queries.yaml` |
| reorder columns / add new ones | `JOBS_HEADERS` in `tools/sheets.py` |

`relevance.yaml` weight blocks:

- `title_includes` / `title_excludes`
- `jd_includes` / `jd_excludes` (covers YOE penalties, completed-degree penalties, current-student bonuses)
- `category_priority`, `level_weights`, `company_bonus`
- `duration_penalty` (threshold + per-month-over + cap — knocks roles longer than 4 months down the list)

After any config edit:

```bash
.venv/bin/python -m tools.runner --rescore && .venv/bin/python -m tools.sync_to_sheets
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

---

## Roadmap

- [x] Step 1 — WAT framework skeleton (db, normalize, filter, level, score, configs, workflows, tests)
- [x] Step 2 — JobsDB scraper + unified runner CLI
- [x] Step 3 — Google Sheets two-way sync (OAuth, auto-create, lifecycle status)
- [x] Step 4 — JD enrichment via Playwright (deadline / duration / start_date extractors)
- [x] Score: penalize completed-degree requirements; reward current-student signals
- [x] Score: penalize roles longer than 4 months
- [x] Sheet: `applied` checkbox column with BOOLEAN data validation
- [ ] Step 5 — Greenhouse generic + populate `companies.yaml` (Jane Street / Optiver / IMC / Citadel / …)
- [ ] Step 6 — Lever generic
- [ ] Step 7 — Workday generic (HSBC / JPM / GS / …)
- [ ] Step 8 — CTgoodjobs scraper
- [ ] Step 9+ — custom scrapers per outlier company

The most-recent build plan lives at `~/.claude/plans/1-what-we-re-scraping-lively-ritchie.md`.
