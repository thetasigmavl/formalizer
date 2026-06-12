"""Provider-agnostic LLM client with strict JSON parsing."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from json import JSONDecodeError
from typing import Any, Generic, Protocol, Sequence, TypeVar

from app.llm.errors import (
    PROVIDER_BAD_RESPONSE,
    PROVIDER_NETWORK_ERROR,
    PROVIDER_RATE_LIMITED,
    PROVIDER_RETRYABLE_STATUS_ERROR,
    PROVIDER_TIMEOUT,
    ProviderErrorInfo,
    classify_provider_error,
    provider_error_info_from_exception,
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
        )

    def formalize(
        self,
        request: FormalizerRequest,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMCallResult[FormalizerResponse]:
        return self._complete(
            "formalizer",
            request,
            FormalizerResponse,
            temperature=temperature,
            max_tokens=max_tokens,
        )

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
    ) -> LLMCallResult[ResponseT]:
        resolved_temperature = self.default_temperature if temperature is None else temperature
        resolved_max_tokens = self.default_max_tokens if max_tokens is None else max_tokens
        prompt_template = self.prompt_store.load(prompt_name)
        request_data = to_jsonable(request)
        prompt = render_prompt(prompt_template, request_data)
        retry_events: list[dict[str, Any]] = []
        total_started_at = time.monotonic()
        prompt_for_attempt = prompt
        max_attempts = self.bad_response_retries + self.provider_retries + 1

        for attempt_index in range(max_attempts):
            attempt_number = attempt_index + 1
            attempt_started_at = time.monotonic()
            try:
                raw_response = self.provider.complete(
                    prompt_name=prompt_name,
                    prompt=prompt_for_attempt,
                    temperature=resolved_temperature,
                    max_tokens=resolved_max_tokens,
                )
            except Exception as exc:
                attempt_duration_ms = _elapsed_ms(attempt_started_at)
                error_info = (
                    provider_error_info_from_exception(exc)
                    or classify_provider_error(
                        message=str(exc),
                        exception=exc,
                    )
                )
                retry_after_seconds = self._retry_after_seconds(
                    retry_events,
                    error_info,
                )
                if self._should_retry_error(error_info, retry_events):
                    retry_events.append(
                        _retry_event(
                            attempt_number=attempt_number,
                            error_info=error_info,
                            duration_ms=attempt_duration_ms,
                            retry_after_seconds=retry_after_seconds,
                        )
                    )
                    self._sleep_before_retry(retry_after_seconds)
                    if error_info.error_type == PROVIDER_BAD_RESPONSE:
                        prompt_for_attempt = _retry_prompt(
                            prompt,
                            prompt_name=prompt_name,
                            reason=error_info.message,
                        )
                    else:
                        prompt_for_attempt = prompt
                    continue
                augmented_info = _with_retry_metadata(
                    error_info,
                    retry_events=retry_events,
                    attempt_count=attempt_number,
                    duration_ms=_elapsed_ms(total_started_at),
                    retries_configured=self.bad_response_retries,
                    provider_retries_configured=self.provider_retries,
                )
                raise LLMProviderCallError(
                    "Provider request failed for "
                    f"provider {self._provider_name!r}, model {self._model_name!r}, "
                    f"prompt {prompt_name!r}: "
                    f"{augmented_info.error_type}: {augmented_info.message}",
                    error_info=augmented_info,
                ) from exc

            try:
                parsed_response = self._parse_json(raw_response, prompt_name)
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
                if self._should_retry_error(error_info, retry_events):
                    retry_events.append(
                        _retry_event(
                            attempt_number=attempt_number,
                            error_info=error_info,
                            duration_ms=attempt_duration_ms,
                            retry_after_seconds=retry_after_seconds,
                        )
                    )
                    self._sleep_before_retry(retry_after_seconds)
                    prompt_for_attempt = _retry_prompt(
                        prompt,
                        prompt_name=prompt_name,
                        reason=error_info.message,
                    )
                    continue
                _raise_response_error_with_retry_metadata(
                    exc,
                    retry_events=retry_events,
                    attempt_count=attempt_number,
                    duration_ms=_elapsed_ms(total_started_at),
                    retries_configured=self.bad_response_retries,
                    provider_retries_configured=self.provider_retries,
                )
            except SchemaValidationError as exc:
                attempt_duration_ms = _elapsed_ms(attempt_started_at)
                error_info = ProviderErrorInfo(
                    error_type=PROVIDER_BAD_RESPONSE,
                    message="Provider response JSON did not match the expected schema",
                    retryable=False,
                )
                response_error = LLMResponseSchemaError(
                    f"Schema validation failed for prompt {prompt_name!r}: {exc}",
                    error_info=error_info,
                )
                retry_after_seconds = self._retry_after_seconds(
                    retry_events,
                    error_info,
                )
                if self._should_retry_error(error_info, retry_events):
                    retry_events.append(
                        _retry_event(
                            attempt_number=attempt_number,
                            error_info=error_info,
                            duration_ms=attempt_duration_ms,
                            retry_after_seconds=retry_after_seconds,
                        )
                    )
                    self._sleep_before_retry(retry_after_seconds)
                    prompt_for_attempt = _retry_prompt(
                        prompt,
                        prompt_name=prompt_name,
                        reason=error_info.message,
                    )
                    continue
                _raise_response_error_with_retry_metadata(
                    response_error,
                    retry_events=retry_events,
                    attempt_count=attempt_number,
                    duration_ms=_elapsed_ms(total_started_at),
                    retries_configured=self.bad_response_retries,
                    provider_retries_configured=self.provider_retries,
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
            )
            return LLMCallResult(data=response, record=record)

        raise RuntimeError("LLM retry loop exhausted without returning or raising")

    def _parse_json(self, raw_response: str, prompt_name: str) -> dict[str, Any]:
        try:
            parsed = json.loads(raw_response)
        except JSONDecodeError as exc:
            raise MalformedLLMResponseError(
                "Malformed JSON from "
                f"provider {self._provider_name!r}, model {self._model_name!r}, "
                f"prompt {prompt_name!r}: {exc.msg} at line {exc.lineno} column {exc.colno}.",
                error_info=ProviderErrorInfo(
                    error_type=PROVIDER_BAD_RESPONSE,
                    message="Provider response was not valid JSON",
                    retryable=False,
                ),
            ) from exc

        if not isinstance(parsed, dict):
            raise MalformedLLMResponseError(
                "Malformed JSON from "
                f"provider {self._provider_name!r}, model {self._model_name!r}, "
                f"prompt {prompt_name!r}: expected a top-level JSON object",
                error_info=ProviderErrorInfo(
                    error_type=PROVIDER_BAD_RESPONSE,
                    message="Provider response JSON was not a top-level object",
                    retryable=False,
                ),
            )
        return parsed

    def _should_retry_error(
        self,
        error_info: ProviderErrorInfo,
        retry_events: Sequence[dict[str, Any]],
    ) -> bool:
        if error_info.error_type == PROVIDER_BAD_RESPONSE:
            return self._bad_response_retry_count(retry_events) < self.bad_response_retries
        if error_info.error_type in _PROVIDER_RETRY_ERROR_TYPES:
            return self._provider_retry_count(retry_events) < self.provider_retries
        return False

    def _retry_after_seconds(
        self,
        retry_events: Sequence[dict[str, Any]],
        error_info: ProviderErrorInfo,
    ) -> float:
        retry_count = (
            self._bad_response_retry_count(retry_events)
            if error_info.error_type == PROVIDER_BAD_RESPONSE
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
            if event.get("error_type") == PROVIDER_BAD_RESPONSE
        )

    @staticmethod
    def _provider_retry_count(retry_events: Sequence[dict[str, Any]]) -> int:
        return sum(
            1
            for event in retry_events
            if event.get("error_type") != PROVIDER_BAD_RESPONSE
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


def _elapsed_ms(started_at: float) -> float:
    return round(max(0.0, time.monotonic() - started_at) * 1000.0, 3)


def _retry_event(
    *,
    attempt_number: int,
    error_info: ProviderErrorInfo,
    duration_ms: float,
    retry_after_seconds: float,
) -> dict[str, Any]:
    return {
        "attempt": attempt_number,
        "error_type": error_info.error_type,
        "reason": error_info.message,
        "duration_ms": duration_ms,
        "retry_after_seconds": retry_after_seconds,
    }


def _retry_prompt(original_prompt: str, *, prompt_name: str, reason: str) -> str:
    return (
        f"{original_prompt}\n\n"
        "The previous response for this AI4Math "
        f"{prompt_name} request was rejected because: {reason}. "
        "Retry once by returning exactly one valid JSON object for the same schema. "
        "Do not include Markdown fences, prose, comments, or extra text."
    )


def _with_retry_metadata(
    error_info: ProviderErrorInfo,
    *,
    retry_events: Sequence[dict[str, Any]],
    attempt_count: int,
    duration_ms: float,
    retries_configured: int,
    provider_retries_configured: int,
) -> ProviderErrorInfo:
    details = dict(error_info.details)
    details.update(
        {
            "llm_attempt_count": attempt_count,
            "llm_bad_response_retry_count": sum(
                1
                for event in retry_events
                if event.get("error_type") == PROVIDER_BAD_RESPONSE
            ),
            "llm_bad_response_retries_configured": retries_configured,
            "llm_provider_retry_count": sum(
                1
                for event in retry_events
                if event.get("error_type") != PROVIDER_BAD_RESPONSE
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
    retries_configured: int,
    provider_retries_configured: int,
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
        retries_configured=retries_configured,
        provider_retries_configured=provider_retries_configured,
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
)
