from datetime import date

from tools.normalize import (
    jd_hash,
    make_upsert_key,
    normalize_location,
    normalize_row,
    normalize_title,
    parse_posting_date,
    parse_salary,
)


class TestNormalizeTitle:
    def test_strips_year_and_level_noise(self):
        assert normalize_title("Software Engineer Intern (2026)") == "software engineer"
        assert normalize_title("Software Engineer - Intern") == "software engineer"
        assert normalize_title("Junior Software Developer") == "software developer"

    def test_unicode_normalized(self):
        # Fullwidth digits / punctuation collapse to ASCII.
        assert normalize_title("Software Engineer　Intern") == "software engineer"

    def test_empty(self):
        assert normalize_title("") == ""


class TestNormalizeLocation:
    def test_collapses_hk_variants(self):
        for v in ("Hong Kong", "Hong Kong SAR", "HK", "Hong Kong, China"):
            assert normalize_location(v) == "hong kong"

    def test_passes_through_other(self):
        assert normalize_location("Singapore") == "singapore"

    def test_none(self):
        assert normalize_location(None) == ""


class TestUpsertKey:
    def test_stable_across_title_noise(self):
        # Same canonical role with different title decoration should produce the same key.
        a = make_upsert_key("Jane Street", normalize_title("Software Engineer Intern (2026)"), "Hong Kong")
        b = make_upsert_key("Jane Street", normalize_title("Software Engineer - Intern"), "Hong Kong SAR")
        assert a == b

    def test_changes_with_company(self):
        a = make_upsert_key("Jane Street", "software engineer", "hong kong")
        b = make_upsert_key("Optiver", "software engineer", "hong kong")
        assert a != b


class TestJdHash:
    def test_whitespace_insensitive(self):
        assert jd_hash("hello   world") == jd_hash("hello world")
        assert jd_hash("hello\nworld") == jd_hash("hello world")

    def test_content_sensitive(self):
        assert jd_hash("hello world") != jd_hash("hello there")

    def test_none(self):
        assert jd_hash(None) is None
        assert jd_hash("") is None


class TestParsePostingDate:
    def test_today(self):
        d, est = parse_posting_date("Just posted", reference=date(2026, 5, 6))
        assert d == date(2026, 5, 6) and not est

    def test_yesterday(self):
        d, est = parse_posting_date("Yesterday", reference=date(2026, 5, 6))
        assert d == date(2026, 5, 5) and not est

    def test_n_days_ago(self):
        d, est = parse_posting_date("3 days ago", reference=date(2026, 5, 6))
        assert d == date(2026, 5, 3) and not est

    def test_n_weeks_ago(self):
        d, est = parse_posting_date("2 weeks ago", reference=date(2026, 5, 15))
        assert d == date(2026, 5, 1) and not est

    def test_absolute(self):
        d, est = parse_posting_date("2026-04-01")
        assert d == date(2026, 4, 1) and not est

    def test_unknown(self):
        d, est = parse_posting_date("active")
        assert d is None and est


class TestParseSalary:
    def test_range(self):
        assert parse_salary("HK$20,000 - HK$30,000") == (20000, 30000, "HKD")
        assert parse_salary("HKD 25000 to 35000") == (25000, 35000, "HKD")

    def test_single(self):
        assert parse_salary("HK$25,000 / month") == (25000, 25000, "HKD")

    def test_none(self):
        assert parse_salary("Negotiable") == (None, None, None)
        assert parse_salary(None) == (None, None, None)


class TestNormalizeRow:
    def _raw(self, **overrides):
        base = {
            "title": "Software Engineer Intern",
            "company": "Jane Street",
            "location": "Hong Kong",
            "application_url": "https://example.com/job/1",
            "jd_text": "We're hiring interns. Python required.",
            "source": "greenhouse",
        }
        base.update(overrides)
        return base

    def test_basic(self):
        row = normalize_row(self._raw())
        assert row["title_normalized"] == "software engineer"
        assert row["upsert_key"]
        assert row["jd_hash"]
        assert row["posting_date"]  # falls back to scraped_date
        assert row["posting_date_estimated"] == 1

    def test_with_explicit_date(self):
        row = normalize_row(self._raw(posting_date_text="2026-04-01"))
        assert row["posting_date"] == "2026-04-01"
        assert row["posting_date_estimated"] == 0

    def test_missing_required_raises(self):
        import pytest

        with pytest.raises(ValueError):
            normalize_row({"title": "x", "company": "y"})  # missing source

    def test_salary_round_trip(self):
        row = normalize_row(self._raw(raw_salary_text="HK$20,000 - HK$30,000"))
        assert row["salary_min"] == 20000
        assert row["salary_max"] == 30000
        assert row["salary_currency"] == "HKD"
