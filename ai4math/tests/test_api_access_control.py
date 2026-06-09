from __future__ import annotations

import asyncio
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
import httpx

from app.api.access_control import AccessControlMiddleware
from app.core.config import AppSettings, ConfigurationError, load_settings
from app.main import create_app
from tests.test_formalize_api import build_test_client, wait_for_terminal_task


PRODUCT_KEY = "unit-product-key"
SECOND_PRODUCT_KEY = "second-product-key"


class FakeRedis:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.buckets: dict[str, tuple[float, float]] = {}
        self.calls: list[tuple[str, int, tuple[str, ...]]] = []
        self._lock = asyncio.Lock()

    async def eval(self, script: str, numkeys: int, *args: str) -> list[int]:
        if self.fail:
            raise RuntimeError("redis unavailable")

        key = args[0]
        capacity = float(args[1])
        refill_per_second = float(args[2])
        now = float(args[3])

        async with self._lock:
            self.calls.append((script, numkeys, tuple(args)))
            tokens, updated_at = self.buckets.get(key, (capacity, now))
            elapsed = max(0.0, now - updated_at)
            tokens = min(capacity, tokens + elapsed * refill_per_second)

            if tokens >= 1.0:
                tokens -= 1.0
                allowed = 1
                retry_after = 0
            else:
                allowed = 0
                retry_after = max(
                    1,
                    int((1.0 - tokens) / refill_per_second + 0.999999),
                )

            self.buckets[key] = (tokens, now)
            return [allowed, retry_after]


def redis_limiter_factory(fake_redis: FakeRedis):
    def _from_url(
        redis_url: str,
        *,
        requests_per_minute: int,
        burst: int,
        key_prefix: str,
    ):
        from app.api.rate_limit import RedisRateLimiter

        return RedisRateLimiter(
            client=fake_redis,
            requests_per_minute=requests_per_minute,
            burst=burst,
            key_prefix=key_prefix,
        )

    return _from_url


def build_access_control_probe_app(settings: AppSettings) -> FastAPI:
    app = FastAPI()
    app.state.downstream_calls = 0
    app.add_middleware(AccessControlMiddleware, settings=settings)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/candidates/{candidate_id}")
    async def candidate(candidate_id: str) -> dict[str, str]:
        app.state.downstream_calls += 1
        return {"candidate_id": candidate_id}

    return app


class ApiAccessControlTests(unittest.TestCase):
    def test_default_auth_disabled_allows_formalize_without_header(self) -> None:
        asyncio.run(self._test_default_auth_disabled_allows_formalize_without_header())

    async def _test_default_auth_disabled_allows_formalize_without_header(self) -> None:
        client, _provider = build_test_client()

        async with client:
            response = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(response.status_code, 200)

    def test_require_api_key_missing_header_returns_401(self) -> None:
        asyncio.run(self._test_require_api_key_missing_header_returns_401())

    async def _test_require_api_key_missing_header_returns_401(self) -> None:
        client, _provider = build_test_client(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(PRODUCT_KEY,),
            )
        )

        async with client:
            response = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(response.status_code, 401)
        self.assertNotIn(PRODUCT_KEY, response.text)

    def test_status_and_candidate_endpoints_require_api_key(self) -> None:
        asyncio.run(self._test_status_and_candidate_endpoints_require_api_key())

    async def _test_status_and_candidate_endpoints_require_api_key(self) -> None:
        client, _provider = build_test_client(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(PRODUCT_KEY,),
            )
        )

        async with client:
            created = (
                await client.post(
                    "/formalize",
                    headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                    json={"problem": "The sum of the first n odd numbers is n squared."},
                )
            ).json()
            created = await wait_for_terminal_task(
                client,
                created["task_id"],
                headers={"X-AI4Math-API-Key": PRODUCT_KEY},
            )
            task_id = created["task_id"]
            candidate_id = created["best_candidate"]["candidate_id"]
            task_without_key = await client.get(f"/formalize/{task_id}")
            candidate_without_key = await client.get(f"/candidates/{candidate_id}")
            task_with_key = await client.get(
                f"/formalize/{task_id}",
                headers={"X-AI4Math-API-Key": PRODUCT_KEY},
            )
            candidate_with_key = await client.get(
                f"/candidates/{candidate_id}",
                headers={"X-AI4Math-API-Key": PRODUCT_KEY},
            )

        self.assertEqual(task_without_key.status_code, 401)
        self.assertEqual(candidate_without_key.status_code, 401)
        self.assertEqual(task_with_key.status_code, 200)
        self.assertEqual(candidate_with_key.status_code, 200)
        self.assertNotIn(PRODUCT_KEY, task_without_key.text)
        self.assertNotIn(PRODUCT_KEY, candidate_without_key.text)

    def test_require_api_key_invalid_header_returns_401_without_echoing_key(self) -> None:
        asyncio.run(self._test_require_api_key_invalid_header_returns_401_without_echoing_key())

    async def _test_require_api_key_invalid_header_returns_401_without_echoing_key(self) -> None:
        bad_key = "wrong-product-key"
        client, _provider = build_test_client(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(PRODUCT_KEY,),
            )
        )

        async with client:
            response = await client.post(
                "/formalize",
                headers={"X-AI4Math-API-Key": bad_key},
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(response.status_code, 401)
        self.assertNotIn(bad_key, response.text)
        self.assertNotIn(PRODUCT_KEY, response.text)

    def test_require_api_key_valid_header_allows_request(self) -> None:
        asyncio.run(self._test_require_api_key_valid_header_allows_request())

    async def _test_require_api_key_valid_header_allows_request(self) -> None:
        client, _provider = build_test_client(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(PRODUCT_KEY,),
            )
        )

        async with client:
            response = await client.post(
                "/formalize",
                headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(PRODUCT_KEY, response.text)

    def test_multiple_comma_separated_api_keys_work(self) -> None:
        asyncio.run(self._test_multiple_comma_separated_api_keys_work())

    async def _test_multiple_comma_separated_api_keys_work(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_REQUIRE_API_KEY": "true",
                "AI4MATH_API_KEYS": f"{PRODUCT_KEY}, {SECOND_PRODUCT_KEY}",
            }
        )
        client, _provider = build_test_client(settings=settings)

        async with client:
            response = await client.post(
                "/formalize",
                headers={"X-AI4Math-API-Key": SECOND_PRODUCT_KEY},
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SECOND_PRODUCT_KEY, response.text)

    def test_require_api_key_without_configured_keys_raises_configuration_error(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_API_KEYS"):
            load_settings({"AI4MATH_REQUIRE_API_KEY": "true", "AI4MATH_API_KEYS": "  "})

    def test_public_mode_rate_limit_settings_do_not_require_product_keys(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_REQUIRE_API_KEY": "false",
                "AI4MATH_API_KEYS": "",
                "AI4MATH_RATE_LIMIT_ENABLED": "true",
                "AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE": "12",
                "AI4MATH_RATE_LIMIT_BURST": "3",
            }
        )

        self.assertFalse(settings.require_api_key)
        self.assertEqual(settings.product_api_keys, ())
        self.assertTrue(settings.rate_limit_enabled)
        self.assertEqual(settings.rate_limit_backend, "memory")
        self.assertEqual(settings.rate_limit_requests_per_minute, 12)
        self.assertEqual(settings.rate_limit_burst, 3)
        self.assertEqual(settings.rate_limit_key_prefix, "ai4math:rate-limit")

    def test_redis_rate_limit_backend_requires_redis_url(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_REDIS_URL"):
            load_settings({"AI4MATH_RATE_LIMIT_BACKEND": "redis"})

    def test_blank_api_key_items_are_not_usable_keys(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_REQUIRE_API_KEY": "true",
                "AI4MATH_API_KEYS": f" , {PRODUCT_KEY}, ,",
            }
        )

        self.assertEqual(settings.product_api_keys, (PRODUCT_KEY,))

        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_API_KEYS"):
            AppSettings(require_api_key=True, product_api_keys=(" ", ""))

    def test_rate_limit_disabled_default_does_not_block_repeated_requests(self) -> None:
        asyncio.run(self._test_rate_limit_disabled_default_does_not_block_repeated_requests())

    async def _test_rate_limit_disabled_default_does_not_block_repeated_requests(self) -> None:
        client, _provider = build_test_client(
            settings=AppSettings(
                rate_limit_enabled=False,
                rate_limit_requests_per_minute=1,
                rate_limit_burst=1,
            )
        )

        async with client:
            first = await client.get("/health")
            second = await client.get("/health")
            formalize_first = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            formalize_second = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(formalize_first.status_code, 200)
        self.assertEqual(formalize_second.status_code, 200)

    def test_rate_limit_enabled_returns_429_when_over_limit(self) -> None:
        asyncio.run(self._test_rate_limit_enabled_returns_429_when_over_limit())

    async def _test_rate_limit_enabled_returns_429_when_over_limit(self) -> None:
        client, _provider = build_test_client(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(PRODUCT_KEY,),
                rate_limit_enabled=True,
                rate_limit_requests_per_minute=1,
                rate_limit_burst=1,
            )
        )
        headers = {"X-AI4Math-API-Key": PRODUCT_KEY}

        async with client:
            first = await client.post(
                "/formalize",
                headers=headers,
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            limited = await client.get(
                f"/formalize/{first.json()['task_id']}",
                headers=headers,
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.headers.get("Retry-After"), "60")
        self.assertNotIn(PRODUCT_KEY, limited.text)

    def test_rate_limit_uses_separate_buckets_for_different_api_keys(self) -> None:
        asyncio.run(self._test_rate_limit_uses_separate_buckets_for_different_api_keys())

    async def _test_rate_limit_uses_separate_buckets_for_different_api_keys(self) -> None:
        client, _provider = build_test_client(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(PRODUCT_KEY, SECOND_PRODUCT_KEY),
                rate_limit_enabled=True,
                rate_limit_requests_per_minute=1,
                rate_limit_burst=1,
            )
        )

        async with client:
            first_key_first = await client.post(
                "/formalize",
                headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            first_key_limited = await client.post(
                "/formalize",
                headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            second_key_first = await client.post(
                "/formalize",
                headers={"X-AI4Math-API-Key": SECOND_PRODUCT_KEY},
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(first_key_first.status_code, 200)
        self.assertEqual(first_key_limited.status_code, 429)
        self.assertEqual(second_key_first.status_code, 200)
        self.assertNotIn(PRODUCT_KEY, first_key_limited.text)
        self.assertNotIn(SECOND_PRODUCT_KEY, first_key_limited.text)

    def test_rate_limit_auth_disabled_uses_client_host_bucket(self) -> None:
        asyncio.run(self._test_rate_limit_auth_disabled_uses_client_host_bucket())

    async def _test_rate_limit_auth_disabled_uses_client_host_bucket(self) -> None:
        client, _provider = build_test_client(
            settings=AppSettings(
                require_api_key=False,
                rate_limit_enabled=True,
                rate_limit_requests_per_minute=1,
                rate_limit_burst=1,
            )
        )

        async with client:
            first = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            limited = await client.post(
                "/formalize",
                headers={"X-AI4Math-API-Key": SECOND_PRODUCT_KEY},
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.headers.get("Retry-After"), "60")
        self.assertNotIn(SECOND_PRODUCT_KEY, limited.text)

    def test_rate_limit_disabled_with_redis_backend_does_not_create_redis_client(self) -> None:
        asyncio.run(
            self._test_rate_limit_disabled_with_redis_backend_does_not_create_redis_client()
        )

    async def _test_rate_limit_disabled_with_redis_backend_does_not_create_redis_client(
        self,
    ) -> None:
        settings = AppSettings(
            rate_limit_enabled=False,
            rate_limit_backend="redis",
            redis_url="redis://unit-test",
        )
        app = build_access_control_probe_app(settings)
        transport = httpx.ASGITransport(app=app)
        factory = Mock(side_effect=AssertionError("Redis should not be created"))

        with patch("app.api.rate_limit.RedisRateLimiter.from_url", factory):
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.get("/candidates/candidate-1")

        self.assertEqual(response.status_code, 200)
        factory.assert_not_called()

    def test_redis_rate_limit_backend_is_shared_across_app_instances(self) -> None:
        asyncio.run(self._test_redis_rate_limit_backend_is_shared_across_app_instances())

    async def _test_redis_rate_limit_backend_is_shared_across_app_instances(self) -> None:
        fake_redis = FakeRedis()
        settings = AppSettings(
            require_api_key=True,
            product_api_keys=(PRODUCT_KEY,),
            rate_limit_enabled=True,
            rate_limit_backend="redis",
            redis_url="redis://unit-test",
            rate_limit_requests_per_minute=1,
            rate_limit_burst=1,
        )
        app_one = build_access_control_probe_app(settings)
        app_two = build_access_control_probe_app(settings)
        factory = Mock(side_effect=redis_limiter_factory(fake_redis))

        with patch("app.api.rate_limit.RedisRateLimiter.from_url", factory):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_one),
                base_url="http://testserver",
            ) as client_one, httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_two),
                base_url="http://testserver",
            ) as client_two:
                first = await client_one.get(
                    "/candidates/candidate-1",
                    headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                )
                limited = await client_two.get(
                    "/candidates/candidate-2",
                    headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.headers.get("Retry-After"), "60")
        self.assertEqual(len(fake_redis.buckets), 1)
        self.assertNotIn(PRODUCT_KEY, limited.text)

    def test_redis_rate_limit_uses_separate_buckets_for_different_api_keys(self) -> None:
        asyncio.run(
            self._test_redis_rate_limit_uses_separate_buckets_for_different_api_keys()
        )

    async def _test_redis_rate_limit_uses_separate_buckets_for_different_api_keys(
        self,
    ) -> None:
        fake_redis = FakeRedis()
        settings = AppSettings(
            require_api_key=True,
            product_api_keys=(PRODUCT_KEY, SECOND_PRODUCT_KEY),
            rate_limit_enabled=True,
            rate_limit_backend="redis",
            redis_url="redis://unit-test",
            rate_limit_requests_per_minute=1,
            rate_limit_burst=1,
        )
        app = build_access_control_probe_app(settings)

        with patch(
            "app.api.rate_limit.RedisRateLimiter.from_url",
            side_effect=redis_limiter_factory(fake_redis),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                first_key_first = await client.get(
                    "/candidates/candidate-1",
                    headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                )
                first_key_limited = await client.get(
                    "/candidates/candidate-2",
                    headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                )
                second_key_first = await client.get(
                    "/candidates/candidate-3",
                    headers={"X-AI4Math-API-Key": SECOND_PRODUCT_KEY},
                )

        self.assertEqual(first_key_first.status_code, 200)
        self.assertEqual(first_key_limited.status_code, 429)
        self.assertEqual(second_key_first.status_code, 200)
        self.assertEqual(len(fake_redis.buckets), 2)
        self.assertNotIn(PRODUCT_KEY, first_key_limited.text)
        self.assertNotIn(SECOND_PRODUCT_KEY, first_key_limited.text)

    def test_redis_rate_limit_public_mode_uses_client_host_bucket(self) -> None:
        asyncio.run(self._test_redis_rate_limit_public_mode_uses_client_host_bucket())

    async def _test_redis_rate_limit_public_mode_uses_client_host_bucket(self) -> None:
        fake_redis = FakeRedis()
        settings = AppSettings(
            require_api_key=False,
            rate_limit_enabled=True,
            rate_limit_backend="redis",
            redis_url="redis://unit-test",
            rate_limit_requests_per_minute=1,
            rate_limit_burst=1,
        )
        app = build_access_control_probe_app(settings)

        with patch(
            "app.api.rate_limit.RedisRateLimiter.from_url",
            side_effect=redis_limiter_factory(fake_redis),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                first = await client.get(
                    "/candidates/candidate-1",
                    headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                )
                limited = await client.get(
                    "/candidates/candidate-2",
                    headers={"X-AI4Math-API-Key": SECOND_PRODUCT_KEY},
                )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(len(fake_redis.buckets), 1)
        self.assertNotIn(PRODUCT_KEY, limited.text)
        self.assertNotIn(SECOND_PRODUCT_KEY, limited.text)

    def test_redis_rate_limit_backend_exception_returns_503_fail_closed(self) -> None:
        asyncio.run(self._test_redis_rate_limit_backend_exception_returns_503_fail_closed())

    async def _test_redis_rate_limit_backend_exception_returns_503_fail_closed(
        self,
    ) -> None:
        fake_redis = FakeRedis(fail=True)
        settings = AppSettings(
            require_api_key=True,
            product_api_keys=(PRODUCT_KEY,),
            rate_limit_enabled=True,
            rate_limit_backend="redis",
            redis_url="redis://unit-test",
        )
        app = build_access_control_probe_app(settings)

        with patch(
            "app.api.rate_limit.RedisRateLimiter.from_url",
            side_effect=redis_limiter_factory(fake_redis),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                response = await client.get(
                    "/candidates/candidate-1",
                    headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Rate limit backend unavailable"})
        self.assertEqual(app.state.downstream_calls, 0)
        self.assertNotIn(PRODUCT_KEY, response.text)

    def test_redis_rate_limit_does_not_store_or_echo_raw_api_key(self) -> None:
        asyncio.run(self._test_redis_rate_limit_does_not_store_or_echo_raw_api_key())

    async def _test_redis_rate_limit_does_not_store_or_echo_raw_api_key(self) -> None:
        secret_key = "raw-product-key-that-must-not-appear"
        fake_redis = FakeRedis()
        settings = AppSettings(
            require_api_key=True,
            product_api_keys=(secret_key,),
            rate_limit_enabled=True,
            rate_limit_backend="redis",
            redis_url="redis://unit-test",
            rate_limit_requests_per_minute=1,
            rate_limit_burst=1,
        )
        app = build_access_control_probe_app(settings)

        with patch(
            "app.api.rate_limit.RedisRateLimiter.from_url",
            side_effect=redis_limiter_factory(fake_redis),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                first = await client.get(
                    "/candidates/candidate-1",
                    headers={"X-AI4Math-API-Key": secret_key},
                )
                limited = await client.get(
                    "/candidates/candidate-2",
                    headers={"X-AI4Math-API-Key": secret_key},
                )

        redis_material = repr(fake_redis.calls) + repr(fake_redis.buckets)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(limited.status_code, 429)
        self.assertNotIn(secret_key, redis_material)
        self.assertNotIn(secret_key, limited.text)

    def test_health_is_not_rate_limited_by_redis_backend(self) -> None:
        asyncio.run(self._test_health_is_not_rate_limited_by_redis_backend())

    async def _test_health_is_not_rate_limited_by_redis_backend(self) -> None:
        fake_redis = FakeRedis()
        settings = AppSettings(
            rate_limit_enabled=True,
            rate_limit_backend="redis",
            redis_url="redis://unit-test",
            rate_limit_requests_per_minute=1,
            rate_limit_burst=1,
        )
        app = build_access_control_probe_app(settings)
        factory = Mock(side_effect=redis_limiter_factory(fake_redis))

        with patch("app.api.rate_limit.RedisRateLimiter.from_url", factory):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                first = await client.get("/health")
                second = await client.get("/health")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        factory.assert_not_called()
        self.assertEqual(fake_redis.calls, [])

    def test_auth_failure_does_not_consume_redis_rate_limit_token(self) -> None:
        asyncio.run(self._test_auth_failure_does_not_consume_redis_rate_limit_token())

    async def _test_auth_failure_does_not_consume_redis_rate_limit_token(self) -> None:
        fake_redis = FakeRedis()
        settings = AppSettings(
            require_api_key=True,
            product_api_keys=(PRODUCT_KEY,),
            rate_limit_enabled=True,
            rate_limit_backend="redis",
            redis_url="redis://unit-test",
            rate_limit_requests_per_minute=1,
            rate_limit_burst=1,
        )
        app = build_access_control_probe_app(settings)

        with patch(
            "app.api.rate_limit.RedisRateLimiter.from_url",
            side_effect=redis_limiter_factory(fake_redis),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                missing = await client.get("/candidates/candidate-1")
                valid = await client.get(
                    "/candidates/candidate-2",
                    headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                )

        self.assertEqual(missing.status_code, 401)
        self.assertEqual(valid.status_code, 200)
        self.assertEqual(len(fake_redis.calls), 1)
        self.assertNotIn(PRODUCT_KEY, missing.text)

    def test_review_endpoints_are_protected_when_auth_enabled(self) -> None:
        asyncio.run(self._test_review_endpoints_are_protected_when_auth_enabled())

    async def _test_review_endpoints_are_protected_when_auth_enabled(self) -> None:
        client, _provider = build_test_client(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(PRODUCT_KEY,),
            )
        )

        async with client:
            created = (
                await client.post(
                    "/formalize",
                    headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                    json={"problem": "The sum of the first n odd numbers is n squared."},
                )
            ).json()
            created = await wait_for_terminal_task(
                client,
                created["task_id"],
                headers={"X-AI4Math-API-Key": PRODUCT_KEY},
            )
            candidate_id = created["best_candidate"]["candidate_id"]
            missing = await client.post(
                f"/review/{candidate_id}/accept",
                json={"accepted_by": "reviewer-1"},
            )
            invalid = await client.post(
                f"/review/{candidate_id}/reject",
                headers={"X-AI4Math-API-Key": "bad-key"},
                json={"rejected_by": "reviewer-1", "reason": "test"},
            )
            accepted_task = (
                await client.post(
                    "/formalize",
                    headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                    json={"problem": "The sum of the first n odd numbers is n squared."},
                )
            ).json()
            accepted_task = await wait_for_terminal_task(
                client,
                accepted_task["task_id"],
                headers={"X-AI4Math-API-Key": PRODUCT_KEY},
            )
            accepted_candidate_id = accepted_task["best_candidate"]["candidate_id"]
            valid_accept = await client.post(
                f"/review/{accepted_candidate_id}/accept",
                headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                json={"accepted_by": "reviewer-1"},
            )
            valid_reject = await client.post(
                f"/review/{candidate_id}/reject",
                headers={"X-AI4Math-API-Key": PRODUCT_KEY},
                json={"rejected_by": "reviewer-1", "reason": "test"},
            )

        self.assertEqual(missing.status_code, 401)
        self.assertEqual(invalid.status_code, 401)
        self.assertEqual(valid_accept.status_code, 200)
        self.assertEqual(valid_reject.status_code, 200)
        self.assertNotIn(PRODUCT_KEY, valid_accept.text)
        self.assertNotIn(PRODUCT_KEY, valid_reject.text)

    def test_health_is_public_and_secret_free(self) -> None:
        asyncio.run(self._test_health_is_public_and_secret_free())

    async def _test_health_is_public_and_secret_free(self) -> None:
        app = create_app(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(PRODUCT_KEY,),
            )
        )
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertNotIn(PRODUCT_KEY, response.text)

    def test_local_dev_cors_preflight_allows_product_api_key_header(self) -> None:
        asyncio.run(self._test_local_dev_cors_preflight_allows_product_api_key_header())

    async def _test_local_dev_cors_preflight_allows_product_api_key_header(self) -> None:
        app = create_app(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(PRODUCT_KEY,),
            )
        )
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.options(
                "/formalize",
                headers={
                    "Origin": "http://127.0.0.1:5173",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "Content-Type, X-AI4Math-API-Key",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers.get("Access-Control-Allow-Origin"),
            "http://127.0.0.1:5173",
        )
        self.assertIn(
            "X-AI4Math-API-Key",
            response.headers.get("Access-Control-Allow-Headers", ""),
        )
        self.assertNotIn(PRODUCT_KEY, response.text)

    def test_local_dev_cors_is_not_wildcard_for_other_origins(self) -> None:
        asyncio.run(self._test_local_dev_cors_is_not_wildcard_for_other_origins())

    async def _test_local_dev_cors_is_not_wildcard_for_other_origins(self) -> None:
        app = create_app(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(PRODUCT_KEY,),
            )
        )
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.options(
                "/formalize",
                headers={
                    "Origin": "https://example.invalid",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "Content-Type, X-AI4Math-API-Key",
                },
            )

        self.assertNotEqual(response.headers.get("Access-Control-Allow-Origin"), "*")
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)
        self.assertNotIn(PRODUCT_KEY, response.text)

    def test_auth_error_keeps_local_dev_cors_header_without_secret_echo(self) -> None:
        asyncio.run(self._test_auth_error_keeps_local_dev_cors_header_without_secret_echo())

    async def _test_auth_error_keeps_local_dev_cors_header_without_secret_echo(self) -> None:
        app = create_app(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(PRODUCT_KEY,),
            )
        )
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.post(
                "/formalize",
                headers={"Origin": "http://localhost:5173"},
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.headers.get("Access-Control-Allow-Origin"),
            "http://localhost:5173",
        )
        self.assertNotIn(PRODUCT_KEY, response.text)


if __name__ == "__main__":
    unittest.main()
