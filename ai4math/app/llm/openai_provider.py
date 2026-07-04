"""OpenAI-backed implementation of the LLM provider interface."""

from __future__ import annotations

import json
from json import JSONDecodeError
from typing import Any, Mapping

import httpx

from app.llm.errors import (
    ProviderErrorInfo,
    ProviderRequestError,
    bad_response_error_info,
    classify_provider_error,
    extract_provider_code,
    extract_provider_message,
    extract_status_code,
    sanitized_response_prefix,
)


OPENAI_JSON_INSTRUCTIONS = (
    "You are the AI4Math Lean formalization assistant. "
    "Return exactly one JSON object that matches the requested schema. "
    "Do not include Markdown fences, prose, comments, or extra text."
)
_DEFAULT_RESPONSE_FORMAT: Mapping[str, object] = {"type": "json_object"}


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
        http_client: Any | None = None,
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
        self._http_client = http_client
        self.last_response_metadata: dict[str, object] = {}
        self._uses_direct_httpx = self.base_url_configured and client is None
        self._client = (
            None
            if self._uses_direct_httpx
            else client or self._build_client(normalized_api_key)
        )

    def complete(
        self,
        *,
        prompt_name: str,
        prompt: str,
        temperature: float,
        max_tokens: int,
        response_format: Mapping[str, object] | None = _DEFAULT_RESPONSE_FORMAT,
        provider_options: Mapping[str, object] | None = None,
    ) -> str:
        payload = _chat_completion_payload(
            model=self.model_name,
            prompt=prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            provider_options=provider_options,
        )
        self.last_response_metadata = _request_payload_metadata(payload)

        if self._uses_direct_httpx:
            return self._complete_with_httpx(prompt_name=prompt_name, payload=payload)

        try:
            response = self._client.chat.completions.create(**payload)
        except Exception as exc:
            self._raise_provider_exception(prompt_name, exc, payload=payload)

        raw_text = _extract_response_text(response)
        self.last_response_metadata = _provider_response_details(
            payload=payload,
            raw_response=raw_text,
        )
        if not raw_text.strip():
            error_info = _bad_response_info(
                message="OpenAI response did not contain text output",
                payload=payload,
                raw_response=response,
            )
            raise OpenAIProviderError(
                "OpenAI response did not contain text output for "
                f"prompt {prompt_name!r}, model {self.model_name!r}",
                error_info=error_info,
            )
        return raw_text

    def _complete_with_httpx(
        self,
        *,
        prompt_name: str,
        payload: dict[str, object],
    ) -> str:
        try:
            response = self._post_chat_completion(payload)
        except Exception as exc:
            self._raise_provider_exception(prompt_name, exc, payload=payload)

        if not 200 <= response.status_code < 300:
            error_info = self._classify_http_status_error(response, payload=payload)
            raise self._provider_error(prompt_name, error_info)

        raw_text = _extract_httpx_response_text(response, payload=payload)
        self.last_response_metadata = _provider_response_details(
            payload=payload,
            http_status=response.status_code,
            content_type=response.headers.get("content-type"),
            raw_response=raw_text,
        )
        if not raw_text.strip():
            error_info = _bad_response_info(
                message="OpenAI response did not contain text output",
                payload=payload,
                http_status=response.status_code,
                content_type=response.headers.get("content-type"),
                raw_response=response.text,
            )
            raise OpenAIProviderError(
                "OpenAI response did not contain text output for "
                f"prompt {prompt_name!r}, model {self.model_name!r}",
                error_info=error_info,
            )
        return raw_text

    def _post_chat_completion(self, payload: dict[str, object]) -> httpx.Response:
        if self.base_url is None:
            raise OpenAIProviderError("OpenAI-compatible base_url is not configured")

        url = f"{self.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.organization:
            headers["OpenAI-Organization"] = self.organization
        if self.project:
            headers["OpenAI-Project"] = self.project

        if self._http_client is not None:
            return self._http_client.post(
                url,
                headers=headers,
                json=payload,
                timeout=self.timeout_seconds,
            )

        with httpx.Client(timeout=self.timeout_seconds) as http_client:
            return http_client.post(
                url,
                headers=headers,
                json=payload,
                timeout=self.timeout_seconds,
            )

    def _classify_http_status_error(
        self,
        response: httpx.Response,
        *,
        payload: Mapping[str, object],
    ) -> ProviderErrorInfo:
        provider_message, provider_code = _extract_http_error(response)
        provider_message = _redact_provider_error(
            provider_message,
            api_key=self._api_key,
            base_url=self.base_url,
        )
        if provider_code:
            provider_code = _redact_provider_error(
                provider_code,
                api_key=self._api_key,
                base_url=self.base_url,
            )
        return classify_provider_error(
            message=provider_message,
            status_code=response.status_code,
            provider_code=provider_code,
        ).with_details(
            _provider_response_details(
                payload=payload,
                http_status=response.status_code,
                content_type=response.headers.get("content-type"),
                raw_response=response.text,
            )
        )

    def _raise_provider_exception(
        self,
        prompt_name: str,
        exc: BaseException,
        *,
        payload: Mapping[str, object],
    ) -> None:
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
        ).with_details(_request_payload_metadata(payload))
        raise self._provider_error(prompt_name, error_info) from None

    def _provider_error(
        self,
        prompt_name: str,
        error_info: ProviderErrorInfo,
    ) -> OpenAIProviderError:
        return OpenAIProviderError(
            "OpenAI request failed for "
            f"prompt {prompt_name!r}, model {self.model_name!r}, "
            f"base_url_configured={self.base_url_configured}: "
            f"{error_info.error_type}: {error_info.message}",
            error_info=error_info,
        )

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


def _chat_completion_payload(
    *,
    model: str,
    prompt: str,
    temperature: float,
    max_tokens: int,
    response_format: Mapping[str, object] | None = _DEFAULT_RESPONSE_FORMAT,
    provider_options: Mapping[str, object] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": OPENAI_JSON_INSTRUCTIONS,
            },
            {
                "role": "user",
                "content": prompt,
            },
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if provider_options:
        payload.update(_safe_provider_options(provider_options))
    if response_format is not None:
        payload["response_format"] = dict(response_format)
    return payload


def _safe_provider_options(options: Mapping[str, object]) -> dict[str, object]:
    safe: dict[str, object] = {}
    reasoning_effort = options.get("reasoning_effort")
    if isinstance(reasoning_effort, str) and reasoning_effort.strip():
        safe["reasoning_effort"] = reasoning_effort.strip()
    return safe


def _extract_response_text(response: Any) -> str:
    choices = _get(response, "choices")
    if isinstance(choices, list) and choices:
        content = _extract_choice_message_content(choices[0])
        if isinstance(content, str):
            return content

    if isinstance(response, (bytes, bytearray)):
        response = response.decode("utf-8", errors="replace")

    if isinstance(response, str):
        extracted = _extract_text_response_content(response)
        if extracted is not None:
            return extracted
        return response

    message = "OpenAI response shape is missing choices[0].message.content"
    raise OpenAIProviderError(message, error_info=bad_response_error_info(message))


def _extract_httpx_response_text(
    response: httpx.Response,
    *,
    payload: Mapping[str, object],
) -> str:
    text = _strip_bom(response.text)
    extracted = _extract_text_response_content(text)
    if extracted is not None:
        return extracted
    error_info = _bad_response_info(
        message="OpenAI HTTP response body was not a JSON chat completion or SSE stream",
        payload=payload,
        http_status=response.status_code,
        content_type=response.headers.get("content-type"),
        raw_response=text,
    )
    raise OpenAIProviderError(error_info.message, error_info=error_info)


def _extract_text_response_content(text: str) -> str | None:
    stripped = _strip_bom(text).strip()
    if not stripped:
        return ""

    if _looks_like_sse(stripped):
        sse_content = _extract_sse_response_content(stripped)
        if sse_content is not None:
            return sse_content

    try:
        parsed = json.loads(stripped)
    except JSONDecodeError:
        return None
    return _extract_chat_completion_content(parsed)


def _extract_chat_completion_content(value: Any) -> str | None:
    choices = _get(value, "choices")
    if not isinstance(choices, list) or not choices:
        return None

    content = _extract_choice_message_content(choices[0])
    return content if isinstance(content, str) else None


def _extract_choice_message_content(choice: Any) -> Any:
    message = _get(choice, "message")
    content = _get(message, "content")
    if content is not None:
        return content
    delta = _get(choice, "delta")
    return _get(delta, "content")


def _looks_like_sse(text: str) -> bool:
    return any(
        line.lstrip().lower().startswith("data:")
        for line in text.splitlines()
    )


def _extract_sse_response_content(text: str) -> str | None:
    last_message_content: str | None = None
    delta_parts: list[str] = []

    for payload in _iter_sse_data_payloads(text):
        if payload.strip() == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except JSONDecodeError:
            continue

        delta_content = _extract_sse_delta_content(event)
        if delta_content:
            delta_parts.append(delta_content)
            continue

        message_content = _extract_chat_completion_content(event)
        if message_content is not None:
            last_message_content = message_content
            continue

    if last_message_content is not None:
        return last_message_content
    if delta_parts:
        return "".join(delta_parts)
    return None


def _iter_sse_data_payloads(text: str) -> list[str]:
    payloads: list[str] = []
    current: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                payloads.append("\n".join(current))
                current = []
            continue
        if line.startswith(":"):
            continue
        if line.lower().startswith("data:"):
            current.append(line[5:].strip())

    if current:
        payloads.append("\n".join(current))
    return payloads


def _extract_sse_delta_content(event: Any) -> str | None:
    choices = _get(event, "choices")
    if not isinstance(choices, list) or not choices:
        return None
    delta = _get(choices[0], "delta")
    content = _get(delta, "content")
    return content if isinstance(content, str) else None


def _extract_http_error(response: httpx.Response) -> tuple[str, str | None]:
    text = response.text.strip()
    if not text:
        return f"HTTP {response.status_code} from OpenAI provider", None

    try:
        parsed = json.loads(text)
    except JSONDecodeError:
        return text, None

    message = _mapping_path(parsed, ("error", "message"))
    if not isinstance(message, str) or not message.strip():
        message = _mapping_path(parsed, ("message",))
    code = _mapping_path(parsed, ("error", "code"))
    if not isinstance(code, str) or not code.strip():
        code = _mapping_path(parsed, ("code",))

    if not isinstance(message, str) or not message.strip():
        message = text
    if not isinstance(code, str) or not code.strip():
        code = None
    return message.strip(), code.strip() if isinstance(code, str) else None


def _bad_response_info(
    *,
    message: str,
    payload: Mapping[str, object],
    http_status: int | None = None,
    content_type: str | None = None,
    raw_response: Any | None = None,
    json_parse_error: str | None = None,
) -> ProviderErrorInfo:
    return ProviderErrorInfo(
        error_type="provider_bad_response",
        message=message,
        status_code=http_status,
        retryable=False,
        details=_provider_response_details(
            payload=payload,
            http_status=http_status,
            content_type=content_type,
            raw_response=raw_response,
            json_parse_error=json_parse_error,
        ),
    )


def _provider_response_details(
    *,
    payload: Mapping[str, object],
    http_status: int | None = None,
    content_type: str | None = None,
    raw_response: Any | None = None,
    json_parse_error: str | None = None,
) -> dict[str, object]:
    details = _request_payload_metadata(payload)
    if http_status is not None:
        details["http_status"] = http_status
    if content_type:
        details["content_type"] = str(content_type)
    if raw_response is not None:
        details["raw_response_prefix"] = sanitized_response_prefix(raw_response)
    if json_parse_error:
        details["json_parse_error"] = json_parse_error
    return details


def _request_payload_metadata(payload: Mapping[str, object]) -> dict[str, object]:
    response_format = payload.get("response_format")
    metadata = {
        "request_model": payload.get("model"),
        "request_max_tokens": payload.get("max_tokens"),
        "request_temperature": payload.get("temperature"),
        "request_response_format_enabled": response_format is not None,
        "request_response_format": response_format if response_format is not None else None,
    }
    if payload.get("reasoning_effort") is not None:
        metadata["request_reasoning_effort"] = payload.get("reasoning_effort")
    return metadata


def _strip_bom(text: str) -> str:
    return text.lstrip("\ufeff")


def _get(value: Any, name: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def _mapping_path(value: Any, path: tuple[str, ...]) -> Any:
    current = value
    for key in path:
        if isinstance(current, Mapping):
            current = current.get(key)
        else:
            return None
    return current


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
