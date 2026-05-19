"""Provider-agnostic LLM client with strict JSON parsing."""

from __future__ import annotations

import json
from dataclasses import dataclass
from json import JSONDecodeError
from typing import Any, Generic, Protocol, Sequence, TypeVar

from app.llm.errors import (
    PROVIDER_BAD_RESPONSE,
    ProviderErrorInfo,
    classify_provider_error,
    provider_error_info_from_exception,
    sanitize_provider_message,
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
    ) -> None:
        self.provider = provider
        self.prompt_store = prompt_store or PromptStore()
        self.default_temperature = default_temperature
        self.default_max_tokens = default_max_tokens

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
        try:
            raw_response = self.provider.complete(
                prompt_name=prompt_name,
                prompt=prompt,
                temperature=resolved_temperature,
                max_tokens=resolved_max_tokens,
            )
        except Exception as exc:
            error_info = provider_error_info_from_exception(exc) or classify_provider_error(
                message=str(exc),
                exception=exc,
            )
            raise LLMProviderCallError(
                "Provider request failed for "
                f"provider {self._provider_name!r}, model {self._model_name!r}, "
                f"prompt {prompt_name!r}: {error_info.error_type}: {error_info.message}",
                error_info=error_info,
            ) from exc
        parsed_response = self._parse_json(raw_response, prompt_name)

        try:
            response = response_schema.from_dict(parsed_response)  # type: ignore[attr-defined]
        except SchemaValidationError as exc:
            raise LLMResponseSchemaError(
                f"Schema validation failed for prompt {prompt_name!r}: {exc}",
                error_info=ProviderErrorInfo(
                    error_type=PROVIDER_BAD_RESPONSE,
                    message="Provider response JSON did not match the expected schema",
                    retryable=False,
                ),
            ) from exc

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
        )
        return LLMCallResult(data=response, record=record)

    def _parse_json(self, raw_response: str, prompt_name: str) -> dict[str, Any]:
        try:
            parsed = json.loads(raw_response)
        except JSONDecodeError as exc:
            snippet = sanitize_provider_message(raw_response[:160].replace("\n", "\\n"))
            raise MalformedLLMResponseError(
                "Malformed JSON from "
                f"provider {self._provider_name!r}, model {self._model_name!r}, "
                f"prompt {prompt_name!r}: {exc.msg} at line {exc.lineno} column {exc.colno}. "
                f"Raw response begins with: {snippet!r}",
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


__all__: Sequence[str] = (
    "LLMCallResult",
    "LLMClient",
    "LLMProvider",
    "LLMProviderCallError",
    "LLMResponseError",
    "LLMResponseSchemaError",
    "MalformedLLMResponseError",
)
