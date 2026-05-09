"""Extract deadline / duration / start_date from a job's title + JD body.

Pure-text regex heuristics. Each extractor returns a `str | None` — the raw
matched phrase, not a parsed datetime. We deliberately preserve the original
phrasing because (a) most of these phrases are not parseable to a clean date
("3-month internship", "Summer 2026") and (b) keeping the raw text lets the
user verify the match in the sheet.

Run order in `enrich(...)`: title scanned first (often more reliable signal),
then JD body. First non-None match wins per field.
"""

from __future__ import annotations

import re
from typing import Optional

# --------------------------------------------------------------------- duration

# Order matters: most specific patterns first so e.g. "10-12 weeks" wins over
# "12 weeks". All patterns are case-insensitive (set in compile).
#
# `year(s)` patterns ALWAYS require an internship/programme context word —
# otherwise "2 years" matches YOE statements like "2 years of experience".
# Weeks and months are safe to match unconditionally (nobody says "5 weeks of
# experience" in a JD).
_DURATION_PATTERNS = [
    # Periods with explicit start/end months
    r"\b(?:internship\s+period|programme\s+period|placement\s+period|period)\s*[:\-]\s*"
    r"(?:between\s+)?(\d{1,2}\s+\w+(?:\s+\d{4})?\s+(?:to|-|–|until|through)\s+\d{1,2}\s+\w+(?:\s+\d{4})?)",
    # "Internship Period: between 1 June to 31 August 2026"
    r"\b(?:between|from)\s+(\d{1,2}\s+\w+(?:\s+\d{4})?\s+(?:to|-|–)\s+\d{1,2}\s+\w+\s+\d{4})\b",
    # "1-year programme" / "two-year graduate program" — context REQUIRED.
    r"\b((?:1|2|3|one|two|three)[\- ](?:year|yr)s?\s+(?:programme?|graduate|placement|internship|trainee|rotational|contract))\b",
    # "X-year contract" / "X-year internship" — also context-required.
    r"\b(\d{1,2}[\- ]year[s]?\s+(?:programme?|placement|internship|trainee|rotational|contract|graduate))\b",
    # "10-12 weeks" / "10 to 12 weeks/months"
    r"\b(\d{1,2}\s*(?:-|–|to)\s*\d{1,2}\s+(?:weeks?|months?))\b",
    # "12-week internship" / "8 week placement" / "3-month internship"
    # (no `year` here — too risky without context, handled above)
    r"\b(\d{1,2}\s*[\- ](?:week|month)s?\b(?:\s+(?:long\s+)?(?:internship|placement|programme?|attachment))?)",
    # "X weeks" / "X months" with reasonable bounds
    r"\b((?:[1-9]|1[0-9]|2[0-4])\s+(?:weeks?|months?))\b",
    # Seasonal: "Summer 2026", "Winter 2025/26", "Spring 2026"
    r"\b((?:summer|winter|spring|autumn|fall)\s+(?:202[5-9](?:[\/\-]\d{2,4})?))\b",
]

_DURATION_RXS = [re.compile(p, re.IGNORECASE) for p in _DURATION_PATTERNS]

# HK recruiting boilerplate that masquerades as duration phrases:
#   "if you are not contacted by our consultants within 2 weeks ..."
#   "applicants not hearing from us within 6 weeks may consider ..."
#   "data destroyed within 12 months"
# All of these contain a "[N] weeks/months" near boilerplate keywords. Any
# duration match whose surrounding window includes one of these signals is
# almost certainly a false positive.
_BOILERPLATE_RX = re.compile(
    r"\b(?:within|applicant|application|candidate|consultant|interview|submission|"
    r"advertisement|hearing|contacted|invited|unsuccessful|destroyed|retention|"
    r"acknowledg)\w*",
    re.IGNORECASE,
)


def _is_recruiting_boilerplate(haystack: str, start: int, end: int) -> bool:
    """True if the match span is in HK-style recruiting boilerplate.

    Scans 60 chars before and 30 chars after the match. The window is wider on
    the lead because the boilerplate's trigger word ("within", "applicants",
    etc.) usually appears just before the duration phrase.
    """
    window = haystack[max(0, start - 60) : min(len(haystack), end + 30)]
    return bool(_BOILERPLATE_RX.search(window))


# Strong positive signals: if the matched phrase itself already names a job
# context, we trust it and skip the recruiting-boilerplate check.
_STRONG_CONTEXT_RX = re.compile(
    r"\b(internship|programme?|placement|attachment|contract|graduate|trainee|"
    r"rotational|summer|winter|spring|autumn|fall|period|tentative)\b",
    re.IGNORECASE,
)


def extract_duration(title: str, jd_text: str) -> Optional[str]:
    """Return a duration phrase like '1-year programme' or '10 weeks' or None."""
    haystack = (title or "") + "\n" + (jd_text or "")
    for rx in _DURATION_RXS:
        for m in rx.finditer(haystack):
            phrase = m.group(1)
            if _STRONG_CONTEXT_RX.search(phrase):
                # Phrase already includes a job-context word — trust it.
                return phrase.strip()
            if _is_recruiting_boilerplate(haystack, m.start(), m.end()):
                continue
            return phrase.strip()
    return None


# --------------------------------------------------------------------- deadline

# Months as a single alternation (used in many patterns).
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)

_DEADLINE_PATTERNS = [
    # "Application deadline: 30 June 2026" / "Closing date: 15/07/2026"
    r"(?:application\s+deadline|closing\s+date|deadline)\s*[:\-]?\s*"
    r"(\d{1,2}(?:\s+|\/|-)" + _MONTH + r"(?:\s+|\/|-)\d{2,4}|\d{1,2}\/\d{1,2}\/\d{2,4})",
    # "Apply by 30 June 2026" / "Submit your application before 1 September 2026"
    r"(?:apply|submit\s+(?:your\s+)?application|applications?\s+(?:close|due|must\s+be\s+received))"
    r"\s+(?:by|before|on|no\s+later\s+than)\s+(\d{1,2}\s+" + _MONTH + r"(?:\s+\d{4})?|\d{1,2}\/\d{1,2}\/\d{2,4})",
    # "Applications close on 31 August 2026" / "Closes 30 June"
    r"(?:applications?\s+close[sd]?|closes?)\s+(?:on\s+)?(\d{1,2}\s+" + _MONTH + r"(?:\s+\d{4})?)",
]

_DEADLINE_RXS = [re.compile(p, re.IGNORECASE) for p in _DEADLINE_PATTERNS]


def extract_deadline(title: str, jd_text: str) -> Optional[str]:
    """Return a deadline phrase like '30 June 2026' or None."""
    haystack = (title or "") + "\n" + (jd_text or "")
    for rx in _DEADLINE_RXS:
        m = rx.search(haystack)
        if m:
            return m.group(1).strip()
    return None


# ------------------------------------------------------------------- start_date

_START_PATTERNS = [
    # "Start date: June 2026" / "Starting date: 1 June 2026"
    r"(?:start(?:ing)?\s+date|commencement\s+date)\s*[:\-]?\s*"
    r"(\d{1,2}\s+" + _MONTH + r"(?:\s+\d{4})?|" + _MONTH + r"\s+\d{4})",
    # "Starts in June 2026" / "Commencing 1 June 2026" / "Begins June 2026" /
    # "Internship starting January 2026" — "starting" added so bare phrasings
    # without "starting date" are still caught.
    r"(?:start(?:s|ing)?(?:\s+in)?|begins?(?:\s+in)?|commenc(?:es|ing))\s+"
    r"(\d{1,2}\s+" + _MONTH + r"(?:\s+\d{4})?|" + _MONTH + r"\s+\d{4})",
    # "From June 2026" near start-related context (light context check)
    r"(?:programme?\s+(?:starts?|begins?|commences?|runs)\s+(?:in|from))\s+"
    r"(" + _MONTH + r"\s+\d{4})",
]

_START_RXS = [re.compile(p, re.IGNORECASE) for p in _START_PATTERNS]


def extract_start_date(title: str, jd_text: str) -> Optional[str]:
    """Return a start-date phrase like 'June 2026' or '1 June 2026' or None."""
    haystack = (title or "") + "\n" + (jd_text or "")
    for rx in _START_RXS:
        m = rx.search(haystack)
        if m:
            return m.group(1).strip()
    return None


# --------------------------------------------------------------- public entry


def enrich(row: dict) -> dict:
    """Mutate `row` in place with deadline / duration / start_date.

    Idempotent — overwrites existing values. Caller decides when to invoke
    (typically after fetching full JD).
    """
    title = row.get("title") or ""
    jd = row.get("jd_text") or ""
    row["duration"] = extract_duration(title, jd)
    row["deadline"] = extract_deadline(title, jd)
    row["start_date"] = extract_start_date(title, jd)
    return row


# ----------------------------------------------------------------- numeric duration

# Maps written numbers to digits (only the small ones — anything larger is rare
# in this domain and likely a false positive).
_WRITTEN_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}

_MONTH_NAMES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    "january": 1, "february": 2, "march": 3, "april": 4, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12,
}

# Precompiled regexes ordered most-specific → least-specific.
_DUR_YEAR_RX = re.compile(
    r"\b(\d+|one|two|three|four|five)[\- ]?(?:year|yr)s?\b", re.IGNORECASE
)
_DUR_MONTH_RANGE_RX = re.compile(
    r"\b(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s+months?\b", re.IGNORECASE
)
_DUR_MONTH_RX = re.compile(r"\b(\d{1,2})\s*[\- ]?months?\b", re.IGNORECASE)
_DUR_WEEK_RANGE_RX = re.compile(
    r"\b(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s+weeks?\b", re.IGNORECASE
)
_DUR_WEEK_RX = re.compile(r"\b(\d{1,2})\s*[\- ]?weeks?\b", re.IGNORECASE)
_DUR_SEASON_RX = re.compile(
    r"\b(?:summer|winter|spring|autumn|fall)\s+\d{4}\b", re.IGNORECASE
)
_DUR_DATE_RANGE_RX = re.compile(
    r"\b(\d{1,2})\s+(\w+)(?:\s+\d{4})?\s+(?:to|-|–|until|through)\s+"
    r"(\d{1,2})\s+(\w+)(?:\s+\d{4})?\b",
    re.IGNORECASE,
)
# Bare month-to-month ("June to September 2026", "Sept – Feb")
_DUR_MONTH_TO_MONTH_RX = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+"
    r"(?:to|-|–|until|through)\s+"
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b",
    re.IGNORECASE,
)


def parse_duration_months(text: Optional[str]) -> Optional[float]:
    """Convert a duration phrase to its length in months.

    Returns None if the phrase can't be parsed into a numeric duration.
    Range phrases ("6-12 months", "10-12 weeks") return the *upper* bound —
    the conservative choice when scoring against a max-commit threshold.

    Examples:
        "1-year programme"                   -> 12.0
        "10 weeks"                           -> 2.31  (10*7/30.44)
        "6 months"                           -> 6.0
        "6-12 month internship"              -> 12.0  (worst case)
        "Summer 2026"                        -> 3.0   (typical seasonal)
        "1 June to 31 August 2026"           -> 3.0
    """
    if not text:
        return None
    s = text.strip().lower()

    if m := _DUR_YEAR_RX.search(s):
        n = m.group(1)
        years = float(_WRITTEN_NUMBERS[n]) if n in _WRITTEN_NUMBERS else float(n)
        return years * 12

    if m := _DUR_MONTH_RANGE_RX.search(s):
        return float(m.group(2))
    if m := _DUR_MONTH_RX.search(s):
        return float(m.group(1))

    if m := _DUR_WEEK_RANGE_RX.search(s):
        return float(m.group(2)) * 7 / 30.44
    if m := _DUR_WEEK_RX.search(s):
        return float(m.group(1)) * 7 / 30.44

    if _DUR_SEASON_RX.search(s):
        return 3.0

    if m := _DUR_DATE_RANGE_RX.search(s):
        m1 = _MONTH_NAMES.get(m.group(2)[:3].lower())
        m2 = _MONTH_NAMES.get(m.group(4)[:3].lower())
        if m1 and m2:
            diff = m2 - m1
            if diff < 0:
                diff += 12
            return float(diff + 1)  # inclusive month count

    if m := _DUR_MONTH_TO_MONTH_RX.search(s):
        m1 = _MONTH_NAMES.get(m.group(1)[:3].lower())
        m2 = _MONTH_NAMES.get(m.group(2)[:3].lower())
        if m1 and m2:
            diff = m2 - m1
            if diff < 0:
                diff += 12
            return float(diff + 1)

    return None
