"""Unified scraper runner.

CLI:
  python -m tools.runner --source jobsdb              # live: scrape + upsert
  python -m tools.runner --source jobsdb --dry-run    # parse rows but don't write SQLite
  python -m tools.runner --source jobsdb --limit 50   # cap per-source rows (smoke testing)
  python -m tools.runner --rescore                    # re-run filter+score+level on existing
                                                      #   rows without scraping anything

`--source all` runs every registered scraper sequentially. Adding a new source =
edit SCRAPER_REGISTRY at the bottom of this file.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from tools import db, filter as job_filter, level, normalize, score
from tools.scrapers.base import Scraper
from tools.scrapers.jobsdb import JobsDBScraper

LOG_DIR = Path(__file__).resolve().parent.parent / ".tmp" / "logs"


def _configure_logging(source: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log_path = LOG_DIR / f"{source}-{ts}.log"
    fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        handlers=[logging.StreamHandler(sys.stderr), logging.FileHandler(log_path)],
        force=True,
    )
    logging.info("Logging to %s", log_path)


def _enrich_row(raw: normalize.RawRow) -> dict:
    """normalize → filter → level → score, in that order.

    Filter sets is_relevant + filter_reason + requires_chinese.
    Level inspects title then JD.
    Score depends on level + category, so it runs last.
    """
    row = normalize.normalize_row(raw)
    job_filter.apply_filter(row)
    level.apply_level(row)
    score.score_row(row)
    return row


def _run_scraper(scraper: Scraper, *, dry_run: bool, limit: int | None) -> int:
    """Run one scraper end-to-end. Returns exit code."""
    logger = logging.getLogger("runner")
    conn = db.connect()
    run_id = db.start_run(conn, scraper.name) if not dry_run else None

    found = 0
    inserted = 0
    updated = 0
    unchanged = 0
    errors = 0
    last_error: str | None = None
    status = "success"

    try:
        for raw in scraper.fetch_jobs():
            try:
                row = _enrich_row(raw)
            except Exception as e:
                errors += 1
                last_error = f"{type(e).__name__}: {e}"
                logger.warning("enrich error: %s | raw=%s", e, {k: raw.get(k) for k in ("title", "company")})
                continue
            found += 1
            if dry_run:
                if found <= 5 or found % 25 == 0:
                    logger.info(
                        "[dry-run %d] %s | %s | level=%s relevant=%s score=%s",
                        found, row["company"], row["title"], row["level"],
                        bool(row["is_relevant"]), row["relevance_score"],
                    )
            else:
                try:
                    result = db.upsert_job(conn, row)
                except Exception as e:
                    errors += 1
                    last_error = f"upsert: {type(e).__name__}: {e}"
                    logger.warning("upsert error: %s", e)
                    continue
                if result == "new":
                    inserted += 1
                elif result == "updated":
                    updated += 1
                else:
                    unchanged += 1
                if found % 50 == 0:
                    logger.info("…%d processed (new=%d updated=%d unchanged=%d)",
                                found, inserted, updated, unchanged)
                conn.commit()

            if limit is not None and found >= limit:
                logger.info("Hit --limit %d; stopping", limit)
                break

    except KeyboardInterrupt:
        status = "partial"
        last_error = "KeyboardInterrupt"
        raise
    except Exception as e:
        status = "failed"
        errors += 1
        last_error = f"{type(e).__name__}: {e}"
        logger.exception("scraper failed")
    finally:
        if not dry_run and run_id is not None:
            db.finish_run(
                conn, run_id,
                jobs_found=found, jobs_new=inserted, jobs_updated=updated,
                jobs_unchanged=unchanged, errors=errors, last_error=last_error, status=status,
            )
        conn.close()

    logger.info(
        "Done [%s]: found=%d new=%d updated=%d unchanged=%d errors=%d (status=%s)",
        scraper.name, found, inserted, updated, unchanged, errors, status,
    )
    return 0 if status == "success" else 1


def _rescore_existing() -> int:
    """Re-run filter + level + score over rows already in SQLite. No network."""
    logger = logging.getLogger("runner")
    conn = db.connect()
    rows = conn.execute("SELECT id, company, title, jd_text, level FROM jobs").fetchall()
    logger.info("Re-scoring %d existing rows", len(rows))
    updated = 0
    for r in rows:
        d = {"title": r["title"], "company": r["company"], "jd_text": r["jd_text"] or ""}
        job_filter.apply_filter(d)
        level.apply_level(d)
        score.score_row(d)
        conn.execute(
            """UPDATE jobs SET is_relevant=?, filter_reason=?, requires_chinese=?,
                                level=?, category=?, relevance_score=?, score_breakdown=?
               WHERE id=?""",
            (d["is_relevant"], d["filter_reason"], d["requires_chinese"],
             d["level"], d["category"], d["relevance_score"], d["score_breakdown"], r["id"]),
        )
        updated += 1
    conn.commit()
    conn.close()
    logger.info("Re-scored %d rows", updated)
    return 0


# Registry: add new scrapers here.
SCRAPER_REGISTRY: dict[str, type] = {
    "jobsdb": JobsDBScraper,
}


def _build_scraper(name: str) -> Scraper:
    cls = SCRAPER_REGISTRY.get(name)
    if cls is None:
        raise SystemExit(f"unknown source {name!r}; available: {sorted(SCRAPER_REGISTRY)}")
    return cls()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run scrapers and enrich rows.")
    parser.add_argument(
        "--source", "-s",
        help="Scraper to run, or 'all'. Available: " + ", ".join(sorted(SCRAPER_REGISTRY)) + ", all",
    )
    parser.add_argument("--dry-run", action="store_true", help="Parse rows but don't write SQLite.")
    parser.add_argument("--limit", type=int, default=None, help="Stop after N rows (smoke test).")
    parser.add_argument(
        "--rescore", action="store_true",
        help="Re-run filter+level+score over existing SQLite rows. No scraping. Use after editing config/filter.yaml or config/relevance.yaml.",
    )
    args = parser.parse_args(argv)

    if args.rescore:
        _configure_logging("rescore")
        return _rescore_existing()

    if not args.source:
        parser.error("--source is required (or use --rescore)")

    sources: list[str] = sorted(SCRAPER_REGISTRY) if args.source == "all" else [args.source]
    rc = 0
    for src in sources:
        _configure_logging(src)
        scraper = _build_scraper(src)
        # Some scrapers manage HTTP clients; close them via context if available.
        if hasattr(scraper, "__enter__"):
            with scraper:  # type: ignore[reportGeneralTypeIssues]
                rc |= _run_scraper(scraper, dry_run=args.dry_run, limit=args.limit)
        else:
            rc |= _run_scraper(scraper, dry_run=args.dry_run, limit=args.limit)
    return rc


if __name__ == "__main__":
    sys.exit(main())
