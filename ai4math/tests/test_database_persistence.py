from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Mapping

import httpx

from app.core.config import AppSettings
from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.core.status import TaskStatus
from app.db.models import (
    AcceptedFormalizationModel,
    FormalizationTaskModel,
    LeanCandidateModel,
    ValidationRunModel,
)
from app.db.repositories import InMemoryFormalizationRepository, SqlAlchemyFormalizationRepository
from app.db.session import create_database_engine, create_session_factory, init_db
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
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


class DatabasePersistenceTests(unittest.TestCase):
    def make_repository(
        self,
        tmp_dir: str,
    ) -> tuple[SqlAlchemyFormalizationRepository, object]:
        database_url = f"sqlite:///{Path(tmp_dir) / 'phase4.sqlite3'}"
        engine = create_database_engine(database_url)
        init_db(engine)
        session_factory = create_session_factory(engine)
        return SqlAlchemyFormalizationRepository(session_factory), session_factory

    def make_pipeline(
        self,
        repository: SqlAlchemyFormalizationRepository,
        *,
        lean_checker=passing_lean_checker,
    ) -> FormalizationPipeline:
        return FormalizationPipeline(
            repository=repository,
            llm_client=LLMClient(MockLLMProvider()),
            lean_checker=lean_checker,
        )

    def test_post_formalize_persists_task_candidate_and_lean_result(self) -> None:
        import asyncio

        asyncio.run(self._test_post_formalize_persists_task_candidate_and_lean_result())

    async def _test_post_formalize_persists_task_candidate_and_lean_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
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

            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, payload["task_id"])
                self.assertIsNotNone(task_row)
                self.assertEqual(task_row.status, TaskStatus.HUMAN_REVIEW.value)
                self.assertIn("natural number n", task_row.canonical_english)
                self.assertEqual(task_row.normalized_intent.domain, "number_theory")
                self.assertEqual(len(task_row.candidates), 1)

                candidate = task_row.candidates[0]
                self.assertEqual(candidate.generated_by, "mock")
                self.assertEqual(candidate.generation_model, "mock-ai4math-llm")
                self.assertTrue(candidate.generation_prompt_hash)
                self.assertEqual(len(candidate.validation_runs), 1)
                self.assertTrue(candidate.validation_runs[0].lean_typecheck_passed)
                self.assertTrue(candidate.validation_runs[0].hard_gates_passed)
                self.assertTrue(candidate.validation_runs[0].hidden_assumption_passed)
                self.assertTrue(candidate.validation_runs[0].roundtrip_passed)
                self.assertTrue(candidate.validation_runs[0].critic_passed)
                self.assertGreaterEqual(candidate.validation_runs[0].normalized_score, 0.88)
                self.assertEqual(candidate.validation_runs[0].verdict, "HIGH_CONFIDENCE")
                self.assertTrue(
                    candidate.validation_runs[0].report["lean_check_result"]["passed"]
                )

    def test_get_task_works_from_new_repository_and_pipeline_instance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            first_pipeline = self.make_pipeline(repository)
            created = first_pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )

            new_repository, _new_session_factory = self.make_repository(tmp_dir)
            new_pipeline = self.make_pipeline(new_repository)
            fetched = new_pipeline.get_task(created.task_id)

            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertEqual(fetched.task_id, created.task_id)
            self.assertEqual(fetched.status, TaskStatus.HUMAN_REVIEW)
            self.assertEqual(
                fetched.best_candidate.candidate_id,
                created.best_candidate.candidate_id,
            )
            self.assertTrue(fetched.lean_check_result["passed"])
            self.assertEqual(fetched.validation_verdict, "HIGH_CONFIDENCE")

    def test_pipeline_does_not_write_accepted_formalizations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)

            pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )

            with session_factory() as session:
                self.assertEqual(session.query(AcceptedFormalizationModel).count(), 0)

    def test_pipeline_persists_stage_status_updates(self) -> None:
        repository = SpyRepository()
        pipeline = FormalizationPipeline(
            repository=repository,
            llm_client=LLMClient(MockLLMProvider()),
            lean_checker=passing_lean_checker,
        )

        pipeline.run(
            FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
        )

        self.assertEqual(
            repository.status_updates,
            [
                TaskStatus.CANONICALIZED.value,
                TaskStatus.NORMALIZED.value,
                TaskStatus.RETRIEVED.value,
                TaskStatus.GENERATED.value,
                TaskStatus.LEAN_CHECKED.value,
                TaskStatus.VALIDATED.value,
                TaskStatus.HUMAN_REVIEW.value,
            ],
        )

    def test_rejected_task_errors_are_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository, lean_checker=failing_lean_checker)

            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )

            self.assertEqual(task.status, TaskStatus.REJECTED)
            self.assertEqual(task.errors[0]["stage"], "lean_check")

            fetched = pipeline.get_task(task.task_id)
            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertEqual(fetched.status, TaskStatus.REJECTED)
            self.assertEqual(fetched.errors[0]["stage"], "lean_check")
            self.assertIn("No generated Lean candidate passed", fetched.errors[0]["message"])
            self.assertFalse(fetched.lean_check_result["passed"])

            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task.task_id)
                self.assertEqual(task_row.errors[0]["stage"], "lean_check")
                candidate_row = session.query(LeanCandidateModel).one()
                validation_row = session.query(ValidationRunModel).one()
                self.assertEqual(candidate_row.id, validation_row.candidate_id)
                self.assertFalse(validation_row.lean_typecheck_passed)
                self.assertFalse(validation_row.hard_gates_passed)
                self.assertEqual(validation_row.verdict, "REJECTED")
                self.assertEqual(
                    validation_row.report["lean_check_result"]["classification"],
                    "TYPE_MISMATCH",
                )


class SpyRepository(InMemoryFormalizationRepository):
    def __init__(self) -> None:
        super().__init__()
        self.status_updates: list[str] = []

    def update_task(self, task_id: str, updates: Mapping[str, Any]) -> None:
        if "status" in updates:
            self.status_updates.append(str(updates["status"]))
        super().update_task(task_id, updates)


if __name__ == "__main__":
    unittest.main()
