"""OpenAI-backed implementation of the LLM provider interface."""

from __future__ import annotations

from typing import Any, Mapping

from app.llm.errors import (
    ProviderErrorInfo,
    ProviderRequestError,
    bad_response_error_info,
    classify_provider_error,
    extract_provider_code,
    extract_provider_message,
    extract_status_code,
)


OPENAI_JSON_INSTRUCTIONS = (
    "You are the AI4Math Lean formalization assistant. "
    "Return exactly one JSON object that matches the requested schema. "
    "Do not include Markdown fences, prose, comments, or extra text."
)


class OpenAIProviderError(ProviderRequestError):
    """Raised when the OpenAI provider cannot complete a request."""

    def __init__(
        self,
        message: str,
        *,
        error_info: ProviderErrorInfo | None = None,
    ) -> None:
        super().__init__(message, error_info=error_info)


class OpenAIProvider:
    provider_name = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gpt-5.5",
        base_url: str | None = None,
        organization: str | None = None,
        project: str | None = None,
        timeout_seconds: float = 60.0,
        client: Any | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise OpenAIProviderError("OPENAI_API_KEY is required for OpenAIProvider")
        if not model_name or not model_name.strip():
            raise OpenAIProviderError("AI4MATH_OPENAI_MODEL must be a non-empty string")
        if timeout_seconds <= 0:
            raise OpenAIProviderError("AI4MATH_LLM_TIMEOUT_SECONDS must be positive")

        normalized_api_key = api_key.strip()
        self.model_name = model_name.strip()
        self.base_url = _optional_str(base_url)
        self.organization = _optional_str(organization)
        self.project = _optional_str(project)
        self.timeout_seconds = float(timeout_seconds)
        self._api_key = normalized_api_key
        self._client = client or self._build_client(normalized_api_key)

    def complete(
        self,
        *,
        prompt_name: str,
        prompt: str,
        temperature: float,
        max_tokens: int,
    ) -> str:
        try:
            response = self._client.chat.completions.create(
                model=self.model_name,
                messages=[
                    {
                        "role": "system",
                        "content": OPENAI_JSON_INSTRUCTIONS,
                    },
                    {
                        "role": "user",
                        "content": prompt,
                    },
                ],
                temperature=temperature,
                max_tokens=max_tokens,
                response_format={"type": "json_object"},
            )
        except Exception as exc:
            provider_message = _redact_provider_error(
                extract_provider_message(exc),
                api_key=self._api_key,
                base_url=self.base_url,
            )
            provider_code = extract_provider_code(exc)
            if provider_code:
                provider_code = _redact_provider_error(
                    provider_code,
                    api_key=self._api_key,
                    base_url=self.base_url,
                )
            error_info = classify_provider_error(
                message=provider_message,
                status_code=extract_status_code(exc),
                provider_code=provider_code,
                exception=exc,
            )
            raise OpenAIProviderError(
                "OpenAI request failed for "
                f"prompt {prompt_name!r}, model {self.model_name!r}, "
                f"base_url_configured={self.base_url_configured}: "
                f"{error_info.error_type}: {error_info.message}",
                error_info=error_info,
            ) from None

        raw_text = _extract_response_text(response)
        if not raw_text.strip():
            error_info = bad_response_error_info(
                "OpenAI response did not contain text output"
            )
            raise OpenAIProviderError(
                "OpenAI response did not contain text output for "
                f"prompt {prompt_name!r}, model {self.model_name!r}",
                error_info=error_info,
            )
        return raw_text

    def _build_client(self, api_key: str) -> Any:
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise OpenAIProviderError(
                "The openai SDK is not installed. Install requirements.txt before "
                "using AI4MATH_LLM_PROVIDER=openai."
            ) from exc

        return OpenAI(
            api_key=api_key,
            base_url=self.base_url,
            organization=self.organization,
            project=self.project,
            timeout=self.timeout_seconds,
        )

    @property
    def base_url_configured(self) -> bool:
        return self.base_url is not None

    @property
    def provider_config(self) -> dict[str, object]:
        return {
            "provider": self.provider_name,
            "model": self.model_name,
            "base_url_configured": self.base_url_configured,
        }


def _extract_response_text(response: Any) -> str:
    choices = _get(response, "choices")
    if isinstance(choices, list) and choices:
        message = _get(choices[0], "message")
        content = _get(message, "content")
        if isinstance(content, str):
            return content

    if isinstance(response, str):
        return response

    message = "OpenAI response shape is missing choices[0].message.content"
    raise OpenAIProviderError(message, error_info=bad_response_error_info(message))


def _get(value: Any, name: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def _optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


def _redact_provider_error(
    message: str,
    *,
    api_key: str,
    base_url: str | None,
) -> str:
    redacted = _redact_value(message, api_key, "[redacted]")
    if base_url:
        redacted = _redact_value(redacted, base_url, "[redacted_base_url]")
    return redacted


def _redact_value(message: str, value: str, replacement: str) -> str:
    if not value:
        return message
    return message.replace(value, replacement)
