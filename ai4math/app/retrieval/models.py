"""Typed retrieval boundary models."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping


JsonDict = dict[str, Any]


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
    source: str
    name: str | None
    lean_type: str | None
    import_module: str | None
    score: float
    why_relevant: str
    raw_result: Mapping[str, Any]

    def to_dict(self) -> JsonDict:
        data = asdict(self)
        data["raw_result"] = dict(self.raw_result)
        return data


@dataclass(frozen=True)
class RetrievalResult:
    candidates: list[RetrievedCandidate]

    def to_dict(self) -> JsonDict:
        return {"candidates": [candidate.to_dict() for candidate in self.candidates]}
