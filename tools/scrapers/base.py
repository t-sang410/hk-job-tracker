"""Scraper protocol — every source implements this.

A scraper yields `RawRow` dicts. The runner is responsible for normalization,
filtering, scoring, level extraction, and upsert. Scrapers do not touch SQLite.
"""

from __future__ import annotations

from typing import Iterator, Protocol, runtime_checkable

from tools.normalize import RawRow


@runtime_checkable
class Scraper(Protocol):
    """A source-specific scraper.

    Implementations:
      * Use `httpx` (sync) for HTTP. Reach for Playwright only if a site is
        Cloudflare-gated or otherwise JS-required.
      * Be polite: sleep between requests, set a sane User-Agent, retry transient
        errors with backoff. Do not parallelize across pages within a single source.
      * Yield each posting once. Cross-query duplicates are fine — the runner
        upserts on the canonical key.
      * Raise on layout / API contract changes rather than silently producing
        empty/wrong rows. The runner records the failure on `scraper_runs`.
    """

    name: str  # used in CLI flags and `source` column

    def fetch_jobs(self) -> Iterator[RawRow]:
        ...
