from __future__ import annotations

import unittest

from app.validation.audit import run_semantic_validation_audit
from app.validation.audit_fixtures import curated_semantic_audit_cases


class SemanticAuditFixturesTests(unittest.TestCase):
    def test_curated_fixtures_are_unique_and_have_metadata(self) -> None:
        cases = curated_semantic_audit_cases()
        case_ids = [case.case_id for case in cases]

        self.assertGreaterEqual(len(cases), 10)
        self.assertEqual(len(case_ids), len(set(case_ids)))
        self.assertTrue(all(case.domain for case in cases))
        self.assertTrue(all(case.issue_family or case.expected_semantic_label for case in cases))
        self.assertTrue(all(case.rationale or case.notes for case in cases))
        self.assertIn("number_theory", {case.domain for case in cases})
        self.assertIn("group_theory", {case.domain for case in cases})

    def test_curated_fixtures_are_calibrated(self) -> None:
        summary = run_semantic_validation_audit(curated_semantic_audit_cases())

        self.assertEqual(summary["failed_cases"], 0)
        self.assertEqual(summary["passed_cases"], summary["total_cases"])
        self.assertEqual(summary["expected_category_match_rate"], 1.0)
        self.assertGreaterEqual(summary["category_counts"].get("wrong_domain", 0), 2)
        self.assertGreaterEqual(summary["category_counts"].get("ambiguous_original", 0), 2)
        self.assertIn("HIGH_CONFIDENCE", summary["verdict_counts"])

    def test_curated_fixtures_expose_mathlib_context_metadata(self) -> None:
        summary = run_semantic_validation_audit(curated_semantic_audit_cases())
        by_id = {item["case_id"]: item for item in summary["per_case_results"]}

        odd_sum = _mathlib_context(by_id["nt_correct_odd_sum"])
        self.assertTrue({"Nat", "Finset.range", "Finset.sum", "Pow.pow"}.issubset(
            _canonical_names(odd_sum)
        ))

        group_inverse = _mathlib_context(by_id["gt_group_to_commgroup_stronger"])
        self.assertTrue({"CommGroup", "Inv.inv", "Mul.mul"}.issubset(
            _canonical_names(group_inverse)
        ))
        comm_group = _resolved_item(group_inverse, "CommGroup")
        self.assertIn("commutative_group", comm_group["semantic_tags"])

        monoid_inverse = _mathlib_context(by_id["gt_monoid_inverse_wrong_model"])
        monoid = _resolved_item(monoid_inverse, "Monoid")
        self.assertIn("no_inverse", monoid["semantic_tags"])
        self.assertNotIn("inverse", monoid["semantic_tags"])
        self.assertIn("Monoid", _canonical_names(monoid_inverse))

    def test_curated_fixtures_expose_concept_diagnostics_metadata(self) -> None:
        summary = run_semantic_validation_audit(curated_semantic_audit_cases())
        by_id = {item["case_id"]: item for item in summary["per_case_results"]}

        odd_sum = _concept_diagnostics(by_id["nt_correct_odd_sum"])
        self.assertIn("finite_sum", odd_sum["matched_concepts"])
        self.assertNotIn("finite_sum", odd_sum["missing_concepts"])

        comm_group = _concept_diagnostics(by_id["gt_group_to_commgroup_stronger"])
        self.assertTrue(
            any(
                item["expected"] == "group" and item["actual"] == "commutative_group"
                for item in comm_group["stronger_concepts"]
            )
        )

        monoid_inverse = _concept_diagnostics(by_id["gt_monoid_inverse_wrong_model"])
        self.assertIn("inverse", monoid_inverse["missing_concepts"])
        self.assertTrue(monoid_inverse["model_mismatch_warnings"])


def _mathlib_context(case_result: dict[str, object]) -> dict[str, object]:
    report = case_result.get("validation_report")
    if isinstance(report, dict):
        context = report.get("mathlib_context")
        if isinstance(context, dict):
            return context
    raise AssertionError("missing mathlib_context")


def _canonical_names(report: dict[str, object]) -> set[str]:
    items = report.get("resolved_items")
    if not isinstance(items, list):
        return set()
    return {
        item["canonical_name"]
        for item in items
        if isinstance(item, dict) and isinstance(item.get("canonical_name"), str)
    }


def _resolved_item(report: dict[str, object], canonical_name: str) -> dict[str, object]:
    items = report.get("resolved_items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and item.get("canonical_name") == canonical_name:
                return item
    raise AssertionError(f"missing resolved item {canonical_name}")


def _concept_diagnostics(case_result: dict[str, object]) -> dict[str, object]:
    report = case_result.get("validation_report")
    if isinstance(report, dict):
        diagnostics = report.get("concept_diagnostics")
        if isinstance(diagnostics, dict):
            return diagnostics
    raise AssertionError("missing concept_diagnostics")


if __name__ == "__main__":
    unittest.main()
