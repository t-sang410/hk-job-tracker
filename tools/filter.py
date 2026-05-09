"""Apply config/filter.yaml to decide is_relevant + filter_reason + requires_chinese.

Loaded once and cached. Mutates the row dict in place and returns it.
"""

from __future__ import annotations

import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "filter.yaml"

# Months for parsing start_date phrases like "June 2026" / "1 June 2026".
_MONTH_NAMES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    "january": 1, "february": 2, "march": 3, "april": 4, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12,
}
_ISO_DATE_RX = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_MONTH_DATE_RX = re.compile(
    r"(?:(\d{1,2})\s+)?([A-Za-z]+)\s+(\d{4})", re.IGNORECASE
)


def _parse_start_date(phrase: str | None) -> date | None:
    """Parse '2026-03-01', '1 June 2026', or 'June 2026' to a date. None on failure."""
    if not phrase:
        return None
    s = phrase.strip()
    if m := _ISO_DATE_RX.match(s):
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    if m := _MONTH_DATE_RX.search(s):
        month = _MONTH_NAMES.get(m.group(2)[:3].lower())
        if not month:
            return None
        day = int(m.group(1)) if m.group(1) else 1
        try:
            return date(int(m.group(3)), month, day)
        except ValueError:
            return None
    return None


class HardFilters:
    """Compiled patterns + dates for the hard_filters block."""

    def __init__(self, raw: dict[str, Any]) -> None:
        flags = re.IGNORECASE
        raw = raw or {}
        self.requires_experience = [
            (p, re.compile(p, flags)) for p in raw.get("requires_experience", [])
        ]
        self.requires_completed_degree = [
            (p, re.compile(p, flags)) for p in raw.get("requires_completed_degree", [])
        ]
        self.not_internship = [
            (p, re.compile(p, flags)) for p in raw.get("not_internship", [])
        ]
        self.excluded_industries = [
            (p, re.compile(p, flags)) for p in raw.get("excluded_industries", [])
        ]
        window = raw.get("out_of_window") or {}
        self.window_earliest = _parse_start_date(window.get("earliest"))
        self.window_latest = _parse_start_date(window.get("latest"))


class FilterRules:
    def __init__(self, raw: dict[str, Any]) -> None:
        flags = re.IGNORECASE
        self.include_titles = [(p, re.compile(p, flags)) for p in raw.get("include_titles", [])]
        self.exclude_titles = [(p, re.compile(p, flags)) for p in raw.get("exclude_titles", [])]
        self.exclude_jd_yoe = [(p, re.compile(p, flags)) for p in raw.get("exclude_jd_yoe_patterns", [])]
        self.flag_chinese = [(p, re.compile(p, flags)) for p in raw.get("flag_chinese_required", [])]
        self.hard = HardFilters(raw.get("hard_filters") or {})


@lru_cache(maxsize=1)
def load_rules(path: str | None = None) -> FilterRules:
    p = Path(path) if path else CONFIG_PATH
    with p.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return FilterRules(raw)


# Window of text scanned around a "X years of experience" match to decide
# whether the surrounding context is internship-related (carve-out).
_INTERN_CARVEOUT_WINDOW = 60
_INTERN_CARVEOUT_RX = re.compile(r"\bintern", re.IGNORECASE)


def _has_intern_context(haystack: str, start: int, end: int) -> bool:
    window = haystack[max(0, start - _INTERN_CARVEOUT_WINDOW) : min(len(haystack), end + _INTERN_CARVEOUT_WINDOW)]
    return bool(_INTERN_CARVEOUT_RX.search(window))


def _apply_hard_filters(row: dict[str, Any], hard: HardFilters) -> str | None:
    """Return a filter_reason string if any hard filter triggers, else None."""
    title = row.get("title") or ""
    jd = row.get("jd_text") or ""
    haystack = f"{title}\n{jd}"

    # 1. Requires experience — with internship carve-out. Scan the JD only,
    # not title+JD, so the title's "Intern" doesn't auto-suppress every match.
    for _p, rx in hard.requires_experience:
        for m in rx.finditer(jd):
            if not _has_intern_context(jd, m.start(), m.end()):
                return "requires_experience"

    # 2. Requires completed degree.
    for _p, rx in hard.requires_completed_degree:
        if rx.search(haystack):
            return "requires_completed_degree"

    # 3. Not an internship — drop if no whitelist keyword appears anywhere.
    if hard.not_internship:
        if not any(rx.search(haystack) for _p, rx in hard.not_internship):
            return "not_internship"

    # 4. Out-of-window start date. Only fires when start_date is parseable.
    if hard.window_earliest and hard.window_latest:
        # Lazy import to avoid circular: extractors imports nothing from filter.
        from tools.extractors import extract_start_date
        phrase = extract_start_date(title, jd)
        parsed = _parse_start_date(phrase)
        if parsed and (parsed < hard.window_earliest or parsed > hard.window_latest):
            return f"out_of_window:{phrase}"

    # 5. Excluded industries.
    for p, rx in hard.excluded_industries:
        if rx.search(haystack):
            return f"excluded_industry:{p}"

    return None


def apply_filter(row: dict[str, Any], rules: FilterRules | None = None) -> dict[str, Any]:
    """Set `is_relevant`, `filter_reason`, `requires_chinese` on the row."""
    rules = rules or load_rules()
    title = row.get("title") or ""
    jd = row.get("jd_text") or ""
    haystack = f"{title}\n{jd}"

    # Chinese-required flag (does not exclude).
    requires_chinese = any(rx.search(haystack) for _p, rx in rules.flag_chinese)
    row["requires_chinese"] = 1 if requires_chinese else 0

    # Title exclude? (Run BEFORE include so a senior/lead title with no include
    # match still reports the more informative `title_excluded:` reason.)
    title_excl = next((p for p, rx in rules.exclude_titles if rx.search(title)), None)
    if title_excl is not None:
        row["is_relevant"] = 0
        row["filter_reason"] = f"title_excluded:{title_excl}"
        return row

    # Title include?
    title_match = next((p for p, rx in rules.include_titles if rx.search(title)), None)
    if title_match is None:
        row["is_relevant"] = 0
        row["filter_reason"] = "title_not_in_includes"
        return row

    # JD YOE exclude?
    jd_excl = next((p for p, rx in rules.exclude_jd_yoe if rx.search(jd)), None)
    if jd_excl is not None:
        row["is_relevant"] = 0
        row["filter_reason"] = f"yoe_too_high:{jd_excl}"
        return row

    # Stage 1 hard filters (requires_experience, completed_degree, not_internship,
    # out_of_window, excluded_industries).
    hard_reason = _apply_hard_filters(row, rules.hard)
    if hard_reason is not None:
        row["is_relevant"] = 0
        row["filter_reason"] = hard_reason
        return row

    row["is_relevant"] = 1
    row["filter_reason"] = None
    return row
