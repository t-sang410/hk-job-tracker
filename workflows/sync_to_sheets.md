# Sync SQLite to Google Sheets

## Objective
Push scraped + enriched data from SQLite to the Google Sheet, preserving the user's manual `status` and `notes` cells across syncs.

## Required inputs
- `.tmp/jobs.db` populated by at least one scraper run
- `credentials.json` from a Google OAuth client in the project root (see "First-time setup" below)
- `.env` with `GOOGLE_SHEET_ID` (auto-filled on first run)

## Tool
[tools/sync_to_sheets.py](../tools/sync_to_sheets.py) (added in step 3 of the build plan), which delegates to [tools/sheets.py](../tools/sheets.py).

## Run
```bash
uv run python -m tools.sync_to_sheets
```

## Sync semantics
1. OAuth (browser flow on first run, cached token thereafter via `token.json`).
2. If `GOOGLE_SHEET_ID` is empty in `.env`: create a new sheet "HK Job Tracker" with two tabs (Jobs, Scraper Health), share it with your-google-account@example.com, write the ID back to `.env`.
3. Read all rows from the "Jobs" tab; key by hidden `upsert_key` column.
4. Copy `status` + `notes` cells back into SQLite `jobs.user_status` / `jobs.user_notes`.
5. Compute `lifecycle_status` per row: `active` if seen in latest scrape for that source, `stale` if last_seen_date > 7 days ago, `expired` if > 14 days ago.
6. Batch-write the merged row set back to "Jobs", preserving manual columns.
7. Update "Scraper Health" tab with the latest `scraper_runs` row per source.

## First-time setup
1. Create a Google Cloud project at https://console.cloud.google.com.
2. Enable the **Google Sheets API** and **Google Drive API**.
3. Configure an OAuth consent screen (External, Testing — add your-google-account@example.com as a test user).
4. Create OAuth client credentials (Desktop app), download `credentials.json`, place it in the project root.
5. Run the sync; a browser will open to grant access.

## Verification
- Sheet appears with both tabs and a default filter view (`is_relevant=TRUE`, sorted by `relevance_score DESC`)
- Manually edit `status` cell on a row → re-run sync → edit survives, SQLite `user_status` updated
- Delete a row's source from a scraper → re-run sync → row's `lifecycle_status` flips to `stale` after 7 days

## Known gotchas
- **`drive.file` scope vs `drive`**: we use `drive.file`, which only grants access to files this app creates. That means the sheet only appears in the user's Drive after the sync creates it; you can't pre-create one in the UI and have the app find it. To use a pre-existing sheet, paste its ID into `GOOGLE_SHEET_ID` in `.env` — the app opens it via the Sheets API (which has separate scoping).
- **Token expiry**: `token.json` refreshes automatically until the user revokes consent or the OAuth client config changes. If the sync starts erroring with `invalid_grant`, delete `token.json` and re-run to re-auth.
- **Rate limits**: Google Sheets allows ~60 read/write requests per minute per user. The sync uses two batched `update` calls (one per tab) and one `clear` per tab, so a single sync is well within limits even with thousands of rows.
- **`status` and `notes` are preserved by `upsert_key`**: do not delete the rightmost `upsert_key` column. If you ever want to add a new manual column, edit `JOBS_HEADERS` in `tools/sheets.py` and the persistence logic in `_read_manual_columns` / `_persist_manual_to_sqlite` together.
- **Sheet schema drift**: if `JOBS_HEADERS` is reordered between syncs, manual cells re-key correctly via `upsert_key` (column lookup by name, not index). Adding columns is safe; removing the manual columns would silently drop their data.
