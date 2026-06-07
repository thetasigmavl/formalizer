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


if __name__ == "__main__":
    unittest.main()
