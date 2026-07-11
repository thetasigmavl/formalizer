from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from app.llm.openai_provider import OpenAIProvider
from app.retrieval.loogle import LoogleClient
from benchmarks.runner import (
    BenchmarkDatasetError,
    RunnerConfig,
    compute_metrics,
    create_pipeline_for_config,
    default_json_report_path,
    derive_actual_semantic_label,
    load_jsonl_dataset,
    run_benchmark,
    semantic_regression_gate_reasons,
    main as runner_main,
    write_json_report,
)


class BenchmarkRunnerTests(unittest.TestCase):
    def test_jsonl_dataset_loader_works(self) -> None:
        cases = load_jsonl_dataset("benchmarks/datasets/number_theory_smoke.jsonl")

        self.assertEqual(len(cases), 2)
        self.assertEqual(cases[0].id, "nt_sum_first_n_odd_numbers_en")
        self.assertEqual(cases[0].domain, "number_theory")
        self.assertEqual(
            cases[0].expected_lean_contains,
            [
                "(n : Nat)",
                "(Finset.range n).sum (fun k => 2 * k + 1)",
                "n ^ 2",
            ],
        )
        self.assertEqual(cases[0].expected_semantic_label, "semantically_correct")
        self.assertEqual(cases[0].expected_drift_categories, [])
        self.assertIsNone(cases[0].expected_validation_verdict)

    def test_semantic_validation_smoke_dataset_loader_works(self) -> None:
        cases = load_jsonl_dataset("benchmarks/datasets/semantic_validation_smoke.jsonl")

        self.assertGreaterEqual(len(cases), 6)
        labels = {case.expected_semantic_label for case in cases}
        categories = {
            category
            for case in cases
            for category in case.expected_drift_categories
        }
        self.assertIn("semantic_mismatch", labels)
        self.assertIn("ambiguous_or_underspecified", labels)
        self.assertIn("wrong_domain", categories)
        self.assertIn("missing_assumption", categories)
        self.assertIn("stronger_statement", categories)
        self.assertIn("off_by_one", categories)

    def test_semantic_reliability_smoke_dataset_loader_works(self) -> None:
        cases = load_jsonl_dataset("benchmarks/datasets/semantic_reliability_smoke.jsonl")

        self.assertEqual(len(cases), 11)
        labels = {case.expected_semantic_label for case in cases}
        categories = {
            category
            for case in cases
            for category in case.expected_drift_categories
        }
        self.assertTrue(
            {
                "semantically_correct",
                "semantic_mismatch",
                "ambiguous_or_underspecified",
                "hard_gate_failure",
            }.issubset(labels)
        )
        self.assertTrue(
            {
                "wrong_domain",
                "wrong_conclusion",
                "stronger_statement",
                "missing_assumption",
                "off_by_one",
                "ambiguous_original",
                "lean_typecheck",
                "wrong_object_model",
            }.issubset(categories)
        )

    def test_semantic_reliability_extended_dataset_loader_works(self) -> None:
        cases = load_jsonl_dataset("benchmarks/datasets/semantic_reliability_extended.jsonl")

        self.assertGreaterEqual(len(cases), 24)
        labels = {case.expected_semantic_label for case in cases}
        categories = {
            category
            for case in cases
            for category in case.expected_drift_categories
        }
        self.assertTrue(
            {
                "semantically_correct",
                "ambiguous_or_underspecified",
                "semantic_mismatch",
                "hard_gate_failure",
            }.issubset(labels)
        )
        self.assertTrue(
            {
                "ambiguous_original",
                "wrong_domain",
                "wrong_conclusion",
                "wrong_quantifier",
                "off_by_one",
                "missing_assumption",
                "extra_assumption",
                "stronger_statement",
                "weaker_statement",
                "wrong_object_model",
                "lean_typecheck",
            }.issubset(categories)
        )
        problems = " ".join(case.problem for case in cases)
        self.assertIn("first n odd numbers", problems)
        self.assertIn("first n positive odd integers", problems)
        self.assertIn("first n positive integers", problems)

    def test_invalid_jsonl_gives_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "bad.jsonl"
            dataset_path.write_text('{"id": "ok"}\n{"broken"\n', encoding="utf-8")

            with self.assertRaises(BenchmarkDatasetError) as context:
                load_jsonl_dataset(dataset_path)

        self.assertIn("Line 1", str(context.exception))
        self.assertIn("domain must be a non-empty string", str(context.exception))

    def test_malformed_jsonl_gives_line_and_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "bad.jsonl"
            dataset_path.write_text('{"id":"ok","domain":"number_theory","language":"en","problem":"p"}\n{"broken"\n', encoding="utf-8")

            with self.assertRaises(BenchmarkDatasetError) as context:
                load_jsonl_dataset(dataset_path)

        self.assertIn("Line 2", str(context.exception))
        self.assertIn("invalid JSON", str(context.exception))
        self.assertIn("column", str(context.exception))

    def test_invalid_semantic_label_gives_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "bad_label.jsonl"
            dataset_path.write_text(
                json.dumps(
                    {
                        "id": "bad_label",
                        "domain": "number_theory",
                        "language": "en",
                        "problem": "The sum of the first n odd numbers is n squared.",
                        "expected_semantic_label": "semanticaly_correct",
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            with self.assertRaises(BenchmarkDatasetError) as context:
                load_jsonl_dataset(dataset_path)

        self.assertIn("Line 1", str(context.exception))
        self.assertIn("expected_semantic_label must be one of", str(context.exception))

    def test_empty_dataset_returns_zero_case_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "empty.jsonl"
            dataset_path.write_text("\n\n", encoding="utf-8")

            report = run_benchmark(RunnerConfig(dataset_path=str(dataset_path), mock=True))

        metrics = report["metrics"]
        self.assertEqual(metrics["total_cases"], 0)
        self.assertEqual(metrics["completed_cases"], 0)
        self.assertEqual(metrics["failed_cases"], 0)
        self.assertIsNone(metrics["lean_pass_rate"])
        self.assertIsNone(metrics["average_validation_score"])
        self.assertIsNone(metrics["expected_contains_pass_rate"])
        self.assertEqual(report["per_case_results"], [])

    def test_runner_processes_multiple_cases_with_mock_pipeline(self) -> None:
        report = run_benchmark(
            RunnerConfig(
                dataset_path="benchmarks/datasets/number_theory_smoke.jsonl",
                mock=True,
            )
        )

        metrics = report["metrics"]
        self.assertEqual(metrics["total_cases"], 2)
        self.assertEqual(metrics["completed_cases"], 2)
        self.assertEqual(metrics["failed_cases"], 0)
        self.assertEqual(metrics["lean_pass_count"], 2)
        self.assertEqual(metrics["high_confidence_count"], 0)
        self.assertEqual(metrics["human_review_count"], 2)
        self.assertEqual(metrics["expected_contains_pass_count"], 2)
        self.assertEqual(len(report["per_case_results"]), 2)
        self.assertTrue(all(case["task_id"] for case in report["per_case_results"]))

    def test_domain_filter_and_limit_are_applied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "mixed.jsonl"
            dataset_path.write_text(
                "\n".join(
                    json.dumps(item)
                    for item in [
                        {
                            "id": "nt_1",
                            "domain": "number_theory",
                            "language": "en",
                            "problem": "The sum of the first n odd numbers is n squared.",
                        },
                        {
                            "id": "gt_1",
                            "domain": "group_theory",
                            "language": "en",
                            "problem": "In any group, the identity element multiplied by an element equals that element.",
                        },
                        {
                            "id": "gt_2",
                            "domain": "group_theory",
                            "language": "zh",
                            "problem": "在任意群中，单位元乘以任意元素等于该元素。",
                        },
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            report = run_benchmark(
                RunnerConfig(
                    dataset_path=str(dataset_path),
                    domain="group_theory",
                    limit=1,
                    mock=True,
                )
            )

        self.assertEqual(report["metrics"]["total_cases"], 1)
        self.assertEqual(report["per_case_results"][0]["id"], "gt_1")
        self.assertEqual(report["runner_config"]["domain"], "group_theory")
        self.assertEqual(report["runner_config"]["limit"], 1)

    def test_actual_semantic_label_derivation(self) -> None:
        self.assertEqual(
            derive_actual_semantic_label(
                {"issue_taxonomy": [], "hard_gates": {"passed": True}},
                validation_verdict="HIGH_CONFIDENCE",
                lean_check_status="PASS_WITH_SORRY",
            ),
            "semantically_correct",
        )
        self.assertEqual(
            derive_actual_semantic_label(
                {
                    "issue_taxonomy": [
                        {"category": "wrong_domain", "severity": "fail"}
                    ]
                },
                validation_verdict="REJECTED",
                lean_check_status="PASS_WITH_SORRY",
            ),
            "semantic_mismatch",
        )
        self.assertEqual(
            derive_actual_semantic_label(
                {
                    "issue_taxonomy": [
                        {"category": "ambiguous_original", "severity": "warning"}
                    ]
                },
                validation_verdict="NEEDS_REPAIR",
                lean_check_status="PASS_WITH_SORRY",
            ),
            "ambiguous_or_underspecified",
        )
        self.assertEqual(
            derive_actual_semantic_label(
                {"hard_gates": {"passed": False, "issues": [{"gate": "lean_typecheck"}]}},
                validation_verdict="REJECTED",
                lean_check_status="SYNTAX_ERROR",
            ),
            "hard_gate_failure",
        )
        self.assertEqual(
            derive_actual_semantic_label(
                {"lean_check_result": {"status": "TIMEOUT"}},
                validation_verdict="REJECTED",
                lean_check_status=None,
            ),
            "hard_gate_failure",
        )
        self.assertEqual(
            derive_actual_semantic_label(
                {"issue_taxonomy": []},
                validation_verdict="HUMAN_REVIEW",
                lean_check_status="PASS_WITH_SORRY",
            ),
            "unknown",
        )

    def test_metrics_are_computed_correctly(self) -> None:
        metrics = compute_metrics(
            [
                {
                    "lean_check_passed": True,
                    "validation_verdict": "HIGH_CONFIDENCE",
                    "validation_score": 0.9,
                    "expected_semantic_label": "semantically_correct",
                    "actual_semantic_label": "semantically_correct",
                    "semantic_label_match": True,
                    "expected_drift_categories": [],
                    "expected_validation_verdict": "HIGH_CONFIDENCE",
                    "actual_drift_categories": [],
                    "expected_contains_applicable": True,
                    "expected_contains_passed": True,
                    "errors": [],
                },
                {
                    "lean_check_passed": False,
                    "validation_verdict": "REJECTED",
                    "validation_score": 0.0,
                    "expected_semantic_label": "semantic_mismatch",
                    "actual_semantic_label": "semantic_mismatch",
                    "semantic_label_match": True,
                    "expected_drift_categories": ["wrong_domain", "missing_assumption"],
                    "expected_validation_verdict": "REJECTED",
                    "actual_drift_categories": ["wrong_domain"],
                    "expected_contains_applicable": True,
                    "expected_contains_passed": False,
                    "errors": [{"stage": "lean_check", "details": {"category": "TYPE_MISMATCH"}}],
                },
                {
                    "lean_check_passed": True,
                    "validation_verdict": "HUMAN_REVIEW",
                    "validation_score": 0.8,
                    "expected_semantic_label": None,
                    "actual_semantic_label": "unknown",
                    "semantic_label_match": None,
                    "expected_drift_categories": [],
                    "expected_validation_verdict": None,
                    "actual_drift_categories": [],
                    "expected_contains_applicable": False,
                    "expected_contains_passed": None,
                    "runner_error": "boom",
                    "errors": [],
                },
            ]
        )

        self.assertEqual(metrics["total_cases"], 3)
        self.assertEqual(metrics["completed_cases"], 2)
        self.assertEqual(metrics["failed_cases"], 1)
        self.assertEqual(metrics["lean_pass_count"], 2)
        self.assertAlmostEqual(metrics["lean_pass_rate"], 2 / 3)
        self.assertEqual(metrics["human_review_count"], 2)
        self.assertEqual(metrics["high_confidence_count"], 1)
        self.assertEqual(metrics["rejected_count"], 1)
        self.assertAlmostEqual(metrics["average_validation_score"], (0.9 + 0.0 + 0.8) / 3)
        self.assertEqual(metrics["expected_contains_pass_count"], 1)
        self.assertEqual(metrics["expected_contains_case_count"], 2)
        self.assertEqual(metrics["expected_contains_pass_rate"], 0.5)
        self.assertEqual(metrics["semantic_label_total"], 2)
        self.assertEqual(metrics["semantic_label_match_count"], 2)
        self.assertEqual(metrics["semantic_label_match_rate"], 1.0)
        self.assertEqual(metrics["semantic_false_accept_count"], 0)
        self.assertEqual(metrics["semantic_false_reject_count"], 0)
        self.assertEqual(metrics["semantic_unknown_count"], 0)
        self.assertEqual(metrics["semantic_known_mismatch_high_confidence_count"], 0)
        self.assertEqual(
            metrics["semantic_expected_label_counts"],
            {"semantic_mismatch": 1, "semantically_correct": 1},
        )
        self.assertEqual(
            metrics["semantic_actual_label_counts"],
            {"semantic_mismatch": 1, "semantically_correct": 1},
        )
        self.assertEqual(
            metrics["semantic_confusion_matrix"],
            {
                "semantic_mismatch": {"semantic_mismatch": 1},
                "semantically_correct": {"semantically_correct": 1},
            },
        )
        self.assertEqual(metrics["semantic_expected_category_total"], 2)
        self.assertEqual(metrics["semantic_expected_category_match_count"], 1)
        self.assertEqual(metrics["semantic_expected_category_match_rate"], 0.5)
        self.assertEqual(
            metrics["semantic_per_category_summary"]["wrong_domain"],
            {"expected": 1, "matched": 1, "failed": 0, "match_rate": 1.0},
        )
        self.assertEqual(
            metrics["semantic_per_category_summary"]["missing_assumption"],
            {"expected": 1, "matched": 0, "failed": 1, "match_rate": 0.0},
        )
        self.assertEqual(metrics["expected_validation_verdict_match_count"], 2)
        self.assertEqual(metrics["expected_validation_verdict_match_rate"], 1.0)
        self.assertEqual(metrics["error_category_counts"]["TYPE_MISMATCH"], 1)
        self.assertEqual(metrics["error_category_counts"]["runner_error"], 1)

    def test_runner_preserves_semantic_labels_and_drift_categories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "semantic_labels.jsonl"
            dataset_path.write_text(
                json.dumps(
                    {
                        "id": "nt_semantic_label",
                        "domain": "number_theory",
                        "language": "en",
                        "problem": "The sum of the first n odd numbers is n squared.",
                        "expected_semantic_label": "semantically_correct",
                        "expected_drift_categories": [],
                        "expected_validation_verdict": "HUMAN_REVIEW",
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            report = run_benchmark(RunnerConfig(dataset_path=str(dataset_path), mock=True))

        result = report["per_case_results"][0]
        self.assertEqual(result["expected_semantic_label"], "semantically_correct")
        self.assertEqual(result["expected_drift_categories"], [])
        self.assertEqual(result["expected_validation_verdict"], "HUMAN_REVIEW")
        self.assertEqual(result["validation_verdict"], "HUMAN_REVIEW")
        self.assertEqual(result["actual_semantic_label"], "semantically_correct")
        self.assertTrue(result["semantic_label_match"])
        self.assertEqual(result["actual_drift_categories"], [])
        self.assertEqual(report["metrics"]["semantic_label_total"], 1)
        self.assertEqual(report["metrics"]["semantic_label_match_rate"], 1.0)
        self.assertEqual(report["metrics"]["semantic_false_accept_count"], 0)
        self.assertEqual(report["metrics"]["semantic_false_reject_count"], 0)
        self.assertEqual(report["metrics"]["expected_validation_verdict_match_rate"], 1.0)

    def test_runner_reports_import_strategy_metadata(self) -> None:
        report = run_benchmark(
            RunnerConfig(
                dataset_path="benchmarks/datasets/number_theory_smoke.jsonl",
                limit=1,
                mock=True,
            )
        )

        result = report["per_case_results"][0]
        self.assertIn("lean_import_strategy", result)
        self.assertIn("import_attempts", result)
        self.assertEqual(result["import_attempt_count"], len(result["import_attempts"]))
        self.assertTrue(result["import_attempts"])
        self.assertIn("reason", result["import_attempts"][0])
        self.assertIn("fallback_used", result["import_attempts"][0])
        self.assertIn("full_mathlib", result["import_attempts"][0])
        self.assertIn("import_fallback_reason", result)
        self.assertIn("fallback_warning", result)
        self.assertIn("import_attempt_count", report["metrics"])
        self.assertIn("import_fallback_used_count", report["metrics"])
        self.assertIn("full_mathlib_used_count", report["metrics"])

    def test_semantic_reliability_smoke_metrics_are_calibrated(self) -> None:
        report = run_benchmark(
            RunnerConfig(
                dataset_path="benchmarks/datasets/semantic_reliability_smoke.jsonl",
                mock=True,
            )
        )

        metrics = report["metrics"]
        self.assertEqual(metrics["semantic_label_total"], 11)
        self.assertEqual(metrics["semantic_label_match_count"], 11)
        self.assertEqual(metrics["semantic_label_match_rate"], 1.0)
        self.assertEqual(metrics["semantic_false_accept_count"], 0)
        self.assertEqual(metrics["semantic_false_reject_count"], 0)
        self.assertEqual(metrics["semantic_unknown_count"], 0)
        self.assertEqual(
            metrics["semantic_expected_label_counts"],
            {
                "ambiguous_or_underspecified": 1,
                "hard_gate_failure": 1,
                "semantic_mismatch": 6,
                "semantically_correct": 3,
            },
        )
        self.assertEqual(
            metrics["semantic_actual_label_counts"],
            metrics["semantic_expected_label_counts"],
        )
        self.assertEqual(
            metrics["semantic_confusion_matrix"]["semantic_mismatch"],
            {"semantic_mismatch": 6},
        )

    def test_semantic_reliability_extended_metrics_are_calibrated(self) -> None:
        report = run_benchmark(
            RunnerConfig(
                dataset_path="benchmarks/datasets/semantic_reliability_extended.jsonl",
                mock=True,
            )
        )

        metrics = report["metrics"]
        self.assertEqual(metrics["semantic_label_total"], 24)
        self.assertEqual(metrics["semantic_label_match_count"], 24)
        self.assertEqual(metrics["semantic_label_match_rate"], 1.0)
        self.assertEqual(metrics["semantic_false_accept_count"], 0)
        self.assertEqual(metrics["semantic_false_reject_count"], 0)
        self.assertEqual(metrics["semantic_unknown_count"], 0)
        self.assertEqual(metrics["semantic_known_mismatch_high_confidence_count"], 0)
        self.assertEqual(metrics["semantic_expected_category_match_rate"], 1.0)
        self.assertEqual(metrics["expected_validation_verdict_match_rate"], 1.0)
        wrong_quantifier = next(
            case
            for case in report["per_case_results"]
            if case["id"] == "p3d_nt_wrong_quantifier"
        )
        self.assertEqual(wrong_quantifier["expected_validation_verdict"], "REJECTED")
        self.assertEqual(wrong_quantifier["validation_verdict"], "REJECTED")
        self.assertIn(
            "wrong_quantifier",
            wrong_quantifier["actual_drift_categories"],
        )
        for category, category_summary in metrics["semantic_per_category_summary"].items():
            with self.subTest(category=category):
                self.assertEqual(category_summary["failed"], 0)
                self.assertEqual(category_summary["match_rate"], 1.0)

    def test_runner_semantic_category_metrics_use_validation_report(self) -> None:
        metrics = compute_metrics(
            [
                {
                    "expected_drift_categories": ["wrong_conclusion", "missing_assumption"],
                    "actual_drift_categories": ["wrong_conclusion"],
                },
                {
                    "expected_drift_categories": ["ambiguous_original"],
                    "actual_drift_categories": ["ambiguous_original", "off_by_one"],
                },
                {
                    "expected_drift_categories": [],
                    "actual_drift_categories": ["wrong_domain"],
                },
            ]
        )

        self.assertEqual(metrics["semantic_expected_category_total"], 3)
        self.assertEqual(metrics["semantic_expected_category_match_count"], 2)
        self.assertAlmostEqual(metrics["semantic_expected_category_match_rate"], 2 / 3)

    def test_semantic_false_accept_and_false_reject_counts(self) -> None:
        metrics = compute_metrics(
            [
                {
                    "expected_semantic_label": "semantic_mismatch",
                    "actual_semantic_label": "semantically_correct",
                    "validation_verdict": "HIGH_CONFIDENCE",
                },
                {
                    "expected_semantic_label": "ambiguous_or_underspecified",
                    "actual_semantic_label": "unknown",
                    "validation_verdict": "HUMAN_REVIEW",
                },
                {
                    "expected_semantic_label": "semantically_correct",
                    "actual_semantic_label": "semantic_mismatch",
                    "validation_verdict": "REJECTED",
                },
            ]
        )

        self.assertEqual(metrics["semantic_label_total"], 3)
        self.assertEqual(metrics["semantic_label_match_count"], 0)
        self.assertEqual(metrics["semantic_label_match_rate"], 0.0)
        self.assertEqual(metrics["semantic_false_accept_count"], 1)
        self.assertEqual(metrics["semantic_false_reject_count"], 1)
        self.assertEqual(metrics["semantic_unknown_count"], 1)
        self.assertEqual(metrics["semantic_known_mismatch_high_confidence_count"], 1)
        self.assertEqual(
            metrics["semantic_confusion_matrix"],
            {
                "ambiguous_or_underspecified": {"unknown": 1},
                "semantic_mismatch": {"semantically_correct": 1},
                "semantically_correct": {"semantic_mismatch": 1},
            },
        )

    def test_semantic_regression_gate_reasons_cover_strict_p3_conditions(self) -> None:
        metrics = {
            "semantic_false_accept_count": 1,
            "semantic_unknown_count": 1,
            "semantic_false_reject_count": 1,
            "semantic_known_mismatch_high_confidence_count": 1,
            "semantic_label_total": 3,
            "semantic_label_match_rate": 2 / 3,
            "semantic_expected_category_total": 2,
            "semantic_expected_category_match_rate": 0.5,
        }

        reasons = semantic_regression_gate_reasons(metrics)

        self.assertIn("semantic_false_accept_count=1", reasons)
        self.assertIn("semantic_unknown_count=1", reasons)
        self.assertIn("semantic_false_reject_count=1", reasons)
        self.assertIn("semantic_known_mismatch_high_confidence_count=1", reasons)
        self.assertIn("semantic_label_match_rate=0.6666666666666666", reasons)
        self.assertIn("semantic_expected_category_match_rate=0.5", reasons)

    def test_concept_diagnostics_do_not_change_semantic_category_metrics(self) -> None:
        metrics = compute_metrics(
            [
                {
                    "expected_drift_categories": ["wrong_domain"],
                    "actual_drift_categories": [],
                    "validation_report": {
                        "concept_diagnostics": {
                            "model_mismatch_warnings": [
                                {
                                    "category": "wrong_domain_model",
                                    "message": "domain mismatch",
                                }
                            ]
                        }
                    },
                }
            ]
        )

        self.assertEqual(metrics["semantic_expected_category_total"], 1)
        self.assertEqual(metrics["semantic_expected_category_match_count"], 0)
        self.assertEqual(metrics["semantic_expected_category_match_rate"], 0.0)

    def test_old_dataset_without_semantic_labels_remains_compatible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "old_schema.jsonl"
            dataset_path.write_text(
                json.dumps(
                    {
                        "id": "old_case",
                        "domain": "number_theory",
                        "language": "en",
                        "problem": "The sum of the first n odd numbers is n squared.",
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            report = run_benchmark(RunnerConfig(dataset_path=str(dataset_path), mock=True))

        result = report["per_case_results"][0]
        self.assertIsNone(result["expected_semantic_label"])
        self.assertEqual(result["expected_drift_categories"], [])
        self.assertIsNone(result["expected_validation_verdict"])
        self.assertEqual(result["actual_semantic_label"], "semantically_correct")
        self.assertIsNone(result["semantic_label_match"])
        self.assertEqual(report["metrics"]["semantic_label_total"], 0)
        self.assertEqual(report["metrics"]["semantic_label_match_count"], 0)
        self.assertIsNone(report["metrics"]["semantic_label_match_rate"])
        self.assertEqual(report["metrics"]["semantic_false_accept_count"], 0)
        self.assertEqual(report["metrics"]["semantic_false_reject_count"], 0)
        self.assertEqual(report["metrics"]["semantic_unknown_count"], 0)
        self.assertIsNone(report["metrics"]["semantic_expected_category_match_rate"])

    def test_error_category_counts_use_stage_or_unknown_when_category_missing(self) -> None:
        metrics = compute_metrics(
            [
                {"errors": [{"stage": "retrieval", "details": {}}]},
                {"errors": [{"details": {}}]},
            ]
        )

        self.assertEqual(metrics["error_category_counts"]["retrieval"], 1)
        self.assertEqual(metrics["error_category_counts"]["unknown"], 1)

    def test_expected_lean_contains_warning_and_pass_work(self) -> None:
        number_report = run_benchmark(
            RunnerConfig(
                dataset_path="benchmarks/datasets/number_theory_smoke.jsonl",
                limit=1,
                mock=True,
            )
        )
        number_case = number_report["per_case_results"][0]
        self.assertTrue(number_case["expected_contains_passed"])
        self.assertEqual(number_case["warnings"], [])

        group_report = run_benchmark(
            RunnerConfig(
                dataset_path="benchmarks/datasets/group_theory_smoke.jsonl",
                limit=1,
                mock=True,
            )
        )
        group_case = group_report["per_case_results"][0]
        self.assertTrue(group_case["expected_contains_passed"])
        self.assertEqual(group_case["warnings"], [])

        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "missing_contains.jsonl"
            dataset_path.write_text(
                json.dumps(
                    {
                        "id": "nt_missing_fragment",
                        "domain": "number_theory",
                        "language": "en",
                        "problem": "The sum of the first n odd numbers is n squared.",
                        "expected_lean_contains": ["definitely_missing_fragment"],
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            missing_report = run_benchmark(
                RunnerConfig(dataset_path=str(dataset_path), mock=True)
            )

        missing_case = missing_report["per_case_results"][0]
        self.assertFalse(missing_case["expected_contains_passed"])
        self.assertEqual(
            missing_case["expected_contains_missing"],
            ["definitely_missing_fragment"],
        )
        self.assertIn("Expected Lean fragment not found", missing_case["warnings"][0])
        self.assertEqual(missing_report["metrics"]["expected_contains_pass_rate"], 0.0)

    def test_single_case_failure_is_recorded_and_does_not_abort(self) -> None:
        class ExplodingPipeline:
            def __init__(self) -> None:
                self.inner = create_pipeline_for_config(
                    RunnerConfig(
                        dataset_path="benchmarks/datasets/number_theory_smoke.jsonl",
                        mock=True,
                    )
                )
                self.calls = 0

            def run(self, request):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("case failed")
                return self.inner.run(request)

        pipeline = ExplodingPipeline()
        report = run_benchmark(
            RunnerConfig(
                dataset_path="benchmarks/datasets/number_theory_smoke.jsonl",
                mock=True,
            ),
            pipeline_factory=lambda _config: pipeline,
        )

        self.assertEqual(report["metrics"]["total_cases"], 2)
        self.assertEqual(report["metrics"]["completed_cases"], 1)
        self.assertEqual(report["metrics"]["failed_cases"], 1)
        self.assertEqual(report["per_case_results"][0]["status"], "RUNNER_ERROR")
        self.assertIn("case failed", report["per_case_results"][0]["runner_error"])
        self.assertEqual(report["per_case_results"][1]["status"], "HUMAN_REVIEW")

    def test_report_json_contains_metrics_and_per_case_results(self) -> None:
        report = run_benchmark(
            RunnerConfig(
                dataset_path="benchmarks/datasets/number_theory_smoke.jsonl",
                limit=1,
                mock=True,
            )
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = Path(tmp_dir) / "report.json"
            write_json_report(report, output_path)
            loaded = json.loads(output_path.read_text(encoding="utf-8"))

        self.assertIn("timestamp", loaded)
        self.assertIn("dataset_path", loaded)
        self.assertIn("runner_config", loaded)
        self.assertIn("metrics", loaded)
        self.assertIn("per_case_results", loaded)
        self.assertEqual(len(loaded["per_case_results"]), 1)

    def test_report_output_directory_is_created(self) -> None:
        report = run_benchmark(
            RunnerConfig(
                dataset_path="benchmarks/datasets/number_theory_smoke.jsonl",
                limit=1,
                mock=True,
            )
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = Path(tmp_dir) / "nested" / "reports" / "report.json"
            write_json_report(report, output_path)
            self.assertTrue(output_path.exists())

    def test_report_does_not_include_api_key_or_environment(self) -> None:
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "sk-secret-for-test",
                "AI4MATH_LOOGLE_BASE_URL": "https://secret.example/json",
            },
        ):
            report = run_benchmark(
                RunnerConfig(
                    dataset_path="benchmarks/datasets/number_theory_smoke.jsonl",
                    limit=1,
                    mock=True,
                )
            )

        encoded = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("sk-secret-for-test", encoded)
        self.assertNotIn("OPENAI_API_KEY", encoded)
        self.assertNotIn("AI4MATH_LOOGLE_BASE_URL", encoded)
        self.assertNotIn("secret.example", encoded)

    def test_default_report_path_uses_reports_directory(self) -> None:
        self.assertEqual(
            default_json_report_path("benchmarks/datasets/number_theory_smoke.jsonl"),
            Path("benchmarks/reports/number_theory_smoke.json"),
        )

    def test_cli_default_output_path_runs_and_can_be_removed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "cli_smoke.jsonl"
            dataset_path.write_text(
                json.dumps(
                    {
                        "id": "nt_cli",
                        "domain": "number_theory",
                        "language": "en",
                        "problem": "The sum of the first n odd numbers is n squared.",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            output_path = Path("benchmarks/reports/cli_smoke.json")
            if output_path.exists():
                output_path.unlink()

            try:
                stdout = io.StringIO()
                with redirect_stdout(stdout):
                    exit_code = runner_main(["--dataset", str(dataset_path)])
                self.assertEqual(exit_code, 0)
                self.assertIn("Wrote benchmark JSON report", stdout.getvalue())
                self.assertTrue(output_path.exists())
                payload = json.loads(output_path.read_text(encoding="utf-8"))
                self.assertEqual(payload["metrics"]["total_cases"], 1)
            finally:
                if output_path.exists():
                    output_path.unlink()

    def test_cli_semantic_regression_gate_is_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "semantic_mismatch.jsonl"
            dataset_path.write_text(
                json.dumps(
                    {
                        "id": "nt_false_accept",
                        "domain": "number_theory",
                        "language": "en",
                        "problem": "The sum of the first n odd numbers is n squared.",
                        "expected_semantic_label": "semantic_mismatch",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            output_path = Path(tmp_dir) / "report.json"

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                default_exit_code = runner_main(
                    ["--dataset", str(dataset_path), "--output", str(output_path)]
                )
            self.assertEqual(default_exit_code, 0)

            stdout = io.StringIO()
            stderr = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                gated_exit_code = runner_main(
                    [
                        "--dataset",
                        str(dataset_path),
                        "--output",
                        str(output_path),
                        "--fail-on-semantic-regression",
                    ]
                )

        self.assertEqual(gated_exit_code, 1)
        self.assertIn("semantic regression gate failed", stderr.getvalue())
        self.assertIn("semantic_false_accept_count=1", stderr.getvalue())

    def test_cli_semantic_regression_gate_passes_calibrated_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = Path(tmp_dir) / "semantic_reliability_smoke.json"
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = runner_main(
                    [
                        "--dataset",
                        "benchmarks/datasets/semantic_reliability_smoke.jsonl",
                        "--output",
                        str(output_path),
                        "--fail-on-semantic-regression",
                    ]
                )

        self.assertEqual(exit_code, 0)
        self.assertIn("Wrote benchmark JSON report", stdout.getvalue())

    def test_cli_p3_regression_gate_alias_passes_extended_dataset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = Path(tmp_dir) / "semantic_reliability_extended.json"
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = runner_main(
                    [
                        "--dataset",
                        "benchmarks/datasets/semantic_reliability_extended.jsonl",
                        "--output",
                        str(output_path),
                        "--fail-on-p3-regression",
                    ]
                )

        self.assertEqual(exit_code, 0)
        self.assertIn("Wrote benchmark JSON report", stdout.getvalue())

    def test_cli_validates_hard_theorem_ir_dataset_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = Path(tmp_dir) / "hard_ir_report.json"
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = runner_main(
                    [
                        "--dataset",
                        "benchmarks/datasets/hard_theorem_formalization.jsonl",
                        "--validate-ir-only",
                        "--output",
                        str(output_path),
                    ]
                )

            report = json.loads(output_path.read_text(encoding="utf-8"))

        self.assertEqual(exit_code, 0)
        self.assertIn("semantic IR benchmark validation report", stdout.getvalue())
        self.assertTrue(report["valid"])
        self.assertGreaterEqual(report["total_rows"], 25)
        self.assertEqual(report["failure_count"], 0)
        self.assertIn("probability", report["domain_counts"])

    def test_cli_audits_hard_theorem_ir_dataset_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = Path(tmp_dir) / "hard_ir_audit.json"
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = runner_main(
                    [
                        "--dataset",
                        "benchmarks/datasets/hard_theorem_formalization.jsonl",
                        "--audit-semantic-ir",
                        "--output",
                        str(output_path),
                    ]
                )

            report = json.loads(output_path.read_text(encoding="utf-8"))

        self.assertEqual(exit_code, 0)
        self.assertIn("semantic IR audit report", stdout.getvalue())
        self.assertTrue(report["passed"])
        self.assertGreaterEqual(report["total_cases"], 25)
        self.assertEqual(report["failure_count"], 0)
        self.assertIn("topology", report["domain_counts"])

    def test_cli_semantic_ir_audit_failure_returns_nonzero(self) -> None:
        from app.validation.semantic_ir import load_hard_theorem_benchmark_jsonl

        row = load_hard_theorem_benchmark_jsonl(
            "benchmarks/datasets/hard_theorem_formalization.jsonl"
        )[0].to_dict()
        row["expected_ir"]["quantifiers"] = []
        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "bad_hard_ir.jsonl"
            dataset_path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            output_path = Path(tmp_dir) / "bad_audit.json"
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = runner_main(
                    [
                        "--dataset",
                        str(dataset_path),
                        "--audit-semantic-ir",
                        "--output",
                        str(output_path),
                    ]
                )

            report = json.loads(output_path.read_text(encoding="utf-8"))

        self.assertEqual(exit_code, 1)
        self.assertIn("semantic IR audit report", stdout.getvalue())
        self.assertFalse(report["passed"])
        self.assertEqual(report["failure_count"], 1)
        categories = {
            issue["category"]
            for case in report["case_results"]
            for issue in case["issues"]
        }
        self.assertIn("missing_quantifier", categories)

    def test_cli_dataset_error_returns_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dataset_path = Path(tmp_dir) / "bad.jsonl"
            dataset_path.write_text('{"broken"\n', encoding="utf-8")
            output_path = Path(tmp_dir) / "report.json"

            stderr = io.StringIO()
            with redirect_stderr(stderr):
                exit_code = runner_main(
                    ["--dataset", str(dataset_path), "--output", str(output_path)]
                )

        self.assertEqual(exit_code, 2)
        self.assertIn("benchmark dataset error", stderr.getvalue())
        self.assertFalse(output_path.exists())

    def test_cli_invalid_config_argument_exits_nonzero(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as context:
                runner_main(
                    [
                        "--dataset",
                        "benchmarks/datasets/number_theory_smoke.jsonl",
                        "--limit",
                        "-1",
                    ]
                )

        self.assertEqual(context.exception.code, 2)
        self.assertIn("value must be non-negative", stderr.getvalue())

    def test_generated_reports_are_ignored_by_git(self) -> None:
        result = subprocess.run(
            ["git", "check-ignore", "benchmarks/reports/example.json"],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("benchmarks/reports/example.json", result.stdout)

    def test_mock_runner_does_not_call_openai_loogle_or_real_lean(self) -> None:
        with patch.object(OpenAIProvider, "complete", side_effect=AssertionError("OpenAI used")):
            with patch.object(LoogleClient, "search", side_effect=AssertionError("Loogle used")):
                with patch("subprocess.run", side_effect=AssertionError("real Lean used")):
                    report = run_benchmark(
                        RunnerConfig(
                            dataset_path="benchmarks/datasets/group_theory_smoke.jsonl",
                            mock=True,
                        )
                    )

        self.assertEqual(report["metrics"]["total_cases"], 2)
        self.assertEqual(report["metrics"]["lean_pass_count"], 2)
        self.assertEqual(report["runner_config"]["llm_provider"], "mock")
        self.assertEqual(report["runner_config"]["lean_checker"], "fake")
        self.assertEqual(report["runner_config"]["external_retrieval"], "disabled")


if __name__ == "__main__":
    unittest.main()
