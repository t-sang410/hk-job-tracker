"""Derive `level` for a job: intern | new-grad | 1-2yr | senior-skip | unknown.

Title-first; falls back to JD scan when the title is generic ("Software Engineer").
"""

from __future__ import annotations

import re
from typing import Any

# Order matters: senior-skip first so "Senior Graduate Programme" is correctly
# tagged senior-skip rather than new-grad. Intern runs next because internship
# titles dominate the user's target roles.
_TITLE_RULES = (
    ("senior-skip", re.compile(r"\b(senior|sr\.?|lead|principal|staff (engineer|developer)|manager|director|head of|chief|vp|vice president)\b", re.IGNORECASE)),
    ("intern", re.compile(r"\b(intern(ship)?|summer (analyst|associate|intern))\b", re.IGNORECASE)),
    ("new-grad", re.compile(r"\b(new[- ]?grad(uate)?|\bgraduate\b|i ?& ?t graduate|industrial trainee|placement)\b", re.IGNORECASE)),
    ("1-2yr", re.compile(r"\b(junior|associate (software|developer|engineer))\b", re.IGNORECASE)),
)

_JD_RULES = (
    ("intern", re.compile(r"\b(internship|summer 202[5-9]|intern position|undergraduate (intern|placement))\b", re.IGNORECASE)),
    ("new-grad", re.compile(r"\b(fresh graduates?|recent graduates?|new grads?|entry[- ]?level|no (prior )?experience required|graduate programs?(me)?)\b", re.IGNORECASE)),
    ("1-2yr", re.compile(r"\b(1[- ]?2 years?|up to 2 years?|0[- ]?2 years?|less than 3 years?)\b", re.IGNORECASE)),
    ("senior-skip", re.compile(r"\b([5-9]|1\d)\+?\s*years?\s*(of\s*)?experience", re.IGNORECASE)),
)


def derive_level(title: str, jd: str) -> str:
    for label, rx in _TITLE_RULES:
        if rx.search(title or ""):
            return label
    for label, rx in _JD_RULES:
        if rx.search(jd or ""):
            return label
    return "unknown"


def apply_level(row: dict[str, Any]) -> dict[str, Any]:
    row["level"] = derive_level(row.get("title") or "", row.get("jd_text") or "")
    return row
