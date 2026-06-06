from __future__ import annotations

import asyncio
import unittest

import httpx

from app.core.config import AppSettings, ConfigurationError, load_settings
from app.main import create_app
from tests.test_formalize_api import build_test_client, wait_for_terminal_task


PRODUCT_KEY = "unit-product-key"
SECOND_PRODUCT_KEY = "second-product-key"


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
        self.assertEqual(settings.rate_limit_requests_per_minute, 12)
        self.assertEqual(settings.rate_limit_burst, 3)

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
