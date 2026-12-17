"""Stage 2 LLM rerank.

Takes the top-N rows by keyword score and asks an LLM to estimate landability —
the probability the candidate would receive an offer if they applied.
Persists eight columns on the `jobs` row and uses `llm_jd_hash` as the cache
invalidation key (rerun only when the JD has materially changed since the
last LLM call).

CLI: not invoked directly — driven by `python -m tools.runner --llm-rerank`.
"""

from __future__ import annotations

import json
import logging
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import yaml

CANDIDATE_PATH = Path(__file__).resolve().parent.parent / "config" / "candidate.yaml"
# The real profile is git-ignored; fall back to the committed example so a fresh clone runs.
CANDIDATE_EXAMPLE_PATH = CANDIDATE_PATH.with_name("candidate.example.yaml")
RESUME_PATH = Path(__file__).resolve().parent.parent / "config" / "resume.md"

# Pricing per million tokens (used for the "cost so far" telemetry).
# Anthropic: claude-haiku-4-5 — $1.00 in / $5.00 out (anthropic.com/pricing).
_HAIKU_INPUT_PER_MTOK_USD = 1.00
_HAIKU_OUTPUT_PER_MTOK_USD = 5.00
# OpenAI gpt-4o-mini — $0.15 in / $0.60 out (rough fallback).
_GPT4O_MINI_INPUT_PER_MTOK_USD = 0.15
_GPT4O_MINI_OUTPUT_PER_MTOK_USD = 0.60

JD_TRUNCATE_CHARS = 6000

DEFAULT_LLM_RESULT: dict[str, Any] = {
    "landability_score": 0.0,
    "year_fit": "bad",
    "tech_fit": "bad",
    "language_fit": "bad",
    "industry_fit": "bad",
    "reasoning": "llm_parse_error",
    "deal_breakers": [],
}

_FIT_VALUES = {"great", "ok", "stretch", "bad"}


@lru_cache(maxsize=1)
def load_candidate(path: str | None = None) -> dict[str, Any]:
    p = Path(path) if path else CANDIDATE_PATH
    if path is None and not p.exists():
        p = CANDIDATE_EXAMPLE_PATH
    with p.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@lru_cache(maxsize=1)
def load_resume(path: str | None = None) -> str:
    """Return the resume markdown if present, else empty string.

    Optional — the LLM works fine on the structured candidate.yaml alone, but
    including the resume gives the model concrete project scope and depth so
    it can judge stretch vs. landable more accurately.
    """
    p = Path(path) if path else RESUME_PATH
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8").strip()


def _build_prompt(
    candidate: dict[str, Any],
    row: dict[str, Any],
    *,
    resume: str | None = None,
) -> tuple[str, str]:
    """Return (system, user) prompt strings.

    The system prompt embeds the full candidate profile, optionally the
    resume markdown, and instructs the model to emit only JSON. The user
    prompt names the role and dumps the JD (truncated). Pre-extracted
    fields (deadline, duration, start_date) are listed explicitly so they
    survive JD truncation.

    `resume` is injectable for testing; defaults to the cached
    `config/resume.md` if None.
    """
    candidate_yaml = yaml.safe_dump(candidate, sort_keys=False, allow_unicode=True)
    if resume is None:
        resume = load_resume()
    resume_section = f"\nCandidate resume:\n{resume}\n" if resume else ""
    system = (
        "You are evaluating job postings for landability — the probability "
        "that this specific candidate would receive an offer if they applied. "
        "Bias toward landable mid-tier roles over dream-tier prestige.\n\n"
        "Return ONLY a JSON object (no markdown fence, no preamble, no trailing "
        "prose) with exactly these keys:\n"
        "  landability_score: float in [0.0, 1.0]\n"
        '  year_fit: one of "great" | "ok" | "stretch" | "bad"\n'
        '  tech_fit: one of "great" | "ok" | "stretch" | "bad"\n'
        '  language_fit: one of "great" | "ok" | "stretch" | "bad"\n'
        '  industry_fit: one of "great" | "ok" | "stretch" | "bad"\n'
        "  reasoning: 1-2 sentence string explaining the score\n"
        "  deal_breakers: array of short strings (empty array if none)\n\n"
        "Candidate profile:\n"
        f"{candidate_yaml}"
        f"{resume_section}"
    )
    jd = (row.get("jd_text") or "")[:JD_TRUNCATE_CHARS]
    user = (
        f"Title: {row.get('title') or ''}\n"
        f"Company: {row.get('company') or ''}\n"
        f"Location: {row.get('location') or ''}\n"
        f"Posting date: {row.get('posting_date') or ''}\n"
        f"Deadline: {row.get('deadline') or ''}\n"
        f"Duration: {row.get('duration') or ''}\n"
        f"Start date: {row.get('start_date') or ''}\n\n"
        f"Job description:\n{jd}"
    )
    return system, user


_JSON_OBJECT_RX = re.compile(r"\{.*\}", re.DOTALL)


def _parse_response(raw: str) -> dict[str, Any]:
    """Extract a structured result from the LLM's raw text.

    Strategy:
      1. Try json.loads(raw) directly.
      2. Failing that, find the first {...} block and json.loads it.
      3. Validate types and enum values; fall back to DEFAULT_LLM_RESULT
         on any failure.
    """
    if not raw or not raw.strip():
        return dict(DEFAULT_LLM_RESULT)

    parsed: Any = None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        m = _JSON_OBJECT_RX.search(raw)
        if m:
            try:
                parsed = json.loads(m.group(0))
            except (json.JSONDecodeError, ValueError):
                parsed = None

    if not isinstance(parsed, dict):
        return dict(DEFAULT_LLM_RESULT)

    out = dict(DEFAULT_LLM_RESULT)
    try:
        score = float(parsed.get("landability_score", 0.0))
        out["landability_score"] = max(0.0, min(1.0, score))
    except (TypeError, ValueError):
        pass

    for key in ("year_fit", "tech_fit", "language_fit", "industry_fit"):
        v = parsed.get(key)
        if isinstance(v, str) and v.lower() in _FIT_VALUES:
            out[key] = v.lower()

    reasoning = parsed.get("reasoning")
    if isinstance(reasoning, str) and reasoning.strip():
        out["reasoning"] = reasoning.strip()

    db = parsed.get("deal_breakers")
    if isinstance(db, list):
        out["deal_breakers"] = [str(x) for x in db if x]

    return out


def _call_anthropic(system: str, user: str, *, model: str = "claude-haiku-4-5-20251001") -> tuple[str, dict]:
    import anthropic
    client = anthropic.Anthropic()
    msg = client.messages.create(
        model=model,
        max_tokens=512,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    raw = "".join(getattr(b, "text", "") for b in msg.content)
    usage = {
        "provider": "anthropic",
        "model": model,
        "input_tokens": msg.usage.input_tokens,
        "output_tokens": msg.usage.output_tokens,
    }
    return raw, usage


def _call_openai(system: str, user: str, *, model: str = "gpt-4o-mini") -> tuple[str, dict]:
    import openai
    client = openai.OpenAI()
    resp = client.chat.completions.create(
        model=model,
        max_tokens=512,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    raw = (resp.choices[0].message.content or "")
    usage = {
        "provider": "openai",
        "model": model,
        "input_tokens": resp.usage.prompt_tokens,
        "output_tokens": resp.usage.completion_tokens,
    }
    return raw, usage


def _ensure_env_loaded() -> None:
    """Load .env into os.environ if it hasn't been loaded yet. python-dotenv
    is already in requirements; we only call this from the live code path so
    tests stay isolated from the user's local .env file."""
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    except ImportError:
        pass


def _call_llm(system: str, user: str) -> tuple[str, dict]:
    """Dispatch to Anthropic if ANTHROPIC_API_KEY is set, else OpenAI."""
    _ensure_env_loaded()
    if os.environ.get("ANTHROPIC_API_KEY"):
        return _call_anthropic(system, user)
    if os.environ.get("OPENAI_API_KEY"):
        return _call_openai(system, user)
    raise RuntimeError(
        "No LLM credentials. Set ANTHROPIC_API_KEY (preferred) or OPENAI_API_KEY in .env."
    )


def _estimated_cost_usd(usage: dict) -> float:
    p = usage.get("provider")
    inp = usage.get("input_tokens", 0)
    out = usage.get("output_tokens", 0)
    if p == "anthropic":
        return inp / 1e6 * _HAIKU_INPUT_PER_MTOK_USD + out / 1e6 * _HAIKU_OUTPUT_PER_MTOK_USD
    if p == "openai":
        return inp / 1e6 * _GPT4O_MINI_INPUT_PER_MTOK_USD + out / 1e6 * _GPT4O_MINI_OUTPUT_PER_MTOK_USD
    return 0.0


def _row_get(row: Any, key: str) -> Any:
    """Read a column out of a sqlite3.Row OR a dict (for tests)."""
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def rerank(
    rows: Iterable[Any],
    top_n: int = 200,
    *,
    conn=None,
    candidate: dict[str, Any] | None = None,
    resume: str | None = None,
    call_llm=None,
) -> dict[str, Any]:
    """Rerank up to top_n rows, persisting LLM scores via conn.

    `call_llm` is injectable for testing; default dispatches to
    Anthropic / OpenAI based on env. `resume` is also injectable —
    pass `""` from tests to skip the live config/resume.md read.
    Returns {called, cached, errors, cost_usd}.
    """
    candidate = candidate or load_candidate()
    if resume is None:
        resume = load_resume()
    log = logging.getLogger("llm_rerank")
    call = call_llm or _call_llm

    rows_list = list(rows)[:top_n]
    stats = {"called": 0, "cached": 0, "errors": 0, "cost_usd": 0.0}

    for row in rows_list:
        jd_hash = _row_get(row, "jd_hash")
        cached_hash = _row_get(row, "llm_jd_hash")
        cached_score = _row_get(row, "llm_score")
        upsert_key = _row_get(row, "upsert_key")

        # Cache hit: same JD already scored.
        if jd_hash is not None and cached_hash == jd_hash and cached_score is not None:
            stats["cached"] += 1
            continue

        row_dict = {k: _row_get(row, k) for k in (
            "title", "company", "location", "posting_date", "deadline",
            "duration", "start_date", "jd_text",
        )}
        system, user = _build_prompt(candidate, row_dict, resume=resume)

        try:
            raw, usage = call(system, user)
        except Exception as e:
            stats["errors"] += 1
            log.warning("LLM call failed for %s: %s", upsert_key, e)
            continue

        stats["cost_usd"] += _estimated_cost_usd(usage)
        result = _parse_response(raw)
        if result["reasoning"] == "llm_parse_error":
            log.warning("Parse error on %s; storing default low score", upsert_key)

        if conn is not None and upsert_key is not None:
            conn.execute(
                """UPDATE jobs SET
                       llm_score=?, llm_reasoning=?, llm_deal_breakers=?,
                       llm_year_fit=?, llm_tech_fit=?, llm_language_fit=?,
                       llm_industry_fit=?, llm_jd_hash=?
                   WHERE upsert_key=?""",
                (
                    result["landability_score"],
                    result["reasoning"],
                    json.dumps(result["deal_breakers"], ensure_ascii=False),
                    result["year_fit"],
                    result["tech_fit"],
                    result["language_fit"],
                    result["industry_fit"],
                    jd_hash,
                    upsert_key,
                ),
            )
            conn.commit()

        stats["called"] += 1

    log.info(
        "LLM rerank: called=%d cached=%d errors=%d cost=$%.4f",
        stats["called"], stats["cached"], stats["errors"], stats["cost_usd"],
    )
    return stats
