"""Deterministic hard gates for Lean theorem candidates."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

from app.lean.parser import LeanCheckStatus
from app.lean.sanitizer import (
    SanitizationError,
    sanitize_lean_candidate,
    semantic_prelude_allowed_for_intent,
)


JsonDict = dict[str, Any]


@dataclass(frozen=True)
class HardGateIssue:
    gate: str
    message: str
    reason: str

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class HardGateResult:
    passed: bool
    lean_typecheck_passed: bool
    statement_shape_passed: bool
    auto_implicit_false_passed: bool
    proof_placeholder_passed: bool
    theorem_count: int
    sanitized_code: str | None
    issues: list[HardGateIssue] = field(default_factory=list)
    auto_implicit_inserted: bool = False
    import_inserted: bool = False

    def to_dict(self) -> JsonDict:
        data = asdict(self)
        data["issues"] = [issue.to_dict() for issue in self.issues]
        return data


def evaluate_hard_gates(
    *,
    lean_code: str,
    lean_check_result: Mapping[str, Any] | None,
    normalized_intent: Mapping[str, Any] | None = None,
) -> HardGateResult:
    issues: list[HardGateIssue] = []
    lean_typecheck_passed = _lean_check_passed(lean_check_result)
    if not lean_typecheck_passed:
        issues.append(
            HardGateIssue(
                gate="lean_typecheck",
                message="Lean type-check did not pass with the MVP sorry placeholder.",
                reason=str(
                    (lean_check_result or {}).get("classification")
                    or (lean_check_result or {}).get("status")
                    or "LEAN_CHECK_FAILED"
                ),
            )
        )

    try:
        sanitized = sanitize_lean_candidate(
            lean_code,
            allow_semantic_prelude=semantic_prelude_allowed_for_intent(
                normalized_intent
            ),
        )
    except SanitizationError as exc:
        issues.append(
            HardGateIssue(
                gate="statement_shape",
                message=str(exc),
                reason=exc.reason,
            )
        )
        return HardGateResult(
            passed=False,
            lean_typecheck_passed=lean_typecheck_passed,
            statement_shape_passed=False,
            auto_implicit_false_passed=exc.reason != "AUTO_IMPLICIT_TRUE",
            proof_placeholder_passed=exc.reason != "NON_PLACEHOLDER_PROOF",
            theorem_count=0,
            sanitized_code=None,
            issues=issues,
        )

    statement_shape_passed = sanitized.theorem_count == 1
    auto_implicit_false_passed = True
    proof_placeholder_passed = True
    return HardGateResult(
        passed=lean_typecheck_passed and not issues and statement_shape_passed,
        lean_typecheck_passed=lean_typecheck_passed,
        statement_shape_passed=statement_shape_passed,
        auto_implicit_false_passed=auto_implicit_false_passed,
        proof_placeholder_passed=proof_placeholder_passed,
        theorem_count=sanitized.theorem_count,
        sanitized_code=sanitized.code,
        issues=issues,
        auto_implicit_inserted=sanitized.auto_implicit_inserted,
        import_inserted=sanitized.import_inserted,
    )


def _lean_check_passed(lean_check_result: Mapping[str, Any] | None) -> bool:
    if not lean_check_result:
        return False
    classification = str(
        lean_check_result.get("classification") or lean_check_result.get("status") or ""
    )
    return bool(lean_check_result.get("passed")) and (
        not classification or classification == LeanCheckStatus.PASS_WITH_SORRY.value
    )
