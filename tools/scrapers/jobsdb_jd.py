"""Second-pass JD enrichment for JobsDB rows.

The JobsDB search API only returns a ~150-char `teaser`. The full JD lives on
the public job-detail page, which is Cloudflare-gated. Playwright (headless
chromium) sails through the CF challenge — so we use it for this single
"hydrate the JDs" pass.

Rows are eligible if `source='jobsdb'` AND `jd_full_fetched=0`. We default to
limiting enrichment to relevant rows (`is_relevant=1`) — irrelevant rows aren't
worth the ~10 seconds per fetch.

For each row we:
  1. Navigate to application_url, wait through the CF challenge.
  2. Extract the JD body via the `[data-automation='jobAdDetails']` selector.
  3. Re-run the duration/deadline/start_date extractors over title + full JD.
  4. UPDATE jobs with the new jd_text, jd_hash, deadline, duration, start_date,
     jd_full_fetched=1.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime, timezone
from typing import Iterable

from playwright.sync_api import Browser, BrowserContext, sync_playwright

from tools import db, extractors
from tools.normalize import jd_hash

logger = logging.getLogger(__name__)

JD_SELECTOR = "[data-automation='jobAdDetails']"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)

# Per-page timing
NAV_TIMEOUT_MS = 30_000
CF_WAIT_MS = 5_500          # CF auto-challenge typically clears in ~5s
SELECTOR_TIMEOUT_MS = 8_000
INTER_PAGE_DELAY_S = 1.0    # politeness between pages


def _eligible_rows(
    conn: sqlite3.Connection, *, only_relevant: bool, limit: int | None
) -> list[sqlite3.Row]:
    where = "source = 'jobsdb' AND jd_full_fetched = 0 AND application_url IS NOT NULL"
    if only_relevant:
        where += " AND is_relevant = 1"
    sql = f"SELECT id, title, application_url FROM jobs WHERE {where} ORDER BY relevance_score DESC NULLS LAST"
    if limit:
        sql += f" LIMIT {int(limit)}"
    return conn.execute(sql).fetchall()


def _fetch_jd(context: BrowserContext, url: str) -> str:
    page = context.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        # Cloudflare interstitial: give it time to auto-pass.
        page.wait_for_timeout(CF_WAIT_MS)
        try:
            page.wait_for_selector(JD_SELECTOR, timeout=SELECTOR_TIMEOUT_MS)
        except Exception:
            # Selector never appeared — could be a delisted job or an unusual layout.
            return ""
        el = page.query_selector(JD_SELECTOR)
        if el is None:
            return ""
        return el.inner_text() or ""
    finally:
        page.close()


def enrich_jobsdb(
    conn: sqlite3.Connection,
    *,
    only_relevant: bool = True,
    limit: int | None = None,
) -> dict[str, int]:
    """Run JD enrichment over eligible rows. Returns counters."""
    rows = _eligible_rows(conn, only_relevant=only_relevant, limit=limit)
    if not rows:
        logger.info("No JobsDB rows need JD enrichment.")
        return {"eligible": 0, "fetched": 0, "errors": 0,
                "with_deadline": 0, "with_duration": 0, "with_start_date": 0}

    logger.info("JD enrichment: %d eligible rows (only_relevant=%s, limit=%s)",
                len(rows), only_relevant, limit)

    fetched = 0
    errors = 0
    with_deadline = 0
    with_duration = 0
    with_start_date = 0

    with sync_playwright() as p:
        browser: Browser = p.chromium.launch(headless=True)
        context: BrowserContext = browser.new_context(
            user_agent=USER_AGENT,
            viewport={"width": 1280, "height": 800},
        )
        try:
            for i, r in enumerate(rows, 1):
                url = r["application_url"]
                title = r["title"]
                try:
                    jd = _fetch_jd(context, url)
                except Exception as e:
                    errors += 1
                    logger.warning("[%d/%d] fetch error %s: %s", i, len(rows), url, e)
                    continue

                if not jd:
                    errors += 1
                    logger.warning("[%d/%d] no JD body at %s", i, len(rows), url)
                    # Mark fetched anyway so we don't keep retrying delisted jobs.
                    conn.execute(
                        "UPDATE jobs SET jd_full_fetched=1 WHERE id=?", (r["id"],),
                    )
                    conn.commit()
                    continue

                jd_text = jd.strip()
                duration = extractors.extract_duration(title, jd_text)
                deadline = extractors.extract_deadline(title, jd_text)
                start_date = extractors.extract_start_date(title, jd_text)
                with_duration += int(bool(duration))
                with_deadline += int(bool(deadline))
                with_start_date += int(bool(start_date))

                now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
                conn.execute(
                    """UPDATE jobs SET jd_text=?, jd_hash=?, jd_full_fetched=1,
                          duration=?, deadline=?, start_date=?, jd_updated_at=?
                       WHERE id=?""",
                    (jd_text, jd_hash(jd_text), duration, deadline, start_date, now_iso, r["id"]),
                )
                conn.commit()
                fetched += 1
                logger.info(
                    "[%d/%d] %-60s | dur=%s dl=%s sd=%s",
                    i, len(rows), title[:60],
                    duration or "-", deadline or "-", start_date or "-",
                )
                time.sleep(INTER_PAGE_DELAY_S)
        finally:
            context.close()
            browser.close()

    logger.info(
        "JD enrichment done: fetched=%d errors=%d  with_deadline=%d with_duration=%d with_start_date=%d",
        fetched, errors, with_deadline, with_duration, with_start_date,
    )
    return {
        "eligible": len(rows), "fetched": fetched, "errors": errors,
        "with_deadline": with_deadline, "with_duration": with_duration,
        "with_start_date": with_start_date,
    }
