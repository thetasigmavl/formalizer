"""Semantic validation scoring."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping


JsonDict = dict[str, Any]
ROUNDTRIP_POINTS = 30.0
CRITIC_POINTS = 25.0
STYLE_POINTS = 10.0
IMPLEMENTED_MAX_POINTS = ROUNDTRIP_POINTS + CRITIC_POINTS + STYLE_POINTS
REJECTED_SCORE_CAP = 0.54
REVIEWABLE_SCORE_FLOOR = 0.75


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
    normalized = earned / IMPLEMENTED_MAX_POINTS
    raw_earned = earned
    raw_normalized = normalized
    adjustments: list[JsonDict] = []
    verdict = _verdict_for_score(normalized)
    if blocking_semantic_drift:
        verdict = "REJECTED"
        normalized = min(normalized, REJECTED_SCORE_CAP)
        earned = normalized * IMPLEMENTED_MAX_POINTS
        adjustments.append(
            {
                "kind": "hard_reject_cap",
                "floor_or_cap": REJECTED_SCORE_CAP,
                "raw_normalized_score": raw_normalized,
                "reason": "Blocking semantic drift forces rejection regardless of soft score.",
            }
        )
    elif soft_warning_review_floor:
        if normalized < REVIEWABLE_SCORE_FLOOR:
            normalized = REVIEWABLE_SCORE_FLOOR
            earned = normalized * IMPLEMENTED_MAX_POINTS
            adjustments.append(
                {
                    "kind": "reviewable_floor",
                    "floor_or_cap": REVIEWABLE_SCORE_FLOOR,
                    "raw_normalized_score": raw_normalized,
                    "reason": (
                        "Lean and semantic hard gates were clean; low soft score "
                        "only requires human review."
                    ),
                }
            )
        floored_verdict = _verdict_for_score(normalized)
        if _verdict_rank(floored_verdict) > _verdict_rank(verdict):
            verdict = floored_verdict
        if verdict in {"REJECTED", "NEEDS_REPAIR"}:
            verdict = "HUMAN_REVIEW"
    if critic_verdict == "FAIL" and verdict == "HIGH_CONFIDENCE":
        verdict = "HUMAN_REVIEW"
    breakdown = ScoreBreakdown(
        round_trip=roundtrip_points,
        critic=critic_points,
        style_import_quality=style_points,
        earned_points=earned,
        normalized_score=normalized,
        raw_earned_points=raw_earned,
        raw_normalized_score=raw_normalized,
    )
    return ScoringResult(
        score=normalized,
        normalized_score=normalized,
        verdict=verdict,
        breakdown=breakdown,
        raw_score=raw_normalized,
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


def _verdict_for_score(normalized_score: float) -> str:
    if normalized_score < 0.55:
        return "REJECTED"
    if normalized_score < 0.75:
        return "NEEDS_REPAIR"
    if normalized_score < 0.88:
        return "HUMAN_REVIEW"
    return "HIGH_CONFIDENCE"


def _verdict_rank(verdict: str) -> int:
    return {
        "REJECTED": 0,
        "NEEDS_REPAIR": 1,
        "HUMAN_REVIEW": 2,
        "HIGH_CONFIDENCE": 3,
    }.get(verdict, 0)


def _clamp(value: float | None) -> float:
    if value is None:
        return 0.0
    return max(0.0, min(float(value), 1.0))
