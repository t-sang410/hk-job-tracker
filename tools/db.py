"""SQLite schema, migration, and upsert.

SQLite is the source of truth for all scraped data and user-edited columns
(`user_status`, `user_notes`) round-tripped from the Sheet.

CLI: `python -m tools.db migrate`  -> creates / migrates `.tmp/jobs.db`.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DB_PATH = Path(__file__).resolve().parent.parent / ".tmp" / "jobs.db"

SCHEMA_VERSION = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    -- Identity
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    title_normalized TEXT NOT NULL,
    location TEXT,
    upsert_key TEXT NOT NULL UNIQUE,

    -- Content
    application_url TEXT,
    jd_text TEXT,
    jd_hash TEXT,
    source TEXT NOT NULL,

    -- Dates (ISO-8601 strings; SQLite stores as TEXT)
    posting_date TEXT,
    posting_date_estimated INTEGER NOT NULL DEFAULT 0,
    scraped_date TEXT NOT NULL,
    first_seen_date TEXT NOT NULL,
    last_seen_date TEXT NOT NULL,
    jd_updated_at TEXT,

    -- Enrichment
    category TEXT,
    level TEXT,
    deadline TEXT,
    duration TEXT,
    start_date TEXT,
    jd_full_fetched INTEGER NOT NULL DEFAULT 0,
    raw_salary_text TEXT,
    salary_min INTEGER,
    salary_max INTEGER,
    salary_currency TEXT,
    requires_chinese INTEGER NOT NULL DEFAULT 0,

    -- Filtering / scoring
    is_relevant INTEGER NOT NULL DEFAULT 1,
    filter_reason TEXT,
    relevance_score REAL,
    score_breakdown TEXT,

    -- Round-tripped from Sheet
    user_status TEXT,
    user_notes TEXT,
    user_applied INTEGER NOT NULL DEFAULT 0,
    user_not_applying INTEGER NOT NULL DEFAULT 0,

    -- Stage 2 LLM rerank (null when never reranked or jd_hash differs)
    llm_score REAL,
    llm_reasoning TEXT,
    llm_deal_breakers TEXT,
    llm_year_fit TEXT,
    llm_tech_fit TEXT,
    llm_language_fit TEXT,
    llm_industry_fit TEXT,
    llm_jd_hash TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_source       ON jobs(source);
CREATE INDEX IF NOT EXISTS idx_jobs_company      ON jobs(company);
CREATE INDEX IF NOT EXISTS idx_jobs_last_seen    ON jobs(last_seen_date);
CREATE INDEX IF NOT EXISTS idx_jobs_is_relevant  ON jobs(is_relevant);

CREATE TABLE IF NOT EXISTS scraper_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    run_started_at TEXT NOT NULL,
    run_ended_at TEXT,
    duration_s REAL,
    jobs_found INTEGER NOT NULL DEFAULT 0,
    jobs_new INTEGER NOT NULL DEFAULT 0,
    jobs_updated INTEGER NOT NULL DEFAULT 0,
    jobs_unchanged INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    status TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_runs_source ON scraper_runs(source);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path: Path | str = DB_PATH) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _existing_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


# Each migration is a list of statements run in order. Keyed by the
# `from_version` it upgrades.
MIGRATIONS: dict[int, list[str]] = {
    1: [
        # v1 → v2: add JD-enrichment columns. Defaults so existing rows are
        # consistent: jd_full_fetched=0 means "still teaser-only, eligible for
        # the next enrich pass".
        "ALTER TABLE jobs ADD COLUMN duration TEXT",
        "ALTER TABLE jobs ADD COLUMN start_date TEXT",
        "ALTER TABLE jobs ADD COLUMN jd_full_fetched INTEGER NOT NULL DEFAULT 0",
    ],
    2: [
        # v2 → v3: round-trip the 'applied' checkbox from the sheet.
        "ALTER TABLE jobs ADD COLUMN user_applied INTEGER NOT NULL DEFAULT 0",
    ],
    3: [
        # v3 → v4: round-trip the 'not_applying' checkbox so the user can
        # actively dismiss roles without deleting rows.
        "ALTER TABLE jobs ADD COLUMN user_not_applying INTEGER NOT NULL DEFAULT 0",
    ],
    4: [
        # v4 → v5: Stage 2 LLM rerank. Caches the structured landability
        # assessment alongside the keyword score. `llm_jd_hash` is the cache
        # invalidation key — re-score when it != current jd_hash.
        "ALTER TABLE jobs ADD COLUMN llm_score REAL",
        "ALTER TABLE jobs ADD COLUMN llm_reasoning TEXT",
        "ALTER TABLE jobs ADD COLUMN llm_deal_breakers TEXT",
        "ALTER TABLE jobs ADD COLUMN llm_year_fit TEXT",
        "ALTER TABLE jobs ADD COLUMN llm_tech_fit TEXT",
        "ALTER TABLE jobs ADD COLUMN llm_language_fit TEXT",
        "ALTER TABLE jobs ADD COLUMN llm_industry_fit TEXT",
        "ALTER TABLE jobs ADD COLUMN llm_jd_hash TEXT",
    ],
}


def migrate(db_path: Path | str = DB_PATH) -> None:
    conn = connect(db_path)
    try:
        # First-time bootstrap: full schema. ALTER TABLE statements below are
        # no-ops on a fresh DB but matter for upgrades.
        conn.executescript(SCHEMA)
        cur = conn.execute("SELECT version FROM schema_version LIMIT 1")
        row = cur.fetchone()
        from_version = row["version"] if row else 0

        if from_version == 0:
            conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
        elif from_version < SCHEMA_VERSION:
            existing = _existing_columns(conn, "jobs")
            for v in range(from_version, SCHEMA_VERSION):
                steps = MIGRATIONS.get(v, [])
                for stmt in steps:
                    # ALTER TABLE ADD COLUMN is the only kind we support today.
                    # Skip if the column already exists (defensive).
                    if stmt.upper().startswith("ALTER TABLE JOBS ADD COLUMN"):
                        col = stmt.split("ADD COLUMN", 1)[1].strip().split()[0]
                        if col in existing:
                            continue
                    conn.execute(stmt)
                    if stmt.upper().startswith("ALTER TABLE JOBS ADD COLUMN"):
                        col = stmt.split("ADD COLUMN", 1)[1].strip().split()[0]
                        existing.add(col)
            conn.execute("UPDATE schema_version SET version=?", (SCHEMA_VERSION,))
        elif from_version > SCHEMA_VERSION:
            raise RuntimeError(
                f"DB at version {from_version} is newer than this code's "
                f"SCHEMA_VERSION={SCHEMA_VERSION}. Update the codebase before running."
            )
        conn.commit()
    finally:
        conn.close()


# Columns that an incoming scraped row may set on insert/update.
# Excludes `id`, `first_seen_date`, `last_seen_date`, `user_status`, `user_notes` —
# those are managed here, not by scrapers.
INCOMING_COLUMNS = (
    "company",
    "title",
    "title_normalized",
    "location",
    "upsert_key",
    "application_url",
    "jd_text",
    "jd_hash",
    "source",
    "posting_date",
    "posting_date_estimated",
    "scraped_date",
    "category",
    "level",
    "deadline",
    "duration",
    "start_date",
    "raw_salary_text",
    "salary_min",
    "salary_max",
    "salary_currency",
    "requires_chinese",
    "is_relevant",
    "filter_reason",
    "relevance_score",
    "score_breakdown",
)


def upsert_job(conn: sqlite3.Connection, row: dict[str, Any]) -> str:
    """Insert or update a job row.

    Returns one of: "new", "updated", "unchanged". "updated" means the existing row
    matched on upsert_key but jd_hash changed (or was previously null).
    """
    required = {"company", "title", "title_normalized", "upsert_key", "source", "scraped_date"}
    missing = required - row.keys()
    if missing:
        raise ValueError(f"upsert_job missing required fields: {sorted(missing)}")

    now = row["scraped_date"]
    existing = conn.execute(
        "SELECT id, jd_hash, first_seen_date FROM jobs WHERE upsert_key = ?",
        (row["upsert_key"],),
    ).fetchone()

    if existing is None:
        cols = list(INCOMING_COLUMNS) + ["first_seen_date", "last_seen_date", "jd_updated_at"]
        values = [row.get(c) for c in INCOMING_COLUMNS] + [now, now, now if row.get("jd_hash") else None]
        placeholders = ",".join("?" * len(cols))
        conn.execute(
            f"INSERT INTO jobs ({','.join(cols)}) VALUES ({placeholders})",
            values,
        )
        return "new"

    # Existing row: always bump last_seen_date and refresh enrichment fields.
    # Detect JD change by comparing jd_hash.
    jd_changed = (
        row.get("jd_hash") is not None and row.get("jd_hash") != existing["jd_hash"]
    )
    update_cols = list(INCOMING_COLUMNS) + ["last_seen_date"]
    update_values = [row.get(c) for c in INCOMING_COLUMNS] + [now]
    if jd_changed:
        update_cols.append("jd_updated_at")
        update_values.append(now)
    set_clause = ",".join(f"{c}=?" for c in update_cols)
    update_values.append(existing["id"])
    conn.execute(f"UPDATE jobs SET {set_clause} WHERE id=?", update_values)
    return "updated" if jd_changed else "unchanged"


def start_run(conn: sqlite3.Connection, source: str) -> int:
    cur = conn.execute(
        "INSERT INTO scraper_runs (source, run_started_at, status) VALUES (?, ?, 'running')",
        (source, now_iso()),
    )
    conn.commit()
    return cur.lastrowid


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    jobs_found: int,
    jobs_new: int,
    jobs_updated: int,
    jobs_unchanged: int,
    errors: int,
    last_error: str | None,
    status: str,
) -> None:
    ended = now_iso()
    started_row = conn.execute(
        "SELECT run_started_at FROM scraper_runs WHERE id=?", (run_id,)
    ).fetchone()
    duration = None
    if started_row:
        try:
            started = datetime.fromisoformat(started_row["run_started_at"])
            duration = (datetime.fromisoformat(ended) - started).total_seconds()
        except ValueError:
            duration = None
    conn.execute(
        """
        UPDATE scraper_runs
        SET run_ended_at=?, duration_s=?, jobs_found=?, jobs_new=?, jobs_updated=?,
            jobs_unchanged=?, errors=?, last_error=?, status=?
        WHERE id=?
        """,
        (ended, duration, jobs_found, jobs_new, jobs_updated, jobs_unchanged, errors, last_error, status, run_id),
    )
    conn.commit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DB administration")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="Create or migrate the SQLite schema.")
    args = parser.parse_args(argv)

    if args.cmd == "migrate":
        migrate()
        print(f"Migrated schema (version {SCHEMA_VERSION}) at {DB_PATH}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
