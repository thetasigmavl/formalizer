from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect

from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.core.status import TaskStatus
from app.db.models import FormalizationTaskModel
from app.db.repositories import SqlAlchemyFormalizationRepository
from app.db.session import (
    create_database_engine,
    create_session_factory,
    init_db,
    should_use_sqlite_auto_create,
)
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider


CORE_TABLES = {
    "formalization_tasks",
    "formalize_queue_jobs",
    "normalized_intents",
    "retrieved_candidates",
    "lean_candidates",
    "validation_runs",
    "human_reviews",
    "accepted_formalizations",
    "alembic_version",
}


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


class DatabaseMigrationTests(unittest.TestCase):
    def test_alembic_upgrade_head_creates_core_tables_on_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            database_url = f"sqlite:///{Path(tmp_dir) / 'migration-smoke.sqlite3'}"

            self.upgrade_head(database_url)

            engine = create_database_engine(database_url)
            inspector = inspect(engine)
            self.assertTrue(CORE_TABLES.issubset(set(inspector.get_table_names())))

    def test_migration_created_schema_supports_repository_pipeline_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            database_url = f"sqlite:///{Path(tmp_dir) / 'repository.sqlite3'}"
            self.upgrade_head(database_url)
            engine = create_database_engine(database_url)
            session_factory = create_session_factory(engine)
            repository = SqlAlchemyFormalizationRepository(session_factory)
            pipeline = FormalizationPipeline(
                repository=repository,
                llm_client=LLMClient(MockLLMProvider()),
                lean_checker=passing_lean_checker,
            )

            task = pipeline.run(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared.",
                    domain_hint="number_theory",
                    max_candidates=1,
                )
            )
            fetched = pipeline.get_task(task.task_id)

            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertEqual(fetched.status, TaskStatus.HUMAN_REVIEW)
            self.assertEqual(fetched.best_candidate.candidate_id, task.best_candidate.candidate_id)
            self.assertEqual(fetched.validation_verdict, "HIGH_CONFIDENCE")
            repository.create_task(
                {
                    "task_id": "migration-queue-task",
                    "status": TaskStatus.PENDING.value,
                    "original_problem": "The sum of the first n odd numbers is n squared.",
                    "language_hint": "en",
                    "domain_hint": "number_theory",
                    "max_candidates": 1,
                    "timings": {"stages": []},
                }
            )
            repository.enqueue_formalize_task("migration-queue-task")
            claimed = repository.claim_next_formalize_queue_job(
                "migration-roundtrip-worker",
                lease_seconds=30,
            )
            self.assertIsNotNone(claimed)
            assert claimed is not None
            self.assertEqual(claimed["task_id"], "migration-queue-task")
            self.assertEqual(claimed["state"], "RUNNING")
            completed = repository.complete_formalize_queue_job("migration-queue-task")
            self.assertIsNotNone(completed)
            assert completed is not None
            self.assertEqual(completed["state"], "SUCCEEDED")
            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task.task_id)
                self.assertIsNotNone(task_row)
                assert task_row is not None
                self.assertEqual(task_row.status, TaskStatus.HUMAN_REVIEW.value)
                self.assertEqual(len(task_row.candidates), 1)
                self.assertEqual(len(task_row.candidates[0].validation_runs), 1)

    def test_migration_schema_contains_required_columns_and_unique_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            database_url = f"sqlite:///{Path(tmp_dir) / 'schema.sqlite3'}"
            self.upgrade_head(database_url)
            engine = create_database_engine(database_url)
            inspector = inspect(engine)

            self.assert_column_exists(inspector, "formalization_tasks", "timings")
            self.assert_column_exists(inspector, "formalize_queue_jobs", "task_id")
            self.assert_column_exists(inspector, "formalize_queue_jobs", "state")
            self.assert_column_exists(inspector, "formalize_queue_jobs", "lease_expires_at")
            self.assert_column_exists(inspector, "validation_runs", "report")
            self.assert_column_exists(inspector, "lean_candidates", "imports")
            queue_indexes = inspector.get_indexes("formalize_queue_jobs")
            self.assertTrue(
                any(
                    index["column_names"] == ["state", "lease_expires_at"]
                    for index in queue_indexes
                )
            )
            self.assertTrue(
                any(
                    index["column_names"] == ["locked_by", "task_id"]
                    for index in queue_indexes
                )
            )
            accepted_indexes = inspector.get_indexes("accepted_formalizations")
            self.assertTrue(
                any(
                    index["unique"]
                    and set(index["column_names"]) == {"candidate_id"}
                    for index in accepted_indexes
                )
            )

    def test_sqlite_init_db_compatibility_path_remains_usable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            database_url = f"sqlite:///{Path(tmp_dir) / 'local.sqlite3'}"
            engine = create_database_engine(database_url)
            init_db(engine)
            session_factory = create_session_factory(engine)
            repository = SqlAlchemyFormalizationRepository(session_factory)

            repository.create_task(
                {
                    "task_id": "sqlite-local-task",
                    "status": TaskStatus.CREATED.value,
                    "original_problem": "The sum of the first n odd numbers is n squared.",
                    "language_hint": "en",
                    "domain_hint": "number_theory",
                    "max_candidates": 1,
                    "timings": {"stages": []},
                }
            )

            fetched = repository.get_task("sqlite-local-task")
            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertEqual(fetched["status"], TaskStatus.CREATED.value)
            self.assertEqual(fetched["timings"], {"stages": []})

            repository.enqueue_formalize_task("sqlite-local-task")
            claimed = repository.claim_next_formalize_queue_job(
                "migration-test-worker",
                lease_seconds=30,
            )
            self.assertIsNotNone(claimed)
            assert claimed is not None
            self.assertEqual(claimed["task_id"], "sqlite-local-task")
            self.assertEqual(claimed["state"], "RUNNING")
            self.assertEqual(claimed["attempt_count"], 1)
            completed = repository.complete_formalize_queue_job("sqlite-local-task")
            self.assertIsNotNone(completed)
            assert completed is not None
            self.assertEqual(completed["state"], "SUCCEEDED")

    def test_auto_create_schema_is_limited_to_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            sqlite_engine = create_database_engine(
                f"sqlite:///{Path(tmp_dir) / 'auto-create.sqlite3'}"
            )
            postgres_like_engine = cast(
                Engine,
                SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
            )

            self.assertTrue(should_use_sqlite_auto_create(sqlite_engine))
            self.assertFalse(should_use_sqlite_auto_create(postgres_like_engine))

    def test_init_db_adds_timings_to_legacy_sqlite_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            engine = create_database_engine(
                f"sqlite:///{Path(tmp_dir) / 'old-schema.sqlite3'}"
            )
            with engine.begin() as connection:
                connection.exec_driver_sql(
                    """
                    CREATE TABLE formalization_tasks (
                        id VARCHAR(36) PRIMARY KEY,
                        original_problem TEXT NOT NULL,
                        status VARCHAR(64) NOT NULL
                    )
                    """
                )

            init_db(engine)

            inspector = inspect(engine)
            self.assert_column_exists(inspector, "formalization_tasks", "timings")

    def upgrade_head(self, database_url: str) -> None:
        config = Config("alembic.ini")
        config.set_main_option("sqlalchemy.url", database_url)
        command.upgrade(config, "head")

    def assert_column_exists(self, inspector: Any, table_name: str, column_name: str) -> None:
        columns = {column["name"] for column in inspector.get_columns(table_name)}
        self.assertIn(column_name, columns)


if __name__ == "__main__":
    unittest.main()
