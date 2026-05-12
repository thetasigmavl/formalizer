from __future__ import annotations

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
    HumanReviewModel,
)
from app.db.repositories import SqlAlchemyFormalizationRepository
from app.db.session import create_database_engine, create_session_factory, init_db
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app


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


class ReviewApiTests(unittest.TestCase):
    def make_repository(
        self,
        tmp_dir: str,
    ) -> tuple[SqlAlchemyFormalizationRepository, Any]:
        database_url = f"sqlite:///{Path(tmp_dir) / 'phase6.sqlite3'}"
        engine = create_database_engine(database_url)
        init_db(engine)
        session_factory = create_session_factory(engine)
        return SqlAlchemyFormalizationRepository(session_factory), session_factory

    def make_pipeline(
        self,
        repository: SqlAlchemyFormalizationRepository,
    ) -> FormalizationPipeline:
        return FormalizationPipeline(
            repository=repository,
            llm_client=LLMClient(MockLLMProvider()),
            lean_checker=passing_lean_checker,
        )

    def test_accept_valid_reviewed_candidate_writes_review_trusted_record_and_status(self) -> None:
        import asyncio

        asyncio.run(
            self._test_accept_valid_reviewed_candidate_writes_review_trusted_record_and_status()
        )

    async def _test_accept_valid_reviewed_candidate_writes_review_trusted_record_and_status(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )
            candidate_id = task.best_candidate.candidate_id
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.post(
                    f"/review/{candidate_id}/accept",
                    json={"accepted_by": "reviewer-1", "notes": "Matches the statement."},
                )

            self.assertEqual(response.status_code, 200)
            payload = response.json()
            self.assertEqual(payload["candidate_id"], candidate_id)
            self.assertEqual(payload["task_id"], task.task_id)
            self.assertEqual(payload["decision"], "ACCEPTED")
            self.assertEqual(payload["task_status"], TaskStatus.HUMAN_ACCEPTED.value)
            self.assertTrue(payload["review_id"])
            self.assertTrue(payload["accepted_formalization_id"])
            self.assertEqual(payload["notes"], "Matches the statement.")
            self.assertEqual(payload["validation_verdict"], "HIGH_CONFIDENCE")
            self.assertGreaterEqual(payload["validation_score"], 0.88)

            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task.task_id)
                self.assertEqual(task_row.status, TaskStatus.HUMAN_ACCEPTED.value)
                review = session.query(HumanReviewModel).one()
                self.assertEqual(review.candidate_id, candidate_id)
                self.assertEqual(review.reviewer, "reviewer-1")
                self.assertEqual(review.decision, "ACCEPTED")
                accepted = session.query(AcceptedFormalizationModel).one()
                self.assertEqual(accepted.id, payload["accepted_formalization_id"])
                self.assertEqual(accepted.candidate_id, candidate_id)
                self.assertEqual(accepted.accepted_by, "reviewer-1")

    def test_reject_writes_review_without_trusted_record_and_updates_status(self) -> None:
        import asyncio

        asyncio.run(
            self._test_reject_writes_review_without_trusted_record_and_updates_status()
        )

    async def _test_reject_writes_review_without_trusted_record_and_updates_status(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )
            candidate_id = task.best_candidate.candidate_id
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.post(
                    f"/review/{candidate_id}/reject",
                    json={
                        "rejected_by": "reviewer-2",
                        "reason": "The indexing interpretation is not acceptable.",
                    },
                )

            self.assertEqual(response.status_code, 200)
            payload = response.json()
            self.assertEqual(payload["decision"], "REJECTED")
            self.assertEqual(payload["task_status"], TaskStatus.REJECTED.value)
            self.assertIsNone(payload["accepted_formalization_id"])
            self.assertEqual(payload["reason"], "The indexing interpretation is not acceptable.")
            self.assertEqual(payload["validation_verdict"], "HIGH_CONFIDENCE")

            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task.task_id)
                self.assertEqual(task_row.status, TaskStatus.REJECTED.value)
                review = session.query(HumanReviewModel).one()
                self.assertEqual(review.candidate_id, candidate_id)
                self.assertEqual(review.reviewer, "reviewer-2")
                self.assertEqual(review.decision, "REJECTED")
                self.assertEqual(review.notes, "The indexing interpretation is not acceptable.")
                self.assertEqual(session.query(AcceptedFormalizationModel).count(), 0)

    def test_duplicate_accept_does_not_create_duplicate_trusted_records(self) -> None:
        import asyncio

        asyncio.run(self._test_duplicate_accept_does_not_create_duplicate_trusted_records())

    async def _test_duplicate_accept_does_not_create_duplicate_trusted_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )
            candidate_id = task.best_candidate.candidate_id
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                first = await client.post(
                    f"/review/{candidate_id}/accept",
                    json={"accepted_by": "reviewer-1"},
                )
                second = await client.post(
                    f"/review/{candidate_id}/accept",
                    json={"accepted_by": "reviewer-1"},
                )

            self.assertEqual(first.status_code, 200)
            self.assertEqual(second.status_code, 409)
            self.assertIn("already been accepted", second.json()["detail"])
            with session_factory() as session:
                self.assertEqual(session.query(AcceptedFormalizationModel).count(), 1)
                self.assertEqual(session.query(HumanReviewModel).count(), 1)

    def test_accept_missing_candidate_returns_404(self) -> None:
        import asyncio

        asyncio.run(self._test_accept_missing_candidate_returns_404())

    async def _test_accept_missing_candidate_returns_404(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.post(
                    "/review/missing-candidate/accept",
                    json={"accepted_by": "reviewer-1"},
                )

            self.assertEqual(response.status_code, 404)

    def test_accept_blank_reviewer_returns_422_and_does_not_write_review(self) -> None:
        import asyncio

        asyncio.run(self._test_accept_blank_reviewer_returns_422_and_does_not_write_review())

    async def _test_accept_blank_reviewer_returns_422_and_does_not_write_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )
            candidate_id = task.best_candidate.candidate_id
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.post(
                    f"/review/{candidate_id}/accept",
                    json={"accepted_by": "   "},
                )

            self.assertEqual(response.status_code, 422)
            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task.task_id)
                self.assertEqual(task_row.status, TaskStatus.HUMAN_REVIEW.value)
                self.assertEqual(session.query(AcceptedFormalizationModel).count(), 0)
                self.assertEqual(session.query(HumanReviewModel).count(), 0)

    def test_reject_blank_reason_returns_422_and_does_not_write_review(self) -> None:
        import asyncio

        asyncio.run(self._test_reject_blank_reason_returns_422_and_does_not_write_review())

    async def _test_reject_blank_reason_returns_422_and_does_not_write_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )
            candidate_id = task.best_candidate.candidate_id
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.post(
                    f"/review/{candidate_id}/reject",
                    json={"rejected_by": "reviewer-1", "reason": "   "},
                )

            self.assertEqual(response.status_code, 422)
            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task.task_id)
                self.assertEqual(task_row.status, TaskStatus.HUMAN_REVIEW.value)
                self.assertEqual(session.query(AcceptedFormalizationModel).count(), 0)
                self.assertEqual(session.query(HumanReviewModel).count(), 0)

    def test_accept_candidate_without_validation_run_returns_409(self) -> None:
        import asyncio

        asyncio.run(self._test_accept_candidate_without_validation_run_returns_409())

    async def _test_accept_candidate_without_validation_run_returns_409(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            task_id, candidate_id = self.create_candidate_without_validation(repository)
            pipeline = self.make_pipeline(repository)
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.post(
                    f"/review/{candidate_id}/accept",
                    json={"accepted_by": "reviewer-1"},
                )

            self.assertEqual(response.status_code, 409)
            self.assertIn("without validation", response.json()["detail"])
            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task_id)
                self.assertEqual(task_row.status, TaskStatus.HUMAN_REVIEW.value)
                self.assertEqual(session.query(AcceptedFormalizationModel).count(), 0)
                self.assertEqual(session.query(HumanReviewModel).count(), 0)

    def test_accept_candidate_with_rejected_validation_returns_409(self) -> None:
        import asyncio

        asyncio.run(self._test_accept_candidate_with_rejected_validation_returns_409())

    async def _test_accept_candidate_with_rejected_validation_returns_409(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            task_id, candidate_id = self.create_candidate_without_validation(repository)
            self.save_validation_run(repository, candidate_id, verdict="REJECTED")
            pipeline = self.make_pipeline(repository)
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.post(
                    f"/review/{candidate_id}/accept",
                    json={"accepted_by": "reviewer-1"},
                )

            self.assertEqual(response.status_code, 409)
            self.assertIn("HUMAN_REVIEW or HIGH_CONFIDENCE", response.json()["detail"])
            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task_id)
                self.assertEqual(task_row.status, TaskStatus.HUMAN_REVIEW.value)
                self.assertEqual(session.query(AcceptedFormalizationModel).count(), 0)
                self.assertEqual(session.query(HumanReviewModel).count(), 0)

    def test_accept_candidate_with_needs_repair_validation_returns_409(self) -> None:
        import asyncio

        asyncio.run(self._test_accept_candidate_with_needs_repair_validation_returns_409())

    async def _test_accept_candidate_with_needs_repair_validation_returns_409(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            task_id, candidate_id = self.create_candidate_without_validation(repository)
            self.save_validation_run(
                repository,
                candidate_id,
                verdict="NEEDS_REPAIR",
                normalized_score=0.6,
            )
            pipeline = self.make_pipeline(repository)
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.post(
                    f"/review/{candidate_id}/accept",
                    json={"accepted_by": "reviewer-1"},
                )

            self.assertEqual(response.status_code, 409)
            self.assertIn("HUMAN_REVIEW or HIGH_CONFIDENCE", response.json()["detail"])
            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task_id)
                self.assertEqual(task_row.status, TaskStatus.HUMAN_REVIEW.value)
                self.assertEqual(session.query(AcceptedFormalizationModel).count(), 0)
                self.assertEqual(session.query(HumanReviewModel).count(), 0)

    def test_reject_already_accepted_candidate_returns_409(self) -> None:
        import asyncio

        asyncio.run(self._test_reject_already_accepted_candidate_returns_409())

    async def _test_reject_already_accepted_candidate_returns_409(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )
            candidate_id = task.best_candidate.candidate_id
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                accepted = await client.post(
                    f"/review/{candidate_id}/accept",
                    json={"accepted_by": "reviewer-1"},
                )
                rejected = await client.post(
                    f"/review/{candidate_id}/reject",
                    json={"rejected_by": "reviewer-2", "reason": "Changed my mind."},
                )

            self.assertEqual(accepted.status_code, 200)
            self.assertEqual(rejected.status_code, 409)
            self.assertIn("already been accepted", rejected.json()["detail"])
            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task.task_id)
                self.assertEqual(task_row.status, TaskStatus.HUMAN_ACCEPTED.value)
                self.assertEqual(session.query(AcceptedFormalizationModel).count(), 1)
                self.assertEqual(session.query(HumanReviewModel).count(), 1)

    def create_candidate_without_validation(
        self,
        repository: SqlAlchemyFormalizationRepository,
    ) -> tuple[str, str]:
        task_id = "task-without-validation"
        candidate_id = "candidate-without-validation"
        repository.create_task(
            {
                "task_id": task_id,
                "status": TaskStatus.HUMAN_REVIEW.value,
                "original_problem": "The sum of the first n odd numbers is n squared.",
                "language_hint": "en",
                "domain_hint": "number_theory",
                "max_candidates": 1,
                "canonical_english": (
                    "For every natural number n, the sum of the first n odd numbers is n squared."
                ),
            }
        )
        repository.save_lean_candidate(
            task_id,
            {
                "candidate_id": candidate_id,
                "theorem_name": "number_theory_sum_first_n_odd_numbers",
                "lean_code": ODD_SUM_LEAN,
                "imports": ["Mathlib"],
                "formalization_notes": [],
                "possible_issues": [],
                "confidence": 0.9,
            },
        )
        return task_id, candidate_id

    def save_validation_run(
        self,
        repository: SqlAlchemyFormalizationRepository,
        candidate_id: str,
        *,
        verdict: str,
        normalized_score: float = 0.0,
    ) -> None:
        repository.save_validation_run(
            candidate_id,
            {
                "lean_typecheck_passed": True,
                "hard_gates_passed": verdict != "REJECTED",
                "hidden_assumption_passed": verdict != "REJECTED",
                "roundtrip_passed": None,
                "critic_passed": None,
                "small_test_passed": None,
                "retrieval_consistency_passed": None,
                "score": normalized_score,
                "normalized_score": normalized_score,
                "verdict": verdict,
                "report": {"warnings": ["test validation run"]},
            },
        )


if __name__ == "__main__":
    unittest.main()
