"""Typed request and response schemas for the LLM pipeline boundary."""

from __future__ import annotations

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

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "NormalizerResponse":
        data = _require_mapping(data, cls.__name__)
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
        )

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class FormalizerRequest:
    original_problem: str
    canonical_english: str
    normalized_intent: Mapping[str, Any] | NormalizerResponse
    retrieved_candidates: list[Mapping[str, Any]]

    def to_dict(self) -> JsonDict:
        return {
            "original_problem": self.original_problem,
            "canonical_english": self.canonical_english,
            "normalized_intent": to_jsonable(self.normalized_intent),
            "retrieved_candidates": [dict(item) for item in self.retrieved_candidates],
        }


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
