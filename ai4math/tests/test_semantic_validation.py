from __future__ import annotations

import unittest

from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.validation import SemanticValidationInput, SemanticValidator
from app.validation.assumption_check import check_hidden_assumptions
from app.validation.hard_gates import evaluate_hard_gates
from app.validation.scoring import score_validation


ODD_SUM_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem number_theory_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""


def passing_lean_result(lean_code: str = ODD_SUM_LEAN) -> dict[str, object]:
    return {
        "status": LeanCheckStatus.PASS_WITH_SORRY.value,
        "classification": LeanCheckStatus.PASS_WITH_SORRY.value,
        "passed": True,
        "stdout": "",
        "stderr": "warning: declaration uses 'sorry'",
        "sanitized_code": lean_code,
    }


class SemanticValidationTests(unittest.TestCase):
    def test_valid_odd_sum_theorem_hard_gates_pass(self) -> None:
        result = evaluate_hard_gates(
            lean_code=ODD_SUM_LEAN,
            lean_check_result=passing_lean_result(),
        )

        self.assertTrue(result.passed)
        self.assertTrue(result.lean_typecheck_passed)
        self.assertTrue(result.statement_shape_passed)
        self.assertEqual(result.theorem_count, 1)

    def test_extra_hypothesis_fails_hidden_assumption_check(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_with_extra_h (n : Nat) (h : 0 < n) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

        result = check_hidden_assumptions(
            normalized_intent={"variables": [{"name": "n", "type": "Nat"}], "assumptions": []},
            lean_code=lean_code,
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.detected_drifts[0].category, "extra_assumption")

    def test_group_intent_with_commgroup_candidate_fails_strength_check(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem commgroup_candidate {G : Type*} [CommGroup G] (a : G) :
    a * a⁻¹ = 1 := by
  sorry
"""
        normalized = {
            "domain": "group_theory",
            "variables": [{"name": "G", "type": "Group", "role": "object"}],
            "assumptions": ["G is a group"],
            "claim": "Every element times its inverse is the identity.",
            "formal_choices": ["Use [Group G]."],
        }

        result = check_hidden_assumptions(
            normalized_intent=normalized,
            lean_code=lean_code,
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.detected_drifts[0].category, "stronger_statement")

    def test_group_intent_with_group_candidate_passes_strength_check(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem group_candidate {G : Type*} [Group G] (a : G) :
    a * a⁻¹ = 1 := by
  sorry
"""
        normalized = {
            "domain": "group_theory",
            "variables": [{"name": "G", "type": "Group", "role": "object"}],
            "assumptions": ["G is a group"],
            "claim": "Every element times its inverse is the identity.",
            "formal_choices": ["Use [Group G]."],
        }

        result = check_hidden_assumptions(
            normalized_intent=normalized,
            lean_code=lean_code,
        )

        self.assertTrue(result.passed)
        self.assertEqual(result.detected_drifts, [])

    def test_critic_fail_prevents_high_confidence(self) -> None:
        provider = MockLLMProvider(
            responses={
                "critic": {
                    "label": "FAIL",
                    "score": 1.0,
                    "issues": ["wrong conclusion"],
                    "reasoning": "The Lean conclusion differs from the normalized claim.",
                    "confidence": 0.95,
                }
            }
        )
        validator = SemanticValidator(LLMClient(provider))

        result = validator.validate(
            SemanticValidationInput(
                candidate_id="candidate-1",
                original_problem="The sum of the first n odd numbers is n squared.",
                canonical_english=(
                    "For every natural number n, the sum of the first n odd numbers is n squared."
                ),
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                    "formal_choices": ["Use Finset.range n"],
                },
                lean_code=ODD_SUM_LEAN,
                lean_check_result=passing_lean_result(),
            )
        )

        self.assertEqual(result.report["critic"]["verdict"], "FAIL")
        self.assertNotEqual(result.verdict, "HIGH_CONFIDENCE")
        self.assertIn("wrong_conclusion", _issue_categories(result.report))
        self.assertEqual(
            result.report["primary_rejection_reason"]["category"],
            "wrong_conclusion",
        )

    def test_valid_odd_sum_validation_report_is_backward_compatible(self) -> None:
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="simple-pass",
                original_problem="The sum of the first n odd numbers is n squared.",
                canonical_english=(
                    "For every natural number n, the sum of the first n odd numbers is n squared."
                ),
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                    "formal_choices": ["Use Finset.range n"],
                },
                lean_code=ODD_SUM_LEAN,
                lean_check_result=passing_lean_result(),
            )
        )

        self.assertEqual(result.verdict, "HIGH_CONFIDENCE")
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertEqual(result.report["issue_taxonomy"], [])
        self.assertIn(
            "human review is still required",
            result.report["review_summary"]["message"],
        )
        for field in (
            "hard_gates",
            "hidden_assumption_check",
            "roundtrip",
            "critic",
            "retrieval_consistency",
            "small_instance_tests",
            "detected_drifts",
            "issue_taxonomy",
            "primary_rejection_reason",
            "review_summary",
            "warnings",
            "lean_check_result",
            "scoring",
            "semantic_diagnostics",
            "mathlib_context",
            "concept_diagnostics",
        ):
            self.assertIn(field, result.report)
        self.assertIn("resolved_items", result.report["mathlib_context"])
        self.assertIn("unresolved_symbols", result.report["mathlib_context"])
        grounded = result.report["semantic_diagnostics"]["grounded_context_summary"]
        self.assertIn("used_context_symbols", grounded)
        self.assertIn("relevant_semantic_tags", grounded)
        self.assertIn("unresolved_symbols", grounded)
        self.assertIn("notes", grounded)
        self.assertIn("Finset.range", grounded["used_context_symbols"])
        self.assertIn("finite_index_range", grounded["relevant_semantic_tags"])
        concepts = result.report["concept_diagnostics"]
        self.assertIn("expected_concepts", concepts)
        self.assertIn("actual_concepts", concepts)
        self.assertIn("matched_concepts", concepts)
        self.assertIn("missing_concepts", concepts)
        self.assertIn("summary", concepts)
        self.assertIn("finite_sum", concepts["matched_concepts"])
        self.assertNotIn("finite_sum", concepts["missing_concepts"])
        self.assertEqual(result.verdict, result.report["scoring"]["verdict"])

    def test_mathlib_context_unresolved_symbols_do_not_change_verdict(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem unknown_statement (x : MysteryType) :
    Custom.Namespace.foo x = x := by
  sorry
"""
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="context-only-unresolved",
                original_problem="For every object x, foo x equals x.",
                canonical_english="For every object x, foo x equals x.",
                normalized_intent={
                    "domain": "abstract",
                    "variables": [{"name": "x", "type": "MysteryType", "role": "object"}],
                    "assumptions": [],
                    "claim": "foo x = x",
                    "formal_choices": [],
                },
                lean_code=lean_code,
                lean_check_result=passing_lean_result(lean_code),
            )
        )

        self.assertEqual(result.verdict, "HIGH_CONFIDENCE")
        self.assertIn("MysteryType", result.report["mathlib_context"]["unresolved_symbols"])
        self.assertIn(
            "Custom.Namespace.foo",
            result.report["mathlib_context"]["unresolved_symbols"],
        )
        self.assertIn(
            "MysteryType",
            result.report["semantic_diagnostics"]["grounded_context_summary"][
                "unresolved_symbols"
            ],
        )
        self.assertNotIn("MysteryType", str(result.report["issue_taxonomy"]))
        self.assertTrue(
            any(
                "Unresolved Mathlib context symbols" in note
                for note in result.report["concept_diagnostics"]["concept_graph_notes"]
            )
        )
        self.assertIsNone(result.report["primary_rejection_reason"])

    def test_hidden_assumption_report_classifies_extra_assumption(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_with_extra_h (n : Nat) (h : 0 < n) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="hidden-assumption",
                original_problem="The sum of the first n odd numbers is n squared.",
                canonical_english=(
                    "For every natural number n, the sum of the first n odd numbers is n squared."
                ),
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                    "formal_choices": ["Use Finset.range n"],
                },
                lean_code=lean_code,
                lean_check_result=passing_lean_result(lean_code),
            )
        )

        self.assertEqual(result.verdict, "REJECTED")
        self.assertIn("extra_assumption", _issue_categories(result.report))
        self.assertEqual(
            result.report["primary_rejection_reason"]["category"],
            "extra_assumption",
        )
        self.assertEqual(result.report["roundtrip"]["status"], "not_run")

    def test_stronger_typeclass_report_classifies_stronger_statement(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem commgroup_candidate {G : Type*} [CommGroup G] (a : G) :
    a * a⁻¹ = 1 := by
  sorry
"""
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="stronger-statement",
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
                lean_code=lean_code,
                lean_check_result=passing_lean_result(lean_code),
            )
        )

        self.assertEqual(result.verdict, "REJECTED")
        self.assertIn("stronger_statement", _issue_categories(result.report))
        self.assertEqual(
            result.report["primary_rejection_reason"]["category"],
            "stronger_statement",
        )
        concepts = result.report["concept_diagnostics"]
        self.assertTrue(
            any(
                item["expected"] == "group" and item["actual"] == "commutative_group"
                for item in concepts["stronger_concepts"]
            )
        )
        self.assertTrue(
            any(
                item["category"] == "overspecified_algebraic_structure"
                for item in concepts["model_mismatch_warnings"]
            )
        )

    def test_critic_missing_assumption_is_classified(self) -> None:
        provider = MockLLMProvider(
            responses={
                "critic": {
                    "label": "FAIL",
                    "score": 0.6,
                    "issues": ["missing assumption: n is positive"],
                    "reasoning": "The Lean statement omits a condition from the original problem.",
                    "confidence": 0.92,
                }
            }
        )
        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="missing-assumption",
                original_problem="For positive n, the sum of the first n odd numbers is n squared.",
                canonical_english=(
                    "For every positive natural number n, the sum of the first n odd numbers is n squared."
                ),
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": ["0 < n"],
                    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                    "formal_choices": ["Use Finset.range n"],
                },
                lean_code=ODD_SUM_LEAN,
                lean_check_result=passing_lean_result(),
            )
        )

        self.assertNotEqual(result.verdict, "HIGH_CONFIDENCE")
        self.assertIn("missing_assumption", _issue_categories(result.report))
        self.assertEqual(
            result.report["primary_rejection_reason"]["category"],
            "missing_assumption",
        )

    def test_critic_uncertain_ambiguous_original_is_warning(self) -> None:
        provider = MockLLMProvider(
            responses={
                "critic": {
                    "label": "UNCERTAIN",
                    "score": 0.7,
                    "issues": ["ambiguous original: first n odd numbers could be indexed differently"],
                    "reasoning": "The original wording leaves an indexing convention implicit.",
                    "confidence": 0.7,
                }
            }
        )
        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="ambiguous-original",
                original_problem="The first n odd numbers sum to n squared.",
                canonical_english="The first n odd numbers sum to n squared.",
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                    "formal_choices": ["Use Finset.range n"],
                },
                lean_code=ODD_SUM_LEAN,
                lean_check_result=passing_lean_result(),
            )
        )

        self.assertIn("ambiguous_original", _issue_categories(result.report))
        self.assertIn("ambiguous_original", result.report["review_summary"]["warning_categories"])
        self.assertTrue(any("ambiguous original" in warning for warning in result.report["warnings"]))

    def test_hard_gate_failure_is_rejected(self) -> None:
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="candidate-1",
                original_problem="A theorem.",
                canonical_english="A theorem.",
                normalized_intent={"assumptions": []},
                lean_code="example : True := by\n  sorry\n",
                lean_check_result={
                    "status": LeanCheckStatus.OTHER_ERROR.value,
                    "classification": LeanCheckStatus.OTHER_ERROR.value,
                    "passed": False,
                },
            )
        )

        self.assertFalse(result.hard_gates_passed)
        self.assertEqual(result.verdict, "REJECTED")
        self.assertEqual(result.normalized_score, 0.0)
        self.assertEqual(
            result.report["primary_rejection_reason"]["category"],
            "lean_typecheck",
        )

    def test_not_run_checks_do_not_reduce_scoring_denominator(self) -> None:
        result = score_validation(
            hard_gates_passed=True,
            hidden_assumption_passed=True,
            roundtrip_verdict="PASS",
            roundtrip_confidence=1.0,
            critic_verdict="PASS",
            critic_score=1.0,
            lean_code=ODD_SUM_LEAN,
        )

        self.assertEqual(result.breakdown.implemented_max_points, 65.0)
        self.assertEqual(result.breakdown.not_run, ["retrieval_consistency", "small_instance_tests"])
        self.assertEqual(result.normalized_score, 1.0)
        self.assertEqual(result.verdict, "HIGH_CONFIDENCE")


def _issue_categories(report: dict[str, object]) -> set[str]:
    issues = report.get("issue_taxonomy")
    if not isinstance(issues, list):
        return set()
    categories: set[str] = set()
    for issue in issues:
        if isinstance(issue, dict) and isinstance(issue.get("category"), str):
            categories.add(issue["category"])
    return categories


if __name__ == "__main__":
    unittest.main()
