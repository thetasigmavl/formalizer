"""Product API key access control and in-memory rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from threading import Lock
from typing import Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.core.config import AppSettings


API_KEY_HEADER = "X-AI4Math-API-Key"
PROTECTED_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("POST", "/formalize"),
    ("GET", "/formalize/"),
    ("GET", "/candidates/"),
    ("POST", "/review/"),
)


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: int | None = None


class InMemoryRateLimiter:
    """Single-process token-bucket rate limiter."""

    def __init__(
        self,
        *,
        requests_per_minute: int,
        burst: int,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.requests_per_minute = requests_per_minute
        self.burst = burst
        self._clock = clock or time.monotonic
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = Lock()

    def check(self, identity: str) -> RateLimitDecision:
        now = self._clock()
        refill_per_second = self.requests_per_minute / 60.0

        with self._lock:
            tokens, updated_at = self._buckets.get(identity, (float(self.burst), now))
            elapsed = max(0.0, now - updated_at)
            tokens = min(float(self.burst), tokens + elapsed * refill_per_second)

            if tokens >= 1.0:
                self._buckets[identity] = (tokens - 1.0, now)
                return RateLimitDecision(allowed=True)

            retry_after = max(1, int((1.0 - tokens) / refill_per_second + 0.999999))
            self._buckets[identity] = (tokens, now)
            return RateLimitDecision(
                allowed=False,
                retry_after_seconds=retry_after,
            )


class AccessControlMiddleware(BaseHTTPMiddleware):
    """Protect product endpoints with optional API key auth and rate limits."""

    def __init__(self, app, *, settings: AppSettings) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self.settings = settings
        self.rate_limiter = InMemoryRateLimiter(
            requests_per_minute=settings.rate_limit_requests_per_minute,
            burst=settings.rate_limit_burst,
        )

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
            identity = _rate_limit_identity(
                request,
                api_key=api_key,
                auth_enabled=self.settings.require_api_key,
            )
            decision = self.rate_limiter.check(identity)
            if not decision.allowed:
                headers = {}
                if decision.retry_after_seconds is not None:
                    headers["Retry-After"] = str(decision.retry_after_seconds)
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded"},
                    headers=headers,
                )

        return await call_next(request)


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
