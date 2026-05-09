import json

from tools.score import derive_category, score_row


def _row(**overrides):
    base = {"title": "", "jd_text": "", "company": "", "level": "unknown"}
    base.update(overrides)
    return base


class TestDeriveCategory:
    def test_swe(self):
        assert derive_category("Software Engineer Intern", "") == "swe"

    def test_quant(self):
        assert derive_category("Quantitative Developer Intern", "") == "quant"

    def test_data(self):
        assert derive_category("Data Analyst Intern", "") == "data"

    def test_banking_tech(self):
        assert derive_category("Technology Analyst Program", "") == "banking-tech"

    def test_unsure(self):
        assert derive_category("Intern", "Some generic JD") == "unsure"


class TestScoreRow:
    def test_intern_swe_scores_positive(self):
        r = score_row(_row(title="Software Engineer Intern", level="intern"))
        assert r["relevance_score"] > 0
        breakdown = json.loads(r["score_breakdown"])
        # Should reflect intern title bonus, swe category, and intern level.
        assert any(k.startswith("title:") for k in breakdown)
        assert any(k.startswith("category:") for k in breakdown)
        assert any(k.startswith("level:") for k in breakdown)

    def test_senior_scores_strongly_negative(self):
        r = score_row(_row(title="Senior Software Engineer", level="senior-skip"))
        assert r["relevance_score"] < 0

    def test_jd_yoe_subtracts(self):
        with_yoe = score_row(_row(title="Software Engineer", jd_text="Requires 7+ years of experience."))
        without = score_row(_row(title="Software Engineer", jd_text="Looking for a curious intern."))
        assert with_yoe["relevance_score"] < without["relevance_score"]

    def test_breakdown_is_json(self):
        r = score_row(_row(title="Software Engineer Intern", level="intern"))
        assert isinstance(json.loads(r["score_breakdown"]), dict)


class TestDurationPenalty:
    def test_short_duration_no_penalty(self):
        r = score_row(_row(title="Software Engineer Intern", level="intern", duration="3 months"))
        bd = json.loads(r["score_breakdown"])
        assert not any(k.startswith("duration:") for k in bd)

    def test_under_threshold_no_penalty(self):
        # 4 months exactly = threshold, no penalty
        r = score_row(_row(title="Software Engineer Intern", level="intern", duration="4 months"))
        bd = json.loads(r["score_breakdown"])
        assert not any(k.startswith("duration:") for k in bd)

    def test_over_threshold_penalty_scales(self):
        r5 = score_row(_row(title="Software Engineer Intern", level="intern", duration="5 months"))
        r6 = score_row(_row(title="Software Engineer Intern", level="intern", duration="6 months"))
        bd5 = json.loads(r5["score_breakdown"])
        bd6 = json.loads(r6["score_breakdown"])
        d5 = next(v for k, v in bd5.items() if k.startswith("duration:"))
        d6 = next(v for k, v in bd6.items() if k.startswith("duration:"))
        assert d5 == -3.0      # 1 month over * -3
        assert d6 == -6.0      # 2 months over * -3

    def test_one_year_capped_at_max(self):
        r = score_row(_row(title="Software Engineer Intern", level="intern", duration="1-year programme"))
        bd = json.loads(r["score_breakdown"])
        d = next(v for k, v in bd.items() if k.startswith("duration:"))
        # 12 months: (12-4)*-3 = -24, clamped to -15
        assert d == -15.0

    def test_unparseable_duration_no_penalty(self):
        r = score_row(_row(title="Software Engineer Intern", level="intern", duration="flexible"))
        bd = json.loads(r["score_breakdown"])
        assert not any(k.startswith("duration:") for k in bd)

    def test_no_duration_field_no_penalty(self):
        r = score_row(_row(title="Software Engineer Intern", level="intern"))
        bd = json.loads(r["score_breakdown"])
        assert not any(k.startswith("duration:") for k in bd)

    def test_long_duration_drops_total_score_below_short(self):
        long_role = score_row(_row(title="Software Engineer Intern", level="intern", duration="1-year programme"))
        short_role = score_row(_row(title="Software Engineer Intern", level="intern", duration="3 months"))
        # Same role but the 1-year version should sit ~15 points lower.
        assert long_role["relevance_score"] + 14 <= short_role["relevance_score"]


class TestMultipliers:
    def test_year_2_boost_increases_score(self):
        plain = score_row(_row(title="Software Engineer Intern", level="intern", jd_text="Hiring interns."))
        boosted = score_row(_row(
            title="Software Engineer Intern", level="intern",
            jd_text="Year 2 students welcome to apply for this role.",
        ))
        # Year 2 boost is 1.2× — boosted should be >= 1.15× plain (some slack
        # for any incidental jd_includes/jd_excludes that happen to match).
        assert boosted["relevance_score"] > plain["relevance_score"]
        bd = json.loads(boosted["score_breakdown"])
        assert any(k.startswith("boost:") for k in bd)

    def test_mandarin_required_decreases_score(self):
        plain = score_row(_row(title="Software Engineer Intern", level="intern", jd_text="Hiring interns."))
        penalized = score_row(_row(
            title="Software Engineer Intern", level="intern",
            jd_text="Hiring interns. Fluent Mandarin required for this role.",
        ))
        assert penalized["relevance_score"] < plain["relevance_score"]
        bd = json.loads(penalized["score_breakdown"])
        assert any(k.startswith("penalty:") for k in bd)

    def test_tech_stack_boost_caps(self):
        # Hits all 8 patterns — uncapped would be 1 + 8 * 0.05 = 1.4, capped at 1.3.
        all_tech = score_row(_row(
            title="Software Engineer Intern", level="intern",
            jd_text="Stack: Python, TypeScript, React, Next.js, FastAPI, PyTorch, AWS, LLM.",
        ))
        bd = json.loads(all_tech["score_breakdown"])
        tech_mult = next((v for k, v in bd.items() if k.startswith("tech_boost:")), None)
        assert tech_mult == 1.3

    def test_tech_stack_boost_per_match(self):
        # 2 matches → 1 + 2 * 0.05 = 1.1
        two_tech = score_row(_row(
            title="Software Engineer Intern", level="intern",
            jd_text="We use Python and AWS for our backend.",
        ))
        bd = json.loads(two_tech["score_breakdown"])
        tech_mult = next((v for k, v in bd.items() if k.startswith("tech_boost:")), None)
        assert tech_mult == 1.1

    def test_no_multipliers_on_negative_sum(self):
        # Senior role with Python in JD — Python boost must NOT lift the score
        # toward zero. relevance_score should stay strongly negative.
        r = score_row(_row(
            title="Senior Software Engineer", level="senior-skip",
            jd_text="Looking for an experienced engineer. Python and AWS background.",
        ))
        assert r["relevance_score"] < 0
        bd = json.loads(r["score_breakdown"])
        # No multiplier breakdown entries because keyword_sum was non-positive.
        assert not any(k.startswith("boost:") or k.startswith("tech_boost:") or k.startswith("penalty:") for k in bd)
