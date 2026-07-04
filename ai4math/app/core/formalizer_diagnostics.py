"""Local diagnostics for formalizer request size and provider-call shape.

This module is developer-facing CLI/test infrastructure. It does not connect to
the public API and it does not print raw prompts, user problems, provider
headers, or API keys.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from app.core.config import AppSettings, load_settings
from app.core.formalization_context import (
    build_formalization_context,
    compact_normalized_intent_for_formalizer,
    compress_retrieved_candidates_for_formalizer,
    formalizer_payload_size_metadata,
)
from app.core.llm_factory import create_llm_client
from app.llm.client import LLMClient, LLMProviderCallError, LLMResponseError
from app.llm.mock_provider import MockLLMProvider
from app.llm.schemas import FormalizerRequest
from app.validation.semantic_ir import (
    HardTheoremBenchmarkRow,
    load_hard_theorem_benchmark_jsonl,
)


JsonDict = dict[str, Any]
DEFAULT_HARD_THEOREM_DATASET = "benchmarks/datasets/hard_theorem_formalization.jsonl"
FORMALIZER_INPUT_SIZE_RISK_CHARS = 12000
FORMALIZER_PROMPT_SIZE_RISK_CHARS = 18000
RETRIEVED_CONTEXT_SIZE_RISK_CHARS = 3000


def build_formalizer_request_from_benchmark_row(
    row: HardTheoremBenchmarkRow,
) -> tuple[FormalizerRequest, JsonDict]:
    """Build the compact formalizer request used for offline diagnostics."""

    normalized_intent = _normalized_intent_payload(row)
    retrieved_candidates = compress_retrieved_candidates_for_formalizer(
        [_fake_retrieved_candidate(row)]
    )
    compact_normalized_intent = compact_normalized_intent_for_formalizer(
        normalized_intent
    )
    formalization_context = build_formalization_context(
        original_problem=row.natural_language,
        canonical_english=row.expected_canonical,
        normalized_intent=normalized_intent,
        retrieved_candidates=retrieved_candidates,
        domain_hint=row.domain,
    )
    request = FormalizerRequest(
        original_problem=row.natural_language,
        canonical_english=row.expected_canonical,
        normalized_intent=compact_normalized_intent,
        retrieved_candidates=retrieved_candidates,
        formalization_context=formalization_context,
    )
    size_metadata = formalizer_payload_size_metadata(
        request_dict=request.to_dict(),
        normalized_intent=compact_normalized_intent,
        retrieved_candidates=retrieved_candidates,
        formalization_context=formalization_context,
        requested_candidate_count=1,
    )
    return request, size_metadata


def formalizer_request_diagnostics(
    *,
    llm_client: LLMClient,
    request: FormalizerRequest,
    size_metadata: Mapping[str, Any] | None = None,
    provider_options: Mapping[str, object] | None = None,
) -> JsonDict:
    """Return sanitized formalizer diagnostics without calling the provider."""

    diagnostics = dict(
        llm_client.request_diagnostics(
            "formalizer",
            request,
            provider_options=provider_options,
        )
    )
    diagnostics.update({str(key): value for key, value in (size_metadata or {}).items()})
    diagnostics["timeout_risk_categories"] = classify_formalizer_timeout_risk(
        diagnostics
    )
    return sanitize_formalizer_diagnostics(diagnostics)


def collect_benchmark_formalizer_diagnostics(
    *,
    llm_client: LLMClient,
    dataset_path: str = DEFAULT_HARD_THEOREM_DATASET,
    domains: Iterable[str] | None = None,
    limit: int | None = None,
    provider_options: Mapping[str, object] | None = None,
) -> list[JsonDict]:
    """Collect dry-run formalizer diagnostics across existing benchmark rows."""

    domain_filter = {domain.strip() for domain in domains or [] if domain.strip()}
    rows = load_hard_theorem_benchmark_jsonl(dataset_path)
    results: list[JsonDict] = []
    for row in rows:
        if domain_filter and row.domain not in domain_filter:
            continue
        request, size_metadata = build_formalizer_request_from_benchmark_row(row)
        diagnostics = formalizer_request_diagnostics(
            llm_client=llm_client,
            request=request,
            size_metadata=size_metadata,
            provider_options=provider_options,
        )
        diagnostics["case_id"] = row.id
        diagnostics["domain"] = row.domain
        diagnostics["difficulty"] = row.difficulty
        results.append(diagnostics)
        if limit is not None and len(results) >= limit:
            break
    return results


def classify_formalizer_timeout_risk(diagnostics: Mapping[str, Any]) -> list[str]:
    risks: list[str] = []
    input_chars = _int_value(diagnostics.get("formalizer_input_chars"))
    rendered_prompt_chars = _int_value(diagnostics.get("rendered_prompt_chars"))
    retrieved_chars = _int_value(diagnostics.get("retrieved_context_chars"))
    if input_chars >= FORMALIZER_INPUT_SIZE_RISK_CHARS:
        risks.append("payload_size_risk")
    if rendered_prompt_chars >= FORMALIZER_PROMPT_SIZE_RISK_CHARS:
        risks.append("rendered_prompt_size_risk")
    if retrieved_chars >= RETRIEVED_CONTEXT_SIZE_RISK_CHARS:
        risks.append("retrieval_context_size_risk")
    if diagnostics.get("response_format_enabled"):
        risks.append("provider_json_object_mode_enabled")
    if not diagnostics.get("base_url_configured") and diagnostics.get("provider") != "mock":
        risks.append("provider_base_url_not_configured")
    return risks


def sanitize_formalizer_diagnostics(data: Mapping[str, Any]) -> JsonDict:
    safe: JsonDict = {}
    allowed_keys = {
        "attempt_count",
        "base_url_configured",
        "bad_response_retry_count",
        "case_id",
        "candidate_count_requested",
        "difficulty",
        "domain",
        "elapsed_ms",
        "error_type",
        "formalization_context_chars",
        "formalization_context_domain_tags",
        "formalizer_input_chars",
        "input_chars",
        "max_tokens",
        "model",
        "normalized_intent_chars",
        "prompt_hash",
        "prompt_name",
        "prompt_version",
        "provider",
        "provider_code",
        "provider_retry_count",
        "provider_status_code",
        "rendered_prompt_chars",
        "request_input_chars",
        "request_max_tokens",
        "request_model",
        "request_prompt_name",
        "request_prompt_version",
        "request_provider",
        "request_provider_options",
        "request_reasoning_effort",
        "request_rendered_prompt_chars",
        "request_response_format",
        "request_response_format_enabled",
        "request_temperature",
        "response_format",
        "response_format_enabled",
        "retrieved_context_chars",
        "retry_count",
        "timeout_risk_categories",
    }
    for key, value in data.items():
        key_text = str(key)
        if key_text not in allowed_keys:
            continue
        coerced = _coerce_diagnostic_value(value)
        if coerced is not None:
            safe[key_text] = coerced
    return safe


def replay_formalizer_request(
    *,
    llm_client: LLMClient,
    request: FormalizerRequest,
    size_metadata: Mapping[str, Any] | None = None,
    provider_options: Mapping[str, object] | None = None,
) -> JsonDict:
    """Run one explicit formalizer provider call and return sanitized diagnostics."""

    diagnostics = formalizer_request_diagnostics(
        llm_client=llm_client,
        request=request,
        size_metadata=size_metadata,
        provider_options=provider_options,
    )
    try:
        result = llm_client.formalize(request, provider_options=provider_options)
    except (LLMProviderCallError, LLMResponseError) as exc:
        error_info = getattr(exc, "error_info", None)
        if error_info is not None:
            diagnostics["error_type"] = error_info.error_type
            diagnostics["provider_status_code"] = error_info.status_code
            diagnostics["provider_code"] = error_info.provider_code
            details = dict(error_info.details)
            diagnostics["elapsed_ms"] = details.get("llm_total_duration_ms")
            diagnostics["attempt_count"] = details.get("llm_attempt_count")
            diagnostics["retry_count"] = int(
                details.get("llm_provider_retry_count") or 0
            ) + int(details.get("llm_bad_response_retry_count") or 0)
            diagnostics["provider_retry_count"] = details.get(
                "llm_provider_retry_count"
            )
            diagnostics["bad_response_retry_count"] = details.get(
                "llm_bad_response_retry_count"
            )
        else:
            diagnostics["error_type"] = exc.__class__.__name__
        diagnostics["timeout_risk_categories"] = classify_formalizer_timeout_risk(
            diagnostics
        )
        return sanitize_formalizer_diagnostics(diagnostics)

    diagnostics["elapsed_ms"] = result.record.duration_ms
    diagnostics["attempt_count"] = result.record.attempt_count
    diagnostics["retry_count"] = result.record.retry_count
    diagnostics["provider_retry_count"] = sum(
        1
        for event in result.record.retry_events
        if event.get("error_type") not in {"provider_bad_response", "content_parse_error"}
    )
    diagnostics["bad_response_retry_count"] = sum(
        1
        for event in result.record.retry_events
        if event.get("error_type") in {"provider_bad_response", "content_parse_error"}
    )
    diagnostics["timeout_risk_categories"] = classify_formalizer_timeout_risk(
        diagnostics
    )
    return sanitize_formalizer_diagnostics(diagnostics)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Emit sanitized formalizer request diagnostics as JSON Lines."
    )
    parser.add_argument(
        "--dataset",
        default=DEFAULT_HARD_THEOREM_DATASET,
        help="Hard-theorem JSONL dataset path.",
    )
    parser.add_argument("--domain", action="append", default=[])
    parser.add_argument("--limit", type=int)
    parser.add_argument(
        "--live",
        action="store_true",
        help="Explicitly call the configured provider for each row.",
    )
    args = parser.parse_args(argv)

    settings = load_settings()
    llm_client = create_llm_client(settings) if args.live else LLMClient(MockLLMProvider())
    provider_options = _formalizer_provider_options(settings) if args.live else None
    rows = load_hard_theorem_benchmark_jsonl(args.dataset)
    domain_filter = {
        str(domain).strip()
        for domain in args.domain
        if str(domain).strip()
    }
    emitted = 0
    for row in rows:
        if domain_filter and row.domain not in domain_filter:
            continue
        request, size_metadata = build_formalizer_request_from_benchmark_row(row)
        diagnostics = (
            replay_formalizer_request(
                llm_client=llm_client,
                request=request,
                size_metadata=size_metadata,
                provider_options=provider_options,
            )
            if args.live
            else formalizer_request_diagnostics(
                llm_client=llm_client,
                request=request,
                size_metadata=size_metadata,
            )
        )
        diagnostics["case_id"] = row.id
        diagnostics["domain"] = row.domain
        diagnostics["difficulty"] = row.difficulty
        print(json.dumps(diagnostics, ensure_ascii=False, sort_keys=True))
        emitted += 1
        if args.limit is not None and emitted >= args.limit:
            break
    return 0


def _formalizer_provider_options(settings: AppSettings) -> JsonDict:
    if not settings.formalizer_reasoning_effort:
        return {}
    return {"reasoning_effort": settings.formalizer_reasoning_effort}


def _normalized_intent_payload(row: HardTheoremBenchmarkRow) -> JsonDict:
    ir = row.expected_ir
    return {
        "domain": row.domain,
        "variables": [
            {
                "name": variable.name,
                "type": variable.type,
                "role": variable.role,
            }
            for variable in ir.variables
        ],
        "assumptions": [assumption.statement for assumption in ir.assumptions],
        "claim": ir.conclusion.statement,
        "formal_choices": list(row.lean_shape_hints),
        "ambiguities": list(row.ambiguity_notes),
        "confidence": 0.7,
        "semantic_ir": ir.to_dict(),
    }


def _fake_retrieved_candidate(row: HardTheoremBenchmarkRow) -> JsonDict:
    ir = row.expected_ir
    return {
        "source": "hard_theorem_diagnostics",
        "name": (
            ir.mathlib_hints.theorem_names[0]
            if ir.mathlib_hints.theorem_names
            else ir.theorem_family
        ),
        "lean_type": f"theorem {ir.theorem_id} : {ir.conclusion.statement}",
        "import_module": ir.mathlib_hints.imports[0] if ir.mathlib_hints.imports else "Mathlib",
        "score": 0.0,
        "why_relevant": "offline diagnostics context slot",
        "raw_result": {"formalizer_diagnostics": True},
    }


def _int_value(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return 0


def _coerce_diagnostic_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return round(value, 3)
    if isinstance(value, str):
        return value if len(value) <= 160 else None
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [
            item
            for item in (_coerce_diagnostic_value(item) for item in list(value)[:16])
            if item is not None
        ]
    if isinstance(value, Mapping):
        result: JsonDict = {}
        for key, item in list(value.items())[:16]:
            coerced = _coerce_diagnostic_value(item)
            if coerced is not None:
                result[str(key)] = coerced
        return result
    return None


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
