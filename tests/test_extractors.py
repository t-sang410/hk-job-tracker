from tools.extractors import (
    enrich,
    extract_deadline,
    extract_duration,
    extract_start_date,
    parse_duration_months,
)


class TestExtractDuration:
    def test_one_year_programme_in_title(self):
        assert extract_duration("Intern (1-year programme)", "") == "1-year programme"

    def test_ten_week_internship(self):
        # The regex prefers the more informative phrase including the context word.
        assert extract_duration("", "We offer a 10-week internship in summer.") == "10-week internship"

    def test_three_month(self):
        assert extract_duration("", "3 months program based in HK.") == "3 months"

    def test_period_with_dates(self):
        out = extract_duration("", "Internship Period: between 1 June to 31 August 2026.")
        assert out and "1 june to 31 august" in out.lower()

    def test_summer_2026(self):
        assert extract_duration("Summer 2026 Analyst", "") == "Summer 2026"

    def test_two_year_graduate(self):
        out = extract_duration("Two-year Graduate Program", "")
        assert out and "two-year" in out.lower()

    def test_no_match(self):
        assert extract_duration("Software Engineer", "Build great software with us.") is None

    def test_doesnt_match_yoe(self):
        # "5+ years experience" should NOT count as duration
        assert extract_duration("Software Engineer", "5+ years of experience required.") is None

    def test_doesnt_match_bare_years(self):
        # "2 years" alone is almost always YOE, not duration. Year matches need
        # an explicit programme/internship/contract context word.
        assert extract_duration("Junior Software Engineer", "Minimum 2 years of relevant experience.") is None
        assert extract_duration("", "We expect 1-2 years of post-graduation experience.") is None

    def test_year_with_contract_context(self):
        # "2-year contract" SHOULD match — that's a real duration, not YOE.
        out = extract_duration("", "Offering a 2-year contract role.")
        assert out and "2-year" in out.lower()

    def test_rejects_within_X_weeks_boilerplate(self):
        # HK recruiting boilerplate. NOT a job duration.
        jd = "If you are not contacted by our consultants within 2 weeks, please consider your application unsuccessful."
        assert extract_duration("Junior Software Engineer", jd) is None

    def test_rejects_applicants_within_X_weeks(self):
        jd = "Applicants not hearing from us within 6 weeks from the date of advertisement may consider their application unsuccessful."
        assert extract_duration("Software Engineer", jd) is None

    def test_rejects_destroyed_within_X_months(self):
        jd = "Personal data of unsuccessful applicants will be destroyed within 12 months from the date of application."
        assert extract_duration("Software Engineer", jd) is None

    def test_keeps_real_duration_alongside_boilerplate(self):
        # Common shape: real duration in body, recruiting boilerplate at the end.
        # Real one should win because the regex iterates matches and rejects the
        # FP, returning the next valid match.
        jd = (
            "Internship period: June – September 2026 (tentative 12 weeks). "
            "Personal data of unsuccessful applicants will be destroyed within 12 months from the date of application."
        )
        out = extract_duration("Summer Intern", jd)
        assert out == "12 weeks"


class TestExtractDeadline:
    def test_application_deadline_colon(self):
        out = extract_deadline("", "Application deadline: 30 June 2026.")
        assert out and "30 june 2026" in out.lower()

    def test_apply_by_date(self):
        out = extract_deadline("", "Apply by 1 September 2026 to be considered.")
        assert out and "1 september 2026" in out.lower()

    def test_closing_date_slashes(self):
        out = extract_deadline("", "Closing date: 30/06/2026")
        assert out == "30/06/2026"

    def test_applications_close_on(self):
        out = extract_deadline("", "Applications close on 31 August 2026.")
        assert out and "31 august 2026" in out.lower()

    def test_no_match(self):
        assert extract_deadline("Intern Software Engineer", "We are hiring interns!") is None


class TestExtractStartDate:
    def test_start_date_colon(self):
        out = extract_start_date("", "Start date: 1 June 2026.")
        assert out and "1 june 2026" in out.lower()

    def test_starts_in(self):
        out = extract_start_date("", "Programme starts in June 2026.")
        assert out and "june 2026" in out.lower()

    def test_commencing(self):
        out = extract_start_date("", "Commencing 1 September 2026.")
        assert out and "1 september 2026" in out.lower()

    def test_no_match(self):
        assert extract_start_date("Intern", "Looking for a software intern.") is None


class TestParseDurationMonths:
    def test_one_year(self):
        assert parse_duration_months("1-year programme") == 12.0
        assert parse_duration_months("1 year contract") == 12.0
        assert parse_duration_months("one-year graduate") == 12.0

    def test_two_year(self):
        assert parse_duration_months("2-year graduate program") == 24.0
        assert parse_duration_months("two year programme") == 24.0

    def test_months_simple(self):
        assert parse_duration_months("6 months") == 6.0
        assert parse_duration_months("3-month internship") == 3.0
        assert parse_duration_months("12-month") == 12.0

    def test_month_range_returns_upper_bound(self):
        # Worst case is what matters for scoring against a max-commit threshold.
        assert parse_duration_months("6–12 month") == 12.0
        assert parse_duration_months("3 to 6 months") == 6.0

    def test_weeks(self):
        # 10 weeks ≈ 2.31 months
        v = parse_duration_months("10 weeks")
        assert v is not None and 2.2 < v < 2.4
        v2 = parse_duration_months("12 weeks")
        assert v2 is not None and 2.7 < v2 < 2.9

    def test_week_range_returns_upper(self):
        v = parse_duration_months("8-12 weeks")
        assert v is not None and 2.7 < v < 2.9  # 12 weeks → ~2.76 months

    def test_seasonal(self):
        assert parse_duration_months("Summer 2026") == 3.0
        assert parse_duration_months("Winter 2025/26") == 3.0

    def test_date_range(self):
        # 1 June to 31 August → 3 months (June, July, August)
        assert parse_duration_months("1 June to 31 August 2026") == 3.0
        # June to September → 4 months inclusive
        assert parse_duration_months("June to September 2026") == 4.0

    def test_unparseable(self):
        assert parse_duration_months(None) is None
        assert parse_duration_months("") is None
        assert parse_duration_months("flexible") is None


class TestEnrich:
    def test_writes_three_fields(self):
        row = {
            "title": "Summer Analyst Program",
            "jd_text": "10-week internship. Application deadline: 30 June 2026. Programme starts in June 2026.",
        }
        enrich(row)
        assert row["duration"] is not None
        assert row["deadline"] is not None
        assert row["start_date"] is not None

    def test_no_signal_yields_nones(self):
        row = {"title": "Software Engineer", "jd_text": "We're hiring."}
        enrich(row)
        assert row["duration"] is None
        assert row["deadline"] is None
        assert row["start_date"] is None

    def test_idempotent(self):
        row = {"title": "1-year graduate programme", "jd_text": ""}
        enrich(row); first = row["duration"]
        enrich(row)
        assert row["duration"] == first
