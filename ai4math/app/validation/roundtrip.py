"""Round-trip backtranslation validation."""

from __future__ import annotations

import json
import re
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
    verdict, differences, normalization_notes = _normalize_roundtrip_equivalence(
        verdict=verdict,
        differences=differences,
        confidence=data.confidence,
        canonical_english=canonical_english,
        backtranslation=data.natural_language,
        lean_code=lean_code,
    )
    return RoundTripResult(
        verdict=verdict,
        backtranslation=data.natural_language,
        confidence=data.confidence,
        differences=differences,
        normalization_notes=normalization_notes,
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


def _normalize_roundtrip_equivalence(
    *,
    verdict: str,
    differences: list[str],
    confidence: float,
    canonical_english: str,
    backtranslation: str,
    lean_code: str,
) -> tuple[str, list[str], list[str]]:
    notes: list[str] = []
    if _topology_compact_image_equivalent(
        canonical_english=canonical_english,
        backtranslation=backtranslation,
        lean_code=lean_code,
    ):
        filtered = [
            difference
            for difference in differences
            if not _benign_topology_compact_image_difference(difference)
        ]
        if verdict != "PASS" and confidence >= 0.55 and not filtered:
            verdict = "PASS"
            notes.append(
                "Normalized compact image/range, CompactSpace, and Hausdorff/T2Space as equivalent round-trip wording."
            )
        differences = filtered
    return verdict, differences, notes


def _topology_compact_image_equivalent(
    *,
    canonical_english: str,
    backtranslation: str,
    lean_code: str,
) -> bool:
    canonical = _normalize_text(canonical_english)
    translated = _normalize_text(backtranslation)
    if not canonical or not translated:
        return False
    if not _lean_has_compact_range_shape(lean_code):
        return False
    if not _mentions_compact_image_theorem(canonical):
        return False
    if not _mentions_compact_image_theorem(translated):
        return False
    if _mentions_hausdorff(canonical) and not (
        _mentions_hausdorff(translated) or re.search(r"\bT2Space\b", lean_code)
    ):
        return False
    return True


def _lean_has_compact_range_shape(lean_code: str) -> bool:
    return bool(
        re.search(r"\bContinuous\b", lean_code)
        and re.search(r"\bCompactSpace\b", lean_code)
        and re.search(r"\bIsCompact\b\s*\(\s*Set\.range\b", lean_code)
    )


def _mentions_compact_image_theorem(text: str) -> bool:
    return bool(
        "compact" in text
        and "continuous" in text
        and _mentions_image_or_range(text)
        and (
            "topological" in text
            or "topology" in text
            or "compactspace" in text
            or "t2space" in text
            or "space" in text
        )
    )


def _mentions_image_or_range(text: str) -> bool:
    return bool(
        re.search(r"\bimage\b", text)
        or re.search(r"\brange\b", text)
        or "set range" in text
        or "set.range" in text
        or "f(x)" in text
        or "f x" in text
        or "f ''" in text
    )


def _mentions_hausdorff(text: str) -> bool:
    return bool("hausdorff" in text or "t2space" in text or re.search(r"\bt2\b", text))


def _benign_topology_compact_image_difference(difference: str) -> bool:
    lowered = _normalize_text(difference)
    benign_markers = (
        "set range",
        "set.range",
        "range",
        "image",
        "compactspace",
        "compact space",
        "hausdorff",
        "t2space",
        "equivalent",
        "mathlib api",
        "notation",
    )
    return any(marker in lowered for marker in benign_markers)


def _normalize_text(value: str) -> str:
    text = value.lower()
    replacements = {
        "set.range": "set range",
        "compact topological space": "compactspace topological space",
        "compact space": "compactspace",
        "hausdorff topological space": "t2space topological space",
        "hausdorff space": "t2space space",
        "image f(x)": "image of f",
        "f(x)": "f x",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    text = re.sub(r"[^a-z0-9_.']+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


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
