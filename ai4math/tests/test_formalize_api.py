from __future__ import annotations

import asyncio
from numbers import Number
import socket
import threading
import time
import unittest
from unittest.mock import patch

import httpx

from app.core.config import AppSettings
from app.core.formalization_context import build_formalization_context
from app.core.pipeline import FormalizationInput, FormalizationPipeline, InMemoryTaskStore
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
from app.llm.mock_provider import MockLLMProvider, MockLLMProviderCall
from app.main import create_app
from app.probability_examples import (
    POLYA_RANDOM_WALK_CANONICAL,
    POLYA_RANDOM_WALK_PROBLEM,
    polya_base_normalizer_response,
    polya_normalizer_response,
)


PASSING_TOPOLOGY_LEAN = """\
import Mathlib.Topology.Defs.Filter
import Mathlib.Topology.Separation.Hausdorff
import Mathlib.Data.Set.Basic
import Mathlib.Logic.Function.Basic

universe u v

set_option autoImplicit false

theorem compact_image_pass {X : Type u} {Y : Type v}
    [TopologicalSpace X] [CompactSpace X] [TopologicalSpace Y] [T2Space Y]
    (f : X -> Y) (hf : Continuous f) :
    IsCompact (Set.range f) := by
  sorry
"""

FAILING_TOPOLOGY_LEAN = """\
import Mathlib.Topology.Compactness.Compact
import Mathlib.Topology.Separation.Basic

set_option autoImplicit false

theorem compact_image_fail {X : Type u} {Y : Type v}
    [TopologicalSpace X] [CompactSpace X] [TopologicalSpace Y] [T2Space Y]
    (f : X -> Y) (hf : Continuous f) :
    IsCompact (Set.range f) := by
  sorry
"""

ODD_SUM_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem number_theory_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""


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


def syntax_error_lean_checker(lean_code: str) -> LeanCheckResult:
    return LeanCheckResult(
        status=LeanCheckStatus.SYNTAX_ERROR,
        passed=False,
        stdout="",
        stderr="Candidate.lean:5:10: error: syntax error",
        command=("lake", "env", "lean", "Candidate.lean"),
        timeout_seconds=30.0,
        returncode=1,
        elapsed_seconds=0.01,
        project_dir="/fake/lean/project",
        candidate_path="Candidate.lean",
        sanitized_code=lean_code,
        message=LeanCheckStatus.SYNTAX_ERROR.value,
    )


def timeout_lean_checker(lean_code: str) -> LeanCheckResult:
    return LeanCheckResult(
        status=LeanCheckStatus.TIMEOUT,
        passed=False,
        stdout="",
        stderr="Lean timed out",
        command=("lake", "env", "lean", "Candidate.lean"),
        timeout_seconds=30.0,
        returncode=None,
        elapsed_seconds=30.0,
        project_dir="/fake/lean/project",
        candidate_path="Candidate.lean",
        sanitized_code=lean_code,
        message=LeanCheckStatus.TIMEOUT.value,
    )


def nonzero_lean_checker(lean_code: str) -> LeanCheckResult:
    return LeanCheckResult(
        status=LeanCheckStatus.OTHER_ERROR,
        passed=False,
        stdout="",
        stderr="Lean exited nonzero",
        command=("lake", "env", "lean", "Candidate.lean"),
        timeout_seconds=30.0,
        returncode=2,
        elapsed_seconds=0.01,
        project_dir="/fake/lean/project",
        candidate_path="Candidate.lean",
        sanitized_code=lean_code,
        message=LeanCheckStatus.OTHER_ERROR.value,
    )


class RouteAwareProvider:
    provider_name = "openai"

    def __init__(self, *, model_name: str = "gpt-5.5") -> None:
        self.model_name = model_name
        self.calls: list[MockLLMProviderCall] = []

    def complete(
        self,
        *,
        prompt_name: str,
        prompt: str,
        temperature: float,
        max_tokens: int,
        response_format=None,
        provider_options=None,
    ) -> str:
        self.calls.append(
            MockLLMProviderCall(
                prompt_name=prompt_name,
                prompt=prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
                provider_options=provider_options,
            )
        )
        return MockLLMProvider().complete(
            prompt_name=prompt_name,
            prompt=prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            provider_options=provider_options,
        )


def lean_result_dict(
    *,
    passed: bool,
    status: LeanCheckStatus,
    lean_code: str,
) -> dict[str, object]:
    return {
        "status": status.value,
        "classification": status.value,
        "passed": passed,
        "stdout": "",
        "stderr": "" if passed else "unknown universe level `u`\nUnknown identifier `T2Space`",
        "sanitized_code": lean_code,
    }


def _seed_accepted_odd_sum_example(store: InMemoryTaskStore) -> str:
    task_id = "trusted-odd-sum-task"
    candidate_id = "trusted-odd-sum-candidate"
    store.create_task(
        {
            "task_id": task_id,
            "status": TaskStatus.HUMAN_REVIEW.value,
            "original_problem": "The sum of the first n odd numbers is n squared.",
            "language_hint": "en",
            "domain_hint": "number_theory",
            "max_candidates": 1,
            "canonical_english": (
                "For every natural number n, the sum of the first n odd numbers "
                "is n squared."
            ),
            "domain": "number_theory",
        }
    )
    store.save_normalized_intent(
        task_id,
        {
            "domain": "number_theory",
            "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
            "assumptions": [],
            "claim": "The sum of the first n odd numbers is n squared.",
            "formal_choices": ["Use Finset.range n"],
            "ambiguities": [],
            "confidence": 0.91,
        },
    )
    store.save_lean_candidate(
        task_id,
        {
            "candidate_id": candidate_id,
            "theorem_name": "number_theory_sum_first_n_odd_numbers",
            "lean_code": ODD_SUM_LEAN,
            "imports": ["Mathlib"],
            "formalization_notes": ["Human accepted odd-sum theorem."],
            "possible_issues": [],
            "confidence": 0.95,
        },
        {
            "generated_by": "test",
            "generation_model": "test",
            "generation_prompt_hash": "test",
            "generation_prompt_version": "test",
        },
    )
    store.save_validation_run(
        candidate_id,
        {
            "lean_typecheck_passed": True,
            "hard_gates_passed": True,
            "hidden_assumption_passed": True,
            "roundtrip_passed": True,
            "critic_passed": True,
            "small_test_passed": None,
            "retrieval_consistency_passed": None,
            "score": 0.95,
            "normalized_score": 0.95,
            "verdict": "HIGH_CONFIDENCE",
            "report": {
                "warnings": [],
                "lean_check_result": passing_lean_checker(ODD_SUM_LEAN).to_dict(),
            },
        },
    )
    store.accept_candidate(
        task_id=task_id,
        candidate_id=candidate_id,
        accepted_by="test-reviewer",
        task_status=TaskStatus.HUMAN_ACCEPTED.value,
    )
    return candidate_id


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


TERMINAL_STATUSES = {
    TaskStatus.HUMAN_REVIEW.value,
    TaskStatus.HUMAN_ACCEPTED.value,
    TaskStatus.REJECTED.value,
}


async def wait_for_terminal_task(
    client: httpx.AsyncClient,
    task_id: str,
    *,
    headers: dict[str, str] | None = None,
    timeout_seconds: float = 3.0,
    wait_for_queue_idle: bool = True,
) -> dict:
    stop_at = time.monotonic() + timeout_seconds
    last_payload: dict | None = None
    while time.monotonic() < stop_at:
        response = await client.get(f"/formalize/{task_id}", headers=headers)
        if response.status_code != 200:
            raise AssertionError(
                f"GET /formalize/{task_id} returned {response.status_code}: {response.text}"
            )
        last_payload = response.json()
        if last_payload["status"] in TERMINAL_STATUSES:
            queue = getattr(client._transport.app.state, "formalize_queue", None)
            if wait_for_queue_idle and queue is not None:
                await queue.wait_until_idle()
                response = await client.get(f"/formalize/{task_id}", headers=headers)
                if response.status_code != 200:
                    raise AssertionError(
                        f"GET /formalize/{task_id} returned {response.status_code}: {response.text}"
                    )
                last_payload = response.json()
            return last_payload
        await asyncio.sleep(0.01)
    raise AssertionError(f"Task {task_id} did not finish; last payload={last_payload}")


async def wait_for_threading_event(
    event: threading.Event,
    *,
    timeout_seconds: float = 1.0,
) -> bool:
    stop_at = time.monotonic() + timeout_seconds
    while time.monotonic() < stop_at:
        if event.is_set():
            return True
        await asyncio.sleep(0.01)
    return event.is_set()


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
    def test_formalization_context_builder_covers_domain_matrix_compactly(self) -> None:
        cases = [
            (
                "number_theory",
                "For every natural number n, n is equal to itself.",
                ["number_theory"],
                "Nat.Prime",
            ),
            (
                "number_theory",
                "For natural numbers x y z n with x,y,z >= 2 and n >= 3, x^n+y^n != z^n.",
                ["number_theory"],
                "Nat.Prime",
            ),
            (
                "graph_theory",
                "If every vertex of an undirected graph has degree at least two, then it contains a cycle.",
                ["graph_theory"],
                "SimpleGraph",
            ),
            (
                "topology",
                "The continuous image of a compact set is compact.",
                ["topology"],
                "IsCompact",
            ),
            (
                "group_theory",
                "Every group element multiplied by its inverse is the identity.",
                ["group_theory"],
                "Group",
            ),
            (
                "real_analysis",
                "A continuous real function on a compact interval is bounded.",
                ["real_analysis"],
                "Continuous",
            ),
            (
                "order_theory",
                "A monotone function preserves order.",
                ["order_theory"],
                "Monotone",
            ),
            (
                "set_theory",
                "The image of a subset under a function is a set.",
                ["set_theory"],
                "Set",
            ),
            (
                "list_theory",
                "The length of appending two lists is the sum of their lengths.",
                ["list_theory"],
                "List.length",
            ),
            (
                "combinatorics",
                "A finite set has cardinality equal to its Finset.card.",
                ["combinatorics"],
                "Finset.card",
            ),
            (
                "probability",
                "A random walk is recurrent with probability one.",
                ["probability", "random_walk"],
                "Measure",
            ),
        ]
        for domain, claim, tags, expected_hint in cases:
            with self.subTest(domain=domain, claim=claim[:30]):
                semantic_ir = {
                    "domain_tags": tags,
                    "conclusion": {"statement": claim},
                    "target_lean_shape_hints": ["Preserve the stated theorem shape."],
                }
                if domain == "list_theory":
                    semantic_ir["mathlib_hints"] = {
                        "imports": ["Mathlib.Data.List.Basic"],
                        "api_names": ["List.length", "List.append"],
                    }
                normalized = {
                    "domain": domain,
                    "variables": [],
                    "assumptions": [],
                    "claim": claim,
                    "formal_choices": [],
                    "ambiguities": [],
                    "semantic_ir": semantic_ir,
                }
                context = build_formalization_context(
                    original_problem=claim,
                    canonical_english=claim,
                    normalized_intent=normalized,
                    retrieved_candidates=[],
                    domain_hint=domain,
                )

                self.assertLess(len(str(context)), 2500)
                self.assertTrue(set(tags) & set(context["domain_tags"]))
                self.assertIn(expected_hint, str(context))
                self.assertIn("no True/False/vacuous conclusion", context["forbidden_patterns"])
                self.assertIn("preferred_statement_shapes", context)
                self.assertIn("validation_friendly_shapes", context)
                self.assertTrue(
                    any(
                        "canonical conclusion" in item
                        or "direct" in item
                        or "indirect encoding" in item
                        for item in (
                            context["preferred_statement_shapes"]
                            + context["validation_friendly_shapes"]
                        )
                    )
                )
                if "mathlib_hints" not in semantic_ir:
                    self.assertIn(expected_hint, context.get("candidate_api_hints", []))
                    self.assertNotIn(expected_hint, context.get("verified_api_hints", []))

    def test_post_formalize_returns_task_quickly_and_get_returns_best_candidate(self) -> None:
        asyncio.run(self._test_post_formalize_returns_task_id_and_best_candidate())

    async def _test_post_formalize_returns_task_id_and_best_candidate(self) -> None:
        client, _provider = build_test_client()

        async with client:
            started_at = time.monotonic()
            response = await client.post(
                "/formalize",
                json={
                    "problem": "前 n 个奇数之和等于 n 的平方。",
                    "language_hint": "zh",
                    "domain_hint": "number_theory",
                    "max_candidates": 1,
                },
            )
            elapsed = time.monotonic() - started_at
            payload = response.json()
            final_payload = await wait_for_terminal_task(client, payload["task_id"])

        self.assertEqual(response.status_code, 200)
        self.assertLess(elapsed, 0.5)
        self.assertTrue(payload["task_id"])
        self.assertIn(
            payload["status"],
            {TaskStatus.PENDING.value, TaskStatus.RUNNING.value},
        )
        self.assertIn(payload["queue_state"], {"QUEUED", "RUNNING"})
        self.assertIn("queue_summary", payload)
        self.assertIn("active_jobs", payload["queue_summary"])
        self.assertEqual(payload["runtime_config"]["formalize_max_concurrent"], 2)
        self.assertEqual(payload["runtime_config"]["formalize_queue_max_size"], 2)
        self.assertEqual(
            payload["runtime_config"]["lean_import_strategy"],
            "generated_with_mathlib_fallback",
        )
        self.assertTrue(payload["runtime_config"]["lean_fast_path_enabled"])
        self.assertEqual(payload["runtime_config"]["llm_bad_response_retries"], 1)
        self.assertFalse(payload["runtime_config"]["normalizer_llm_enrichment_enabled"])
        self.assertIsNone(payload["best_candidate"])
        self.assertEqual(final_payload["task_id"], payload["task_id"])
        self.assertEqual(final_payload["status"], TaskStatus.HUMAN_REVIEW.value)
        self.assertIn("natural number n", final_payload["canonical_english"])
        self.assertEqual(final_payload["normalized_intent"]["domain"], "number_theory")
        self.assertIn("semantic_ir", final_payload["normalized_intent"])
        self.assertEqual(
            final_payload["normalized_intent"]["semantic_ir"]["theorem_family"],
            "finite_sum_odd_numbers",
        )
        self.assertEqual(len(final_payload["candidates"]), 1)
        self.assertIsNotNone(final_payload["best_candidate"])
        self.assertIn("theorem ", final_payload["best_candidate"]["lean_code"])
        self.assertIn("(n : Nat)", final_payload["best_candidate"]["lean_code"])
        self.assertIn(
            "(Finset.range n).sum (fun k => 2 * k + 1)",
            final_payload["best_candidate"]["lean_code"],
        )
        self.assertNotIn("∑", final_payload["best_candidate"]["lean_code"])
        self.assertNotIn("ℕ", final_payload["best_candidate"]["lean_code"])
        self.assertTrue(final_payload["lean_check_result"]["passed"])
        self.assertEqual(final_payload["validation_verdict"], "HUMAN_REVIEW")
        self.assertGreaterEqual(final_payload["validation_score"], 0.75)
        self.assertIn("roundtrip", final_payload["validation_report"])
        formalizer_prompt = next(
            call.prompt for call in _provider.calls if call.prompt_name == "formalizer"
        )
        self.assertIn('"semantic_ir"', formalizer_prompt)
        self.assertIn('"formalization_context"', formalizer_prompt)
        self.assertIn('"domain_tags"', formalizer_prompt)
        self.assertIn('"number_theory"', formalizer_prompt)
        self.assertNotIn("SimpleSymmetricRandomWalk", formalizer_prompt)
        self.assertNotIn("returnsInfinitelyOften", formalizer_prompt)
        self.assertNotIn("HasGraphProperty : ... -> Prop", formalizer_prompt)
        self.assert_timing_trace(
            final_payload["timings"],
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

    def test_api_task_summary_candidate_detail_and_repository_summary_agree(self) -> None:
        asyncio.run(self._test_api_task_summary_candidate_detail_and_repository_summary_agree())

    async def _test_api_task_summary_candidate_detail_and_repository_summary_agree(self) -> None:
        client, _provider = build_test_client()

        async with client:
            created = await client.post(
                "/formalize",
                json={
                    "problem": "The sum of the first n odd numbers is n squared.",
                    "language_hint": "en",
                    "domain_hint": "number_theory",
                    "max_candidates": 1,
                },
            )
            post_payload = created.json()
            final_payload = await wait_for_terminal_task(client, post_payload["task_id"])
            get_payload = (
                await client.get(f"/formalize/{post_payload['task_id']}")
            ).json()
            candidate_id = get_payload["best_candidate"]["candidate_id"]
            detail = (await client.get(f"/candidates/{candidate_id}")).json()
            repository_record = client._transport.app.state.pipeline.store.get_task(
                post_payload["task_id"]
            )

        self.assertEqual(created.status_code, 200)
        assert repository_record is not None
        self.assertEqual(final_payload["task_id"], get_payload["task_id"])
        self.assertEqual(get_payload["best_candidate_id"], candidate_id)
        self.assertEqual(get_payload["best_candidate"]["candidate_id"], candidate_id)
        self.assertEqual(repository_record["best_candidate_id"], candidate_id)
        self.assertEqual(detail["candidate_id"], candidate_id)
        self.assertEqual(get_payload["validation_verdict"], detail["validation_verdict"])
        self.assertEqual(get_payload["validation_verdict"], repository_record["validation_verdict"])
        self.assertEqual(get_payload["validation_score"], detail["validation_score"])
        self.assertEqual(get_payload["validation_score"], repository_record["validation_score"])
        self.assertEqual(
            get_payload["lean_check_result"]["classification"],
            detail["lean_check_result"]["classification"],
        )
        self.assertEqual(
            get_payload["lean_check_result"]["classification"],
            repository_record["lean_check_result"]["classification"],
        )
        self.assertTrue(get_payload["lean_check_result"]["passed"])
        self.assertNotEqual(get_payload["validation_verdict"], "REJECTED")
        self.assertNotIn(
            "No generated Lean candidate passed semantic validation",
            str(get_payload.get("errors") or []),
        )
        self.assertNotIn(
            "No generated Lean candidate passed semantic validation",
            str(repository_record.get("errors") or []),
        )

    def test_get_formalize_returns_same_task(self) -> None:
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
            final_created = await wait_for_terminal_task(client, created["task_id"])

            response = await client.get(f"/formalize/{created['task_id']}")

        self.assertEqual(response.status_code, 200)
        fetched = response.json()
        self.assertEqual(fetched["task_id"], created["task_id"])
        self.assertEqual(fetched["best_candidate"], final_created["best_candidate"])

    def test_get_formalize_summary_uses_one_passing_best_candidate(self) -> None:
        asyncio.run(self._test_get_formalize_summary_uses_one_passing_best_candidate())

    async def _test_get_formalize_summary_uses_one_passing_best_candidate(self) -> None:
        pipeline = FormalizationPipeline(
            store=InMemoryTaskStore(),
            llm_client=LLMClient(MockLLMProvider()),
            lean_checker=passing_lean_checker,
        )
        task = pipeline.create_task(
            FormalizationInput(
                problem=(
                    "Every continuous function from a compact topological space "
                    "to a Hausdorff topological space has compact image."
                ),
                domain_hint="topology",
            ),
            status=TaskStatus.VALIDATED,
        )
        task.canonical_english = task.original_problem
        pipeline.persist_task(task)
        failed_candidate = {
            "candidate_id": "api-failed-topology-candidate",
            "theorem_name": "compact_image_fail",
            "lean_code": FAILING_TOPOLOGY_LEAN,
            "imports": [
                "Mathlib.Topology.Compactness.Compact",
                "Mathlib.Topology.Separation.Basic",
            ],
            "formalization_notes": [],
            "possible_issues": [],
            "confidence": 0.95,
        }
        passed_candidate = {
            "candidate_id": "api-passed-topology-candidate",
            "theorem_name": "compact_image_pass",
            "lean_code": PASSING_TOPOLOGY_LEAN,
            "imports": [
                "Mathlib.Topology.Defs.Filter",
                "Mathlib.Topology.Separation.Hausdorff",
                "Mathlib.Data.Set.Basic",
                "Mathlib.Logic.Function.Basic",
            ],
            "formalization_notes": [],
            "possible_issues": [],
            "confidence": 0.9,
        }
        pipeline.store.save_lean_candidate(task.task_id, failed_candidate)
        pipeline.store.save_lean_candidate(task.task_id, passed_candidate)
        pipeline.store.save_validation_run(
            failed_candidate["candidate_id"],
            {
                "validation_run_id": "api-failed-topology-run",
                "candidate_id": failed_candidate["candidate_id"],
                "lean_typecheck_passed": False,
                "hard_gates_passed": False,
                "hidden_assumption_passed": False,
                "roundtrip_passed": True,
                "critic_passed": True,
                "small_test_passed": None,
                "retrieval_consistency_passed": None,
                "score": 1.0,
                "normalized_score": 1.0,
                "verdict": "HIGH_CONFIDENCE",
                "report": {
                    "lean_check_result": lean_result_dict(
                        passed=False,
                        status=LeanCheckStatus.OTHER_ERROR,
                        lean_code=FAILING_TOPOLOGY_LEAN,
                    ),
                    "hard_gates": {
                        "passed": False,
                        "lean_typecheck_passed": False,
                    },
                    "scoring": {
                        "score": 1.0,
                        "normalized_score": 1.0,
                        "verdict": "HIGH_CONFIDENCE",
                    },
                },
            },
        )
        pipeline.store.save_validation_run(
            passed_candidate["candidate_id"],
            {
                "validation_run_id": "api-passed-topology-run",
                "candidate_id": passed_candidate["candidate_id"],
                "lean_typecheck_passed": True,
                "hard_gates_passed": True,
                "hidden_assumption_passed": True,
                "roundtrip_passed": True,
                "critic_passed": True,
                "small_test_passed": None,
                "retrieval_consistency_passed": None,
                "score": 1.0,
                "normalized_score": 1.0,
                "verdict": "HIGH_CONFIDENCE",
                "report": {
                    "lean_check_result": lean_result_dict(
                        passed=True,
                        status=LeanCheckStatus.PASS_WITH_SORRY,
                        lean_code=PASSING_TOPOLOGY_LEAN,
                    ),
                    "hard_gates": {
                        "passed": True,
                        "lean_typecheck_passed": True,
                    },
                    "hidden_assumption_check": {"passed": True},
                    "scoring": {
                        "score": 1.0,
                        "normalized_score": 1.0,
                        "verdict": "HIGH_CONFIDENCE",
                    },
                },
            },
        )
        pipeline.store.update_task(
            task.task_id,
            {
                "status": TaskStatus.REJECTED.value,
                "best_candidate_id": failed_candidate["candidate_id"],
                "errors": [
                    {
                        "stage": "validation",
                        "message": "No generated Lean candidate passed semantic validation",
                        "details": {
                            "best_attempt_candidate_id": failed_candidate["candidate_id"],
                            "best_attempt_validation_score": 1.0,
                            "best_attempt_validation_verdict": "REJECTED",
                        },
                        "retryable": False,
                    }
                ],
            },
        )

        app = create_app(pipeline=pipeline, settings=AppSettings())
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.get(f"/formalize/{task.task_id}")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], TaskStatus.HUMAN_REVIEW.value)
        self.assertEqual(
            payload["best_candidate"]["candidate_id"],
            passed_candidate["candidate_id"],
        )
        self.assertTrue(payload["lean_check_result"]["passed"])
        self.assertEqual(
            payload["lean_check_result"]["classification"],
            LeanCheckStatus.PASS_WITH_SORRY.value,
        )
        self.assertEqual(payload["validation_verdict"], "HIGH_CONFIDENCE")
        self.assertEqual(payload["validation_score"], 1.0)
        self.assertEqual(payload["errors"], [])
        failed_payload = next(
            candidate
            for candidate in payload["candidates"]
            if candidate["candidate_id"] == failed_candidate["candidate_id"]
        )
        self.assertEqual(failed_payload["validation_verdict"], "REJECTED")
        self.assertEqual(failed_payload["validation_score"], 0.0)
        self.assertEqual(
            failed_payload["validation_report"]["scoring"]["verdict"],
            "REJECTED",
        )
        self.assertEqual(
            failed_payload["validation_report"]["scoring"]["normalized_score"],
            0.0,
        )

    def test_live_formalize_does_not_call_base_normalizer_llm(self) -> None:
        asyncio.run(self._test_live_formalize_does_not_call_base_normalizer_llm())

    async def _test_live_formalize_does_not_call_base_normalizer_llm(self) -> None:
        class NormalizerForbiddenProvider(MockLLMProvider):
            def complete(self, **kwargs):  # type: ignore[no-untyped-def]
                if kwargs.get("prompt_name") == "normalizer":
                    raise AssertionError("live /formalize must not call normalizer")
                return super().complete(**kwargs)

        provider = NormalizerForbiddenProvider()
        client, _provider = build_test_client(provider=provider)

        async with client:
            response = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            payload = await wait_for_terminal_task(client, response.json()["task_id"])

        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(payload["status"], TaskStatus.REJECTED.value)
        self.assertNotIn("normalizer", [call.prompt_name for call in provider.calls])
        self.assertNotIn(
            "normalizer",
            [call["prompt_name"] for call in payload["llm_calls"]],
        )
        normalize_stage = next(
            stage for stage in payload["timings"]["stages"] if stage["name"] == "normalize"
        )
        self.assertEqual(normalize_stage["normalization_mode"], "deterministic")
        self.assertFalse(normalize_stage["llm_used"])
        self.assertTrue(normalize_stage["provider_call_skipped"])
        self.assertIn("semantic_ir", payload["normalized_intent"])
        self.assertIn(
            "deterministic_normalizer",
            str(payload["normalized_intent"].get("semantic_ir_warnings") or []),
        )

    def test_old_normalizer_response_without_semantic_ir_still_completes(self) -> None:
        asyncio.run(self._test_old_normalizer_response_without_semantic_ir_still_completes())

    async def _test_old_normalizer_response_without_semantic_ir_still_completes(self) -> None:
        provider = MockLLMProvider(
            responses={
                "normalizer": {
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                    "formal_choices": ["Use Finset.range n"],
                    "ambiguities": [],
                    "confidence": 0.88,
                }
            }
        )
        client, _provider = build_test_client(provider=provider)

        async with client:
            response = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            payload = await wait_for_terminal_task(client, response.json()["task_id"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["status"], TaskStatus.HUMAN_REVIEW.value)
        self.assertIn("semantic_ir", payload["normalized_intent"])
        self.assertNotIn("normalizer", [call.prompt_name for call in provider.calls])
        self.assertIsNotNone(payload["best_candidate"])

    def test_get_candidate_returns_candidate_with_validation(self) -> None:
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
            final_created = await wait_for_terminal_task(client, created["task_id"])
            candidate_id = final_created["best_candidate"]["candidate_id"]

            response = await client.get(f"/candidates/{candidate_id}")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["candidate_id"], candidate_id)
        self.assertEqual(payload["task_id"], final_created["task_id"])
        self.assertEqual(payload["validation_verdict"], "HUMAN_REVIEW")
        self.assertTrue(payload["validation_runs"])
        self.assertIn("lean_code", payload)

    def test_get_candidate_missing_returns_404(self) -> None:
        asyncio.run(self._test_get_candidate_missing_returns_404())

    async def _test_get_candidate_missing_returns_404(self) -> None:
        client, _provider = build_test_client()

        async with client:
            response = await client.get("/candidates/missing-candidate")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "Lean candidate not found")

    def test_mock_llm_is_used_without_network(self) -> None:
        asyncio.run(self._test_mock_llm_is_used_without_network())

    async def _test_mock_llm_is_used_without_network(self) -> None:
        client, provider = build_test_client()

        async with client:
            with patch.object(socket, "create_connection", side_effect=AssertionError("network used")):
                response = await client.post(
                    "/formalize",
                    json={"problem": "The sum of the first n odd numbers is n squared."},
                )
                payload = response.json()
                await wait_for_terminal_task(client, payload["task_id"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [call.prompt_name for call in provider.calls],
            [
                "canonicalizer",
                "formalizer",
                "backtranslator",
                "critic",
            ],
        )

    def test_normalizer_probability_enrichment_dispatches_only_for_probability(self) -> None:
        asyncio.run(
            self._test_normalizer_probability_enrichment_dispatches_only_for_probability()
        )

    async def _test_normalizer_probability_enrichment_dispatches_only_for_probability(self) -> None:
        number_client, number_provider = build_test_client()
        async with number_client:
            response = await number_client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            number_payload = await wait_for_terminal_task(
                number_client,
                response.json()["task_id"],
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn("semantic_ir", number_payload["normalized_intent"])
        self.assertEqual(
            [call.prompt_name for call in number_provider.calls],
            [
                "canonicalizer",
                "formalizer",
                "backtranslator",
                "critic",
            ],
        )
        self.assertNotIn(
            "normalize_enrichment",
            [stage["name"] for stage in number_payload["timings"]["stages"]],
        )
        number_normalize_stage = next(
            stage
            for stage in number_payload["timings"]["stages"]
            if stage["name"] == "normalize"
        )
        self.assertEqual(
            number_normalize_stage["normalization_policy"]["decision"],
            "base_only",
        )
        self.assertFalse(number_normalize_stage["whether_enrichment_required"])
        self.assertFalse(number_normalize_stage["llm_used"])
        self.assertTrue(number_normalize_stage["provider_call_skipped"])

        probability_provider = MockLLMProvider(
            responses={
                "canonicalizer": {
                    "language": "en",
                    "canonical_english": POLYA_RANDOM_WALK_CANONICAL,
                    "ambiguities": [],
                    "confidence": 0.9,
                },
                "normalizer": polya_base_normalizer_response(),
                "normalizer_probability": polya_normalizer_response(),
            }
        )
        probability_client, _provider = build_test_client(provider=probability_provider)
        async with probability_client:
            response = await probability_client.post(
                "/formalize",
                json={
                    "problem": POLYA_RANDOM_WALK_PROBLEM,
                    "domain_hint": "probability",
                    "max_candidates": 1,
                },
            )
            probability_payload = await wait_for_terminal_task(
                probability_client,
                response.json()["task_id"],
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [call.prompt_name for call in probability_provider.calls[:4]],
            [
                "canonicalizer",
                "formalizer",
                "backtranslator",
                "critic",
            ],
        )
        self.assertNotIn("normalizer", [call.prompt_name for call in probability_provider.calls])
        self.assertNotIn(
            "normalizer_probability",
            [call.prompt_name for call in probability_provider.calls],
        )
        self.assertNotIn(
            "normalize_enrichment",
            [stage["name"] for stage in probability_payload["timings"]["stages"]],
        )
        probability_stage_by_name = {
            stage["name"]: stage
            for stage in probability_payload["timings"]["stages"]
        }
        self.assertEqual(
            probability_stage_by_name["normalize"]["normalization_policy"]["decision"],
            "probability_enrichment",
        )
        self.assertTrue(
            probability_stage_by_name["normalize"]["whether_enrichment_required"]
        )
        self.assertTrue(probability_stage_by_name["normalize"]["enrichment_skipped"])
        self.assertEqual(
            probability_stage_by_name["normalize"]["enrichment_skip_reason"],
            "live_normalizer_llm_enrichment_disabled",
        )
        semantic_ir = probability_payload["normalized_intent"]["semantic_ir"]
        self.assertIsNone(semantic_ir.get("probability_ir"))
        self.assertIn("probability", semantic_ir["domain_tags"])
        self.assertNotEqual(probability_payload["validation_verdict"], "HIGH_CONFIDENCE")

    def test_probability_enrichment_timeout_is_warning_not_generic_normalize_failure(self) -> None:
        asyncio.run(
            self._test_probability_enrichment_timeout_is_warning_not_generic_normalize_failure()
        )

    async def _test_probability_enrichment_timeout_is_warning_not_generic_normalize_failure(self) -> None:
        class ProbabilityEnrichmentTimeoutProvider(MockLLMProvider):
            def complete(self, **kwargs):  # type: ignore[no-untyped-def]
                if kwargs.get("prompt_name") == "normalizer_probability":
                    self.calls.append(
                        MockLLMProviderCall(
                            prompt_name=kwargs["prompt_name"],
                            prompt=kwargs["prompt"],
                            temperature=kwargs["temperature"],
                            max_tokens=kwargs["max_tokens"],
                            response_format=kwargs.get("response_format"),
                        )
                    )
                    raise TimeoutError("provider timeout during probability enrichment")
                return super().complete(**kwargs)

        provider = ProbabilityEnrichmentTimeoutProvider(
            responses={
                "canonicalizer": {
                    "language": "en",
                    "canonical_english": POLYA_RANDOM_WALK_CANONICAL,
                    "ambiguities": [],
                    "confidence": 0.9,
                },
                "normalizer": polya_base_normalizer_response(),
                "critic": {
                    "label": "PASS",
                    "score": 0.98,
                    "issues": [],
                    "reasoning": "The candidate appears to match.",
                    "confidence": 0.98,
                },
            }
        )
        client, _provider = build_test_client(provider=provider)

        async with client:
            response = await client.post(
                "/formalize",
                json={
                    "problem": POLYA_RANDOM_WALK_PROBLEM,
                    "domain_hint": "probability",
                    "max_candidates": 1,
                },
            )
            payload = await wait_for_terminal_task(
                client,
                response.json()["task_id"],
            )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("normalizer_probability", [call.prompt_name for call in provider.calls])
        self.assertNotIn(
            "normalizer_probability",
            [call["prompt_name"] for call in payload["llm_calls"]],
        )
        enrichment_errors = [
            error
            for error in payload["errors"]
            if error["stage"] == "normalizer_probability_enrichment"
        ]
        self.assertEqual(enrichment_errors, [])
        self.assertNotEqual(payload["validation_verdict"], "HIGH_CONFIDENCE")
        self.assertIn(
            "deterministic_normalizer",
            str(payload["normalized_intent"].get("semantic_ir_warnings") or []),
        )
        stage_by_name = {
            stage["name"]: stage
            for stage in payload["timings"]["stages"]
        }
        self.assertNotIn("normalize_enrichment", stage_by_name)
        self.assertEqual(
            stage_by_name["normalize"]["enrichment_skip_reason"],
            "live_normalizer_llm_enrichment_disabled",
        )

    def test_provider_failure_returns_rejected_task_not_500(self) -> None:
        asyncio.run(self._test_provider_failure_returns_rejected_task_not_500())

    def test_base_normalizer_timeout_is_not_called_on_default_path(self) -> None:
        asyncio.run(
            self._test_base_normalizer_timeout_is_not_called_on_default_path()
        )

    async def _test_base_normalizer_timeout_is_not_called_on_default_path(self) -> None:
        class NormalizerTimeoutProvider(MockLLMProvider):
            def complete(self, **kwargs):  # type: ignore[no-untyped-def]
                if kwargs.get("prompt_name") == "normalizer":
                    raise AssertionError("normalizer should not be called")
                return super().complete(**kwargs)

        provider = NormalizerTimeoutProvider()
        pipeline = FormalizationPipeline(
            store=InMemoryTaskStore(),
            llm_client=LLMClient(
                provider,
                provider_retries=2,
                bad_response_retries=0,
                retry_backoff_seconds=0.0,
            ),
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
            payload = await wait_for_terminal_task(client, response.json()["task_id"])

        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(payload["status"], TaskStatus.REJECTED.value)
        self.assertGreaterEqual(
            len(provider.calls),
            2,
            [call.prompt_name for call in provider.calls],
        )
        self.assertEqual(
            [call.prompt_name for call in provider.calls[:2]],
            ["canonicalizer", "formalizer"],
        )
        self.assertNotIn("normalizer", [call.prompt_name for call in provider.calls])
        normalize_errors = [
            error for error in payload["errors"] if error["stage"] == "normalize"
        ]
        self.assertEqual(normalize_errors, [])
        self.assertIn("normalized_intent", payload)
        self.assertGreater(payload["normalized_intent"]["confidence"], 0.0)
        self.assertIn(
            "deterministic_normalizer",
            str(payload["normalized_intent"].get("semantic_ir_warnings") or []),
        )
        self.assertFalse(payload["normalized_intent"]["normalization"]["llm_used"])
        self.assertIn("semantic_ir", payload["normalized_intent"])
        self.assertTrue(
            payload["normalized_intent"]["semantic_ir"]["validation_expectations"][
                "requires_human_ambiguity_resolution"
            ]
        )
        self.assertTrue(payload["retrieved_candidates"] is not None)
        self.assertGreaterEqual(len(payload["candidates"]), 1)
        self.assertTrue(payload["lean_check_result"]["passed"])
        self.assertIn("validation_report", payload)
        self.assertIsNotNone(payload["validation_verdict"])
        self.assertNotEqual(payload["validation_verdict"], "HIGH_CONFIDENCE")
        self.assertNotIn(
            "normalizer",
            [call["prompt_name"] for call in payload["llm_calls"]],
        )
        stage_by_name = {
            stage["name"]: stage
            for stage in payload["timings"]["stages"]
        }
        self.assertNotIn("error_type", stage_by_name["normalize"])
        self.assertFalse(stage_by_name["normalize"]["llm_used"])
        self.assertTrue(stage_by_name["normalize"]["provider_call_skipped"])
        self.assertFalse(stage_by_name["retrieval"].get("skipped", False))
        self.assertFalse(stage_by_name["formalize"].get("skipped", False))
        self.assertFalse(stage_by_name["lean_check"].get("skipped", False))
        self.assertFalse(stage_by_name["validation"].get("skipped", False))

    def test_fermat_input_default_normalize_has_no_provider_timeout(self) -> None:
        asyncio.run(self._test_fermat_input_default_normalize_has_no_provider_timeout())

    async def _test_fermat_input_default_normalize_has_no_provider_timeout(self) -> None:
        class NormalizerForbiddenProvider(MockLLMProvider):
            def complete(self, **kwargs):  # type: ignore[no-untyped-def]
                if kwargs.get("prompt_name") == "normalizer":
                    raise AssertionError("normalizer should not be called")
                return super().complete(**kwargs)

        provider = NormalizerForbiddenProvider(
            responses={
                "canonicalizer": {
                    "language": "zh",
                    "canonical_english": (
                        "For natural numbers x, y, z, and n, if x, y, and z "
                        "are at least 2 and n is at least 3, then there do not "
                        "exist x^n + y^n = z^n."
                    ),
                    "ambiguities": [],
                    "confidence": 0.9,
                }
            }
        )
        client, _provider = build_test_client(provider=provider)

        async with client:
            response = await client.post(
                "/formalize",
                json={
                    "problem": "对于xyzn四个自然数，如果满足x，y，z三个数大于等于2，n大于等于3，则不存在x^n+y^n=z^n",
                    "domain_hint": "number_theory",
                },
            )
            payload = await wait_for_terminal_task(client, response.json()["task_id"])

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("normalizer", [call.prompt_name for call in provider.calls])
        self.assertNotIn(
            "normalizer",
            [call["prompt_name"] for call in payload["llm_calls"]],
        )
        normalize_stage = next(
            stage for stage in payload["timings"]["stages"] if stage["name"] == "normalize"
        )
        self.assertEqual(normalize_stage["normalization_mode"], "deterministic")
        self.assertNotIn("error_type", normalize_stage)
        self.assertFalse(any(error.get("error_type") == PROVIDER_TIMEOUT for error in payload["errors"]))
        self.assertEqual(payload["normalized_intent"]["domain"], "number_theory")
        assumptions = payload["normalized_intent"]["assumptions"]
        self.assertIn("x >= 2", assumptions)
        self.assertIn("n >= 3", assumptions)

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
            queued_payload = response.json()
            payload = await wait_for_terminal_task(client, queued_payload["task_id"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["status"], TaskStatus.REJECTED.value)
        self.assertEqual(payload["errors"][0]["stage"], "canonicalize")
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
            queued_payload = response.json()
            payload = await wait_for_terminal_task(client, queued_payload["task_id"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["status"], TaskStatus.REJECTED.value)
        self.assertEqual(payload["candidates"], [])
        self.assertIsNone(payload["lean_check_result"])
        self.assertIsNone(payload["validation_report"])
        [error] = payload["errors"]
        self.assertEqual(error["stage"], "canonicalize")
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
                queued_payload = response.json()
                payload = await wait_for_terminal_task(client, queued_payload["task_id"])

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
            queued_payload = response.json()
            payload = await wait_for_terminal_task(client, queued_payload["task_id"])

        error = payload["errors"][0]
        self.assertEqual(payload["status"], TaskStatus.REJECTED.value)
        self.assertEqual(error["error_type"], "response_parse_error")
        self.assertEqual(error["details"]["provider_error_type"], PROVIDER_BAD_RESPONSE)
        self.assertEqual(error["details"]["llm_bad_response_retry_count"], 1)
        self.assertEqual(error["details"]["llm_attempt_count"], 2)
        self.assertFalse(error["retryable"])

    def test_formalizer_timeout_includes_diagnostics_metadata(self) -> None:
        asyncio.run(self._test_formalizer_timeout_includes_diagnostics_metadata())

    async def _test_formalizer_timeout_includes_diagnostics_metadata(self) -> None:
        class FormalizerTimeoutProvider(MockLLMProvider):
            def complete(self, **kwargs):  # type: ignore[no-untyped-def]
                if kwargs.get("prompt_name") == "formalizer":
                    self.calls.append(
                        MockLLMProviderCall(
                            prompt_name=kwargs["prompt_name"],
                            prompt=kwargs["prompt"],
                            temperature=kwargs["temperature"],
                            max_tokens=kwargs["max_tokens"],
                            response_format=kwargs.get("response_format"),
                        )
                    )
                    raise TimeoutError("formalizer provider timed out")
                return super().complete(**kwargs)

        provider = FormalizerTimeoutProvider()
        client, _provider = build_test_client(provider=provider)

        async with client:
            response = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            payload = await wait_for_terminal_task(client, response.json()["task_id"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["status"], TaskStatus.REJECTED.value)
        self.assertEqual(
            [call.prompt_name for call in provider.calls[:2]],
            ["canonicalizer", "formalizer"],
        )
        formalizer_call = next(
            call for call in provider.calls if call.prompt_name == "formalizer"
        )
        self.assertIsNone(formalizer_call.response_format)
        error = payload["errors"][0]
        self.assertEqual(error["error_type"], PROVIDER_TIMEOUT)
        details = error["details"]
        self.assertEqual(details["provider_error_type"], PROVIDER_TIMEOUT)
        self.assertEqual(error["stage"], "formalize")
        self.assertEqual(details["request_prompt_name"], "formalizer")
        self.assertFalse(details["request_response_format_enabled"])
        for key in (
            "attempt_count",
            "provider_retry_count",
            "bad_response_retry_count",
            "elapsed_ms",
            "request_model",
            "request_response_format_enabled",
            "request_input_chars",
            "request_rendered_prompt_chars",
        ):
            self.assertIn(key, details)
        self.assertEqual(details["provider_retry_count"], 0)
        self.assertEqual(details["attempt_count"], 1)
        diagnostics = details["formalizer_diagnostics"]
        for key in (
            "provider",
            "model",
            "base_url_configured",
            "prompt_name",
            "prompt_version",
            "prompt_hash",
            "input_chars",
            "rendered_prompt_chars",
            "max_tokens",
            "response_format_enabled",
            "retrieved_context_chars",
            "normalized_intent_chars",
            "formalization_context_chars",
            "formalization_context_domain_tags",
            "elapsed_ms",
            "error_type",
            "attempt_count",
            "provider_retry_count",
            "bad_response_retry_count",
        ):
            self.assertIn(key, diagnostics)
        self.assertEqual(diagnostics["prompt_name"], "formalizer")
        self.assertFalse(diagnostics["response_format_enabled"])
        self.assertEqual(diagnostics["error_type"], PROVIDER_TIMEOUT)
        self.assertEqual(diagnostics["attempt_count"], 1)
        self.assertEqual(diagnostics["provider_retry_count"], 0)
        stage_by_name = {
            stage["name"]: stage
            for stage in payload["timings"]["stages"]
        }
        self.assertIn("lean_check", stage_by_name)
        self.assertIn("validation", stage_by_name)
        self.assertIn("persistence", stage_by_name)
        formalize_stage = stage_by_name["formalize"]
        self.assertEqual(formalize_stage["error_type"], PROVIDER_TIMEOUT)
        self.assertEqual(formalize_stage["prompt_name"], "formalizer")
        self.assertIn("formalizer_input_chars", formalize_stage)
        self.assertIn("formalizer_prompt_chars", formalize_stage)
        self.assertIn("formalization_context_chars", formalize_stage)
        self.assertFalse(formalize_stage["response_format_enabled"])
        self.assertTrue(formalize_stage["formalizer_continuation_used"])
        self.assertEqual(
            formalize_stage["formalizer_continuation_strategy"],
            "no_candidate_source",
        )
        self.assertEqual(
            formalize_stage["formalizer_continuation_candidate_count"],
            0,
        )
        self.assertEqual(stage_by_name["lean_check"]["candidate_count"], 0)
        self.assertEqual(stage_by_name["validation"]["candidate_count"], 0)
        self.assertFalse(stage_by_name["lean_check"].get("skipped", False))
        self.assertFalse(stage_by_name["validation"].get("skipped", False))
        self.assertNotIn(
            "formalizer",
            [call["prompt_name"] for call in payload["llm_calls"]],
        )
        self.assertTrue(
            any(error["stage"] == "lean_check" for error in payload["errors"])
        )

    def test_formalizer_timeout_can_continue_with_trusted_retrieval_candidate(self) -> None:
        class FormalizerTimeoutProvider(MockLLMProvider):
            def complete(self, **kwargs):  # type: ignore[no-untyped-def]
                if kwargs.get("prompt_name") == "formalizer":
                    self.calls.append(
                        MockLLMProviderCall(
                            prompt_name=kwargs["prompt_name"],
                            prompt=kwargs["prompt"],
                            temperature=kwargs["temperature"],
                            max_tokens=kwargs["max_tokens"],
                            response_format=kwargs.get("response_format"),
                        )
                    )
                    raise TimeoutError("formalizer provider timed out")
                return super().complete(**kwargs)

        store = InMemoryTaskStore()
        _seed_accepted_odd_sum_example(store)
        provider = FormalizerTimeoutProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "For every natural number n, the sum of the first n "
                        "odd numbers is n squared."
                    ),
                    "variables": ["n : Nat"],
                    "assumptions": [],
                    "claim": "The first n odd numbers sum to n squared.",
                    "ambiguities": [],
                    "confidence": 1.0,
                },
                "critic": {
                    "label": "PASS",
                    "score": 1.0,
                    "issues": [],
                    "reasoning": "The Lean statement preserves the odd-sum identity.",
                    "confidence": 1.0,
                },
            }
        )
        pipeline = FormalizationPipeline(
            store=store,
            llm_client=LLMClient(provider),
            lean_checker=passing_lean_checker,
        )

        task = pipeline.run(
            FormalizationInput(
                problem="The sum of the first n odd numbers is n squared.",
                domain_hint="number_theory",
                max_candidates=1,
            )
        )

        self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
        self.assertEqual(len(task.candidates), 1)
        self.assertEqual(
            task.candidates[0].generated_by,
            "trusted_db:formalizer_failure_continuation",
        )
        self.assertIn(
            "trusted_retrieval_continuation_requires_human_review",
            task.candidates[0].possible_issues,
        )
        self.assertEqual(task.validation_verdict, "HUMAN_REVIEW")
        self.assertLess(task.validation_score or 0.0, 0.88)
        self.assertTrue(
            any(error["stage"] == "formalize" for error in task.errors)
        )
        stage_by_name = {
            stage["name"]: stage
            for stage in task.timings["stages"]
        }
        self.assertEqual(
            stage_by_name["formalize"]["formalizer_continuation_strategy"],
            "trusted_db_candidate",
        )
        self.assertEqual(
            stage_by_name["formalize"]["formalizer_continuation_candidate_count"],
            1,
        )
        self.assertEqual(stage_by_name["lean_check"]["candidate_count"], 1)
        self.assertEqual(stage_by_name["validation"]["candidate_count"], 1)
        self.assertNotIn(
            "formalizer",
            [call["prompt_name"] for call in task.llm_calls],
        )

    def test_formalizer_uses_gpt55_request_shaping_without_model_route(self) -> None:
        settings = AppSettings(
            llm_provider="openai",
            openai_api_key="unit-test-token",
            openai_model="gpt-5.5",
            formalizer_reasoning_effort="low",
            formalizer_max_tokens=1024,
        )
        provider = RouteAwareProvider(model_name="gpt-5.5")
        pipeline = FormalizationPipeline(
            store=InMemoryTaskStore(),
            llm_client=LLMClient(provider, retry_backoff_seconds=0.0),
            lean_checker=passing_lean_checker,
            settings=settings,
        )

        task = pipeline.run(
            FormalizationInput(
                problem="The sum of the first n odd numbers is n squared.",
                domain_hint="number_theory",
                max_candidates=1,
            )
        )

        self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
        self.assertEqual(len(task.candidates), 1)
        provider_formalizer_calls = [
            call for call in provider.calls if call.prompt_name == "formalizer"
        ]
        self.assertEqual(len(provider_formalizer_calls), 1)
        self.assertEqual(provider_formalizer_calls[0].max_tokens, 1024)
        self.assertEqual(
            provider_formalizer_calls[0].provider_options,
            {"reasoning_effort": "low"},
        )
        self.assertIn('"max_candidates": 1', provider_formalizer_calls[0].prompt)
        formalizer_calls = [
            call for call in task.llm_calls if call.get("prompt_name") == "formalizer"
        ]
        self.assertEqual(len(formalizer_calls), 1)
        self.assertEqual(formalizer_calls[0]["model"], "gpt-5.5")
        self.assertEqual(formalizer_calls[0]["request_model"], "gpt-5.5")
        self.assertEqual(formalizer_calls[0]["request_max_tokens"], 1024)
        self.assertEqual(formalizer_calls[0]["request_reasoning_effort"], "low")
        self.assertEqual(
            formalizer_calls[0]["request_provider_options"],
            {"reasoning_effort": "low"},
        )
        route_key = "formalizer_" + "route"
        self.assertNotIn(route_key, formalizer_calls[0])
        self.assertNotIn(route_key + "_failures", formalizer_calls[0])
        stage_by_name = {
            stage["name"]: stage
            for stage in task.timings["stages"]
        }
        formalize_stage = stage_by_name["formalize"]
        self.assertEqual(
            formalize_stage["formalizer_provider_options"],
            {"reasoning_effort": "low"},
        )
        self.assertEqual(formalize_stage["request_reasoning_effort"], "low")
        self.assertEqual(formalize_stage["request_max_tokens"], 1024)
        self.assertNotIn(route_key, formalize_stage)
        self.assertNotIn(route_key + "_failures", formalize_stage)
        self.assertEqual(stage_by_name["lean_check"]["candidate_count"], 1)
        self.assertEqual(stage_by_name["validation"]["candidate_count"], 1)
        self.assertEqual(task.validation_verdict, "HUMAN_REVIEW")

    def test_task_llm_and_timing_metadata_are_compact_and_sanitized(self) -> None:
        asyncio.run(self._test_task_llm_and_timing_metadata_are_compact_and_sanitized())

    async def _test_task_llm_and_timing_metadata_are_compact_and_sanitized(self) -> None:
        secret_problem = "Do not leak sk-test-secret: the sum of odd numbers is n squared."
        provider = MockLLMProvider()
        client, _provider = build_test_client(provider=provider)

        async with client:
            response = await client.post(
                "/formalize",
                json={"problem": secret_problem, "max_candidates": 1},
            )
            payload = await wait_for_terminal_task(
                client,
                response.json()["task_id"],
            )

        self.assertEqual(response.status_code, 200)
        self.assertGreaterEqual(len(payload["llm_calls"]), 2)
        self.assertNotIn(
            "normalizer",
            [call["prompt_name"] for call in payload["llm_calls"]],
        )
        serialized_llm_calls = str(payload["llm_calls"])
        serialized_timings = str(payload["timings"])
        for forbidden in (
            "parsed_response",
            "Return JSON",
            "sk-test-secret",
            secret_problem,
            "natural_language",
        ):
            self.assertNotIn(forbidden, serialized_llm_calls)
            self.assertNotIn(forbidden, serialized_timings)
        for call in payload["llm_calls"]:
            self.assertIn("provider", call)
            self.assertIn("model", call)
            self.assertIn("prompt_name", call)
            self.assertIn("attempt_count", call)
            self.assertIn("retry_count", call)
            self.assertIn("request_model", call)
            self.assertIn("request_prompt_name", call)
            self.assertIn("request_prompt_version", call)
            self.assertIn("request_response_format_enabled", call)
            self.assertIn("raw_response_prefix", call)
            self.assertNotIn("raw_response", call)
            self.assertNotIn("parsed_response", call)
        stage_by_name = {
            stage["name"]: stage
            for stage in payload["timings"]["stages"]
        }
        self.assertEqual(stage_by_name["canonicalize"]["prompt_name"], "canonicalizer")
        self.assertEqual(stage_by_name["formalize"]["prompt_name"], "formalizer")
        self.assertIn("formalizer_prompt_chars", stage_by_name["formalize"])
        self.assertIn("formalizer_input_chars", stage_by_name["formalize"])
        self.assertIn("retrieved_context_chars", stage_by_name["formalize"])
        self.assertIn("normalized_intent_chars", stage_by_name["formalize"])
        self.assertIn("formalization_context_chars", stage_by_name["formalize"])
        self.assertFalse(stage_by_name["formalize"]["response_format_enabled"])
        self.assertEqual(stage_by_name["formalize"]["candidate_count_requested"], 1)
        self.assertIn(
            "number_theory",
            stage_by_name["formalize"]["formalization_context_domain_tags"],
        )
        self.assertLess(stage_by_name["formalize"]["formalizer_prompt_chars"], 7000)
        self.assertIn("attempt_count", stage_by_name["lean_check"])
        self.assertIn("cache_hit_count", stage_by_name["validation"])

    def test_duplicate_candidates_reuse_lean_and_validation_cache(self) -> None:
        asyncio.run(self._test_duplicate_candidates_reuse_lean_and_validation_cache())

    async def _test_duplicate_candidates_reuse_lean_and_validation_cache(self) -> None:
        lean_code = (
            "import Mathlib\n\n"
            "set_option autoImplicit false\n\n"
            "theorem duplicate_sum_first_n_odd_numbers (n : Nat) :\n"
            "    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by\n"
            "  sorry"
        )
        provider = MockLLMProvider(
            responses={
                "formalizer": {
                    "candidates": [
                        {
                            "theorem_name": "duplicate_sum_first_n_odd_numbers_a",
                            "lean_code": lean_code,
                            "imports": ["Mathlib"],
                            "formalization_notes": [],
                            "possible_issues": [],
                            "confidence": 0.8,
                        },
                        {
                            "theorem_name": "duplicate_sum_first_n_odd_numbers_b",
                            "lean_code": lean_code,
                            "imports": ["Mathlib"],
                            "formalization_notes": [],
                            "possible_issues": [],
                            "confidence": 0.8,
                        },
                    ]
                }
            }
        )
        lean_call_count = 0

        def counting_lean_checker(code: str) -> LeanCheckResult:
            nonlocal lean_call_count
            lean_call_count += 1
            return passing_lean_checker(code)

        client, _provider = build_test_client(
            provider=provider,
            lean_checker=counting_lean_checker,
        )

        async with client:
            response = await client.post(
                "/formalize",
                json={
                    "problem": "The sum of the first n odd numbers is n squared.",
                    "max_candidates": 2,
                },
            )
            payload = await wait_for_terminal_task(
                client,
                response.json()["task_id"],
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(lean_call_count, 1)
        stage_by_name = {
            stage["name"]: stage
            for stage in payload["timings"]["stages"]
        }
        self.assertEqual(stage_by_name["lean_check"]["attempt_count"], 1)
        self.assertEqual(stage_by_name["lean_check"]["cache_hit_count"], 1)
        self.assertEqual(stage_by_name["validation"]["attempt_count"], 1)
        self.assertEqual(stage_by_name["validation"]["cache_hit_count"], 1)
        self.assertEqual(
            [call.prompt_name for call in provider.calls],
            [
                "canonicalizer",
                "formalizer",
                "backtranslator",
                "critic",
            ],
        )

    def test_max_candidates_above_hard_cap_returns_422(self) -> None:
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

    def test_get_formalize_missing_task_returns_404(self) -> None:
        asyncio.run(self._test_get_formalize_missing_task_returns_404())

    async def _test_get_formalize_missing_task_returns_404(self) -> None:
        client, _provider = build_test_client()

        async with client:
            response = await client.get("/formalize/missing-task")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "Formalization task not found")

    def test_health_responds_while_formalize_worker_is_running(self) -> None:
        asyncio.run(self._test_health_responds_while_formalize_worker_is_running())

    async def _test_health_responds_while_formalize_worker_is_running(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def slow_lean_checker(lean_code: str) -> LeanCheckResult:
            started.set()
            release.wait(timeout=2.0)
            return passing_lean_checker(lean_code)

        client, _provider = build_test_client(lean_checker=slow_lean_checker)

        async with client:
            created = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            self.assertEqual(created.status_code, 200)
            self.assertTrue(await wait_for_threading_event(started))

            health = await client.get("/health")

            release.set()
            final_payload = await wait_for_terminal_task(
                client,
                created.json()["task_id"],
            )

        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json(), {"status": "ok"})
        self.assertEqual(final_payload["status"], TaskStatus.HUMAN_REVIEW.value)

    def test_queue_full_returns_503_without_starting_rejected_work(self) -> None:
        asyncio.run(self._test_queue_full_returns_503_without_starting_rejected_work())

    async def _test_queue_full_returns_503_without_starting_rejected_work(self) -> None:
        started = threading.Event()
        release = threading.Event()
        lean_calls = 0
        lean_lock = threading.Lock()

        def slow_lean_checker(lean_code: str) -> LeanCheckResult:
            nonlocal lean_calls
            with lean_lock:
                lean_calls += 1
                call_number = lean_calls
            started.set()
            if call_number == 1:
                release.wait(timeout=2.0)
            return passing_lean_checker(lean_code)

        client, _provider = build_test_client(
            lean_checker=slow_lean_checker,
            settings=AppSettings(
                formalize_max_concurrent=1,
                formalize_queue_max_size=1,
            ),
        )

        async with client:
            first = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            self.assertEqual(first.status_code, 200)
            self.assertTrue(await wait_for_threading_event(started))

            second = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            third = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )

            self.assertEqual(second.status_code, 200)
            self.assertEqual(third.status_code, 503)
            self.assertEqual(
                third.json()["detail"],
                "The formalization queue is full. Please try again later.",
            )
            self.assertEqual(third.headers.get("Retry-After"), "30")
            with lean_lock:
                self.assertEqual(lean_calls, 1)

            release.set()
            await wait_for_terminal_task(
                client,
                first.json()["task_id"],
                wait_for_queue_idle=False,
            )
            await wait_for_terminal_task(client, second.json()["task_id"])

    def test_worker_exception_marks_task_rejected_with_structured_error(self) -> None:
        asyncio.run(self._test_worker_exception_marks_task_rejected_with_structured_error())

    async def _test_worker_exception_marks_task_rejected_with_structured_error(self) -> None:
        class CrashingPipeline(FormalizationPipeline):
            def run_existing_task(self, task):  # type: ignore[no-untyped-def]
                raise RuntimeError("worker boom")

        pipeline = CrashingPipeline(
            store=InMemoryTaskStore(),
            llm_client=LLMClient(MockLLMProvider()),
            lean_checker=passing_lean_checker,
        )
        app = create_app(pipeline=pipeline, settings=AppSettings())
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            created = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            payload = await wait_for_terminal_task(client, created.json()["task_id"])

        self.assertEqual(created.status_code, 200)
        self.assertEqual(payload["status"], TaskStatus.REJECTED.value)
        self.assertEqual(payload["errors"][0]["stage"], "worker")
        self.assertEqual(payload["errors"][0]["error_type"], "worker_error")
        self.assertEqual(payload["errors"][0]["details"]["error_class"], "RuntimeError")

    def test_worker_claim_sets_running_before_pipeline_run(self) -> None:
        asyncio.run(self._test_worker_claim_sets_running_before_pipeline_run())

    async def _test_worker_claim_sets_running_before_pipeline_run(self) -> None:
        class ObservingPipeline(FormalizationPipeline):
            def __init__(self, **kwargs):  # type: ignore[no-untyped-def]
                super().__init__(**kwargs)
                self.observed_status: TaskStatus | None = None

            def run_existing_task(self, task):  # type: ignore[no-untyped-def]
                self.observed_status = task.status
                return super().run_existing_task(task)

        pipeline = ObservingPipeline(
            store=InMemoryTaskStore(),
            llm_client=LLMClient(MockLLMProvider()),
            lean_checker=passing_lean_checker,
        )
        app = create_app(pipeline=pipeline, settings=AppSettings())
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            created = await client.post(
                "/formalize",
                json={"problem": "The sum of the first n odd numbers is n squared."},
            )
            payload = await wait_for_terminal_task(client, created.json()["task_id"])

        self.assertEqual(created.status_code, 200)
        self.assertEqual(pipeline.observed_status, TaskStatus.RUNNING)
        self.assertEqual(payload["status"], TaskStatus.HUMAN_REVIEW.value)

    def test_lean_timeout_syntax_and_nonzero_stay_rejected(self) -> None:
        asyncio.run(self._test_lean_timeout_syntax_and_nonzero_stay_rejected())

    async def _test_lean_timeout_syntax_and_nonzero_stay_rejected(self) -> None:
        cases = [
            (timeout_lean_checker, LeanCheckStatus.TIMEOUT.value),
            (syntax_error_lean_checker, LeanCheckStatus.SYNTAX_ERROR.value),
            (nonzero_lean_checker, LeanCheckStatus.OTHER_ERROR.value),
        ]

        for lean_checker, expected_classification in cases:
            with self.subTest(classification=expected_classification):
                client, _provider = build_test_client(lean_checker=lean_checker)

                async with client:
                    response = await client.post(
                        "/formalize",
                        json={"problem": "The sum of the first n odd numbers is n squared."},
                    )
                    queued_payload = response.json()
                    payload = await wait_for_terminal_task(
                        client,
                        queued_payload["task_id"],
                    )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(payload["status"], TaskStatus.REJECTED.value)
                self.assertFalse(payload["lean_check_result"]["passed"])
                self.assertEqual(
                    payload["lean_check_result"]["classification"],
                    expected_classification,
                )
                self.assertIsNone(payload["best_candidate"])
                self.assertIn("No generated Lean candidate passed", payload["errors"][0]["message"])

    def test_bad_lean_candidate_is_rejected_with_error(self) -> None:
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
            queued_payload = response.json()
            payload = await wait_for_terminal_task(client, queued_payload["task_id"])

        self.assertEqual(response.status_code, 200)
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
