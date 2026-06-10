from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Sequence

from app.lean.checker import DIRECT_LEAN_COMMAND_KIND, LAKE_ENV_LEAN_COMMAND_KIND
from app.lean.checker_path_benchmark import (
    CLASSIFICATION_DRY_RUN,
    CLASSIFICATION_NONZERO,
    CLASSIFICATION_SKIPPED,
    CheckerPathBenchmarkConfig,
    compute_checker_path_metrics,
    default_checker_path_cases,
    main,
    render_markdown_report,
    run_checker_path_benchmark,
)
from app.lean.parser import LeanCheckStatus


class FakeBenchmarkRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], Path, float]] = []

    def __call__(
        self,
        command: Sequence[str],
        cwd: Path,
        timeout_seconds: float,
    ) -> subprocess.CompletedProcess[str]:
        command_tuple = tuple(command)
        self.calls.append((command_tuple, cwd, timeout_seconds))
        try:
            candidate = (cwd / command_tuple[-1]).read_text(encoding="utf-8")
        except FileNotFoundError:
            candidate = ""
        if "syntax_case" in candidate:
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:4:8: error: syntax error",
            )
        if "nonzero_case" in candidate:
            return subprocess.CompletedProcess(
                list(command_tuple),
                7,
                stdout="",
                stderr="unexpected checker failure",
            )
        if "timeout_case" in candidate:
            raise subprocess.TimeoutExpired(
                list(command_tuple),
                timeout_seconds,
                output=b"partial stdout",
                stderr=b"partial stderr",
            )
        return subprocess.CompletedProcess(
            list(command_tuple),
            0,
            stdout="",
            stderr="warning: declaration uses 'sorry'",
        )


class CheckerPathBenchmarkTests(unittest.TestCase):
    def test_default_cases_cover_required_small_benchmarks_and_exclude_heavy_by_default(
        self,
    ) -> None:
        cases = default_checker_path_cases()

        self.assertEqual(
            [case.id for case in cases],
            [
                "direct_init_nat_eq",
                "lake_init_nat_eq",
                "lake_std_nat_eq",
                "lake_mathlib_nat_eq_heavy",
            ],
        )
        self.assertEqual(cases[0].command_kind, DIRECT_LEAN_COMMAND_KIND)
        self.assertEqual(cases[0].imports, ("Init",))
        self.assertEqual(cases[1].command_kind, LAKE_ENV_LEAN_COMMAND_KIND)
        self.assertEqual(cases[1].imports, ("Init",))
        self.assertEqual(cases[2].imports, ("Std",))
        self.assertTrue(cases[3].heavy)

        report = run_checker_path_benchmark(CheckerPathBenchmarkConfig())

        self.assertEqual(
            [case["id"] for case in report["cases"]],
            ["direct_init_nat_eq", "lake_init_nat_eq", "lake_std_nat_eq"],
        )
        self.assertTrue(all(run["classification"] == CLASSIFICATION_DRY_RUN for run in report["runs"]))
        self.assertEqual(report["metrics"]["skipped_runs"], 3)
        self.assertIn("no /formalize", report["safety"]["scope"])

    def test_real_mode_with_fake_runner_records_classifications_and_previews(self) -> None:
        runner = FakeBenchmarkRunner()
        cases = default_checker_path_cases()[:3]
        with tempfile.TemporaryDirectory() as project_dir:
            config = CheckerPathBenchmarkConfig(
                project_dir=project_dir,
                timeout_seconds=2.0,
                run_real=True,
                output_path=None,
            )

            report = run_checker_path_benchmark(config, runner=runner, cases=cases)

        self.assertEqual(len(runner.calls), 3)
        self.assertEqual(report["metrics"]["total_runs"], 3)
        self.assertEqual(report["metrics"]["passed_runs"], 3)
        self.assertEqual(report["metrics"]["skipped_runs"], 0)
        first = report["runs"][0]
        self.assertEqual(first["command_kind"], DIRECT_LEAN_COMMAND_KIND)
        self.assertEqual(first["classification"], LeanCheckStatus.PASS_WITH_SORRY.value)
        self.assertEqual(first["imports"], ["Init"])
        self.assertEqual(first["exit_status"], 0)
        self.assertIn("sorry", first["stderr_preview"])

    def test_fake_runner_timeout_syntax_and_nonzero_classifications(self) -> None:
        runner = FakeBenchmarkRunner()
        base = default_checker_path_cases()[0]
        cases = (
            base.__class__(
                id="timeout_case",
                description="timeout",
                command_kind=DIRECT_LEAN_COMMAND_KIND,
                imports=("Init",),
                lean_code=base.lean_code.replace(
                    "checker_path_nat_eq_self",
                    "timeout_case",
                ),
            ),
            base.__class__(
                id="syntax_case",
                description="syntax",
                command_kind=DIRECT_LEAN_COMMAND_KIND,
                imports=("Init",),
                lean_code=base.lean_code.replace(
                    "checker_path_nat_eq_self",
                    "syntax_case",
                ),
            ),
            base.__class__(
                id="nonzero_case",
                description="nonzero",
                command_kind=DIRECT_LEAN_COMMAND_KIND,
                imports=("Init",),
                lean_code=base.lean_code.replace(
                    "checker_path_nat_eq_self",
                    "nonzero_case",
                ),
            ),
        )
        config = CheckerPathBenchmarkConfig(run_real=True, output_path=None)

        report = run_checker_path_benchmark(config, runner=runner, cases=cases)

        classifications = {run["case_id"]: run["classification"] for run in report["runs"]}
        self.assertEqual(classifications["timeout_case"], LeanCheckStatus.TIMEOUT.value)
        self.assertEqual(classifications["syntax_case"], LeanCheckStatus.SYNTAX_ERROR.value)
        self.assertEqual(classifications["nonzero_case"], CLASSIFICATION_NONZERO)
        self.assertEqual(report["metrics"]["timeout_runs"], 1)
        self.assertEqual(report["metrics"]["nonzero_runs"], 1)

    def test_missing_real_executable_or_project_is_skip_not_exception(self) -> None:
        missing_project = Path(tempfile.gettempdir()) / "ai4math_missing_benchmark_project"
        config = CheckerPathBenchmarkConfig(
            project_dir=str(missing_project),
            run_real=True,
            output_path=None,
        )
        lake_case = default_checker_path_cases()[1]

        report = run_checker_path_benchmark(config, cases=(lake_case,))

        self.assertEqual(report["runs"][0]["classification"], CLASSIFICATION_SKIPPED)
        self.assertIn("missing", report["runs"][0]["message"])

    def test_include_mathlib_heavy_requires_explicit_flag(self) -> None:
        report = run_checker_path_benchmark(
            CheckerPathBenchmarkConfig(include_mathlib_heavy=True)
        )

        self.assertIn(
            "lake_mathlib_nat_eq_heavy",
            [case["id"] for case in report["cases"]],
        )
        heavy = [run for run in report["runs"] if run["heavy"]]
        self.assertEqual(len(heavy), 1)
        self.assertEqual(heavy[0]["classification"], CLASSIFICATION_DRY_RUN)

    def test_metrics_and_markdown_render(self) -> None:
        runs = [
            {"case_id": "a", "classification": "PASS_WITH_SORRY", "duration_seconds": 1.0},
            {"case_id": "a", "classification": "NONZERO_EXIT", "duration_seconds": 3.0},
        ]

        metrics = compute_checker_path_metrics(runs)
        markdown = render_markdown_report(
            {
                "runs": [
                    {
                        "case_id": "a",
                        "command_kind": "direct_lean",
                        "imports": ["Init"],
                        "classification": "PASS_WITH_SORRY",
                        "duration_seconds": 1.0,
                        "exit_status": 0,
                    }
                ]
            }
        )

        self.assertEqual(metrics["total_runs"], 2)
        self.assertEqual(metrics["passed_runs"], 1)
        self.assertEqual(metrics["nonzero_runs"], 1)
        self.assertIn("| a | direct_lean | Init | PASS_WITH_SORRY | 1.000 | 0 |", markdown)

    def test_cli_dry_run_writes_json_and_markdown_without_real_lean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            json_path = Path(tmp_dir) / "report.json"
            md_path = Path(tmp_dir) / "report.md"
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "--output",
                        str(json_path),
                        "--markdown-output",
                        str(md_path),
                    ]
                )

            self.assertEqual(exit_code, 0)
            self.assertTrue(json_path.is_file())
            self.assertTrue(md_path.is_file())
            output = stdout.getvalue()
            self.assertIn("run_real: False", output)
            self.assertIn("dry run", json_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
