"""LLM critic validation wrapper."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from typing import Any, Callable, Mapping, MutableMapping

from app.llm.client import LLMClient
from app.llm.schemas import CriticRequest, LLMCallRecord, to_jsonable
from app.validation.assumption_check import DRIFT_CATEGORIES


JsonDict = dict[str, Any]


@dataclass(frozen=True)
class CriticValidationResult:
    verdict: str
    reasons: list[str] = field(default_factory=list)
    detected_drifts: list[JsonDict] = field(default_factory=list)
    score: float = 0.0
    confidence: float = 0.0
    reasoning: str = ""
    llm_call: JsonDict | None = None

    @property
    def passed(self) -> bool:
        return self.verdict == "PASS"

    def to_dict(self) -> JsonDict:
        return asdict(self)


def run_critic(
    *,
    llm_client: LLMClient,
    original_problem: str,
    canonical_english: str,
    normalized_intent: Mapping[str, Any],
    lean_code: str,
    backtranslation: str | None,
    llm_cache: MutableMapping[str, Any] | None = None,
) -> CriticValidationResult:
    request = CriticRequest(
        original_problem=original_problem,
        canonical_english=canonical_english,
        normalized_intent=normalized_intent,
        lean_code=lean_code,
        backtranslation=backtranslation,
    )
    result, cache_hit = _cached_llm_call(
        llm_cache,
        "critic",
        request,
        lambda: llm_client.critique(request),
    )
    response = result.data
    detected_drifts = _drifts_from_issues(response.issues)
    return CriticValidationResult(
        verdict=response.label,
        reasons=list(response.issues),
        detected_drifts=detected_drifts,
        score=response.score,
        confidence=response.confidence,
        reasoning=response.reasoning,
        llm_call=_record_to_dict(result.record, cache_hit=cache_hit),
    )


def _drifts_from_issues(issues: list[str]) -> list[JsonDict]:
    drifts: list[JsonDict] = []
    for issue in issues:
        category = _category_for_issue(issue)
        if category is None:
            continue
        severity = (
            "info"
            if category in {"import_strategy", "style_issue"}
            else "fail"
            if category in {"wrong_conclusion", "extra_assumption"}
            else "warning"
        )
        drifts.append(
            {
                "category": category,
                "message": issue,
                "evidence": issue,
                "severity": severity,
            }
        )
    return drifts


def _category_for_issue(issue: str) -> str | None:
    lowered = issue.lower()
    if _is_import_only_issue(lowered):
        return "import_strategy"
    if _is_style_only_issue(lowered):
        return "style_issue"
    if "missing_api" in lowered or "missing api" in lowered:
        return "missing_api"
    if any(term in lowered for term in ("modeling_choice", "modeling choice", "model choice", "equivalent formalization", "alternative equivalent formalization")):
        return "modeling_choice"
    if "extra assumption" in lowered or "additional assumption" in lowered:
        return "extra_assumption"
    if "missing assumption" in lowered:
        return "missing_assumption"
    if "domain" in lowered or re.search(r"\bnat\b|\bint\b|\breal\b|\brat\b", lowered):
        return "wrong_domain"
    if "quantifier" in lowered:
        return "wrong_quantifier"
    if "ambiguous" in lowered:
        return "ambiguous_original"
    if "off-by-one" in lowered or "off by one" in lowered or "index" in lowered:
        return "off_by_one"
    if "stronger" in lowered or "commgroup" in lowered:
        return "stronger_statement"
    if "weaker" in lowered:
        return "weaker_statement"
    if "wrong object model" in lowered or "object model" in lowered:
        return "wrong_object_model"
    if "conclusion" in lowered or "claim" in lowered:
        return "wrong_conclusion"
    return None


def _is_import_only_issue(lowered_issue: str) -> bool:
    if "import" not in lowered_issue and "mathlib" not in lowered_issue:
        return False
    semantic_terms = (
        "assumption",
        "commgroup",
        "conclusion",
        "domain",
        "index",
        "quantifier",
        "statement",
        "stronger",
        "weaker",
    )
    if not any(term in lowered_issue for term in semantic_terms):
        return True
    import_strategy_terms = (
        "exactly import mathlib",
        "specific mathlib import",
        "specific mathlib imports",
        "narrow import",
        "narrow imports",
        "import strategy",
        "full mathlib",
        "instead of import mathlib",
        "rather than import mathlib",
    )
    return any(term in lowered_issue for term in import_strategy_terms)


def _is_style_only_issue(lowered_issue: str) -> bool:
    if not any(term in lowered_issue for term in {"style", "format", "formatting", "naming", "name"}):
        return False
    semantic_terms = (
        "assumption",
        "commgroup",
        "conclusion",
        "domain",
        "index",
        "quantifier",
        "stronger",
        "weaker",
    )
    return not any(term in lowered_issue for term in semantic_terms)


def _cached_llm_call(
    cache: MutableMapping[str, Any] | None,
    prompt_name: str,
    request: Any,
    producer: Callable[[], Any],
) -> tuple[Any, bool]:
    if cache is None:
        return producer(), False
    cache_key = _llm_cache_key(prompt_name, request)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached, True
    result = producer()
    cache[cache_key] = result
    return result, False


def _llm_cache_key(prompt_name: str, request: Any) -> str:
    encoded = json.dumps(
        {"prompt_name": prompt_name, "request": to_jsonable(request)},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return "llm:" + sha256(encoded).hexdigest()


def _record_to_dict(record: LLMCallRecord, *, cache_hit: bool = False) -> JsonDict:
    return {
        "provider": record.provider,
        "model": record.model,
        "prompt_name": record.prompt_name,
        "prompt_version": record.prompt_version,
        "prompt_hash": record.prompt_hash,
        "temperature": record.temperature,
        "max_tokens": record.max_tokens,
        "attempt_count": 0 if cache_hit else record.attempt_count,
        "provider_attempt_count": record.attempt_count,
        "retry_count": 0 if cache_hit else record.retry_count,
        "retry_after_seconds": [
            event.get("retry_after_seconds")
            for event in record.retry_events
            if isinstance(event.get("retry_after_seconds"), (int, float))
        ],
        "duration_ms": 0.0 if cache_hit else record.duration_ms,
        "provider_duration_ms": record.duration_ms,
        "cache_hit": cache_hit,
    }
