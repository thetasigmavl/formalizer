"""Semantic validation issue taxonomy helpers."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable, Mapping


JsonDict = dict[str, Any]

DRIFT_CATEGORIES = {
    "extra_assumption",
    "missing_assumption",
    "wrong_domain",
    "wrong_quantifier",
    "off_by_one",
    "stronger_statement",
    "weaker_statement",
    "wrong_object_model",
    "wrong_conclusion",
    "ambiguous_original",
}

ISSUE_CATEGORIES = DRIFT_CATEGORIES | {
    "erased_core_mathematical_content",
    "fake_uninterpreted_predicate",
    "lean_typecheck",
    "statement_shape",
    "auto_implicit",
    "proof_placeholder",
    "hard_gate_failure",
    "critic_failure",
    "low_semantic_score",
    "import_strategy",
    "missing_api",
    "modeling_choice",
    "equivalent_formalization",
    "alternative_equivalent_formalization",
    "style_issue",
    "provider_validation_error",
    "schematic_hard_domain_formalization",
}

SEVERITIES = {"fail", "warning", "info"}
SOURCES = {"hard_gate", "hidden_assumption", "critic", "audit", "scoring", "diagnostics"}


@dataclass(frozen=True)
class SemanticIssue:
    category: str
    severity: str
    source: str
    message: str
    evidence: Any | None = None

    def to_dict(self) -> JsonDict:
        return asdict(self)


def issue_from_drift(
    drift: Mapping[str, Any],
    *,
    source: str,
    default_severity: str = "warning",
    force_severity: str | None = None,
) -> SemanticIssue:
    category = str(drift.get("category") or "critic_failure")
    normalized_category = _normalize_category(category)
    severity = force_severity or str(drift.get("severity") or default_severity)
    if normalized_category == "ambiguous_original":
        severity = "warning"
    return SemanticIssue(
        category=normalized_category,
        severity=_normalize_severity(severity, default=default_severity),
        source=_normalize_source(source),
        message=str(drift.get("message") or category),
        evidence=drift.get("evidence"),
    )


def hard_gate_issues(hard_gate_report: Mapping[str, Any]) -> list[SemanticIssue]:
    if hard_gate_report.get("passed") is True:
        return []

    issues: list[SemanticIssue] = []
    raw_issues = hard_gate_report.get("issues")
    if isinstance(raw_issues, list):
        for issue in raw_issues:
            if not isinstance(issue, Mapping):
                continue
            gate = str(issue.get("gate") or "hard_gate_failure")
            reason = str(issue.get("reason") or "").strip()
            message = str(issue.get("message") or "Hard gate failed.")
            if reason:
                message = f"{message} Reason: {reason}."
            issues.append(
                SemanticIssue(
                    category=_hard_gate_category(gate),
                    severity="fail",
                    source="hard_gate",
                    message=message,
                    evidence=dict(issue),
                )
            )

    if not issues:
        issues.append(
            SemanticIssue(
                category="hard_gate_failure",
                severity="fail",
                source="hard_gate",
                message="One or more deterministic hard gates failed.",
                evidence=dict(hard_gate_report),
            )
        )
    return issues


def hidden_assumption_issues(drifts: Iterable[Mapping[str, Any]]) -> list[SemanticIssue]:
    return [
        issue_from_drift(drift, source="hidden_assumption", default_severity="fail")
        for drift in drifts
    ]


def critic_issues(critic_report: Mapping[str, Any] | None) -> list[SemanticIssue]:
    if not critic_report or critic_report.get("status") == "not_run":
        return []

    verdict = str(
        critic_report.get("effective_verdict")
        or critic_report.get("verdict")
        or ""
    ).upper()
    force_severity = "fail" if verdict == "FAIL" else None
    default_severity = "warning" if verdict == "UNCERTAIN" else "info"
    issues: list[SemanticIssue] = []
    raw_drifts = critic_report.get("detected_drifts")
    if isinstance(raw_drifts, list):
        for drift in raw_drifts:
            if isinstance(drift, Mapping):
                issues.append(
                    issue_from_drift(
                        drift,
                        source="critic",
                        default_severity=default_severity,
                        force_severity=force_severity,
                    )
                )

    if verdict == "FAIL" and not any(issue.severity == "fail" for issue in issues):
        issues.append(
            SemanticIssue(
                category="critic_failure",
                severity="fail",
                source="critic",
                message=_first_reason(critic_report) or "Semantic critic returned FAIL.",
                evidence=dict(critic_report),
            )
        )

    if verdict == "UNCERTAIN" and not issues:
        issues.append(
            SemanticIssue(
                category=(
                    "critic_failure"
                    if critic_report.get("downgraded") is True
                    else "ambiguous_original"
                ),
                severity="warning",
                source="critic",
                message=(
                    str(critic_report.get("downgrade_reason") or "")
                    or _first_reason(critic_report)
                    or "Semantic critic was uncertain."
                ),
                evidence=dict(critic_report),
            )
        )

    return issues


def scoring_issues(scoring_report: Mapping[str, Any]) -> list[SemanticIssue]:
    if scoring_report.get("verdict") != "REJECTED":
        return []
    return [
        SemanticIssue(
            category="low_semantic_score",
            severity="fail",
            source="scoring",
            message="Validation score is below the production threshold.",
            evidence=dict(scoring_report),
        )
    ]


def choose_primary_issue(issues: Iterable[SemanticIssue]) -> JsonDict | None:
    priority = {
        "hard_gate": 0,
        "hidden_assumption": 1,
        "critic": 2,
        "scoring": 3,
        "diagnostics": 4,
        "audit": 5,
    }
    materialized = list(issues)
    fail_issues = [issue for issue in materialized if issue.severity == "fail"]
    if fail_issues:
        selected = min(fail_issues, key=lambda issue: priority.get(issue.source, 99))
        return selected.to_dict()
    return None


def review_summary(
    *,
    verdict: str,
    issues: Iterable[SemanticIssue],
    hard_gates_passed: bool,
    hidden_assumption_passed: bool,
) -> JsonDict:
    materialized = list(issues)
    fail_categories = _unique_categories(issue for issue in materialized if issue.severity == "fail")
    warning_categories = _unique_categories(
        issue for issue in materialized if issue.severity == "warning"
    )
    return {
        "verdict": verdict,
        "hard_gates_passed": hard_gates_passed,
        "hidden_assumption_passed": hidden_assumption_passed,
        "fail_categories": fail_categories,
        "warning_categories": warning_categories,
        "message": _summary_message(
            verdict=verdict,
            fail_categories=fail_categories,
            warning_categories=warning_categories,
        ),
    }


def _hard_gate_category(gate: str) -> str:
    if gate == "lean_typecheck":
        return "lean_typecheck"
    if gate == "statement_shape":
        return "statement_shape"
    if gate == "auto_implicit_false":
        return "auto_implicit"
    if gate == "proof_placeholder":
        return "proof_placeholder"
    return "hard_gate_failure"


def _normalize_category(category: str) -> str:
    return category if category in ISSUE_CATEGORIES else "critic_failure"


def _normalize_severity(severity: str, *, default: str) -> str:
    return severity if severity in SEVERITIES else default


def _normalize_source(source: str) -> str:
    return source if source in SOURCES else "audit"


def _first_reason(report: Mapping[str, Any]) -> str | None:
    reasons = report.get("reasons")
    if isinstance(reasons, list):
        for reason in reasons:
            if isinstance(reason, str) and reason.strip():
                return reason
    return None


def _unique_categories(issues: Iterable[SemanticIssue]) -> list[str]:
    categories: list[str] = []
    for issue in issues:
        if issue.category not in categories:
            categories.append(issue.category)
    return categories


def _summary_message(
    *,
    verdict: str,
    fail_categories: list[str],
    warning_categories: list[str],
) -> str:
    if fail_categories:
        return "Validation found blocking semantic or hard-gate issues: " + ", ".join(
            fail_categories
        )
    if warning_categories:
        return "Validation passed hard gates but has reviewer warnings: " + ", ".join(
            warning_categories
        )
    if verdict in {"HIGH_CONFIDENCE", "HUMAN_REVIEW"}:
        return "Validation found no blocking semantic drift; human review is still required."
    return "Validation completed with no classified semantic drift."
