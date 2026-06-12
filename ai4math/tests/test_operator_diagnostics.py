from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alembic import command

from app.core.config import AppSettings
from app.core.operator_diagnostics import (
    run_operator_diagnostics,
    verify_sqlite_backup_restore_readiness,
    main as diagnostics_main,
)
from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.core.status import TaskStatus
from app.db.repositories import SqlAlchemyFormalizationRepository
from app.db.session import create_database_engine, create_session_factory
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app
from deploy.p4_preflight import alembic_config
from tests.test_formalize_queue import passing_lean_checker


REPO_ROOT = Path(__file__).resolve().parents[1]
FAKE_OPENAI_KEY = "sk-diagnosticunittestsecret123456"
FAKE_PRODUCT_KEY = "diagnostic-product-secret"
FAKE_REDIS_URL = "redis://default:diagnostic-redis-secret@localhost:6379/0"


class OperatorDiagnosticsTests(unittest.TestCase):
    def test_cli_json_does_not_leak_secret_values_or_raw_database_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            database_url = self.create_migrated_database(tmp_dir, "diagnostics.sqlite3")
            stdout = io.StringIO()
            fake_env = {
                "AI4MATH_LLM_PROVIDER": "openai",
                "OPENAI_API_KEY": FAKE_OPENAI_KEY,
                "AI4MATH_REQUIRE_API_KEY": "true",
                "AI4MATH_API_KEYS": FAKE_PRODUCT_KEY,
                "AI4MATH_RATE_LIMIT_ENABLED": "true",
                "AI4MATH_RATE_LIMIT_BACKEND": "redis",
                "AI4MATH_REDIS_URL": FAKE_REDIS_URL,
            }

            with patch.dict(os.environ, fake_env, clear=True):
                with contextlib.redirect_stdout(stdout):
                    exit_code = diagnostics_main(
                        ["--repo-root", str(REPO_ROOT), "--database-url", database_url]
                    )

            output = stdout.getvalue()
            payload = json.loads(output)
            self.assertEqual(exit_code, 0, output)
            self.assertTrue(payload["ok"], output)
            self.assertEqual(payload["checks"]["config"]["database_kind"], "sqlite")
            self.assertEqual(payload["checks"]["config"]["product_key_count"], 1)
            self.assertTrue(payload["checks"]["config"]["redis_configured"])
            self.assertEqual(payload["checks"]["config"]["llm_bad_response_retries"], 1)
            self.assertEqual(
                payload["checks"]["config"]["lean_import_strategy"],
                "generated_with_mathlib_fallback",
            )
            self.assertTrue(payload["checks"]["config"]["lean_fast_path_enabled"])
            self.assertNotIn(database_url, output)
            self.assertNotIn("sqlite:///", output)
            self.assertNotIn(FAKE_OPENAI_KEY, output)
            self.assertNotIn(FAKE_PRODUCT_KEY, output)
            self.assertNotIn("diagnostic-redis-secret", output)
            self.assertNotIn(FAKE_REDIS_URL, output)

    def test_sqlite_restore_readiness_uses_temp_copy_and_preserves_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / "backup.sqlite3"
            database_url = self.create_migrated_database(tmp_dir, db_path.name)
            self.assertTrue(database_url.endswith(str(db_path)))
            stat_before = db_path.stat()

            result = verify_sqlite_backup_restore_readiness(
                db_path,
                repo_root=REPO_ROOT,
            )

            stat_after = db_path.stat()
            self.assertTrue(result["ok"], result)
            self.assertTrue(result["copied_to_temp"])
            self.assertTrue(result["source_unchanged"])
            self.assertTrue(result["sqlite_integrity"]["ok"])
            self.assertTrue(result["schema_or_alembic_ok"])
            self.assertEqual(stat_before.st_size, stat_after.st_size)
            self.assertEqual(stat_before.st_mtime_ns, stat_after.st_mtime_ns)

    def test_missing_backup_path_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            database_url = self.create_migrated_database(tmp_dir, "diagnostics.sqlite3")
            missing_path = Path(tmp_dir) / "missing-backup.sqlite3"

            direct = verify_sqlite_backup_restore_readiness(
                missing_path,
                repo_root=REPO_ROOT,
            )
            self.assertFalse(direct["ok"])
            self.assertEqual(direct["backup_path_status"], "missing")

            result = run_operator_diagnostics(
                settings=AppSettings(database_url=database_url),
                repo_root=REPO_ROOT,
                sqlite_backup_path=missing_path,
            )
            self.assertEqual(result.exit_code, 1)
            self.assertFalse(result.payload["ok"])
            self.assertEqual(
                result.payload["checks"]["sqlite_restore_readiness"][
                    "backup_path_status"
                ],
                "missing",
            )

    def test_env_file_paths_are_rejected_as_backup_or_sqlite_database(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            env_file = Path(tmp_dir) / ".env.production"
            env_file.write_text("OPENAI_API_KEY=sk-should-not-be-read\n", encoding="utf-8")

            backup = verify_sqlite_backup_restore_readiness(
                env_file,
                repo_root=REPO_ROOT,
            )
            self.assertFalse(backup["ok"])
            self.assertEqual(backup["backup_path_status"], "forbidden_env_file")
            self.assertIn("refusing to read .env.production", backup["error"])

            result = run_operator_diagnostics(
                settings=AppSettings(database_url=f"sqlite:///{env_file}"),
                repo_root=REPO_ROOT,
            )
            self.assertEqual(result.exit_code, 1)
            self.assertFalse(result.payload["ok"])
            self.assertIn(
                "refusing to read .env.production",
                json.dumps(result.payload, default=str),
            )

    def test_stale_queue_jobs_warn_by_default_and_fail_when_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            database_url = self.create_migrated_database(tmp_dir, "queue.sqlite3")
            repository = self.make_repository(database_url)
            pipeline = FormalizationPipeline(
                repository=repository,
                llm_client=LLMClient(MockLLMProvider()),
                lean_checker=passing_lean_checker,
            )
            task = pipeline.create_task(
                FormalizationInput(problem="The sum of the first n odd numbers."),
                status=TaskStatus.PENDING,
            )
            repository.enqueue_formalize_task(task.task_id)
            repository.claim_next_formalize_queue_job(
                "stale-worker",
                lease_seconds=10,
                now=datetime(2020, 1, 1, tzinfo=timezone.utc),
            )

            warning_result = run_operator_diagnostics(
                settings=AppSettings(database_url=database_url),
                repo_root=REPO_ROOT,
            )
            self.assertEqual(warning_result.exit_code, 0, warning_result.payload)
            self.assertTrue(warning_result.payload["ok"])
            self.assertEqual(
                warning_result.payload["checks"]["queue"]["summary"][
                    "stale_running_count"
                ],
                1,
            )
            active_jobs = warning_result.payload["checks"]["queue"]["summary"][
                "active_jobs"
            ]
            self.assertEqual(active_jobs[0]["task_id"], task.task_id)
            self.assertEqual(active_jobs[0]["state"], "RUNNING")
            self.assertIn("age_seconds", active_jobs[0])
            self.assertTrue(warning_result.payload["warnings"])

            fail_result = run_operator_diagnostics(
                settings=AppSettings(database_url=database_url),
                repo_root=REPO_ROOT,
                fail_on_stale=True,
            )
            self.assertEqual(fail_result.exit_code, 1)
            self.assertFalse(fail_result.payload["ok"])
            self.assertTrue(fail_result.payload["errors"])

    def test_health_remains_lightweight_and_not_diagnostics(self) -> None:
        app = create_app(settings=AppSettings(async_formalize_enabled=False))
        health_routes = [
            route
            for route in app.routes
            if getattr(route, "path", None) == "/health"
        ]
        diagnostic_routes = [
            route
            for route in app.routes
            if "diagnostic" in str(getattr(route, "path", "")).lower()
            or "metrics" in str(getattr(route, "path", "")).lower()
        ]

        self.assertEqual(len(health_routes), 1)
        self.assertEqual(diagnostic_routes, [])
        self.assertEqual(app.state.settings.async_formalize_enabled, False)

    def create_migrated_database(self, tmp_dir: str, file_name: str) -> str:
        database_url = f"sqlite:///{Path(tmp_dir) / file_name}"
        config = alembic_config(REPO_ROOT, database_url)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            command.upgrade(config, "head")
        return database_url

    def make_repository(self, database_url: str) -> SqlAlchemyFormalizationRepository:
        engine = create_database_engine(database_url)
        return SqlAlchemyFormalizationRepository(create_session_factory(engine))


if __name__ == "__main__":
    unittest.main()
