"""Offline parser tests for the JobsDB scraper.

Uses the committed fixture at tools/scrapers/fixtures/jobsdb_search_sample.json
(captured 2026-05 from the live API for query "software engineer intern").

We don't hit the network here. End-to-end live verification is in the runner
CLI (`--dry-run`).
"""

from __future__ import annotations

import json
from pathlib import Path

from tools.scrapers.jobsdb import JOB_URL_TEMPLATE, JobsDBScraper, parse_job

FIXTURE = Path(__file__).resolve().parent.parent / "tools" / "scrapers" / "fixtures" / "jobsdb_search_sample.json"


def _fixture_items() -> list[dict]:
    with FIXTURE.open("r", encoding="utf-8") as f:
        return json.load(f)["data"]


class TestParseJob:
    def test_returns_canonical_keys(self):
        item = _fixture_items()[0]
        row = parse_job(item)
        assert set(row.keys()) >= {
            "title", "company", "location", "application_url",
            "jd_text", "source", "posting_date_text", "raw_salary_text",
        }
        assert row["source"] == "jobsdb"

    def test_url_uses_id(self):
        item = _fixture_items()[0]
        row = parse_job(item)
        assert row["application_url"] == JOB_URL_TEMPLATE.format(id=item["id"])

    def test_title_and_company_present(self):
        for item in _fixture_items():
            row = parse_job(item)
            assert row["title"], f"empty title for id={item.get('id')}"
            assert row["company"], f"empty company for id={item.get('id')}"

    def test_location_extracted(self):
        items = _fixture_items()
        rows = [parse_job(i) for i in items]
        # All search results from HK-Main siteKey should be HK-located.
        assert any("hong kong" in (r["location"] or "").lower() for r in rows)

    def test_teaser_used_as_jd(self):
        for item in _fixture_items()[:5]:
            if item.get("teaser"):
                assert parse_job(item)["jd_text"] == item["teaser"].strip()

    def test_listing_date_iso_passed_through(self):
        # The runner's normalize.parse_posting_date will handle ISO strings, but
        # the scraper itself should pass them through unmodified.
        for item in _fixture_items()[:5]:
            row = parse_job(item)
            if item.get("listingDate"):
                assert row["posting_date_text"] == item["listingDate"]

    def test_handles_missing_optional_fields(self):
        sparse = {
            "title": "Software Engineer Intern",
            "advertiser": {"description": "Acme"},
            "id": 12345,
            # no locations, no teaser, no salary, no listingDate
        }
        row = parse_job(sparse)
        assert row["title"] == "Software Engineer Intern"
        assert row["company"] == "Acme"
        assert row["location"] == ""
        assert row["jd_text"] == ""
        assert row["raw_salary_text"] is None
        assert row["application_url"] == JOB_URL_TEMPLATE.format(id=12345)


class TestScraperInstantiation:
    def test_default_loads_queries_from_config(self):
        s = JobsDBScraper()
        try:
            assert isinstance(s.queries, list)
            assert all(isinstance(q, str) and q.strip() for q in s.queries)
            assert s.queries  # non-empty
        finally:
            s.close()

    def test_explicit_queries_override(self):
        s = JobsDBScraper(queries=["custom query"])
        try:
            assert s.queries == ["custom query"]
        finally:
            s.close()

    def test_protocol_compliance(self):
        from tools.scrapers.base import Scraper
        s = JobsDBScraper(queries=["x"])
        try:
            assert isinstance(s, Scraper)
            assert s.name == "jobsdb"
            assert hasattr(s, "fetch_jobs")
        finally:
            s.close()
