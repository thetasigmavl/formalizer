from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import time
import unittest

import httpx

from app.core.config import AppSettings
from app.core.pipeline import FormalizationPipeline
from app.core.repair import RepairPolicy
from app.core.status import TaskStatus
from app.db.repositories import SqlAlchemyFormalizationRepository
from app.db.session import create_database_engine, create_session_factory, init_db
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.lean.sanitizer import sanitize_lean_candidate, semantic_prelude_allowed_for_intent
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app
from app.probability_examples import (
    POLYA_RANDOM_WALK_CANONICAL,
    POLYA_RANDOM_WALK_LEAN,
    POLYA_RANDOM_WALK_PROBLEM,
    fake_true_polya_candidate,
    polya_candidate,
    polya_base_normalizer_response,
    polya_normalizer_response,
)


TOPOLOGY_PROBLEM = (
    "Every continuous function from a compact topological space to a Hausdorff "
    "topological space has compact image."
)

TOPOLOGY_LEAN = """\
import Mathlib.Topology.Compactness.Compact
import Mathlib.Topology.Separation.Hausdorff

set_option autoImplicit false

universe u v

theorem continuous_image_of_compact_space_is_compact
    {X : Type u} {Y : Type v} [TopologicalSpace X] [TopologicalSpace Y]
    [CompactSpace X] [T2Space Y] (f : X -> Y) (hf : Continuous f) :
    IsCompact (Set.range f) := by
  sorry
"""


class ProbabilityRandomWalkE2ETests(unittest.TestCase):
    def test_topology_regression_e2e(self) -> None:
        asyncio.run(self._run_topology_regression_e2e())

    def test_polya_random_walk_e2e_is_reviewable_and_structured(self) -> None:
        asyncio.run(self._run_polya_e2e(fake_candidate=False))

    def test_fake_true_polya_candidate_e2e_is_rejected(self) -> None:
        asyncio.run(self._run_polya_e2e(fake_candidate=True))

    async def _run_topology_regression_e2e(self) -> None:
        task, detail, post_status = await _run_case(
            problem=TOPOLOGY_PROBLEM,
            domain_hint="topology",
            provider=MockLLMProvider(responses=_topology_responses()),
        )

        self.assertEqual(post_status, 200)
        self.assertIn(
            task["status"],
            {TaskStatus.HUMAN_REVIEW.value, TaskStatus.HUMAN_ACCEPTED.value},
        )
        self.assertIn(task["validation_verdict"], {"HUMAN_REVIEW", "HIGH_CONFIDENCE"})
        self.assertEqual(
            task["lean_check_result"]["classification"],
            LeanCheckStatus.PASS_WITH_SORRY.value,
        )
        self.assertNotIn(
            "No generated Lean candidate passed semantic validation",
            str(task.get("errors") or []),
        )
        self.assertEqual(detail["candidate_id"], task["best_candidate"]["candidate_id"])

    async def _run_polya_e2e(self, *, fake_candidate: bool) -> None:
        provider = MockLLMProvider(
            responses=_polya_responses(fake_candidate=fake_candidate)
        )
        task, detail, post_status = await _run_case(
            problem=POLYA_RANDOM_WALK_PROBLEM,
            domain_hint="probability",
            provider=provider,
        )

        self.assertEqual(post_status, 200)
        if fake_candidate:
            self.assertEqual(task["status"], TaskStatus.REJECTED.value)
            self.assertEqual(detail["validation_verdict"], "REJECTED")
            categories = _issue_categories(detail["validation_runs"][-1]["report"])
            self.assertTrue(
                {
                    "erased_core_mathematical_content",
                    "wrong_conclusion",
                }
                & categories,
                categories,
            )
            self.assertIn(
                "erased_core_mathematical_content",
                str(detail["validation_runs"][-1]["report"]),
            )
            return

        self.assertIn(task["status"], {TaskStatus.HUMAN_REVIEW.value})
        self.assertIn(task["validation_verdict"], {"HUMAN_REVIEW", "HIGH_CONFIDENCE"})
        self.assertGreaterEqual(task["validation_score"], 0.70)
        self.assertEqual(task["best_candidate"]["candidate_id"], detail["candidate_id"])
        self.assertEqual(task["validation_verdict"], detail["validation_verdict"])
        self.assertEqual(task["validation_score"], detail["validation_score"])
        self.assertEqual(
            task["lean_check_result"]["classification"],
            detail["lean_check_result"]["classification"],
        )
        self.assertEqual(
            task["lean_check_result"]["classification"],
            LeanCheckStatus.PASS_WITH_SORRY.value,
        )
        lean_code = detail["lean_code"]
        self.assertIn("abbrev Zd (d : Nat) := Fin d -> Int", lean_code)
        self.assertIn("Measure Omega", lean_code)
        self.assertIn("IsProbabilityMeasure", lean_code)
        self.assertIn("Nat -> Omega -> Zd d", lean_code)
        self.assertIn("returnsInfinitelyOften", lean_code)
        self.assertIn("origin d", lean_code)
        self.assertIn("SimpleSymmetricRandomWalk", lean_code)
        self.assertIn("d = 1 \\/ d = 2", lean_code)
        self.assertNotRegex(lean_code, r"theorem[\\s\\S]*:\\s*(True|False)\\s*:= by")
        self.assertNotIn("IsRecurrent", lean_code)
        self.assertNotIn("IsSimpleSymmetricRandomWalk", lean_code)
        report = detail["validation_runs"][-1]["report"]
        categories = _issue_categories(report)
        self.assertNotIn("fake_uninterpreted_predicate", categories)
        self.assertNotIn("erased_core_mathematical_content", categories)
        self.assertIn("missing_api", str(report.get("review_notes") or []))
        self.assertIn("random walk", report["roundtrip"]["backtranslation"].lower())
        self.assertIn("z^d", report["roundtrip"]["backtranslation"].lower())
        self.assertIn("d = 1 or d = 2", report["roundtrip"]["backtranslation"].lower())
        self.assertNotIn(
            "No generated Lean candidate passed semantic validation",
            str(task.get("errors") or []),
        )


async def _run_case(
    *,
    problem: str,
    domain_hint: str,
    provider: MockLLMProvider,
) -> tuple[dict, dict, int]:
    with tempfile.TemporaryDirectory() as tmp_dir:
        database_url = f"sqlite:///{Path(tmp_dir) / 'probability-e2e.sqlite3'}"
        engine = create_database_engine(database_url)
        init_db(engine)
        repository = SqlAlchemyFormalizationRepository(create_session_factory(engine))
        pipeline = FormalizationPipeline(
            repository=repository,
            llm_client=LLMClient(provider),
            lean_checker=_e2e_lean_checker,
            repair_policy=RepairPolicy(enable_repair=False),
        )
        app = create_app(
            pipeline=pipeline,
            settings=AppSettings(
                async_formalize_enabled=True,
                formalize_max_concurrent=1,
                formalize_queue_max_size=2,
                formalize_queue_poll_seconds=0.01,
            ),
        )
        transport = httpx.ASGITransport(app=app)
        queue = app.state.formalize_queue

        try:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                created = await client.post(
                    "/formalize",
                    json={
                        "problem": problem,
                        "language_hint": "en",
                        "domain_hint": domain_hint,
                        "max_candidates": 1,
                    },
                )
                task = await _wait_for_terminal_task(
                    client,
                    created.json()["task_id"],
                )
                if task.get("best_candidate") is not None:
                    candidate_id = task["best_candidate"]["candidate_id"]
                else:
                    candidate_id = task["candidates"][0]["candidate_id"]
                detail_response = await client.get(f"/candidates/{candidate_id}")
        finally:
            if queue is not None:
                await queue.wait_until_idle()
                await queue.shutdown()
            pipeline.close()

        return task, detail_response.json(), created.status_code


def _e2e_lean_checker(
    lean_code: str,
    *,
    semantic_ir=None,
    retrieval_metadata=None,
) -> LeanCheckResult:
    sanitized = sanitize_lean_candidate(
        lean_code,
        allow_semantic_prelude=semantic_prelude_allowed_for_intent(semantic_ir),
    )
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
        sanitized_code=sanitized.code,
        message=LeanCheckStatus.PASS_WITH_SORRY.value,
    )


async def _wait_for_terminal_task(
    client: httpx.AsyncClient,
    task_id: str,
    *,
    timeout_seconds: float = 5.0,
) -> dict:
    deadline = time.monotonic() + timeout_seconds
    last_payload: dict | None = None
    while time.monotonic() < deadline:
        response = await client.get(f"/formalize/{task_id}")
        if response.status_code != 200:
            raise AssertionError(
                f"GET /formalize/{task_id} returned {response.status_code}: {response.text}"
            )
        last_payload = response.json()
        if last_payload["status"] in {
            TaskStatus.HUMAN_REVIEW.value,
            TaskStatus.HUMAN_ACCEPTED.value,
            TaskStatus.REJECTED.value,
        }:
            queue = getattr(client._transport.app.state, "formalize_queue", None)
            if queue is not None:
                await queue.wait_until_idle()
                response = await client.get(f"/formalize/{task_id}")
                if response.status_code != 200:
                    raise AssertionError(
                        f"GET /formalize/{task_id} returned {response.status_code}: {response.text}"
                    )
                last_payload = response.json()
            return last_payload
        await asyncio.sleep(0.01)
    raise AssertionError(f"Task {task_id} did not finish; last payload={last_payload}")


def _topology_responses() -> dict[str, object]:
    return {
        "canonicalizer": {
            "language": "en",
            "canonical_english": TOPOLOGY_PROBLEM,
            "ambiguities": [],
            "confidence": 0.99,
        },
        "normalizer": {
            "domain": "topology",
            "variables": [
                {"name": "X", "type": "Type", "role": "compact_topological_space"},
                {"name": "Y", "type": "Type", "role": "hausdorff_topological_space"},
                {"name": "f", "type": "X -> Y", "role": "continuous_function"},
            ],
            "assumptions": ["CompactSpace X", "T2Space Y", "Continuous f"],
            "claim": "IsCompact (Set.range f)",
            "formal_choices": [
                "Use [CompactSpace X].",
                "Use [T2Space Y].",
                "Use Set.range f.",
            ],
            "ambiguities": [],
            "confidence": 0.96,
        },
        "formalizer": {
            "candidates": [
                {
                    "theorem_name": "continuous_image_of_compact_space_is_compact",
                    "lean_code": TOPOLOGY_LEAN,
                    "imports": [
                        "Mathlib.Topology.Compactness.Compact",
                        "Mathlib.Topology.Separation.Hausdorff",
                    ],
                    "formalization_notes": ["Topology compact image regression."],
                    "possible_issues": [],
                    "confidence": 0.94,
                }
            ]
        },
        "backtranslator": {
            "natural_language": "Every continuous function from a compact topological space to a Hausdorff topological space has compact image.",
            "variables": ["X", "Y", "f"],
            "assumptions": ["X is compact", "Y is Hausdorff", "f is continuous"],
            "claim": "The range of f is compact.",
            "ambiguities": [],
            "confidence": 0.95,
        },
        "critic": {
            "label": "PASS",
            "score": 0.9,
            "issues": [],
            "reasoning": "The Lean theorem preserves compactness, Hausdorffness, continuity, and compact image.",
            "confidence": 0.9,
        },
    }


def _polya_responses(*, fake_candidate: bool) -> dict[str, object]:
    critic = (
        {
            "label": "FAIL",
            "score": 0.05,
            "issues": [
                "erased_core_mathematical_content: theorem states True",
                "wrong_conclusion: no random walk recurrence iff dimension classification",
            ],
            "reasoning": "The candidate erased the random walk on Z^d and recurrence iff d = 1 or d = 2.",
            "confidence": 0.98,
        }
        if fake_candidate
        else {
            "label": "PASS",
            "score": 0.74,
            "issues": [
                "missing_api: local Mathlib lacks a canonical random-walk API; human review required"
            ],
            "reasoning": "The Lean statement preserves probability measure, stochastic process on Z^d, recurrence as infinitely many returns, and d = 1 or d = 2 classification.",
            "confidence": 0.8,
        }
    )
    return {
        "canonicalizer": {
            "language": "en",
            "canonical_english": POLYA_RANDOM_WALK_CANONICAL,
            "ambiguities": [
                "Local Mathlib random-walk and recurrence APIs are not canonical."
            ],
            "confidence": 0.86,
        },
        "normalizer": polya_base_normalizer_response(),
        "normalizer_probability": polya_normalizer_response(),
        "formalizer": {
            "candidates": [
                fake_true_polya_candidate() if fake_candidate else polya_candidate()
            ]
        },
        "backtranslator": {
            "natural_language": (
                "For a simple symmetric random walk on the integer lattice Z^d "
                "with probability measure mu, the walk is recurrent, meaning "
                "almost surely infinitely many returns to the origin, if and "
                "only if d = 1 or d = 2."
                if not fake_candidate
                else "This theorem states True."
            ),
            "variables": ["d", "Omega", "mu", "X"],
            "assumptions": [
                "1 <= d",
                "mu is a probability measure",
                "X is a simple symmetric random walk on Z^d",
            ],
            "claim": "recurrence iff d = 1 or d = 2",
            "ambiguities": [
                "missing_api: random-walk transition law is represented by a semantic prelude"
            ],
            "confidence": 0.82 if not fake_candidate else 0.95,
        },
        "critic": critic,
    }


def _issue_categories(report: dict) -> set[str]:
    return {
        str(issue.get("category"))
        for issue in report.get("issue_taxonomy") or []
        if isinstance(issue, dict)
    }


if __name__ == "__main__":
    unittest.main()
