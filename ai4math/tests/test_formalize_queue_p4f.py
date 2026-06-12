from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import tempfile
import threading
import unittest
from pathlib import Path

from app.core.config import AppSettings, ConfigurationError, load_settings
from app.core.formalize_queue import FormalizeQueueConfig, FormalizeQueueService
from app.core.formalize_queue_admin import (
    recover_running_queue_job,
    recover_stale_queue_jobs,
    summarize_queue,
)
from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.core.status import TaskStatus
from app.db.models import FormalizeQueueJobModel
from app.db.repositories import (
    InMemoryFormalizationRepository,
    SqlAlchemyFormalizationRepository,
)
from app.db.session import create_database_engine, create_session_factory, init_db
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app
from tests.test_formalize_queue import passing_lean_checker


class FormalizeQueueP4FTests(unittest.TestCase):
    def test_app_factory_passes_heartbeat_config_to_queue(self) -> None:
        repository = InMemoryFormalizationRepository()
        pipeline = self.make_pipeline(repository)
        app = create_app(
            pipeline=pipeline,
            settings=AppSettings(
                formalize_queue_lease_seconds=9.0,
                formalize_queue_lease_heartbeat_seconds=2.0,
            ),
        )

        queue = app.state.formalize_queue
        self.assertIsNotNone(queue)
        self.assertEqual(queue.config.lease_seconds, 9.0)
        self.assertEqual(queue.config.lease_heartbeat_seconds, 2.0)

    def test_invalid_heartbeat_config_is_rejected(self) -> None:
        with self.assertRaisesRegex(
            ConfigurationError,
            "AI4MATH_FORMALIZE_QUEUE_LEASE_HEARTBEAT_SECONDS",
        ):
            load_settings(
                {
                    "AI4MATH_FORMALIZE_QUEUE_LEASE_SECONDS": "10",
                    "AI4MATH_FORMALIZE_QUEUE_LEASE_HEARTBEAT_SECONDS": "10",
                }
            )
        with self.assertRaisesRegex(ValueError, "lease_heartbeat_seconds"):
            FormalizeQueueConfig(
                lease_seconds=10.0,
                lease_heartbeat_seconds=10.0,
            )

    def test_heartbeat_refreshes_running_job_lease(self) -> None:
        asyncio.run(self._test_heartbeat_refreshes_running_job_lease())

    async def _test_heartbeat_refreshes_running_job_lease(self) -> None:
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
            repository, session_factory = self.make_sql_repository(tmp_dir)
            pipeline = SlowPipeline(
                repository=repository,
                llm_client=LLMClient(MockLLMProvider()),
                lean_checker=passing_lean_checker,
            )
            queue = FormalizeQueueService(
                pipeline,
                config=FormalizeQueueConfig(
                    max_concurrent=1,
                    queue_max_size=2,
                    lease_seconds=0.3,
                    lease_heartbeat_seconds=0.05,
                    poll_seconds=0.01,
                ),
            )

            payload = await queue.submit(FormalizationInput(problem="safe test"))
            for _index in range(200):
                if started.is_set():
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(started.is_set())

            initial_lease = self.get_job_lease(session_factory, payload["task_id"])
            self.assertIsNotNone(initial_lease)
            refreshed_lease = initial_lease
            for _index in range(200):
                await asyncio.sleep(0.02)
                refreshed_lease = self.get_job_lease(session_factory, payload["task_id"])
                if refreshed_lease is not None and refreshed_lease > initial_lease:
                    break

            self.assertIsNotNone(refreshed_lease)
            assert refreshed_lease is not None
            assert initial_lease is not None
            self.assertGreater(refreshed_lease, initial_lease)

            release.set()
            await queue.wait_until_idle()
            await queue.shutdown()

    def test_owner_guarded_lifecycle_rejects_mismatched_in_memory_owner(self) -> None:
        repository = InMemoryFormalizationRepository()
        pipeline = self.make_pipeline(repository)
        task = self.create_queued_task(pipeline, repository)
        now = datetime(2026, 6, 10, tzinfo=timezone.utc)

        claimed = repository.claim_next_formalize_queue_job(
            "worker-1",
            lease_seconds=30,
            now=now,
        )
        self.assertIsNotNone(claimed)

        self.assertIsNone(
            repository.refresh_formalize_queue_job_lease(
                task.task_id,
                "worker-2",
                lease_seconds=30,
                now=now + timedelta(seconds=1),
            )
        )
        self.assertIsNone(
            repository.complete_formalize_queue_job_if_locked(task.task_id, "worker-2")
        )
        self.assertIsNone(
            repository.fail_formalize_queue_job_if_locked(
                task.task_id,
                "worker-2",
                {"error_type": "wrong_owner"},
            )
        )

        summary = repository.summarize_formalize_queue_jobs(now + timedelta(seconds=1))
        self.assertEqual(summary["running_count"], 1)
        completed = repository.complete_formalize_queue_job_if_locked(
            task.task_id,
            "worker-1",
        )
        self.assertIsNotNone(completed)
        assert completed is not None
        self.assertEqual(completed["state"], "SUCCEEDED")

    def test_owner_guarded_lifecycle_rejects_mismatched_sql_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_sql_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = self.create_queued_task(pipeline, repository)
            now = datetime(2026, 6, 10, tzinfo=timezone.utc)

            claimed = repository.claim_next_formalize_queue_job(
                "worker-1",
                lease_seconds=30,
                now=now,
            )
            self.assertIsNotNone(claimed)

            self.assertIsNone(
                repository.refresh_formalize_queue_job_lease(
                    task.task_id,
                    "worker-2",
                    lease_seconds=30,
                    now=now + timedelta(seconds=1),
                )
            )
            self.assertIsNone(
                repository.complete_formalize_queue_job_if_locked(
                    task.task_id,
                    "worker-2",
                )
            )
            self.assertIsNone(
                repository.fail_formalize_queue_job_if_locked(
                    task.task_id,
                    "worker-2",
                    {"error_type": "wrong_owner"},
                )
            )

            with session_factory() as session:
                job = session.get(FormalizeQueueJobModel, task.task_id)
                self.assertIsNotNone(job)
                assert job is not None
                self.assertEqual(job.state, "RUNNING")
                self.assertEqual(job.locked_by, "worker-1")

            failed = repository.fail_formalize_queue_job_if_locked(
                task.task_id,
                "worker-1",
                {"error_type": "worker_error"},
            )
            self.assertIsNotNone(failed)
            assert failed is not None
            self.assertEqual(failed["state"], "FAILED")

    def test_queue_admin_summary_dry_run_and_apply_stale_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_sql_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            stale = self.create_queued_task(pipeline, repository)
            fresh = self.create_queued_task(pipeline, repository)
            queued = self.create_queued_task(pipeline, repository)
            base = datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc)

            repository.claim_next_formalize_queue_job(
                "stale-worker",
                lease_seconds=10,
                now=base,
            )
            repository.claim_next_formalize_queue_job(
                "fresh-worker",
                lease_seconds=30,
                now=base + timedelta(seconds=1),
            )
            recovery_now = base + timedelta(seconds=12)

            summary = summarize_queue(repository, now=recovery_now)
            self.assertEqual(summary["operation"], "summary")
            self.assertEqual(summary["summary"]["queued_count"], 1)
            self.assertEqual(summary["summary"]["running_count"], 2)
            self.assertEqual(summary["summary"]["stale_running_count"], 1)
            self.assertEqual(summary["summary"]["queued"], 1)
            self.assertEqual(summary["summary"]["running"], 2)
            self.assertEqual(summary["summary"]["stale"], 1)
            active_jobs = summary["summary"]["active_jobs"]
            self.assertEqual(len(active_jobs), 3)
            by_task_id = {job["task_id"]: job for job in active_jobs}
            self.assertEqual(by_task_id[stale.task_id]["state"], "RUNNING")
            self.assertTrue(by_task_id[stale.task_id]["stale"])
            self.assertEqual(by_task_id[queued.task_id]["state"], "QUEUED")
            self.assertEqual(by_task_id[queued.task_id]["queue_position"], 1)
            self.assertIn("age_seconds", by_task_id[queued.task_id])
            self.assertIn("lease_expires_at", by_task_id[stale.task_id])
            self.assertIn("attempt_count", by_task_id[stale.task_id])

            dry_run = recover_stale_queue_jobs(
                repository,
                now=recovery_now,
                apply=False,
            )
            self.assertTrue(dry_run["dry_run"])
            self.assertEqual(dry_run["recovery"]["requeued_count"], 0)
            self.assertEqual(dry_run["recovery"]["stale_task_ids"], [stale.task_id])

            with session_factory() as session:
                stale_job = session.get(FormalizeQueueJobModel, stale.task_id)
                self.assertIsNotNone(stale_job)
                assert stale_job is not None
                self.assertEqual(stale_job.state, "RUNNING")
                self.assertEqual(stale_job.locked_by, "stale-worker")

            applied = recover_stale_queue_jobs(
                repository,
                now=recovery_now,
                apply=True,
            )
            self.assertFalse(applied["dry_run"])
            self.assertEqual(applied["recovery"]["requeued_count"], 1)
            self.assertEqual(applied["summary_after"]["queued_count"], 2)
            self.assertEqual(applied["summary_after"]["running_count"], 1)
            self.assertEqual(applied["summary_after"]["stale_running_count"], 0)

            with session_factory() as session:
                stale_job = session.get(FormalizeQueueJobModel, stale.task_id)
                fresh_job = session.get(FormalizeQueueJobModel, fresh.task_id)
                queued_job = session.get(FormalizeQueueJobModel, queued.task_id)
                self.assertIsNotNone(stale_job)
                self.assertIsNotNone(fresh_job)
                self.assertIsNotNone(queued_job)
                assert stale_job is not None
                assert fresh_job is not None
                assert queued_job is not None
                self.assertEqual(stale_job.state, "QUEUED")
                self.assertIsNone(stale_job.locked_by)
                self.assertIsNone(stale_job.lease_expires_at)
                self.assertEqual(fresh_job.state, "RUNNING")
                self.assertEqual(fresh_job.locked_by, "fresh-worker")
                self.assertEqual(queued_job.state, "QUEUED")

    def test_recover_running_dry_run_and_apply_specific_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_sql_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            target = self.create_queued_task(pipeline, repository)
            other = self.create_queued_task(pipeline, repository)
            base = datetime(2026, 6, 12, 12, 0, tzinfo=timezone.utc)

            repository.claim_next_formalize_queue_job(
                "target-worker",
                lease_seconds=30,
                now=base,
            )
            repository.claim_next_formalize_queue_job(
                "other-worker",
                lease_seconds=30,
                now=base,
            )

            dry_run = recover_running_queue_job(
                repository,
                task_id=target.task_id,
                now=base + timedelta(seconds=1),
                apply=False,
            )
            self.assertTrue(dry_run["dry_run"])
            self.assertEqual(dry_run["recovery"]["requeued_count"], 0)
            self.assertTrue(dry_run["recovery"]["was_running"])

            with session_factory() as session:
                target_job = session.get(FormalizeQueueJobModel, target.task_id)
                self.assertIsNotNone(target_job)
                assert target_job is not None
                self.assertEqual(target_job.state, "RUNNING")
                self.assertEqual(target_job.locked_by, "target-worker")

            applied = recover_running_queue_job(
                repository,
                task_id=target.task_id,
                now=base + timedelta(seconds=2),
                apply=True,
            )
            self.assertFalse(applied["dry_run"])
            self.assertEqual(applied["recovery"]["requeued_count"], 1)
            self.assertEqual(applied["summary_after"]["queued_count"], 1)
            self.assertEqual(applied["summary_after"]["running_count"], 1)

            with session_factory() as session:
                target_job = session.get(FormalizeQueueJobModel, target.task_id)
                other_job = session.get(FormalizeQueueJobModel, other.task_id)
                self.assertIsNotNone(target_job)
                self.assertIsNotNone(other_job)
                assert target_job is not None
                assert other_job is not None
                self.assertEqual(target_job.state, "QUEUED")
                self.assertIsNone(target_job.locked_by)
                self.assertIsNone(target_job.lease_expires_at)
                self.assertEqual(other_job.state, "RUNNING")
                self.assertEqual(other_job.locked_by, "other-worker")

    def make_pipeline(self, repository) -> FormalizationPipeline:  # type: ignore[no-untyped-def]
        return FormalizationPipeline(
            repository=repository,
            llm_client=LLMClient(MockLLMProvider()),
            lean_checker=passing_lean_checker,
        )

    def make_sql_repository(
        self,
        tmp_dir: str,
    ) -> tuple[SqlAlchemyFormalizationRepository, object]:
        database_url = f"sqlite:///{Path(tmp_dir) / 'queue.sqlite3'}"
        engine = create_database_engine(database_url)
        init_db(engine)
        session_factory = create_session_factory(engine)
        return SqlAlchemyFormalizationRepository(session_factory), session_factory

    def create_queued_task(
        self,
        pipeline: FormalizationPipeline,
        repository,
    ):
        task = pipeline.create_task(
            FormalizationInput(problem="The sum of the first n odd numbers."),
            status=TaskStatus.PENDING,
        )
        repository.enqueue_formalize_task(task.task_id)
        return task

    def get_job_lease(self, session_factory, task_id: str):  # type: ignore[no-untyped-def]
        with session_factory() as session:
            job = session.get(FormalizeQueueJobModel, task_id)
            self.assertIsNotNone(job)
            assert job is not None
            return job.lease_expires_at


if __name__ == "__main__":
    unittest.main()
