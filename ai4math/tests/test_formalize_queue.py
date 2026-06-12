from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Callable

from app.core.formalize_queue import (
    FormalizeQueueConfig,
    FormalizeQueueFullError,
    FormalizeQueueService,
)
from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.core.status import TaskStatus
from app.db.models import FormalizeQueueJobModel, FormalizationTaskModel
from app.db.repositories import SqlAlchemyFormalizationRepository
from app.db.session import create_database_engine, create_session_factory, init_db
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider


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


class DurableFormalizeQueueTests(unittest.TestCase):
    def test_submit_persists_pending_task_and_queue_job(self) -> None:
        asyncio.run(self._test_submit_persists_pending_task_and_queue_job())

    async def _test_submit_persists_pending_task_and_queue_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            queue = self.make_queue(pipeline)

            payload = await queue.submit(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                    max_candidates=1,
                )
            )

            with session_factory() as session:
                task = session.get(FormalizationTaskModel, payload["task_id"])
                job = session.get(FormalizeQueueJobModel, payload["task_id"])
                self.assertIsNotNone(task)
                self.assertIsNotNone(job)
                assert task is not None
                assert job is not None
                self.assertEqual(task.status, TaskStatus.PENDING.value)
                self.assertEqual(job.state, "QUEUED")
                self.assertEqual(job.attempt_count, 0)
                self.assertIsNone(job.locked_by)

            await queue.shutdown()

    def test_worker_claims_db_job_and_completes_it(self) -> None:
        asyncio.run(self._test_worker_claims_db_job_and_completes_it())

    async def _test_worker_claims_db_job_and_completes_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            queue = self.make_queue(pipeline)

            payload = await queue.submit(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                    max_candidates=1,
                )
            )
            await queue.wait_until_idle()

            with session_factory() as session:
                task = session.get(FormalizationTaskModel, payload["task_id"])
                job = session.get(FormalizeQueueJobModel, payload["task_id"])
                self.assertIsNotNone(task)
                self.assertIsNotNone(job)
                assert task is not None
                assert job is not None
                self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW.value)
                self.assertEqual(job.state, "SUCCEEDED")
                self.assertEqual(job.attempt_count, 1)
                self.assertIsNone(job.locked_by)
                self.assertIsNone(job.lease_expires_at)
                self.assertIsNotNone(job.started_at)
                self.assertIsNotNone(job.finished_at)

            await queue.shutdown()

    def test_queued_job_recovers_across_service_instances(self) -> None:
        asyncio.run(self._test_queued_job_recovers_across_service_instances())

    async def _test_queued_job_recovers_across_service_instances(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            database_url = f"sqlite:///{Path(tmp_dir) / 'queue.sqlite3'}"
            repository1, _session_factory1 = self.make_repository_from_url(database_url)
            pipeline1 = self.make_pipeline(repository1)
            task = pipeline1.create_task(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                    max_candidates=1,
                ),
                status=TaskStatus.PENDING,
            )
            repository1.enqueue_formalize_task(task.task_id)

            repository2, session_factory2 = self.make_repository_from_url(database_url)
            pipeline2 = self.make_pipeline(repository2)
            queue2 = self.make_queue(pipeline2)

            await queue2.start()
            await queue2.wait_until_idle()

            with session_factory2() as session:
                task_row = session.get(FormalizationTaskModel, task.task_id)
                job = session.get(FormalizeQueueJobModel, task.task_id)
                self.assertIsNotNone(task_row)
                self.assertIsNotNone(job)
                assert task_row is not None
                assert job is not None
                self.assertEqual(task_row.status, TaskStatus.HUMAN_REVIEW.value)
                self.assertEqual(job.state, "SUCCEEDED")
                self.assertEqual(job.attempt_count, 1)

            await queue2.shutdown()

    def test_expired_running_lease_is_reclaimed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = self.create_queued_task(pipeline, repository)
            now = datetime(2026, 6, 9, tzinfo=timezone.utc)

            first = repository.claim_next_formalize_queue_job(
                "worker-1",
                lease_seconds=5,
                now=now,
            )
            self.assertIsNotNone(first)
            assert first is not None
            self.assertEqual(first["state"], "RUNNING")
            self.assertEqual(first["attempt_count"], 1)
            self.assertEqual(first["locked_by"], "worker-1")

            second = repository.claim_next_formalize_queue_job(
                "worker-2",
                lease_seconds=5,
                now=now + timedelta(seconds=6),
            )
            self.assertIsNotNone(second)
            assert second is not None
            self.assertEqual(second["task_id"], task.task_id)
            self.assertEqual(second["state"], "RUNNING")
            self.assertEqual(second["attempt_count"], 2)
            self.assertEqual(second["locked_by"], "worker-2")

    def test_non_expired_running_lease_is_not_double_claimed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            self.create_queued_task(pipeline, repository)
            now = datetime(2026, 6, 9, tzinfo=timezone.utc)

            first = repository.claim_next_formalize_queue_job(
                "worker-1",
                lease_seconds=5,
                now=now,
            )
            self.assertIsNotNone(first)

            second = repository.claim_next_formalize_queue_job(
                "worker-2",
                lease_seconds=5,
                now=now + timedelta(seconds=4),
            )
            self.assertIsNone(second)

    def test_concurrency_two_claims_distinct_queued_jobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task1 = self.create_queued_task(pipeline, repository)
            task2 = self.create_queued_task(pipeline, repository)
            now = datetime(2026, 6, 12, tzinfo=timezone.utc)

            first = repository.claim_next_formalize_queue_job(
                "worker-1",
                lease_seconds=30,
                now=now,
            )
            second = repository.claim_next_formalize_queue_job(
                "worker-2",
                lease_seconds=30,
                now=now,
            )
            third = repository.claim_next_formalize_queue_job(
                "worker-3",
                lease_seconds=30,
                now=now,
            )

            self.assertIsNotNone(first)
            self.assertIsNotNone(second)
            self.assertIsNone(third)
            assert first is not None
            assert second is not None
            self.assertEqual(
                {first["task_id"], second["task_id"]},
                {task1.task_id, task2.task_id},
            )
            self.assertEqual(first["state"], "RUNNING")
            self.assertEqual(second["state"], "RUNNING")
            self.assertNotEqual(first["locked_by"], second["locked_by"])

    def test_queue_full_uses_persisted_open_job_count(self) -> None:
        asyncio.run(self._test_queue_full_uses_persisted_open_job_count())

    async def _test_queue_full_uses_persisted_open_job_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            for _index in range(2):
                self.create_queued_task(pipeline, repository)
            queue = self.make_queue(
                pipeline,
                config=FormalizeQueueConfig(
                    max_concurrent=1,
                    queue_max_size=1,
                    lease_seconds=30,
                    poll_seconds=0.01,
                ),
            )

            with self.assertRaises(FormalizeQueueFullError):
                await queue.submit(
                    FormalizationInput(
                        problem="The sum of the first n odd numbers is n squared."
                    )
                )

            await queue.shutdown()

    def test_submit_returns_quickly_with_running_and_queued_jobs(self) -> None:
        asyncio.run(self._test_submit_returns_quickly_with_running_and_queued_jobs())

    async def _test_submit_returns_quickly_with_running_and_queued_jobs(self) -> None:
        started = threading.Event()
        release = threading.Event()

        class SlowPipeline(FormalizationPipeline):
            def run_existing_task(self, task):  # type: ignore[no-untyped-def]
                started.set()
                release.wait(timeout=5)
                task.set_status(TaskStatus.HUMAN_REVIEW)
                self.persist_task(task)
                return task

        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = SlowPipeline(
                repository=repository,
                llm_client=LLMClient(MockLLMProvider()),
                lean_checker=passing_lean_checker,
            )
            queue = self.make_queue(
                pipeline,
                config=FormalizeQueueConfig(
                    max_concurrent=2,
                    queue_max_size=2,
                    lease_seconds=30,
                    poll_seconds=0.01,
                ),
            )

            first = await queue.submit(
                FormalizationInput(problem="The sum of odd numbers is n squared.")
            )
            for _index in range(200):
                if started.is_set():
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(started.is_set())

            second = await queue.submit(
                FormalizationInput(problem="For every natural number n, n = n.")
            )
            started_at = asyncio.get_running_loop().time()
            third = await queue.submit(
                FormalizationInput(problem="For every integer z, z = z.")
            )
            elapsed = asyncio.get_running_loop().time() - started_at

            self.assertLess(elapsed, 0.5)
            summary = repository.summarize_formalize_queue_jobs()
            self.assertGreaterEqual(summary["running_count"], 1)
            self.assertGreaterEqual(summary["queued_count"], 1)
            self.assertTrue(first["task_id"])
            self.assertTrue(second["task_id"])
            self.assertTrue(third["task_id"])

            release.set()
            await queue.wait_until_idle()
            with session_factory() as session:
                jobs = session.query(FormalizeQueueJobModel).all()
                self.assertTrue(all(job.state == "SUCCEEDED" for job in jobs))

            await queue.shutdown()

    def test_worker_exception_marks_task_rejected_and_queue_job_failed(self) -> None:
        asyncio.run(self._test_worker_exception_marks_task_rejected_and_queue_job_failed())

    def test_shutdown_allows_in_flight_job_to_finish_and_complete_queue_job(self) -> None:
        asyncio.run(
            self._test_shutdown_allows_in_flight_job_to_finish_and_complete_queue_job()
        )

    async def _test_shutdown_allows_in_flight_job_to_finish_and_complete_queue_job(
        self,
    ) -> None:
        started = threading.Event()
        release = threading.Event()

        class SlowPipeline(FormalizationPipeline):
            def run_existing_task(self, task):  # type: ignore[no-untyped-def]
                started.set()
                release.wait(timeout=5)
                task.set_status(TaskStatus.HUMAN_REVIEW)
                self.persist_task(task)
                return task

        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = SlowPipeline(
                repository=repository,
                llm_client=LLMClient(MockLLMProvider()),
                lean_checker=passing_lean_checker,
            )
            queue = self.make_queue(pipeline)

            payload = await queue.submit(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared."
                )
            )
            for _index in range(200):
                if started.is_set():
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(started.is_set())

            shutdown_task = asyncio.create_task(queue.shutdown())
            await asyncio.sleep(0.05)
            self.assertFalse(shutdown_task.done())

            release.set()
            await asyncio.wait_for(shutdown_task, timeout=2)

            with session_factory() as session:
                task = session.get(FormalizationTaskModel, payload["task_id"])
                job = session.get(FormalizeQueueJobModel, payload["task_id"])
                self.assertIsNotNone(task)
                self.assertIsNotNone(job)
                assert task is not None
                assert job is not None
                self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW.value)
                self.assertEqual(job.state, "SUCCEEDED")
                self.assertIsNone(job.locked_by)
                self.assertIsNone(job.lease_expires_at)

    async def _test_worker_exception_marks_task_rejected_and_queue_job_failed(self) -> None:
        class CrashingPipeline(FormalizationPipeline):
            def run_existing_task(self, task):  # type: ignore[no-untyped-def]
                raise RuntimeError("worker boom")

        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = CrashingPipeline(
                repository=repository,
                llm_client=LLMClient(MockLLMProvider()),
                lean_checker=passing_lean_checker,
            )
            queue = self.make_queue(pipeline)

            payload = await queue.submit(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared."
                )
            )
            await queue.wait_until_idle()

            fetched = pipeline.get_task(payload["task_id"])
            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertEqual(fetched.status, TaskStatus.REJECTED)
            self.assertEqual(fetched.errors[0]["stage"], "worker")
            self.assertEqual(fetched.errors[0]["error_type"], "worker_error")

            with session_factory() as session:
                job = session.get(FormalizeQueueJobModel, payload["task_id"])
                self.assertIsNotNone(job)
                assert job is not None
                self.assertEqual(job.state, "FAILED")
                self.assertIsNone(job.locked_by)
                self.assertIsNone(job.lease_expires_at)
                self.assertEqual(job.last_error["error_type"], "worker_error")
                self.assertEqual(job.last_error["details"]["error"], "worker boom")

            await queue.shutdown()

    def make_repository(
        self,
        tmp_dir: str,
    ) -> tuple[SqlAlchemyFormalizationRepository, Callable]:
        database_url = f"sqlite:///{Path(tmp_dir) / 'queue.sqlite3'}"
        return self.make_repository_from_url(database_url)

    def make_repository_from_url(
        self,
        database_url: str,
    ) -> tuple[SqlAlchemyFormalizationRepository, Callable]:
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

    def make_queue(
        self,
        pipeline: FormalizationPipeline,
        *,
        config: FormalizeQueueConfig | None = None,
    ) -> FormalizeQueueService:
        return FormalizeQueueService(
            pipeline,
            config=config
            or FormalizeQueueConfig(
                max_concurrent=1,
                queue_max_size=2,
                lease_seconds=30,
                poll_seconds=0.01,
            ),
        )

    def create_queued_task(
        self,
        pipeline: FormalizationPipeline,
        repository: SqlAlchemyFormalizationRepository,
    ):
        task = pipeline.create_task(
            FormalizationInput(
                problem="The sum of the first n odd numbers is n squared.",
                domain_hint="number_theory",
                max_candidates=1,
            ),
            status=TaskStatus.PENDING,
        )
        repository.enqueue_formalize_task(task.task_id)
        return task


if __name__ == "__main__":
    unittest.main()
