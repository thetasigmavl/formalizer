"""Structured logging, request correlation, and redaction helpers."""

from __future__ import annotations

import contextvars
from datetime import date, datetime, timezone
import hashlib
import json
import logging
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit


LOGGER_NAME = "ai4math"
REDACTED = "[REDACTED]"
MAX_REQUEST_ID_LENGTH = 64
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
PREVIEW_MAX_CHARS = 120

_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "ai4math_request_id",
    default=None,
)

_structured_logs_enabled = True
_include_input_preview = False

_SECRET_KEYWORDS = (
    "api_key",
    "apikey",
    "authorization",
    "bearer",
    "cookie",
    "credential",
    "openai_api_key",
    "password",
    "redis_url",
    "secret",
    "set-cookie",
    "token",
    "x-ai4math-api-key",
)
_SECRET_EXACT_KEYS = {
    "key",
    "api-key",
    "x-api-key",
}
_NON_SECRET_TELEMETRY_KEYS = {
    "llm_max_tokens",
    "max_tokens",
    "request_max_tokens",
}

_SECRET_VALUE_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(
        r"(?i)\b(authorization|x-ai4math-api-key|api[_-]?key|token|password|"
        r"secret|cookie)\s*([:=])\s*([^,;\n]+)"
    ),
)


@dataclass(frozen=True)
class ObservabilityConfig:
    log_level: str = "INFO"
    structured_logs: bool = True
    include_input_preview: bool = False


class JsonLogFormatter(logging.Formatter):
    """Emit structured log payloads as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload = getattr(record, "structured_payload", None)
        if isinstance(payload, Mapping):
            return json.dumps(
                _json_safe(dict(payload)),
                ensure_ascii=False,
                sort_keys=True,
            )
        return super().format(record)


def configure_observability(config: ObservabilityConfig) -> None:
    """Configure the application logger for container/stdout-friendly logs."""

    global _structured_logs_enabled, _include_input_preview
    _structured_logs_enabled = bool(config.structured_logs)
    _include_input_preview = bool(config.include_input_preview)

    logger = logging.getLogger(LOGGER_NAME)
    logger.disabled = False
    logger.setLevel(_normalize_log_level(config.log_level))
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        logger.addHandler(handler)
    for handler in logger.handlers:
        handler.setFormatter(
            JsonLogFormatter()
            if _structured_logs_enabled
            else logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        )


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def set_request_id(request_id: str | None) -> contextvars.Token[str | None]:
    return _request_id.set(request_id)


def reset_request_id(token: contextvars.Token[str | None]) -> None:
    _request_id.reset(token)


def current_request_id() -> str | None:
    return _request_id.get()


def is_safe_request_id(value: str | None) -> bool:
    return bool(value and REQUEST_ID_PATTERN.fullmatch(value))


def digest_identity(identity: str) -> str:
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def input_preview(value: str | None) -> str | None:
    if not _include_input_preview or value is None:
        return None
    redacted = redact(value)
    if not isinstance(redacted, str):
        return None
    if len(redacted) <= PREVIEW_MAX_CHARS:
        return redacted
    return redacted[:PREVIEW_MAX_CHARS]


def log_event(
    event: str,
    *,
    component: str,
    level: str = "INFO",
    request_id: str | None = None,
    task_id: str | None = None,
    candidate_id: str | None = None,
    stage: str | None = None,
    status: str | None = None,
    duration_ms: float | int | None = None,
    error_type: str | None = None,
    retryable: bool | None = None,
    details: Mapping[str, Any] | None = None,
    **fields: Any,
) -> None:
    logger = get_logger()
    if not logger.handlers:
        configure_observability(ObservabilityConfig())
    log_level = _normalize_log_level(level)
    if not logger.isEnabledFor(log_level):
        return

    payload: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": logging.getLevelName(log_level),
        "event": event,
        "component": component,
    }
    resolved_request_id = request_id or current_request_id()
    optional_fields: dict[str, Any] = {
        "request_id": resolved_request_id,
        "task_id": task_id,
        "candidate_id": candidate_id,
        "stage": stage,
        "status": status,
        "duration_ms": duration_ms,
        "error_type": error_type,
        "retryable": retryable,
    }
    for key, value in optional_fields.items():
        if value is not None:
            payload[key] = redact(value)
    if details is not None:
        payload["details"] = redact(dict(details))
    for key, value in fields.items():
        if value is not None:
            payload[key] = redact(value)

    try:
        logger.log(
            log_level,
            event,
            extra={"structured_payload": _json_safe(payload)},
        )
    except Exception:
        pass


def redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if _is_secret_key(key_text):
                redacted[key_text] = REDACTED
            else:
                redacted[key_text] = redact(item)
        return redacted
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)
    if isinstance(value, str):
        return _redact_string(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _redact_string(str(value))


def redact_redis_url(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return REDACTED
    if parsed.password is None:
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    username = parsed.username or ""
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port is not None else ""
    userinfo = f"{username}:{REDACTED}@" if username else f":{REDACTED}@"
    netloc = f"{userinfo}{host}{port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


def _normalize_log_level(level: str) -> int:
    normalized = level.strip().upper()
    value = getattr(logging, normalized, None)
    if not isinstance(value, int):
        raise ValueError(f"Unsupported log level: {level!r}")
    return value


def _is_secret_key(key: str) -> bool:
    lowered = key.lower()
    normalized = lowered.replace("-", "_")
    if normalized in _NON_SECRET_TELEMETRY_KEYS:
        return False
    return (
        lowered in _SECRET_EXACT_KEYS
        or normalized.endswith("_key")
        or normalized.endswith("_keys")
        or any(keyword in normalized for keyword in _SECRET_KEYWORDS)
    )


def _redact_string(value: str) -> str:
    if "redis://" in value or "rediss://" in value:
        value = _redact_embedded_redis_urls(value)
    for pattern in _SECRET_VALUE_PATTERNS:
        value = _redact_pattern(pattern, value)
    return value


def _redact_embedded_redis_urls(value: str) -> str:
    parts = value.split()
    return " ".join(
        redact_redis_url(part) if part.startswith(("redis://", "rediss://")) else part
        for part in parts
    )


def _json_safe(value: Any) -> Any:
    return redact(value)


def _redact_pattern(pattern: re.Pattern[str], value: str) -> str:
    if pattern.groups >= 3:
        return pattern.sub(
            lambda match: f"{match.group(1)}{match.group(2)}{REDACTED}",
            value,
        )
    return pattern.sub(REDACTED, value)
