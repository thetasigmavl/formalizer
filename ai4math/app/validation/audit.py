"""Offline semantic validation audit harness."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Sequence

from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.validation.service import SemanticValidationInput, SemanticValidator


JsonDict = dict[str, Any]


@dataclass(frozen=True)
class SemanticAuditCase:
    case_id: str
    original_problem: str
    canonical_english: str
    normalized_intent: Mapping[str, Any]
    lean_code: str
    expected_verdict: str | None = None
    expected_categories: Sequence[str] = field(default_factory=tuple)
    critic_response: Mapping[str, Any] | None = None
    backtranslator_response: Mapping[str, Any] | None = None
    lean_check_result: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class SemanticAuditResult:
    case_id: str
    expected_verdict: str | None
    actual_verdict: str
    expected_categories: list[str]
    detected_categories: list[str]
    passed: bool
    primary_rejection_reason: JsonDict | None
    score: float
    validation_report: JsonDict | None = None

    def to_dict(self) -> JsonDict:
        return asdict(self)


def run_semantic_validation_audit(
    cases: Sequence[SemanticAuditCase],
    *,
    include_validation_report: bool = True,
) -> JsonDict:
    per_case_results = [
        _run_case(case, include_validation_report=include_validation_report).to_dict()
        for case in cases
    ]
    passed_cases = sum(1 for item in per_case_results if item["passed"])
    return {
        "total_cases": len(per_case_results),
        "passed_cases": passed_cases,
        "failed_cases": len(per_case_results) - passed_cases,
        "per_case_results": per_case_results,
    }


def _run_case(
    case: SemanticAuditCase,
    *,
    include_validation_report: bool,
) -> SemanticAuditResult:
    responses: dict[str, Mapping[str, Any]] = {}
    if case.critic_response is not None:
        responses["critic"] = case.critic_response
    if case.backtranslator_response is not None:
        responses["backtranslator"] = case.backtranslator_response

    validator = SemanticValidator(LLMClient(MockLLMProvider(responses=responses)))
    result = validator.validate(
        SemanticValidationInput(
            candidate_id=case.case_id,
            original_problem=case.original_problem,
            canonical_english=case.canonical_english,
            normalized_intent=case.normalized_intent,
            lean_code=case.lean_code,
            lean_check_result=dict(case.lean_check_result or _passing_lean_result(case.lean_code)),
        )
    )
    detected_categories = _detected_categories(result.report)
    expected_categories = [str(category) for category in case.expected_categories]
    verdict_matches = case.expected_verdict is None or result.verdict == case.expected_verdict
    categories_match = all(category in detected_categories for category in expected_categories)
    return SemanticAuditResult(
        case_id=case.case_id,
        expected_verdict=case.expected_verdict,
        actual_verdict=result.verdict,
        expected_categories=expected_categories,
        detected_categories=detected_categories,
        passed=verdict_matches and categories_match,
        primary_rejection_reason=result.report.get("primary_rejection_reason"),
        score=result.normalized_score,
        validation_report=dict(result.report) if include_validation_report else None,
    )


def _detected_categories(report: Mapping[str, Any]) -> list[str]:
    categories: list[str] = []
    issues = report.get("issue_taxonomy")
    if isinstance(issues, list):
        for issue in issues:
            if not isinstance(issue, Mapping):
                continue
            category = issue.get("category")
            if isinstance(category, str) and category not in categories:
                categories.append(category)
    drifts = report.get("detected_drifts")
    if isinstance(drifts, list):
        for drift in drifts:
            if not isinstance(drift, Mapping):
                continue
            category = drift.get("category")
            if isinstance(category, str) and category not in categories:
                categories.append(category)
    return categories


def _passing_lean_result(lean_code: str) -> JsonDict:
    return {
        "status": LeanCheckStatus.PASS_WITH_SORRY.value,
        "classification": LeanCheckStatus.PASS_WITH_SORRY.value,
        "passed": True,
        "stdout": "",
        "stderr": "warning: declaration uses 'sorry'",
        "sanitized_code": lean_code,
    }
