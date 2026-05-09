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


def _re_extract_from_cached_jd() -> int:
    """Re-run deadline / duration / start_date extractors over jd_text already
    in SQLite. No network — useful after editing tools/extractors.py.
    """
    from tools import extractors
    log = logging.getLogger("runner")
    conn = db.connect()
    rows = conn.execute(
        "SELECT id, title, jd_text FROM jobs WHERE jd_full_fetched = 1"
    ).fetchall()
    log.info("Re-extracting deadline/duration/start_date over %d cached JDs", len(rows))
    deadline_n = duration_n = start_n = 0
    for r in rows:
        title = r["title"] or ""
        jd = r["jd_text"] or ""
        duration = extractors.extract_duration(title, jd)
        deadline = extractors.extract_deadline(title, jd)
        start_date = extractors.extract_start_date(title, jd)
        deadline_n += int(bool(deadline))
        duration_n += int(bool(duration))
        start_n += int(bool(start_date))
        conn.execute(
            "UPDATE jobs SET duration=?, deadline=?, start_date=? WHERE id=?",
            (duration, deadline, start_date, r["id"]),
        )
    conn.commit()
    conn.close()
    log.info(
        "Re-extracted: with_deadline=%d with_duration=%d with_start_date=%d",
        deadline_n, duration_n, start_n,
    )
    return 0


def _llm_rerank_top_n(top_n: int) -> int:
    """Run Stage 2 LLM rerank over the top N is_relevant=1 rows by keyword score.

    Imported lazily so users without the anthropic SDK installed can still
    use the rest of the runner. Cache: rows whose jd_hash already matches
    the persisted llm_jd_hash are skipped.
    """
    log = logging.getLogger("runner")
    try:
        from tools.llm_rerank import rerank
    except ImportError as e:
        log.error("anthropic SDK not installed. Run: .venv/bin/python -m pip install "
                  "anthropic -i https://pypi.tuna.tsinghua.edu.cn/simple  (error: %s)", e)
        return 1
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE is_relevant=1 "
            "ORDER BY relevance_score DESC LIMIT ?",
            (top_n,),
        ).fetchall()
        log.info("Reranking up to %d rows (top by keyword score)", len(rows))
        rerank(rows, top_n=top_n, conn=conn)
    finally:
        conn.close()
    return 0


def _enrich_jobsdb_jds(*, only_relevant: bool, limit: int | None) -> int:
    """Run the JobsDB full-JD enrichment pass. Imported lazily so users without
    Playwright installed can still use the rest of the runner."""
    logger = logging.getLogger("runner")
    try:
        from tools.scrapers.jobsdb_jd import enrich_jobsdb
    except ImportError as e:
        logger.error(
            "Playwright not installed. Run: uv pip install playwright && "
            "uv run python -m playwright install chromium  (error: %s)", e,
        )
        return 1
    conn = db.connect()
    try:
        enrich_jobsdb(conn, only_relevant=only_relevant, limit=limit)
    finally:
        conn.close()
    return 0


def _rescore_existing() -> int:
    """Re-run filter + level + score over rows already in SQLite. No network."""
    logger = logging.getLogger("runner")
    conn = db.connect()
    rows = conn.execute(
        "SELECT id, company, title, jd_text, level, duration FROM jobs"
    ).fetchall()
    logger.info("Re-scoring %d existing rows", len(rows))
    updated = 0
    for r in rows:
        d = {
            "title": r["title"],
            "company": r["company"],
            "jd_text": r["jd_text"] or "",
            "duration": r["duration"],  # used by duration_penalty in scorer
        }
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
    parser.add_argument(
        "--enrich-jd", action="store_true",
        help="JobsDB-only second pass: fetch full JD via Playwright, extract deadline/duration/start_date.",
    )
    parser.add_argument(
        "--re-extract-jd", action="store_true",
        help="Re-run deadline/duration/start_date extractors over jd_text already in SQLite. No Playwright. Use after editing tools/extractors.py.",
    )
    parser.add_argument(
        "--enrich-all-rows", action="store_true",
        help="With --enrich-jd, enrich every row including is_relevant=0 (default: relevant only).",
    )
    parser.add_argument(
        "--llm-rerank", action="store_true",
        help="Stage 2: LLM-rerank the top --rerank-top-n is_relevant=1 rows by keyword score.",
    )
    parser.add_argument(
        "--rerank-top-n", type=int, default=200,
        help="With --llm-rerank, cap how many rows go through the LLM (default 200).",
    )
    args = parser.parse_args(argv)

    if args.rescore:
        _configure_logging("rescore")
        return _rescore_existing()

    if args.enrich_jd:
        _configure_logging("enrich")
        return _enrich_jobsdb_jds(
            only_relevant=not args.enrich_all_rows, limit=args.limit,
        )

    if args.re_extract_jd:
        _configure_logging("re-extract")
        return _re_extract_from_cached_jd()

    if args.llm_rerank:
        _configure_logging("llm-rerank")
        return _llm_rerank_top_n(args.rerank_top_n)

    if not args.source:
        parser.error("--source is required (or use --rescore / --enrich-jd / --re-extract-jd / --llm-rerank)")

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
