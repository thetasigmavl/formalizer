from __future__ import annotations

import unittest

from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.validation import SemanticValidationInput, SemanticValidator
from app.validation.semantic_diagnostics import run_semantic_diagnostics


NAT_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem nat_statement (n : Nat) :
    n = n := by
  sorry
"""

INT_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem int_statement (n : Int) :
    n = n := by
  sorry
"""

COMM_GROUP_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem commgroup_candidate {G : Type*} [CommGroup G] (a : G) :
    a * a⁻¹ = 1 := by
  sorry
"""

RANGE_OFF_BY_ONE_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_off_by_one (n : Nat) :
    (Finset.range (n + 1)).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""


class SemanticDiagnosticsTests(unittest.TestCase):
    def test_nat_int_mismatch_is_wrong_domain_warning(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "n = n",
                "formal_choices": ["Use Nat for n"],
            },
            INT_LEAN,
        )

        self.assertIn("wrong_domain", _diagnostic_categories(result.to_dict()))
        self.assertLess(result.score, 1.0)

    def test_group_commgroup_is_stronger_statement_warning(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "group_theory",
                "variables": [{"name": "G", "type": "Group", "role": "object"}],
                "assumptions": ["G is a group"],
                "claim": "Every element times its inverse is the identity.",
                "formal_choices": ["Use [Group G]."],
            },
            COMM_GROUP_LEAN,
        )

        self.assertIn("stronger_statement", _diagnostic_categories(result.to_dict()))

    def test_positive_assumption_missing_is_warning(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": ["0 < n"],
                "claim": "n = n",
                "formal_choices": ["Use Nat for n"],
            },
            NAT_LEAN,
        )

        self.assertIn("missing_assumption", _diagnostic_categories(result.to_dict()))

    def test_finset_range_off_by_one_is_warning(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                "formal_choices": ["Use zero-based indexing", "Use Finset.range n"],
            },
            RANGE_OFF_BY_ONE_LEAN,
        )

        self.assertIn("off_by_one", _diagnostic_categories(result.to_dict()))

    def test_ambiguity_in_normalized_intent_is_warning(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "n = n",
                "formal_choices": ["Use Nat for n"],
                "ambiguities": ["The domain of n is not explicit."],
            },
            NAT_LEAN,
        )

        self.assertIn("ambiguous_original", _diagnostic_categories(result.to_dict()))

    def test_diagnostics_metadata_does_not_change_validation_verdict(self) -> None:
        provider = MockLLMProvider(
            responses={
                "critic": {
                    "label": "PASS",
                    "score": 1.0,
                    "issues": [],
                    "reasoning": "The critic accepts the statement.",
                    "confidence": 0.95,
                }
            }
        )
        validator = SemanticValidator(LLMClient(provider))
        result = validator.validate(
            SemanticValidationInput(
                candidate_id="diagnostics-only",
                original_problem="For every natural number n, n equals itself.",
                canonical_english="For every natural number n, n equals itself.",
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "n = n",
                    "formal_choices": ["Use Nat for n"],
                },
                lean_code=INT_LEAN,
                lean_check_result={
                    "status": LeanCheckStatus.PASS_WITH_SORRY.value,
                    "classification": LeanCheckStatus.PASS_WITH_SORRY.value,
                    "passed": True,
                    "stdout": "",
                    "stderr": "warning: declaration uses 'sorry'",
                    "sanitized_code": INT_LEAN,
                },
            )
        )

        self.assertEqual(result.verdict, "HIGH_CONFIDENCE")
        self.assertIn("semantic_diagnostics", result.report)
        self.assertIn("wrong_domain", _issue_categories(result.report))
        self.assertIsNone(result.report["primary_rejection_reason"])


def _diagnostic_categories(report: dict[str, object]) -> set[str]:
    issues = report.get("diagnostic_issues")
    if not isinstance(issues, list):
        return set()
    return {
        issue["category"]
        for issue in issues
        if isinstance(issue, dict) and isinstance(issue.get("category"), str)
    }


def _issue_categories(report: dict[str, object]) -> set[str]:
    issues = report.get("issue_taxonomy")
    if not isinstance(issues, list):
        return set()
    return {
        issue["category"]
        for issue in issues
        if isinstance(issue, dict) and isinstance(issue.get("category"), str)
    }


if __name__ == "__main__":
    unittest.main()
