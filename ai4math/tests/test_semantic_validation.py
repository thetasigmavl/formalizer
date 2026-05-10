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


if __name__ == "__main__":
    unittest.main()
