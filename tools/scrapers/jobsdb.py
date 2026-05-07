"""JobsDB (hk.jobsdb.com) scraper.

Hits the public SEEK-style search API directly:
  GET /api/jobsearch/v5/search?siteKey=HK-Main&sourcesystem=houston&keywords=...&page=N&pageSize=20

The API returns 200 with no Cloudflare challenge and ships:
  - title, advertiser.description (company), locations[0].label
  - listingDate (ISO) + listingDateDisplay (relative)
  - teaser (~150 chars of JD)
  - id (numeric, used to construct the public job URL)
  - salaryLabel, classifications, workTypes, workArrangements

The full job-detail HTML page IS Cloudflare-gated, so JD text in v1 is the
teaser only. Filtering / scoring runs against title + teaser. Adding full-JD
fetching later (via Playwright) is documented in workflows/scrape_jobsdb.md.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Iterator

import httpx
import yaml

from tools.normalize import RawRow

logger = logging.getLogger(__name__)

API_URL = "https://hk.jobsdb.com/api/jobsearch/v5/search"
JOB_URL_TEMPLATE = "https://hk.jobsdb.com/job/{id}"
PAGE_SIZE = 20
MAX_PAGES_PER_QUERY = 50  # safety rail; the runner logs a warning if hit
POLITE_DELAY_S = 1.5
HTTP_TIMEOUT_S = 20

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)

CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "search_queries.yaml"


def _load_queries(path: Path | None = None) -> list[str]:
    p = path or CONFIG_PATH
    with p.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return [q for q in (raw.get("queries") or []) if q and isinstance(q, str)]


def parse_job(item: dict[str, Any]) -> RawRow:
    """Map one JobsDB API item → canonical RawRow."""
    title = (item.get("title") or "").strip()
    advertiser = item.get("advertiser") or {}
    company = (advertiser.get("description") or "").strip()
    locations = item.get("locations") or []
    location = (locations[0].get("label") if locations else "") or ""
    listing_date_iso = item.get("listingDate") or item.get("listingDateDisplay") or ""
    teaser = (item.get("teaser") or "").strip()
    salary = (item.get("salaryLabel") or "").strip() or None
    job_id = item.get("id")
    application_url = JOB_URL_TEMPLATE.format(id=job_id) if job_id else None

    return {
        "title": title,
        "company": company,
        "location": location,
        "application_url": application_url,
        "jd_text": teaser,
        "source": "jobsdb",
        "posting_date_text": listing_date_iso,
        "raw_salary_text": salary,
    }


class JobsDBScraper:
    name = "jobsdb"

    def __init__(self, queries: list[str] | None = None, *, http_client: httpx.Client | None = None) -> None:
        self.queries = queries if queries is not None else _load_queries()
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=HTTP_TIMEOUT_S,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "JobsDBScraper":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _search(self, keywords: str, page: int) -> dict[str, Any]:
        params = {
            "siteKey": "HK-Main",
            "sourcesystem": "houston",
            "keywords": keywords,
            "page": str(page),
            "pageSize": str(PAGE_SIZE),
            "include": "seodata",
        }
        resp = self._client.get(API_URL, params=params)
        resp.raise_for_status()
        return resp.json()

    def fetch_jobs(self) -> Iterator[RawRow]:
        if not self.queries:
            raise RuntimeError(
                f"JobsDB scraper has no queries. Populate {CONFIG_PATH} or pass queries=."
            )
        seen_ids: set[Any] = set()
        for query in self.queries:
            logger.info("JobsDB: query=%r", query)
            yielded_for_query = 0
            for page in range(1, MAX_PAGES_PER_QUERY + 1):
                try:
                    data = self._search(query, page)
                except httpx.HTTPError as e:
                    logger.warning("JobsDB: query=%r page=%d failed: %s", query, page, e)
                    break

                items = data.get("data") or []
                if not items:
                    break

                for item in items:
                    job_id = item.get("id")
                    # Cross-query dedup at the network layer (cheap; runner also
                    # upserts so this is just to avoid wasted work).
                    if job_id is not None and job_id in seen_ids:
                        continue
                    if job_id is not None:
                        seen_ids.add(job_id)
                    try:
                        yield parse_job(item)
                        yielded_for_query += 1
                    except Exception as e:
                        logger.warning("JobsDB: parse error on id=%s: %s", job_id, e)

                total = data.get("totalCount") or 0
                if page * PAGE_SIZE >= total:
                    break
                if page == MAX_PAGES_PER_QUERY:
                    logger.warning(
                        "JobsDB: query=%r hit MAX_PAGES_PER_QUERY=%d (totalCount=%d); some results not fetched",
                        query, MAX_PAGES_PER_QUERY, total,
                    )
                time.sleep(POLITE_DELAY_S)

            logger.info("JobsDB: query=%r yielded %d unique jobs", query, yielded_for_query)
