from __future__ import annotations

import unittest

from app.lean.parser import LeanCheckStatus
from app.validation.audit import (
    SemanticAuditCase,
    render_semantic_audit_markdown,
    run_semantic_validation_audit,
)


ODD_SUM_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem number_theory_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

ODD_SUM_NARROW_IMPORTS_LEAN = """\
import Mathlib.Algebra.BigOperators.Ring.Finset
import Mathlib.Data.Finset.Range
import Mathlib.Data.Nat.Basic

set_option autoImplicit false

theorem sum_first_n_positive_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

ODD_SUM_WRONG_CONCLUSION_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem wrong_odd_sum_conclusion (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n := by
  sorry
"""

ODD_SUM_POSITIVE_N_LEAN = """\
import Mathlib.Data.Nat.Basic
import Mathlib.Data.Finset.Range
import Mathlib.Algebra.BigOperators.Ring.Finset

set_option autoImplicit false

theorem sum_first_n_positive_odd_numbers (n : Nat) (hn : 0 < n) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

EXTRA_ASSUMPTION_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_with_extra_h (n : Nat) (h : 0 < n) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

COMM_GROUP_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem commgroup_candidate {G : Type*} [CommGroup G] (a : G) :
    a * a⁻¹ = 1 := by
  sorry
"""

UNKNOWN_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem unknown_statement (x : MysteryType) :
    Custom.Namespace.foo x = x := by
  sorry
"""

NAT_EQ_SELF_LEAN = """\
import Std

set_option autoImplicit false

theorem nat_eq_self (n : Nat) : n = n := by
  sorry
"""

ODD_SUM_INTENT = {
    "domain": "number_theory",
    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
    "assumptions": [],
    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
    "formal_choices": ["Use Finset.range n"],
}


class SemanticValidationAuditTests(unittest.TestCase):
    def test_audit_harness_reports_expected_verdicts_and_categories(self) -> None:
        summary = run_semantic_validation_audit(
            [
                SemanticAuditCase(
                    case_id="simple_pass",
                    original_problem="The sum of the first n odd numbers is n squared.",
                    canonical_english=(
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    normalized_intent=ODD_SUM_INTENT,
                    lean_code=ODD_SUM_LEAN,
                    expected_verdict="HIGH_CONFIDENCE",
                ),
                SemanticAuditCase(
                    case_id="narrow_imports_simple_pass",
                    original_problem="The sum of the first n odd numbers is n squared.",
                    canonical_english=(
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    normalized_intent=ODD_SUM_INTENT,
                    lean_code=ODD_SUM_NARROW_IMPORTS_LEAN,
                    expected_verdict="HIGH_CONFIDENCE",
                ),
                SemanticAuditCase(
                    case_id="positive_integer_count_nat_range",
                    original_problem="The sum of the first n odd numbers is n squared.",
                    canonical_english=(
                        "For every positive integer n, the sum of the first n odd numbers is n squared."
                    ),
                    normalized_intent={
                        "domain": "number_theory",
                        "variables": [
                            {"name": "n", "type": "positive integer", "role": "count"}
                        ],
                        "assumptions": [],
                        "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                        "formal_choices": [
                            "Use Finset.range n",
                            "Use zero-based indexing",
                            "n is a positive integer count variable",
                        ],
                        "ambiguities": [],
                    },
                    lean_code=ODD_SUM_POSITIVE_N_LEAN,
                    expected_verdict="HIGH_CONFIDENCE",
                ),
                SemanticAuditCase(
                    case_id="import_only_false_reject",
                    original_problem="The sum of the first n odd numbers is n squared.",
                    canonical_english=(
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    normalized_intent=ODD_SUM_INTENT,
                    lean_code=ODD_SUM_NARROW_IMPORTS_LEAN,
                    expected_verdict="HUMAN_REVIEW",
                    critic_response={
                        "label": "FAIL",
                        "score": 0.1,
                        "issues": [
                            "wrong domain: uses specific Mathlib imports instead of exactly import Mathlib"
                        ],
                        "reasoning": (
                            "The theorem correctly represents the original statement; "
                            "specific Mathlib imports do not change theorem meaning."
                        ),
                        "confidence": 0.9,
                    },
                    backtranslator_response={
                        "natural_language": (
                            "For every natural number n, the sum of the first n odd numbers is n squared."
                        ),
                        "variables": ["n : Nat"],
                        "assumptions": [],
                        "claim": "The first n odd numbers sum to n squared.",
                        "ambiguities": [],
                        "confidence": 0.95,
                    },
                ),
                SemanticAuditCase(
                    case_id="nat_eq_self_false_critic",
                    original_problem="For every natural number n, n is equal to itself.",
                    canonical_english="For every natural number n, n is equal to itself.",
                    normalized_intent={
                        "domain": "number_theory",
                        "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                        "assumptions": [],
                        "claim": "n = n",
                        "formal_choices": ["Use Nat for n"],
                        "ambiguities": [],
                    },
                    lean_code=NAT_EQ_SELF_LEAN,
                    expected_verdict="HUMAN_REVIEW",
                    critic_response={
                        "label": "FAIL",
                        "score": 0.1,
                        "issues": [],
                        "reasoning": "The critic disagreed but did not identify semantic drift.",
                        "confidence": 0.85,
                    },
                    backtranslator_response={
                        "natural_language": "For every natural number n, n is equal to itself.",
                        "variables": ["n : Nat"],
                        "assumptions": [],
                        "claim": "n = n",
                        "ambiguities": [],
                        "confidence": 0.7,
                    },
                ),
                SemanticAuditCase(
                    case_id="semantic_mismatch",
                    original_problem="The sum of the first n odd numbers is n squared.",
                    canonical_english=(
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    normalized_intent=ODD_SUM_INTENT,
                    lean_code=ODD_SUM_WRONG_CONCLUSION_LEAN,
                    expected_categories=("wrong_conclusion",),
                    critic_response={
                        "label": "FAIL",
                        "score": 1.0,
                        "issues": ["wrong conclusion"],
                        "reasoning": "The Lean conclusion differs from the normalized claim.",
                        "confidence": 0.95,
                    },
                ),
                SemanticAuditCase(
                    case_id="hidden_assumption",
                    original_problem="The sum of the first n odd numbers is n squared.",
                    canonical_english=(
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    normalized_intent=ODD_SUM_INTENT,
                    lean_code=EXTRA_ASSUMPTION_LEAN,
                    expected_verdict="REJECTED",
                    expected_categories=("extra_assumption",),
                ),
                SemanticAuditCase(
                    case_id="stronger_statement",
                    original_problem="In a group, every element times its inverse is the identity.",
                    canonical_english=(
                        "For every group G and every element a of G, a times its inverse is one."
                    ),
                    normalized_intent={
                        "domain": "group_theory",
                        "variables": [{"name": "G", "type": "Group", "role": "object"}],
                        "assumptions": ["G is a group"],
                        "claim": "Every element times its inverse is the identity.",
                        "formal_choices": ["Use [Group G]."],
                    },
                    lean_code=COMM_GROUP_LEAN,
                    expected_verdict="REJECTED",
                    expected_categories=("stronger_statement",),
                ),
                SemanticAuditCase(
                    case_id="missing_assumption",
                    original_problem=(
                        "For positive n, the sum of the first n odd numbers is n squared."
                    ),
                    canonical_english=(
                        "For every positive natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    normalized_intent={
                        **ODD_SUM_INTENT,
                        "assumptions": ["0 < n"],
                    },
                    lean_code=ODD_SUM_LEAN,
                    expected_categories=("missing_assumption",),
                    critic_response={
                        "label": "FAIL",
                        "score": 0.6,
                        "issues": ["missing assumption: n is positive"],
                        "reasoning": "The Lean statement omits a condition from the original problem.",
                        "confidence": 0.92,
                    },
                ),
                SemanticAuditCase(
                    case_id="ambiguous_original",
                    original_problem="The first n odd numbers sum to n squared.",
                    canonical_english="The first n odd numbers sum to n squared.",
                    normalized_intent=ODD_SUM_INTENT,
                    lean_code=ODD_SUM_LEAN,
                    expected_categories=("ambiguous_original",),
                    critic_response={
                        "label": "UNCERTAIN",
                        "score": 0.7,
                        "issues": [
                            "ambiguous original: first n odd numbers could be indexed differently"
                        ],
                        "reasoning": "The original wording leaves an indexing convention implicit.",
                        "confidence": 0.7,
                    },
                ),
                SemanticAuditCase(
                    case_id="hard_gate_failure",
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
                ),
                SemanticAuditCase(
                    case_id="critic_uncertain",
                    original_problem="The first n odd numbers sum to n squared.",
                    canonical_english="The first n odd numbers sum to n squared.",
                    normalized_intent=ODD_SUM_INTENT,
                    lean_code=ODD_SUM_LEAN,
                    expected_categories=("ambiguous_original",),
                    critic_response={
                        "label": "UNCERTAIN",
                        "score": 0.4,
                        "issues": [],
                        "reasoning": "The semantic match needs human review.",
                        "confidence": 0.5,
                    },
                ),
            ]
        )

        self.assertEqual(summary["total_cases"], 12)
        self.assertEqual(summary["failed_cases"], 0)
        self.assertEqual(summary["passed_cases"], 12)
        self.assertIn("category_counts", summary)
        self.assertIn("verdict_counts", summary)
        self.assertEqual(summary["expected_category_match_rate"], 1.0)
        self.assertEqual(summary["failed_case_ids"], [])
        by_id = {item["case_id"]: item for item in summary["per_case_results"]}
        self.assertEqual(by_id["simple_pass"]["actual_verdict"], "HIGH_CONFIDENCE")
        self.assertEqual(
            by_id["narrow_imports_simple_pass"]["actual_verdict"],
            "HIGH_CONFIDENCE",
        )
        self.assertEqual(
            by_id["positive_integer_count_nat_range"]["actual_verdict"],
            "HIGH_CONFIDENCE",
        )
        self.assertNotIn(
            "wrong_domain",
            by_id["positive_integer_count_nat_range"]["detected_categories"],
        )
        self.assertEqual(
            by_id["import_only_false_reject"]["actual_verdict"],
            "HUMAN_REVIEW",
        )
        self.assertIsNone(by_id["import_only_false_reject"]["primary_rejection_reason"])
        self.assertTrue(
            by_id["import_only_false_reject"]["validation_report"]["critic"]["downgraded"]
        )
        self.assertEqual(by_id["nat_eq_self_false_critic"]["actual_verdict"], "HUMAN_REVIEW")
        self.assertIsNone(by_id["nat_eq_self_false_critic"]["primary_rejection_reason"])
        self.assertTrue(
            by_id["nat_eq_self_false_critic"]["validation_report"]["critic"]["downgraded"]
        )
        self.assertIn("validation_report", by_id["simple_pass"])
        self.assertIn("semantic_diagnostics", by_id["simple_pass"]["validation_report"])
        self.assertIn("mathlib_context", by_id["simple_pass"]["validation_report"])
        self.assertIn("concept_diagnostics", by_id["simple_pass"]["validation_report"])
        self.assertIn(
            "Finset.range",
            _context_canonical_names(by_id["simple_pass"]["validation_report"]["mathlib_context"]),
        )
        self.assertEqual(
            by_id["semantic_mismatch"]["primary_rejection_reason"]["category"],
            "wrong_conclusion",
        )
        self.assertEqual(
            by_id["hidden_assumption"]["primary_rejection_reason"]["category"],
            "extra_assumption",
        )
        self.assertIn("ambiguous_original", by_id["ambiguous_original"]["detected_categories"])
        self.assertEqual(
            by_id["hard_gate_failure"]["primary_rejection_reason"]["source"],
            "hard_gate",
        )
        self.assertIn("lean_typecheck", by_id["hard_gate_failure"]["detected_categories"])
        self.assertIn(
            "ambiguous_original",
            by_id["critic_uncertain"]["validation_report"]["review_summary"]["warning_categories"],
        )

    def test_audit_harness_can_omit_validation_report(self) -> None:
        summary = run_semantic_validation_audit(
            [
                SemanticAuditCase(
                    case_id="simple_pass",
                    original_problem="The sum of the first n odd numbers is n squared.",
                    canonical_english=(
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    normalized_intent=ODD_SUM_INTENT,
                    lean_code=ODD_SUM_LEAN,
                    expected_verdict="HIGH_CONFIDENCE",
                )
            ],
            include_validation_report=False,
        )

        self.assertIsNone(summary["per_case_results"][0]["validation_report"])

    def test_audit_markdown_renders_all_pass_and_failed_case_details(self) -> None:
        all_pass = run_semantic_validation_audit(
            [
                SemanticAuditCase(
                    case_id="simple_pass",
                    original_problem="The sum of the first n odd numbers is n squared.",
                    canonical_english=(
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    normalized_intent=ODD_SUM_INTENT,
                    lean_code=ODD_SUM_LEAN,
                    expected_verdict="HIGH_CONFIDENCE",
                )
            ]
        )
        markdown = render_semantic_audit_markdown(all_pass)
        self.assertIn("Semantic Validation Audit", markdown)
        self.assertIn("Failed cases: `0`", markdown)
        self.assertIn("- None", markdown)
        self.assertIn("simple_pass", markdown)
        self.assertNotIn("Context:", markdown)
        self.assertNotIn("Concepts:", markdown)
        self.assertNotIn("Finset.range", markdown)

        failed = run_semantic_validation_audit(
            [
                SemanticAuditCase(
                    case_id="expected_gap",
                    original_problem="The sum of the first n odd numbers is n squared.",
                    canonical_english=(
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    normalized_intent=ODD_SUM_INTENT,
                    lean_code=ODD_SUM_LEAN,
                    expected_categories=("wrong_domain",),
                )
            ]
        )
        failed_markdown = render_semantic_audit_markdown(failed)
        self.assertIn("expected_gap", failed_markdown)
        self.assertIn("Expected categories", failed_markdown)
        self.assertIn("Detected categories", failed_markdown)
        self.assertNotIn("Context:", failed_markdown)
        self.assertNotIn("Concepts:", failed_markdown)

    def test_audit_markdown_context_summary_is_optional(self) -> None:
        summary = run_semantic_validation_audit(
            [
                SemanticAuditCase(
                    case_id="odd_sum_context",
                    original_problem="The sum of the first n odd numbers is n squared.",
                    canonical_english=(
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    normalized_intent=ODD_SUM_INTENT,
                    lean_code=ODD_SUM_LEAN,
                    expected_verdict="HIGH_CONFIDENCE",
                ),
                SemanticAuditCase(
                    case_id="group_context",
                    original_problem="In a group, every element times its inverse is the identity.",
                    canonical_english=(
                        "For every group G and every element a of G, a times its inverse is one."
                    ),
                    normalized_intent={
                        "domain": "group_theory",
                        "variables": [{"name": "G", "type": "Group", "role": "object"}],
                        "assumptions": ["G is a group"],
                        "claim": "Every element times its inverse is the identity.",
                        "formal_choices": ["Use [Group G]."],
                    },
                    lean_code=COMM_GROUP_LEAN,
                    expected_categories=("wrong_domain",),
                ),
                SemanticAuditCase(
                    case_id="unresolved_context",
                    original_problem="For every object x, foo x equals x.",
                    canonical_english="For every object x, foo x equals x.",
                    normalized_intent={
                        "domain": "abstract",
                        "variables": [{"name": "x", "type": "MysteryType", "role": "object"}],
                        "assumptions": [],
                        "claim": "foo x = x",
                        "formal_choices": [],
                    },
                    lean_code=UNKNOWN_LEAN,
                    expected_verdict="HIGH_CONFIDENCE",
                ),
            ]
        )

        compact = render_semantic_audit_markdown(summary)
        expanded = render_semantic_audit_markdown(summary, include_context_summary=True)
        concept_expanded = render_semantic_audit_markdown(
            summary,
            include_concept_summary=True,
        )

        self.assertNotIn("Context:", compact)
        self.assertNotIn("Concepts:", compact)
        self.assertIn("Context:", expanded)
        self.assertIn("Finset.range", expanded)
        self.assertIn("CommGroup", expanded)
        self.assertIn("unresolved=2", expanded)
        self.assertIn("MysteryType", expanded)
        self.assertIn("group_context", expanded)
        self.assertIn("Failed Cases", expanded)
        self.assertIn("Concepts:", concept_expanded)
        self.assertIn("finite_sum", concept_expanded)
        self.assertIn("group", concept_expanded)
        self.assertIn("commutative_group", concept_expanded)
        self.assertIn("summary=Concept diagnostics compared", concept_expanded)


def _context_canonical_names(report: dict[str, object]) -> set[str]:
    items = report.get("resolved_items")
    if not isinstance(items, list):
        return set()
    return {
        item["canonical_name"]
        for item in items
        if isinstance(item, dict) and isinstance(item.get("canonical_name"), str)
    }


if __name__ == "__main__":
    unittest.main()
