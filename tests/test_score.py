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
