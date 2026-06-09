"""Product API key access control and endpoint rate limiting."""

from __future__ import annotations

import hashlib
import hmac
from threading import Lock

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.api.rate_limit import (
    InMemoryRateLimiter,
    RateLimitBackendUnavailable,
    RateLimitDecision,
    create_rate_limiter,
)
from app.core.config import AppSettings
from app.core.observability import digest_identity, log_event


API_KEY_HEADER = "X-AI4Math-API-Key"
PROTECTED_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("POST", "/formalize"),
    ("GET", "/formalize/"),
    ("GET", "/candidates/"),
    ("POST", "/review/"),
)


class AccessControlMiddleware(BaseHTTPMiddleware):
    """Protect product endpoints with optional API key auth and rate limits."""

    def __init__(self, app, *, settings: AppSettings) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self.settings = settings
        self.rate_limiter = None
        self._rate_limiter_lock = Lock()

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        if not _is_protected_endpoint(request.method, request.url.path):
            return await call_next(request)

        api_key = request.headers.get(API_KEY_HEADER)
        if self.settings.require_api_key and not _is_valid_api_key(
            api_key,
            self.settings.product_api_keys,
        ):
            return JSONResponse(
                status_code=401,
                content={"detail": "Missing or invalid API key"},
            )

        if self.settings.rate_limit_enabled:
            try:
                limiter = self._get_rate_limiter()
            except Exception:
                log_event(
                    "rate_limit_backend_unavailable",
                    component="api.access_control",
                    level="ERROR",
                    status="503",
                    details={"backend": self.settings.rate_limit_backend},
                )
                return _rate_limit_unavailable_response()
            identity = _rate_limit_identity(
                request,
                api_key=api_key,
                auth_enabled=self.settings.require_api_key,
            )
            try:
                decision = await limiter.check(identity)
            except RateLimitBackendUnavailable:
                log_event(
                    "rate_limit_backend_unavailable",
                    component="api.access_control",
                    level="ERROR",
                    status="503",
                    details={
                        "backend": self.settings.rate_limit_backend,
                        "identity_digest": digest_identity(identity),
                    },
                )
                return _rate_limit_unavailable_response()
            if not decision.allowed:
                log_event(
                    "rate_limit_blocked",
                    component="api.access_control",
                    status="429",
                    details={
                        "backend": self.settings.rate_limit_backend,
                        "identity_digest": digest_identity(identity),
                        "retry_after_seconds": decision.retry_after_seconds,
                    },
                )
                headers = {}
                if decision.retry_after_seconds is not None:
                    headers["Retry-After"] = str(decision.retry_after_seconds)
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded"},
                    headers=headers,
                )

        return await call_next(request)

    def _get_rate_limiter(self):  # type: ignore[no-untyped-def]
        if self.rate_limiter is not None:
            return self.rate_limiter
        with self._rate_limiter_lock:
            if self.rate_limiter is None:
                self.rate_limiter = create_rate_limiter(self.settings)
            return self.rate_limiter


def _is_protected_endpoint(method: str, path: str) -> bool:
    normalized_method = method.upper()
    for protected_method, protected_path in PROTECTED_ENDPOINTS:
        if normalized_method != protected_method:
            continue
        if protected_path.endswith("/"):
            if path.startswith(protected_path):
                return True
        elif path == protected_path:
            return True
    return False


def _rate_limit_unavailable_response() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"detail": "Rate limit backend unavailable"},
    )


def _is_valid_api_key(api_key: str | None, configured_keys: tuple[str, ...]) -> bool:
    if not api_key:
        return False
    valid = False
    for configured in configured_keys:
        valid = hmac.compare_digest(api_key, configured) or valid
    return valid


def _rate_limit_identity(
    request: Request,
    *,
    api_key: str | None,
    auth_enabled: bool,
) -> str:
    if auth_enabled and api_key:
        return "api-key:" + _safe_digest(api_key)
    host = request.client.host if request.client is not None else "unknown"
    return "client:" + _safe_digest(host)


def _safe_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
