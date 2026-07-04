"""Provider-agnostic LLM client with strict JSON parsing."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from json import JSONDecodeError
from typing import Any, Generic, Mapping, Protocol, Sequence, TypeVar

from app.llm.errors import (
    CONTENT_PARSE_ERROR,
    PROVIDER_BAD_RESPONSE,
    PROVIDER_NETWORK_ERROR,
    PROVIDER_RATE_LIMITED,
    PROVIDER_RETRYABLE_STATUS_ERROR,
    PROVIDER_TIMEOUT,
    ProviderErrorInfo,
    classify_provider_error,
    provider_error_info_from_exception,
    sanitized_response_prefix,
)
from app.llm.prompts import PromptStore, render_prompt
from app.llm.schemas import (
    BacktranslatorRequest,
    BacktranslatorResponse,
    CanonicalizerRequest,
    CanonicalizerResponse,
    CriticRequest,
    CriticResponse,
    FormalizerRequest,
    FormalizerResponse,
    LLMCallRecord,
    NormalizerRequest,
    NormalizerResponse,
    ProbabilityNormalizerRequest,
    RepairRequest,
    RepairResponse,
    SchemaValidationError,
    to_jsonable,
)


ResponseT = TypeVar("ResponseT")
_PROVIDER_RETRY_ERROR_TYPES = frozenset(
    {
        PROVIDER_NETWORK_ERROR,
        PROVIDER_RATE_LIMITED,
        PROVIDER_RETRYABLE_STATUS_ERROR,
        PROVIDER_TIMEOUT,
    }
)
_BAD_RESPONSE_ERROR_TYPES = frozenset({PROVIDER_BAD_RESPONSE, CONTENT_PARSE_ERROR})
DEFAULT_PROMPT_RETRY_BUDGETS = {
    "formalizer": {"provider_retries": 0, "bad_response_retries": 1},
    "normalizer": {"provider_retries": 0, "bad_response_retries": 1},
    "normalizer_probability": {"provider_retries": 0, "bad_response_retries": 0},
}
DEFAULT_PROMPT_RESPONSE_FORMATS: dict[str, Mapping[str, object] | None] = {
    # Lean code inside JSON is easier to parse client-side than to force through
    # provider-side JSON object mode, which can stall until a syntactically valid
    # escaped JSON object is produced.
    "formalizer": None,
}
_DEFAULT_JSON_RESPONSE_FORMAT: Mapping[str, object] = {"type": "json_object"}


class LLMProvider(Protocol):
    provider_name: str
    model_name: str

    def complete(
        self,
        *,
        prompt_name: str,
        prompt: str,
        temperature: float,
        max_tokens: int,
        response_format: Mapping[str, object] | None = None,
        provider_options: Mapping[str, object] | None = None,
    ) -> str:
        """Return the provider's raw text response."""


class LLMResponseError(ValueError):
    """Base class for LLM response parsing and schema errors."""

    def __init__(
        self,
        message: str,
        *,
        error_info: ProviderErrorInfo | None = None,
    ) -> None:
        super().__init__(message)
        self.error_info = error_info


class MalformedLLMResponseError(LLMResponseError):
    """Raised when a provider response is not valid JSON."""


class LLMResponseSchemaError(LLMResponseError):
    """Raised when valid JSON does not match the expected schema."""


class LLMProviderCallError(RuntimeError):
    """Raised when the provider cannot complete the model request."""

    def __init__(
        self,
        message: str,
        *,
        error_info: ProviderErrorInfo | None = None,
    ) -> None:
        super().__init__(message)
        self.error_info = error_info


@dataclass(frozen=True)
class LLMCallResult(Generic[ResponseT]):
    data: ResponseT
    record: LLMCallRecord


@dataclass(frozen=True)
class _ParsedJSON:
    data: dict[str, Any]
    parse_mode: str
    metadata: dict[str, Any]


@dataclass(frozen=True)
class RetryBudget:
    provider_retries: int
    bad_response_retries: int


class LLMClient:
    """Run versioned prompt templates through an injected provider."""

    def __init__(
        self,
        provider: LLMProvider,
        *,
        prompt_store: PromptStore | None = None,
        default_temperature: float = 0.0,
        default_max_tokens: int = 2048,
        bad_response_retries: int = 1,
        provider_retries: int = 1,
        prompt_retry_budgets: Mapping[str, RetryBudget | Mapping[str, int]] | None = None,
        retry_backoff_seconds: float = 0.1,
    ) -> None:
        if bad_response_retries < 0:
            raise ValueError("bad_response_retries must be at least 0")
        if provider_retries < 0:
            raise ValueError("provider_retries must be at least 0")
        if retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds must be at least 0")
        self.provider = provider
        self.prompt_store = prompt_store or PromptStore()
        self.default_temperature = default_temperature
        self.default_max_tokens = default_max_tokens
        self.bad_response_retries = bad_response_retries
        self.provider_retries = provider_retries
        merged_prompt_budgets: dict[str, RetryBudget | Mapping[str, int]] = dict(
            DEFAULT_PROMPT_RETRY_BUDGETS
        )
        if prompt_retry_budgets is not None:
            merged_prompt_budgets.update(prompt_retry_budgets)
        self.prompt_retry_budgets = _normalize_prompt_retry_budgets(merged_prompt_budgets)
        self.retry_backoff_seconds = retry_backoff_seconds

    def canonicalize(
        self,
        request: CanonicalizerRequest,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMCallResult[CanonicalizerResponse]:
        return self._complete(
            "canonicalizer",
            request,
            CanonicalizerResponse,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    def normalize(
        self,
        request: NormalizerRequest,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMCallResult[NormalizerResponse]:
        return self._complete(
            "normalizer",
            request,
            NormalizerResponse,
            temperature=temperature,
            max_tokens=max_tokens,
            retry_budget=self._retry_budget_for_prompt("normalizer"),
        )

    def normalize_probability(
        self,
        request: ProbabilityNormalizerRequest,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMCallResult[NormalizerResponse]:
        return self._complete(
            "normalizer_probability",
            request,
            NormalizerResponse,
            temperature=temperature,
            max_tokens=max_tokens,
            retry_budget=self._retry_budget_for_prompt("normalizer_probability"),
        )

    def formalize(
        self,
        request: FormalizerRequest,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        provider_options: Mapping[str, object] | None = None,
    ) -> LLMCallResult[FormalizerResponse]:
        return self._complete(
            "formalizer",
            request,
            FormalizerResponse,
            temperature=temperature,
            max_tokens=max_tokens,
            provider_options=provider_options,
        )

    def request_diagnostics(
        self,
        prompt_name: str,
        request: Any,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        provider_options: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        """Return sanitized local diagnostics for a prompt request."""

        resolved_temperature = self.default_temperature if temperature is None else temperature
        resolved_max_tokens = self.default_max_tokens if max_tokens is None else max_tokens
        prompt_template = self.prompt_store.load(prompt_name)
        request_data = to_jsonable(request)
        prompt = render_prompt(prompt_template, request_data)
        response_format = self._response_format_for_prompt(prompt_name)
        resolved_provider_options = _safe_provider_options(provider_options)
        request_metadata = _provider_request_metadata(
            prompt_name=prompt_name,
            prompt_template_version=prompt_template.version,
            provider=self._provider_name,
            model=self._model_name,
            temperature=resolved_temperature,
            max_tokens=resolved_max_tokens,
            response_format=response_format,
            provider_options=resolved_provider_options,
            input_chars=len(json.dumps(request_data, ensure_ascii=False, sort_keys=True)),
            rendered_prompt_chars=len(prompt),
        )
        return {
            "provider": self._provider_name,
            "model": self._model_name,
            "base_url_configured": bool(
                self._provider_config.get("base_url_configured", False)
            ),
            "prompt_name": prompt_name,
            "prompt_version": prompt_template.version,
            "prompt_hash": prompt_template.prompt_hash,
            "max_tokens": resolved_max_tokens,
            "temperature": resolved_temperature,
            "input_chars": request_metadata["request_input_chars"],
            "rendered_prompt_chars": request_metadata[
                "request_rendered_prompt_chars"
            ],
            "response_format_enabled": request_metadata[
                "request_response_format_enabled"
            ],
            "response_format": request_metadata["request_response_format"],
            **request_metadata,
        }

    def backtranslate(
        self,
        request: BacktranslatorRequest,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMCallResult[BacktranslatorResponse]:
        return self._complete(
            "backtranslator",
            request,
            BacktranslatorResponse,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    def critique(
        self,
        request: CriticRequest,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMCallResult[CriticResponse]:
        return self._complete(
            "critic",
            request,
            CriticResponse,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    def repair(
        self,
        request: RepairRequest,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMCallResult[RepairResponse]:
        return self._complete(
            "repair",
            request,
            RepairResponse,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    def _complete(
        self,
        prompt_name: str,
        request: Any,
        response_schema: type[ResponseT],
        *,
        temperature: float | None,
        max_tokens: int | None,
        retry_budget: RetryBudget | None = None,
        provider_options: Mapping[str, object] | None = None,
    ) -> LLMCallResult[ResponseT]:
        resolved_temperature = self.default_temperature if temperature is None else temperature
        resolved_max_tokens = self.default_max_tokens if max_tokens is None else max_tokens
        resolved_retry_budget = (
            retry_budget
            or self._retry_budget_for_prompt(prompt_name)
            or RetryBudget(
                provider_retries=self.provider_retries,
                bad_response_retries=self.bad_response_retries,
            )
        )
        prompt_template = self.prompt_store.load(prompt_name)
        request_data = to_jsonable(request)
        prompt = render_prompt(prompt_template, request_data)
        input_chars = len(json.dumps(request_data, ensure_ascii=False, sort_keys=True))
        rendered_prompt_chars = len(prompt)
        retry_events: list[dict[str, Any]] = []
        total_started_at = time.monotonic()
        prompt_for_attempt = prompt
        max_attempts = (
            resolved_retry_budget.bad_response_retries
            + resolved_retry_budget.provider_retries
            + 1
        )
        initial_response_format = self._response_format_for_prompt(prompt_name)
        use_json_mode = initial_response_format is not None
        resolved_provider_options = _safe_provider_options(provider_options)

        for attempt_index in range(max_attempts):
            attempt_number = attempt_index + 1
            attempt_started_at = time.monotonic()
            response_format = initial_response_format if use_json_mode else None
            provider_metadata = _provider_request_metadata(
                prompt_name=prompt_name,
                prompt_template_version=prompt_template.version,
                provider=self._provider_name,
                model=self._model_name,
                temperature=resolved_temperature,
                max_tokens=resolved_max_tokens,
                response_format=response_format,
                provider_options=resolved_provider_options,
                input_chars=input_chars,
                rendered_prompt_chars=rendered_prompt_chars,
            )
            try:
                raw_response = self._provider_complete(
                    prompt_name=prompt_name,
                    prompt=prompt_for_attempt,
                    temperature=resolved_temperature,
                    max_tokens=resolved_max_tokens,
                    response_format=response_format,
                    provider_options=resolved_provider_options,
                )
                provider_metadata.update(_provider_response_metadata(self.provider))
            except Exception as exc:
                attempt_duration_ms = _elapsed_ms(attempt_started_at)
                error_info = (
                    provider_error_info_from_exception(exc)
                    or classify_provider_error(
                        message=str(exc),
                        exception=exc,
                    )
                )
                error_info = _with_error_metadata(error_info, provider_metadata)
                retry_after_seconds = self._retry_after_seconds(
                    retry_events,
                    error_info,
                )
                if self._should_retry_error(
                    error_info,
                    retry_events,
                    resolved_retry_budget,
                ):
                    retry_mode = _retry_mode_for_error(
                        error_info,
                        use_json_mode=use_json_mode,
                    )
                    retry_events.append(
                        _retry_event(
                            attempt_number=attempt_number,
                            error_info=error_info,
                            duration_ms=attempt_duration_ms,
                            retry_after_seconds=retry_after_seconds,
                            retry_mode=retry_mode,
                        )
                    )
                    self._sleep_before_retry(retry_after_seconds)
                    if error_info.error_type == PROVIDER_BAD_RESPONSE:
                        prompt_for_attempt = _retry_prompt(
                            prompt,
                            prompt_name=prompt_name,
                            reason=error_info.message,
                        )
                        use_json_mode = False
                    else:
                        prompt_for_attempt = prompt
                    continue
                augmented_info = _with_retry_metadata(
                    error_info,
                    retry_events=retry_events,
                    attempt_count=attempt_number,
                    duration_ms=_elapsed_ms(total_started_at),
                    provider_retries_configured=resolved_retry_budget.provider_retries,
                    bad_response_retries_configured=(
                        resolved_retry_budget.bad_response_retries
                    ),
                )
                raise LLMProviderCallError(
                    "Provider request failed for "
                    f"provider {self._provider_name!r}, model {self._model_name!r}, "
                    f"prompt {prompt_name!r}: "
                    f"{augmented_info.error_type}: {augmented_info.message}",
                    error_info=augmented_info,
                ) from exc

            try:
                parse_result = self._parse_json(raw_response, prompt_name, provider_metadata)
                parsed_response = parse_result.data
                response = response_schema.from_dict(parsed_response)  # type: ignore[attr-defined]
            except LLMResponseError as exc:
                attempt_duration_ms = _elapsed_ms(attempt_started_at)
                error_info = exc.error_info or ProviderErrorInfo(
                    error_type=PROVIDER_BAD_RESPONSE,
                    message="Provider response could not be parsed",
                    retryable=False,
                )
                retry_after_seconds = self._retry_after_seconds(
                    retry_events,
                    error_info,
                )
                if self._should_retry_error(
                    error_info,
                    retry_events,
                    resolved_retry_budget,
                ):
                    retry_mode = _retry_mode_for_error(
                        error_info,
                        use_json_mode=use_json_mode,
                    )
                    retry_events.append(
                        _retry_event(
                            attempt_number=attempt_number,
                            error_info=error_info,
                            duration_ms=attempt_duration_ms,
                            retry_after_seconds=retry_after_seconds,
                            retry_mode=retry_mode,
                        )
                    )
                    self._sleep_before_retry(retry_after_seconds)
                    prompt_for_attempt = _retry_prompt(
                        prompt,
                        prompt_name=prompt_name,
                        reason=error_info.message,
                    )
                    use_json_mode = False
                    continue
                _raise_response_error_with_retry_metadata(
                    exc,
                    retry_events=retry_events,
                    attempt_count=attempt_number,
                    duration_ms=_elapsed_ms(total_started_at),
                    provider_retries_configured=resolved_retry_budget.provider_retries,
                    bad_response_retries_configured=(
                        resolved_retry_budget.bad_response_retries
                    ),
                )
            except SchemaValidationError as exc:
                attempt_duration_ms = _elapsed_ms(attempt_started_at)
                error_info = ProviderErrorInfo(
                    error_type=PROVIDER_BAD_RESPONSE,
                    message="Provider response JSON did not match the expected schema",
                    retryable=False,
                    details=provider_metadata,
                )
                response_error = LLMResponseSchemaError(
                    f"Schema validation failed for prompt {prompt_name!r}: {exc}",
                    error_info=error_info,
                )
                retry_after_seconds = self._retry_after_seconds(
                    retry_events,
                    error_info,
                )
                if self._should_retry_error(
                    error_info,
                    retry_events,
                    resolved_retry_budget,
                ):
                    retry_mode = _retry_mode_for_error(
                        error_info,
                        use_json_mode=use_json_mode,
                    )
                    retry_events.append(
                        _retry_event(
                            attempt_number=attempt_number,
                            error_info=error_info,
                            duration_ms=attempt_duration_ms,
                            retry_after_seconds=retry_after_seconds,
                            retry_mode=retry_mode,
                        )
                    )
                    self._sleep_before_retry(retry_after_seconds)
                    prompt_for_attempt = _retry_prompt(
                        prompt,
                        prompt_name=prompt_name,
                        reason=error_info.message,
                    )
                    use_json_mode = False
                    continue
                _raise_response_error_with_retry_metadata(
                    response_error,
                    retry_events=retry_events,
                    attempt_count=attempt_number,
                    duration_ms=_elapsed_ms(total_started_at),
                    provider_retries_configured=resolved_retry_budget.provider_retries,
                    bad_response_retries_configured=(
                        resolved_retry_budget.bad_response_retries
                    ),
                )

            record = LLMCallRecord(
                provider=self._provider_name,
                model=self._model_name,
                prompt_name=prompt_name,
                prompt_version=prompt_template.version,
                prompt_hash=prompt_template.prompt_hash,
                temperature=resolved_temperature,
                max_tokens=resolved_max_tokens,
                raw_response=raw_response,
                parsed_response=parsed_response,
                provider_config=self._provider_config,
                attempt_count=attempt_number,
                retry_count=len(retry_events),
                retry_events=retry_events,
                duration_ms=_elapsed_ms(total_started_at),
                response_metadata=parse_result.metadata,
                parse_mode=parse_result.parse_mode,
            )
            return LLMCallResult(data=response, record=record)

        raise RuntimeError("LLM retry loop exhausted without returning or raising")

    def _provider_complete(
        self,
        *,
        prompt_name: str,
        prompt: str,
        temperature: float,
        max_tokens: int,
        response_format: Mapping[str, object] | None,
        provider_options: Mapping[str, object] | None,
    ) -> str:
        try:
            return self.provider.complete(
                prompt_name=prompt_name,
                prompt=prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
                provider_options=provider_options,
            )
        except TypeError as exc:
            if "response_format" not in str(exc) and "provider_options" not in str(exc):
                raise
            try:
                return self.provider.complete(
                    prompt_name=prompt_name,
                    prompt=prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                )
            except TypeError as second_exc:
                if "response_format" not in str(second_exc):
                    raise
                return self.provider.complete(
                    prompt_name=prompt_name,
                    prompt=prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )

    def _parse_json(
        self,
        raw_response: str,
        prompt_name: str,
        provider_metadata: Mapping[str, Any],
    ) -> "_ParsedJSON":
        text = _coerce_response_text(raw_response)
        metadata = dict(provider_metadata)
        metadata["raw_response_prefix"] = sanitized_response_prefix(text)

        parsed, parse_mode, parse_error = _parse_json_object_lenient(text)
        if parsed is None:
            metadata["json_parse_error"] = parse_error
            content_prefix = _openai_content_prefix(text)
            if content_prefix is not None:
                metadata["content_prefix"] = content_prefix
            error_type = (
                CONTENT_PARSE_ERROR
                if parse_mode == "content_parse_error"
                else PROVIDER_BAD_RESPONSE
            )
            message = (
                "OpenAI chat completion content was not valid JSON"
                if error_type == CONTENT_PARSE_ERROR
                else "Provider response was not valid JSON"
            )
            raise MalformedLLMResponseError(
                "Malformed JSON from "
                f"provider {self._provider_name!r}, model {self._model_name!r}, "
                f"prompt {prompt_name!r}: {parse_error}. "
                f"raw_response_prefix={metadata['raw_response_prefix']!r}",
                error_info=ProviderErrorInfo(
                    error_type=error_type,
                    message=message,
                    retryable=False,
                    details=metadata,
                ),
            )

        if not isinstance(parsed, dict):
            metadata["json_parse_error"] = "expected a top-level JSON object"
            raise MalformedLLMResponseError(
                "Malformed JSON from "
                f"provider {self._provider_name!r}, model {self._model_name!r}, "
                f"prompt {prompt_name!r}: expected a top-level JSON object",
                error_info=ProviderErrorInfo(
                    error_type=PROVIDER_BAD_RESPONSE,
                    message="Provider response JSON was not a top-level object",
                    retryable=False,
                    details=metadata,
                ),
            )
        metadata["parse_mode"] = parse_mode
        return _ParsedJSON(data=parsed, parse_mode=parse_mode, metadata=metadata)

    def _should_retry_error(
        self,
        error_info: ProviderErrorInfo,
        retry_events: Sequence[dict[str, Any]],
        retry_budget: RetryBudget,
    ) -> bool:
        if error_info.error_type in _BAD_RESPONSE_ERROR_TYPES:
            return (
                self._bad_response_retry_count(retry_events)
                < retry_budget.bad_response_retries
            )
        if error_info.error_type in _PROVIDER_RETRY_ERROR_TYPES:
            return self._provider_retry_count(retry_events) < retry_budget.provider_retries
        return False

    def _retry_after_seconds(
        self,
        retry_events: Sequence[dict[str, Any]],
        error_info: ProviderErrorInfo,
    ) -> float:
        retry_count = (
            self._bad_response_retry_count(retry_events)
            if error_info.error_type in _BAD_RESPONSE_ERROR_TYPES
            else self._provider_retry_count(retry_events)
        )
        return round(self.retry_backoff_seconds * (2**retry_count), 3)

    def _sleep_before_retry(self, retry_after_seconds: float) -> None:
        if retry_after_seconds > 0:
            time.sleep(retry_after_seconds)

    @staticmethod
    def _bad_response_retry_count(retry_events: Sequence[dict[str, Any]]) -> int:
        return sum(
            1
            for event in retry_events
            if event.get("error_type") in _BAD_RESPONSE_ERROR_TYPES
        )

    @staticmethod
    def _provider_retry_count(retry_events: Sequence[dict[str, Any]]) -> int:
        return sum(
            1
            for event in retry_events
            if event.get("error_type") not in _BAD_RESPONSE_ERROR_TYPES
        )

    @property
    def _provider_name(self) -> str:
        return str(getattr(self.provider, "provider_name", self.provider.__class__.__name__))

    @property
    def _model_name(self) -> str:
        return str(getattr(self.provider, "model_name", "unknown"))

    @property
    def _provider_config(self) -> dict[str, Any]:
        value = getattr(self.provider, "provider_config", None)
        if not isinstance(value, dict):
            return {}
        return {str(key): item for key, item in value.items()}

    def _retry_budget_for_prompt(self, prompt_name: str) -> RetryBudget | None:
        return self.prompt_retry_budgets.get(prompt_name)

    @staticmethod
    def _response_format_for_prompt(prompt_name: str) -> Mapping[str, object] | None:
        return DEFAULT_PROMPT_RESPONSE_FORMATS.get(
            prompt_name,
            _DEFAULT_JSON_RESPONSE_FORMAT,
        )


def _elapsed_ms(started_at: float) -> float:
    return round(max(0.0, time.monotonic() - started_at) * 1000.0, 3)


def _provider_request_metadata(
    *,
    prompt_name: str,
    prompt_template_version: str,
    provider: str,
    model: str,
    temperature: float,
    max_tokens: int,
    response_format: Mapping[str, object] | None,
    provider_options: Mapping[str, object] | None,
    input_chars: int,
    rendered_prompt_chars: int,
) -> dict[str, Any]:
    metadata = {
        "request_model": model,
        "request_provider": provider,
        "request_prompt_name": prompt_name,
        "request_prompt_version": prompt_template_version,
        "request_max_tokens": max_tokens,
        "request_temperature": temperature,
        "request_input_chars": input_chars,
        "request_rendered_prompt_chars": rendered_prompt_chars,
        "request_response_format_enabled": response_format is not None,
        "request_response_format": dict(response_format) if response_format is not None else None,
    }
    safe_options = _safe_provider_options(provider_options)
    if safe_options:
        metadata["request_provider_options"] = safe_options
    if "reasoning_effort" in safe_options:
        metadata["request_reasoning_effort"] = safe_options["reasoning_effort"]
    return metadata


def _safe_provider_options(
    provider_options: Mapping[str, object] | None,
) -> dict[str, object]:
    if not isinstance(provider_options, Mapping):
        return {}
    safe: dict[str, object] = {}
    reasoning_effort = provider_options.get("reasoning_effort")
    if isinstance(reasoning_effort, str) and reasoning_effort.strip():
        safe["reasoning_effort"] = reasoning_effort.strip()
    return safe


def _provider_response_metadata(provider: Any) -> dict[str, Any]:
    metadata = getattr(provider, "last_response_metadata", None)
    if not isinstance(metadata, Mapping):
        return {}
    return {str(key): value for key, value in metadata.items()}


def _with_error_metadata(
    error_info: ProviderErrorInfo,
    metadata: Mapping[str, Any],
) -> ProviderErrorInfo:
    details = dict(metadata)
    details.update(error_info.details)
    return ProviderErrorInfo(
        error_type=error_info.error_type,
        message=error_info.message,
        status_code=error_info.status_code,
        provider_code=error_info.provider_code,
        retryable=error_info.retryable,
        details=details,
    )


def _normalize_prompt_retry_budgets(
    budgets: Mapping[str, RetryBudget | Mapping[str, int]] | None,
) -> dict[str, RetryBudget]:
    normalized: dict[str, RetryBudget] = {}
    if budgets is None:
        return normalized
    for prompt_name, budget in budgets.items():
        if isinstance(budget, RetryBudget):
            retry_budget = budget
        elif isinstance(budget, Mapping):
            retry_budget = RetryBudget(
                provider_retries=int(budget.get("provider_retries", 0)),
                bad_response_retries=int(budget.get("bad_response_retries", 0)),
            )
        else:
            raise ValueError("prompt retry budget must be RetryBudget or mapping")
        if retry_budget.provider_retries < 0:
            raise ValueError("provider_retries must be at least 0")
        if retry_budget.bad_response_retries < 0:
            raise ValueError("bad_response_retries must be at least 0")
        normalized[str(prompt_name)] = retry_budget
    return normalized


def _coerce_response_text(raw_response: Any) -> str:
    if isinstance(raw_response, (bytes, bytearray)):
        return raw_response.decode("utf-8", errors="replace").lstrip("\ufeff")
    return str(raw_response).lstrip("\ufeff")


def _parse_json_object_lenient(text: str) -> tuple[Any | None, str, str | None]:
    stripped = text.strip()
    if not stripped:
        return None, "empty", "empty response"

    parsed, error = _loads_json(stripped)
    if parsed is not None:
        if isinstance(parsed, str):
            inner, inner_mode, inner_error = _parse_json_object_lenient(parsed)
            if inner is not None:
                return inner, f"json_string_{inner_mode}", None
            return None, "invalid", inner_error or error
        return _unwrap_openai_json_if_needed(parsed)

    fenced = _extract_fenced_json(stripped)
    if fenced is not None:
        parsed, fenced_error = _loads_json(fenced)
        if parsed is not None:
            value, mode, unwrap_error = _unwrap_openai_json_if_needed(parsed)
            return value, "fenced_json" if mode == "json_mode" else f"fenced_{mode}", unwrap_error
        error = fenced_error or error

    embedded = _extract_first_json_object(stripped)
    if embedded is not None:
        parsed, embedded_error = _loads_json(embedded)
        if parsed is not None:
            value, mode, unwrap_error = _unwrap_openai_json_if_needed(parsed)
            return value, "extracted_json" if mode == "json_mode" else f"extracted_{mode}", unwrap_error
        error = embedded_error or error

    return None, "invalid", error or "response did not contain a JSON object"


def _unwrap_openai_json_if_needed(value: Any) -> tuple[Any | None, str, str | None]:
    content = _extract_openai_content(value)
    if content is None:
        return value, "json_mode", None
    parsed, mode, error = _parse_json_object_lenient(content)
    if parsed is None:
        return None, "content_parse_error", error
    return parsed, "content_json" if mode == "json_mode" else f"content_{mode}", None


def _openai_content_prefix(text: str) -> str | None:
    parsed, _error = _loads_json(text.strip())
    if parsed is None:
        embedded = _extract_first_json_object(text)
        if embedded is not None:
            parsed, _error = _loads_json(embedded)
    if parsed is None:
        return None
    content = _extract_openai_content(parsed)
    return sanitized_response_prefix(content) if content is not None else None


def _extract_openai_content(value: Any) -> str | None:
    choices = value.get("choices") if isinstance(value, Mapping) else None
    if not isinstance(choices, list) or not choices:
        return None
    choice = choices[0]
    if not isinstance(choice, Mapping):
        return None
    message = choice.get("message")
    if isinstance(message, Mapping) and isinstance(message.get("content"), str):
        return str(message["content"])
    delta = choice.get("delta")
    if isinstance(delta, Mapping) and isinstance(delta.get("content"), str):
        return str(delta["content"])
    return None


def _loads_json(text: str) -> tuple[Any | None, str | None]:
    try:
        return json.loads(text), None
    except JSONDecodeError as exc:
        return None, f"{exc.msg} at line {exc.lineno} column {exc.colno}"


def _extract_fenced_json(text: str) -> str | None:
    fence = "```"
    start = text.find(fence)
    if start < 0:
        return None
    content_start = start + len(fence)
    first_newline = text.find("\n", content_start)
    if first_newline < 0:
        return None
    header = text[content_start:first_newline].strip().lower()
    if header and header not in {"json", "jsonc"}:
        return None
    end = text.find(fence, first_newline + 1)
    if end < 0:
        return None
    return text[first_newline + 1:end].strip()


def _extract_first_json_object(text: str) -> str | None:
    start = text.find("{")
    while start >= 0:
        end = _matching_json_object_end(text, start)
        if end is not None:
            return text[start:end]
        start = text.find("{", start + 1)
    return None


def _matching_json_object_end(text: str, start: int) -> int | None:
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def _retry_mode_for_error(
    error_info: ProviderErrorInfo,
    *,
    use_json_mode: bool,
) -> str:
    if not use_json_mode:
        mode = "no_json_mode"
    else:
        mode = (
            "no_json_mode"
            if error_info.error_type in {PROVIDER_BAD_RESPONSE, CONTENT_PARSE_ERROR}
            else "json_mode"
        )
    parse_mode = error_info.details.get("parse_mode")
    if parse_mode in {"extracted_json", "fenced_json"}:
        return str(parse_mode)
    return mode


def _retry_event(
    *,
    attempt_number: int,
    error_info: ProviderErrorInfo,
    duration_ms: float,
    retry_after_seconds: float,
    retry_mode: str,
) -> dict[str, Any]:
    event = {
        "attempt": attempt_number,
        "error_type": error_info.error_type,
        "reason": error_info.message,
        "duration_ms": duration_ms,
        "retry_after_seconds": retry_after_seconds,
        "retry_mode": retry_mode,
    }
    for key in (
        "http_status",
        "content_type",
        "json_parse_error",
        "raw_response_prefix",
        "content_prefix",
        "request_model",
        "request_provider",
        "request_prompt_name",
        "request_prompt_version",
        "request_max_tokens",
        "request_temperature",
        "request_input_chars",
        "request_rendered_prompt_chars",
        "request_response_format_enabled",
        "request_response_format",
        "request_provider_options",
        "request_reasoning_effort",
    ):
        if key in error_info.details:
            event[key] = error_info.details[key]
    return event


def _retry_prompt(original_prompt: str, *, prompt_name: str, reason: str) -> str:
    return (
        f"{original_prompt}\n\n"
        "The previous response for this AI4Math "
        f"{prompt_name} request was rejected because: {reason}. "
        "Retry once by returning exactly one valid JSON object for the same schema. "
        "Return only a JSON object, no markdown."
    )


def _with_retry_metadata(
    error_info: ProviderErrorInfo,
    *,
    retry_events: Sequence[dict[str, Any]],
    attempt_count: int,
    duration_ms: float,
    provider_retries_configured: int,
    bad_response_retries_configured: int,
) -> ProviderErrorInfo:
    details = dict(error_info.details)
    details.update(
        {
            "llm_attempt_count": attempt_count,
            "llm_bad_response_retry_count": sum(
                1
                for event in retry_events
                if event.get("error_type") in _BAD_RESPONSE_ERROR_TYPES
            ),
            "llm_bad_response_retries_configured": bad_response_retries_configured,
            "llm_provider_retry_count": sum(
                1
                for event in retry_events
                if event.get("error_type") not in _BAD_RESPONSE_ERROR_TYPES
            ),
            "llm_provider_retries_configured": provider_retries_configured,
            "llm_retry_events": [dict(event) for event in retry_events],
            "llm_total_duration_ms": duration_ms,
        }
    )
    return ProviderErrorInfo(
        error_type=error_info.error_type,
        message=error_info.message,
        status_code=error_info.status_code,
        provider_code=error_info.provider_code,
        retryable=error_info.retryable,
        details=details,
    )


def _raise_response_error_with_retry_metadata(
    exc: LLMResponseError,
    *,
    retry_events: Sequence[dict[str, Any]],
    attempt_count: int,
    duration_ms: float,
    provider_retries_configured: int,
    bad_response_retries_configured: int,
) -> None:
    error_info = exc.error_info or ProviderErrorInfo(
        error_type=PROVIDER_BAD_RESPONSE,
        message="Provider response could not be parsed",
        retryable=False,
    )
    augmented_info = _with_retry_metadata(
        error_info,
        retry_events=retry_events,
        attempt_count=attempt_count,
        duration_ms=duration_ms,
        provider_retries_configured=provider_retries_configured,
        bad_response_retries_configured=bad_response_retries_configured,
    )
    raise exc.__class__(str(exc), error_info=augmented_info) from exc.__cause__


__all__: Sequence[str] = (
    "LLMCallResult",
    "LLMClient",
    "LLMProvider",
    "LLMProviderCallError",
    "LLMResponseError",
    "LLMResponseSchemaError",
    "MalformedLLMResponseError",
    "RetryBudget",
)
