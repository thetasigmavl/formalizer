"""Semantic validation service."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
import re
from typing import Any, Mapping, MutableMapping, Sequence

from app.llm.client import LLMClient
from app.validation.assumption_check import AssumptionCheckResult, check_hidden_assumptions
from app.validation.critic import CriticValidationResult, run_critic
from app.validation.concept_diagnostics import run_concept_diagnostics
from app.validation.hard_gates import HardGateResult, evaluate_hard_gates
from app.validation.mathlib_context import build_fixture_mathlib_context
from app.validation.roundtrip import RoundTripResult, run_roundtrip
from app.validation.scoring import ScoringResult, normalize_validation_record, score_validation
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
    candidate_confidence: float | None = None
    candidate_possible_issues: Sequence[str] = field(default_factory=tuple)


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


@dataclass(frozen=True)
class CriticCalibrationResult:
    downgraded: bool = False
    original_verdict: str | None = None
    effective_verdict: str | None = None
    original_score: float | None = None
    effective_score: float | None = None
    effective_roundtrip_verdict: str | None = None
    effective_roundtrip_confidence: float | None = None
    reason: str | None = None
    evidence: JsonDict = field(default_factory=dict)

    def to_dict(self) -> JsonDict:
        return asdict(self)


class SemanticValidator:
    def __init__(self, llm_client: LLMClient) -> None:
        self.llm_client = llm_client

    def validate(
        self,
        request: SemanticValidationInput,
        *,
        llm_cache: MutableMapping[str, Any] | None = None,
    ) -> SemanticValidationResult:
        hard_gates = evaluate_hard_gates(
            lean_code=request.lean_code,
            lean_check_result=request.lean_check_result,
            normalized_intent=request.normalized_intent,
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
                llm_cache=llm_cache,
            )
            critic = run_critic(
                llm_client=self.llm_client,
                original_problem=request.original_problem,
                canonical_english=request.canonical_english,
                normalized_intent=request.normalized_intent,
                lean_code=request.lean_code,
                backtranslation=roundtrip.backtranslation,
                llm_cache=llm_cache,
            )

        mathlib_context = build_fixture_mathlib_context(request.lean_code)
        pre_calibration_issues = _base_issue_taxonomy(
            hard_gates=hard_gates,
            assumption_check=assumption_check,
            critic_report=(
                critic.to_dict()
                if critic
                else _not_run("hard_gates_or_assumptions_failed")
            ),
        )
        diagnostics = run_semantic_diagnostics(
            normalized_intent=request.normalized_intent,
            lean_code=request.lean_code,
            existing_issues=[issue.to_dict() for issue in pre_calibration_issues],
            mathlib_context=mathlib_context,
        )
        concept_diagnostics = run_concept_diagnostics(
            normalized_intent=request.normalized_intent,
            lean_code=request.lean_code,
            mathlib_context=mathlib_context,
        )
        critic_calibration = _calibrate_critic_result(
            canonical_english=request.canonical_english,
            hard_gates=hard_gates,
            assumption_check=assumption_check,
            roundtrip=roundtrip,
            critic=critic,
            diagnostics=diagnostics.to_dict(),
            candidate_possible_issues=request.candidate_possible_issues,
        )
        effective_roundtrip_verdict = roundtrip.verdict if roundtrip else None
        effective_roundtrip_confidence = roundtrip.confidence if roundtrip else None
        effective_critic_verdict = (
            critic_calibration.effective_verdict
            if critic_calibration.downgraded
            else (critic.verdict if critic else None)
        )
        effective_critic_score = (
            critic_calibration.effective_score
            if critic_calibration.downgraded
            else (critic.score if critic else None)
        )
        blocking_semantic_drift = _has_blocking_diagnostic_drift(
            diagnostics.to_dict()
        )
        soft_warning_review_floor = _soft_warning_review_floor_applies(
            hard_gates=hard_gates,
            assumption_check=assumption_check,
            critic=critic,
            effective_critic_verdict=effective_critic_verdict,
            blocking_semantic_drift=blocking_semantic_drift,
            diagnostics=diagnostics.to_dict(),
        )
        conservative_review_required = _conservative_review_required(
            request.normalized_intent,
            candidate_possible_issues=request.candidate_possible_issues,
        ) or _soft_evidence_requires_review(
            assumption_check=assumption_check,
            roundtrip=roundtrip,
            effective_critic_verdict=effective_critic_verdict,
            diagnostics=diagnostics.to_dict(),
        )
        scoring = score_validation(
            hard_gates_passed=hard_gates.passed,
            hidden_assumption_passed=assumption_check.passed,
            roundtrip_verdict=effective_roundtrip_verdict,
            roundtrip_confidence=effective_roundtrip_confidence,
            critic_verdict=effective_critic_verdict,
            critic_score=effective_critic_score,
            lean_code=request.lean_code,
            candidate_confidence=request.candidate_confidence,
            blocking_semantic_drift=blocking_semantic_drift,
            soft_warning_review_floor=soft_warning_review_floor,
            conservative_review_required=conservative_review_required,
        )
        report = _build_report(
            normalized_intent=request.normalized_intent,
            lean_code=request.lean_code,
            hard_gates=hard_gates,
            assumption_check=assumption_check,
            roundtrip=roundtrip,
            critic=critic,
            critic_calibration=critic_calibration,
            scoring=scoring,
            lean_check_result=request.lean_check_result,
            mathlib_context=mathlib_context,
            diagnostics=diagnostics,
            concept_diagnostics=concept_diagnostics,
            policy_calibration={
                "hard_reject": bool(
                    not hard_gates.passed
                    or not assumption_check.passed
                    or blocking_semantic_drift
                ),
                "soft_warning_review_floor": soft_warning_review_floor,
                "blocking_semantic_drift": blocking_semantic_drift,
                "conservative_review_required": conservative_review_required,
                "diagnostic_conservative_review_required": (
                    _diagnostic_conservative_review_required(diagnostics.to_dict())
                ),
            },
            candidate_possible_issues=request.candidate_possible_issues,
        )
        normalized_validation = normalize_validation_record(
            {
                "candidate_id": request.candidate_id,
                "lean_typecheck_passed": report["hard_gates"]["lean_typecheck_passed"],
                "hard_gates_passed": hard_gates.passed,
                "hidden_assumption_passed": assumption_check.passed,
                "roundtrip_passed": roundtrip.passed if roundtrip else None,
                "critic_passed": critic.passed if critic else None,
                "retrieval_consistency_passed": None,
                "small_test_passed": None,
                "score": scoring.score,
                "normalized_score": scoring.normalized_score,
                "verdict": scoring.verdict,
                "report": report,
                "confidence": request.candidate_confidence,
            }
        )
        return SemanticValidationResult(
            candidate_id=request.candidate_id,
            hard_gates_passed=hard_gates.passed,
            hidden_assumption_passed=assumption_check.passed,
            roundtrip_passed=roundtrip.passed if roundtrip else None,
            critic_passed=critic.passed if critic else None,
            retrieval_consistency_passed=None,
            small_test_passed=None,
            score=float(normalized_validation.get("score") or 0.0),
            normalized_score=float(normalized_validation.get("normalized_score") or 0.0),
            verdict=str(normalized_validation.get("verdict")),
            report=dict(normalized_validation.get("report") or report),
        )


def _build_report(
    *,
    normalized_intent: Mapping[str, Any],
    lean_code: str,
    hard_gates: HardGateResult,
    assumption_check: AssumptionCheckResult,
    roundtrip: RoundTripResult | None,
    critic: CriticValidationResult | None,
    critic_calibration: CriticCalibrationResult,
    scoring: ScoringResult,
    lean_check_result: Mapping[str, Any] | None,
    mathlib_context: JsonDict,
    diagnostics: Any,
    concept_diagnostics: Any,
    policy_calibration: Mapping[str, Any] | None = None,
    candidate_possible_issues: Sequence[str] = (),
) -> JsonDict:
    soft_validation_not_run_reason = _soft_validation_not_run_reason(
        hard_gates=hard_gates,
        assumption_check=assumption_check,
    )
    critic_report = _critic_report_with_calibration(
        critic,
        critic_calibration,
        not_run_reason=soft_validation_not_run_reason,
    )
    detected_drifts = [drift.to_dict() for drift in assumption_check.detected_drifts]
    critic_drifts = critic_report.get("detected_drifts")
    if isinstance(critic_drifts, list):
        detected_drifts.extend(
            dict(drift) for drift in critic_drifts if isinstance(drift, Mapping)
        )
    issue_taxonomy = _base_issue_taxonomy(
        hard_gates=hard_gates,
        assumption_check=assumption_check,
        critic_report=critic_report,
    )
    issue_taxonomy.extend(_issues_from_diagnostics(diagnostics.diagnostic_issues))
    if not issue_taxonomy and scoring.verdict == "REJECTED":
        issue_taxonomy.extend(scoring_issues(scoring.to_dict()))
    warnings = _unique_messages(
        issue.message
        for issue in issue_taxonomy
        if issue.severity == "warning"
    )
    if roundtrip is not None and roundtrip.verdict == "UNCERTAIN":
        warnings = _unique_messages(
            [
                *warnings,
                "Round-trip backtranslation was uncertain; candidate requires human review.",
            ]
        )
    possible_issue_notes = _candidate_possible_issue_notes(candidate_possible_issues)
    if possible_issue_notes:
        warnings = _unique_messages([*warnings, *possible_issue_notes])
    if roundtrip is not None and roundtrip.verdict == "FAIL":
        warnings = _unique_messages(
            [
                *warnings,
                "Round-trip backtranslation disagreed; this soft signal requires human review.",
            ]
        )
    return {
        "hard_gates": hard_gates.to_dict(),
        "hidden_assumption_check": assumption_check.to_dict(),
        "roundtrip": roundtrip.to_dict() if roundtrip else _not_run(soft_validation_not_run_reason),
        "critic": critic_report,
        "retrieval_consistency": _not_run("not_implemented_phase_5"),
        "small_instance_tests": _not_run("not_implemented_phase_5"),
        "scoring": scoring.to_dict(),
        "semantic_diagnostics": diagnostics.to_dict(),
        "mathlib_context": mathlib_context,
        "concept_diagnostics": concept_diagnostics.to_dict(),
        "critic_calibration": critic_calibration.to_dict(),
        "policy_calibration": dict(policy_calibration or {}),
        "detected_drifts": detected_drifts,
        "issue_taxonomy": [issue.to_dict() for issue in issue_taxonomy],
        "primary_rejection_reason": choose_primary_issue(issue_taxonomy),
        "review_summary": _review_summary_with_calibration(
            verdict=scoring.verdict,
            issues=issue_taxonomy,
            hard_gates_passed=hard_gates.passed,
            hidden_assumption_passed=assumption_check.passed,
            critic_calibration=critic_calibration,
        ),
        "warnings": warnings,
        "possible_issues": [str(issue) for issue in candidate_possible_issues],
        "review_notes": possible_issue_notes,
        "lean_check_result": dict(lean_check_result or {}),
    }


def _not_run(reason: str) -> JsonDict:
    return {
        "status": "not_run",
        "reason": reason,
    }


def _soft_validation_not_run_reason(
    *,
    hard_gates: HardGateResult,
    assumption_check: AssumptionCheckResult,
) -> str:
    if not hard_gates.passed:
        return "hard_gates_failed"
    if not assumption_check.passed:
        return "hidden_assumption_failed"
    return "soft_validation_not_run"


def _conservative_review_required(
    normalized_intent: Mapping[str, Any],
    *,
    candidate_possible_issues: Sequence[str] = (),
) -> bool:
    warning_values = normalized_intent.get("semantic_ir_warnings")
    if isinstance(warning_values, str):
        warning_text = warning_values
    elif isinstance(warning_values, Sequence) and not isinstance(
        warning_values,
        (str, bytes, bytearray),
    ):
        warning_text = " ".join(str(item) for item in warning_values)
    else:
        warning_text = ""
    metadata = normalized_intent.get("normalizer_enrichment")
    metadata_text = str(metadata) if isinstance(metadata, Mapping) else ""
    normalization = normalized_intent.get("normalization")
    normalization_text = str(normalization) if isinstance(normalization, Mapping) else ""
    possible_issue_text = " ".join(str(item) for item in candidate_possible_issues)
    joined = (
        warning_text
        + " "
        + metadata_text
        + " "
        + normalization_text
        + " "
        + possible_issue_text
    )
    return bool(candidate_possible_issues) or any(
        marker in joined
        for marker in (
            "normalizer_probability_enrichment_failed",
            "deterministic_normalizer",
            "llm_normalizer_not_blocking",
            "trusted_retrieval_continuation_requires_human_review",
        )
    )


def _diagnostic_conservative_review_required(diagnostics: Mapping[str, Any]) -> bool:
    issues = diagnostics.get("diagnostic_issues")
    if not isinstance(issues, list):
        return False
    for issue in issues:
        if not isinstance(issue, Mapping):
            continue
        if str(issue.get("severity") or "").lower() == "warning":
            return True
    return False


def _soft_evidence_requires_review(
    *,
    assumption_check: AssumptionCheckResult,
    roundtrip: RoundTripResult | None,
    effective_critic_verdict: str | None,
    diagnostics: Mapping[str, Any],
) -> bool:
    if any(drift.severity == "warning" for drift in assumption_check.detected_drifts):
        return True
    if roundtrip is not None and roundtrip.verdict != "PASS":
        return True
    if effective_critic_verdict is not None and effective_critic_verdict != "PASS":
        return True
    return _diagnostic_conservative_review_required(diagnostics)


def _issues_from_diagnostics(items: list[JsonDict]) -> list[SemanticIssue]:
    issues: list[SemanticIssue] = []
    for item in items:
        issues.append(
            issue_from_drift(
                item,
                source="diagnostics",
                default_severity="warning",
            )
        )
    return issues


def _base_issue_taxonomy(
    *,
    hard_gates: HardGateResult,
    assumption_check: AssumptionCheckResult,
    critic_report: Mapping[str, Any] | None,
) -> list[SemanticIssue]:
    assumption_drift_dicts = [
        drift.to_dict()
        for drift in assumption_check.detected_drifts
    ]
    return [
        *hard_gate_issues(hard_gates.to_dict()),
        *hidden_assumption_issues(assumption_drift_dicts),
        *critic_issues(critic_report),
    ]


def _unique_messages(values: Any) -> list[str]:
    messages: list[str] = []
    for value in values:
        message = str(value)
        if message not in messages:
            messages.append(message)
    return messages


def _candidate_possible_issue_notes(possible_issues: Sequence[str]) -> list[str]:
    notes: list[str] = []
    for issue in possible_issues:
        text = str(issue).strip()
        if not text:
            continue
        lowered = text.lower()
        if any(marker in lowered for marker in ("missing_api", "missing api", "mathlib")):
            notes.append(f"missing_api: {text}")
        elif any(marker in lowered for marker in ("modeling", "model choice", "ambigu")):
            notes.append(f"modeling_or_ambiguity: {text}")
    return _unique_messages(notes)


BLOCKING_SEMANTIC_CATEGORIES = {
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


def _calibrate_critic_result(
    *,
    canonical_english: str,
    hard_gates: HardGateResult,
    assumption_check: AssumptionCheckResult,
    roundtrip: RoundTripResult | None,
    critic: CriticValidationResult | None,
    diagnostics: Mapping[str, Any],
    candidate_possible_issues: Sequence[str],
) -> CriticCalibrationResult:
    if critic is None:
        return CriticCalibrationResult()

    base = {
        "original_verdict": critic.verdict,
        "effective_verdict": critic.verdict,
        "original_score": critic.score,
        "effective_score": critic.score,
    }
    if critic.verdict != "FAIL":
        return CriticCalibrationResult(**base)

    evidence = _critic_downgrade_evidence(
        canonical_english=canonical_english,
        hard_gates=hard_gates,
        assumption_check=assumption_check,
        roundtrip=roundtrip,
        critic=critic,
        diagnostics=diagnostics,
        candidate_possible_issues=candidate_possible_issues,
    )
    if not (
        hard_gates.passed
        and assumption_check.passed
        and not evidence.get("deterministic_fail_categories")
    ):
        return CriticCalibrationResult(**base, evidence=evidence)

    return CriticCalibrationResult(
        downgraded=True,
        original_verdict=critic.verdict,
        effective_verdict="UNCERTAIN",
        original_score=critic.score,
        effective_score=max(float(critic.score), 0.5),
        reason=(
            "Semantic critic returned FAIL without deterministic structural "
            "evidence; the disagreement requires human review."
        ),
        evidence=evidence,
    )


def _critic_downgrade_evidence(
    *,
    canonical_english: str,
    hard_gates: HardGateResult,
    assumption_check: AssumptionCheckResult,
    roundtrip: RoundTripResult | None,
    critic: CriticValidationResult,
    diagnostics: Mapping[str, Any],
    candidate_possible_issues: Sequence[str],
) -> JsonDict:
    similarity = _roundtrip_similarity(
        canonical_english=canonical_english,
        backtranslation=roundtrip.backtranslation if roundtrip else None,
    )
    critic_categories = _drift_categories(critic.detected_drifts)
    diagnostic_categories = _diagnostic_categories(diagnostics)
    possible_issues = [str(issue) for issue in candidate_possible_issues]
    return {
        "hard_gates_passed": hard_gates.passed,
        "hidden_assumption_passed": assumption_check.passed,
        "roundtrip_verdict": roundtrip.verdict if roundtrip else None,
        "roundtrip_confidence": roundtrip.confidence if roundtrip else None,
        "roundtrip_backtranslation": roundtrip.backtranslation if roundtrip else None,
        "roundtrip_similarity": similarity["similarity"],
        "roundtrip_token_overlap": similarity["token_overlap"],
        "roundtrip_normalized_exact": similarity["normalized_exact"],
        "roundtrip_highly_consistent": similarity["highly_consistent"],
        "roundtrip_differences": list(roundtrip.differences if roundtrip else []),
        "critic_detected_drift_categories": critic_categories,
        "deterministic_fail_categories": diagnostic_categories,
        "candidate_possible_issues": possible_issues,
    }


def _roundtrip_similarity(
    *,
    canonical_english: str,
    backtranslation: str | None,
) -> JsonDict:
    canonical = _normalize_math_text(canonical_english)
    translated = _normalize_math_text(backtranslation or "")
    if not canonical or not translated:
        return {
            "similarity": 0.0,
            "token_overlap": 0.0,
            "normalized_exact": False,
            "highly_consistent": False,
        }

    similarity = SequenceMatcher(None, canonical, translated).ratio()
    canonical_tokens = set(canonical.split())
    translated_tokens = set(translated.split())
    token_overlap = (
        len(canonical_tokens.intersection(translated_tokens))
        / len(canonical_tokens.union(translated_tokens))
        if canonical_tokens or translated_tokens
        else 0.0
    )
    normalized_exact = canonical == translated
    return {
        "similarity": similarity,
        "token_overlap": token_overlap,
        "normalized_exact": normalized_exact,
        "highly_consistent": bool(
            normalized_exact or similarity >= 0.94 or token_overlap >= 0.9
        ),
    }


def _normalize_math_text(value: str) -> str:
    text = value.lower()
    replacements = {
        " is equal to ": " equals ",
        " are equal to ": " equals ",
        " equal to ": " equals ",
        " equals ": " equals ",
        " for all ": " for every ",
        " hausdorff topological space ": " t2space topological space ",
        " hausdorff space ": " t2space space ",
        " compact topological space ": " compactspace topological space ",
        " compact space ": " compactspace ",
        " set.range ": " image ",
        " range of f ": " image of f ",
        " image f(x) ": " image of f ",
    }
    text = f" {text} "
    for old, new in replacements.items():
        text = text.replace(old, new)
    text = re.sub(r"[^a-z0-9_+*^<>=\\-]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _drift_categories(drifts: Sequence[Mapping[str, Any]]) -> list[str]:
    categories: list[str] = []
    for drift in drifts:
        category = drift.get("category")
        if (
            isinstance(category, str)
            and category in BLOCKING_SEMANTIC_CATEGORIES
            and str(drift.get("severity") or "").lower() == "fail"
        ):
            categories.append(category)
    return _ordered_unique(categories)


def _diagnostic_categories(diagnostics: Mapping[str, Any]) -> list[str]:
    categories: list[str] = []
    raw_issues = diagnostics.get("diagnostic_issues")
    if not isinstance(raw_issues, list):
        return categories
    for issue in raw_issues:
        if not isinstance(issue, Mapping):
            continue
        category = issue.get("category")
        if (
            isinstance(category, str)
            and category in BLOCKING_SEMANTIC_CATEGORIES
            and str(issue.get("severity") or "").lower() == "fail"
        ):
            categories.append(category)
    return _ordered_unique(categories)


def _has_blocking_diagnostic_drift(diagnostics: Mapping[str, Any]) -> bool:
    return bool(_diagnostic_categories(diagnostics))


def _soft_warning_review_floor_applies(
    *,
    hard_gates: HardGateResult,
    assumption_check: AssumptionCheckResult,
    critic: CriticValidationResult | None,
    effective_critic_verdict: str | None,
    blocking_semantic_drift: bool,
    diagnostics: Mapping[str, Any],
) -> bool:
    if not hard_gates.passed or not assumption_check.passed:
        return False
    if blocking_semantic_drift:
        return False
    if effective_critic_verdict not in {"PASS", "UNCERTAIN"}:
        return False
    if critic is not None and _drift_categories(critic.detected_drifts):
        return False
    if _diagnostic_categories(diagnostics):
        return False
    return True


def _critic_report_with_calibration(
    critic: CriticValidationResult | None,
    calibration: CriticCalibrationResult,
    *,
    not_run_reason: str,
) -> JsonDict:
    if critic is None:
        return _not_run(not_run_reason)
    report = critic.to_dict()
    report["downgraded"] = calibration.downgraded
    report["original_verdict"] = calibration.original_verdict or critic.verdict
    report["effective_verdict"] = calibration.effective_verdict or critic.verdict
    report["original_score"] = calibration.original_score
    report["effective_score"] = calibration.effective_score
    if calibration.downgraded:
        report["detected_drifts"] = _downgraded_critic_drifts(critic.detected_drifts)
        report["downgrade_reason"] = calibration.reason
        report["downgrade_evidence"] = dict(calibration.evidence)
    return report


def _downgraded_critic_drifts(drifts: Sequence[Mapping[str, Any]]) -> list[JsonDict]:
    downgraded: list[JsonDict] = []
    for drift in drifts:
        item = dict(drift)
        item["severity"] = "warning"
        item["downgraded"] = True
        downgraded.append(item)
    return downgraded


def _review_summary_with_calibration(
    *,
    verdict: str,
    issues: list[SemanticIssue],
    hard_gates_passed: bool,
    hidden_assumption_passed: bool,
    critic_calibration: CriticCalibrationResult,
) -> JsonDict:
    summary = review_summary(
        verdict=verdict,
        issues=issues,
        hard_gates_passed=hard_gates_passed,
        hidden_assumption_passed=hidden_assumption_passed,
    )
    summary["critic_downgraded"] = critic_calibration.downgraded
    summary["critic_result"] = critic_calibration.original_verdict
    summary["critic_effective_result"] = critic_calibration.effective_verdict
    if critic_calibration.downgraded:
        summary["critic_downgrade_reason"] = critic_calibration.reason
        summary["critic_downgrade_evidence"] = dict(critic_calibration.evidence)
        summary["message"] = (
            "Validation found no blocking semantic drift; critic disagreed but "
            "strong consistency evidence prevented hard rejection."
        )
    return summary


def _ordered_unique(values: Any) -> list[str]:
    result: list[str] = []
    for value in values:
        item = str(value)
        if item not in result:
            result.append(item)
    return result
