from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.core.status import TaskStatus
from app.db.models import AcceptedFormalizationModel, RetrievedCandidateModel
from app.db.repositories import SqlAlchemyFormalizationRepository
from app.db.session import create_database_engine, create_session_factory, init_db
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.retrieval.external import ExternalSearchError, ExternalSearchTimeout
from app.retrieval.models import LOOGLE_SOURCE, RetrievedCandidate, RetrievalRequest
from app.retrieval.service import MAX_EXTERNAL_RETRIEVAL_TOP_K, RetrievalService, RetrievalServiceSettings


ODD_SUM_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem number_theory_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""


def legacy_normalizer_response() -> dict[str, Any]:
    return {
        "domain": "number_theory",
        "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
        "assumptions": [],
        "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
        "formal_choices": [
            "Use Nat for n",
            "Use zero-based indexing",
            "Use Finset.range n",
        ],
        "ambiguities": [],
        "confidence": 0.91,
    }


def legacy_mock_provider() -> MockLLMProvider:
    return MockLLMProvider(responses={"normalizer": legacy_normalizer_response()})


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


class FakeExternalClient:
    source = LOOGLE_SOURCE

    def __init__(
        self,
        results: list[RetrievedCandidate] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.results = list(results or [])
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def search(
        self,
        request: RetrievalRequest,
        *,
        top_k: int,
    ) -> list[RetrievedCandidate]:
        self.calls.append({"request": request.to_dict(), "top_k": top_k})
        if self.error is not None:
            raise self.error
        return self.results[:top_k]


class ExternalRetrievalTests(unittest.TestCase):
    def make_repository(
        self,
        tmp_dir: str,
    ) -> tuple[SqlAlchemyFormalizationRepository, Any]:
        database_url = f"sqlite:///{Path(tmp_dir) / 'phase8.sqlite3'}"
        engine = create_database_engine(database_url)
        init_db(engine)
        session_factory = create_session_factory(engine)
        return SqlAlchemyFormalizationRepository(session_factory), session_factory

    def make_pipeline(
        self,
        repository: SqlAlchemyFormalizationRepository,
        *,
        provider: MockLLMProvider | None = None,
        external_client: FakeExternalClient | None = None,
        enable_external: bool = False,
        external_top_k: int = 5,
    ) -> tuple[FormalizationPipeline, MockLLMProvider]:
        provider = provider or legacy_mock_provider()
        settings = RetrievalServiceSettings(
            enable_external_retrieval=enable_external,
            external_retrieval_top_k=external_top_k,
        )
        retrieval_service = RetrievalService(
            repository,
            settings=settings,
            external_client=external_client,
        )
        pipeline = FormalizationPipeline(
            repository=repository,
            llm_client=LLMClient(provider),
            lean_checker=passing_lean_checker,
            retrieval_service=retrieval_service,
        )
        return pipeline, provider

    def test_external_retrieval_disabled_by_default_does_not_call_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            external_client = FakeExternalClient([self.external_candidate()])
            pipeline, _provider = self.make_pipeline(
                repository,
                external_client=external_client,
                enable_external=False,
            )

            task = pipeline.run(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                )
            )

            self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
            self.assertEqual(external_client.calls, [])
            self.assertEqual(task.retrieved_candidates, [])

    def test_external_enabled_with_fake_client_normalizes_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            external_client = FakeExternalClient([self.external_candidate()])
            pipeline, provider = self.make_pipeline(
                repository,
                external_client=external_client,
                enable_external=True,
            )

            task = pipeline.run(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                )
            )

            self.assertGreaterEqual(len(external_client.calls), 1)
            self.assertEqual(len(task.retrieved_candidates), 1)
            retrieved = task.retrieved_candidates[0]
            self.assertEqual(retrieved["source"], LOOGLE_SOURCE)
            self.assertEqual(retrieved["name"], "Finset.sum_range_succ")
            self.assertIn("semantic_retrieval", retrieved["raw_result"])

            with session_factory() as session:
                row = session.query(RetrievedCandidateModel).one()
                self.assertEqual(row.source, LOOGLE_SOURCE)
                self.assertEqual(row.name, "Finset.sum_range_succ")
                self.assertIn("semantic_retrieval", row.raw_result)
                self.assertEqual(session.query(AcceptedFormalizationModel).count(), 0)

            formalizer_input = self.formalizer_input(provider)
            context = formalizer_input["retrieved_candidates"][0]
            self.assertEqual(context["source"], LOOGLE_SOURCE)
            self.assertEqual(context["name"], "Finset.sum_range_succ")
            self.assertIn("lean_type", context)
            self.assertNotIn("raw_result", context)
            self.assertNotIn("retrieved_candidate_id", context)
            self.assertNotIn("url", json.dumps(context))

    def test_trusted_db_results_remain_first_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            self.create_trusted_example(repository)
            external_client = FakeExternalClient([self.external_candidate()])
            pipeline, provider = self.make_pipeline(
                repository,
                external_client=external_client,
                enable_external=True,
            )

            task = pipeline.run(
                FormalizationInput(
                    problem="For every natural number n, the sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                )
            )

            self.assertEqual(
                [candidate["source"] for candidate in task.retrieved_candidates],
                ["trusted_db", LOOGLE_SOURCE],
            )
            formalizer_input = self.formalizer_input(provider)
            self.assertEqual(
                [candidate["source"] for candidate in formalizer_input["retrieved_candidates"]],
                ["trusted_db", LOOGLE_SOURCE],
            )

    def test_external_timeout_continues_and_records_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            external_client = FakeExternalClient(
                error=ExternalSearchTimeout("fake timeout")
            )
            pipeline, _provider = self.make_pipeline(
                repository,
                external_client=external_client,
                enable_external=True,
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
            self.assertEqual(task.errors[0]["details"]["source"], LOOGLE_SOURCE)
            self.assertEqual(task.errors[0]["details"]["category"], "timeout")
            self.assertTrue(task.errors[0]["retryable"])

    def test_external_error_continues_and_records_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            external_client = FakeExternalClient(
                error=ExternalSearchError("fake service error")
            )
            pipeline, _provider = self.make_pipeline(
                repository,
                external_client=external_client,
                enable_external=True,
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
            self.assertEqual(
                task.errors[0]["details"]["category"],
                "external_search_error",
            )

    def test_external_top_k_is_passed_to_fake_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            external_client = FakeExternalClient(
                [self.external_candidate(name=f"result_{index}") for index in range(3)]
            )
            pipeline, _provider = self.make_pipeline(
                repository,
                external_client=external_client,
                enable_external=True,
                external_top_k=2,
            )

            task = pipeline.run(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                )
            )

            self.assertEqual(external_client.calls[0]["top_k"], 2)
            self.assertEqual(len(task.retrieved_candidates), 2)

    def test_external_top_k_is_hard_capped_in_service(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            external_client = FakeExternalClient(
                [
                    self.external_candidate(name=f"result_{index}")
                    for index in range(MAX_EXTERNAL_RETRIEVAL_TOP_K + 5)
                ]
            )
            settings = RetrievalServiceSettings(
                enable_external_retrieval=True,
                external_retrieval_top_k=100,
                external_retrieval_max_top_k=100,
            )
            retrieval_service = RetrievalService(
                repository,
                settings=settings,
                external_client=external_client,
            )
            pipeline = FormalizationPipeline(
                repository=repository,
                llm_client=LLMClient(legacy_mock_provider()),
                lean_checker=passing_lean_checker,
                retrieval_service=retrieval_service,
            )

            task = pipeline.run(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                )
            )

            self.assertTrue(external_client.calls)
            self.assertTrue(
                all(
                    call["top_k"] == MAX_EXTERNAL_RETRIEVAL_TOP_K
                    for call in external_client.calls
                )
            )
            self.assertEqual(len(task.retrieved_candidates), 5)

    def external_candidate(self, *, name: str = "Finset.sum_range_succ") -> RetrievedCandidate:
        return RetrievedCandidate(
            source=LOOGLE_SOURCE,
            name=name,
            lean_type="theorem Finset.sum_range_succ : ...",
            import_module="Mathlib.Algebra.BigOperators.NatAntidiagonal",
            score=0.82,
            why_relevant="Loogle result matched the query by declaration name and type.",
            raw_result={
                "name": name,
                "type": "theorem Finset.sum_range_succ : ...",
                "url": "https://loogle.example/result",
                "large_payload": {"omitted_from_prompt": True},
            },
        )

    def create_trusted_example(
        self,
        repository: SqlAlchemyFormalizationRepository,
    ) -> None:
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
                "task_id": "trusted-task",
                "status": TaskStatus.HUMAN_REVIEW.value,
                "original_problem": "The sum of the first n odd numbers is n squared.",
                "language_hint": "en",
                "domain_hint": "number_theory",
                "max_candidates": 1,
                "canonical_english": canonical_english,
                "domain": "number_theory",
            }
        )
        repository.save_normalized_intent("trusted-task", normalized_intent)
        repository.save_lean_candidate(
            "trusted-task",
            {
                "candidate_id": "trusted-candidate",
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
        repository.save_validation_run(
            "trusted-candidate",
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
            task_id="trusted-task",
            candidate_id="trusted-candidate",
            accepted_by="reviewer-1",
            task_status=TaskStatus.HUMAN_ACCEPTED.value,
        )

    def formalizer_input(self, provider: MockLLMProvider) -> dict[str, Any]:
        formalizer_prompt = next(
            call.prompt for call in provider.calls if call.prompt_name == "formalizer"
        )
        marker = "## Input JSON\nReturn JSON only. Do not wrap the response in Markdown fences.\n\n"
        self.assertIn(marker, formalizer_prompt)
        return json.loads(formalizer_prompt.split(marker, 1)[1])


if __name__ == "__main__":
    unittest.main()
