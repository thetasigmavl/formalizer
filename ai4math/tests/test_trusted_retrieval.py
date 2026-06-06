from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

import httpx

from app.core.config import AppSettings
from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.core.status import TaskStatus
from app.db.models import (
    AcceptedFormalizationModel,
    FormalizationTaskModel,
    RetrievedCandidateModel,
)
from app.db.repositories import SqlAlchemyFormalizationRepository
from app.db.session import create_database_engine, create_session_factory, init_db
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app
from tests.test_formalize_api import wait_for_terminal_task
from app.retrieval import RetrievalRequest, RetrievalService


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


class BrokenRetrievalService:
    def retrieve(self, request: RetrievalRequest) -> object:
        raise RuntimeError("retrieval unavailable")


class TrustedRetrievalTests(unittest.TestCase):
    def make_repository(
        self,
        tmp_dir: str,
    ) -> tuple[SqlAlchemyFormalizationRepository, Any]:
        database_url = f"sqlite:///{Path(tmp_dir) / 'phase7.sqlite3'}"
        engine = create_database_engine(database_url)
        init_db(engine)
        session_factory = create_session_factory(engine)
        return SqlAlchemyFormalizationRepository(session_factory), session_factory

    def make_pipeline(
        self,
        repository: SqlAlchemyFormalizationRepository,
        *,
        provider: MockLLMProvider | None = None,
        retrieval_service: RetrievalService | None = None,
    ) -> tuple[FormalizationPipeline, MockLLMProvider]:
        provider = provider or MockLLMProvider()
        pipeline = FormalizationPipeline(
            repository=repository,
            llm_client=LLMClient(provider),
            lean_checker=passing_lean_checker,
            retrieval_service=retrieval_service,
        )
        return pipeline, provider

    def test_accepted_formalization_is_retrieved_for_related_new_task(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            trusted_task = self.create_trusted_example(repository)
            pipeline, provider = self.make_pipeline(repository)

            new_task = pipeline.run(
                FormalizationInput(
                    problem="For every natural number n, the sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                )
            )

            self.assertEqual(new_task.status, TaskStatus.HUMAN_REVIEW)
            self.assertEqual(len(new_task.retrieved_candidates), 1)
            retrieved = new_task.retrieved_candidates[0]
            self.assertEqual(retrieved["source"], "trusted_db")
            self.assertEqual(retrieved["name"], "number_theory_sum_first_n_odd_numbers")
            self.assertGreater(retrieved["score"], 0.0)
            self.assertEqual(
                retrieved["raw_result"]["accepted_candidate_id"],
                trusted_task["candidate_id"],
            )

            formalizer_prompt = next(
                call.prompt for call in provider.calls if call.prompt_name == "formalizer"
            )
            formalizer_input = self.prompt_input_json(formalizer_prompt)
            self.assertEqual(
                formalizer_input["retrieved_candidates"][0]["source"],
                "trusted_db",
            )
            self.assertEqual(
                formalizer_input["retrieved_candidates"][0]["name"],
                "number_theory_sum_first_n_odd_numbers",
            )
            self.assertNotIn("raw_result", formalizer_input["retrieved_candidates"][0])
            self.assertNotIn(
                "retrieved_candidate_id",
                formalizer_input["retrieved_candidates"][0],
            )

            with session_factory() as session:
                rows = session.query(RetrievedCandidateModel).all()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0].task_id, new_task.task_id)
                self.assertEqual(rows[0].source, "trusted_db")
                self.assertEqual(
                    rows[0].raw_result["accepted_candidate_id"],
                    trusted_task["candidate_id"],
                )

    def test_unaccepted_and_rejected_candidates_are_not_retrieved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            unaccepted = self.create_candidate(
                repository,
                task_id="unaccepted-task",
                candidate_id="unaccepted-candidate",
                status=TaskStatus.HUMAN_REVIEW.value,
            )
            rejected = self.create_candidate(
                repository,
                task_id="rejected-task",
                candidate_id="rejected-candidate",
                status=TaskStatus.REJECTED.value,
            )

            result = RetrievalService(repository).retrieve(
                RetrievalRequest(
                    canonical_english=unaccepted["canonical_english"],
                    domain="number_theory",
                    normalized_intent=unaccepted["normalized_intent"],
                    top_k=5,
                )
            )

            self.assertEqual(result.candidates, [])
            self.assertEqual(repository.list_accepted_formalizations(), [])

    def test_top_k_limit_is_respected_and_capped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            for index in range(25):
                created = self.create_candidate(
                    repository,
                    task_id=f"trusted-task-{index}",
                    candidate_id=f"trusted-candidate-{index}",
                    status=TaskStatus.HUMAN_REVIEW.value,
                )
                repository.save_validation_run(
                    created["candidate_id"],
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
                        "report": {"warnings": []},
                    },
                )
                repository.accept_candidate(
                    task_id=created["task_id"],
                    candidate_id=created["candidate_id"],
                    accepted_by="reviewer-1",
                    task_status=TaskStatus.HUMAN_ACCEPTED.value,
                )

            service = RetrievalService(repository)
            top_three = service.retrieve(
                RetrievalRequest(
                    canonical_english=(
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    domain="number_theory",
                    normalized_intent={
                        "domain": "number_theory",
                        "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                        "formal_choices": ["Use Finset.range n"],
                        "assumptions": [],
                        "variables": [{"name": "n", "type": "Nat"}],
                    },
                    top_k=3,
                )
            )
            capped = service.retrieve(
                RetrievalRequest(
                    canonical_english=(
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    domain="number_theory",
                    normalized_intent={
                        "domain": "number_theory",
                        "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                        "formal_choices": ["Use Finset.range n"],
                        "assumptions": [],
                        "variables": [{"name": "n", "type": "Nat"}],
                    },
                    top_k=100,
                )
            )

            self.assertEqual(len(top_three.candidates), 3)
            self.assertEqual(len(capped.candidates), 20)

    def test_empty_retrieval_result_does_not_fail_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline, provider = self.make_pipeline(repository)

            task = pipeline.run(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                )
            )

            self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
            self.assertEqual(task.retrieved_candidates, [])
            formalizer_prompt = next(
                call.prompt for call in provider.calls if call.prompt_name == "formalizer"
            )
            formalizer_input = self.prompt_input_json(formalizer_prompt)
            self.assertEqual(formalizer_input["retrieved_candidates"], [])

    def test_get_formalize_includes_retrieval_data(self) -> None:
        import asyncio

        asyncio.run(self._test_get_formalize_includes_retrieval_data())

    async def _test_get_formalize_includes_retrieval_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            self.create_trusted_example(repository)
            pipeline, _provider = self.make_pipeline(repository)
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                created = (
                    await client.post(
                        "/formalize",
                        json={
                            "problem": "The sum of the first n odd numbers is n squared.",
                            "domain_hint": "number_theory",
                        },
                    )
                ).json()
                await wait_for_terminal_task(client, created["task_id"])
                fetched = await client.get(f"/formalize/{created['task_id']}")

            self.assertEqual(fetched.status_code, 200)
            payload = fetched.json()
            self.assertEqual(len(payload["retrieved_candidates"]), 1)
            self.assertEqual(payload["retrieved_candidates"][0]["source"], "trusted_db")

    def test_retrieval_exception_is_recorded_and_pipeline_continues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline, _provider = self.make_pipeline(
                repository,
                retrieval_service=BrokenRetrievalService(),  # type: ignore[arg-type]
            )

            task = pipeline.run(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                )
            )

            self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
            self.assertEqual(task.retrieved_candidates, [])
            self.assertEqual(task.errors[0]["stage"], "retrieval")
            self.assertTrue(task.errors[0]["retryable"])

    def create_trusted_example(
        self,
        repository: SqlAlchemyFormalizationRepository,
    ) -> dict[str, Any]:
        created = self.create_candidate(
            repository,
            task_id="trusted-task",
            candidate_id="trusted-candidate",
            status=TaskStatus.HUMAN_REVIEW.value,
        )
        repository.save_validation_run(
            created["candidate_id"],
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
                "report": {"warnings": []},
            },
        )
        repository.accept_candidate(
            task_id=created["task_id"],
            candidate_id=created["candidate_id"],
            accepted_by="reviewer-1",
            task_status=TaskStatus.HUMAN_ACCEPTED.value,
        )
        return created

    def create_candidate(
        self,
        repository: SqlAlchemyFormalizationRepository,
        *,
        task_id: str,
        candidate_id: str,
        status: str,
    ) -> dict[str, Any]:
        canonical_english = (
            "For every natural number n, the sum of the first n odd numbers is n squared."
        )
        normalized_intent = {
            "domain": "number_theory",
            "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
            "assumptions": [],
            "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
            "formal_choices": ["Use Finset.range n", "Use zero-based indexing"],
            "ambiguities": [],
            "confidence": 0.91,
        }
        repository.create_task(
            {
                "task_id": task_id,
                "status": status,
                "original_problem": "The sum of the first n odd numbers is n squared.",
                "language_hint": "en",
                "domain_hint": "number_theory",
                "max_candidates": 1,
                "canonical_english": canonical_english,
                "domain": "number_theory",
            }
        )
        repository.save_normalized_intent(task_id, normalized_intent)
        repository.save_lean_candidate(
            task_id,
            {
                "candidate_id": candidate_id,
                "theorem_name": "number_theory_sum_first_n_odd_numbers",
                "lean_code": ODD_SUM_LEAN,
                "imports": ["Mathlib"],
                "formalization_notes": [
                    "Finset.range n represents k = 0,...,n-1.",
                    "The kth odd number is represented as 2 * k + 1.",
                ],
                "possible_issues": [],
                "confidence": 0.9,
            },
        )
        return {
            "task_id": task_id,
            "candidate_id": candidate_id,
            "canonical_english": canonical_english,
            "normalized_intent": normalized_intent,
        }

    def prompt_input_json(self, prompt: str) -> dict[str, Any]:
        marker = "## Input JSON\nReturn JSON only. Do not wrap the response in Markdown fences.\n\n"
        self.assertIn(marker, prompt)
        return json.loads(prompt.split(marker, 1)[1])


if __name__ == "__main__":
    unittest.main()
