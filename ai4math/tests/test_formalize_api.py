from __future__ import annotations

from numbers import Number
import socket
import unittest
from unittest.mock import patch

import httpx

from app.core.config import AppSettings
from app.core.pipeline import FormalizationPipeline, InMemoryTaskStore
from app.core.status import TaskStatus
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.errors import (
    PROVIDER_AUTH_ERROR,
    PROVIDER_BAD_RESPONSE,
    PROVIDER_NETWORK_ERROR,
    PROVIDER_QUOTA_EXCEEDED,
    PROVIDER_TIMEOUT,
)
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app


def passing_lean_checker(lean_code: str) -> LeanCheckResult:
    return LeanCheckResult(
        status=LeanCheckStatus.PASS_WITH_SORRY,
        passed=True,
        stdout="",
        stderr="warning: declaration uses 'sorry'",
        command=("lake", "env", "lean", "Candidate.lean"),
        timeout_seconds=30.0,
        returncode=0,
        elapsed_seconds=0.01,
        project_dir="/fake/lean/project",
        candidate_path="Candidate.lean",
        sanitized_code=lean_code,
        message=LeanCheckStatus.PASS_WITH_SORRY.value,
    )


def failing_lean_checker(lean_code: str) -> LeanCheckResult:
    return LeanCheckResult(
        status=LeanCheckStatus.TYPE_MISMATCH,
        passed=False,
        stdout="",
        stderr="Candidate.lean:5:30: error: type mismatch",
        command=("lake", "env", "lean", "Candidate.lean"),
        timeout_seconds=30.0,
        returncode=1,
        elapsed_seconds=0.01,
        project_dir="/fake/lean/project",
        candidate_path="Candidate.lean",
        sanitized_code=lean_code,
        message=LeanCheckStatus.TYPE_MISMATCH.value,
    )


def build_test_client(
    *,
    provider: MockLLMProvider | None = None,
    lean_checker=passing_lean_checker,
    settings: AppSettings | None = None,
) -> tuple[httpx.AsyncClient, MockLLMProvider]:
    provider = provider or MockLLMProvider()
    pipeline = FormalizationPipeline(
        store=InMemoryTaskStore(),
        llm_client=LLMClient(provider),
        lean_checker=lean_checker,
    )
    app = create_app(pipeline=pipeline, settings=settings or AppSettings())
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver"), provider


class ClassifiedProviderError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.body = {"error": {"message": message, "code": code}}


class FormalizeApiTests(unittest.TestCase):
    def test_post_formalize_returns_task_id_and_best_candidate(self) -> None:
        import asyncio

        asyncio.run(self._test_post_formalize_returns_task_id_and_best_candidate())

    async def _test_post_formalize_returns_task_id_and_best_candidate(self) -> None:
        client, _provider = build_test_client()

        async with client:
            response = await client.post(
                "/formalize",
                json={
                    "problem": "前 n 个奇数之和等于 n 的平方。",
                    "language_hint": "zh",
                    "domain_hint": "number_theory",
                    "max_candidates": 1,
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["task_id"])
        self.assertEqual(payload["status"], TaskStatus.HUMAN_REVIEW.value)
        self.assertIn("natural number n", payload["canonical_english"])
        self.assertEqual(payload["normalized_intent"]["domain"], "number_theory")
        self.assertEqual(len(payload["candidates"]), 1)
        self.assertIsNotNone(payload["best_candidate"])
        self.assertIn("theorem ", payload["best_candidate"]["lean_code"])
        self.assertIn("(n : Nat)", payload["best_candidate"]["lean_code"])
        self.assertIn(
            "(Finset.range n).sum (fun k => 2 * k + 1)",
            payload["best_candidate"]["lean_code"],
        )
        self.assertNotIn("∑", payload["best_candidate"]["lean_code"])
        self.assertNotIn("ℕ", payload["best_candidate"]["lean_code"])
        self.assertTrue(payload["lean_check_result"]["passed"])
        self.assertEqual(payload["validation_verdict"], "HIGH_CONFIDENCE")
        self.assertGreaterEqual(payload["validation_score"], 0.88)
        self.assertIn("roundtrip", payload["validation_report"])
        self.assert_timing_trace(
            payload["timings"],
            [
                "canonicalize",
                "normalize",
                "retrieval",
                "formalize",
                "lean_check",
                "validation",
                "persistence",
            ],
        )

    def test_get_formalize_returns_same_task(self) -> None:
        import asyncio

        asyncio.run(self._test_get_formalize_returns_same_task())

    async def _test_get_formalize_returns_same_task(self) -> None:
        client, _provider = build_test_client()

        async with client:
            created = (
                await client.post(
                    "/formalize",
                    json={"problem": "The sum of the first n odd numbers is n squared."},
                )
            ).json()

            response = await client.get(f"/formalize/{created['task_id']}")

        self.assertEqual(response.status_code, 200)
        fetched = response.json()
        self.assertEqual(fetched["task_id"], created["task_id"])
        self.assertEqual(fetched["best_candidate"], created["best_candidate"])

    def test_get_candidate_returns_candidate_with_validation(self) -> None:
        import asyncio

        asyncio.run(self._test_get_candidate_returns_candidate_with_validation())

    async def _test_get_candidate_returns_candidate_with_validation(self) -> None:
        client, _provider = build_test_client()

        async with client:
            created = (
                await client.post(
                    "/formalize",
                    json={"problem": "The sum of the first n odd numbers is n squared."},
                )
            ).json()
            candidate_id = created["best_candidate"]["candidate_id"]

            response = await client.get(f"/candidates/{candidate_id}")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["candidate_id"], candidate_id)
        self.assertEqual(payload["task_id"], created["task_id"])
        self.assertEqual(payload["validation_verdict"], "HIGH_CONFIDENCE")
        self.assertTrue(payload["validation_runs"])
        self.assertIn("lean_code", payload)

    def test_get_candidate_missing_returns_404(self) -> None:
        import asyncio

        asyncio.run(self._test_get_candidate_missing_returns_404())

    async def _test_get_candidate_missing_returns_404(self) -> None:
        client, _provider = build_test_client()

        async with client:
            response = await client.get("/candidates/missing-candidate")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "Lean candidate not found")

    def test_mock_llm_is_used_without_network(self) -> None:
        import asyncio

        asyncio.run(self._test_mock_llm_is_used_without_network())

    async def _test_mock_llm_is_used_without_network(self) -> None:
        client, provider = build_test_client()

        async with client:
            with patch.object(socket, "create_connection", side_effect=AssertionError("network used")):
                response = await client.post(
                    "/formalize",
                    json={"problem": "The sum of the first n odd numbers is n squared."},
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [call.prompt_name for call in provider.calls],
            [
                "canonicalizer",
                "normalizer",
                "formalizer",
                "backtranslator",
                "critic",
            ],
        )

    def test_provider_failure_returns_rejected_task_not_500(self) -> None:
        import asyncio

        asyncio.run(self._test_provider_failure_returns_rejected_task_not_500())

    async def _test_provider_failure_returns_rejected_task_not_500(self) -> None:
        class FailingProvider:
            provider_name = "openai"
            model_name = "test-model"

            def complete(
                self,
                *,
                prompt_name: str,
                prompt: str,
                temperature: float,
                max_tokens: int,
            ) -> str:
                raise RuntimeError("invalid_api_key")

        pipeline = FormalizationPipeline(
            store=InMemoryTaskStore(),
            llm_client=LLMClient(FailingProvider()),
            lean_checker=passing_lean_checker,
        )
        app = create_app(pipeline=pipeline, settings=AppSettings())
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], TaskStatus.REJECTED.value)
        self.assertEqual(payload["errors"][0]["stage"], "llm")
        self.assertEqual(
            payload["errors"][0]["message"],
            "LLM provider credential or configuration is invalid",
        )
        self.assertEqual(payload["errors"][0]["error_type"], PROVIDER_AUTH_ERROR)
        self.assertFalse(payload["errors"][0]["retryable"])
        self.assert_timing_trace(
            payload["timings"],
            [
                "canonicalize",
                "normalize",
                "retrieval",
                "formalize",
                "lean_check",
                "validation",
                "persistence",
            ],
        )
        stage_by_name = {
            stage["name"]: stage
            for stage in payload["timings"]["stages"]
        }
        self.assertFalse(stage_by_name["canonicalize"].get("skipped", False))
        self.assertTrue(stage_by_name["normalize"]["skipped"])
        self.assertTrue(stage_by_name["retrieval"]["skipped"])
        self.assertTrue(stage_by_name["formalize"]["skipped"])
        self.assertTrue(stage_by_name["lean_check"]["skipped"])
        self.assertTrue(stage_by_name["validation"]["skipped"])
        self.assertTrue(stage_by_name["persistence"]["skipped"])

    def test_provider_quota_failure_returns_structured_rejected_task(self) -> None:
        import asyncio

        asyncio.run(self._test_provider_quota_failure_returns_structured_rejected_task())

    async def _test_provider_quota_failure_returns_structured_rejected_task(self) -> None:
        class QuotaProvider:
            provider_name = "openai"
            model_name = "test-model"

            def complete(
                self,
                *,
                prompt_name: str,
                prompt: str,
                temperature: float,
                max_tokens: int,
            ) -> str:
                raise ClassifiedProviderError(
                    "DAILY_LIMIT_EXCEEDED: USAGE_LIMIT_EXCEEDED",
                    status_code=429,
                    code="DAILY_LIMIT_EXCEEDED",
                )

        pipeline = FormalizationPipeline(
            store=InMemoryTaskStore(),
            llm_client=LLMClient(QuotaProvider()),
            lean_checker=passing_lean_checker,
        )
        app = create_app(pipeline=pipeline, settings=AppSettings())
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], TaskStatus.REJECTED.value)
        self.assertEqual(payload["candidates"], [])
        self.assertIsNone(payload["lean_check_result"])
        self.assertIsNone(payload["validation_report"])
        [error] = payload["errors"]
        self.assertEqual(error["stage"], "llm")
        self.assertEqual(error["error_type"], PROVIDER_QUOTA_EXCEEDED)
        self.assertEqual(error["message"], "LLM provider quota or budget was exceeded")
        self.assertTrue(error["retryable"])
        self.assertEqual(error["details"]["provider_error_type"], PROVIDER_QUOTA_EXCEEDED)
        self.assertEqual(error["details"]["provider_status_code"], 429)
        self.assertEqual(error["details"]["provider_error_code"], "DAILY_LIMIT_EXCEEDED")
        stage_by_name = {
            stage["name"]: stage
            for stage in payload["timings"]["stages"]
        }
        self.assertFalse(stage_by_name["canonicalize"].get("skipped", False))
        self.assertTrue(stage_by_name["lean_check"]["skipped"])

    def test_provider_auth_timeout_network_and_bad_response_are_classified(self) -> None:
        import asyncio

        asyncio.run(self._test_provider_auth_timeout_network_and_bad_response_are_classified())

    async def _test_provider_auth_timeout_network_and_bad_response_are_classified(self) -> None:
        cases = [
            (
                ClassifiedProviderError(
                    "invalid_api_key",
                    status_code=401,
                    code="invalid_api_key",
                ),
                PROVIDER_AUTH_ERROR,
                False,
                "LLM provider credential or configuration is invalid",
            ),
            (
                TimeoutError("request timed out"),
                PROVIDER_TIMEOUT,
                True,
                "LLM provider request timed out",
            ),
            (
                ConnectionError("Temporary failure in name resolution"),
                PROVIDER_NETWORK_ERROR,
                True,
                "LLM provider network request failed",
            ),
        ]

        for raised_error, expected_type, retryable, message in cases:
            class FailingProvider:
                provider_name = "openai"
                model_name = "test-model"

                def complete(
                    self,
                    *,
                    prompt_name: str,
                    prompt: str,
                    temperature: float,
                    max_tokens: int,
                ) -> str:
                    raise raised_error

            pipeline = FormalizationPipeline(
                store=InMemoryTaskStore(),
                llm_client=LLMClient(FailingProvider()),
                lean_checker=passing_lean_checker,
            )
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.post(
                    "/formalize",
                    json={"problem": "The sum of the first n odd numbers is n squared."},
                )

            payload = response.json()
            error = payload["errors"][0]
            self.assertEqual(response.status_code, 200)
            self.assertEqual(payload["status"], TaskStatus.REJECTED.value)
            self.assertEqual(error["error_type"], expected_type)
            self.assertEqual(error["details"]["provider_error_type"], expected_type)
            self.assertEqual(error["retryable"], retryable)
            self.assertEqual(error["message"], message)

        provider = MockLLMProvider(responses={"canonicalizer": "not json"})
        client, _provider = build_test_client(provider=provider)

        async with client:
            response = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        payload = response.json()
        error = payload["errors"][0]
        self.assertEqual(payload["status"], TaskStatus.REJECTED.value)
        self.assertEqual(error["error_type"], PROVIDER_BAD_RESPONSE)
        self.assertEqual(error["details"]["provider_error_type"], PROVIDER_BAD_RESPONSE)
        self.assertFalse(error["retryable"])

    def test_max_candidates_above_hard_cap_returns_422(self) -> None:
        import asyncio

        asyncio.run(self._test_max_candidates_above_hard_cap_returns_422())

    async def _test_max_candidates_above_hard_cap_returns_422(self) -> None:
        client, provider = build_test_client()

        async with client:
            response = await client.post(
                "/formalize",
                json={
                    "problem": "The sum of the first n odd numbers is n squared.",
                    "max_candidates": 11,
                },
            )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(provider.calls, [])

    def test_bad_lean_candidate_is_rejected_with_error(self) -> None:
        import asyncio

        asyncio.run(self._test_bad_lean_candidate_is_rejected_with_error())

    async def _test_bad_lean_candidate_is_rejected_with_error(self) -> None:
        bad_lean = (
            "import Mathlib\n\n"
            "set_option autoImplicit false\n\n"
            "theorem bad_candidate : (1 : Nat) = (1 : Int) := by\n"
            "  sorry"
        )
        provider = MockLLMProvider(
            responses={
                "formalizer": {
                    "candidates": [
                        {
                            "theorem_name": "bad_candidate",
                            "lean_code": bad_lean,
                            "imports": ["Mathlib"],
                            "formalization_notes": [],
                            "possible_issues": ["Intentional type mismatch for test."],
                            "confidence": 0.5,
                        }
                    ]
                }
            }
        )
        client, _provider = build_test_client(
            provider=provider,
            lean_checker=failing_lean_checker,
        )

        async with client:
            response = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], TaskStatus.REJECTED.value)
        self.assertIsNone(payload["best_candidate"])
        self.assertFalse(payload["lean_check_result"]["passed"])
        self.assertEqual(payload["lean_check_result"]["classification"], "TYPE_MISMATCH")
        self.assertIn("No generated Lean candidate passed", payload["errors"][0]["message"])
        self.assertEqual(payload["validation_verdict"], "REJECTED")

    def assert_timing_trace(
        self,
        timings: dict,
        expected_stage_names: list[str],
    ) -> None:
        self.assertIsInstance(timings, dict)
        self.assertIsInstance(timings.get("total_ms"), Number)
        self.assertGreaterEqual(timings["total_ms"], 0)
        stages = timings.get("stages")
        self.assertIsInstance(stages, list)
        stage_names = [stage.get("name") for stage in stages]
        self.assertEqual(stage_names, expected_stage_names)
        for stage in stages:
            self.assertIsInstance(stage.get("duration_ms"), Number)
            self.assertGreaterEqual(stage["duration_ms"], 0)


if __name__ == "__main__":
    unittest.main()
