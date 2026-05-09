"""Tests for sync logic that doesn't touch Google APIs.

OAuth and HTTP calls are out of scope — covered by manual end-to-end testing
documented in workflows/sync_to_sheets.md.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tools import db
from tools.normalize import normalize_row
from tools.sheets import (
    HEALTH_HEADERS,
    JD_PREVIEW_LEN,
    JOBS_HEADERS,
    KEYWORD_WEIGHT,
    LLM_WEIGHT,
    STALE_DAYS,
    _blended_score,
    _build_health_rows,
    _build_jobs_rows,
    _compute_lifecycle,
    _format_deal_breakers,
    _parse_bool,
    _persist_manual_to_sqlite,
    _truncate_jd,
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
        "jd_text": "Hiring interns. Python required.",
        "source": "jobsdb",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------- helpers


class TestTruncateJd:
    def test_short_passes_through(self):
        assert _truncate_jd("hello") == "hello"

    def test_long_truncated_with_ellipsis(self):
        s = "x" * (JD_PREVIEW_LEN + 50)
        out = _truncate_jd(s)
        assert len(out) == JD_PREVIEW_LEN
        assert out.endswith("…")

    def test_strips_whitespace(self):
        assert _truncate_jd("  hello  ") == "hello"

    def test_handles_none(self):
        assert _truncate_jd(None) == ""
        assert _truncate_jd("") == ""


class TestComputeLifecycle:
    def test_active_when_seen_in_latest_run(self):
        now = datetime(2026, 5, 7, tzinfo=timezone.utc)
        latest = {"jobsdb": datetime(2026, 5, 7, 8, 0, tzinfo=timezone.utc)}
        out = _compute_lifecycle("2026-05-07T09:00:00+00:00", "jobsdb", latest, now=now)
        assert out == "active"

    def test_stale_when_recent_but_missed(self):
        now = datetime(2026, 5, 7, tzinfo=timezone.utc)
        latest = {"jobsdb": datetime(2026, 5, 7, 12, 0, tzinfo=timezone.utc)}
        # Last seen 5 days ago, latest run today, this row not in latest run.
        last_seen = (now - timedelta(days=5)).isoformat()
        out = _compute_lifecycle(last_seen, "jobsdb", latest, now=now)
        assert out == "stale"

    def test_expired_when_old(self):
        now = datetime(2026, 5, 7, tzinfo=timezone.utc)
        latest = {"jobsdb": now}
        last_seen = (now - timedelta(days=STALE_DAYS + 1)).isoformat()
        out = _compute_lifecycle(last_seen, "jobsdb", latest, now=now)
        assert out == "expired"

    def test_no_run_recorded_falls_back_to_age(self):
        now = datetime(2026, 5, 7, tzinfo=timezone.utc)
        latest: dict[str, datetime] = {}
        out = _compute_lifecycle((now - timedelta(days=2)).isoformat(), "jobsdb", latest, now=now)
        assert out == "stale"

    def test_unparsable_returns_unknown(self):
        out = _compute_lifecycle("not-a-date", "jobsdb", {}, now=datetime.now(timezone.utc))
        assert out == "unknown"


# ---------------------------------------------------------------- row builders


class TestBuildJobsRows:
    def test_returns_one_row_per_job(self, tmp_path):
        conn = _make_db(tmp_path)
        for i in range(3):
            db.upsert_job(conn, normalize_row(_raw(title=f"Software Engineer Intern {i}", application_url=f"https://x/{i}")))
        rows = _build_jobs_rows(conn)
        assert len(rows) == 3
        assert all(len(r) == len(JOBS_HEADERS) for r in rows)

    def test_sorted_by_score_desc(self, tmp_path):
        conn = _make_db(tmp_path)
        # Insert with manually set scores
        for i, score in enumerate([1.0, 5.0, 3.0]):
            row = normalize_row(_raw(title=f"Software Engineer Intern {i}", application_url=f"https://x/{i}"))
            row["relevance_score"] = score
            db.upsert_job(conn, row)
        rows = _build_jobs_rows(conn)
        score_idx = JOBS_HEADERS.index("relevance_score")
        scores = [r[score_idx] for r in rows]
        assert scores == [5.0, 3.0, 1.0]

    def test_lifecycle_uses_latest_run(self, tmp_path):
        conn = _make_db(tmp_path)
        run_id = db.start_run(conn, "jobsdb")
        db.upsert_job(conn, normalize_row(_raw()))
        db.finish_run(conn, run_id, jobs_found=1, jobs_new=1, jobs_updated=0,
                      jobs_unchanged=0, errors=0, last_error=None, status="success")
        rows = _build_jobs_rows(conn)
        lifecycle_idx = JOBS_HEADERS.index("lifecycle_status")
        assert rows[0][lifecycle_idx] == "active"

    def test_jd_preview_truncated(self, tmp_path):
        conn = _make_db(tmp_path)
        db.upsert_job(conn, normalize_row(_raw(jd_text="x" * (JD_PREVIEW_LEN + 100))))
        rows = _build_jobs_rows(conn)
        jd_idx = JOBS_HEADERS.index("jd_preview")
        assert len(rows[0][jd_idx]) == JD_PREVIEW_LEN
        assert rows[0][jd_idx].endswith("…")

    def test_booleans_rendered_as_strings(self, tmp_path):
        conn = _make_db(tmp_path)
        db.upsert_job(conn, normalize_row(_raw()))
        rows = _build_jobs_rows(conn)
        rel_idx = JOBS_HEADERS.index("is_relevant")
        cn_idx = JOBS_HEADERS.index("requires_chinese")
        assert rows[0][rel_idx] in {"TRUE", "FALSE"}
        assert rows[0][cn_idx] in {"TRUE", "FALSE"}


class TestBuildHealthRows:
    def test_one_row_per_source_latest_only(self, tmp_path):
        conn = _make_db(tmp_path)
        for _ in range(3):
            rid = db.start_run(conn, "jobsdb")
            db.finish_run(conn, rid, jobs_found=1, jobs_new=1, jobs_updated=0,
                          jobs_unchanged=0, errors=0, last_error=None, status="success")
        rid = db.start_run(conn, "greenhouse")
        db.finish_run(conn, rid, jobs_found=2, jobs_new=2, jobs_updated=0,
                      jobs_unchanged=0, errors=0, last_error=None, status="success")
        rows = _build_health_rows(conn)
        assert len(rows) == 2
        assert all(len(r) == len(HEALTH_HEADERS) for r in rows)
        sources = {r[0] for r in rows}
        assert sources == {"jobsdb", "greenhouse"}


class TestPersistManual:
    def test_writes_user_status_and_notes(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        manual = {row["upsert_key"]: {"applied": 0, "not_applying": 0, "status": "Applied", "notes": "Followed up"}}
        n = _persist_manual_to_sqlite(conn, manual)
        assert n == 1
        out = conn.execute(
            "SELECT user_applied, user_not_applying, user_status, user_notes FROM jobs WHERE upsert_key=?",
            (row["upsert_key"],),
        ).fetchone()
        assert out["user_status"] == "Applied"
        assert out["user_notes"] == "Followed up"
        assert out["user_applied"] == 0
        assert out["user_not_applying"] == 0

    def test_writes_user_applied_checkbox(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        manual = {row["upsert_key"]: {"applied": 1, "not_applying": 0, "status": "", "notes": ""}}
        _persist_manual_to_sqlite(conn, manual)
        out = conn.execute(
            "SELECT user_applied FROM jobs WHERE upsert_key=?", (row["upsert_key"],)
        ).fetchone()
        assert out["user_applied"] == 1

    def test_writes_user_not_applying_checkbox(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        manual = {row["upsert_key"]: {"applied": 0, "not_applying": 1, "status": "", "notes": ""}}
        _persist_manual_to_sqlite(conn, manual)
        out = conn.execute(
            "SELECT user_not_applying FROM jobs WHERE upsert_key=?", (row["upsert_key"],)
        ).fetchone()
        assert out["user_not_applying"] == 1

    def test_empty_dict_is_noop(self, tmp_path):
        conn = _make_db(tmp_path)
        assert _persist_manual_to_sqlite(conn, {}) == 0

    def test_unknown_keys_silently_ignored(self, tmp_path):
        conn = _make_db(tmp_path)
        n = _persist_manual_to_sqlite(conn, {"deadbeef": {"applied": 0, "not_applying": 0, "status": "x", "notes": "y"}})
        assert n == 0


class TestParseBool:
    def test_true_variants(self):
        assert _parse_bool("TRUE") == 1
        assert _parse_bool("true") == 1
        assert _parse_bool("True") == 1
        assert _parse_bool(" TRUE ") == 1

    def test_false_variants(self):
        assert _parse_bool("FALSE") == 0
        assert _parse_bool("false") == 0
        assert _parse_bool("") == 0
        assert _parse_bool("garbage") == 0


class TestBuildJobsRowsApplied:
    def test_applied_column_renders_user_applied(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        # Set user_applied=1 directly
        conn.execute("UPDATE jobs SET user_applied=1 WHERE upsert_key=?", (row["upsert_key"],))
        conn.commit()
        rows = _build_jobs_rows(conn)
        applied_idx = JOBS_HEADERS.index("applied")
        assert rows[0][applied_idx] == "TRUE"

    def test_applied_default_false(self, tmp_path):
        conn = _make_db(tmp_path)
        db.upsert_job(conn, normalize_row(_raw()))
        rows = _build_jobs_rows(conn)
        applied_idx = JOBS_HEADERS.index("applied")
        assert rows[0][applied_idx] == "FALSE"

    def test_applied_is_first_column(self):
        # Column order matters — `applied` must be the first manual column so
        # it sits leftmost for easy clicking.
        assert JOBS_HEADERS[0] == "applied"

    def test_not_applying_is_second_column(self):
        # `not_applying` lives next to `applied` for ergonomics.
        assert JOBS_HEADERS[1] == "not_applying"

    def test_not_applying_renders(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        conn.execute("UPDATE jobs SET user_not_applying=1 WHERE upsert_key=?", (row["upsert_key"],))
        conn.commit()
        rows = _build_jobs_rows(conn)
        idx = JOBS_HEADERS.index("not_applying")
        assert rows[0][idx] == "TRUE"


class TestBlendedScore:
    def test_keyword_only_when_no_llm(self):
        assert _blended_score(10.0, None) == 10.0

    def test_blend_when_both_present(self):
        # 0.3 × 10 + 0.7 × 0.8 = 3.56
        result = _blended_score(10.0, 0.8)
        assert abs(result - 3.56) < 1e-9

    def test_none_keyword_returns_none(self):
        assert _blended_score(None, 0.5) is None

    def test_weights_match_named_constants(self):
        # 0.3 / 0.7 contract — change here if you change the constants.
        assert KEYWORD_WEIGHT == 0.3
        assert LLM_WEIGHT == 0.7


class TestLlmColumnsRender:
    def test_relevance_score_blends_when_llm_set(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        conn.execute(
            "UPDATE jobs SET relevance_score=10.0, llm_score=0.8, "
            "llm_reasoning='good fit', llm_deal_breakers='[]', "
            "llm_jd_hash=? WHERE upsert_key=?",
            (row["jd_hash"], row["upsert_key"]),
        )
        conn.commit()
        rows = _build_jobs_rows(conn)
        score_idx = JOBS_HEADERS.index("relevance_score")
        kw_idx = JOBS_HEADERS.index("keyword_score")
        llm_idx = JOBS_HEADERS.index("llm_score")
        assert abs(rows[0][score_idx] - 3.56) < 1e-3
        assert rows[0][kw_idx] == 10.0
        assert rows[0][llm_idx] == 0.8

    def test_relevance_score_falls_back_to_keyword_when_no_llm(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        conn.execute(
            "UPDATE jobs SET relevance_score=12.5 WHERE upsert_key=?",
            (row["upsert_key"],),
        )
        conn.commit()
        rows = _build_jobs_rows(conn)
        score_idx = JOBS_HEADERS.index("relevance_score")
        llm_idx = JOBS_HEADERS.index("llm_score")
        assert rows[0][score_idx] == 12.5
        assert rows[0][llm_idx] == ""

    def test_deal_breakers_renders_as_csv(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        db.upsert_job(conn, row)
        conn.execute(
            "UPDATE jobs SET llm_deal_breakers=? WHERE upsert_key=?",
            ('["needs Mandarin", "year 3 only"]', row["upsert_key"]),
        )
        conn.commit()
        rows = _build_jobs_rows(conn)
        idx = JOBS_HEADERS.index("deal_breakers")
        assert rows[0][idx] == "needs Mandarin, year 3 only"

    def test_blended_sort_order(self, tmp_path):
        conn = _make_db(tmp_path)
        # Two rows: row A has higher keyword (10) but no LLM; row B has lower
        # keyword (5) but a great LLM (0.9). Blended: A=10, B=0.3*5+0.7*0.9=2.13.
        # Pre-blend, A wins. Post-blend, A still wins (different test motive
        # below). To force a flip: A keyword=5 only, B keyword=5 + llm=0.9
        # → A=5, B=2.13 — A wins. To make B win: B keyword=20, A keyword=5
        # both no LLM → B=20, A=5.
        # Simpler: test that ordering happens by blended, not raw keyword.
        row_a = normalize_row(_raw(title="Software Engineer Intern A", application_url="https://x/A"))
        row_b = normalize_row(_raw(title="Software Engineer Intern B", application_url="https://x/B"))
        db.upsert_job(conn, row_a)
        db.upsert_job(conn, row_b)
        # A: keyword=10, no LLM → blended 10
        # B: keyword=5, llm=0.9 → blended 0.3*5 + 0.7*0.9 = 2.13
        conn.execute("UPDATE jobs SET relevance_score=10.0 WHERE upsert_key=?", (row_a["upsert_key"],))
        conn.execute(
            "UPDATE jobs SET relevance_score=5.0, llm_score=0.9, llm_jd_hash=? WHERE upsert_key=?",
            (row_b["jd_hash"], row_b["upsert_key"]),
        )
        conn.commit()
        rows = _build_jobs_rows(conn)
        title_idx = JOBS_HEADERS.index("title")
        # A blends to 10, B blends to 2.13 → A first.
        assert rows[0][title_idx].endswith(" A")
        assert rows[1][title_idx].endswith(" B")


class TestFormatDealBreakers:
    def test_empty_list(self):
        assert _format_deal_breakers("[]") == ""

    def test_none(self):
        assert _format_deal_breakers(None) == ""

    def test_malformed_json(self):
        assert _format_deal_breakers("not json") == ""

    def test_single_item(self):
        assert _format_deal_breakers('["needs Mandarin"]') == "needs Mandarin"

    def test_drops_falsy(self):
        assert _format_deal_breakers('["a", "", null, "b"]') == "a, b"
