"""Normalization helpers for scraped rows.

The canonical row shape (returned by `normalize_row`) is what gets passed to
`db.upsert_job`. Every scraper produces dicts compatible with `RawRow`; this
module enriches them with `title_normalized`, `upsert_key`, `jd_hash`,
`scraped_date`, and parsed dates / salary.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Any, TypedDict

# ----- title / location normalization -----

_PUNCT_RE = re.compile(r"[^a-z0-9\s]")
_WS_RE = re.compile(r"\s+")
_LEVEL_NOISE_TITLE = re.compile(
    r"\b("
    r"intern(ship)?|summer|graduate|new\s*grad(uate)?|junior|sr\.?|senior|lead|principal|"
    r"202[4-9]|hk|hong\s*kong|m/?f|f/?m"
    r")\b",
    re.IGNORECASE,
)


def normalize_title(title: str) -> str:
    """Lowercase, strip punctuation/whitespace, drop level/year noise.

    Used to build the upsert key so that "Software Engineer Intern (2026)" and
    "Software Engineer - Intern" collapse to the same identity.
    """
    if not title:
        return ""
    t = unicodedata.normalize("NFKC", title).lower()
    t = _LEVEL_NOISE_TITLE.sub(" ", t)
    t = _PUNCT_RE.sub(" ", t)
    t = _WS_RE.sub(" ", t).strip()
    return t


def normalize_location(loc: str | None) -> str:
    if not loc:
        return ""
    l = unicodedata.normalize("NFKC", loc).lower()
    l = _PUNCT_RE.sub(" ", l)
    l = _WS_RE.sub(" ", l).strip()
    # Collapse common HK variants so dedup works across sources.
    if l in {"hong kong sar", "hong kong s a r", "hk", "hong kong china", "hong kong"}:
        return "hong kong"
    return l


def make_upsert_key(company: str, title_normalized: str, location: str) -> str:
    parts = "|".join([company.strip().lower(), title_normalized, normalize_location(location)])
    return hashlib.sha256(parts.encode("utf-8")).hexdigest()[:16]


def jd_hash(jd_text: str | None) -> str | None:
    if not jd_text:
        return None
    # Whitespace-insensitive: collapse runs of whitespace before hashing so
    # cosmetic JD edits don't trigger jd_updated_at bumps.
    cleaned = _WS_RE.sub(" ", jd_text.strip())
    return hashlib.md5(cleaned.encode("utf-8")).hexdigest()


# ----- date parsing -----

_RELATIVE_DATE_RE = re.compile(
    r"\b(\d+)\s*(minute|hour|day|week|month)s?\s*ago\b", re.IGNORECASE
)
_TODAY_RE = re.compile(r"\b(today|just posted|new)\b", re.IGNORECASE)
_YESTERDAY_RE = re.compile(r"\byesterday\b", re.IGNORECASE)
_ABS_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%d/%m/%Y",
)


def parse_posting_date(text: str | None, *, reference: date | None = None) -> tuple[date | None, bool]:
    """Parse a posting-date string. Returns (date, estimated).

    `estimated=True` if we could not parse anything and fell back to None
    (so the caller can default to scraped_date and mark `posting_date_estimated`).
    """
    if not text:
        return None, True
    s = text.strip()
    ref = reference or datetime.now(timezone.utc).date()

    if _TODAY_RE.search(s):
        return ref, False
    if _YESTERDAY_RE.search(s):
        return ref - timedelta(days=1), False

    m = _RELATIVE_DATE_RE.search(s)
    if m:
        n = int(m.group(1))
        unit = m.group(2).lower()
        days_back = {
            "minute": 0,
            "hour": 0,
            "day": n,
            "week": n * 7,
            "month": n * 30,
        }[unit]
        return ref - timedelta(days=days_back), False

    for fmt in _ABS_DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date(), False
        except ValueError:
            continue

    return None, True


# ----- salary parsing -----

_SALARY_RANGE_RE = re.compile(
    r"(HK\$|HKD|\$)\s*([\d,]+)\s*(?:-|–|to)\s*(HK\$|HKD|\$)?\s*([\d,]+)",
    re.IGNORECASE,
)
_SALARY_SINGLE_RE = re.compile(r"(HK\$|HKD|\$)\s*([\d,]+)", re.IGNORECASE)


def parse_salary(text: str | None) -> tuple[int | None, int | None, str | None]:
    """Best-effort parse of an HKD salary range. Returns (min, max, currency).

    Returns (None, None, None) on no match — caller stores raw_salary_text regardless.
    """
    if not text:
        return None, None, None
    m = _SALARY_RANGE_RE.search(text)
    if m:
        lo = int(m.group(2).replace(",", ""))
        hi = int(m.group(4).replace(",", ""))
        return lo, hi, "HKD"
    m = _SALARY_SINGLE_RE.search(text)
    if m:
        v = int(m.group(2).replace(",", ""))
        return v, v, "HKD"
    return None, None, None


# ----- the public entry point -----


class RawRow(TypedDict, total=False):
    """What scrapers produce. Most fields optional; `title`, `company`, `application_url`, `source` required."""
    title: str
    company: str
    location: str
    application_url: str
    jd_text: str
    source: str
    posting_date_text: str
    raw_salary_text: str
    deadline_text: str


def normalize_row(raw: RawRow, *, scraped_at: datetime | None = None) -> dict[str, Any]:
    """Take a scraper's raw dict and return a canonical row ready for `db.upsert_job`.

    Does NOT compute is_relevant/filter_reason/relevance_score/level/category — those
    are added by `tools.filter`, `tools.score`, and `tools.level` respectively.
    """
    for required in ("title", "company", "source"):
        if not raw.get(required):
            raise ValueError(f"normalize_row missing {required!r}")

    title = raw["title"].strip()
    company = raw["company"].strip()
    title_norm = normalize_title(title)
    if not title_norm:
        # Fallback so upsert_key isn't empty for unusually-shaped titles.
        title_norm = re.sub(r"\s+", " ", title.lower()).strip()
    location_raw = (raw.get("location") or "").strip()

    posting_date, estimated = parse_posting_date(raw.get("posting_date_text"))
    scraped_iso = (scraped_at or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    if posting_date is None:
        posting_iso = scraped_iso[:10]
        estimated = True
    else:
        posting_iso = posting_date.isoformat()

    raw_salary = raw.get("raw_salary_text")
    smin, smax, scur = parse_salary(raw_salary)

    jd = raw.get("jd_text") or ""
    return {
        "company": company,
        "title": title,
        "title_normalized": title_norm,
        "location": location_raw,
        "upsert_key": make_upsert_key(company, title_norm, location_raw),
        "application_url": raw.get("application_url"),
        "jd_text": jd,
        "jd_hash": jd_hash(jd),
        "source": raw["source"],
        "posting_date": posting_iso,
        "posting_date_estimated": 1 if estimated else 0,
        "scraped_date": scraped_iso,
        "raw_salary_text": raw_salary,
        "salary_min": smin,
        "salary_max": smax,
        "salary_currency": scur,
        "deadline": raw.get("deadline_text"),  # parsed downstream if needed
        # filled in by filter/score/level layers
        "category": None,
        "level": None,
        "requires_chinese": 0,
        "is_relevant": 1,
        "filter_reason": None,
        "relevance_score": None,
        "score_breakdown": None,
    }
