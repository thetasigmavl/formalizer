"""Semantic validation service."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

from app.llm.client import LLMClient
from app.validation.assumption_check import AssumptionCheckResult, check_hidden_assumptions
from app.validation.critic import CriticValidationResult, run_critic
from app.validation.concept_diagnostics import run_concept_diagnostics
from app.validation.hard_gates import HardGateResult, evaluate_hard_gates
from app.validation.mathlib_context import build_fixture_mathlib_context
from app.validation.roundtrip import RoundTripResult, run_roundtrip
from app.validation.scoring import ScoringResult, score_validation
from app.validation.semantic_diagnostics import run_semantic_diagnostics
from app.validation.taxonomy import (
    SemanticIssue,
    choose_primary_issue,
    critic_issues,
    hard_gate_issues,
    hidden_assumption_issues,
    issue_from_drift,
    review_summary,
    scoring_issues,
)


JsonDict = dict[str, Any]


@dataclass(frozen=True)
class SemanticValidationInput:
    candidate_id: str
    original_problem: str
    canonical_english: str
    normalized_intent: Mapping[str, Any]
    lean_code: str
    lean_check_result: Mapping[str, Any] | None


@dataclass(frozen=True)
class SemanticValidationResult:
    candidate_id: str
    hard_gates_passed: bool
    hidden_assumption_passed: bool
    roundtrip_passed: bool | None
    critic_passed: bool | None
    retrieval_consistency_passed: bool | None
    small_test_passed: bool | None
    score: float
    normalized_score: float
    verdict: str
    report: JsonDict

    def to_validation_run(self) -> JsonDict:
        return {
            "candidate_id": self.candidate_id,
            "lean_typecheck_passed": self.report["hard_gates"]["lean_typecheck_passed"],
            "hard_gates_passed": self.hard_gates_passed,
            "hidden_assumption_passed": self.hidden_assumption_passed,
            "roundtrip_passed": self.roundtrip_passed,
            "critic_passed": self.critic_passed,
            "retrieval_consistency_passed": self.retrieval_consistency_passed,
            "small_test_passed": self.small_test_passed,
            "score": self.score,
            "normalized_score": self.normalized_score,
            "verdict": self.verdict,
            "report": self.report,
        }

    def to_dict(self) -> JsonDict:
        return self.to_validation_run()


class SemanticValidator:
    def __init__(self, llm_client: LLMClient) -> None:
        self.llm_client = llm_client

    def validate(self, request: SemanticValidationInput) -> SemanticValidationResult:
        hard_gates = evaluate_hard_gates(
            lean_code=request.lean_code,
            lean_check_result=request.lean_check_result,
        )
        assumption_check = check_hidden_assumptions(
            normalized_intent=request.normalized_intent,
            lean_code=request.lean_code,
        )

        roundtrip: RoundTripResult | None = None
        critic: CriticValidationResult | None = None
        if hard_gates.passed and assumption_check.passed:
            roundtrip = run_roundtrip(
                llm_client=self.llm_client,
                lean_code=request.lean_code,
                canonical_english=request.canonical_english,
            )
            critic = run_critic(
                llm_client=self.llm_client,
                original_problem=request.original_problem,
                canonical_english=request.canonical_english,
                normalized_intent=request.normalized_intent,
                lean_code=request.lean_code,
                backtranslation=roundtrip.backtranslation,
            )

        scoring = score_validation(
            hard_gates_passed=hard_gates.passed,
            hidden_assumption_passed=assumption_check.passed,
            roundtrip_verdict=roundtrip.verdict if roundtrip else None,
            roundtrip_confidence=roundtrip.confidence if roundtrip else None,
            critic_verdict=critic.verdict if critic else None,
            critic_score=critic.score if critic else None,
            lean_code=request.lean_code,
        )
        report = _build_report(
            normalized_intent=request.normalized_intent,
            lean_code=request.lean_code,
            hard_gates=hard_gates,
            assumption_check=assumption_check,
            roundtrip=roundtrip,
            critic=critic,
            scoring=scoring,
            lean_check_result=request.lean_check_result,
        )
        return SemanticValidationResult(
            candidate_id=request.candidate_id,
            hard_gates_passed=hard_gates.passed,
            hidden_assumption_passed=assumption_check.passed,
            roundtrip_passed=roundtrip.passed if roundtrip else None,
            critic_passed=critic.passed if critic else None,
            retrieval_consistency_passed=None,
            small_test_passed=None,
            score=scoring.score,
            normalized_score=scoring.normalized_score,
            verdict=scoring.verdict,
            report=report,
        )


def _build_report(
    *,
    normalized_intent: Mapping[str, Any],
    lean_code: str,
    hard_gates: HardGateResult,
    assumption_check: AssumptionCheckResult,
    roundtrip: RoundTripResult | None,
    critic: CriticValidationResult | None,
    scoring: ScoringResult,
    lean_check_result: Mapping[str, Any] | None,
) -> JsonDict:
    detected_drifts = [drift.to_dict() for drift in assumption_check.detected_drifts]
    if critic is not None:
        detected_drifts.extend(critic.detected_drifts)
    critic_report = critic.to_dict() if critic else _not_run("hard_gates_or_assumptions_failed")
    issue_taxonomy = [
        *hard_gate_issues(hard_gates.to_dict()),
        *hidden_assumption_issues(detected_drifts[: len(assumption_check.detected_drifts)]),
        *critic_issues(critic_report),
    ]
    mathlib_context = build_fixture_mathlib_context(lean_code)
    diagnostics = run_semantic_diagnostics(
        normalized_intent=normalized_intent,
        lean_code=lean_code,
        existing_issues=[issue.to_dict() for issue in issue_taxonomy],
        mathlib_context=mathlib_context,
    )
    concept_diagnostics = run_concept_diagnostics(
        normalized_intent=normalized_intent,
        lean_code=lean_code,
        mathlib_context=mathlib_context,
    )
    issue_taxonomy.extend(_issues_from_diagnostics(diagnostics.diagnostic_issues))
    if not issue_taxonomy and scoring.verdict == "REJECTED":
        issue_taxonomy.extend(scoring_issues(scoring.to_dict()))
    warnings = _unique_messages(
        issue.message
        for issue in issue_taxonomy
        if issue.severity == "warning"
    )
    return {
        "hard_gates": hard_gates.to_dict(),
        "hidden_assumption_check": assumption_check.to_dict(),
        "roundtrip": roundtrip.to_dict() if roundtrip else _not_run("hard_gates_or_assumptions_failed"),
        "critic": critic_report,
        "retrieval_consistency": _not_run("not_implemented_phase_5"),
        "small_instance_tests": _not_run("not_implemented_phase_5"),
        "scoring": scoring.to_dict(),
        "semantic_diagnostics": diagnostics.to_dict(),
        "mathlib_context": mathlib_context,
        "concept_diagnostics": concept_diagnostics.to_dict(),
        "detected_drifts": detected_drifts,
        "issue_taxonomy": [issue.to_dict() for issue in issue_taxonomy],
        "primary_rejection_reason": choose_primary_issue(issue_taxonomy),
        "review_summary": review_summary(
            verdict=scoring.verdict,
            issues=issue_taxonomy,
            hard_gates_passed=hard_gates.passed,
            hidden_assumption_passed=assumption_check.passed,
        ),
        "warnings": warnings,
        "lean_check_result": dict(lean_check_result or {}),
    }


def _not_run(reason: str) -> JsonDict:
    return {
        "status": "not_run",
        "reason": reason,
    }


def _issues_from_diagnostics(items: list[JsonDict]) -> list[SemanticIssue]:
    return [
        issue_from_drift(item, source="diagnostics", default_severity="warning")
        for item in items
    ]


def _unique_messages(values: Any) -> list[str]:
    messages: list[str] = []
    for value in values:
        message = str(value)
        if message not in messages:
            messages.append(message)
    return messages
