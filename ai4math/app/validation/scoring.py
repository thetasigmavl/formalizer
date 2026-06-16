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
ACCEPTABLE_REVIEW_VERDICTS = frozenset({"HUMAN_REVIEW", "HIGH_CONFIDENCE"})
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
    return _passed_lean(candidate) and _validation_verdict(candidate) in ACCEPTABLE_REVIEW_VERDICTS


def candidate_selection_key(candidate: Any) -> tuple[float, float, float, float, float, float, float]:
    validation_score = _validation_score(candidate)
    return (
        1.0 if candidate_is_reviewable(candidate) else 0.0,
        1.0 if _passed_lean(candidate) else 0.0,
        1.0 if _candidate_hard_gates_passed(candidate) else 0.0,
        float(_candidate_critic_rank(candidate)),
        float(_verdict_rank(_validation_verdict(candidate))),
        validation_score if validation_score is not None else 0.0,
        _confidence(candidate),
    )


def normalize_validation_record(validation: Mapping[str, Any]) -> JsonDict:
    record = copy.deepcopy(dict(validation))
    report = record.get("report")
    if not isinstance(report, Mapping):
        return record

    hard_gates_passed = _validation_record_hard_gates_passed(record, report)
    hidden_assumption_passed = _validation_record_hidden_assumption_passed(record, report)
    roundtrip_verdict = _report_roundtrip_verdict(report)
    roundtrip_confidence = _report_roundtrip_confidence(report)
    critic_verdict = _report_critic_verdict(report)
    critic_score = _report_critic_score(report)
    has_policy_inputs = roundtrip_verdict is not None or critic_verdict is not None
    blocking_semantic_drift = _report_has_blocking_drift(report)
    scoring = report.get("scoring")
    scoring_score = None
    if isinstance(scoring, Mapping):
        scoring_score = scoring.get("normalized_score")
        if scoring_score is None:
            scoring_score = scoring.get("score")
    raw_score = _coerce_score(
        record.get("normalized_score")
        if record.get("normalized_score") is not None
        else record.get("score")
        if record.get("score") is not None
        else scoring_score
    )
    scoring_verdict = _coerce_verdict(_report_scoring_verdict(report))
    raw_verdict = _coerce_verdict(
        record.get("verdict")
        if record.get("verdict") is not None
        else _report_scoring_verdict(report)
    )
    if (
        raw_verdict == "REJECTED"
        and scoring_verdict in {"NEEDS_REPAIR", "HUMAN_REVIEW", "HIGH_CONFIDENCE"}
        and not _report_has_blocking_drift(report)
        and _validation_record_hard_gates_passed(record, report)
        and _validation_record_hidden_assumption_passed(record, report)
    ):
        raw_verdict = scoring_verdict
    inferred_verdict = validation_verdict_for_score(raw_score)
    if (
        raw_verdict == "REJECTED"
        and inferred_verdict in {"NEEDS_REPAIR", "HUMAN_REVIEW", "HIGH_CONFIDENCE"}
        and not _report_has_blocking_drift(report)
        and _validation_record_hard_gates_passed(record, report)
        and _validation_record_hidden_assumption_passed(record, report)
    ):
        raw_verdict = inferred_verdict
    if raw_verdict is None:
        raw_verdict = inferred_verdict

    normalized_score, verdict, adjustments = _apply_validation_policy(
        raw_score=raw_score,
        raw_verdict=raw_verdict,
        hard_gates_passed=hard_gates_passed,
        hidden_assumption_passed=hidden_assumption_passed,
        roundtrip_verdict=roundtrip_verdict,
        roundtrip_confidence=roundtrip_confidence,
        critic_verdict=critic_verdict,
        critic_score=critic_score,
        blocking_semantic_drift=blocking_semantic_drift,
        soft_warning_review_floor=bool(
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
        ),
    )
    if (
        not has_policy_inputs
        and hard_gates_passed
        and hidden_assumption_passed
        and not blocking_semantic_drift
    ):
        normalized_score = raw_score
        verdict = raw_verdict
        adjustments = []
    synced_report = _sync_validation_report_scoring(
        report,
        score=normalized_score,
        normalized_score=normalized_score,
        verdict=verdict,
    )
    record["score"] = normalized_score
    record["normalized_score"] = normalized_score
    record["verdict"] = verdict
    record["report"] = synced_report
    if adjustments:
        record["score_adjustments"] = adjustments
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
    blocking_semantic_drift: bool = False,
    soft_warning_review_floor: bool = False,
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
        blocking_semantic_drift=blocking_semantic_drift,
        soft_warning_review_floor=soft_warning_review_floor,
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
    blocking_semantic_drift: bool,
    soft_warning_review_floor: bool,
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
    if apply_review_floor:
        if score < REVIEWABLE_SCORE_FLOOR:
            score = REVIEWABLE_SCORE_FLOOR
            adjustments.append(
                {
                    "kind": "reviewable_floor",
                    "floor_or_cap": REVIEWABLE_SCORE_FLOOR,
                    "raw_normalized_score": raw_score,
                    "reason": (
                        "Lean and semantic hard gates were clean; low soft score "
                        "only requires human review."
                    ),
                }
            )
        if roundtrip_verdict == "UNCERTAIN" or critic_verdict == "UNCERTAIN":
            verdict = "HUMAN_REVIEW"
        elif score >= 0.88 and raw_score >= 0.88:
            verdict = "HIGH_CONFIDENCE"
        else:
            verdict = "HUMAN_REVIEW"
    if verdict in {"REJECTED", "NEEDS_REPAIR"} and apply_review_floor:
        verdict = "HUMAN_REVIEW"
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


def _verdict_rank(verdict: str | None) -> int:
    return {
        "REJECTED": 0,
        "NEEDS_REPAIR": 1,
        "HUMAN_REVIEW": 2,
        "HIGH_CONFIDENCE": 3,
    }.get(str(verdict), 0)


def _validation_verdict(candidate: Any) -> str | None:
    verdict = _candidate_value(candidate, "validation_verdict")
    return str(verdict) if verdict is not None else None


def _validation_score(candidate: Any) -> float | None:
    value = _candidate_value(candidate, "validation_score")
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
    return bool(lean.get("passed"))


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
    return dict(value) if isinstance(value, Mapping) else {}


def _candidate_lean_check_result(candidate: Any) -> Mapping[str, Any]:
    value = _candidate_value(candidate, "lean_check_result")
    return dict(value) if isinstance(value, Mapping) else {}


def _candidate_value(candidate: Any, key: str, default: Any = None) -> Any:
    if isinstance(candidate, Mapping):
        return candidate.get(key, default)
    return getattr(candidate, key, default)


def _report_roundtrip_verdict(report: Mapping[str, Any]) -> str | None:
    roundtrip = report.get("roundtrip")
    if not isinstance(roundtrip, Mapping):
        return None
    verdict = roundtrip.get("verdict")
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
    verdict = critic.get("effective_verdict") or critic.get("verdict")
    return str(verdict) if verdict is not None else None


def _report_critic_score(report: Mapping[str, Any]) -> float | None:
    critic = report.get("critic")
    if not isinstance(critic, Mapping):
        return None
    score = critic.get("effective_score")
    if score is None:
        score = critic.get("score")
    return _coerce_score(score)


def _report_scoring_verdict(report: Mapping[str, Any]) -> str | None:
    scoring = report.get("scoring")
    if not isinstance(scoring, Mapping):
        return None
    verdict = scoring.get("verdict")
    return str(verdict) if verdict is not None else None


def _report_has_blocking_drift(report: Mapping[str, Any]) -> bool:
    policy = report.get("policy_calibration")
    if isinstance(policy, Mapping) and policy.get("blocking_semantic_drift") is True:
        return True
    issues = report.get("issue_taxonomy")
    if isinstance(issues, list):
        for issue in issues:
            if (
                isinstance(issue, Mapping)
                and issue.get("severity") == "fail"
                and str(issue.get("category") or "") in BLOCKING_VALIDATION_CATEGORIES
            ):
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


def _coerce_score(value: Any) -> float:
    try:
        return max(0.0, min(float(value), 1.0))
    except (TypeError, ValueError):
        return 0.0


def _coerce_verdict(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).upper()
    return text if text in {"REJECTED", "NEEDS_REPAIR", "HUMAN_REVIEW", "HIGH_CONFIDENCE"} else None


def _sync_validation_report_scoring(
    report: Mapping[str, Any],
    *,
    score: Any,
    normalized_score: Any,
    verdict: Any,
) -> JsonDict:
    synced = copy.deepcopy(dict(report))
    scoring = synced.get("scoring")
    if not isinstance(scoring, Mapping):
        return synced
    scoring_record = dict(scoring)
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
