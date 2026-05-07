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
