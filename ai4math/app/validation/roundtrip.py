"""Round-trip backtranslation validation."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from typing import Any, Callable, MutableMapping

from app.llm.client import LLMClient
from app.llm.schemas import BacktranslatorRequest, LLMCallRecord, to_jsonable


JsonDict = dict[str, Any]
VALID_VERDICTS = {"PASS", "FAIL", "UNCERTAIN"}


@dataclass(frozen=True)
class RoundTripResult:
    verdict: str
    backtranslation: str
    confidence: float
    differences: list[str] = field(default_factory=list)
    normalization_notes: list[str] = field(default_factory=list)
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
    llm_cache: MutableMapping[str, Any] | None = None,
) -> RoundTripResult:
    request = BacktranslatorRequest(
        lean_code=lean_code,
        canonical_english=canonical_english,
    )
    result, cache_hit = _cached_llm_call(
        llm_cache,
        "backtranslator",
        request,
        lambda: llm_client.backtranslate(request),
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
        normalization_notes=[],
        llm_call=_record_to_dict(result.record, cache_hit=cache_hit),
    )


def _infer_roundtrip_verdict(*, confidence: float, differences: list[str]) -> str:
    if differences:
        return "UNCERTAIN" if confidence >= 0.55 else "FAIL"
    if confidence >= 0.75:
        return "PASS"
    if confidence >= 0.45:
        return "UNCERTAIN"
    return "FAIL"


def _cached_llm_call(
    cache: MutableMapping[str, Any] | None,
    prompt_name: str,
    request: Any,
    producer: Callable[[], Any],
) -> tuple[Any, bool]:
    if cache is None:
        return producer(), False
    cache_key = _llm_cache_key(prompt_name, request)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached, True
    result = producer()
    cache[cache_key] = result
    return result, False


def _llm_cache_key(prompt_name: str, request: Any) -> str:
    encoded = json.dumps(
        {"prompt_name": prompt_name, "request": to_jsonable(request)},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return "llm:" + sha256(encoded).hexdigest()


def _record_to_dict(record: LLMCallRecord, *, cache_hit: bool = False) -> JsonDict:
    return {
        "provider": record.provider,
        "model": record.model,
        "prompt_name": record.prompt_name,
        "prompt_version": record.prompt_version,
        "prompt_hash": record.prompt_hash,
        "temperature": record.temperature,
        "max_tokens": record.max_tokens,
        "attempt_count": 0 if cache_hit else record.attempt_count,
        "provider_attempt_count": record.attempt_count,
        "retry_count": 0 if cache_hit else record.retry_count,
        "retry_after_seconds": [
            event.get("retry_after_seconds")
            for event in record.retry_events
            if isinstance(event.get("retry_after_seconds"), (int, float))
        ],
        "duration_ms": 0.0 if cache_hit else record.duration_ms,
        "provider_duration_ms": record.duration_ms,
        "cache_hit": cache_hit,
    }
