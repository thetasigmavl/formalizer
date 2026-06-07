from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.lean.direct_benchmark import (
    DirectBenchmarkCase,
    DirectBenchmarkConfig,
    compute_metrics,
    default_benchmark_cases,
    run_direct_benchmark,
    select_cases,
    write_json_report,
)
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.lean.sanitizer import sanitize_lean_candidate


class FakeDirectChecker:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        lean_code: str,
        *,
        project_dir: str | None,
        timeout_seconds: float,
        backend_name: str,
        import_strategy: str,
    ) -> LeanCheckResult:
        self.calls.append(
            {
                "lean_code": lean_code,
                "project_dir": project_dir,
                "timeout_seconds": timeout_seconds,
                "backend_name": backend_name,
                "import_strategy": import_strategy,
            }
        )
        fallback_used = (
            import_strategy == "generated_with_mathlib_fallback"
            and "fallback_case" in lean_code
        )
        attempts = (
            (
                {
                    "attempt": "generated",
                    "imports": ["Std"],
                    "status": LeanCheckStatus.IMPORT_ERROR.value,
                    "passed": False,
                    "returncode": 1,
                    "elapsed_seconds": 0.25,
                    "reason": "fake generated import failure",
                },
                {
                    "attempt": "mathlib_fallback",
                    "imports": ["Mathlib"],
                    "status": LeanCheckStatus.PASS_WITH_SORRY.value,
                    "passed": True,
                    "returncode": 0,
                    "elapsed_seconds": 2.0,
                    "reason": "full Mathlib fallback",
                },
            )
            if fallback_used
            else (
                {
                    "attempt": (
                        "generated"
                        if import_strategy == "generated_with_mathlib_fallback"
                        else "mathlib"
                    ),
                    "imports": ["Std"],
                    "status": LeanCheckStatus.PASS_WITH_SORRY.value,
                    "passed": True,
                    "returncode": 0,
                    "elapsed_seconds": 1.0,
                    "reason": "fake pass",
                },
            )
        )
        return LeanCheckResult(
            status=LeanCheckStatus.PASS_WITH_SORRY,
            passed=True,
            stdout="",
            stderr="warning: declaration uses 'sorry'",
            command=("fake", "lake", "env", "lean", "Candidate.lean"),
            timeout_seconds=timeout_seconds,
            returncode=0,
            elapsed_seconds=2.25 if fallback_used else 1.0,
            project_dir=project_dir or "/fake/project",
            candidate_path="Candidate.lean",
            sanitized_code=lean_code,
            message=LeanCheckStatus.PASS_WITH_SORRY.value,
            import_strategy=import_strategy,
            import_attempts=attempts,
            import_fallback_used=fallback_used,
        )


class DirectLeanBenchmarkTests(unittest.TestCase):
    def test_default_cases_are_sanitizer_compatible(self) -> None:
        cases = default_benchmark_cases()

        self.assertEqual(
            [case.id for case in cases],
            ["init_true", "nat_identity", "finset_odd_sum"],
        )
        self.assertEqual(
            [case.candidate_name for case in cases],
            [
                "p2c5_init_true",
                "p2c5_nat_identity",
                "p2c5_sum_first_n_odd_numbers",
            ],
        )
        for case in cases:
            with self.subTest(case=case.id):
                sanitized = sanitize_lean_candidate(case.lean_code)
                self.assertIn("set_option autoImplicit false", sanitized.code)
                self.assertEqual(sanitized.theorem_count, 1)

    def test_run_direct_benchmark_uses_fake_checker_and_records_fallback(self) -> None:
        checker = FakeDirectChecker()
        cases = (
            DirectBenchmarkCase(
                id="fast_case",
                description="fake pass",
                lean_code="import Std\n\nset_option autoImplicit false\n\ntheorem fast_case : True := by\n  sorry\n",
            ),
            DirectBenchmarkCase(
                id="fallback_case",
                description="fake fallback",
                lean_code="import Std\n\nset_option autoImplicit false\n\ntheorem fallback_case : True := by\n  sorry\n",
            ),
        )
        config = DirectBenchmarkConfig(
            project_dir="/lean-project",
            timeout_seconds=600.0,
            backend_name="subprocess",
            import_strategies=("mathlib", "generated_with_mathlib_fallback"),
            repeats=2,
        )

        report = run_direct_benchmark(config, checker=checker, cases=cases)

        self.assertEqual(len(checker.calls), 8)
        self.assertEqual(report["metrics"]["total_runs"], 8)
        self.assertEqual(report["metrics"]["passed_runs"], 8)
        self.assertEqual(report["metrics"]["fallback_runs"], 2)
        fallback_runs = [
            run
            for run in report["runs"]
            if run["case_id"] == "fallback_case"
            and run["import_strategy"] == "generated_with_mathlib_fallback"
        ]
        self.assertEqual(len(fallback_runs), 2)
        self.assertEqual(fallback_runs[0]["candidate_name"], "fallback_case")
        self.assertTrue(all(run["import_fallback_used"] for run in fallback_runs))
        self.assertEqual(
            fallback_runs[0]["import_attempts"][0]["status"],
            LeanCheckStatus.IMPORT_ERROR.value,
        )
        self.assertEqual(
            report["safety"]["does_not_call"],
            ["/formalize", "LLM providers", "Loogle", "review endpoints"],
        )

    def test_select_cases_rejects_unknown_ids(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unknown benchmark case"):
            select_cases(default_benchmark_cases(), ("missing",))

    def test_config_rejects_invalid_values(self) -> None:
        with self.assertRaisesRegex(ValueError, "timeout_seconds"):
            DirectBenchmarkConfig(timeout_seconds=0)
        with self.assertRaisesRegex(ValueError, "repeats"):
            DirectBenchmarkConfig(repeats=0)
        with self.assertRaisesRegex(ValueError, "AI4MATH_LEAN_IMPORT_STRATEGY"):
            DirectBenchmarkConfig(import_strategies=("bad",))

    def test_compute_metrics_groups_case_strategy(self) -> None:
        metrics = compute_metrics(
            [
                {
                    "case_id": "a",
                    "import_strategy": "mathlib",
                    "passed": True,
                    "import_fallback_used": False,
                    "status": "PASS_WITH_SORRY",
                    "elapsed_seconds": 3.0,
                },
                {
                    "case_id": "a",
                    "import_strategy": "mathlib",
                    "passed": False,
                    "import_fallback_used": False,
                    "status": "TIMEOUT",
                    "elapsed_seconds": 7.0,
                },
            ]
        )

        self.assertEqual(metrics["total_runs"], 2)
        self.assertEqual(metrics["passed_runs"], 1)
        self.assertEqual(metrics["fallback_runs"], 0)
        self.assertEqual(metrics["by_case_strategy"][0]["elapsed_seconds_avg"], 5.0)
        self.assertEqual(
            metrics["by_case_strategy"][0]["statuses"],
            ["PASS_WITH_SORRY", "TIMEOUT"],
        )

    def test_write_json_report_creates_parent_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = Path(tmp_dir) / "nested" / "report.json"
            write_json_report({"ok": True}, output_path)

            self.assertTrue(output_path.is_file())
            self.assertIn('"ok": true', output_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
