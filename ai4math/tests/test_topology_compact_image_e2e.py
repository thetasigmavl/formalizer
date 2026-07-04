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
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app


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


def topology_lean_checker(lean_code: str) -> LeanCheckResult:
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


class TopologyCompactImageE2ETests(unittest.TestCase):
    def test_roundtrip_pass_e2e(self) -> None:
        asyncio.run(self._run_and_assert_case("roundtrip_pass"))

    def test_roundtrip_uncertain_e2e(self) -> None:
        asyncio.run(self._run_and_assert_case("roundtrip_uncertain"))

    async def _run_and_assert_case(self, case: str) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            database_url = f"sqlite:///{Path(tmp_dir) / 'topology-e2e.sqlite3'}"
            engine = create_database_engine(database_url)
            init_db(engine)
            repository = SqlAlchemyFormalizationRepository(
                create_session_factory(engine)
            )
            provider = MockLLMProvider(responses=_responses_for_case(case))
            pipeline = FormalizationPipeline(
                repository=repository,
                llm_client=LLMClient(provider),
                lean_checker=topology_lean_checker,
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
                            "problem": TOPOLOGY_PROBLEM,
                            "language_hint": "en",
                            "domain_hint": "topology",
                            "max_candidates": 1,
                        },
                    )
                    final_payload = await _wait_for_terminal_task(
                        client,
                        created.json()["task_id"],
                    )
                    best_candidate_id = final_payload["best_candidate"]["candidate_id"]
                    detail_response = await client.get(
                        f"/candidates/{best_candidate_id}"
                    )
            finally:
                if queue is not None:
                    await queue.wait_until_idle()
                    await queue.shutdown()
                pipeline.close()

            self.assertEqual(created.status_code, 200)
            self.assertEqual(detail_response.status_code, 200)
            detail_payload = detail_response.json()
            _assert_e2e_payloads(
                case=case,
                post_status=created.status_code,
                task=final_payload,
                detail=detail_payload,
            )
            _print_e2e_summary(
                case=case,
                post_status=created.status_code,
                task=final_payload,
                detail=detail_payload,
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


def _responses_for_case(case: str) -> dict[str, object]:
    if case == "roundtrip_pass":
        backtranslator = {
            "natural_language": (
                "For every continuous function f from a compact topological "
                "space X to a Hausdorff topological space Y, the image or range "
                "Set.range f is compact."
            ),
            "variables": ["X", "Y", "f"],
            "assumptions": ["X is compact", "Y is Hausdorff", "f is continuous"],
            "claim": "The image/range of f is compact.",
            "ambiguities": ["Set.range f is the Mathlib form of the image f(X)."],
            "confidence": 0.995,
        }
        critic = {
            "label": "PASS",
            "score": 0.995,
            "issues": [],
            "reasoning": (
                "The Lean theorem faithfully preserves CompactSpace X, T2Space Y, "
                "continuity, and compactness of Set.range f."
            ),
            "confidence": 0.98,
        }
    elif case == "roundtrip_uncertain":
        backtranslator = {
            "natural_language": "The range of f is compact.",
            "variables": ["f"],
            "assumptions": [],
            "claim": "The range of f is compact.",
            "ambiguities": [
                "The backtranslation is terse and needs reviewer confirmation."
            ],
            "confidence": 0.55,
        }
        critic = {
            "label": "PASS",
            "score": 0.35,
            "issues": [],
            "reasoning": (
                "Despite terse backtranslation, the Lean statement preserves the "
                "compact image theorem without semantic drift."
            ),
            "confidence": 0.9,
        }
    else:
        raise ValueError(f"Unknown E2E case {case!r}")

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
                "Use [CompactSpace X] for compact topological space.",
                "Use [T2Space Y] for Hausdorff topological space.",
                "Use Set.range f for the image f(X).",
            ],
            "ambiguities": [],
            "confidence": 0.96,
            "semantic_ir": {
                "domain_tags": ["topology"],
                "theorem_family": "continuous_image_compact_space",
                "mathlib_hints": {
                    "imports": [
                        "Mathlib.Topology.Compactness.Compact",
                        "Mathlib.Topology.Separation.Hausdorff",
                    ],
                    "api_names": [
                        "CompactSpace",
                        "T2Space",
                        "Continuous",
                        "IsCompact",
                        "Set.range",
                    ],
                },
            },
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
                    "formalization_notes": [
                        "Compact topological space is represented by [CompactSpace X].",
                        "Hausdorff topological space is represented by [T2Space Y].",
                        "The image f(X) is represented by Set.range f.",
                    ],
                    "possible_issues": [],
                    "confidence": 0.94,
                }
            ]
        },
        "backtranslator": backtranslator,
        "critic": critic,
    }


def _assert_e2e_payloads(
    *,
    case: str,
    post_status: int,
    task: dict,
    detail: dict,
) -> None:
    best_candidate_id = task["best_candidate"]["candidate_id"]
    generated_semantic_error = _contains_generated_semantic_error(task.get("errors"))
    assert post_status == 200
    assert task["status"] != TaskStatus.REJECTED.value
    assert task["validation_verdict"] != "REJECTED"
    assert task["lean_check_result"]["classification"] == LeanCheckStatus.PASS_WITH_SORRY.value
    assert not generated_semantic_error
    assert best_candidate_id == detail["candidate_id"]
    assert detail["validation_verdict"] != "REJECTED"
    assert detail["lean_check_result"]["classification"] == LeanCheckStatus.PASS_WITH_SORRY.value
    if case == "roundtrip_pass":
        assert task["validation_report"]["roundtrip"]["verdict"] == "PASS"
        assert task["validation_score"] >= 0.75
    else:
        assert task["validation_report"]["roundtrip"]["verdict"] == "UNCERTAIN"
        assert task["validation_score"] >= 0.75


def _print_e2e_summary(
    *,
    case: str,
    post_status: int,
    task: dict,
    detail: dict,
) -> None:
    best_candidate_id = task["best_candidate"]["candidate_id"]
    no_generated_semantic_error = not _contains_generated_semantic_error(
        task.get("errors")
    )
    print(f"CASE {case}")
    print(f"POST_STATUS {post_status}")
    print(f"FINAL_STATUS {task['status']}")
    print(f"TASK_VALIDATION_VERDICT {task['validation_verdict']}")
    print(f"TASK_VALIDATION_SCORE {task['validation_score']:.3f}")
    print(f"TASK_LEAN_STATUS {task['lean_check_result']['classification']}")
    print(f"BEST_CANDIDATE_ID {best_candidate_id}")
    print(f"DETAIL_CANDIDATE_ID {detail['candidate_id']}")
    print(f"DETAIL_VALIDATION_VERDICT {detail['validation_verdict']}")
    print(f"DETAIL_LEAN_STATUS {detail['lean_check_result']['classification']}")
    print(
        "ROUNDTRIP_VERDICT "
        f"{task['validation_report']['roundtrip']['verdict']}"
    )
    print(f"NO_GENERATED_SEMANTIC_ERROR {no_generated_semantic_error}")
    print(f"CANDIDATE_IDS_MATCH {best_candidate_id == detail['candidate_id']}")


def _contains_generated_semantic_error(errors: object) -> bool:
    if not isinstance(errors, list):
        return False
    return any(
        isinstance(error, dict)
        and "No generated Lean candidate passed semantic validation"
        in str(error.get("message") or "")
        for error in errors
    )


if __name__ == "__main__":
    unittest.main()
