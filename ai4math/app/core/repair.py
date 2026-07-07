"""Bounded repair policy and deterministic repair helpers."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from app.lean.parser import LeanCheckStatus
from app.validation.scoring import (
    ACCEPTABLE_REVIEW_VERDICTS,
    candidate_is_reviewable as validation_candidate_is_reviewable,
    candidate_selection_key as validation_candidate_selection_key,
)


JsonDict = dict[str, Any]
REPAIRABLE_VALIDATION_CATEGORIES = frozenset(
    {
        "extra_assumption",
        "missing_assumption",
        "wrong_domain",
        "wrong_quantifier",
        "off_by_one",
        "wrong_object_model",
        "wrong_conclusion",
        "stronger_statement",
        "weaker_statement",
        "missing_variable",
        "missing_domain",
        "missing_quantifier",
        "missing_positivity_assumption",
        "missing_finiteness_assumption",
        "missing_measurability_assumption",
        "lean_typecheck",
    }
)
NON_REPAIRABLE_VALIDATION_CATEGORIES = frozenset(
    {
        "auto_implicit",
        "erased_core_mathematical_content",
        "fake_uninterpreted_predicate",
        "hard_gate_failure",
        "malformed_theorem_statement",
        "proof_placeholder",
        "provider_validation_error",
        "schematic_hard_domain_formalization",
        "statement_shape",
    }
)
NON_REPAIRABLE_ERROR_TYPES = frozenset(
    {
        "provider_quota_exceeded",
        "provider_rate_limited",
        "provider_auth_error",
        "provider_timeout",
        "provider_network_error",
        "provider_bad_response",
        "provider_unknown_error",
        "provider_validation_error",
        "worker_error",
    }
)
SENSITIVE_TEXT_PATTERN = re.compile(
    r"(https?://\S+|OPENAI_API_KEY|AI4MATH_API_KEYS|AI4MATH_OPENAI_BASE_URL|"
    r"Authorization|api[_-]?key\s*[:=]\s*\S+|token\s*[:=]\s*\S+|"
    r"secret\s*[:=]\s*\S+|password\s*[:=]\s*\S+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RepairPolicy:
    enable_repair: bool = True
    max_repair_rounds: int = 1
    max_repair_candidates: int = 2
    min_score_for_repair: float = 0.45
    low_confidence_threshold: float = 0.85
    repairable_lean_statuses: tuple[str, ...] = (
        LeanCheckStatus.SYNTAX_ERROR.value,
        LeanCheckStatus.TYPE_MISMATCH.value,
        LeanCheckStatus.UNKNOWN_IDENTIFIER.value,
        LeanCheckStatus.INSTANCE_SYNTHESIS_FAILED.value,
        LeanCheckStatus.IMPORT_ERROR.value,
        LeanCheckStatus.OTHER_ERROR.value,
    )

    def __post_init__(self) -> None:
        if self.max_repair_rounds < 0:
            raise ValueError("max_repair_rounds must be non-negative")
        if self.max_repair_candidates < 0:
            raise ValueError("max_repair_candidates must be non-negative")
        if not 0.0 <= self.min_score_for_repair <= 1.0:
            raise ValueError("min_score_for_repair must be in [0, 1]")
        if not 0.0 <= self.low_confidence_threshold <= 1.0:
            raise ValueError("low_confidence_threshold must be in [0, 1]")

    @property
    def repairable_status_set(self) -> set[str]:
        return {str(status) for status in self.repairable_lean_statuses}

    def to_dict(self) -> JsonDict:
        data = asdict(self)
        data["repairable_lean_statuses"] = list(self.repairable_lean_statuses)
        return data


@dataclass(frozen=True)
class RepairDecision:
    should_repair: bool
    reason: str
    candidate_id: str | None = None
    trigger: str | None = None
    details: JsonDict = field(default_factory=dict)

    def to_dict(self) -> JsonDict:
        return {
            "should_repair": self.should_repair,
            "reason": self.reason,
            "candidate_id": self.candidate_id,
            "trigger": self.trigger,
            "details": dict(self.details),
        }


def build_repair_decision(
    *,
    candidates: Sequence[Any],
    task_errors: Sequence[Mapping[str, Any]] = (),
    normalized_intent: Mapping[str, Any] | None = None,
    policy: RepairPolicy | None = None,
) -> RepairDecision:
    policy = policy or RepairPolicy()
    if not policy.enable_repair:
        return RepairDecision(False, "repair disabled")
    if policy.max_repair_rounds <= 0 or policy.max_repair_candidates <= 0:
        return RepairDecision(False, "repair budget is zero")
    if _has_non_repairable_task_error(task_errors):
        return RepairDecision(False, "upstream provider or worker error is not repairable")
    if _has_severe_ambiguity(normalized_intent):
        return RepairDecision(False, "severe ambiguity requires human resolution")
    if not candidates:
        return RepairDecision(False, "no candidates to repair")
    if any(_candidate_acceptable(candidate, policy) for candidate in candidates):
        return RepairDecision(False, "best candidate is already acceptable")

    repairable_lean = [
        candidate
        for candidate in candidates
        if not _passed_lean(candidate)
        and _lean_status(candidate) in policy.repairable_status_set
    ]
    if repairable_lean and not any(_passed_lean(candidate) for candidate in candidates):
        selected = _best_attempt(repairable_lean)
        return RepairDecision(
            True,
            "no candidate passed Lean and at least one Lean failure is repairable",
            candidate_id=_candidate_id(selected),
            trigger="lean_failure",
            details={
                "lean_status": _lean_status(selected),
                "candidate_count": len(candidates),
            },
        )

    lean_passing = [candidate for candidate in candidates if _passed_lean(candidate)]
    repairable_validated = [
        candidate
        for candidate in lean_passing
        if _validation_repairable(candidate, policy)
    ]
    if repairable_validated:
        selected = max(repairable_validated, key=validation_candidate_selection_key)
        return RepairDecision(
            True,
            "best Lean-passing candidate has repairable validation issues",
            candidate_id=_candidate_id(selected),
            trigger="validation_low_confidence",
            details={
                "validation_verdict": _validation_verdict(selected),
                "validation_score": _validation_score(selected),
                "issue_categories": _issue_categories(_validation_report(selected)),
            },
        )

    return RepairDecision(False, "no repairable Lean or validation failure")


def build_repair_error_report(
    *,
    candidate: Any,
    decision: RepairDecision,
    policy: RepairPolicy,
) -> JsonDict:
    lean_result = _lean_result(candidate)
    validation_report = _validation_report(candidate)
    categories = _issue_categories(validation_report)
    return {
        "repair_trigger": decision.to_dict(),
        "policy": {
            "max_repair_rounds": policy.max_repair_rounds,
            "max_repair_candidates": policy.max_repair_candidates,
            "min_score_for_repair": policy.min_score_for_repair,
            "low_confidence_threshold": policy.low_confidence_threshold,
        },
        "candidate": {
            "candidate_id": _candidate_id(candidate),
            "theorem_name": _safe_text(getattr(candidate, "theorem_name", "")),
            "confidence": _confidence(candidate),
            "source_fingerprint": repair_source_fingerprint(
                str(getattr(candidate, "lean_code", "") or "")
            ),
        },
        "lean": _compact_lean_report(lean_result),
        "validation": _compact_validation_report(validation_report, candidate),
        "repair_focus": _repair_focus(
            lean_result=lean_result,
            validation_report=validation_report,
            categories=categories,
            decision=decision,
        ),
    }


def sanitize_repair_error_details(details: Mapping[str, Any]) -> JsonDict:
    sanitized = _sanitize_value(details, depth=0)
    return dict(sanitized) if isinstance(sanitized, Mapping) else {}


def repair_source_fingerprint(lean_code: str) -> str:
    return _normalized_source_fingerprint(lean_code)


def candidate_is_reviewable(candidate: Any) -> bool:
    return validation_candidate_is_reviewable(candidate)


def _candidate_acceptable(candidate: Any, policy: RepairPolicy) -> bool:
    if not candidate_is_reviewable(candidate):
        return False
    score = _validation_score(candidate)
    if score is None:
        return False
    if _validation_verdict(candidate) == "HIGH_CONFIDENCE":
        return True
    return score >= policy.low_confidence_threshold


def _validation_repairable(candidate: Any, policy: RepairPolicy) -> bool:
    verdict = _validation_verdict(candidate)
    score = _validation_score(candidate)
    if verdict in ACCEPTABLE_REVIEW_VERDICTS and (
        score is None or score >= policy.low_confidence_threshold
    ):
        return False
    report = _validation_report(candidate)
    categories = set(_issue_categories(report))
    if _has_non_repairable_validation_failure(report, categories):
        return False
    if not _semantic_validation_gates_passed(candidate, report):
        return False
    if categories & REPAIRABLE_VALIDATION_CATEGORIES and verdict in {
        "REJECTED",
        "NEEDS_REPAIR",
        "HUMAN_REVIEW",
    }:
        return True
    if verdict == "NEEDS_REPAIR":
        return True
    if verdict == "HUMAN_REVIEW" and score is not None and score < policy.low_confidence_threshold:
        return bool(categories & REPAIRABLE_VALIDATION_CATEGORIES)
    return False


def _best_attempt(candidates: Sequence[Any]) -> Any:
    return max(candidates, key=validation_candidate_selection_key)


def _normalized_source_fingerprint(lean_code: str) -> str:
    normalized_lines: list[str] = []
    for line in lean_code.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("--"):
            continue
        if stripped.startswith("/-") and stripped.endswith("-/"):
            continue
        if stripped.startswith("theorem "):
            stripped = _normalize_theorem_declaration_line(stripped)
        normalized_lines.append(re.sub(r"\s+", " ", stripped))
    return "\n".join(normalized_lines)


def _normalize_theorem_declaration_line(line: str) -> str:
    line = re.sub(r"\btheorem\s+[A-Za-z0-9_']+", "theorem <name>", line, count=1)
    line = re.sub(r"\blemma\s+[A-Za-z0-9_']+", "lemma <name>", line, count=1)
    return line


def _compact_lean_report(lean_result: Mapping[str, Any]) -> JsonDict:
    return {
        "status": _safe_text(lean_result.get("status")),
        "classification": _safe_text(lean_result.get("classification")),
        "passed": bool(lean_result.get("passed")),
        "message": _safe_text(lean_result.get("message")),
        "error_summary": _lean_error_summary(lean_result),
        "stderr_prefix": _safe_text(lean_result.get("stderr"), max_length=800),
        "stdout_prefix": _safe_text(lean_result.get("stdout"), max_length=400),
    }


def _lean_error_summary(lean_result: Mapping[str, Any]) -> JsonDict:
    output = "\n".join(
        str(lean_result.get(key) or "")
        for key in ("stdout", "stderr", "message")
    )
    if not output.strip():
        return {}

    invalid_field = re.search(
        r"Invalid field `([^`]+)`:[^\n]*environment does not contain `([^`]+)`",
        output,
    )
    if invalid_field:
        field, missing = invalid_field.groups()
        return {
            "kind": "invalid_field_projection",
            "field": _safe_text(field, max_length=120),
            "missing_declaration": _safe_text(missing, max_length=160),
            "guidance": (
                "Do not reuse this field projection unless the matching Mathlib "
                "import and declaration are verified."
            ),
        }

    unknown = re.search(
        r"(?:unknown identifier|unknown constant|unknown declaration|unknown namespace)\s+'?`?([^'`\s]+)",
        output,
        re.IGNORECASE,
    )
    if unknown:
        return {
            "kind": "unknown_identifier",
            "identifier": _safe_text(unknown.group(1), max_length=160),
            "guidance": "Use only verified API names or choose an API-light statement shape.",
        }

    import_error = re.search(
        r"(?:unknown module prefix|cannot find module|failed to load module)\s+'?`?([^'`\s]+)",
        output,
        re.IGNORECASE,
    )
    if import_error:
        return {
            "kind": "import_error",
            "module": _safe_text(import_error.group(1), max_length=180),
            "guidance": "Use verified import hints or fall back to import Mathlib.",
        }

    return {}


def _compact_validation_report(report: Mapping[str, Any], candidate: Any) -> JsonDict:
    categories = _issue_categories(report)
    semantic_diagnostics = report.get("semantic_diagnostics")
    concept_diagnostics = report.get("concept_diagnostics")
    return {
        "verdict": _validation_verdict(candidate),
        "score": _validation_score(candidate),
        "hard_gates": _compact_gate_report(report.get("hard_gates")),
        "hidden_assumption_check": _compact_gate_report(report.get("hidden_assumption_check")),
        "roundtrip": _compact_semantic_stage(report.get("roundtrip")),
        "critic": _compact_semantic_stage(report.get("critic")),
        "issue_categories": categories[:20],
        "primary_rejection_reason": _compact_issue(report.get("primary_rejection_reason")),
        "detected_drifts": _compact_issues(report.get("detected_drifts")),
        "issue_taxonomy": _compact_issues(report.get("issue_taxonomy")),
        "review_summary": _safe_text(report.get("review_summary"), max_length=500),
        "semantic_diagnostics": _compact_diagnostic_summary(semantic_diagnostics),
        "concept_diagnostics": _compact_diagnostic_summary(concept_diagnostics),
    }


def _compact_gate_report(value: Any) -> JsonDict:
    if not isinstance(value, Mapping):
        return {}
    return {
        "passed": value.get("passed"),
        "issues": _compact_issues(value.get("issues")),
        "detected_drifts": _compact_issues(value.get("detected_drifts")),
    }


def _compact_semantic_stage(value: Any) -> JsonDict:
    if not isinstance(value, Mapping):
        return {}
    return {
        "verdict": _safe_text(value.get("verdict")),
        "effective_verdict": _safe_text(value.get("effective_verdict")),
        "label": _safe_text(value.get("label")),
        "score": value.get("score"),
        "confidence": value.get("confidence"),
        "passed": value.get("passed"),
        "status": _safe_text(value.get("status")),
        "reason": _safe_text(value.get("reason") or value.get("reasoning"), max_length=500),
        "claim": _safe_text(value.get("claim"), max_length=500),
        "backtranslation": _safe_text(value.get("backtranslation"), max_length=700),
        "differences": _safe_text_list(value.get("differences"), limit=5, max_length=240),
        "detected_drifts": _compact_issues(value.get("detected_drifts"), limit=5),
        "issues": _compact_issues(value.get("issues")),
    }


def _compact_issue(value: Any) -> JsonDict | None:
    if not isinstance(value, Mapping):
        return None
    issue = {
        "category": _safe_text(value.get("category")),
        "severity": _safe_text(value.get("severity")),
        "message": _safe_text(value.get("message"), max_length=400),
    }
    evidence = _compact_evidence(value.get("evidence"))
    if evidence:
        issue["evidence"] = evidence
    return issue


def _compact_issues(value: Any, *, limit: int = 8) -> list[JsonDict]:
    if not isinstance(value, list):
        return []
    issues = [_compact_issue(item) for item in value[:limit]]
    return [item for item in issues if item]


def _compact_diagnostic_summary(value: Any) -> JsonDict:
    if not isinstance(value, Mapping):
        return {}
    issues = value.get("diagnostic_issues") or value.get("issues") or []
    compact_issues = []
    if isinstance(issues, list):
        compact_issues = [_compact_issue(item) for item in issues[:10]]
        compact_issues = [item for item in compact_issues if item]
    return {
        "summary": _safe_text(value.get("summary"), max_length=400),
        "issue_categories": [
            issue["category"]
            for issue in compact_issues
            if issue.get("category")
        ][:10],
    }


def _repair_focus(
    *,
    lean_result: Mapping[str, Any],
    validation_report: Mapping[str, Any],
    categories: Sequence[str],
    decision: RepairDecision,
) -> JsonDict:
    unique_categories = _unique([str(category) for category in categories if category])
    semantic_categories = [
        category
        for category in unique_categories
        if category in REPAIRABLE_VALIDATION_CATEGORIES
    ]
    if semantic_categories:
        primary = validation_report.get("primary_rejection_reason")
        return {
            "kind": "semantic_validation_rewrite",
            "required_action": (
                "Change the theorem statement semantics or statement shape so it "
                "matches the canonical intent; do not only rename the theorem, "
                "change imports, or reformat the same statement."
            ),
            "repairable_categories": semantic_categories[:12],
            "primary_rejection_reason": _compact_issue(primary),
            "source_candidate_must_change": True,
            "same_fingerprint_is_ineffective": True,
            "trigger": decision.trigger,
        }
    if lean_result:
        return {
            "kind": "lean_error_repair",
            "required_action": (
                "Fix the Lean statement using verified APIs without weakening or "
                "strengthening the original theorem."
            ),
            "trigger": decision.trigger,
        }
    return {
        "kind": "unknown_repair",
        "required_action": "Preserve the canonical theorem and explain unresolved issues.",
        "trigger": decision.trigger,
    }


def _compact_evidence(value: Any) -> Any:
    if not isinstance(value, Mapping):
        return None
    allowed: JsonDict = {}
    for key in (
        "expected",
        "actual",
        "expected_term",
        "actual_operator",
        "expected_operator",
        "lean_terms",
        "domain_tags",
        "missing_models",
        "expected_markers",
    ):
        if key not in value:
            continue
        item = value.get(key)
        if isinstance(item, str):
            allowed[key] = _safe_text(item, max_length=220)
        elif isinstance(item, list):
            allowed[key] = _safe_text_list(item, limit=8, max_length=160)
        elif item is not None:
            allowed[key] = item
    return allowed or None


def _safe_text_list(value: Any, *, limit: int, max_length: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [_safe_text(item, max_length=max_length) for item in value[:limit]]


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


def _has_non_repairable_validation_failure(
    report: Mapping[str, Any],
    categories: set[str],
) -> bool:
    if categories & NON_REPAIRABLE_VALIDATION_CATEGORIES:
        return True
    hard_gates = report.get("hard_gates")
    if isinstance(hard_gates, Mapping) and hard_gates.get("passed") is False:
        return True
    return False


def _semantic_validation_gates_passed(candidate: Any, report: Mapping[str, Any]) -> bool:
    if not _passed_lean(candidate):
        return False
    hard_gates = report.get("hard_gates")
    if isinstance(hard_gates, Mapping) and hard_gates.get("passed") is False:
        return False
    if getattr(candidate, "validation_report", None) is None:
        return False
    return True


def _has_non_repairable_task_error(task_errors: Sequence[Mapping[str, Any]]) -> bool:
    for error in task_errors:
        error_type = str(error.get("error_type") or "")
        if error_type in NON_REPAIRABLE_ERROR_TYPES:
            return True
    return False


def _has_severe_ambiguity(normalized_intent: Mapping[str, Any] | None) -> bool:
    if not isinstance(normalized_intent, Mapping):
        return False
    if _is_deterministic_live_normalization(normalized_intent):
        return False
    ambiguities = normalized_intent.get("ambiguities")
    if isinstance(ambiguities, list):
        for item in ambiguities:
            text = str(item).lower()
            if "severe" in text or "high" in text or "human" in text:
                return True
    semantic_ir = normalized_intent.get("semantic_ir") or normalized_intent.get("expected_ir")
    if isinstance(semantic_ir, Mapping):
        expectations = semantic_ir.get("validation_expectations")
        if isinstance(expectations, Mapping) and expectations.get(
            "requires_human_ambiguity_resolution"
        ):
            return True
        notes = semantic_ir.get("ambiguity_notes")
        if isinstance(notes, list):
            return any(
                isinstance(note, Mapping) and note.get("severity") == "high"
                for note in notes
            )
    return False


def _is_deterministic_live_normalization(normalized_intent: Mapping[str, Any]) -> bool:
    metadata = normalized_intent.get("normalization")
    if isinstance(metadata, Mapping) and metadata.get("mode") == "deterministic":
        return True
    warnings = normalized_intent.get("semantic_ir_warnings")
    if isinstance(warnings, list):
        return any("deterministic_normalizer" in str(item) for item in warnings)
    if isinstance(warnings, str):
        return "deterministic_normalizer" in warnings
    return False


def _lean_result(candidate: Any) -> Mapping[str, Any]:
    value = getattr(candidate, "lean_check_result", None)
    return dict(value) if isinstance(value, Mapping) else {}


def _validation_report(candidate: Any) -> Mapping[str, Any]:
    value = getattr(candidate, "validation_report", None)
    return dict(value) if isinstance(value, Mapping) else {}


def _lean_status(candidate: Any) -> str | None:
    lean = _lean_result(candidate)
    status = lean.get("status") or lean.get("classification")
    return str(status) if status is not None else None


def _passed_lean(candidate: Any) -> bool:
    return bool(getattr(candidate, "passed_lean", False))


def _validation_verdict(candidate: Any) -> str | None:
    verdict = getattr(candidate, "validation_verdict", None)
    return str(verdict) if verdict is not None else None


def _validation_score(candidate: Any) -> float | None:
    value = getattr(candidate, "validation_score", None)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _confidence(candidate: Any) -> float:
    try:
        return float(getattr(candidate, "confidence", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _candidate_id(candidate: Any) -> str | None:
    value = getattr(candidate, "candidate_id", None)
    return str(value) if value is not None else None


def _safe_text(value: Any, *, max_length: int = 300) -> str:
    if value is None:
        return ""
    text = SENSITIVE_TEXT_PATTERN.sub("[redacted]", str(value))
    text = " ".join(text.split())
    return text[:max_length]


def _sanitize_value(value: Any, *, depth: int) -> Any:
    if depth >= 4:
        return _safe_text(value)
    if isinstance(value, Mapping):
        result: JsonDict = {}
        for key, item in list(value.items())[:30]:
            key_text = str(key)
            if _sensitive_key(key_text):
                continue
            result[key_text] = _sanitize_value(item, depth=depth + 1)
        return result
    if isinstance(value, list):
        return [_sanitize_value(item, depth=depth + 1) for item in value[:30]]
    if isinstance(value, tuple):
        return _sanitize_value(list(value), depth=depth)
    if isinstance(value, str):
        return _safe_text(value, max_length=800)
    return value


def _sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(
        marker in lowered
        for marker in (
            "api_key",
            "apikey",
            "authorization",
            "token",
            "secret",
            "password",
            "base_url",
            "url",
            "endpoint",
            "provider_config",
            "raw_response",
        )
    )


def _unique(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        unique.append(item)
    return unique
