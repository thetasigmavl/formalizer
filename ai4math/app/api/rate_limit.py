"""Rate limiter backends for protected API endpoints."""

from __future__ import annotations

import hashlib
import math
import time
from dataclasses import dataclass
from threading import Lock
from typing import Any, Callable, Protocol

from app.core.config import AppSettings, ConfigurationError


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: int | None = None


class RateLimitBackendUnavailable(RuntimeError):
    """Raised when the configured distributed limiter cannot make a decision."""


class RateLimiter(Protocol):
    async def check(self, identity: str) -> RateLimitDecision:
        """Consume one request token for identity if available."""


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

    async def check(self, identity: str) -> RateLimitDecision:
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


class RedisRateLimiter:
    """Redis-backed token bucket limiter using one atomic Lua update per request."""

    _LUA_SCRIPT = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_per_second = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local ttl_seconds = tonumber(ARGV[4])

local bucket = redis.call("HMGET", key, "tokens", "updated_at")
local tokens = tonumber(bucket[1])
local updated_at = tonumber(bucket[2])

if tokens == nil or updated_at == nil then
  tokens = capacity
  updated_at = now
end

local elapsed = math.max(0, now - updated_at)
tokens = math.min(capacity, tokens + elapsed * refill_per_second)

local allowed = 0
local retry_after = 0
if tokens >= 1 then
  allowed = 1
  tokens = tokens - 1
else
  retry_after = math.ceil((1 - tokens) / refill_per_second)
  if retry_after < 1 then
    retry_after = 1
  end
end

redis.call("HSET", key, "tokens", tostring(tokens), "updated_at", tostring(now))
redis.call("EXPIRE", key, ttl_seconds)
return {allowed, retry_after}
"""

    def __init__(
        self,
        *,
        client: Any,
        requests_per_minute: int,
        burst: int,
        key_prefix: str,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._client = client
        self.requests_per_minute = requests_per_minute
        self.burst = burst
        self.key_prefix = key_prefix.rstrip(":")
        self._clock = clock or time.time
        self._ttl_seconds = _bucket_ttl_seconds(
            requests_per_minute=requests_per_minute,
            burst=burst,
        )

    @classmethod
    def from_url(
        cls,
        redis_url: str,
        *,
        requests_per_minute: int,
        burst: int,
        key_prefix: str,
    ) -> "RedisRateLimiter":
        try:
            from redis import asyncio as redis_asyncio
        except ImportError as exc:  # pragma: no cover - exercised only without dependency
            raise RateLimitBackendUnavailable(
                "rate limit backend unavailable"
            ) from exc

        client = redis_asyncio.from_url(
            redis_url,
            encoding="utf-8",
            decode_responses=True,
        )
        return cls(
            client=client,
            requests_per_minute=requests_per_minute,
            burst=burst,
            key_prefix=key_prefix,
        )

    async def check(self, identity: str) -> RateLimitDecision:
        key = self._bucket_key(identity)
        refill_per_second = self.requests_per_minute / 60.0
        try:
            result = await self._client.eval(
                self._LUA_SCRIPT,
                1,
                key,
                str(self.burst),
                repr(refill_per_second),
                repr(self._clock()),
                str(self._ttl_seconds),
            )
            return _redis_decision(result)
        except Exception as exc:
            raise RateLimitBackendUnavailable(
                "rate limit backend unavailable"
            ) from exc

    def _bucket_key(self, identity: str) -> str:
        safe_identity_digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        return f"{self.key_prefix}:{safe_identity_digest}"


def create_rate_limiter(settings: AppSettings) -> RateLimiter | None:
    """Create the configured limiter without touching Redis when disabled."""

    if not settings.rate_limit_enabled:
        return None
    if settings.rate_limit_backend == "memory":
        return InMemoryRateLimiter(
            requests_per_minute=settings.rate_limit_requests_per_minute,
            burst=settings.rate_limit_burst,
        )
    if settings.rate_limit_backend == "redis":
        if settings.redis_url is None:
            raise ConfigurationError(
                "AI4MATH_RATE_LIMIT_BACKEND=redis requires AI4MATH_REDIS_URL"
            )
        return RedisRateLimiter.from_url(
            settings.redis_url,
            requests_per_minute=settings.rate_limit_requests_per_minute,
            burst=settings.rate_limit_burst,
            key_prefix=settings.rate_limit_key_prefix,
        )
    raise ConfigurationError(
        "AI4MATH_RATE_LIMIT_BACKEND must be one of ['memory', 'redis'], "
        f"got {settings.rate_limit_backend!r}"
    )


def _bucket_ttl_seconds(*, requests_per_minute: int, burst: int) -> int:
    refill_per_second = requests_per_minute / 60.0
    full_refill_seconds = burst / refill_per_second
    return max(60, int(math.ceil(full_refill_seconds * 2)))


def _redis_decision(result: Any) -> RateLimitDecision:
    try:
        allowed_raw, retry_after_raw = result
        allowed = int(allowed_raw) == 1
        retry_after = int(float(retry_after_raw))
    except (TypeError, ValueError) as exc:
        raise RateLimitBackendUnavailable(
            "rate limit backend returned an invalid response"
        ) from exc

    if allowed:
        return RateLimitDecision(allowed=True)
    return RateLimitDecision(
        allowed=False,
        retry_after_seconds=max(1, retry_after),
    )
