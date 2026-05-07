"""Compute relevance_score + score_breakdown from config/relevance.yaml.

Categories are derived here from title+JD heuristics. Score is a plain sum of all
matching weights (no caps); negative scores are valid and useful for sorting.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "relevance.yaml"


class ScoreRules:
    def __init__(self, raw: dict[str, Any]) -> None:
        flags = re.IGNORECASE
        self.title_includes = [(p, re.compile(p, flags), w) for p, w in (raw.get("title_includes") or {}).items()]
        self.title_excludes = [(p, re.compile(p, flags), w) for p, w in (raw.get("title_excludes") or {}).items()]
        self.jd_includes = [(p, re.compile(p, flags), w) for p, w in (raw.get("jd_includes") or {}).items()]
        self.jd_excludes = [(p, re.compile(p, flags), w) for p, w in (raw.get("jd_excludes") or {}).items()]
        self.category_priority: dict[str, float] = raw.get("category_priority") or {}
        self.level_weights: dict[str, float] = raw.get("level_weights") or {}
        self.company_bonus: dict[str, float] = raw.get("company_bonus") or {}


@lru_cache(maxsize=1)
def load_rules(path: str | None = None) -> ScoreRules:
    p = Path(path) if path else CONFIG_PATH
    with p.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return ScoreRules(raw)


# Category heuristics — tuned for HK tech/finance internships.
_CATEGORY_PATTERNS = (
    ("swe", re.compile(r"\b(software engineer|software developer|swe|backend|frontend|full[- ]?stack|web developer)\b", re.IGNORECASE)),
    ("quant", re.compile(r"\b(quant|quantitative)\b", re.IGNORECASE)),
    ("data", re.compile(r"\bdata (analyst|scientist|engineer)\b", re.IGNORECASE)),
    ("banking-tech", re.compile(r"\b(technology analyst|i ?& ?t|fintech|banking technology|markets technology)\b", re.IGNORECASE)),
    ("adjacent", re.compile(r"\b(qa|test engineer|devops|sre|security|infra)\b", re.IGNORECASE)),
)


def derive_category(title: str, jd: str) -> str:
    h = f"{title}\n{jd}"
    for cat, rx in _CATEGORY_PATTERNS:
        if rx.search(h):
            return cat
    return "unsure"


def score_row(row: dict[str, Any], rules: ScoreRules | None = None) -> dict[str, Any]:
    """Set `category`, `relevance_score`, `score_breakdown` on the row."""
    rules = rules or load_rules()
    title = row.get("title") or ""
    jd = row.get("jd_text") or ""
    company = row.get("company") or ""
    level = row.get("level") or "unknown"

    if not row.get("category"):
        row["category"] = derive_category(title, jd)
    category = row["category"]

    breakdown: dict[str, float] = {}

    for pat, rx, w in rules.title_includes:
        if rx.search(title):
            breakdown[f"title:{pat}"] = float(w)
    for pat, rx, w in rules.title_excludes:
        if rx.search(title):
            breakdown[f"title!:{pat}"] = float(w)
    for pat, rx, w in rules.jd_includes:
        if rx.search(jd):
            breakdown[f"jd:{pat}"] = float(w)
    for pat, rx, w in rules.jd_excludes:
        if rx.search(jd):
            breakdown[f"jd!:{pat}"] = float(w)

    if (cw := rules.category_priority.get(category)) is not None:
        breakdown[f"category:{category}"] = float(cw)
    if (lw := rules.level_weights.get(level)) is not None:
        breakdown[f"level:{level}"] = float(lw)
    if (bw := rules.company_bonus.get(company)) is not None and bw:
        breakdown[f"company:{company}"] = float(bw)

    row["relevance_score"] = round(sum(breakdown.values()), 3)
    row["score_breakdown"] = json.dumps(breakdown, ensure_ascii=False, sort_keys=True)
    return row
