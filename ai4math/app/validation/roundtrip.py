"""Round-trip backtranslation validation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from app.llm.client import LLMClient
from app.llm.schemas import BacktranslatorRequest, LLMCallRecord


JsonDict = dict[str, Any]
VALID_VERDICTS = {"PASS", "FAIL", "UNCERTAIN"}


@dataclass(frozen=True)
class RoundTripResult:
    verdict: str
    backtranslation: str
    confidence: float
    differences: list[str] = field(default_factory=list)
    llm_call: JsonDict | None = None

    @property
    def passed(self) -> bool:
        return self.verdict == "PASS"

    def to_dict(self) -> JsonDict:
        return asdict(self)


def run_roundtrip(
    *,
    llm_client: LLMClient,
    lean_code: str,
    canonical_english: str,
) -> RoundTripResult:
    result = llm_client.backtranslate(
        BacktranslatorRequest(
            lean_code=lean_code,
            canonical_english=canonical_english,
        )
    )
    data = result.data
    differences = list(data.ambiguities)
    verdict = _infer_roundtrip_verdict(
        confidence=data.confidence,
        differences=differences,
    )
    return RoundTripResult(
        verdict=verdict,
        backtranslation=data.natural_language,
        confidence=data.confidence,
        differences=differences,
        llm_call=_record_to_dict(result.record),
    )


def _infer_roundtrip_verdict(*, confidence: float, differences: list[str]) -> str:
    if differences:
        return "UNCERTAIN" if confidence >= 0.55 else "FAIL"
    if confidence >= 0.75:
        return "PASS"
    if confidence >= 0.45:
        return "UNCERTAIN"
    return "FAIL"


def _record_to_dict(record: LLMCallRecord) -> JsonDict:
    return record.to_dict()

