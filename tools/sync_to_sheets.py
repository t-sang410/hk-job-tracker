"""CLI wrapper around tools.sheets.sync.

Usage:
    python -m tools.sync_to_sheets

Reads from .tmp/jobs.db (created by `python -m tools.runner --source ...`),
authenticates via OAuth (browser flow on first run, cached after), and
rewrites the Jobs + Scraper Health tabs.

Manual `status` and `notes` cells in the sheet are preserved across syncs.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from tools import db
from tools.sheets import sync


def _configure_logging() -> None:
    log_dir = Path(__file__).resolve().parent.parent / ".tmp" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log_path = log_dir / f"sync-{ts}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stderr), logging.FileHandler(log_path)],
        force=True,
    )
    # Quiet down the very chatty Google libs.
    logging.getLogger("googleapiclient").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    _configure_logging()
    log = logging.getLogger("sync")
    conn = db.connect()
    try:
        stats = sync(conn)
    finally:
        conn.close()
    log.info(
        "Sync done: jobs=%d health=%d manual_read=%d manual_persisted=%d sheet=https://docs.google.com/spreadsheets/d/%s",
        stats["jobs_written"], stats["health_written"],
        stats["manual_read"], stats["manual_persisted"], stats["sheet_id"],
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
