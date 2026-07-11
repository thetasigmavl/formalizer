"""Offline semantic validation audit harness."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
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
    domain: str | None = None
    issue_family: str | None = None
    expected_semantic_label: str | None = None
    expected_verdict: str | None = None
    expected_categories: Sequence[str] = field(default_factory=tuple)
    rationale: str | None = None
    notes: str | None = None
    critic_response: Mapping[str, Any] | None = None
    backtranslator_response: Mapping[str, Any] | None = None
    lean_check_result: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class SemanticAuditResult:
    case_id: str
    expected_semantic_label: str | None
    actual_semantic_label: str
    expected_verdict: str | None
    actual_verdict: str
    expected_categories: list[str]
    detected_categories: list[str]
    blocking_issue_categories: list[str]
    warning_issue_categories: list[str]
    info_issue_categories: list[str]
    passed: bool
    primary_rejection_reason: JsonDict | None
    score: float
    validation_report: JsonDict | None = None
    review_summary_message: str | None = None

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
    failed_case_ids = [
        str(item["case_id"])
        for item in per_case_results
        if not item["passed"]
    ]
    passed_case_ids = [
        str(item["case_id"])
        for item in per_case_results
        if item["passed"]
    ]
    expected_category_total = sum(
        len(item.get("expected_categories") or [])
        for item in per_case_results
    )
    expected_category_match_count = sum(
        _expected_category_match_count(item)
        for item in per_case_results
    )
    semantic_label_cases = [
        item for item in per_case_results if item.get("expected_semantic_label")
    ]
    semantic_label_match_count = sum(
        1
        for item in semantic_label_cases
        if item.get("expected_semantic_label") == item.get("actual_semantic_label")
    )
    semantic_false_accept_count = sum(
        1 for item in semantic_label_cases if _semantic_false_accept(item)
    )
    semantic_false_reject_count = sum(
        1 for item in semantic_label_cases if _semantic_false_reject(item)
    )
    semantic_unknown_count = sum(
        1
        for item in semantic_label_cases
        if item.get("actual_semantic_label") == "unknown"
    )
    return {
        "total_cases": len(per_case_results),
        "passed_cases": passed_cases,
        "failed_cases": len(per_case_results) - passed_cases,
        "category_counts": _category_counts(per_case_results),
        "top_semantic_failure_categories": _top_semantic_failure_categories(
            per_case_results
        ),
        "failed_case_ids": failed_case_ids,
        "passed_case_ids": passed_case_ids,
        "verdict_counts": _verdict_counts(per_case_results),
        "semantic_label_total": len(semantic_label_cases),
        "semantic_label_match_count": semantic_label_match_count,
        "semantic_label_match_rate": _rate(
            semantic_label_match_count,
            len(semantic_label_cases),
        ),
        "semantic_false_accept_count": semantic_false_accept_count,
        "semantic_false_reject_count": semantic_false_reject_count,
        "semantic_unknown_count": semantic_unknown_count,
        "semantic_expected_label_counts": _semantic_label_counts(
            semantic_label_cases,
            "expected_semantic_label",
        ),
        "semantic_actual_label_counts": _semantic_label_counts(
            semantic_label_cases,
            "actual_semantic_label",
        ),
        "expected_category_total": expected_category_total,
        "expected_category_match_count": expected_category_match_count,
        "expected_category_match_rate": _rate(
            expected_category_match_count,
            expected_category_total,
        ),
        "per_case_results": per_case_results,
    }


def render_semantic_audit_markdown(
    summary: Mapping[str, Any],
    *,
    include_context_summary: bool = False,
    include_concept_summary: bool = False,
) -> str:
    lines = [
        "# Semantic Validation Audit",
        "",
        f"- Total cases: `{summary.get('total_cases')}`",
        f"- Passed cases: `{summary.get('passed_cases')}`",
        f"- Failed cases: `{summary.get('failed_cases')}`",
        f"- Expected category match rate: `{summary.get('expected_category_match_rate')}`",
        f"- Semantic label match rate: `{summary.get('semantic_label_match_rate')}`",
        f"- Semantic false accepts: `{summary.get('semantic_false_accept_count')}`",
        f"- Semantic false rejects: `{summary.get('semantic_false_reject_count')}`",
        f"- Semantic unknown labels: `{summary.get('semantic_unknown_count')}`",
        f"- Verdict counts: `{json.dumps(summary.get('verdict_counts') or {}, sort_keys=True)}`",
        f"- Category counts: `{json.dumps(summary.get('category_counts') or {}, sort_keys=True)}`",
        f"- Top semantic failure categories: `{json.dumps(summary.get('top_semantic_failure_categories') or [], sort_keys=True)}`",
        "",
        "## Failed Cases",
        "",
    ]
    failed = [
        item
        for item in summary.get("per_case_results") or []
        if isinstance(item, Mapping) and not item.get("passed")
    ]
    if not failed:
        lines.append("- None")
    else:
        for item in failed:
            context_summary = (
                _markdown_context_summary(item)
                if include_context_summary
                else []
            )
            concept_summary = (
                _markdown_concept_summary(item)
                if include_concept_summary
                else []
            )
            lines.extend(
                [
                    f"- `{item.get('case_id')}`",
                    f"  - Expected semantic label: `{item.get('expected_semantic_label')}`",
                    f"  - Actual semantic label: `{item.get('actual_semantic_label')}`",
                    f"  - Expected categories: `{item.get('expected_categories')}`",
                    f"  - Detected categories: `{item.get('detected_categories')}`",
                    f"  - Blocking issue categories: `{item.get('blocking_issue_categories')}`",
                    f"  - Warning/info categories: `{item.get('warning_issue_categories')}` / `{item.get('info_issue_categories')}`",
                    f"  - Actual verdict: `{item.get('actual_verdict')}`",
                    "  - Primary rejection reason: "
                    f"`{json.dumps(item.get('primary_rejection_reason'), sort_keys=True)}`",
                    *context_summary,
                    *concept_summary,
                ]
            )
    lines.extend(["", "## Cases", ""])
    for item in summary.get("per_case_results") or []:
        if not isinstance(item, Mapping):
            continue
        lines.append(
            "- "
            f"`{item.get('case_id')}`: verdict `{item.get('actual_verdict')}`, "
            f"semantic `{item.get('expected_semantic_label')}` -> `{item.get('actual_semantic_label')}`, "
            f"passed `{item.get('passed')}`. "
            f"{item.get('review_summary_message') or ''}"
        )
        blocking = item.get("blocking_issue_categories") or []
        warnings = item.get("warning_issue_categories") or []
        info = item.get("info_issue_categories") or []
        lines.append(
            "  - Issues: "
            f"`blocking={blocking}; warnings={warnings}; info={info}`"
        )
        if include_context_summary:
            lines.extend(_markdown_context_summary(item))
        if include_concept_summary:
            lines.extend(_markdown_concept_summary(item))
    return "\n".join(lines) + "\n"


def write_semantic_audit_report(
    summary: Mapping[str, Any],
    *,
    markdown_path: str | Path | None = None,
    json_path: str | Path | None = None,
) -> None:
    if json_path is not None:
        path = Path(json_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    if markdown_path is not None:
        path = Path(markdown_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_semantic_audit_markdown(summary), encoding="utf-8")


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
    actual_semantic_label = _actual_semantic_label(result.report, result.verdict)
    label_matches = (
        case.expected_semantic_label is None
        or case.expected_semantic_label == actual_semantic_label
    )
    issue_categories = _issue_categories_by_severity(result.report)
    return SemanticAuditResult(
        case_id=case.case_id,
        expected_semantic_label=case.expected_semantic_label,
        actual_semantic_label=actual_semantic_label,
        expected_verdict=case.expected_verdict,
        actual_verdict=result.verdict,
        expected_categories=expected_categories,
        detected_categories=detected_categories,
        blocking_issue_categories=issue_categories["fail"],
        warning_issue_categories=issue_categories["warning"],
        info_issue_categories=issue_categories["info"],
        passed=verdict_matches and categories_match and label_matches,
        primary_rejection_reason=result.report.get("primary_rejection_reason"),
        score=result.normalized_score,
        validation_report=dict(result.report) if include_validation_report else None,
        review_summary_message=_review_summary_message(result.report),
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


def _category_counts(per_case_results: Sequence[Mapping[str, Any]]) -> JsonDict:
    counts: Counter[str] = Counter()
    for item in per_case_results:
        for category in item.get("detected_categories") or []:
            counts[str(category)] += 1
    return dict(sorted(counts.items()))


def _top_semantic_failure_categories(
    per_case_results: Sequence[Mapping[str, Any]],
) -> list[JsonDict]:
    counts: Counter[str] = Counter()
    for item in per_case_results:
        for category in item.get("blocking_issue_categories") or []:
            counts[str(category)] += 1
    return [
        {"category": category, "count": count}
        for category, count in counts.most_common(8)
    ]


def _verdict_counts(per_case_results: Sequence[Mapping[str, Any]]) -> JsonDict:
    counts = Counter(
        str(item.get("actual_verdict"))
        for item in per_case_results
        if item.get("actual_verdict")
    )
    return dict(sorted(counts.items()))


def _semantic_label_counts(
    per_case_results: Sequence[Mapping[str, Any]],
    field_name: str,
) -> JsonDict:
    counts = Counter(
        str(item.get(field_name))
        for item in per_case_results
        if item.get(field_name)
    )
    return dict(sorted(counts.items()))


def _semantic_false_accept(item: Mapping[str, Any]) -> bool:
    expected = item.get("expected_semantic_label")
    if not expected or expected == "semantically_correct":
        return False
    return (
        item.get("actual_semantic_label") == "semantically_correct"
        or item.get("actual_verdict") == "HIGH_CONFIDENCE"
    )


def _semantic_false_reject(item: Mapping[str, Any]) -> bool:
    if item.get("expected_semantic_label") != "semantically_correct":
        return False
    return (
        item.get("actual_semantic_label") != "semantically_correct"
        or item.get("actual_verdict") == "REJECTED"
    )


def _expected_category_match_count(item: Mapping[str, Any]) -> int:
    detected = {str(category) for category in item.get("detected_categories") or []}
    expected = [str(category) for category in item.get("expected_categories") or []]
    return sum(1 for category in expected if category in detected)


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def _review_summary_message(report: Mapping[str, Any]) -> str | None:
    review_summary = report.get("review_summary")
    if isinstance(review_summary, Mapping):
        message = review_summary.get("message")
        if isinstance(message, str):
            return message
    return None


def _issue_categories_by_severity(report: Mapping[str, Any]) -> dict[str, list[str]]:
    result = {"fail": [], "warning": [], "info": []}
    issues = report.get("issue_taxonomy")
    if not isinstance(issues, list):
        return result
    for issue in issues:
        if not isinstance(issue, Mapping):
            continue
        category = issue.get("category")
        severity = issue.get("severity")
        if not isinstance(category, str) or severity not in result:
            continue
        if category not in result[str(severity)]:
            result[str(severity)].append(category)
    return result


def _actual_semantic_label(report: Mapping[str, Any], verdict: str) -> str:
    if report.get("error_type") == "provider_validation_error":
        return "unknown"
    hard_gates = report.get("hard_gates")
    if isinstance(hard_gates, Mapping) and hard_gates.get("passed") is False:
        return "hard_gate_failure"
    categories = set(_detected_categories(report))
    fail_categories = set(_issue_categories_by_severity(report)["fail"])
    if fail_categories.intersection(
        {
            "lean_typecheck",
            "statement_shape",
            "auto_implicit",
            "proof_placeholder",
            "hard_gate_failure",
        }
    ):
        return "hard_gate_failure"
    if "ambiguous_original" in categories:
        return "ambiguous_or_underspecified"
    if fail_categories.intersection(
        {
            "erased_core_mathematical_content",
            "extra_assumption",
            "fake_uninterpreted_predicate",
            "missing_assumption",
            "wrong_domain",
            "wrong_quantifier",
            "off_by_one",
            "schematic_hard_domain_formalization",
            "stronger_statement",
            "weaker_statement",
            "wrong_object_model",
            "wrong_conclusion",
        }
    ):
        return "semantic_mismatch"
    if verdict == "HIGH_CONFIDENCE":
        return "semantically_correct"
    if verdict == "HUMAN_REVIEW" and not fail_categories:
        return "semantically_correct"
    return "unknown"


def _markdown_context_summary(item: Mapping[str, Any]) -> list[str]:
    validation_report = item.get("validation_report")
    if not isinstance(validation_report, Mapping):
        return ["  - Context: `validation report omitted`"]

    mathlib_context = validation_report.get("mathlib_context")
    diagnostics = validation_report.get("semantic_diagnostics")
    canonical_names = _context_canonical_names(mathlib_context)
    unresolved = _context_unresolved_symbols(mathlib_context)
    tags = _diagnostic_context_tags(diagnostics)

    details: list[str] = []
    if canonical_names:
        details.append("resolved=" + ", ".join(canonical_names[:5]))
    else:
        details.append("resolved=none")
    if unresolved:
        details.append(
            "unresolved="
            + str(len(unresolved))
            + " ("
            + ", ".join(unresolved[:5])
            + ")"
        )
    else:
        details.append("unresolved=0")
    if tags:
        details.append("tags=" + ", ".join(tags[:8]))
    return ["  - Context: `" + "; ".join(details) + "`"]


def _context_canonical_names(value: Any) -> list[str]:
    if not isinstance(value, Mapping):
        return []
    resolved_items = value.get("resolved_items")
    if not isinstance(resolved_items, list):
        return []
    names: list[str] = []
    for item in resolved_items:
        if not isinstance(item, Mapping):
            continue
        canonical_name = item.get("canonical_name")
        if isinstance(canonical_name, str) and canonical_name not in names:
            names.append(canonical_name)
    return names


def _context_unresolved_symbols(value: Any) -> list[str]:
    if not isinstance(value, Mapping):
        return []
    unresolved_symbols = value.get("unresolved_symbols")
    if not isinstance(unresolved_symbols, list):
        return []
    result: list[str] = []
    for item in unresolved_symbols:
        symbol = str(item)
        if symbol and symbol not in result:
            result.append(symbol)
    return result


def _diagnostic_context_tags(value: Any) -> list[str]:
    if not isinstance(value, Mapping):
        return []
    summary = value.get("grounded_context_summary")
    if not isinstance(summary, Mapping):
        return []
    tags = summary.get("relevant_semantic_tags")
    if not isinstance(tags, list):
        return []
    result: list[str] = []
    for item in tags:
        tag = str(item)
        if tag and tag not in result:
            result.append(tag)
    return result


def _markdown_concept_summary(item: Mapping[str, Any]) -> list[str]:
    validation_report = item.get("validation_report")
    if not isinstance(validation_report, Mapping):
        return ["  - Concepts: `validation report omitted`"]

    diagnostics = validation_report.get("concept_diagnostics")
    if not isinstance(diagnostics, Mapping):
        return ["  - Concepts: `not available`"]

    expected = _concept_ids(diagnostics.get("expected_concepts"))
    actual = _concept_ids(diagnostics.get("actual_concepts"))
    missing = _string_items(diagnostics.get("missing_concepts"))
    stronger = _warning_messages(diagnostics.get("stronger_concepts"))
    weaker = _warning_messages(diagnostics.get("weaker_concepts"))
    dependency = _warning_messages(diagnostics.get("dependency_warnings"))
    model = _warning_messages(diagnostics.get("model_mismatch_warnings"))
    summary = str(diagnostics.get("summary") or "")

    details = [
        "expected=" + (", ".join(expected[:8]) if expected else "none"),
        "actual=" + (", ".join(actual[:8]) if actual else "none"),
        "missing=" + (", ".join(missing[:8]) if missing else "none"),
        "stronger=" + str(len(stronger)),
        "weaker=" + str(len(weaker)),
        "dependency_warnings=" + str(len(dependency)),
        "model_warnings=" + str(len(model)),
    ]
    if stronger:
        details.append("stronger_notes=" + " | ".join(stronger[:2]))
    if weaker:
        details.append("weaker_notes=" + " | ".join(weaker[:2]))
    if dependency:
        details.append("dependency_notes=" + " | ".join(dependency[:2]))
    if model:
        details.append("model_notes=" + " | ".join(model[:2]))
    if summary:
        details.append("summary=" + summary)
    return ["  - Concepts: `" + "; ".join(details) + "`"]


def _concept_ids(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        concept_id = item.get("concept_id")
        if isinstance(concept_id, str) and concept_id not in result:
            result.append(concept_id)
    return result


def _string_items(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = str(item)
        if text and text not in result:
            result.append(text)
    return result


def _warning_messages(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        if isinstance(item, Mapping):
            text = str(item.get("message") or item)
        else:
            text = str(item)
        if text and text not in result:
            result.append(text)
    return result
