from __future__ import annotations

import builtins
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import httpx

from app.lean.parser import LeanCheckStatus
from app.llm.openai_provider import OpenAIProvider
from app.retrieval.loogle import LoogleClient
from app.validation import audit_cli
from app.validation.audit import SemanticAuditCase
from app.validation.audit_fixtures import ODD_SUM_INTENT, ODD_SUM_LEAN


class SemanticAuditCliTests(unittest.TestCase):
    def test_cli_default_run_exits_zero_and_prints_summary(self) -> None:
        exit_code, output = _run_cli_with_output([])

        self.assertEqual(exit_code, 0)
        self.assertIn("P3A semantic validation audit summary", output)
        self.assertIn("total_cases", output)
        self.assertIn("passed_cases", output)
        self.assertIn("failed_cases", output)
        self.assertIn("expected_category_match_rate", output)
        self.assertIn("semantic_label_match_rate", output)
        self.assertIn("semantic_false_accept_count", output)
        self.assertIn("semantic_false_reject_count", output)
        self.assertIn("semantic_unknown_count", output)
        self.assertIn("top_semantic_failure_categories", output)
        self.assertIn("verdict_counts", output)
        self.assertIn("category_counts", output)

    def test_cli_json_output_writes_report_without_validation_report_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "p3a-audit.json"

            exit_code = _run_cli(["--json-output", str(path)])

            self.assertEqual(exit_code, 0)
            report = json.loads(path.read_text(encoding="utf-8"))
            self.assertGreater(report["total_cases"], 0)
            self.assertEqual(report["failed_cases"], 0)
            self.assertEqual(report["passed_cases"], report["total_cases"])
            self.assertIn("category_counts", report)
            self.assertIsNone(report["per_case_results"][0]["validation_report"])

    def test_cli_markdown_output_writes_report(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "p3a-audit.md"

            exit_code = _run_cli(["--markdown-output", str(path)])

            self.assertEqual(exit_code, 0)
            markdown = path.read_text(encoding="utf-8")
            self.assertIn("# Semantic Validation Audit", markdown)
            self.assertIn("Failed cases: `0`", markdown)
            self.assertNotIn("Context:", markdown)

    def test_cli_context_summary_requires_validation_report_for_markdown_details(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "p3a-audit-context.md"

            exit_code = _run_cli(
                [
                    "--markdown-output",
                    str(path),
                    "--include-context-summary",
                ]
            )

            self.assertEqual(exit_code, 0)
            markdown = path.read_text(encoding="utf-8")
            self.assertIn("Context:", markdown)
            self.assertIn("Finset.range", markdown)
            self.assertIn("Group", markdown)

    def test_cli_concept_summary_requires_validation_report_for_markdown_details(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "p3b-audit-concepts.md"

            exit_code = _run_cli(
                [
                    "--markdown-output",
                    str(path),
                    "--include-concept-summary",
                ]
            )

            self.assertEqual(exit_code, 0)
            markdown = path.read_text(encoding="utf-8")
            self.assertIn("Concepts:", markdown)
            self.assertIn("finite_sum", markdown)
            self.assertIn("group", markdown)
            self.assertIn("summary=Concept diagnostics compared", markdown)

    def test_cli_fail_on_audit_failure_returns_nonzero_for_patched_fixture(self) -> None:
        failing_case = SemanticAuditCase(
            case_id="patched_failure",
            original_problem="The sum of the first n odd numbers is n squared.",
            canonical_english=(
                "For every natural number n, the sum of the first n odd numbers is n squared."
            ),
            normalized_intent=ODD_SUM_INTENT,
            lean_code=ODD_SUM_LEAN,
            expected_categories=("wrong_domain",),
        )

        with patch(
            "app.validation.audit_cli.curated_semantic_audit_cases",
            return_value=[failing_case],
        ):
            exit_code = _run_cli(["--fail-on-audit-failure"])

        self.assertEqual(exit_code, 1)

    def test_cli_does_not_call_live_provider_loogle_network_or_real_lean(self) -> None:
        with patch.object(
            OpenAIProvider,
            "complete",
            side_effect=AssertionError("OpenAI provider used"),
        ):
            with patch.object(
                LoogleClient,
                "search",
                side_effect=AssertionError("Loogle used"),
            ):
                with patch.object(
                    subprocess,
                    "run",
                    side_effect=AssertionError("real Lean subprocess used"),
                ):
                    with patch.object(
                        httpx.Client,
                        "get",
                        side_effect=AssertionError("network used"),
                    ):
                        exit_code = _run_cli([])

        self.assertEqual(exit_code, 0)

    def test_cli_does_not_require_env_files_or_api_keys(self) -> None:
        original_open = builtins.open

        def guarded_open(file: object, *args: object, **kwargs: object) -> object:
            path = str(file)
            if path.endswith(".env.local") or path.endswith(".env.production"):
                raise AssertionError(f"env file read: {path}")
            return original_open(file, *args, **kwargs)

        with patch.dict(os.environ, {}, clear=True):
            with patch("builtins.open", side_effect=guarded_open):
                exit_code = _run_cli([])

        self.assertEqual(exit_code, 0)

    def test_cli_include_validation_report_writes_full_report_payload(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "p3a-audit-full.json"

            exit_code = _run_cli(
                ["--json-output", str(path), "--include-validation-report"]
            )

            self.assertEqual(exit_code, 0)
            report = json.loads(path.read_text(encoding="utf-8"))
            validation_report = report["per_case_results"][0]["validation_report"]
            self.assertIsInstance(validation_report, dict)
            self.assertIn("semantic_diagnostics", validation_report)
            self.assertIn("mathlib_context", validation_report)
            self.assertIn("concept_diagnostics", validation_report)

    def test_cli_honors_nonpassing_fake_lean_result_without_real_lean(self) -> None:
        failing_lean_case = SemanticAuditCase(
            case_id="fake_syntax_error",
            original_problem="A theorem.",
            canonical_english="A theorem.",
            normalized_intent={"assumptions": []},
            lean_code="example : True := by\n  sorry\n",
            expected_verdict="REJECTED",
            expected_categories=("lean_typecheck",),
            lean_check_result={
                "status": LeanCheckStatus.SYNTAX_ERROR.value,
                "classification": LeanCheckStatus.SYNTAX_ERROR.value,
                "passed": False,
            },
        )
        with patch(
            "app.validation.audit_cli.curated_semantic_audit_cases",
            return_value=[failing_lean_case],
        ):
            exit_code = _run_cli(["--fail-on-audit-failure"])

        self.assertEqual(exit_code, 0)

def _run_cli(args: list[str]) -> int:
    exit_code, _output = _run_cli_with_output(args)
    return exit_code


def _run_cli_with_output(args: list[str]) -> tuple[int, str]:
    output = io.StringIO()
    with redirect_stdout(output):
        exit_code = audit_cli.main(args)
    return exit_code, output.getvalue()


if __name__ == "__main__":
    unittest.main()
