"""Semantic validation scoring."""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping


JsonDict = dict[str, Any]
ROUNDTRIP_POINTS = 30.0
CRITIC_POINTS = 25.0
STYLE_POINTS = 10.0
IMPLEMENTED_MAX_POINTS = ROUNDTRIP_POINTS + CRITIC_POINTS + STYLE_POINTS
REJECTED_SCORE_CAP = 0.54
REVIEWABLE_SCORE_FLOOR = 0.75
HIGH_CONFIDENCE_SCORE_FLOOR = 0.88
ACCEPTABLE_REVIEW_VERDICTS = frozenset({"HUMAN_REVIEW", "HIGH_CONFIDENCE"})
REVIEWABLE_VALIDATION_VERDICTS = frozenset({"HUMAN_REVIEW", "HIGH_CONFIDENCE"})
REVIEWABLE_ROUNDTRIP_VERDICTS = frozenset({"PASS", "UNCERTAIN"})
VALIDATION_SCORE_THRESHOLDS = {
    "rejected": 0.55,
    "reviewable_floor": REVIEWABLE_SCORE_FLOOR,
    "high_confidence": HIGH_CONFIDENCE_SCORE_FLOOR,
}
BLOCKING_REJECTION_REASONS = frozenset(
    {
        "auto_implicit",
        "critic_failure",
        "erased_core_mathematical_content",
        "extra_assumption",
        "fake_uninterpreted_predicate",
        "hard_gate_failure",
        "lean_typecheck",
        "malformed_theorem_statement",
        "missing_assumption",
        "off_by_one",
        "proof_placeholder",
        "provider_validation_error",
        "schematic_hard_domain_formalization",
        "statement_shape",
        "stronger_statement",
        "weaker_statement",
        "wrong_conclusion",
        "wrong_domain",
        "wrong_object_model",
        "wrong_quantifier",
        "fatal_provider_error",
        "fatal_worker_error",
        "missing_reviewable_candidate",
    }
)
BLOCKING_VALIDATION_CATEGORIES = frozenset(
    {
        "auto_implicit",
        "critic_failure",
        "erased_core_mathematical_content",
        "extra_assumption",
        "fake_uninterpreted_predicate",
        "hard_gate_failure",
        "lean_typecheck",
        "missing_assumption",
        "off_by_one",
        "proof_placeholder",
        "provider_validation_error",
        "schematic_hard_domain_formalization",
        "statement_shape",
        "stronger_statement",
        "weaker_statement",
        "wrong_conclusion",
        "wrong_domain",
        "wrong_object_model",
        "wrong_quantifier",
    }
)
BLOCKING_WARNING_DRIFT_CATEGORIES = frozenset(
    {
        "extra_assumption",
        "missing_assumption",
        "off_by_one",
        "stronger_statement",
        "weaker_statement",
        "wrong_conclusion",
        "wrong_domain",
        "wrong_object_model",
        "wrong_quantifier",
    }
)
BLOCKING_REJECTION_MESSAGES = {
    "No generated Lean candidate passed the checker",
    "No generated Lean candidate passed semantic validation",
}


@dataclass(frozen=True)
class ScoreBreakdown:
    round_trip: float
    critic: float
    style_import_quality: float
    retrieval_consistency: None = None
    small_instance_tests: None = None
    implemented_max_points: float = IMPLEMENTED_MAX_POINTS
    earned_points: float = 0.0
    normalized_score: float = 0.0
    raw_earned_points: float = 0.0
    raw_normalized_score: float = 0.0
    not_run: list[str] = field(default_factory=lambda: ["retrieval_consistency", "small_instance_tests"])

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class ScoringResult:
    score: float
    normalized_score: float
    verdict: str
    breakdown: ScoreBreakdown
    raw_score: float
    raw_normalized_score: float
    score_adjustments: list[JsonDict] = field(default_factory=list)

    def to_dict(self) -> JsonDict:
        return {
            "score": self.score,
            "normalized_score": self.normalized_score,
            "verdict": self.verdict,
            "raw_score": self.raw_score,
            "raw_normalized_score": self.raw_normalized_score,
            "score_adjustments": list(self.score_adjustments),
            "breakdown": self.breakdown.to_dict(),
        }


def validation_verdict_for_score(normalized_score: float) -> str:
    if normalized_score < 0.55:
        return "REJECTED"
    if normalized_score < 0.75:
        return "NEEDS_REPAIR"
    if normalized_score < 0.88:
        return "HUMAN_REVIEW"
    return "HIGH_CONFIDENCE"


def candidate_is_reviewable(candidate: Any) -> bool:
    normalized = _normalize_candidate_validation(candidate)
    return bool(normalized["reviewable"])


def candidate_selection_key(candidate: Any) -> tuple[float, float, float, float, float, float, float]:
    normalized = _normalize_candidate_validation(candidate)
    return (
        1.0 if normalized["passed_lean"] else 0.0,
        1.0 if normalized["hard_gates_passed"] else 0.0,
        1.0 if not normalized["blocking_semantic_drift"] else 0.0,
        float(normalized["critic_rank"]),
        float(_verdict_rank(normalized["validation_verdict"])),
        float(normalized["validation_score"] or 0.0),
        float(normalized["confidence"]),
    )


def blocking_rejection_reasons(candidate: Any) -> list[str]:
    normalized = _normalize_candidate_validation(candidate)
    return list(normalized["blocking_rejection_reasons"])


def normalize_validation_record(validation: Mapping[str, Any]) -> JsonDict:
    record = copy.deepcopy(dict(validation))
    report = record.get("report")
    if not isinstance(report, Mapping):
        return record

    policy = _normalize_validation_policy(record, report)
    raw_score = policy["raw_score"]
    raw_normalized_score = policy["raw_normalized_score"]
    raw_verdict = policy["raw_verdict"]
    normalized_score, verdict, adjustments = _apply_validation_policy(
        raw_score=raw_score,
        raw_verdict=raw_verdict,
        hard_gates_passed=policy["hard_gates_passed"],
        hidden_assumption_passed=policy["hidden_assumption_passed"],
        roundtrip_verdict=policy["roundtrip_verdict"],
        roundtrip_confidence=policy["roundtrip_confidence"],
        critic_verdict=policy["critic_verdict"],
        critic_score=policy["critic_score"],
        candidate_confidence=policy["confidence"],
        blocking_semantic_drift=policy["blocking_semantic_drift"],
        soft_warning_review_floor=policy["soft_warning_review_floor"],
        conservative_review_required=policy["conservative_review_required"],
    )
    explicit_final_verdict = _coerce_verdict(
        _report_scoring_verdict(report)
        if _report_scoring_verdict(report) is not None
        else record.get("validation_verdict")
        if record.get("validation_verdict") is not None
        else record.get("verdict")
        if record.get("verdict") is not None
        else None
    )
    explicit_final_score = _coerce_score(
        record.get("validation_score")
        if record.get("validation_score") is not None
        else record.get("normalized_score")
        if record.get("normalized_score") is not None
        else record.get("score")
        if record.get("score") is not None
        else _report_scoring_score(report)
    )
    final_verdict = verdict
    if not policy["blocking_rejection_reasons"] and explicit_final_verdict is not None:
        if _verdict_rank(explicit_final_verdict) > _verdict_rank(final_verdict):
            final_verdict = explicit_final_verdict
    if final_verdict == "REJECTED":
        normalized_score = min(normalized_score, REJECTED_SCORE_CAP)
    elif final_verdict in REVIEWABLE_VALIDATION_VERDICTS:
        normalized_score = max(
            normalized_score,
            explicit_final_score,
            _floor_for_verdict(final_verdict),
        )
    synced_report = _sync_validation_report_scoring(
        report,
        raw_score=raw_score,
        raw_normalized_score=raw_normalized_score,
        raw_verdict=raw_verdict,
        score=normalized_score,
        normalized_score=normalized_score,
        verdict=final_verdict,
    )
    record["raw_score"] = raw_score
    record["raw_normalized_score"] = raw_normalized_score
    record["raw_verdict"] = raw_verdict
    record["score"] = normalized_score
    record["normalized_score"] = normalized_score
    record["validation_score"] = normalized_score
    record["verdict"] = final_verdict
    record["validation_verdict"] = final_verdict
    record["report"] = synced_report
    record["reviewable"] = (
        final_verdict in REVIEWABLE_VALIDATION_VERDICTS
        and policy["passed_lean"]
        and policy["hard_gates_passed"]
        and policy["hidden_assumption_passed"]
        and not policy["blocking_semantic_drift"]
    )
    record["normalized_validation"] = {
        **policy,
        "raw_score": raw_score,
        "raw_normalized_score": raw_normalized_score,
        "raw_verdict": raw_verdict,
        "normalized_score": normalized_score,
        "validation_score": normalized_score,
        "verdict": final_verdict,
        "validation_verdict": final_verdict,
        "final_score": normalized_score,
        "final_verdict": final_verdict,
        "reviewable": record["reviewable"],
    }
    record["blocking_rejection_reasons"] = list(policy["blocking_rejection_reasons"])
    record["passed_lean"] = policy["passed_lean"]
    record["hard_gates_passed"] = policy["hard_gates_passed"]
    record["hidden_assumption_passed"] = policy["hidden_assumption_passed"]
    record["blocking_semantic_drift"] = policy["blocking_semantic_drift"]
    record["critic_rank"] = policy["critic_rank"]
    record["roundtrip_verdict"] = policy["roundtrip_verdict"]
    record["roundtrip_confidence"] = policy["roundtrip_confidence"]
    record["critic_verdict"] = policy["critic_verdict"]
    record["critic_score"] = policy["critic_score"]
    record["confidence"] = policy["confidence"]
    if adjustments:
        record["score_adjustments"] = adjustments
    record["adjusted_score"] = normalized_score
    return record


def score_validation(
    *,
    hard_gates_passed: bool,
    hidden_assumption_passed: bool,
    roundtrip_verdict: str | None,
    roundtrip_confidence: float | None,
    critic_verdict: str | None,
    critic_score: float | None,
    lean_code: str,
    candidate_confidence: float | None = None,
    blocking_semantic_drift: bool = False,
    soft_warning_review_floor: bool = False,
    conservative_review_required: bool = False,
) -> ScoringResult:
    if not hard_gates_passed or not hidden_assumption_passed:
        breakdown = ScoreBreakdown(
            round_trip=0.0,
            critic=0.0,
            style_import_quality=0.0,
            earned_points=0.0,
            normalized_score=0.0,
            raw_earned_points=0.0,
            raw_normalized_score=0.0,
        )
        return ScoringResult(
            score=0.0,
            normalized_score=0.0,
            verdict="REJECTED",
            breakdown=breakdown,
            raw_score=0.0,
            raw_normalized_score=0.0,
            score_adjustments=[
                {
                    "kind": "hard_gate_reject",
                    "reason": "Lean hard gates or hidden-assumption checks failed.",
                }
            ],
        )

    roundtrip_points = _roundtrip_points(roundtrip_verdict, roundtrip_confidence)
    critic_points = _critic_points(critic_verdict, critic_score)
    style_points = _style_points(lean_code)
    earned = roundtrip_points + critic_points + style_points
    raw_normalized = earned / IMPLEMENTED_MAX_POINTS
    raw_score = raw_normalized
    adjustments: list[JsonDict] = []
    normalized, verdict, policy_adjustments = _apply_validation_policy(
        raw_score=raw_score,
        raw_verdict=validation_verdict_for_score(raw_normalized),
        hard_gates_passed=hard_gates_passed,
        hidden_assumption_passed=hidden_assumption_passed,
        roundtrip_verdict=roundtrip_verdict,
        roundtrip_confidence=roundtrip_confidence,
        critic_verdict=critic_verdict,
        critic_score=critic_score,
        candidate_confidence=candidate_confidence,
        blocking_semantic_drift=blocking_semantic_drift,
        soft_warning_review_floor=soft_warning_review_floor,
        conservative_review_required=conservative_review_required,
    )
    adjustments.extend(policy_adjustments)
    earned = normalized * IMPLEMENTED_MAX_POINTS
    breakdown = ScoreBreakdown(
        round_trip=roundtrip_points,
        critic=critic_points,
        style_import_quality=style_points,
        earned_points=earned,
        normalized_score=normalized,
        raw_earned_points=raw_normalized * IMPLEMENTED_MAX_POINTS,
        raw_normalized_score=raw_normalized,
    )
    return ScoringResult(
        score=normalized,
        normalized_score=normalized,
        verdict=verdict,
        breakdown=breakdown,
        raw_score=raw_score,
        raw_normalized_score=raw_normalized,
        score_adjustments=adjustments,
    )


def _roundtrip_points(verdict: str | None, confidence: float | None) -> float:
    resolved_confidence = _clamp(confidence)
    if verdict == "PASS":
        return ROUNDTRIP_POINTS * resolved_confidence
    if verdict == "UNCERTAIN":
        return ROUNDTRIP_POINTS * min(resolved_confidence, 0.6)
    return 0.0


def _critic_points(verdict: str | None, critic_score: float | None) -> float:
    resolved_score = _clamp(critic_score)
    if verdict == "PASS":
        return CRITIC_POINTS * resolved_score
    if verdict == "UNCERTAIN":
        return CRITIC_POINTS * min(resolved_score, 0.5)
    return 0.0


def _style_points(lean_code: str) -> float:
    points = 0.0
    if _has_accepted_import(lean_code):
        points += 3.0
    if "set_option autoImplicit false" in lean_code:
        points += 3.0
    if ":= by" in lean_code and "sorry" in lean_code:
        points += 2.0
    if "theorem " in lean_code:
        points += 2.0
    return min(points, STYLE_POINTS)


def _has_accepted_import(lean_code: str) -> bool:
    for line in lean_code.splitlines():
        stripped = line.strip()
        if not stripped.startswith("import "):
            continue
        module = stripped.removeprefix("import ").strip()
        if module == "Mathlib" or module.startswith("Mathlib."):
            return True
        if module == "Std" or module.startswith("Std."):
            return True
        if module == "Init" or module.startswith("Init."):
            return True
    return False


def _apply_validation_policy(
    *,
    raw_score: float,
    raw_verdict: str,
    hard_gates_passed: bool,
    hidden_assumption_passed: bool,
    roundtrip_verdict: str | None,
    roundtrip_confidence: float | None,
    critic_verdict: str | None,
    critic_score: float | None,
    candidate_confidence: float | None = None,
    blocking_semantic_drift: bool,
    soft_warning_review_floor: bool,
    conservative_review_required: bool = False,
) -> tuple[float, str, list[JsonDict]]:
    adjustments: list[JsonDict] = []
    if not hard_gates_passed or not hidden_assumption_passed:
        return 0.0, "REJECTED", adjustments

    if blocking_semantic_drift:
        capped_score = min(raw_score, REJECTED_SCORE_CAP)
        if capped_score != raw_score:
            adjustments.append(
                {
                    "kind": "hard_reject_cap",
                    "floor_or_cap": REJECTED_SCORE_CAP,
                    "raw_normalized_score": raw_score,
                    "reason": "Blocking semantic drift forces rejection regardless of soft score.",
                }
            )
        return capped_score, "REJECTED", adjustments

    if critic_verdict == "FAIL":
        capped_score = min(raw_score, REJECTED_SCORE_CAP)
        if capped_score != raw_score:
            adjustments.append(
                {
                    "kind": "critic_reject_cap",
                    "floor_or_cap": REJECTED_SCORE_CAP,
                    "raw_normalized_score": raw_score,
                    "reason": "A failed semantic critic is blocking unless explicitly downgraded.",
                }
            )
        return capped_score, "REJECTED", adjustments

    clean_review_floor = _review_floor_applies(
        hard_gates_passed=hard_gates_passed,
        hidden_assumption_passed=hidden_assumption_passed,
        roundtrip_verdict=roundtrip_verdict,
        critic_verdict=critic_verdict,
        blocking_semantic_drift=blocking_semantic_drift,
    )
    apply_review_floor = soft_warning_review_floor or clean_review_floor

    score = raw_score
    verdict = raw_verdict
    full_semantic_pass = (
        hard_gates_passed
        and hidden_assumption_passed
        and not blocking_semantic_drift
        and roundtrip_verdict == "PASS"
        and critic_verdict == "PASS"
    )
    reviewable_semantic_pass = (
        hard_gates_passed
        and hidden_assumption_passed
        and not blocking_semantic_drift
        and roundtrip_verdict in {"PASS", "UNCERTAIN"}
        and critic_verdict in {"PASS", "UNCERTAIN"}
    )
    if apply_review_floor:
        review_floor = REVIEWABLE_SCORE_FLOOR
        if candidate_confidence is not None:
            review_floor = max(review_floor, _coerce_score(candidate_confidence))
        if score < review_floor:
            score = review_floor
            adjustments.append(
                {
                    "kind": "reviewable_floor",
                    "floor_or_cap": review_floor,
                    "raw_normalized_score": raw_score,
                    "reason": (
                        "Lean and semantic hard gates were clean; low soft score "
                        "only requires human review."
                    ),
                }
            )
        if full_semantic_pass:
            score_floor = HIGH_CONFIDENCE_SCORE_FLOOR
            if candidate_confidence is not None:
                score_floor = max(score_floor, _coerce_score(candidate_confidence))
            if score < score_floor:
                score = score_floor
                adjustments.append(
                    {
                        "kind": "high_confidence_floor",
                        "floor_or_cap": score_floor,
                        "raw_normalized_score": raw_score,
                        "reason": (
                            "Lean hard gates, round-trip, and critic all passed; "
                            "low soft score only reflects conservative calibration."
                        ),
                    }
                )
            verdict = "HIGH_CONFIDENCE"
        elif reviewable_semantic_pass:
            verdict = "HUMAN_REVIEW"
    if verdict in {"REJECTED", "NEEDS_REPAIR"} and reviewable_semantic_pass:
        verdict = "HUMAN_REVIEW"
    if conservative_review_required and verdict == "HIGH_CONFIDENCE":
        score_cap = HIGH_CONFIDENCE_SCORE_FLOOR - 0.001
        verdict = "HUMAN_REVIEW"
        score = min(score, score_cap)
        adjustments.append(
            {
                "kind": "conservative_review_cap",
                "floor_or_cap": score_cap,
                "raw_normalized_score": raw_score,
                "reason": (
                    "Normalizer semantic structure is incomplete, so the candidate "
                    "must stay in human review rather than high confidence."
                ),
            }
        )
    return score, verdict, adjustments


def _review_floor_applies(
    *,
    hard_gates_passed: bool,
    hidden_assumption_passed: bool,
    roundtrip_verdict: str | None,
    critic_verdict: str | None,
    blocking_semantic_drift: bool,
) -> bool:
    if not hard_gates_passed or not hidden_assumption_passed:
        return False
    if blocking_semantic_drift:
        return False
    if roundtrip_verdict not in {"PASS", "UNCERTAIN"}:
        return False
    if critic_verdict not in {"PASS", "UNCERTAIN"}:
        return False
    return True


def _is_high_confidence_candidate(
    *,
    score: float,
    roundtrip_verdict: str | None,
    critic_verdict: str | None,
    roundtrip_confidence: float | None,
    critic_score: float | None,
    candidate_confidence: float | None = None,
) -> bool:
    if score < HIGH_CONFIDENCE_SCORE_FLOOR:
        return False
    if roundtrip_verdict not in {"PASS", "UNCERTAIN"}:
        return False
    if critic_verdict not in {"PASS", "UNCERTAIN"}:
        return False
    if roundtrip_verdict == "UNCERTAIN" or critic_verdict == "UNCERTAIN":
        return False
    return True


def _verdict_rank(verdict: str | None) -> int:
    return {
        "REJECTED": 0,
        "NEEDS_REPAIR": 1,
        "HUMAN_REVIEW": 2,
        "HIGH_CONFIDENCE": 3,
    }.get(str(verdict), 0)


def _validation_verdict(candidate: Any) -> str | None:
    verdict = _candidate_value(candidate, "validation_verdict")
    if verdict is None:
        verdict = _candidate_value(candidate, "verdict")
    return str(verdict) if verdict is not None else None


def _validation_score(candidate: Any) -> float | None:
    value = _candidate_value(candidate, "validation_score")
    if value is None:
        value = _candidate_value(candidate, "normalized_score")
    if value is None:
        value = _candidate_value(candidate, "score")
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _confidence(candidate: Any) -> float:
    try:
        return float(_candidate_value(candidate, "confidence", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _passed_lean(candidate: Any) -> bool:
    lean = _candidate_lean_check_result(candidate)
    if lean.get("passed") is not None:
        return bool(lean.get("passed"))
    status = str(lean.get("classification") or lean.get("status") or "").upper()
    return status in {"PASS", "PASS_WITH_SORRY"}


def _candidate_hard_gates_passed(candidate: Any) -> bool:
    report = _candidate_validation_report(candidate)
    if isinstance(report, Mapping):
        hard_gates = report.get("hard_gates")
        if isinstance(hard_gates, Mapping) and hard_gates.get("passed") is not None:
            return bool(hard_gates.get("passed"))
        hidden = report.get("hidden_assumption_check")
        if isinstance(hidden, Mapping) and hidden.get("passed") is False:
            return False
        policy = report.get("policy_calibration")
        if isinstance(policy, Mapping) and policy.get("hard_reject") is True:
            return False
    return _passed_lean(candidate)


def _candidate_critic_rank(candidate: Any) -> int:
    report = _candidate_validation_report(candidate)
    if isinstance(report, Mapping):
        critic = report.get("critic")
        if isinstance(critic, Mapping):
            verdict = str(
                critic.get("effective_verdict")
                or critic.get("verdict")
                or ""
            ).upper()
            if verdict == "PASS":
                return 2
            if verdict == "UNCERTAIN":
                return 1
            if verdict == "FAIL":
                return 0
    verdict = _validation_verdict(candidate)
    if verdict in ACCEPTABLE_REVIEW_VERDICTS:
        return 1
    return 0


def _candidate_validation_report(candidate: Any) -> Mapping[str, Any]:
    value = _candidate_value(candidate, "validation_report")
    if not isinstance(value, Mapping):
        value = _candidate_value(candidate, "report")
    return dict(value) if isinstance(value, Mapping) else {}


def _candidate_lean_check_result(candidate: Any) -> Mapping[str, Any]:
    value = _candidate_value(candidate, "lean_check_result")
    if not isinstance(value, Mapping):
        report = _candidate_validation_report(candidate)
        value = report.get("lean_check_result")
    return dict(value) if isinstance(value, Mapping) else {}


def _candidate_value(candidate: Any, key: str, default: Any = None) -> Any:
    if isinstance(candidate, Mapping):
        return candidate.get(key, default)
    return getattr(candidate, key, default)


def _report_roundtrip_verdict(report: Mapping[str, Any]) -> str | None:
    roundtrip = report.get("roundtrip")
    if not isinstance(roundtrip, Mapping):
        return None
    verdict = (
        roundtrip.get("effective_verdict")
        or roundtrip.get("verdict")
        or roundtrip.get("label")
        or roundtrip.get("status")
    )
    return str(verdict) if verdict is not None else None


def _report_roundtrip_confidence(report: Mapping[str, Any]) -> float | None:
    roundtrip = report.get("roundtrip")
    if not isinstance(roundtrip, Mapping):
        return None
    return _coerce_score(roundtrip.get("confidence"))


def _report_critic_verdict(report: Mapping[str, Any]) -> str | None:
    critic = report.get("critic")
    if not isinstance(critic, Mapping):
        return None
    verdict = critic.get("effective_verdict") or critic.get("verdict") or critic.get("label") or critic.get("status")
    return str(verdict) if verdict is not None else None


def _report_critic_score(report: Mapping[str, Any]) -> float | None:
    critic = report.get("critic")
    if not isinstance(critic, Mapping):
        return None
    score = critic.get("effective_score")
    if score is None:
        score = critic.get("score")
    return _coerce_score(score)


def _report_scoring_score(report: Mapping[str, Any]) -> float | None:
    scoring = report.get("scoring")
    if not isinstance(scoring, Mapping):
        return None
    score = scoring.get("normalized_score")
    if score is None:
        score = scoring.get("score")
    return _coerce_score(score)


def _floor_for_verdict(verdict: str | None) -> float:
    if verdict == "HIGH_CONFIDENCE":
        return HIGH_CONFIDENCE_SCORE_FLOOR
    if verdict == "HUMAN_REVIEW":
        return REVIEWABLE_SCORE_FLOOR
    if verdict == "NEEDS_REPAIR":
        return 0.55
    return 0.0


def _report_scoring_verdict(report: Mapping[str, Any]) -> str | None:
    scoring = report.get("scoring")
    if not isinstance(scoring, Mapping):
        return None
    verdict = scoring.get("verdict")
    return str(verdict) if verdict is not None else None


def _report_has_blocking_drift(report: Mapping[str, Any]) -> bool:
    policy = report.get("policy_calibration")
    if isinstance(policy, Mapping):
        if policy.get("blocking_semantic_drift") is True:
            return True
        if policy.get("blocking_semantic_drift") is False:
            return False
    issues = report.get("issue_taxonomy")
    if isinstance(issues, list):
        for issue in issues:
            if isinstance(issue, Mapping) and _is_blocking_issue(issue):
                return True
    primary = report.get("primary_rejection_reason")
    if (
        isinstance(primary, Mapping)
        and primary.get("severity") == "fail"
        and str(primary.get("category") or "") in BLOCKING_VALIDATION_CATEGORIES
    ):
        return True
    return False


def _validation_record_hard_gates_passed(
    record: Mapping[str, Any],
    report: Mapping[str, Any],
) -> bool:
    if record.get("lean_typecheck_passed") is False:
        return False
    if record.get("hard_gates_passed") is False:
        return False
    if record.get("hidden_assumption_passed") is False:
        return False
    hard_gates = report.get("hard_gates")
    if isinstance(hard_gates, Mapping):
        if hard_gates.get("lean_typecheck_passed") is False:
            return False
        if hard_gates.get("passed") is False:
            return False
    hidden = report.get("hidden_assumption_check")
    if isinstance(hidden, Mapping) and hidden.get("passed") is False:
        return False
    lean_check = report.get("lean_check_result")
    if isinstance(lean_check, Mapping) and lean_check.get("passed") is False:
        return False
    if (
        record.get("lean_typecheck_passed") is None
        and isinstance(lean_check, Mapping)
        and lean_check.get("passed") is None
    ):
        status = str(lean_check.get("classification") or lean_check.get("status") or "").upper()
        if status and status not in {"PASS", "PASS_WITH_SORRY"}:
            return False
    return True


def _validation_record_hidden_assumption_passed(
    record: Mapping[str, Any],
    report: Mapping[str, Any],
) -> bool:
    if record.get("hidden_assumption_passed") is False:
        return False
    hidden = report.get("hidden_assumption_check")
    if isinstance(hidden, Mapping) and hidden.get("passed") is False:
        return False
    return True


def _validation_record_review_floor_applies(
    *,
    hard_gates_passed: bool,
    hidden_assumption_passed: bool,
    roundtrip_verdict: str | None,
    critic_verdict: str | None,
    blocking_semantic_drift: bool,
) -> bool:
    return _review_floor_applies(
        hard_gates_passed=hard_gates_passed,
        hidden_assumption_passed=hidden_assumption_passed,
        roundtrip_verdict=roundtrip_verdict,
        critic_verdict=critic_verdict,
        blocking_semantic_drift=blocking_semantic_drift,
    )


def _normalize_validation_policy(
    record: Mapping[str, Any],
    report: Mapping[str, Any],
) -> JsonDict:
    hard_gates_passed = _validation_record_hard_gates_passed(record, report)
    hidden_assumption_passed = _validation_record_hidden_assumption_passed(record, report)
    roundtrip_verdict = _report_roundtrip_verdict(report)
    roundtrip_confidence = _report_roundtrip_confidence(report)
    critic_verdict = _report_critic_verdict(report)
    critic_score = _report_critic_score(report)
    candidate_confidence = _coerce_score(record.get("confidence"))
    blocking_semantic_drift = _report_has_blocking_drift(report)
    scoring = report.get("scoring")
    scoring_score = None
    scoring_raw_score = None
    scoring_raw_verdict = None
    if isinstance(scoring, Mapping):
        scoring_raw_score = scoring.get("raw_normalized_score")
        if scoring_raw_score is None:
            scoring_raw_score = scoring.get("raw_score")
        scoring_score = scoring.get("normalized_score")
        if scoring_score is None:
            scoring_score = scoring.get("score")
    raw_score_source = (
        record.get("raw_normalized_score")
        if record.get("raw_normalized_score") is not None
        else record.get("raw_score")
        if record.get("raw_score") is not None
        else scoring_raw_score
        if scoring_raw_score is not None
        else record.get("normalized_score")
        if record.get("normalized_score") is not None
        else record.get("score")
        if record.get("score") is not None
        else scoring_score
    )
    raw_score = _coerce_score(raw_score_source)
    scoring_verdict = _coerce_verdict(_report_scoring_verdict(report))
    if isinstance(scoring, Mapping):
        scoring_raw_verdict = _coerce_verdict(scoring.get("raw_verdict"))
    raw_verdict = _coerce_verdict(
        record.get("raw_verdict")
        if record.get("raw_verdict") is not None
        else scoring_raw_verdict
        if scoring_raw_verdict is not None
        else scoring_verdict
        if scoring_verdict is not None
        else validation_verdict_for_score(raw_score)
    )
    if roundtrip_verdict is None:
        if record.get("roundtrip_passed") is True:
            roundtrip_verdict = "PASS"
        elif record.get("roundtrip_passed") is False:
            roundtrip_verdict = "FAIL"
    if critic_verdict is None:
        if record.get("critic_passed") is True:
            critic_verdict = "PASS"
        elif record.get("critic_passed") is False:
            critic_verdict = "FAIL"
    if raw_verdict is None:
        if _coerce_bool(record.get("roundtrip_passed")) and _coerce_bool(record.get("critic_passed")):
            raw_verdict = "HIGH_CONFIDENCE"
        elif _coerce_bool(record.get("roundtrip_passed")) or _coerce_bool(record.get("critic_passed")):
            raw_verdict = "HUMAN_REVIEW"
    has_policy_inputs = roundtrip_verdict is not None or critic_verdict is not None
    soft_warning_review_floor = bool(
        has_policy_inputs
        and (
            record.get("soft_warning_review_floor")
            or _validation_record_review_floor_applies(
                hard_gates_passed=hard_gates_passed,
                hidden_assumption_passed=hidden_assumption_passed,
                roundtrip_verdict=roundtrip_verdict,
                critic_verdict=critic_verdict,
                blocking_semantic_drift=blocking_semantic_drift,
            )
        )
    )
    policy = report.get("policy_calibration")
    conservative_review_required = bool(
        isinstance(policy, Mapping)
        and policy.get("conservative_review_required")
    )
    passed_lean = bool(
        record.get("lean_typecheck_passed")
        if record.get("lean_typecheck_passed") is not None
        else hard_gates_passed
    )
    lean_check = report.get("lean_check_result")
    if record.get("lean_typecheck_passed") is None and isinstance(lean_check, Mapping):
        if lean_check.get("passed") is not None:
            passed_lean = bool(lean_check.get("passed"))
        else:
            status = str(lean_check.get("classification") or lean_check.get("status") or "").upper()
            if status:
                passed_lean = status in {"PASS", "PASS_WITH_SORRY"}
    critic_rank = _report_critic_rank(report)
    reviewable = (
        passed_lean
        and hard_gates_passed
        and hidden_assumption_passed
        and not blocking_semantic_drift
        and roundtrip_verdict in REVIEWABLE_ROUNDTRIP_VERDICTS
        and critic_verdict in {"PASS", "UNCERTAIN"}
    )
    blocking_rejection_reasons = _blocking_rejection_reasons(
        record=record,
        report=report,
        hard_gates_passed=hard_gates_passed,
        hidden_assumption_passed=hidden_assumption_passed,
        blocking_semantic_drift=blocking_semantic_drift,
        critic_verdict=critic_verdict,
        roundtrip_verdict=roundtrip_verdict,
    )
    if reviewable:
        reviewable = not blocking_rejection_reasons
    else:
        reviewable = False

    return {
        "raw_score": raw_score,
        "raw_normalized_score": _coerce_score(
            record.get("raw_normalized_score")
            if record.get("raw_normalized_score") is not None
            else scoring_raw_score
            if scoring_raw_score is not None
            else raw_score
        ),
        "raw_verdict": raw_verdict,
        "hard_gates_passed": hard_gates_passed,
        "hidden_assumption_passed": hidden_assumption_passed,
        "roundtrip_verdict": roundtrip_verdict,
        "roundtrip_confidence": roundtrip_confidence,
        "critic_verdict": critic_verdict,
        "critic_score": critic_score,
        "blocking_semantic_drift": blocking_semantic_drift,
        "soft_warning_review_floor": soft_warning_review_floor,
        "conservative_review_required": conservative_review_required,
        "passed_lean": passed_lean,
        "critic_rank": critic_rank,
        "confidence": candidate_confidence,
        "reviewable": reviewable,
        "blocking_rejection_reasons": blocking_rejection_reasons,
    }


def _report_critic_rank(report: Mapping[str, Any]) -> int:
    critic = report.get("critic")
    if isinstance(critic, Mapping):
        verdict = str(
            critic.get("effective_verdict")
            or critic.get("verdict")
            or critic.get("label")
            or critic.get("status")
            or ""
        ).upper()
        if verdict == "PASS":
            return 2
        if verdict == "UNCERTAIN":
            return 1
        if verdict == "FAIL":
            return 0
    return 0


def _blocking_rejection_reasons(
    *,
    record: Mapping[str, Any],
    report: Mapping[str, Any],
    hard_gates_passed: bool,
    hidden_assumption_passed: bool,
    blocking_semantic_drift: bool,
    critic_verdict: str | None,
    roundtrip_verdict: str | None,
) -> list[str]:
    reasons: list[str] = []
    if not hard_gates_passed:
        reasons.append("hard_gate_failure")
    if not hidden_assumption_passed:
        reasons.append("hidden_assumption_failure")
    if blocking_semantic_drift:
        reasons.extend(_blocking_issue_categories(report))
    if critic_verdict == "FAIL":
        reasons.append("critic_failure")
    if roundtrip_verdict not in {None, "PASS", "UNCERTAIN"}:
        reasons.append("roundtrip_failure")
    return _unique([reason for reason in reasons if reason])


def _blocking_issue_categories(report: Mapping[str, Any]) -> list[str]:
    categories: list[str] = []
    for issue in _blocking_issue_items(report):
        category = issue.get("category")
        if category:
            categories.append(str(category))
    return _unique(categories)


def _blocking_issue_items(report: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    items: list[Mapping[str, Any]] = []
    for key in ("issue_taxonomy", "detected_drifts"):
        raw_items = report.get(key)
        if not isinstance(raw_items, list):
            continue
        for item in raw_items:
            if isinstance(item, Mapping) and _is_blocking_issue(item):
                items.append(item)
    primary = report.get("primary_rejection_reason")
    if (
        isinstance(primary, Mapping)
        and primary.get("severity") == "fail"
        and str(primary.get("category") or "") in BLOCKING_VALIDATION_CATEGORIES
    ):
        items.append(primary)
    return items


def _is_blocking_issue(item: Mapping[str, Any]) -> bool:
    category = str(item.get("category") or "")
    if category not in BLOCKING_VALIDATION_CATEGORIES:
        return False
    severity = str(item.get("severity") or "").lower()
    if severity == "fail":
        return True
    return severity == "warning" and category in BLOCKING_WARNING_DRIFT_CATEGORIES


def _issue_categories(report: Mapping[str, Any]) -> list[str]:
    categories: list[str] = []
    for key in ("issue_taxonomy", "detected_drifts"):
        raw_items = report.get(key)
        if not isinstance(raw_items, list):
            continue
        for item in raw_items:
            if isinstance(item, Mapping):
                category = item.get("category")
                if category:
                    categories.append(str(category))
    primary = report.get("primary_rejection_reason")
    if isinstance(primary, Mapping) and primary.get("category"):
        categories.append(str(primary["category"]))
    semantic = report.get("semantic_diagnostics")
    if isinstance(semantic, Mapping):
        raw_issues = semantic.get("diagnostic_issues")
        if isinstance(raw_issues, list):
            for issue in raw_issues:
                if isinstance(issue, Mapping) and issue.get("category"):
                    categories.append(str(issue["category"]))
    return _unique(categories)


def _normalize_candidate_validation(candidate: Any) -> JsonDict:
    report = _candidate_validation_report(candidate)
    lean = _candidate_lean_check_result(candidate)
    record: JsonDict = {
        "candidate_id": _candidate_value(candidate, "candidate_id"),
        "lean_typecheck_passed": lean.get("passed"),
        "hard_gates_passed": (
            report.get("hard_gates", {}).get("passed")
            if isinstance(report.get("hard_gates"), Mapping)
            else _candidate_value(candidate, "hard_gates_passed")
        ),
        "hidden_assumption_passed": (
            report.get("hidden_assumption_check", {}).get("passed")
            if isinstance(report.get("hidden_assumption_check"), Mapping)
            else _candidate_value(candidate, "hidden_assumption_passed")
        ),
        "roundtrip_passed": _candidate_value(candidate, "roundtrip_passed"),
        "critic_passed": _candidate_value(candidate, "critic_passed"),
        "retrieval_consistency_passed": _candidate_value(candidate, "retrieval_consistency_passed"),
        "small_test_passed": _candidate_value(candidate, "small_test_passed"),
        "score": _validation_score(candidate),
        "normalized_score": _validation_score(candidate),
        "verdict": _validation_verdict(candidate),
        "report": report,
        "confidence": _confidence(candidate),
    }
    normalized = normalize_validation_record(record)
    normalized_report = normalized.get("report")
    roundtrip_verdict = _report_roundtrip_verdict(normalized_report) if isinstance(normalized_report, Mapping) else None
    critic_verdict = _report_critic_verdict(normalized_report) if isinstance(normalized_report, Mapping) else None
    normalized["roundtrip_verdict"] = roundtrip_verdict
    normalized["critic_verdict"] = critic_verdict
    normalized["validation_score"] = normalized.get("normalized_score")
    normalized["validation_verdict"] = normalized.get("verdict")
    normalized["adjusted_score"] = normalized.get("normalized_score")
    normalized["raw_score"] = normalized.get("raw_score")
    normalized["raw_normalized_score"] = normalized.get("raw_normalized_score")
    normalized["raw_verdict"] = normalized.get("raw_verdict")
    normalized["passed_lean"] = bool(lean.get("passed"))
    normalized["hard_gates_passed"] = bool(normalized.get("hard_gates_passed"))
    normalized["hidden_assumption_passed"] = bool(normalized.get("hidden_assumption_passed"))
    normalized["blocking_semantic_drift"] = bool(
        isinstance(normalized_report, Mapping) and _report_has_blocking_drift(normalized_report)
    )
    normalized["critic_rank"] = _report_critic_rank(normalized_report) if isinstance(normalized_report, Mapping) else 0
    normalized["reviewable"] = (
        normalized["passed_lean"]
        and normalized["hard_gates_passed"]
        and normalized["hidden_assumption_passed"]
        and not normalized["blocking_semantic_drift"]
        and normalized["validation_verdict"] in REVIEWABLE_VALIDATION_VERDICTS
    )
    normalized["blocking_rejection_reasons"] = _blocking_rejection_reasons(
        record=normalized,
        report=normalized_report if isinstance(normalized_report, Mapping) else {},
        hard_gates_passed=normalized["hard_gates_passed"],
        hidden_assumption_passed=normalized["hidden_assumption_passed"],
        blocking_semantic_drift=normalized["blocking_semantic_drift"],
        critic_verdict=critic_verdict,
        roundtrip_verdict=roundtrip_verdict,
    )
    return normalized


def _coerce_score(value: Any) -> float:
    try:
        return max(0.0, min(float(value), 1.0))
    except (TypeError, ValueError):
        return 0.0


def _coerce_bool(value: Any) -> bool:
    if value is None:
        return False
    return bool(value)


def _coerce_verdict(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).upper()
    return text if text in {"REJECTED", "NEEDS_REPAIR", "HUMAN_REVIEW", "HIGH_CONFIDENCE"} else None


def _sync_validation_report_scoring(
    report: Mapping[str, Any],
    *,
    raw_score: Any = None,
    raw_normalized_score: Any = None,
    raw_verdict: Any = None,
    score: Any,
    normalized_score: Any,
    verdict: Any,
) -> JsonDict:
    synced = copy.deepcopy(dict(report))
    scoring = synced.get("scoring")
    if not isinstance(scoring, Mapping):
        return synced
    scoring_record = dict(scoring)
    if raw_score is not None:
        scoring_record["raw_score"] = raw_score
    if raw_normalized_score is not None:
        scoring_record["raw_normalized_score"] = raw_normalized_score
    if raw_verdict is not None:
        scoring_record["raw_verdict"] = raw_verdict
    if score is not None:
        scoring_record["score"] = score
    if normalized_score is not None:
        scoring_record["normalized_score"] = normalized_score
        breakdown = scoring_record.get("breakdown")
        if isinstance(breakdown, Mapping):
            scoring_record["breakdown"] = {
                **dict(breakdown),
                "normalized_score": normalized_score,
            }
    if verdict is not None:
        scoring_record["verdict"] = verdict
    synced["scoring"] = scoring_record
    return synced


def _clamp(value: float | None) -> float:
    if value is None:
        return 0.0
    return max(0.0, min(float(value), 1.0))


def _unique(items: list[str] | tuple[str, ...] | list[Any]) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for item in items:
        text = str(item)
        if text in seen:
            continue
        seen.add(text)
        unique.append(text)
    return unique
