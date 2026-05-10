"""LLM critic validation wrapper."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

from app.llm.client import LLMClient
from app.llm.schemas import CriticRequest, LLMCallRecord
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
) -> CriticValidationResult:
    result = llm_client.critique(
        CriticRequest(
            original_problem=original_problem,
            canonical_english=canonical_english,
            normalized_intent=normalized_intent,
            lean_code=lean_code,
            backtranslation=backtranslation,
        )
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
        llm_call=_record_to_dict(result.record),
    )


def _drifts_from_issues(issues: list[str]) -> list[JsonDict]:
    drifts: list[JsonDict] = []
    for issue in issues:
        category = _category_for_issue(issue)
        if category is None:
            continue
        drifts.append(
            {
                "category": category,
                "message": issue,
                "evidence": issue,
                "severity": "fail" if category in {"wrong_conclusion", "extra_assumption"} else "warning",
            }
        )
    return drifts


def _category_for_issue(issue: str) -> str | None:
    lowered = issue.lower()
    if "extra assumption" in lowered or "additional assumption" in lowered:
        return "extra_assumption"
    if "missing assumption" in lowered:
        return "missing_assumption"
    if "domain" in lowered or re.search(r"\bnat\b|\bint\b|\breal\b|\brat\b", lowered):
        return "wrong_domain"
    if "quantifier" in lowered:
        return "wrong_quantifier"
    if "off-by-one" in lowered or "off by one" in lowered or "index" in lowered:
        return "off_by_one"
    if "stronger" in lowered or "commgroup" in lowered:
        return "stronger_statement"
    if "weaker" in lowered:
        return "weaker_statement"
    if "model" in lowered:
        return "wrong_object_model"
    if "conclusion" in lowered or "claim" in lowered:
        return "wrong_conclusion"
    if "ambiguous" in lowered:
        return "ambiguous_original"
    return None


def _record_to_dict(record: LLMCallRecord) -> JsonDict:
    return record.to_dict()

