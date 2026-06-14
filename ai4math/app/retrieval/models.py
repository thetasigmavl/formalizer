"""Typed retrieval boundary models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Mapping


JsonDict = dict[str, Any]
RetrievalSource = Literal[
    "trusted_db",
    "verified_synthetic",
    "leansearch",
    "loogle",
    "mathlib_local",
]

TRUSTED_DB_SOURCE: RetrievalSource = "trusted_db"
LOOGLE_SOURCE: RetrievalSource = "loogle"
LEANSEARCH_SOURCE: RetrievalSource = "leansearch"
MATHLIB_LOCAL_SOURCE: RetrievalSource = "mathlib_local"
VERIFIED_SYNTHETIC_SOURCE: RetrievalSource = "verified_synthetic"
EXTERNAL_RETRIEVAL_SOURCES = {LEANSEARCH_SOURCE, LOOGLE_SOURCE}
SUPPORTED_RETRIEVAL_SOURCES = {
    TRUSTED_DB_SOURCE,
    VERIFIED_SYNTHETIC_SOURCE,
    LEANSEARCH_SOURCE,
    LOOGLE_SOURCE,
    MATHLIB_LOCAL_SOURCE,
}


@dataclass(frozen=True)
class RetrievalRequest:
    canonical_english: str
    domain: str | None
    normalized_intent: Mapping[str, Any]
    top_k: int = 5

    def to_dict(self) -> JsonDict:
        return {
            "canonical_english": self.canonical_english,
            "domain": self.domain,
            "normalized_intent": dict(self.normalized_intent),
            "top_k": self.top_k,
        }


@dataclass(frozen=True)
class RetrievedCandidate:
    source: RetrievalSource
    name: str | None
    lean_type: str | None
    import_module: str | None
    score: float
    why_relevant: str
    raw_result: Mapping[str, Any]

    def __post_init__(self) -> None:
        if self.source not in SUPPORTED_RETRIEVAL_SOURCES:
            raise ValueError(f"Unsupported retrieval source: {self.source!r}")
        if not 0.0 <= self.score <= 1.0:
            raise ValueError(f"Retrieval score must be in [0, 1], got {self.score!r}")

    def to_dict(self) -> JsonDict:
        data = asdict(self)
        data["raw_result"] = dict(self.raw_result)
        return data


@dataclass(frozen=True)
class RetrievalWarning:
    source: str
    category: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)
    retryable: bool = True

    def to_dict(self) -> JsonDict:
        return {
            "source": self.source,
            "category": self.category,
            "message": self.message,
            "details": dict(self.details),
            "retryable": self.retryable,
        }


@dataclass(frozen=True)
class RetrievalResult:
    candidates: list[RetrievedCandidate]
    warnings: list[RetrievalWarning] = field(default_factory=list)
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> JsonDict:
        data = {
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "warnings": [warning.to_dict() for warning in self.warnings],
        }
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        return data
