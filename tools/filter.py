"""Apply config/filter.yaml to decide is_relevant + filter_reason + requires_chinese.

Loaded once and cached. Mutates the row dict in place and returns it.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "filter.yaml"


class FilterRules:
    def __init__(self, raw: dict[str, Any]) -> None:
        flags = re.IGNORECASE
        self.include_titles = [(p, re.compile(p, flags)) for p in raw.get("include_titles", [])]
        self.exclude_titles = [(p, re.compile(p, flags)) for p in raw.get("exclude_titles", [])]
        self.exclude_jd_yoe = [(p, re.compile(p, flags)) for p in raw.get("exclude_jd_yoe_patterns", [])]
        self.flag_chinese = [(p, re.compile(p, flags)) for p in raw.get("flag_chinese_required", [])]


@lru_cache(maxsize=1)
def load_rules(path: str | None = None) -> FilterRules:
    p = Path(path) if path else CONFIG_PATH
    with p.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return FilterRules(raw)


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

    row["is_relevant"] = 1
    row["filter_reason"] = None
    return row
