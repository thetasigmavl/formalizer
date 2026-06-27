"""Shared provider error classification helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping


PROVIDER_QUOTA_EXCEEDED = "provider_quota_exceeded"
PROVIDER_RATE_LIMITED = "provider_rate_limited"
PROVIDER_AUTH_ERROR = "provider_auth_error"
PROVIDER_TIMEOUT = "provider_timeout"
PROVIDER_NETWORK_ERROR = "provider_network_error"
PROVIDER_BAD_RESPONSE = "provider_bad_response"
CONTENT_PARSE_ERROR = "content_parse_error"
PROVIDER_UNKNOWN_ERROR = "provider_unknown_error"
PROVIDER_RETRYABLE_STATUS_ERROR = "provider_retryable_status_error"
PROVIDER_CONFIG_ERROR = "provider_config_error"


@dataclass(frozen=True)
class ProviderErrorInfo:
    error_type: str
    message: str
    status_code: int | None = None
    provider_code: str | None = None
    retryable: bool = False
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "error_type": self.error_type,
            "provider_error_type": self.error_type,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.status_code is not None:
            data["provider_status_code"] = self.status_code
        if self.provider_code:
            data["provider_error_code"] = self.provider_code
        for key, value in self.details.items():
            if value is not None:
                data[str(key)] = value
        return data

    def with_details(self, details: Mapping[str, Any]) -> "ProviderErrorInfo":
        merged = dict(self.details)
        merged.update({str(key): value for key, value in details.items()})
        return ProviderErrorInfo(
            error_type=self.error_type,
            message=self.message,
            status_code=self.status_code,
            provider_code=self.provider_code,
            retryable=self.retryable,
            details=merged,
        )


class ProviderRequestError(RuntimeError):
    """Base error for provider failures with optional structured metadata."""

    def __init__(
        self,
        message: str,
        *,
        error_info: ProviderErrorInfo | None = None,
    ) -> None:
        super().__init__(message)
        self.error_info = error_info


def classify_provider_error(
    *,
    message: str,
    status_code: int | None = None,
    provider_code: str | None = None,
    exception: BaseException | None = None,
    default_type: str = PROVIDER_UNKNOWN_ERROR,
) -> ProviderErrorInfo:
    sanitized_message = sanitize_provider_message(message)
    normalized = " ".join(
        part
        for part in (
            sanitized_message,
            provider_code or "",
            exception.__class__.__name__ if exception is not None else "",
        )
        if part
    ).lower()

    if _is_config_error(status_code, normalized):
        error_type = PROVIDER_CONFIG_ERROR
    elif _is_auth_error(status_code, normalized):
        error_type = PROVIDER_AUTH_ERROR
    elif _is_timeout_error(exception, normalized):
        error_type = PROVIDER_TIMEOUT
    elif _is_network_error(exception, normalized):
        error_type = PROVIDER_NETWORK_ERROR
    elif _is_quota_error(status_code, normalized):
        error_type = PROVIDER_QUOTA_EXCEEDED
    elif _is_rate_limit_error(status_code, normalized):
        error_type = PROVIDER_RATE_LIMITED
    elif _is_retryable_status_error(status_code, normalized):
        error_type = PROVIDER_RETRYABLE_STATUS_ERROR
    else:
        error_type = default_type

    return ProviderErrorInfo(
        error_type=error_type,
        message=sanitized_message,
        status_code=status_code,
        provider_code=provider_code,
        retryable=error_type
        in {
            PROVIDER_QUOTA_EXCEEDED,
            PROVIDER_RATE_LIMITED,
            PROVIDER_TIMEOUT,
            PROVIDER_NETWORK_ERROR,
            PROVIDER_RETRYABLE_STATUS_ERROR,
        },
    )


def bad_response_error_info(message: str) -> ProviderErrorInfo:
    return ProviderErrorInfo(
        error_type=PROVIDER_BAD_RESPONSE,
        message=sanitize_provider_message(message),
        retryable=False,
    )


def provider_error_info_from_exception(exc: BaseException) -> ProviderErrorInfo | None:
    existing = getattr(exc, "error_info", None)
    if isinstance(existing, ProviderErrorInfo):
        return existing

    status_code = extract_status_code(exc)
    provider_code = extract_provider_code(exc)
    if status_code is None and provider_code is None and not _has_classifiable_name(exc):
        return None

    return classify_provider_error(
        message=extract_provider_message(exc),
        status_code=status_code,
        provider_code=provider_code,
        exception=exc,
    )


def extract_status_code(exc: BaseException) -> int | None:
    for value in (
        getattr(exc, "status_code", None),
        getattr(exc, "status", None),
        getattr(getattr(exc, "response", None), "status_code", None),
        getattr(getattr(exc, "response", None), "status", None),
    ):
        status_code = _coerce_int(value)
        if status_code is not None:
            return status_code
    return None


def extract_provider_code(exc: BaseException) -> str | None:
    for value in (
        getattr(exc, "code", None),
        getattr(exc, "error_code", None),
        _mapping_path(getattr(exc, "body", None), ("error", "code")),
        _mapping_path(getattr(exc, "body", None), ("code",)),
        _mapping_path(getattr(exc, "response", None), ("error", "code")),
    ):
        if isinstance(value, str) and value.strip():
            return sanitize_provider_message(value.strip())
    return None


def extract_provider_message(exc: BaseException) -> str:
    for value in (
        _mapping_path(getattr(exc, "body", None), ("error", "message")),
        _mapping_path(getattr(exc, "body", None), ("message",)),
        getattr(exc, "message", None),
        str(exc),
    ):
        if isinstance(value, str) and value.strip():
            return sanitize_provider_message(value.strip())
    return exc.__class__.__name__


def sanitize_provider_message(message: str) -> str:
    redacted = str(message)
    redacted = _AUTHORIZATION_RE.sub(r"\1[redacted]", redacted)
    redacted = _BEARER_RE.sub(r"\1[redacted]", redacted)
    redacted = _API_KEY_RE.sub(r"\1[redacted]", redacted)
    redacted = _OPENAI_KEY_RE.sub("[redacted]", redacted)
    return redacted


def sanitized_response_prefix(value: Any, *, limit: int = 1500) -> str:
    text = (
        value.decode("utf-8", errors="replace")
        if isinstance(value, (bytes, bytearray))
        else str(value)
    )
    return sanitize_provider_message(text.replace("\x00", "")[: max(0, limit)])


def _is_auth_error(status_code: int | None, normalized: str) -> bool:
    return status_code in {401, 403} or any(
        token in normalized
        for token in (
            "invalid_api_key",
            "invalid api_key",
            "invalid api key",
            "incorrect api key",
            "unauthorized",
            "forbidden",
            "authentication",
            "authorization",
            "auth error",
            "permission denied",
        )
    )


def _is_config_error(status_code: int | None, normalized: str) -> bool:
    return status_code == 404 or any(
        token in normalized
        for token in (
            "model_not_found",
            "model not found",
            "unknown model",
            "model does not exist",
            "deployment not found",
            "subscription_not_found",
            "subscription not found",
            "no active subscription",
        )
    )


def _is_timeout_error(exception: BaseException | None, normalized: str) -> bool:
    class_name = exception.__class__.__name__.lower() if exception is not None else ""
    return "timeout" in class_name or any(
        token in normalized
        for token in (
            "timeout",
            "timed out",
            "read timed out",
            "request timed out",
        )
    )


def _is_network_error(exception: BaseException | None, normalized: str) -> bool:
    class_name = exception.__class__.__name__.lower() if exception is not None else ""
    return any(
        token in class_name
        for token in (
            "connection",
            "connect",
            "network",
            "dns",
        )
    ) or any(
        token in normalized
        for token in (
            "name resolution",
            "getaddrinfo",
            "temporary failure in name resolution",
            "nodename nor servname",
            "dns",
            "connection refused",
            "connection reset",
            "network is unreachable",
            "failed to connect",
            "api connection",
        )
    )


def _is_quota_error(status_code: int | None, normalized: str) -> bool:
    return status_code == 429 and any(
        token in normalized
        for token in (
            "daily_limit_exceeded",
            "usage_limit_exceeded",
            "insufficient_quota",
            "insufficient quota",
            "quota",
            "budget",
            "usage limit",
            "daily limit",
        )
    )


def _is_rate_limit_error(status_code: int | None, normalized: str) -> bool:
    return status_code == 429 or any(
        token in normalized
        for token in (
            "rate_limit",
            "rate limit",
            "rate-limit",
            "too many requests",
        )
    )


def _is_retryable_status_error(status_code: int | None, normalized: str) -> bool:
    if status_code in {500, 502, 503, 504}:
        return True
    return any(
        token in normalized
        for token in (
            "bad gateway",
            "origin error",
            "upstream error",
            "service unavailable",
            "gateway timeout",
            "internal server error",
        )
    )


def _has_classifiable_name(exc: BaseException) -> bool:
    normalized = f"{exc.__class__.__name__} {exc}".lower()
    return any(
        token in normalized
        for token in (
            "timeout",
            "timed out",
            "connection",
            "connect",
            "network",
            "dns",
            "rate limit",
            "rate_limit",
            "quota",
            "invalid_api_key",
            "authentication",
            "subscription_not_found",
        )
    )


def _mapping_path(value: Any, path: tuple[str, ...]) -> Any:
    current = value
    for key in path:
        if isinstance(current, Mapping):
            current = current.get(key)
        else:
            return None
    return current


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


_AUTHORIZATION_RE = re.compile(
    r"(?i)(authorization\s*[:=]\s*(?:bearer\s+)?)[^\s,;\"']+"
)
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+")
_API_KEY_RE = re.compile(
    r"(?i)((?:api[_-]?key|openai_api_key|access[_-]?token|refresh[_-]?token|token)\s*[:=]\s*)[^\s,;\"']+"
)
_OPENAI_KEY_RE = re.compile(r"sk-[A-Za-z0-9][A-Za-z0-9._\-]{7,}")
