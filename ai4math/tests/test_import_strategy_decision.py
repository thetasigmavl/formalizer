from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from app.lean.direct_benchmark import (
    CASE_GROUP_HEAVY,
    CASE_GROUP_LIGHT,
    CASE_GROUP_REPRESENTATIVE,
)
from app.lean.import_strategy_decision import (
    P2C9_DECISION_KEEP_MATHLIB,
    P2C9_DECISION_LIMITED_OPT_IN,
    ImportStrategyDecisionConfig,
    analyze_import_strategy_report,
    main,
    write_json_report,
)
from app.lean.imports import (
    DEFAULT_LEAN_IMPORT_STRATEGY,
    GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
)
from app.lean.parser import LeanCheckStatus


class ImportStrategyDecisionTests(unittest.TestCase):
    def test_representative_passes_without_fallback_and_clear_speedup_is_opt_in_candidate(
        self,
    ) -> None:
        report = benchmark_report(
            cases=[case("nat_arithmetic", CASE_GROUP_LIGHT), case("int_arithmetic", CASE_GROUP_REPRESENTATIVE)],
            runs=[
                run("nat_arithmetic", DEFAULT_LEAN_IMPORT_STRATEGY, 100.0),
                run("nat_arithmetic", GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY, 10.0),
                run("int_arithmetic", DEFAULT_LEAN_IMPORT_STRATEGY, 120.0),
                run("int_arithmetic", GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY, 12.0),
            ],
        )

        decision = analyze_import_strategy_report(report)

        self.assertEqual(decision["decision"], P2C9_DECISION_LIMITED_OPT_IN)
        self.assertTrue(decision["ready_for_limited_opt_in"])
        self.assertEqual(decision["production_default"], DEFAULT_LEAN_IMPORT_STRATEGY)
        self.assertEqual(
            decision["recommended_import_strategy"],
            GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
        )
        self.assertEqual(
            decision["candidate_case_ids"],
            ["int_arithmetic", "nat_arithmetic"],
        )
        self.assertEqual(decision["blocking_reasons"], [])
        int_case = by_case(decision, "int_arithmetic")
        self.assertTrue(int_case["eligible_for_limited_opt_in"])
        self.assertEqual(int_case["speedup_ratio"], 10.0)
        self.assertEqual(
            decision["safety"]["semantic_scope"],
            "does not decide semantic equivalence; validation and human review boundaries are unchanged",
        )
        self.assertIn("Lean", decision["safety"]["does_not_call"])

    def test_light_only_results_do_not_enable_default_config(self) -> None:
        report = benchmark_report(
            cases=[case("nat_arithmetic", CASE_GROUP_LIGHT)],
            runs=[
                run("nat_arithmetic", DEFAULT_LEAN_IMPORT_STRATEGY, 100.0),
                run("nat_arithmetic", GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY, 10.0),
            ],
        )

        decision = analyze_import_strategy_report(report)

        self.assertEqual(decision["decision"], P2C9_DECISION_KEEP_MATHLIB)
        self.assertFalse(decision["ready_for_limited_opt_in"])
        self.assertEqual(decision["candidate_case_ids"], ["nat_arithmetic"])
        self.assertIn(
            "at least one representative-group candidate is required before production opt-in",
            decision["blocking_reasons"],
        )

    def test_light_only_can_be_allowed_for_local_experiment_decision(self) -> None:
        report = benchmark_report(
            cases=[case("nat_arithmetic", CASE_GROUP_LIGHT)],
            runs=[
                run("nat_arithmetic", DEFAULT_LEAN_IMPORT_STRATEGY, 100.0),
                run("nat_arithmetic", GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY, 10.0),
            ],
        )
        config = ImportStrategyDecisionConfig(require_representative_case=False)

        decision = analyze_import_strategy_report(report, config=config)

        self.assertEqual(decision["decision"], P2C9_DECISION_LIMITED_OPT_IN)
        self.assertTrue(decision["ready_for_limited_opt_in"])

    def test_generated_fallback_keeps_mathlib_default(self) -> None:
        report = benchmark_report(
            cases=[case("finset_probe", CASE_GROUP_REPRESENTATIVE)],
            runs=[
                run("finset_probe", DEFAULT_LEAN_IMPORT_STRATEGY, 120.0),
                run(
                    "finset_probe",
                    GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
                    11.0,
                    fallback=True,
                ),
            ],
        )

        decision = analyze_import_strategy_report(report)

        self.assertEqual(decision["decision"], P2C9_DECISION_KEEP_MATHLIB)
        self.assertEqual(decision["candidate_case_ids"], [])
        self.assertEqual(decision["blocked_case_ids"], ["finset_probe"])
        evaluation = by_case(decision, "finset_probe")
        self.assertFalse(evaluation["eligible_for_limited_opt_in"])
        self.assertEqual(evaluation["generated_fallback_count"], 1)
        self.assertIn(
            "generated strategy used full Mathlib fallback on at least one run",
            evaluation["reasons"],
        )

    def test_failed_generated_status_keeps_mathlib_default(self) -> None:
        report = benchmark_report(
            cases=[case("timeout_case", CASE_GROUP_REPRESENTATIVE)],
            runs=[
                run("timeout_case", DEFAULT_LEAN_IMPORT_STRATEGY, 120.0),
                run(
                    "timeout_case",
                    GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
                    30.0,
                    status=LeanCheckStatus.TIMEOUT,
                    passed=False,
                ),
            ],
        )

        decision = analyze_import_strategy_report(report)

        self.assertEqual(decision["decision"], P2C9_DECISION_KEEP_MATHLIB)
        evaluation = by_case(decision, "timeout_case")
        self.assertIn(
            "generated strategy did not reliably produce PASS_WITH_SORRY",
            evaluation["reasons"],
        )
        self.assertIn(
            "no eligible case satisfied PASS_WITH_SORRY, no-fallback, and speedup gates",
            decision["blocking_reasons"],
        )

    def test_incomplete_report_blocks_even_when_case_looks_fast(self) -> None:
        report = benchmark_report(
            completed=False,
            aborted=True,
            cases=[case("int_arithmetic", CASE_GROUP_REPRESENTATIVE)],
            runs=[
                run("int_arithmetic", DEFAULT_LEAN_IMPORT_STRATEGY, 120.0),
                run("int_arithmetic", GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY, 12.0),
            ],
        )

        decision = analyze_import_strategy_report(report)

        self.assertEqual(decision["decision"], P2C9_DECISION_KEEP_MATHLIB)
        self.assertEqual(decision["candidate_case_ids"], ["int_arithmetic"])
        self.assertIn(
            "report 1 (2026-06-07T00:00:00+00:00) is not a completed benchmark report",
            decision["blocking_reasons"],
        )
        self.assertIn(
            "report 1 (2026-06-07T00:00:00+00:00) was aborted",
            decision["blocking_reasons"],
        )

    def test_heavy_case_is_excluded_by_default(self) -> None:
        report = benchmark_report(
            cases=[case("finset_odd_sum", CASE_GROUP_HEAVY)],
            runs=[
                run("finset_odd_sum", DEFAULT_LEAN_IMPORT_STRATEGY, 400.0),
                run("finset_odd_sum", GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY, 40.0),
            ],
        )

        decision = analyze_import_strategy_report(report)

        self.assertEqual(decision["excluded_case_ids"], ["finset_odd_sum"])
        evaluation = by_case(decision, "finset_odd_sum")
        self.assertFalse(evaluation["eligible_for_analysis"])
        self.assertIn("case_group 'heavy' is not eligible for opt-in", evaluation["reasons"])

    def test_min_speedup_ratio_is_enforced(self) -> None:
        report = benchmark_report(
            cases=[case("int_arithmetic", CASE_GROUP_REPRESENTATIVE)],
            runs=[
                run("int_arithmetic", DEFAULT_LEAN_IMPORT_STRATEGY, 20.0),
                run("int_arithmetic", GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY, 12.0),
            ],
        )

        decision = analyze_import_strategy_report(report)

        self.assertEqual(decision["decision"], P2C9_DECISION_KEEP_MATHLIB)
        evaluation = by_case(decision, "int_arithmetic")
        self.assertAlmostEqual(evaluation["speedup_ratio"], 20.0 / 12.0)
        self.assertTrue(
            any("below required" in reason for reason in evaluation["reasons"])
        )

    def test_cli_reads_report_writes_decision_and_prints_summary(self) -> None:
        report = benchmark_report(
            cases=[case("int_arithmetic", CASE_GROUP_REPRESENTATIVE)],
            runs=[
                run("int_arithmetic", DEFAULT_LEAN_IMPORT_STRATEGY, 120.0),
                run("int_arithmetic", GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY, 12.0),
            ],
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            report_path = Path(tmp_dir) / "benchmark.json"
            output_path = Path(tmp_dir) / "decision.json"
            write_json_report(report, report_path)

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main([str(report_path), "--output", str(output_path)])

            self.assertEqual(exit_code, 0)
            self.assertTrue(output_path.is_file())
            output = stdout.getvalue()
            self.assertIn("p2c9 Lean import-strategy decision", output)
            self.assertIn("decision: limited_opt_in_candidate", output)
            self.assertIn("case=int_arithmetic", output)
            self.assertIn("no Lean or live /formalize run", output)

    def test_cli_explicit_allowed_group_replaces_default_groups(self) -> None:
        report = benchmark_report(
            cases=[case("finset_odd_sum", CASE_GROUP_HEAVY)],
            runs=[
                run("finset_odd_sum", DEFAULT_LEAN_IMPORT_STRATEGY, 400.0),
                run("finset_odd_sum", GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY, 40.0),
            ],
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            report_path = Path(tmp_dir) / "benchmark.json"
            output_path = Path(tmp_dir) / "decision.json"
            write_json_report(report, report_path)

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        str(report_path),
                        "--output",
                        str(output_path),
                        "--allowed-case-group",
                        CASE_GROUP_HEAVY,
                        "--allow-light-only",
                    ]
                )

            self.assertEqual(exit_code, 0)
            decision = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(decision["config"]["allowed_case_groups"], [CASE_GROUP_HEAVY])
            self.assertEqual(decision["candidate_case_ids"], ["finset_odd_sum"])

    def test_config_rejects_unsafe_gate_values(self) -> None:
        with self.assertRaisesRegex(ValueError, "min_speedup_ratio"):
            ImportStrategyDecisionConfig(min_speedup_ratio=1.0)
        with self.assertRaisesRegex(ValueError, "min_runs_per_strategy"):
            ImportStrategyDecisionConfig(min_runs_per_strategy=0)
        with self.assertRaisesRegex(ValueError, "allowed_case_groups"):
            ImportStrategyDecisionConfig(allowed_case_groups=())
        with self.assertRaisesRegex(ValueError, "unknown allowed_case_groups"):
            ImportStrategyDecisionConfig(allowed_case_groups=("bad",))


def by_case(decision: dict[str, Any], case_id: str) -> dict[str, Any]:
    return [
        row for row in decision["case_evaluations"] if row["case_id"] == case_id
    ][0]


def benchmark_report(
    *,
    cases: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    completed: bool = True,
    aborted: bool = False,
) -> dict[str, Any]:
    return {
        "timestamp": "2026-06-07T00:00:00+00:00",
        "started_at": "2026-06-07T00:00:00+00:00",
        "finished_at": "2026-06-07T00:01:00+00:00",
        "completed": completed,
        "aborted": aborted,
        "planned_runs": len(runs),
        "completed_runs": len(runs),
        "error_count": sum(1 for item in runs if item["passed"] is not True),
        "config": {
            "case_group": CASE_GROUP_REPRESENTATIVE,
            "runner_scope": "direct Lean checker benchmark only",
        },
        "safety": {"scope": "direct Lean checker benchmark"},
        "summary": {"scope": "direct Lean checker benchmark only"},
        "cases": cases,
        "runs": runs,
    }


def case(case_id: str, group: str) -> dict[str, Any]:
    return {
        "id": case_id,
        "description": case_id,
        "candidate_name": case_id,
        "group": group,
        "import_expectation": "measure",
        "operator_notes": "synthetic unit test case",
        "lean_code": "",
    }


def run(
    case_id: str,
    strategy: str,
    elapsed_seconds: float,
    *,
    status: LeanCheckStatus = LeanCheckStatus.PASS_WITH_SORRY,
    passed: bool = True,
    fallback: bool = False,
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "candidate_name": case_id,
        "case_group": CASE_GROUP_REPRESENTATIVE,
        "import_strategy": strategy,
        "status": status.value,
        "passed": passed,
        "elapsed_seconds": elapsed_seconds,
        "returncode": 0 if passed else 1,
        "import_fallback_used": fallback,
    }


if __name__ == "__main__":
    unittest.main()
