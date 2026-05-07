import sqlite3
from pathlib import Path

from tools import db
from tools.normalize import normalize_row


def _make_db(tmp_path):
    p = tmp_path / "jobs.db"
    db.migrate(p)
    return db.connect(p)


def _raw(**overrides):
    base = {
        "title": "Software Engineer Intern",
        "company": "Jane Street",
        "location": "Hong Kong",
        "application_url": "https://example.com/job/1",
        "jd_text": "Hiring interns. Python.",
        "source": "greenhouse",
    }
    base.update(overrides)
    return base


class TestMigrate:
    def test_creates_tables(self, tmp_path):
        p = tmp_path / "jobs.db"
        db.migrate(p)
        with sqlite3.connect(p) as c:
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"jobs", "scraper_runs", "schema_version"}.issubset(tables)

    def test_idempotent(self, tmp_path):
        p = tmp_path / "jobs.db"
        db.migrate(p)
        db.migrate(p)  # second call must not fail


class TestUpsert:
    def test_insert_then_unchanged(self, tmp_path):
        conn = _make_db(tmp_path)
        row = normalize_row(_raw())
        assert db.upsert_job(conn, row) == "new"
        # Re-upsert the exact same row -> unchanged
        row2 = normalize_row(_raw())
        assert db.upsert_job(conn, row2) == "unchanged"
        n = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        assert n == 1

    def test_jd_change_marks_updated(self, tmp_path):
        conn = _make_db(tmp_path)
        db.upsert_job(conn, normalize_row(_raw()))
        result = db.upsert_job(conn, normalize_row(_raw(jd_text="Different JD content here.")))
        assert result == "updated"
        # last_seen and jd_updated_at should be set
        row = conn.execute("SELECT last_seen_date, jd_updated_at FROM jobs").fetchone()
        assert row["last_seen_date"]
        assert row["jd_updated_at"]

    def test_different_company_is_separate_row(self, tmp_path):
        conn = _make_db(tmp_path)
        db.upsert_job(conn, normalize_row(_raw()))
        db.upsert_job(conn, normalize_row(_raw(company="Optiver")))
        n = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        assert n == 2


class TestRunRecording:
    def test_start_and_finish(self, tmp_path):
        conn = _make_db(tmp_path)
        run_id = db.start_run(conn, "jobsdb")
        db.finish_run(
            conn, run_id,
            jobs_found=10, jobs_new=7, jobs_updated=2, jobs_unchanged=1,
            errors=0, last_error=None, status="success",
        )
        row = conn.execute("SELECT * FROM scraper_runs WHERE id=?", (run_id,)).fetchone()
        assert row["status"] == "success"
        assert row["jobs_new"] == 7
        assert row["duration_s"] is not None
