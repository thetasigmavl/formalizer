from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from app.lean.direct_benchmark import (
    CASE_GROUP_ALL,
    CASE_GROUP_HEAVY,
    CASE_GROUP_LIGHT,
    CASE_GROUP_REPRESENTATIVE,
    DECISION_CANDIDATE_FOR_OPT_IN,
    DECISION_FALLBACK_REQUIRED,
    DECISION_NOT_READY,
    DEFAULT_CASE_GROUP,
    DirectBenchmarkCase,
    DirectBenchmarkConfig,
    compute_case_decisions,
    compute_case_strategy_summary,
    compute_metrics,
    compute_summary,
    default_benchmark_cases,
    main,
    parse_case_ids,
    run_direct_benchmark,
    select_cases,
    write_json_report,
)
from app.lean.checker import LeanCheckResult
from app.lean.imports import extract_top_import_modules
from app.lean.parser import LeanCheckStatus
from app.lean.sanitizer import sanitize_lean_candidate


class FakeDirectChecker:
    def __init__(self, *, raise_on_call: int | None = None, exception: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.raise_on_call = raise_on_call
        self.exception = exception or RuntimeError("fake checker failure")

    def __call__(
        self,
        lean_code: str,
        *,
        project_dir: str | None,
        timeout_seconds: float,
        backend_name: str,
        import_strategy: str,
        fast_path_enabled: bool = False,
        fast_path_fallback_enabled: bool = False,
    ) -> LeanCheckResult:
        call_number = len(self.calls) + 1
        self.calls.append(
            {
                "lean_code": lean_code,
                "project_dir": project_dir,
                "timeout_seconds": timeout_seconds,
                "backend_name": backend_name,
                "import_strategy": import_strategy,
                "fast_path_enabled": fast_path_enabled,
                "fast_path_fallback_enabled": fast_path_fallback_enabled,
            }
        )
        if self.raise_on_call is not None and call_number == self.raise_on_call:
            raise self.exception
        fallback_used = import_strategy == "generated_with_mathlib_fallback" and any(
            marker in lean_code
            for marker in (
                "fallback_case",
                "p2c7_finset_sum_bad_narrow_import",
                "p2c7_invalid_import_module_fallback",
            )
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
            [
                "init_true",
                "nat_identity",
                "nat_arithmetic",
                "finset_odd_sum",
                "finset_odd_sum_narrow_imports",
                "int_arithmetic",
                "list_append_nil",
                "function_injective_comp",
                "generated_import_fallback_probe",
                "invalid_import_module_fallback",
            ],
        )
        self.assertEqual(
            {case.group for case in cases},
            {CASE_GROUP_LIGHT, CASE_GROUP_REPRESENTATIVE, CASE_GROUP_HEAVY},
        )
        self.assertEqual(len({case.id for case in cases}), len(cases))
        self.assertEqual(len({case.candidate_name for case in cases}), len(cases))
        for case in cases:
            with self.subTest(case=case.id):
                sanitized = sanitize_lean_candidate(case.lean_code)
                self.assertIn("set_option autoImplicit false", sanitized.code)
                self.assertEqual(sanitized.theorem_count, 1)
                self.assertIn("theorem ", sanitized.code)
                self.assertIn(":= by\n  sorry", sanitized.code)
                modules, unsafe_tokens = extract_top_import_modules(sanitized.code)
                self.assertTrue(modules)
                self.assertEqual(unsafe_tokens, ())
                self.assertTrue(
                    all(
                        module == "Init"
                        or module == "Std"
                        or module == "Mathlib"
                        or module.startswith(("Mathlib.", "Std.", "Init."))
                        for module in modules
                    )
                )
        finset_case = next(case for case in cases if case.id == "finset_odd_sum")
        self.assertTrue(finset_case.lean_code.startswith("import Mathlib\n"))
        self.assertIn(
            "infer narrow Finset/BigOperators imports",
            finset_case.description,
        )
        narrow_case = next(
            case for case in cases if case.id == "finset_odd_sum_narrow_imports"
        )
        self.assertIn(
            "import Mathlib.Algebra.BigOperators.Ring.Finset",
            narrow_case.lean_code,
        )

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
        self.assertTrue(report["completed"])
        self.assertFalse(report["aborted"])
        self.assertEqual(report["planned_runs"], 8)
        self.assertEqual(report["completed_runs"], 8)
        self.assertEqual(report["error_count"], 0)
        self.assertIn("started_at", report)
        self.assertIn("finished_at", report)
        self.assertEqual(report["config"]["case_group"], DEFAULT_CASE_GROUP)
        self.assertEqual(report["metrics"]["total_runs"], 8)
        self.assertEqual(report["metrics"]["passed_runs"], 8)
        self.assertEqual(report["metrics"]["fallback_runs"], 2)
        self.assertIn("summary", report)
        self.assertEqual(
            report["summary"]["scope"],
            "direct Lean checker benchmark only; no live /formalize, LLM provider, "
            "Loogle, review endpoint, or trusted write path",
        )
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

    def test_default_group_is_light(self) -> None:
        config = DirectBenchmarkConfig()
        self.assertEqual(config.case_group, CASE_GROUP_LIGHT)

        selected = select_cases(default_benchmark_cases(), case_group=config.case_group)

        self.assertEqual(
            [case.id for case in selected],
            ["init_true", "nat_identity", "nat_arithmetic"],
        )

    def test_case_group_membership(self) -> None:
        cases = default_benchmark_cases()

        self.assertEqual(
            [case.id for case in select_cases(cases, case_group=CASE_GROUP_LIGHT)],
            ["init_true", "nat_identity", "nat_arithmetic"],
        )
        self.assertEqual(
            [case.id for case in select_cases(cases, case_group=CASE_GROUP_REPRESENTATIVE)],
            [
                "init_true",
                "nat_identity",
                "nat_arithmetic",
                "int_arithmetic",
                "list_append_nil",
                "function_injective_comp",
            ],
        )
        self.assertEqual(
            [case.id for case in select_cases(cases, case_group=CASE_GROUP_HEAVY)],
            [
                "finset_odd_sum",
                "finset_odd_sum_narrow_imports",
                "generated_import_fallback_probe",
                "invalid_import_module_fallback",
            ],
        )
        self.assertEqual(
            [case.id for case in select_cases(cases, case_group=CASE_GROUP_ALL)],
            [case.id for case in cases],
        )

    def test_comma_separated_cases_parse_correctly(self) -> None:
        self.assertEqual(
            parse_case_ids(("init_true,nat_arithmetic",)),
            ("init_true", "nat_arithmetic"),
        )
        selected = select_cases(default_benchmark_cases(), ("init_true,nat_arithmetic",))
        self.assertEqual([case.id for case in selected], ["init_true", "nat_arithmetic"])

    def test_whitespace_separated_cases_parse_correctly(self) -> None:
        self.assertEqual(
            parse_case_ids(("init_true nat_arithmetic",)),
            ("init_true", "nat_arithmetic"),
        )
        selected = select_cases(default_benchmark_cases(), ("init_true nat_arithmetic",))
        self.assertEqual([case.id for case in selected], ["init_true", "nat_arithmetic"])

    def test_cases_cli_alias_parses_multiple_ids(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = main(["--list-cases", "--cases", "init_true,nat_arithmetic"])

        self.assertEqual(exit_code, 0)
        self.assertIn("init_true", stdout.getvalue())

    def test_summary_classifies_generated_pass_faster_as_candidate_for_opt_in(self) -> None:
        summary = compute_summary(
            [
                run(
                    case_id="fast_case",
                    strategy="mathlib",
                    status=LeanCheckStatus.PASS_WITH_SORRY,
                    passed=True,
                    elapsed_seconds=12.0,
                ),
                run(
                    case_id="fast_case",
                    strategy="generated_with_mathlib_fallback",
                    status=LeanCheckStatus.PASS_WITH_SORRY,
                    passed=True,
                    elapsed_seconds=3.0,
                ),
            ]
        )

        decision = summary["case_decisions"][0]
        self.assertEqual(decision["classification"], DECISION_CANDIDATE_FOR_OPT_IN)
        self.assertEqual(decision["generated_avg_seconds"], 3.0)
        self.assertEqual(decision["mathlib_avg_seconds"], 12.0)

    def test_summary_classifies_generated_fallback_as_required(self) -> None:
        summary = compute_summary(
            [
                run(
                    case_id="fallback_case",
                    strategy="mathlib",
                    status=LeanCheckStatus.PASS_WITH_SORRY,
                    passed=True,
                    elapsed_seconds=12.0,
                ),
                run(
                    case_id="fallback_case",
                    strategy="generated_with_mathlib_fallback",
                    status=LeanCheckStatus.PASS_WITH_SORRY,
                    passed=True,
                    elapsed_seconds=13.0,
                    fallback=True,
                ),
            ]
        )

        decision = summary["case_decisions"][0]
        self.assertEqual(decision["classification"], DECISION_FALLBACK_REQUIRED)
        self.assertEqual(decision["generated_fallback_count"], 1)

    def test_summary_classifies_timeout_syntax_nonzero_and_crash_as_not_ready(self) -> None:
        failure_statuses = [
            LeanCheckStatus.TIMEOUT,
            LeanCheckStatus.SYNTAX_ERROR,
            LeanCheckStatus.OTHER_ERROR,
            LeanCheckStatus.OTHER_ERROR,
        ]
        returncodes = [None, 1, 1, None]

        for index, status in enumerate(failure_statuses):
            with self.subTest(status=status.value, index=index):
                summary = compute_summary(
                    [
                        run(
                            case_id=f"failure_case_{index}",
                            strategy="mathlib",
                            status=LeanCheckStatus.PASS_WITH_SORRY,
                            passed=True,
                            elapsed_seconds=12.0,
                        ),
                        run(
                            case_id=f"failure_case_{index}",
                            strategy="generated_with_mathlib_fallback",
                            status=status,
                            passed=False,
                            elapsed_seconds=3.0,
                            returncode=returncodes[index],
                        ),
                    ]
                )

                decision = summary["case_decisions"][0]
                self.assertEqual(decision["classification"], DECISION_NOT_READY)
                self.assertIn("PASS_WITH_SORRY", decision["reason"])

    def test_case_decisions_require_mathlib_baseline(self) -> None:
        rows = compute_case_strategy_summary(
            [
                run(
                    case_id="generated_only",
                    strategy="generated_with_mathlib_fallback",
                    status=LeanCheckStatus.PASS_WITH_SORRY,
                    passed=True,
                    elapsed_seconds=1.0,
                )
            ]
        )

        decision = compute_case_decisions(rows)[0]
        self.assertEqual(decision["classification"], DECISION_NOT_READY)
        self.assertIn("mathlib", decision["reason"])

    def test_invalid_import_module_case_records_fallback_not_narrow_pass(self) -> None:
        checker = FakeDirectChecker()
        config = DirectBenchmarkConfig(
            project_dir="/lean-project",
            timeout_seconds=600.0,
            backend_name="subprocess",
            import_strategies=("mathlib", "generated_with_mathlib_fallback"),
            repeats=1,
            case_ids=("invalid_import_module_fallback",),
        )

        report = run_direct_benchmark(config, checker=checker)

        decision = report["summary"]["case_decisions"][0]
        self.assertEqual(decision["case_id"], "invalid_import_module_fallback")
        self.assertEqual(decision["classification"], DECISION_FALLBACK_REQUIRED)
        generated_call = [
            call
            for call in checker.calls
            if call["import_strategy"] == "generated_with_mathlib_fallback"
        ][0]
        self.assertIn("Mathlib.Ai4Math.GeneratedImportProbe.DoesNotExist", generated_call["lean_code"])

    def test_list_cases_cli_does_not_run_checker(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = main(["--list-cases"])

        self.assertEqual(exit_code, 0)
        output = stdout.getvalue()
        self.assertIn("init_true", output)
        self.assertIn("invalid_import_module_fallback", output)
        self.assertIn("group=heavy", output)
        self.assertIn("does not run Lean", output)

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
        with self.assertRaisesRegex(ValueError, "case_group"):
            DirectBenchmarkConfig(case_group="bad")

    def test_progress_events_include_start_finish_and_groups(self) -> None:
        events: list[tuple[str, dict[str, Any]]] = []

        def progress(event: str, payload: Any) -> None:
            events.append((event, dict(payload)))

        checker = FakeDirectChecker()
        config = DirectBenchmarkConfig(
            project_dir="/lean-project",
            timeout_seconds=600.0,
            backend_name="subprocess",
            import_strategies=("mathlib",),
            repeats=1,
            case_group=CASE_GROUP_LIGHT,
        )

        report = run_direct_benchmark(config, checker=checker, progress=progress)

        self.assertTrue(report["completed"])
        self.assertEqual(events[0][0], "benchmark_start")
        self.assertEqual(events[0][1]["planned_runs"], 3)
        start_events = [payload for event, payload in events if event == "run_start"]
        finish_events = [payload for event, payload in events if event == "run_finish"]
        self.assertEqual(len(start_events), 3)
        self.assertEqual(len(finish_events), 3)
        self.assertEqual(start_events[0]["case_group"], CASE_GROUP_LIGHT)
        self.assertEqual(finish_events[0]["status"], LeanCheckStatus.PASS_WITH_SORRY.value)
        self.assertFalse(finish_events[0]["fallback_used"])

    def test_partial_report_on_checker_exception_keeps_completed_runs(self) -> None:
        checker = FakeDirectChecker(raise_on_call=2, exception=RuntimeError("boom"))
        config = DirectBenchmarkConfig(
            project_dir="/lean-project",
            timeout_seconds=600.0,
            backend_name="subprocess",
            import_strategies=("mathlib",),
            repeats=1,
            case_group=CASE_GROUP_LIGHT,
        )

        report = run_direct_benchmark(config, checker=checker)

        self.assertFalse(report["completed"])
        self.assertTrue(report["aborted"])
        self.assertIn("RuntimeError: boom", report["abort_reason"])
        self.assertEqual(report["planned_runs"], 3)
        self.assertEqual(report["completed_runs"], 2)
        self.assertEqual(report["metrics"]["passed_runs"], 1)
        self.assertEqual(report["error_count"], 1)
        self.assertEqual(report["runs"][0]["status"], LeanCheckStatus.PASS_WITH_SORRY.value)
        self.assertEqual(report["runs"][1]["status"], LeanCheckStatus.OTHER_ERROR.value)
        self.assertFalse(report["runs"][1]["passed"])
        self.assertIn("RuntimeError: boom", report["runs"][1]["error"])

    def test_partial_report_on_keyboard_interrupt_marks_aborted(self) -> None:
        checker = FakeDirectChecker(raise_on_call=1, exception=KeyboardInterrupt())
        config = DirectBenchmarkConfig(
            project_dir="/lean-project",
            timeout_seconds=600.0,
            backend_name="subprocess",
            import_strategies=("mathlib",),
            repeats=1,
            case_group=CASE_GROUP_LIGHT,
        )

        report = run_direct_benchmark(config, checker=checker)

        self.assertFalse(report["completed"])
        self.assertTrue(report["aborted"])
        self.assertEqual(report["abort_reason"], "KeyboardInterrupt")
        self.assertEqual(report["completed_runs"], 1)
        self.assertEqual(report["runs"][0]["status"], "ABORTED")
        self.assertFalse(report["runs"][0]["passed"])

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


def run(
    *,
    case_id: str,
    strategy: str,
    status: LeanCheckStatus,
    passed: bool,
    elapsed_seconds: float,
    fallback: bool = False,
    returncode: int | None = 0,
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "candidate_name": case_id,
        "import_strategy": strategy,
        "status": status.value,
        "passed": passed,
        "elapsed_seconds": elapsed_seconds,
        "returncode": returncode,
        "import_fallback_used": fallback,
    }


if __name__ == "__main__":
    unittest.main()
