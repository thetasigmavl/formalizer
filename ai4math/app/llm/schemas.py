"""Typed request and response schemas for the LLM pipeline boundary."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, is_dataclass
from typing import Any, Mapping


JsonDict = dict[str, Any]


class SchemaValidationError(ValueError):
    """Raised when parsed LLM JSON does not match the expected schema."""


@dataclass(frozen=True)
class CanonicalizerRequest:
    problem: str
    language_hint: str | None = None

    def to_dict(self) -> JsonDict:
        return _drop_none(asdict(self))


@dataclass(frozen=True)
class CanonicalizerResponse:
    language: str
    canonical_english: str
    ambiguities: list[str]
    confidence: float

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CanonicalizerResponse":
        data = _require_mapping(data, cls.__name__)
        return cls(
            language=_require_str(data, "language"),
            canonical_english=_require_str(data, "canonical_english"),
            ambiguities=_require_str_list(data, "ambiguities"),
            confidence=_require_confidence(data, "confidence"),
        )

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class NormalizerRequest:
    canonical_english: str
    domain_hint: str | None = None

    def to_dict(self) -> JsonDict:
        return _drop_none(asdict(self))


@dataclass(frozen=True)
class ProbabilityNormalizerRequest:
    canonical_english: str
    base_normalized_intent: Mapping[str, Any] | "NormalizerResponse"
    domain_hint: str | None = None

    def to_dict(self) -> JsonDict:
        return _drop_none(
            {
                "canonical_english": self.canonical_english,
                "domain_hint": self.domain_hint,
                "base_normalized_intent": to_jsonable(self.base_normalized_intent),
            }
        )


@dataclass(frozen=True)
class IntentVariable:
    name: str
    type: str
    role: str

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "IntentVariable":
        data = _require_mapping(data, cls.__name__)
        return cls(
            name=_require_str(data, "name"),
            type=_require_str(data, "type"),
            role=_require_str(data, "role"),
        )


@dataclass(frozen=True)
class NormalizerResponse:
    domain: str
    variables: list[IntentVariable]
    assumptions: list[str]
    claim: str
    formal_choices: list[str]
    ambiguities: list[str]
    confidence: float
    semantic_ir: Mapping[str, Any] | None = None
    semantic_ir_warnings: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "NormalizerResponse":
        data = _require_mapping(data, cls.__name__)
        semantic_ir, semantic_ir_warnings = _optional_semantic_ir(data)
        return cls(
            domain=_require_str(data, "domain"),
            variables=[
                IntentVariable.from_dict(item)
                for item in _require_mapping_list(data, "variables")
            ],
            assumptions=_require_str_list(data, "assumptions"),
            claim=_require_str(data, "claim"),
            formal_choices=_require_str_list(data, "formal_choices"),
            ambiguities=_require_str_list(data, "ambiguities"),
            confidence=_require_confidence(data, "confidence"),
            semantic_ir=semantic_ir,
            semantic_ir_warnings=semantic_ir_warnings,
        )

    def to_dict(self) -> JsonDict:
        data = asdict(self)
        if self.semantic_ir is None:
            data.pop("semantic_ir", None)
        if not self.semantic_ir_warnings:
            data.pop("semantic_ir_warnings", None)
        return data


@dataclass(frozen=True)
class FormalizerRequest:
    original_problem: str
    canonical_english: str
    normalized_intent: Mapping[str, Any] | NormalizerResponse
    retrieved_candidates: list[Mapping[str, Any]]
    formalization_context: Mapping[str, Any] | None = None
    max_candidates: int = 1

    def to_dict(self) -> JsonDict:
        data = {
            "original_problem": self.original_problem,
            "canonical_english": self.canonical_english,
            "normalized_intent": to_jsonable(self.normalized_intent),
            "retrieved_candidates": [dict(item) for item in self.retrieved_candidates],
            "max_candidates": self.max_candidates,
        }
        if self.formalization_context is not None:
            data["formalization_context"] = to_jsonable(self.formalization_context)
        return data


@dataclass(frozen=True)
class LeanCandidateDraft:
    theorem_name: str
    lean_code: str
    imports: list[str]
    formalization_notes: list[str]
    possible_issues: list[str]
    confidence: float

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "LeanCandidateDraft":
        data = _require_mapping(data, cls.__name__)
        return cls(
            theorem_name=_require_str(data, "theorem_name"),
            lean_code=_require_str(data, "lean_code"),
            imports=_optional_str_list(data, "imports"),
            formalization_notes=_require_str_list(data, "formalization_notes"),
            possible_issues=_require_str_list(data, "possible_issues"),
            confidence=_require_confidence(data, "confidence"),
        )


@dataclass(frozen=True)
class FormalizerResponse:
    candidates: list[LeanCandidateDraft]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "FormalizerResponse":
        data = _require_mapping(data, cls.__name__)
        return cls(
            candidates=[
                LeanCandidateDraft.from_dict(item)
                for item in _require_mapping_list(data, "candidates")
            ]
        )

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class BacktranslatorRequest:
    lean_code: str
    canonical_english: str | None = None

    def to_dict(self) -> JsonDict:
        return _drop_none(asdict(self))


@dataclass(frozen=True)
class BacktranslatorResponse:
    natural_language: str
    variables: list[str]
    assumptions: list[str]
    claim: str
    ambiguities: list[str]
    confidence: float

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "BacktranslatorResponse":
        data = _require_mapping(data, cls.__name__)
        return cls(
            natural_language=_require_str(data, "natural_language"),
            variables=_require_str_list(data, "variables"),
            assumptions=_require_str_list(data, "assumptions"),
            claim=_require_str(data, "claim"),
            ambiguities=_require_str_list(data, "ambiguities"),
            confidence=_require_confidence(data, "confidence"),
        )

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class CriticRequest:
    original_problem: str
    canonical_english: str
    normalized_intent: Mapping[str, Any] | NormalizerResponse
    lean_code: str
    backtranslation: str | None = None

    def to_dict(self) -> JsonDict:
        return _drop_none(
            {
                "original_problem": self.original_problem,
                "canonical_english": self.canonical_english,
                "normalized_intent": to_jsonable(self.normalized_intent),
                "lean_code": self.lean_code,
                "backtranslation": self.backtranslation,
            }
        )


CRITIC_LABELS = {"PASS", "FAIL", "UNCERTAIN"}


@dataclass(frozen=True)
class CriticResponse:
    label: str
    score: float
    issues: list[str]
    reasoning: str
    confidence: float

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CriticResponse":
        data = _require_mapping(data, cls.__name__)
        label = _require_str(data, "label")
        if label not in CRITIC_LABELS:
            raise SchemaValidationError(
                f"CriticResponse.label must be one of {sorted(CRITIC_LABELS)}, got {label!r}"
            )
        return cls(
            label=label,
            score=_require_confidence(data, "score"),
            issues=_require_str_list(data, "issues"),
            reasoning=_require_str(data, "reasoning"),
            confidence=_require_confidence(data, "confidence"),
        )

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class RepairRequest:
    original_problem: str
    canonical_english: str
    normalized_intent: Mapping[str, Any] | NormalizerResponse
    previous_lean_code: str
    error_report: Mapping[str, Any]
    retrieved_candidates: list[Mapping[str, Any]]

    def to_dict(self) -> JsonDict:
        return {
            "original_problem": self.original_problem,
            "canonical_english": self.canonical_english,
            "normalized_intent": to_jsonable(self.normalized_intent),
            "previous_lean_code": self.previous_lean_code,
            "error_report": dict(self.error_report),
            "retrieved_candidates": [dict(item) for item in self.retrieved_candidates],
        }


@dataclass(frozen=True)
class RepairResponse:
    candidates: list[LeanCandidateDraft]
    repair_notes: list[str]
    unresolved_issues: list[str]
    confidence: float

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RepairResponse":
        data = _require_mapping(data, cls.__name__)
        return cls(
            candidates=[
                LeanCandidateDraft.from_dict(item)
                for item in _require_mapping_list(data, "candidates")
            ],
            repair_notes=_require_str_list(data, "repair_notes"),
            unresolved_issues=_require_str_list(data, "unresolved_issues"),
            confidence=_require_confidence(data, "confidence"),
        )

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class LLMCallRecord:
    provider: str
    model: str
    prompt_name: str
    prompt_version: str
    prompt_hash: str
    temperature: float
    max_tokens: int
    raw_response: str
    parsed_response: JsonDict
    provider_config: JsonDict = field(default_factory=dict)
    attempt_count: int = 1
    retry_count: int = 0
    retry_events: list[JsonDict] = field(default_factory=list)
    duration_ms: float | None = None
    response_metadata: JsonDict = field(default_factory=dict)
    parse_mode: str | None = None

    def to_dict(self) -> JsonDict:
        return asdict(self)


def to_jsonable(value: Any) -> Any:
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return value.to_dict()
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, Mapping):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [to_jsonable(item) for item in value]
    return value


def _drop_none(data: Mapping[str, Any]) -> JsonDict:
    return {key: value for key, value in data.items() if value is not None}


def _require_mapping(data: Mapping[str, Any] | Any, model_name: str) -> Mapping[str, Any]:
    if not isinstance(data, Mapping):
        raise SchemaValidationError(f"{model_name} must be a JSON object")
    return data


def _require_str(data: Mapping[str, Any], field_name: str) -> str:
    value = data.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise SchemaValidationError(f"{field_name} must be a non-empty string")
    return value


def _require_confidence(data: Mapping[str, Any], field_name: str) -> float:
    value = data.get(field_name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SchemaValidationError(f"{field_name} must be a number between 0 and 1")
    confidence = float(value)
    if confidence < 0.0 or confidence > 1.0:
        raise SchemaValidationError(f"{field_name} must be between 0 and 1")
    return confidence


def _require_str_list(data: Mapping[str, Any], field_name: str) -> list[str]:
    value = data.get(field_name)
    if not isinstance(value, list):
        raise SchemaValidationError(f"{field_name} must be a list of strings")
    for item in value:
        if not isinstance(item, str):
            raise SchemaValidationError(f"{field_name} must be a list of strings")
    return list(value)


def _optional_str_list(data: Mapping[str, Any], field_name: str) -> list[str]:
    if field_name not in data or data.get(field_name) is None:
        return []
    return _require_str_list(data, field_name)


def _require_mapping_list(data: Mapping[str, Any], field_name: str) -> list[Mapping[str, Any]]:
    value = data.get(field_name)
    if not isinstance(value, list):
        raise SchemaValidationError(f"{field_name} must be a list of objects")
    for item in value:
        if not isinstance(item, Mapping):
            raise SchemaValidationError(f"{field_name} must be a list of objects")
    return list(value)


def _optional_semantic_ir(data: Mapping[str, Any]) -> tuple[JsonDict | None, list[str]]:
    if "semantic_ir" not in data or data.get("semantic_ir") is None:
        return None, _optional_semantic_ir_warnings(data)

    raw_ir = data.get("semantic_ir")
    warnings = _optional_semantic_ir_warnings(data)
    if not isinstance(raw_ir, Mapping):
        return None, [
            *warnings,
            "semantic_ir ignored: semantic_ir must be a JSON object",
        ]

    raw_dict = dict(raw_ir)
    from app.validation.semantic_ir import (
        SemanticIR,
        SemanticIRValidationError,
        validate_ir_semantics,
    )

    try:
        semantic_ir = SemanticIR.from_dict(raw_dict, path="semantic_ir")
    except SemanticIRValidationError as exc:
        return None, [
            *warnings,
            f"semantic_ir validation warning: {_sanitize_semantic_ir_error(str(exc))}",
        ]
    diagnostics = validate_ir_semantics(semantic_ir, path="semantic_ir")
    for diagnostic in diagnostics:
        warnings.append(
            "semantic_ir validation "
            f"{diagnostic.severity}: "
            f"{_sanitize_semantic_ir_error(diagnostic.category)}"
        )
    if any(diagnostic.severity == "fail" for diagnostic in diagnostics):
        return None, warnings
    return semantic_ir.to_dict(), warnings


def _optional_semantic_ir_warnings(data: Mapping[str, Any]) -> list[str]:
    if "semantic_ir_warnings" not in data or data.get("semantic_ir_warnings") is None:
        return []
    value = data.get("semantic_ir_warnings")
    if isinstance(value, str):
        return [_sanitize_semantic_ir_error(value)]
    if not isinstance(value, list):
        return ["semantic_ir_warnings ignored: expected a string list"]
    warnings: list[str] = []
    for item in value:
        if isinstance(item, str):
            warnings.append(_sanitize_semantic_ir_error(item))
        else:
            warnings.append("semantic_ir_warnings item ignored: expected a string")
    return warnings


def _sanitize_semantic_ir_error(message: str) -> str:
    cleaned = " ".join(str(message).split())
    regex_replacements = (
        (r"https?://\S+", "[redacted_url]"),
        (r"sk-[A-Za-z0-9_-]+", "[redacted_key]"),
        (
            r"\b[A-Z0-9_]*(?:API_KEY|BASE_URL|TOKEN|SECRET)[A-Z0-9_]*\b",
            "[redacted_env]",
        ),
        (r"(?i)api[_-]?key\s*=\s*\S+", "[redacted_key_field]"),
    )
    for pattern, replacement in regex_replacements:
        cleaned = re.sub(pattern, replacement, cleaned)
    return cleaned[:240]
