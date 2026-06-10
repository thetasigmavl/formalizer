from __future__ import annotations

import contextlib
import io
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy import p4_preflight


REPO_ROOT = Path(__file__).resolve().parents[1]
FAKE_OPENAI_KEY = "sk-preflightunittestsecret123456"
FAKE_PRODUCT_KEY = "preflight-product-secret"
FAKE_REDIS_URL = "redis://default:redis-preflight-secret@localhost:6379/0"


class P4PreflightTests(unittest.TestCase):
    def test_run_preflight_uses_empty_explicit_env_without_real_env_files(self) -> None:
        results = p4_preflight.run_preflight(REPO_ROOT, env={})

        self.assertTrue(all(result.ok for result in results), results)
        by_label = {result.label: result for result in results}
        self.assertEqual(by_label["env:OPENAI_API_KEY"].message, "missing")
        self.assertEqual(by_label["env:AI4MATH_API_KEYS"].message, "missing")
        self.assertEqual(by_label["env:AI4MATH_REDIS_URL"].message, "missing")
        self.assertEqual(by_label["env:AI4MATH_OPENAI_BASE_URL"].message, "missing")
        self.assertIn(".env.local", by_label["env-files"].message)
        self.assertIn(".env.production", by_label["env-files"].message)

    def test_sqlite_alembic_smoke_reaches_head(self) -> None:
        results = p4_preflight.check_alembic_sqlite_smoke(REPO_ROOT)
        by_label = {result.label: result for result in results}

        self.assertTrue(by_label["alembic-upgrade-head"].ok, results)
        self.assertTrue(by_label["alembic-current"].ok, results)
        self.assertTrue(by_label["alembic-heads"].ok, results)
        self.assertIn("0002_formalize_queue_jobs", by_label["alembic-heads"].message)

    def test_main_reports_secret_presence_without_leaking_values(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        fake_env = {
            "OPENAI_API_KEY": FAKE_OPENAI_KEY,
            "AI4MATH_API_KEYS": FAKE_PRODUCT_KEY,
            "AI4MATH_REDIS_URL": FAKE_REDIS_URL,
            "AI4MATH_OPENAI_BASE_URL": "https://provider.example/v1",
        }

        with patch.dict(os.environ, fake_env, clear=True):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = p4_preflight.main(["--repo-root", str(REPO_ROOT)])

        output = stdout.getvalue() + stderr.getvalue()
        self.assertEqual(exit_code, 0, output)
        self.assertIn("env:OPENAI_API_KEY: ok: present", output)
        self.assertIn("env:AI4MATH_API_KEYS: ok: present", output)
        self.assertNotIn(FAKE_OPENAI_KEY, output)
        self.assertNotIn(FAKE_PRODUCT_KEY, output)
        self.assertNotIn("redis-preflight-secret", output)
        self.assertNotIn(FAKE_REDIS_URL, output)

    def test_env_file_arguments_are_rejected_without_reading_real_files(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()

        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            exit_code = p4_preflight.main(
                ["--repo-root", str(REPO_ROOT), "--env-file", ".env.production"]
            )

        output = stdout.getvalue() + stderr.getvalue()
        self.assertNotEqual(exit_code, 0)
        self.assertIn("refusing to read .env.production", output)
        self.assertNotIn(FAKE_OPENAI_KEY, output)
        self.assertNotIn(FAKE_PRODUCT_KEY, output)

    def test_secret_redaction_check_does_not_leak(self) -> None:
        results = p4_preflight.check_offline_settings()
        by_label = {result.label: result for result in results}

        self.assertTrue(by_label["observability"].ok, results)
        joined = "\n".join(result.message for result in results)
        self.assertNotIn("sk-preflightsecret123456", joined)
        self.assertNotIn("password@redis.example", joined)


if __name__ == "__main__":
    unittest.main()
