"""Tests for the LLM rerank module.

These tests do NOT hit the network — `_call_llm` is injected via the
`call_llm=` kwarg, so the Anthropic / OpenAI SDKs are never reached.
"""

from __future__ import annotations

import json
from typing import Any

from tools import db
from tools.normalize import normalize_row
from tools.llm_rerank import (
    DEFAULT_LLM_RESULT,
    _build_prompt,
    _estimated_cost_usd,
    _parse_response,
    rerank,
)


def _make_db(tmp_path):
    p = tmp_path / "jobs.db"
    db.migrate(p)
    return db.connect(p)


def _raw(**overrides):
    base = {
        "title": "Software Engineer Intern",
        "company": "Acme",
        "location": "Hong Kong",
        "application_url": "https://example.com/job/1",
        "jd_text": "Hiring interns. Python, React, AWS.",
        "source": "jobsdb",
    }
    base.update(overrides)
    return base


def _fake_call(raw_text: str, *, in_tokens: int = 1000, out_tokens: int = 200):
    """Build a fake _call_llm function that returns a fixed response."""
    calls = []

    def call(system: str, user: str) -> tuple[str, dict]:
        calls.append({"system": system, "user": user})
        return raw_text, {
            "provider": "anthropic", "model": "claude-haiku-4-5-20251001",
            "input_tokens": in_tokens, "output_tokens": out_tokens,
        }

    call.calls = calls  # type: ignore[attr-defined]
    return call


_GOOD_RESPONSE = json.dumps({
    "landability_score": 0.62,
    "year_fit": "ok",
    "tech_fit": "great",
    "language_fit": "great",
    "industry_fit": "ok",
    "reasoning": "Year-2 with relevant tech stack; HK-based; mid-tier landable.",
    "deal_breakers": [],
})


# ---------------------------------------------------------- _parse_response


class TestParseResponse:
    def test_valid_json(self):
        out = _parse_response(_GOOD_RESPONSE)
        assert out["landability_score"] == 0.62
        assert out["tech_fit"] == "great"
        assert out["reasoning"].startswith("Year-2")
        assert out["deal_breakers"] == []

    def test_malformed_returns_default(self):
        out = _parse_response("not a json blob, sorry")
        assert out["landability_score"] == 0.0
        assert out["reasoning"] == "llm_parse_error"

    def test_extracts_json_from_prose(self):
        out = _parse_response(
            "Sure, here's the assessment:\n"
            + _GOOD_RESPONSE
            + "\nLet me know if you want more detail."
        )
        assert out["landability_score"] == 0.62

    def test_clamps_score_to_unit_interval(self):
        out = _parse_response(json.dumps({"landability_score": 1.7}))
        assert out["landability_score"] == 1.0
        out = _parse_response(json.dumps({"landability_score": -0.3}))
        assert out["landability_score"] == 0.0

    def test_rejects_unknown_fit_value(self):
        out = _parse_response(json.dumps({"year_fit": "amazing"}))
        # Falls back to default ("bad") for unknown enums.
        assert out["year_fit"] == "bad"

    def test_empty_string_returns_default(self):
        out = _parse_response("")
        assert out == DEFAULT_LLM_RESULT


# ---------------------------------------------------------- _build_prompt


class TestBuildPrompt:
    def test_system_includes_candidate(self):
        candidate = {"name": "Adam", "year": 2}
        row = {"title": "T", "company": "C", "jd_text": "JD"}
        system, user = _build_prompt(candidate, row)
        assert "Adam" in system
        assert "JSON" in system

    def test_user_truncates_jd(self):
        candidate = {"name": "Adam"}
        row = {"title": "T", "company": "C", "jd_text": "x" * 50_000}
        _, user = _build_prompt(candidate, row)
        assert len(user) < 10_000   # truncated to ~6 KB + envelope

    def test_user_lists_extracted_fields(self):
        candidate = {"name": "Adam"}
        row = {
            "title": "SWE Intern", "company": "Acme",
            "deadline": "30 June 2026", "duration": "10 weeks",
            "start_date": "June 2026",
        }
        _, user = _build_prompt(candidate, row)
        assert "30 June 2026" in user
        assert "10 weeks" in user
        assert "June 2026" in user

    def test_resume_included_when_provided(self):
        candidate = {"name": "Adam"}
        row = {"title": "T", "company": "C", "jd_text": "JD"}
        system, _ = _build_prompt(candidate, row, resume="# My Resume\n\nShipped a PyTorch falsifier.")
        assert "Candidate resume:" in system
        assert "PyTorch falsifier" in system

    def test_resume_section_omitted_when_empty(self):
        candidate = {"name": "Adam"}
        row = {"title": "T", "company": "C", "jd_text": "JD"}
        system, _ = _build_prompt(candidate, row, resume="")
        assert "Candidate resume:" not in system


# ---------------------------------------------------------- caching


class TestCache:
    def test_skip_when_jd_hash_matches(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        # Pre-populate the LLM columns AS IF a previous rerank had run.
        conn.execute(
            """UPDATE jobs SET llm_score=0.5, llm_jd_hash=?, llm_reasoning='cached',
                   llm_year_fit='ok', llm_tech_fit='ok',
                   llm_language_fit='ok', llm_industry_fit='ok',
                   llm_deal_breakers='[]'
               WHERE upsert_key=?""",
            (row["jd_hash"], row["upsert_key"]),
        )
        conn.commit()

        rows = conn.execute("SELECT * FROM jobs WHERE upsert_key=?", (row["upsert_key"],)).fetchall()
        call = _fake_call(_GOOD_RESPONSE)
        stats = rerank(rows, top_n=10, conn=conn, call_llm=call,
                       candidate={"name": "Adam"}, resume="")
        assert stats["called"] == 0
        assert stats["cached"] == 1
        assert len(call.calls) == 0  # type: ignore[attr-defined]

    def test_invalidates_when_jd_hash_changes(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        # Pretend a stale rerank existed against a DIFFERENT jd_hash.
        conn.execute(
            """UPDATE jobs SET llm_score=0.5, llm_jd_hash='stale_hash',
                   llm_reasoning='old'
               WHERE upsert_key=?""",
            (row["upsert_key"],),
        )
        conn.commit()

        rows = conn.execute("SELECT * FROM jobs WHERE upsert_key=?", (row["upsert_key"],)).fetchall()
        call = _fake_call(_GOOD_RESPONSE)
        stats = rerank(rows, top_n=10, conn=conn, call_llm=call,
                       candidate={"name": "Adam"}, resume="")
        assert stats["called"] == 1
        assert stats["cached"] == 0
        # New result persisted.
        out = conn.execute(
            "SELECT llm_score, llm_jd_hash, llm_reasoning FROM jobs WHERE upsert_key=?",
            (row["upsert_key"],),
        ).fetchone()
        assert out["llm_score"] == 0.62
        assert out["llm_jd_hash"] == row["jd_hash"]


# ---------------------------------------------------------- rerank flow


class TestRerankFlow:
    def test_only_top_n_called(self, tmp_path):
        conn = _make_db(tmp_path)
        for i in range(10):
            db.upsert_job(conn, normalize_row(_raw(
                title=f"Software Engineer Intern {i}",
                application_url=f"https://x/{i}",
            )))
        rows = conn.execute("SELECT * FROM jobs").fetchall()
        call = _fake_call(_GOOD_RESPONSE)
        stats = rerank(rows, top_n=3, conn=conn, call_llm=call,
                       candidate={"name": "Adam"}, resume="")
        assert stats["called"] == 3
        assert len(call.calls) == 3  # type: ignore[attr-defined]

    def test_persists_all_columns(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        rows = conn.execute("SELECT * FROM jobs").fetchall()
        call = _fake_call(_GOOD_RESPONSE)
        rerank(rows, top_n=10, conn=conn, call_llm=call, candidate={"name": "Adam"}, resume="")
        out = conn.execute(
            """SELECT llm_score, llm_reasoning, llm_deal_breakers,
                      llm_year_fit, llm_tech_fit, llm_language_fit,
                      llm_industry_fit, llm_jd_hash
               FROM jobs WHERE upsert_key=?""",
            (row["upsert_key"],),
        ).fetchone()
        assert out["llm_score"] == 0.62
        assert out["llm_year_fit"] == "ok"
        assert out["llm_tech_fit"] == "great"
        assert out["llm_jd_hash"] == row["jd_hash"]
        assert json.loads(out["llm_deal_breakers"]) == []

    def test_parse_error_persists_default(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        rows = conn.execute("SELECT * FROM jobs").fetchall()
        call = _fake_call("totally not json")
        stats = rerank(rows, top_n=10, conn=conn, call_llm=call,
                       candidate={"name": "Adam"}, resume="")
        assert stats["called"] == 1
        assert stats["errors"] == 0   # parse error is NOT an error — we store defaults
        out = conn.execute(
            "SELECT llm_score, llm_reasoning FROM jobs WHERE upsert_key=?",
            (row["upsert_key"],),
        ).fetchone()
        assert out["llm_score"] == 0.0
        assert out["llm_reasoning"] == "llm_parse_error"

    def test_call_exception_counts_as_error(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        rows = conn.execute("SELECT * FROM jobs").fetchall()

        def boom(_s: str, _u: str) -> tuple[str, dict]:
            raise RuntimeError("network down")

        stats = rerank(rows, top_n=10, conn=conn, call_llm=boom,
                       candidate={"name": "Adam"}, resume="")
        assert stats["errors"] == 1
        # Row stays untouched.
        out = conn.execute(
            "SELECT llm_score FROM jobs WHERE upsert_key=?", (row["upsert_key"],)
        ).fetchone()
        assert out["llm_score"] is None

    def test_cost_telemetry_accumulates(self, tmp_path):
        conn = _make_db(tmp_path)
        for i in range(3):
            db.upsert_job(conn, normalize_row(_raw(
                title=f"Software Engineer Intern {i}", application_url=f"https://x/{i}"
            )))
        rows = conn.execute("SELECT * FROM jobs").fetchall()
        call = _fake_call(_GOOD_RESPONSE, in_tokens=2000, out_tokens=200)
        stats = rerank(rows, top_n=10, conn=conn, call_llm=call,
                       candidate={"name": "Adam"}, resume="")
        # 3 calls × (2000 in × $1/M + 200 out × $5/M) = 3 × ($0.002 + $0.001) = $0.009
        assert abs(stats["cost_usd"] - 0.009) < 1e-6


# ---------------------------------------------------------- cost helper


class TestCostHelper:
    def test_anthropic_pricing(self):
        usage = {"provider": "anthropic", "input_tokens": 1_000_000, "output_tokens": 0}
        assert _estimated_cost_usd(usage) == 1.0

    def test_openai_pricing(self):
        usage = {"provider": "openai", "input_tokens": 1_000_000, "output_tokens": 0}
        assert abs(_estimated_cost_usd(usage) - 0.15) < 1e-6

    def test_unknown_provider_zero(self):
        assert _estimated_cost_usd({"provider": "rando"}) == 0.0
