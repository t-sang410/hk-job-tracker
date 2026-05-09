from tools.filter import apply_filter, load_rules


def _row(title, jd=""):
    return {"title": title, "jd_text": jd}


class TestIsRelevant:
    def test_intern_passes(self):
        r = apply_filter(_row("Software Engineer Intern"))
        assert r["is_relevant"] == 1
        assert r["filter_reason"] is None

    def test_no_include_match_filtered(self):
        r = apply_filter(_row("Marketing Coordinator"))
        assert r["is_relevant"] == 0
        assert r["filter_reason"] == "title_not_in_includes"

    def test_senior_excluded(self):
        r = apply_filter(_row("Senior Software Engineer"))
        assert r["is_relevant"] == 0
        assert r["filter_reason"].startswith("title_excluded:")

    def test_lead_excluded(self):
        r = apply_filter(_row("Lead Backend Engineer"))
        assert r["is_relevant"] == 0
        assert r["filter_reason"].startswith("title_excluded:")

    def test_yoe_too_high_excluded(self):
        r = apply_filter(_row(
            "Software Engineer Intern",
            jd="We require 5+ years of experience in distributed systems."
        ))
        assert r["is_relevant"] == 0
        assert r["filter_reason"].startswith("yoe_too_high:")

    def test_low_yoe_kept(self):
        r = apply_filter(_row(
            "Software Engineer Intern",
            jd="0-2 years of experience preferred."
        ))
        assert r["is_relevant"] == 1


class TestRequiresChinese:
    def test_cantonese_required(self):
        r = apply_filter(_row(
            "Software Engineer Intern",
            jd="Cantonese fluency required to liaise with onshore team."
        ))
        assert r["requires_chinese"] == 1
        assert r["is_relevant"] == 1  # flag, not exclude

    def test_chinese_char_in_jd(self):
        r = apply_filter(_row(
            "Software Engineer Intern",
            jd="懂普通話者優先"
        ))
        assert r["requires_chinese"] == 1

    def test_english_only(self):
        r = apply_filter(_row(
            "Software Engineer Intern",
            jd="We are looking for an enthusiastic intern. English communication."
        ))
        assert r["requires_chinese"] == 0


class TestRulesLoad:
    def test_rules_loadable(self):
        rules = load_rules()
        assert rules.include_titles
        assert rules.exclude_titles
        assert rules.hard.requires_experience
        assert rules.hard.window_earliest is not None


class TestHardFilters:
    def test_requires_experience_drops(self):
        r = apply_filter(_row(
            "Software Engineer Intern",
            jd="We need a candidate with 3 years of professional experience in distributed systems."
        ))
        # YOE pattern catches 3+ via the existing yoe_too_high layer first.
        # Force a 1-year version to land on the new requires_experience reason.
        r2 = apply_filter(_row(
            "Software Engineer Intern",
            jd="The role requires 1 year of relevant work experience in backend systems."
        ))
        assert r2["is_relevant"] == 0
        assert r2["filter_reason"] == "requires_experience"

    def test_internship_experience_carveout_passes(self):
        # "1+ year of internship experience" should NOT trip requires_experience
        # because the surrounding window names "intern".
        r = apply_filter(_row(
            "Software Engineer Intern",
            jd="Bonus: 1+ year of internship experience welcome but not required."
        ))
        assert r["is_relevant"] == 1
        assert r["filter_reason"] is None

    def test_completed_degree_drops_master_required(self):
        r = apply_filter(_row(
            "Data Analyst Intern",
            jd="Master's degree required in statistics or related field. Internship program for early-career professionals."
        ))
        assert r["is_relevant"] == 0
        assert r["filter_reason"] == "requires_completed_degree"

    def test_not_internship_drops_full_time(self):
        # Title passes "analyst" include, but JD has zero internship keywords.
        r = apply_filter(_row(
            "Junior Analyst",
            jd="Permanent full-time position. Hybrid working. Competitive salary."
        ))
        assert r["is_relevant"] == 0
        assert r["filter_reason"] == "not_internship"

    def test_not_internship_passes_when_keyword_present(self):
        r = apply_filter(_row(
            "Junior Analyst",
            jd="6-month placement opportunity for current students. Hybrid working."
        ))
        assert r["is_relevant"] == 1

    def test_out_of_window_drops_january_start(self):
        r = apply_filter(_row(
            "Software Engineer Intern",
            jd="Internship starting January 2026. Full JD here."
        ))
        assert r["is_relevant"] == 0
        assert r["filter_reason"].startswith("out_of_window:")

    def test_out_of_window_drops_late_2026_start(self):
        r = apply_filter(_row(
            "Software Engineer Intern",
            jd="Programme starts November 2026 for selected applicants."
        ))
        assert r["is_relevant"] == 0
        assert r["filter_reason"].startswith("out_of_window:")

    def test_out_of_window_keeps_in_range(self):
        r = apply_filter(_row(
            "Software Engineer Intern",
            jd="Start date: June 2026. 10-week internship in Hong Kong."
        ))
        assert r["is_relevant"] == 1

    def test_out_of_window_keeps_unspecified(self):
        # No parseable start_date → keep.
        r = apply_filter(_row(
            "Software Engineer Intern",
            jd="Hiring summer interns. Tech stack: Python, React. Submit your CV."
        ))
        assert r["is_relevant"] == 1

    def test_excluded_industry_drops_mdrt(self):
        r = apply_filter(_row(
            "Junior Analyst",
            jd="Join our MDRT-qualifying insurance agency. Internship for ambitious students."
        ))
        assert r["is_relevant"] == 0
        assert r["filter_reason"].startswith("excluded_industry:")

    def test_excluded_industry_drops_mlm(self):
        r = apply_filter(_row(
            "Marketing Intern",
            jd="Network marketing opportunity. Build your downline. Internship pay structure."
        ))
        # Title doesn't match include, so it short-circuits before hard filters.
        # Use an include-matching title to exercise the excluded_industry path.
        r2 = apply_filter(_row(
            "Junior Analyst",
            jd="Network marketing opportunity. Build your downline. Internship pay structure."
        ))
        assert r2["is_relevant"] == 0
        assert r2["filter_reason"].startswith("excluded_industry:")

    def test_excluded_industry_drops_recruiting_agency(self):
        r = apply_filter(_row(
            "Junior Analyst",
            jd="We are a recruitment agency placing interns at HK firms. Apply now."
        ))
        assert r["is_relevant"] == 0
        assert r["filter_reason"].startswith("excluded_industry:")
