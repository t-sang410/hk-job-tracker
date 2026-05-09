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

from tools import extractors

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
        dp = raw.get("duration_penalty") or {}
        self.duration_threshold_months: float = float(dp.get("threshold_months", 0)) if dp else 0.0
        self.duration_per_month_over: float = float(dp.get("per_month_over", 0)) if dp else 0.0
        self.duration_max_penalty: float = float(dp.get("max_penalty", 0)) if dp else 0.0

        mults = raw.get("multipliers") or {}
        self.soft_penalties = [
            (m["pattern"], re.compile(m["pattern"], flags), float(m["value"]))
            for m in (mults.get("soft_penalties") or [])
        ]
        self.boosts = [
            (m["pattern"], re.compile(m["pattern"], flags), float(m["value"]))
            for m in (mults.get("boosts") or [])
        ]
        tsb = mults.get("tech_stack_boost") or {}
        self.tech_per_match: float = float(tsb.get("per_match", 1.0))
        self.tech_cap: float = float(tsb.get("cap", 1.0))
        self.tech_patterns = [(p, re.compile(p, flags)) for p in (tsb.get("patterns") or [])]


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

    # Duration penalty: applied when we can parse the duration to numeric months
    # AND it exceeds the configured threshold. Scales linearly with overage,
    # capped at duration_max_penalty.
    duration_text = row.get("duration")
    if (
        duration_text
        and rules.duration_threshold_months > 0
        and rules.duration_per_month_over < 0
    ):
        months = extractors.parse_duration_months(duration_text)
        if months is not None and months > rules.duration_threshold_months:
            over = months - rules.duration_threshold_months
            penalty = rules.duration_per_month_over * over
            # max() clamps a more-negative value to the cap (cap is negative).
            penalty = max(penalty, rules.duration_max_penalty)
            breakdown[f"duration:{months:.1f}mo>{rules.duration_threshold_months:.0f}"] = round(penalty, 2)

    keyword_sum = sum(breakdown.values())

    # Soft multipliers — only applied to positive sums, so a senior role's
    # already-negative score doesn't get *less* negative when, say, the JD
    # happens to mention Python.
    multiplier = 1.0
    haystack = f"{title}\n{jd}"
    if keyword_sum > 0:
        for pat, rx, val in rules.soft_penalties:
            if rx.search(haystack):
                multiplier *= val
                breakdown[f"penalty:{pat}"] = round(val, 3)
        for pat, rx, val in rules.boosts:
            if rx.search(haystack):
                multiplier *= val
                breakdown[f"boost:{pat}"] = round(val, 3)
        if rules.tech_patterns and rules.tech_per_match > 1.0:
            tech_matches = sum(1 for _p, rx in rules.tech_patterns if rx.search(haystack))
            if tech_matches:
                tech_mult = min(
                    1.0 + tech_matches * (rules.tech_per_match - 1.0),
                    rules.tech_cap,
                )
                multiplier *= tech_mult
                breakdown[f"tech_boost:{tech_matches}match"] = round(tech_mult, 3)

    final = keyword_sum * multiplier if keyword_sum > 0 else keyword_sum
    row["relevance_score"] = round(final, 3)
    row["score_breakdown"] = json.dumps(breakdown, ensure_ascii=False, sort_keys=True)
    return row
