"""Request correlation and lifecycle logging middleware."""

from __future__ import annotations

import time
import uuid

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.observability import (
    is_safe_request_id,
    log_event,
    reset_request_id,
    set_request_id,
)


REQUEST_ID_HEADER = "X-Request-ID"


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach a request id to each request and emit request lifecycle events."""

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        request_id = _resolve_request_id(request.headers.get(REQUEST_ID_HEADER))
        request.state.request_id = request_id
        token = set_request_id(request_id)
        started_at = time.monotonic()
        details = {
            "method": request.method,
            "path": request.url.path,
        }
        log_event(
            "request_started",
            component="api",
            request_id=request_id,
            details=details,
        )
        try:
            response = await call_next(request)
        except Exception as exc:
            duration_ms = _duration_ms(started_at)
            log_event(
                "request_failed",
                component="api",
                level="ERROR",
                request_id=request_id,
                duration_ms=duration_ms,
                error_type=type(exc).__name__,
                details=details,
            )
            reset_request_id(token)
            raise

        duration_ms = _duration_ms(started_at)
        response.headers[REQUEST_ID_HEADER] = request_id
        log_event(
            "request_completed",
            component="api",
            request_id=request_id,
            status=str(response.status_code),
            duration_ms=duration_ms,
            details={
                **details,
                "status_code": response.status_code,
            },
        )
        reset_request_id(token)
        return response


def _resolve_request_id(value: str | None) -> str:
    if is_safe_request_id(value):
        return str(value)
    return uuid.uuid4().hex


def _duration_ms(started_at: float) -> int:
    return int((time.monotonic() - started_at) * 1000)
