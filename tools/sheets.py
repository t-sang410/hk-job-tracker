"""Google Sheets sync.

SQLite is the source of truth for scraped data. The sheet is the surface where
the user reviews jobs and writes manual `status` / `notes`. Sync is two-way for
those two columns and one-way (SQLite → sheet) for everything else.

First run:
  - prompts an OAuth browser flow (uses ./credentials.json, caches ./token.json)
  - creates a "HK Job Tracker" sheet with two tabs (Jobs, Scraper Health)
  - writes the new sheet's ID to .env as GOOGLE_SHEET_ID

Subsequent runs:
  - read existing manual cells back into SQLite (user_status, user_notes)
  - rewrite the Jobs tab from SQLite, preserving manual cells
  - refresh the Scraper Health tab from scraper_runs
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import gspread
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

logger = logging.getLogger(__name__)

# OAuth: spreadsheets for read/write, drive.file for create-and-share-only access
# (drive.file scopes us to files we ourselves create — narrower than full drive).
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CREDS_PATH = PROJECT_ROOT / "credentials.json"
TOKEN_PATH = PROJECT_ROOT / "token.json"
ENV_PATH = PROJECT_ROOT / ".env"

SHEET_TITLE = "HK Job Tracker"
JOBS_TAB = "Jobs"
HEALTH_TAB = "Scraper Health"

# Order matters — column index becomes part of the sheet contract.
JOBS_HEADERS = [
    "applied",           # manual checkbox — preserved across syncs
    "not_applying",      # manual checkbox — preserved across syncs
    "status",            # manual — preserved across syncs
    "notes",             # manual — preserved across syncs
    "is_relevant",
    "relevance_score",   # blended (0.3 × keyword + 0.7 × llm) when llm_score
                         # is set; otherwise = keyword score for visibility
    "keyword_score",     # raw stage-1 keyword score (always populated)
    "llm_score",         # stage-2 landability ∈ [0, 1] (blank until reranked)
    "llm_reasoning",     # 1-2 sentence rationale from the LLM
    "deal_breakers",     # comma-joined list of issues from the LLM
    "company",
    "title",
    "level",
    "category",
    "location",
    "posting_date",
    "deadline",
    "duration",
    "start_date",
    "requires_chinese",
    "salary",
    "application_url",
    "jd_preview",
    "source",
    "lifecycle_status",
    "last_seen_date",
    "first_seen_date",
    "filter_reason",
    "upsert_key",        # hidden helper — used to re-key sheet rows back to SQLite
]

# Blend coefficients for the displayed `relevance_score` column. Tuneable in
# one place — re-running sync re-blends without re-paying for LLM calls.
KEYWORD_WEIGHT = 0.3
LLM_WEIGHT = 0.7

HEALTH_HEADERS = [
    "source",
    "last_run_started",
    "last_run_ended",
    "duration_s",
    "jobs_found",
    "jobs_new",
    "jobs_updated",
    "jobs_unchanged",
    "errors",
    "last_error",
    "status",
]

JD_PREVIEW_LEN = 300

# Lifecycle thresholds. The plan calls these out as "stale > 7d, expired > 14d";
# we treat anything not in the latest run but seen in the last 14 days as stale,
# and anything beyond 14 days as expired. Tunable here.
STALE_DAYS = 14


# --------------------------------------------------------------------------- auth


def get_client() -> gspread.Client:
    """Authenticate via OAuth and return a ready gspread client.

    Re-uses ./token.json when present and valid; falls back to a browser flow
    using ./credentials.json otherwise. The browser flow is interactive and
    blocks on the local loopback redirect.
    """
    creds: Credentials | None = None
    if TOKEN_PATH.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
    if creds and creds.valid:
        return gspread.authorize(creds)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        if not CREDS_PATH.exists():
            raise FileNotFoundError(
                f"{CREDS_PATH} not found. Create an OAuth client (Desktop app) in "
                "Google Cloud, enable Sheets + Drive APIs, download credentials.json "
                "to the project root, then re-run. See workflows/sync_to_sheets.md."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(CREDS_PATH), SCOPES)
        creds = flow.run_local_server(port=0)
    TOKEN_PATH.write_text(creds.to_json())
    return gspread.authorize(creds)


# --------------------------------------------------------------------------- env


def read_sheet_id_from_env() -> str | None:
    if not ENV_PATH.exists():
        return None
    for line in ENV_PATH.read_text().splitlines():
        s = line.strip()
        if s.startswith("GOOGLE_SHEET_ID="):
            v = s.split("=", 1)[1].strip().strip('"').strip("'")
            return v or None
    return None


def write_sheet_id_to_env(sheet_id: str) -> None:
    """Set GOOGLE_SHEET_ID in .env, replacing any existing value."""
    if ENV_PATH.exists():
        lines = ENV_PATH.read_text().splitlines()
    else:
        lines = []
    new_lines: list[str] = []
    found = False
    for line in lines:
        if line.strip().startswith("GOOGLE_SHEET_ID="):
            new_lines.append(f"GOOGLE_SHEET_ID={sheet_id}")
            found = True
        else:
            new_lines.append(line)
    if not found:
        new_lines.append(f"GOOGLE_SHEET_ID={sheet_id}")
    ENV_PATH.write_text("\n".join(new_lines) + "\n")


# --------------------------------------------------------------------- sheet shape


def _ensure_spreadsheet(client: gspread.Client) -> gspread.Spreadsheet:
    sheet_id = read_sheet_id_from_env()
    if sheet_id:
        try:
            return client.open_by_key(sheet_id)
        except gspread.exceptions.APIError as e:
            logger.warning("Could not open sheet %s (%s); creating a new one", sheet_id, e)

    ss = client.create(SHEET_TITLE)
    write_sheet_id_to_env(ss.id)
    logger.info("Created new sheet %s (id=%s)", SHEET_TITLE, ss.id)
    return ss


def _ensure_tabs(ss: gspread.Spreadsheet) -> tuple[gspread.Worksheet, gspread.Worksheet]:
    titles = {ws.title: ws for ws in ss.worksheets()}
    if JOBS_TAB in titles:
        jobs_ws = titles[JOBS_TAB]
    else:
        jobs_ws = ss.add_worksheet(title=JOBS_TAB, rows=2, cols=len(JOBS_HEADERS))

    if HEALTH_TAB in titles:
        health_ws = titles[HEALTH_TAB]
    else:
        health_ws = ss.add_worksheet(title=HEALTH_TAB, rows=2, cols=len(HEALTH_HEADERS))

    # If a default "Sheet1" exists from creation, drop it.
    if "Sheet1" in titles and titles["Sheet1"].id != jobs_ws.id and titles["Sheet1"].id != health_ws.id:
        ss.del_worksheet(titles["Sheet1"])

    return jobs_ws, health_ws


# ----------------------------------------------------------------- sync logic


def _truncate_jd(jd: str | None) -> str:
    if not jd:
        return ""
    s = jd.strip()
    if len(s) <= JD_PREVIEW_LEN:
        return s
    return s[: JD_PREVIEW_LEN - 1].rstrip() + "…"


def _format_salary(row: sqlite3.Row) -> str:
    if row["raw_salary_text"]:
        return row["raw_salary_text"]
    if row["salary_min"] is not None and row["salary_max"] is not None:
        cur = row["salary_currency"] or ""
        if row["salary_min"] == row["salary_max"]:
            return f"{cur}{row['salary_min']:,}".strip()
        return f"{cur}{row['salary_min']:,}–{row['salary_max']:,}".strip()
    return ""


def _latest_run_per_source(conn: sqlite3.Connection) -> dict[str, datetime]:
    rows = conn.execute(
        """SELECT source, MAX(run_started_at) AS started
           FROM scraper_runs WHERE status IN ('success','partial')
           GROUP BY source"""
    ).fetchall()
    out: dict[str, datetime] = {}
    for r in rows:
        try:
            out[r["source"]] = datetime.fromisoformat(r["started"])
        except (TypeError, ValueError):
            continue
    return out


def _compute_lifecycle(
    last_seen_iso: str,
    source: str,
    latest_run: dict[str, datetime],
    *,
    now: datetime,
) -> str:
    try:
        last_seen = datetime.fromisoformat(last_seen_iso)
    except (TypeError, ValueError):
        return "unknown"
    latest = latest_run.get(source)
    if latest is not None and last_seen >= latest:
        return "active"
    age_days = (now - last_seen).days
    if age_days <= STALE_DAYS:
        return "stale"
    return "expired"


def _blended_score(keyword: float | None, llm: float | None) -> float | None:
    """Return the displayed relevance_score:
      - if both keyword and llm are present: 0.3 × keyword + 0.7 × llm
      - if only keyword: keyword (so non-reranked rows still rank)
      - if neither: None
    """
    if keyword is None:
        return None
    if llm is None:
        return float(keyword)
    return KEYWORD_WEIGHT * float(keyword) + LLM_WEIGHT * float(llm)


def _format_deal_breakers(blob: str | None) -> str:
    if not blob:
        return ""
    try:
        items = json.loads(blob)
    except (json.JSONDecodeError, ValueError):
        return ""
    return ", ".join(str(x) for x in items if x)


def _build_jobs_rows(conn: sqlite3.Connection, *, now: datetime | None = None) -> list[list[Any]]:
    """Render every SQLite row to a sheet row in JOBS_HEADERS order.

    Sorted by the blended relevance score DESC (NULL last), then
    last_seen_date DESC. The blended score is computed on the SQL side via
    COALESCE so it stays consistent with the cell value rendered below.
    """
    now = now or datetime.now(timezone.utc)
    latest_run = _latest_run_per_source(conn)
    rows = conn.execute(
        """SELECT *,
                  COALESCE(? * relevance_score + ? * llm_score, relevance_score) AS _blended
           FROM jobs
           ORDER BY (relevance_score IS NULL), _blended DESC, last_seen_date DESC""",
        (KEYWORD_WEIGHT, LLM_WEIGHT),
    ).fetchall()

    out: list[list[Any]] = []
    for r in rows:
        lifecycle = _compute_lifecycle(r["last_seen_date"], r["source"], latest_run, now=now)
        salary = _format_salary(r)
        keyword = r["relevance_score"]
        llm = r["llm_score"]
        blended = _blended_score(keyword, llm)
        out.append([
            "TRUE" if r["user_applied"] else "FALSE",
            "TRUE" if r["user_not_applying"] else "FALSE",
            r["user_status"] or "",
            r["user_notes"] or "",
            "TRUE" if r["is_relevant"] else "FALSE",
            round(blended, 3) if blended is not None else "",
            keyword if keyword is not None else "",
            llm if llm is not None else "",
            r["llm_reasoning"] or "",
            _format_deal_breakers(r["llm_deal_breakers"]),
            r["company"],
            r["title"],
            r["level"] or "",
            r["category"] or "",
            r["location"] or "",
            r["posting_date"] or "",
            r["deadline"] or "",
            r["duration"] or "",
            r["start_date"] or "",
            "TRUE" if r["requires_chinese"] else "FALSE",
            salary,
            r["application_url"] or "",
            _truncate_jd(r["jd_text"]),
            r["source"],
            lifecycle,
            r["last_seen_date"] or "",
            r["first_seen_date"] or "",
            r["filter_reason"] or "",
            r["upsert_key"],
        ])
    return out


def _build_health_rows(conn: sqlite3.Connection) -> list[list[Any]]:
    rows = conn.execute(
        """SELECT s.* FROM scraper_runs s
           JOIN (
             SELECT source, MAX(id) AS max_id FROM scraper_runs GROUP BY source
           ) latest ON latest.max_id = s.id
           ORDER BY s.source"""
    ).fetchall()
    out: list[list[Any]] = []
    for r in rows:
        out.append([
            r["source"],
            r["run_started_at"] or "",
            r["run_ended_at"] or "",
            r["duration_s"] if r["duration_s"] is not None else "",
            r["jobs_found"], r["jobs_new"], r["jobs_updated"], r["jobs_unchanged"],
            r["errors"], r["last_error"] or "", r["status"],
        ])
    return out


def _parse_bool(s: str) -> int:
    """Sheets returns 'TRUE'/'FALSE' for boolean cells (or empty string for unset).
    Treat anything else as falsy."""
    return 1 if s.strip().upper() == "TRUE" else 0


def _read_manual_columns(jobs_ws: gspread.Worksheet) -> dict[str, dict[str, str]]:
    """Pull manual cells (`applied`, `status`, `notes`) keyed by `upsert_key`.

    Returns an empty dict if the sheet is fresh (only header row, or empty).
    `applied` is normalized to int (0/1); `status`/`notes` stay as strings.
    """
    values = jobs_ws.get_all_values()
    if not values or len(values) < 2:
        return {}
    header = values[0]
    try:
        idx_status = header.index("status")
        idx_notes = header.index("notes")
        idx_key = header.index("upsert_key")
    except ValueError:
        logger.warning("Sheet header missing required columns; skipping manual-cell preservation")
        return {}
    # Newer additions — tolerate sheets that pre-date them.
    idx_applied = header.index("applied") if "applied" in header else None
    idx_not_applying = header.index("not_applying") if "not_applying" in header else None

    out: dict[str, dict[str, str]] = {}
    for row in values[1:]:
        if len(row) <= idx_key:
            continue
        key = row[idx_key].strip()
        if not key:
            continue
        applied_val = (
            _parse_bool(row[idx_applied]) if idx_applied is not None and len(row) > idx_applied else 0
        )
        not_applying_val = (
            _parse_bool(row[idx_not_applying]) if idx_not_applying is not None and len(row) > idx_not_applying else 0
        )
        out[key] = {
            "applied": applied_val,
            "not_applying": not_applying_val,
            "status": row[idx_status].strip() if len(row) > idx_status else "",
            "notes": row[idx_notes].strip() if len(row) > idx_notes else "",
        }
    return out


def _persist_manual_to_sqlite(conn: sqlite3.Connection, manual: dict[str, dict]) -> int:
    """Push applied + not_applying + status + notes from the sheet back into SQLite."""
    if not manual:
        return 0
    updates = [
        (
            int(v.get("applied", 0) or 0),
            int(v.get("not_applying", 0) or 0),
            v.get("status") or None,
            v.get("notes") or None,
            k,
        )
        for k, v in manual.items()
    ]
    cur = conn.executemany(
        """UPDATE jobs SET user_applied=?, user_not_applying=?,
                            user_status=?, user_notes=?
           WHERE upsert_key=?""",
        updates,
    )
    conn.commit()
    return cur.rowcount


# Sheets API requires column ranges as numeric indices. Compute once.
_CHECKBOX_COLUMNS = ("applied", "not_applying")


def _ensure_checkbox_validation(ss: gspread.Spreadsheet, jobs_ws: gspread.Worksheet) -> None:
    """Apply BOOLEAN data validation to the checkbox columns so they render as
    clickable checkboxes (and reject non-boolean input).

    Idempotent — re-applying on every sync is cheap insurance.
    """
    requests = []
    for col_name in _CHECKBOX_COLUMNS:
        idx = JOBS_HEADERS.index(col_name)
        requests.append({
            "setDataValidation": {
                "range": {
                    "sheetId": jobs_ws.id,
                    "startRowIndex": 1,
                    "endRowIndex": 10000,
                    "startColumnIndex": idx,
                    "endColumnIndex": idx + 1,
                },
                "rule": {
                    "condition": {"type": "BOOLEAN"},
                    "showCustomUi": True,
                    "strict": True,
                },
            }
        })
    ss.batch_update({"requests": requests})


# Filter views I create + manage. Any other filter views the user adds by hand
# in the UI are left alone.
_MANAGED_FILTER_VIEW_TITLES = (
    "Active (relevant, not applied, not skipped)",
    "By LLM score",
    "Applied",
    "Not applying",
)


def _ensure_filter_views(ss: gspread.Spreadsheet, jobs_ws: gspread.Worksheet) -> None:
    """Idempotently create three filter views on the Jobs tab.

    - "Active" — relevant=TRUE AND applied=FALSE AND not_applying=FALSE,
      sorted by relevance_score DESC. The default the user lands on when
      reviewing fresh listings.
    - "Applied" — applied=TRUE.
    - "Not applying" — not_applying=TRUE.

    On each sync we rebuild these (delete + recreate) so column-index changes
    in JOBS_HEADERS stay correctly reflected.
    """
    applied_idx = JOBS_HEADERS.index("applied")
    not_applying_idx = JOBS_HEADERS.index("not_applying")
    is_relevant_idx = JOBS_HEADERS.index("is_relevant")
    score_idx = JOBS_HEADERS.index("relevance_score")
    llm_score_idx = JOBS_HEADERS.index("llm_score")
    last_col = len(JOBS_HEADERS)
    sheet_id = jobs_ws.id

    # Look up existing managed filter views so we can replace them.
    meta = ss.fetch_sheet_metadata({"includeGridData": False})
    existing_ids: list[int] = []
    for s in meta.get("sheets", []):
        if s["properties"]["sheetId"] != sheet_id:
            continue
        for fv in s.get("filterViews") or []:
            if fv.get("title") in _MANAGED_FILTER_VIEW_TITLES:
                existing_ids.append(fv["filterViewId"])
        break

    common_range = {
        "sheetId": sheet_id,
        "startRowIndex": 0,
        "endRowIndex": 10000,
        "startColumnIndex": 0,
        "endColumnIndex": last_col,
    }
    sort_by_score = [{"dimensionIndex": score_idx, "sortOrder": "DESCENDING"}]
    sort_by_llm = [{"dimensionIndex": llm_score_idx, "sortOrder": "DESCENDING"}]

    requests: list[dict] = []
    for fv_id in existing_ids:
        requests.append({"deleteFilterView": {"filterId": fv_id}})

    requests.append({
        "addFilterView": {
            "filter": {
                "title": "Active (relevant, not applied, not skipped)",
                "range": common_range,
                "sortSpecs": sort_by_score,
                # hiddenValues hides cells whose displayed text matches.
                # Booleans render as "TRUE"/"FALSE" in checkbox cells.
                "criteria": {
                    str(applied_idx): {"hiddenValues": ["TRUE"]},
                    str(not_applying_idx): {"hiddenValues": ["TRUE"]},
                    str(is_relevant_idx): {"hiddenValues": ["FALSE"]},
                },
            }
        }
    })
    requests.append({
        "addFilterView": {
            "filter": {
                "title": "By LLM score",
                "range": common_range,
                # Sort by llm_score DESC. Rows with empty llm_score sort
                # last under Sheets' DESCENDING ordering, which is exactly
                # what we want — un-reranked rows fall below scored ones.
                "sortSpecs": sort_by_llm,
                "criteria": {
                    str(applied_idx): {"hiddenValues": ["TRUE"]},
                    str(not_applying_idx): {"hiddenValues": ["TRUE"]},
                    str(is_relevant_idx): {"hiddenValues": ["FALSE"]},
                },
            }
        }
    })
    requests.append({
        "addFilterView": {
            "filter": {
                "title": "Applied",
                "range": common_range,
                "sortSpecs": sort_by_score,
                "criteria": {str(applied_idx): {"hiddenValues": ["FALSE"]}},
            }
        }
    })
    requests.append({
        "addFilterView": {
            "filter": {
                "title": "Not applying",
                "range": common_range,
                "sortSpecs": sort_by_score,
                "criteria": {str(not_applying_idx): {"hiddenValues": ["FALSE"]}},
            }
        }
    })

    ss.batch_update({"requests": requests})


# --------------------------------------------------------------------- top-level


def sync(conn: sqlite3.Connection, *, now: datetime | None = None) -> dict[str, int]:
    """Full sync: read manual cells back, rewrite Jobs + Scraper Health.

    `conn` is an open SQLite connection (same one the runner uses).
    Returns a stats dict with row counts touched.
    """
    client = get_client()
    ss = _ensure_spreadsheet(client)
    jobs_ws, health_ws = _ensure_tabs(ss)

    manual = _read_manual_columns(jobs_ws)
    persisted = _persist_manual_to_sqlite(conn, manual)
    logger.info("Read %d manual cells from sheet; persisted %d to SQLite", len(manual), persisted)

    rows = _build_jobs_rows(conn, now=now)
    logger.info("Writing %d job rows to %s tab", len(rows), JOBS_TAB)
    jobs_ws.clear()
    if rows:
        jobs_ws.update(
            range_name="A1",
            values=[JOBS_HEADERS] + rows,
            value_input_option="USER_ENTERED",
        )
    else:
        jobs_ws.update(range_name="A1", values=[JOBS_HEADERS], value_input_option="USER_ENTERED")
    jobs_ws.freeze(rows=1)
    _ensure_checkbox_validation(ss, jobs_ws)
    _ensure_filter_views(ss, jobs_ws)

    health = _build_health_rows(conn)
    logger.info("Writing %d health rows to %s tab", len(health), HEALTH_TAB)
    health_ws.clear()
    if health:
        health_ws.update(
            range_name="A1",
            values=[HEALTH_HEADERS] + health,
            value_input_option="USER_ENTERED",
        )
    else:
        health_ws.update(range_name="A1", values=[HEALTH_HEADERS], value_input_option="USER_ENTERED")
    health_ws.freeze(rows=1)

    return {
        "manual_read": len(manual),
        "manual_persisted": persisted,
        "jobs_written": len(rows),
        "health_written": len(health),
        "sheet_id": ss.id,
    }
