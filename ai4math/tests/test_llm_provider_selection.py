from __future__ import annotations

import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from app.core.config import ConfigurationError, load_settings
from app.core.llm_factory import create_llm_client, create_llm_provider
from app.core.pipeline import FormalizationInput, create_default_pipeline
from app.lean.parser import LeanCheckStatus
from app.llm.mock_provider import MockLLMProvider
from app.llm.openai_provider import OpenAIProvider
from app.retrieval.service import MAX_EXTERNAL_RETRIEVAL_TOP_K


def write_minimal_lake_project(project_dir: str | Path) -> None:
    path = Path(project_dir)
    (path / "lakefile.toml").write_text('name = "test_project"\n', encoding="utf-8")
    (path / "lean-toolchain").write_text("leanprover/lean4:v4.29.1\n", encoding="utf-8")
    (path / "lake-manifest.json").write_text('{"version": "1.1.0"}\n', encoding="utf-8")


class LLMProviderSelectionTests(unittest.TestCase):
    def test_default_provider_is_mock(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            pipeline = create_default_pipeline()

        self.assertIsInstance(pipeline.llm_client.provider, MockLLMProvider)
        self.assertEqual(pipeline.llm_client.provider.provider_name, "mock")

    def test_default_pipeline_construction_does_not_create_sqlite_file(self) -> None:
        original_cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                with patch.dict("os.environ", {}, clear=True):
                    create_default_pipeline()
                self.assertFalse(Path("ai4math.db").exists())
            finally:
                os.chdir(original_cwd)

    def test_openai_provider_requires_api_key(self) -> None:
        env = {"AI4MATH_LLM_PROVIDER": "openai"}

        with self.assertRaises(ConfigurationError) as context:
            create_llm_provider(load_settings(env))

        message = str(context.exception)
        self.assertIn("AI4MATH_LLM_PROVIDER=openai", message)
        self.assertIn("OPENAI_API_KEY", message)

    def test_openai_config_reads_optional_provider_endpoint_settings(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_LLM_PROVIDER": "openai",
                "OPENAI_API_KEY": "unit-test-token",
                "AI4MATH_OPENAI_MODEL": "gateway-model",
                "AI4MATH_OPENAI_BASE_URL": "https://gateway.example/v1",
                "AI4MATH_OPENAI_ORG_ID": "org-test",
                "AI4MATH_OPENAI_PROJECT_ID": "proj-test",
            }
        )

        self.assertEqual(settings.openai_model, "gateway-model")
        self.assertEqual(settings.openai_base_url, "https://gateway.example/v1")
        self.assertEqual(settings.openai_org_id, "org-test")
        self.assertEqual(settings.openai_project_id, "proj-test")

    def test_openai_config_defaults_to_no_provider_endpoint(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_LLM_PROVIDER": "openai",
                "OPENAI_API_KEY": "unit-test-token",
            }
        )

        self.assertIsNone(settings.openai_base_url)
        self.assertIsNone(settings.openai_org_id)
        self.assertIsNone(settings.openai_project_id)

    def test_openai_config_rejects_invalid_base_url(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_OPENAI_BASE_URL"):
            load_settings({"AI4MATH_OPENAI_BASE_URL": "gateway.example/v1"})

    def test_create_openai_provider_passes_optional_endpoint_settings(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_LLM_PROVIDER": "openai",
                "OPENAI_API_KEY": "unit-test-token",
                "AI4MATH_OPENAI_MODEL": "gateway-model",
                "AI4MATH_OPENAI_BASE_URL": "https://gateway.example/v1",
                "AI4MATH_OPENAI_ORG_ID": "org-test",
                "AI4MATH_OPENAI_PROJECT_ID": "proj-test",
            }
        )

        with patch.object(OpenAIProvider, "_build_client", return_value=object()):
            provider = create_llm_provider(settings)

        self.assertIsInstance(provider, OpenAIProvider)
        self.assertEqual(provider.model_name, "gateway-model")
        self.assertEqual(provider.base_url, "https://gateway.example/v1")
        self.assertEqual(provider.organization, "org-test")
        self.assertEqual(provider.project, "proj-test")
        self.assertTrue(provider.base_url_configured)

    def test_external_retrieval_config_defaults_to_disabled(self) -> None:
        settings = load_settings({})

        self.assertFalse(settings.enable_external_retrieval)
        self.assertIsNone(settings.lean_project_dir)
        self.assertEqual(settings.lean_timeout_seconds, 30.0)
        self.assertEqual(settings.lean_checker_backend, "subprocess")
        self.assertEqual(settings.lean_import_strategy, "generated_with_mathlib_fallback")
        self.assertEqual(settings.lean_full_mathlib_fallback_timeout_seconds, 120.0)
        self.assertIsNone(settings.lean_worker_command)
        self.assertEqual(settings.lean_worker_startup_timeout_seconds, 30.0)
        self.assertEqual(settings.lean_worker_max_checks, 100)
        self.assertEqual(settings.llm_bad_response_retries, 1)
        self.assertFalse(settings.enable_normalizer_llm_enrichment)
        self.assertEqual(settings.formalizer_reasoning_effort, "low")
        self.assertIsNone(settings.formalizer_max_tokens)
        self.assertEqual(settings.retrieval_timeout_seconds, 5.0)
        self.assertEqual(settings.external_retrieval_top_k, 5)
        self.assertEqual(settings.external_retrieval_max_top_k, 20)

    def test_formalizer_request_shaping_config_reads_environment(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_FORMALIZER_REASONING_EFFORT": "medium",
                "AI4MATH_FORMALIZER_MAX_TOKENS": "1024",
            }
        )

        self.assertEqual(settings.formalizer_reasoning_effort, "medium")
        self.assertEqual(settings.formalizer_max_tokens, 1024)

    def test_formalizer_max_tokens_rejects_invalid_value(self) -> None:
        with self.assertRaisesRegex(
            ConfigurationError,
            "AI4MATH_FORMALIZER_MAX_TOKENS",
        ):
            load_settings({"AI4MATH_FORMALIZER_MAX_TOKENS": "0"})

    def test_formalizer_reasoning_effort_rejects_invalid_value(self) -> None:
        with self.assertRaisesRegex(
            ConfigurationError,
            "AI4MATH_FORMALIZER_REASONING_EFFORT",
        ):
            load_settings({"AI4MATH_FORMALIZER_REASONING_EFFORT": "fast"})

    def test_lean_timeout_config_reads_environment(self) -> None:
        settings = load_settings({"AI4MATH_LEAN_TIMEOUT_SECONDS": "180"})

        self.assertEqual(settings.lean_timeout_seconds, 180.0)

    def test_full_mathlib_fallback_timeout_config_reads_environment(self) -> None:
        settings = load_settings(
            {"AI4MATH_LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS": "45"}
        )

        self.assertEqual(settings.lean_full_mathlib_fallback_timeout_seconds, 45.0)

        inherited = load_settings(
            {"AI4MATH_LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS": "0"}
        )
        self.assertEqual(inherited.lean_full_mathlib_fallback_timeout_seconds, 0.0)

        with self.assertRaisesRegex(
            ConfigurationError,
            "AI4MATH_LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS",
        ):
            load_settings({"AI4MATH_LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS": "-1"})

    def test_lean_project_dir_config_reads_environment(self) -> None:
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)

            settings = load_settings({"AI4MATH_LEAN_PROJECT_DIR": project_dir})

        self.assertEqual(settings.lean_project_dir, str(Path(project_dir)))

    def test_lean_project_dir_config_expands_home(self) -> None:
        with tempfile.TemporaryDirectory() as home_dir:
            project_dir = Path(home_dir) / "ai4math-lean-project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            with patch.dict("os.environ", {"HOME": home_dir}, clear=False):
                settings = load_settings({"AI4MATH_LEAN_PROJECT_DIR": "~/ai4math-lean-project"})

        self.assertEqual(settings.lean_project_dir, str(project_dir))

    def test_lean_project_dir_config_rejects_missing_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            missing_dir = Path(tmp_dir) / "missing"

            with self.assertRaisesRegex(ConfigurationError, "AI4MATH_LEAN_PROJECT_DIR"):
                load_settings({"AI4MATH_LEAN_PROJECT_DIR": str(missing_dir)})

    def test_lean_project_dir_config_rejects_file_path(self) -> None:
        with tempfile.NamedTemporaryFile() as tmp_file:
            with self.assertRaisesRegex(ConfigurationError, "AI4MATH_LEAN_PROJECT_DIR"):
                load_settings({"AI4MATH_LEAN_PROJECT_DIR": tmp_file.name})

    def test_lean_timeout_config_rejects_non_positive_values(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_LEAN_TIMEOUT_SECONDS"):
            load_settings({"AI4MATH_LEAN_TIMEOUT_SECONDS": "0"})

    def test_lean_checker_backend_defaults_to_subprocess(self) -> None:
        settings = load_settings({})

        self.assertEqual(settings.lean_checker_backend, "subprocess")

    def test_lean_checker_backend_config_reads_environment(self) -> None:
        settings = load_settings({"AI4MATH_LEAN_CHECKER_BACKEND": "subprocess"})

        self.assertEqual(settings.lean_checker_backend, "subprocess")

    def test_lean_checker_worker_config_requires_command(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_LEAN_WORKER_COMMAND"):
            load_settings({"AI4MATH_LEAN_CHECKER_BACKEND": "worker"})

    def test_lean_checker_worker_config_reads_environment(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_LEAN_CHECKER_BACKEND": "worker",
                "AI4MATH_LEAN_WORKER_COMMAND": "python -m fake.worker",
                "AI4MATH_LEAN_WORKER_STARTUP_TIMEOUT_SECONDS": "12.5",
                "AI4MATH_LEAN_WORKER_MAX_CHECKS": "7",
            }
        )

        self.assertEqual(settings.lean_checker_backend, "worker")
        self.assertEqual(settings.lean_worker_command, "python -m fake.worker")
        self.assertEqual(settings.lean_worker_startup_timeout_seconds, 12.5)
        self.assertEqual(settings.lean_worker_max_checks, 7)

    def test_lean_checker_worker_config_rejects_invalid_worker_values(self) -> None:
        with self.assertRaisesRegex(
            ConfigurationError,
            "AI4MATH_LEAN_WORKER_STARTUP_TIMEOUT_SECONDS",
        ):
            load_settings(
                {
                    "AI4MATH_LEAN_CHECKER_BACKEND": "worker",
                    "AI4MATH_LEAN_WORKER_COMMAND": "python -m fake.worker",
                    "AI4MATH_LEAN_WORKER_STARTUP_TIMEOUT_SECONDS": "0",
                }
            )
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_LEAN_WORKER_MAX_CHECKS"):
            load_settings(
                {
                    "AI4MATH_LEAN_CHECKER_BACKEND": "worker",
                    "AI4MATH_LEAN_WORKER_COMMAND": "python -m fake.worker",
                    "AI4MATH_LEAN_WORKER_MAX_CHECKS": "0",
                }
            )

    def test_lean_checker_backend_config_rejects_unknown_backend(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_LEAN_CHECKER_BACKEND"):
            load_settings({"AI4MATH_LEAN_CHECKER_BACKEND": "not-a-backend"})

    def test_lean_import_strategy_config_reads_environment(self) -> None:
        settings = load_settings(
            {"AI4MATH_LEAN_IMPORT_STRATEGY": "mathlib"}
        )

        self.assertEqual(settings.lean_import_strategy, "mathlib")

    def test_lean_import_strategy_config_rejects_unknown_value(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_LEAN_IMPORT_STRATEGY"):
            load_settings({"AI4MATH_LEAN_IMPORT_STRATEGY": "unsafe-fast-imports"})

    def test_async_formalize_queue_config_defaults_to_small_vps_settings(self) -> None:
        settings = load_settings({})

        self.assertTrue(settings.async_formalize_enabled)
        self.assertEqual(settings.formalize_max_concurrent, 2)
        self.assertEqual(settings.formalize_queue_max_size, 2)

    def test_llm_bad_response_retry_config_reads_environment(self) -> None:
        settings = load_settings({"AI4MATH_LLM_BAD_RESPONSE_RETRIES": "0"})

        self.assertEqual(settings.llm_bad_response_retries, 0)

        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_LLM_BAD_RESPONSE_RETRIES"):
            load_settings({"AI4MATH_LLM_BAD_RESPONSE_RETRIES": "-1"})
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_LLM_BAD_RESPONSE_RETRIES"):
            load_settings({"AI4MATH_LLM_BAD_RESPONSE_RETRIES": "3"})

    def test_normalizer_llm_enrichment_flag_reads_environment(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_LLM_PROVIDER_RETRIES": "2",
                "AI4MATH_ENABLE_NORMALIZER_LLM_ENRICHMENT": "true",
            }
        )

        self.assertEqual(settings.llm_provider_retries, 2)
        self.assertTrue(settings.enable_normalizer_llm_enrichment)

        client = create_llm_client(settings)
        self.assertEqual(
            client.prompt_retry_budgets["normalizer"].provider_retries,
            0,
        )
        self.assertEqual(
            client.prompt_retry_budgets["normalizer_probability"].bad_response_retries,
            0,
        )

        with self.assertRaisesRegex(
            ConfigurationError,
            "AI4MATH_ENABLE_NORMALIZER_LLM_ENRICHMENT",
        ):
            load_settings({"AI4MATH_ENABLE_NORMALIZER_LLM_ENRICHMENT": "maybe"})

    def test_async_formalize_queue_config_reads_environment(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_ASYNC_FORMALIZE_ENABLED": "false",
                "AI4MATH_FORMALIZE_MAX_CONCURRENT": "2",
                "AI4MATH_FORMALIZE_QUEUE_MAX_SIZE": "5",
            }
        )

        self.assertFalse(settings.async_formalize_enabled)
        self.assertEqual(settings.formalize_max_concurrent, 2)
        self.assertEqual(settings.formalize_queue_max_size, 5)

    def test_async_formalize_queue_config_rejects_invalid_values(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_ASYNC_FORMALIZE_ENABLED"):
            load_settings({"AI4MATH_ASYNC_FORMALIZE_ENABLED": "sometimes"})
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_FORMALIZE_MAX_CONCURRENT"):
            load_settings({"AI4MATH_FORMALIZE_MAX_CONCURRENT": "0"})
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_FORMALIZE_QUEUE_MAX_SIZE"):
            load_settings({"AI4MATH_FORMALIZE_QUEUE_MAX_SIZE": "0"})

    def test_default_pipeline_passes_configured_lean_settings_to_checker(self) -> None:
        calls: list[dict[str, object]] = []

        class FakeConfiguredLeanChecker:
            def __init__(
                self,
                *,
                project_dir: str | None,
                timeout_seconds: float,
                backend_name: str,
                worker_command: str | None,
                worker_startup_timeout_seconds: float,
                worker_max_checks: int,
                import_strategy: str,
                fast_path_enabled: bool,
                fast_path_fallback_enabled: bool,
                full_mathlib_fallback_timeout_seconds: float,
            ) -> None:
                self.project_dir = project_dir
                self.timeout_seconds = timeout_seconds
                calls.append(
                    {
                        "project_dir": project_dir,
                        "timeout_seconds": timeout_seconds,
                        "backend_name": backend_name,
                        "worker_command": worker_command,
                        "worker_startup_timeout_seconds": worker_startup_timeout_seconds,
                        "worker_max_checks": worker_max_checks,
                        "import_strategy": import_strategy,
                        "fast_path_enabled": fast_path_enabled,
                        "fast_path_fallback_enabled": fast_path_fallback_enabled,
                        "full_mathlib_fallback_timeout_seconds": (
                            full_mathlib_fallback_timeout_seconds
                        ),
                    }
                )

            def check(self, lean_code: str) -> dict[str, object]:
                return {
                    "status": LeanCheckStatus.PASS_WITH_SORRY.value,
                    "classification": LeanCheckStatus.PASS_WITH_SORRY.value,
                    "passed": True,
                    "stdout": "",
                    "stderr": "warning: declaration uses 'sorry'",
                    "command": ("lake", "env", "lean", "Candidate.lean"),
                    "timeout_seconds": self.timeout_seconds,
                    "returncode": 0,
                    "elapsed_seconds": 0.01,
                    "project_dir": self.project_dir,
                    "candidate_path": "Candidate.lean",
                    "sanitized_code": lean_code,
                    "message": LeanCheckStatus.PASS_WITH_SORRY.value,
                }

            def close(self) -> None:
                pass

        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            with patch.dict(
                "os.environ",
                {
                    "AI4MATH_LLM_PROVIDER": "mock",
                    "AI4MATH_LEAN_PROJECT_DIR": project_dir,
                    "AI4MATH_LEAN_TIMEOUT_SECONDS": "180",
                    "AI4MATH_LEAN_CHECKER_BACKEND": "subprocess",
                    "AI4MATH_LEAN_IMPORT_STRATEGY": "generated_with_mathlib_fallback",
                    "AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED": "false",
                    "AI4MATH_LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED": "true",
                    "AI4MATH_LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS": "45",
                    "AI4MATH_DATABASE_URL": "sqlite:///:memory:",
                },
                clear=True,
            ):
                with patch(
                    "app.core.pipeline.LeanChecker",
                    side_effect=FakeConfiguredLeanChecker,
                ):
                    pipeline = create_default_pipeline()
                    pipeline.run(
                        FormalizationInput(
                            problem="The sum of the first n odd numbers is n squared.",
                            max_candidates=1,
                        )
                    )

        self.assertEqual(
            calls,
            [
                {
                    "project_dir": str(Path(project_dir)),
                    "timeout_seconds": 180.0,
                    "backend_name": "subprocess",
                    "worker_command": None,
                    "worker_startup_timeout_seconds": 30.0,
                    "worker_max_checks": 100,
                    "import_strategy": "generated_with_mathlib_fallback",
                    "fast_path_enabled": False,
                    "fast_path_fallback_enabled": True,
                    "full_mathlib_fallback_timeout_seconds": 45.0,
                }
            ],
        )

    def test_lean_checker_fast_path_config_reads_environment(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED": "false",
                "AI4MATH_LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED": "false",
            }
        )

        self.assertFalse(settings.lean_checker_fast_path_enabled)
        self.assertFalse(settings.lean_checker_fast_path_fallback_enabled)

        defaults = load_settings({})
        self.assertTrue(defaults.lean_checker_fast_path_enabled)
        self.assertTrue(defaults.lean_checker_fast_path_fallback_enabled)

        with self.assertRaisesRegex(
            ConfigurationError,
            "AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED",
        ):
            load_settings({"AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED": "sometimes"})

    def test_default_pipeline_passes_worker_settings_to_lean_checker(self) -> None:
        calls: list[dict[str, object]] = []

        class FakeConfiguredLeanChecker:
            def __init__(
                self,
                *,
                project_dir: str | None,
                timeout_seconds: float,
                backend_name: str,
                worker_command: str | None,
                worker_startup_timeout_seconds: float,
                worker_max_checks: int,
                import_strategy: str,
                fast_path_enabled: bool,
                fast_path_fallback_enabled: bool,
                full_mathlib_fallback_timeout_seconds: float,
            ) -> None:
                calls.append(
                    {
                        "project_dir": project_dir,
                        "timeout_seconds": timeout_seconds,
                        "backend_name": backend_name,
                        "worker_command": worker_command,
                        "worker_startup_timeout_seconds": worker_startup_timeout_seconds,
                        "worker_max_checks": worker_max_checks,
                        "import_strategy": import_strategy,
                        "fast_path_enabled": fast_path_enabled,
                        "fast_path_fallback_enabled": fast_path_fallback_enabled,
                        "full_mathlib_fallback_timeout_seconds": (
                            full_mathlib_fallback_timeout_seconds
                        ),
                    }
                )

            def check(self, lean_code: str) -> dict[str, object]:
                return {
                    "status": LeanCheckStatus.PASS_WITH_SORRY.value,
                    "classification": LeanCheckStatus.PASS_WITH_SORRY.value,
                    "passed": True,
                    "stdout": "",
                    "stderr": "warning: declaration uses 'sorry'",
                    "command": ("worker", "jsonl"),
                    "timeout_seconds": 180.0,
                    "returncode": 0,
                    "elapsed_seconds": 0.01,
                    "project_dir": "/fake/project",
                    "candidate_path": None,
                    "sanitized_code": lean_code,
                    "message": LeanCheckStatus.PASS_WITH_SORRY.value,
                }

            def close(self) -> None:
                calls.append({"closed": True})

        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            with patch.dict(
                "os.environ",
                {
                    "AI4MATH_LLM_PROVIDER": "mock",
                    "AI4MATH_LEAN_PROJECT_DIR": project_dir,
                    "AI4MATH_LEAN_TIMEOUT_SECONDS": "180",
                    "AI4MATH_LEAN_CHECKER_BACKEND": "worker",
                    "AI4MATH_LEAN_WORKER_COMMAND": "python -m fake.worker",
                    "AI4MATH_LEAN_WORKER_STARTUP_TIMEOUT_SECONDS": "9",
                    "AI4MATH_LEAN_WORKER_MAX_CHECKS": "3",
                    "AI4MATH_LEAN_IMPORT_STRATEGY": "generated_with_mathlib_fallback",
                    "AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED": "true",
                    "AI4MATH_LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED": "false",
                    "AI4MATH_LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS": "0",
                    "AI4MATH_DATABASE_URL": "sqlite:///:memory:",
                },
                clear=True,
            ):
                with patch(
                    "app.core.pipeline.LeanChecker",
                    side_effect=FakeConfiguredLeanChecker,
                ):
                    pipeline = create_default_pipeline()
                    pipeline.run(
                        FormalizationInput(
                            problem="The sum of the first n odd numbers is n squared.",
                            max_candidates=1,
                        )
                    )
                    pipeline.close()

        self.assertEqual(
            calls,
            [
                {
                    "project_dir": str(Path(project_dir)),
                    "timeout_seconds": 180.0,
                    "backend_name": "worker",
                    "worker_command": "python -m fake.worker",
                    "worker_startup_timeout_seconds": 9.0,
                    "worker_max_checks": 3,
                    "import_strategy": "generated_with_mathlib_fallback",
                    "fast_path_enabled": True,
                    "fast_path_fallback_enabled": False,
                    "full_mathlib_fallback_timeout_seconds": 0.0,
                },
                {"closed": True},
            ],
        )

    def test_external_retrieval_config_caps_top_k(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_ENABLE_EXTERNAL_RETRIEVAL": "true",
                "AI4MATH_RETRIEVAL_TIMEOUT_SECONDS": "2.5",
                "AI4MATH_EXTERNAL_RETRIEVAL_TOP_K": "100",
                "AI4MATH_EXTERNAL_RETRIEVAL_MAX_TOP_K": "25",
                "AI4MATH_LOOGLE_BASE_URL": "https://loogle.example/json",
            }
        )

        self.assertTrue(settings.enable_external_retrieval)
        self.assertEqual(settings.retrieval_timeout_seconds, 2.5)
        self.assertEqual(settings.external_retrieval_top_k, MAX_EXTERNAL_RETRIEVAL_TOP_K)
        self.assertEqual(settings.external_retrieval_max_top_k, MAX_EXTERNAL_RETRIEVAL_TOP_K)
        self.assertEqual(settings.loogle_base_url, "https://loogle.example/json")

    def test_external_retrieval_config_bool_values(self) -> None:
        for raw_value in ("true", "1", "yes", "on"):
            with self.subTest(raw_value=raw_value):
                settings = load_settings({"AI4MATH_ENABLE_EXTERNAL_RETRIEVAL": raw_value})
                self.assertTrue(settings.enable_external_retrieval)

        for raw_value in ("false", "0", "no", "off"):
            with self.subTest(raw_value=raw_value):
                settings = load_settings({"AI4MATH_ENABLE_EXTERNAL_RETRIEVAL": raw_value})
                self.assertFalse(settings.enable_external_retrieval)

    def test_external_retrieval_config_rejects_bad_boolean(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_ENABLE_EXTERNAL_RETRIEVAL"):
            load_settings({"AI4MATH_ENABLE_EXTERNAL_RETRIEVAL": "sometimes"})

    def test_external_retrieval_config_rejects_bad_timeout(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_RETRIEVAL_TIMEOUT_SECONDS"):
            load_settings({"AI4MATH_RETRIEVAL_TIMEOUT_SECONDS": "0"})

    def test_external_retrieval_config_rejects_negative_top_k(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_EXTERNAL_RETRIEVAL_TOP_K"):
            load_settings({"AI4MATH_EXTERNAL_RETRIEVAL_TOP_K": "-1"})

    def test_external_retrieval_config_rejects_bad_max_top_k(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_EXTERNAL_RETRIEVAL_MAX_TOP_K"):
            load_settings({"AI4MATH_EXTERNAL_RETRIEVAL_MAX_TOP_K": "0"})

    def test_default_pipeline_does_not_create_loogle_client(self) -> None:
        with patch("app.retrieval.service.LoogleClient") as loogle_client:
            with patch.dict("os.environ", {}, clear=True):
                pipeline = create_default_pipeline()
                _ = pipeline.retrieval_service

        loogle_client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
