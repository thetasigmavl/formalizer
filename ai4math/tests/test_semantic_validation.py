from __future__ import annotations

import unittest

from app.core.pipeline import CandidateResult, FormalizationInput, FormalizationPipeline
from app.core.status import TaskStatus
from app.db.repositories import InMemoryFormalizationRepository
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.probability_examples import (
    POLYA_RANDOM_WALK_CANONICAL,
    POLYA_RANDOM_WALK_LEAN,
    POLYA_RANDOM_WALK_PROBLEM,
    polya_normalizer_response,
)
from app.validation import SemanticValidationInput, SemanticValidator
from app.validation.assumption_check import check_hidden_assumptions
from app.validation.hard_gates import evaluate_hard_gates
from app.validation.scoring import normalize_validation_record, score_validation


ODD_SUM_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem number_theory_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

FERMAT_LIKE_NAT_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem number_theory_fermat_like_nat_no_solutions
    (n a b c : Nat) (hn : 2 < n) (ha : 0 < a) (hb : 0 < b) (hc : 0 < c) :
    a ^ n + b ^ n ≠ c ^ n := by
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

ODD_SUM_POSITIVE_N_LEAN = """\
import Mathlib.Data.Nat.Basic
import Mathlib.Data.Finset.Range
import Mathlib.Algebra.BigOperators.Ring.Finset

set_option autoImplicit false

theorem sum_first_n_positive_odd_numbers (n : Nat) (hn : 0 < n) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

NAT_EQ_SELF_LEAN = """\
import Std

set_option autoImplicit false

theorem nat_eq_self (n : Nat) : n = n := by
  sorry
"""

UNIVERSAL_EXISTENTIAL_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem universal_condition_has_witness {α : Type*} (P Q : α -> Prop) :
    (∀ x : α, P x) -> ∃ x : α, Q x := by
  sorry
"""

TRUE_PLACEHOLDER_LEAN = """\
import Std

set_option autoImplicit false

theorem true_placeholder : True := by
  sorry
"""

FALSE_PLACEHOLDER_LEAN = """\
import Std

set_option autoImplicit false

theorem false_placeholder : False := by
  sorry
"""

INT_EQ_SELF_LEAN = """\
import Std

set_option autoImplicit false

theorem int_eq_self (n : Int) : n = n := by
  sorry
"""

LINEAR_EQ_SELF_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem linear_eq_self (x : Real) : x = x := by
  sorry
"""

BAD_RANDOM_WALK_FAKE_PREDICATE_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem simple_symmetric_random_walk_recurrent_iff_dimension_one_or_two
    (d : Nat)
    (Ω : Type*)
    (X : Nat -> Ω -> (Fin d -> Int))
    (IsSimpleSymmetricRandomWalkOnIntLattice : Nat -> (Nat -> Ω -> (Fin d -> Int)) -> Prop)
    (IsRecurrent : (Nat -> Ω -> (Fin d -> Int)) -> Prop)
    (hX : IsSimpleSymmetricRandomWalkOnIntLattice d X) :
    IsRecurrent X ↔ d = 1 ∨ d = 2 := by
  sorry
"""

BAD_TOPOLOGY_FAKE_PREDICATE_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem topology_compact_image_fake
    (X Y : Type*) (f : X -> Y) (s : Set X)
    (IsCompactLike : Set X -> Prop)
    (ImageCompactLike : (X -> Y) -> Set X -> Prop)
    (hs : IsCompactLike s) :
    ImageCompactLike f s := by
  sorry
"""

TOPOLOGY_COMPACT_IMAGE_LEAN = """\
import Mathlib.Topology.Basic
import Mathlib.Topology.Continuous
import Mathlib.Topology.Compactness.Compact

universe u v

set_option autoImplicit false

theorem topology_compact_image_continuous {X : Type u} {Y : Type v}
    [TopologicalSpace X] [TopologicalSpace Y] (f : X -> Y) (s : Set X)
    (hf : Continuous f) (hs : IsCompact s) :
    IsCompact (f '' s) := by
  sorry
"""

TOPOLOGY_COMPACT_SPACE_RANGE_LEAN = """\
import Mathlib.Topology.Compactness.Compact
import Mathlib.Topology.Separation.Hausdorff

set_option autoImplicit false

universe u v

theorem continuous_image_of_compact_space_is_compact
    {X : Type u} {Y : Type v} [TopologicalSpace X] [TopologicalSpace Y]
    [CompactSpace X] [T2Space Y] (f : X -> Y) (hf : Continuous f) :
    IsCompact (Set.range f) := by
  sorry
"""

TOPOLOGY_IDEMPOTENT_INTERIOR_LEAN = """\
import Mathlib

set_option autoImplicit false

universe u

theorem topology_interior_idempotent {X : Type u} [TopologicalSpace X] (s : Set X) :
    interior (interior s) = interior s := by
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

    def test_positive_integer_hidden_assumption_allowance_is_variable_specific(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem wrong_positive_variable (n : Nat) (m : Nat) (hm : 0 < m) :
    n = n := by
  sorry
"""

        result = check_hidden_assumptions(
            normalized_intent={
                "variables": [
                    {"name": "n", "type": "positive integer", "role": "count"},
                    {"name": "m", "type": "integer", "role": "quantity"},
                ],
                "assumptions": [],
                "formal_choices": ["n is a positive integer count variable"],
            },
            lean_code=lean_code,
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.detected_drifts[0].category, "extra_assumption")
        self.assertEqual(result.detected_drifts[0].evidence, "(hm : 0 < m)")

    def test_explicit_if_then_assumption_allows_matching_hypothesis(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem graph_degree_condition_has_cycle
    {V : Type*} (G : SimpleGraph V)
    (hdeg : ∀ v : V, 2 ≤ G.degree v) :
    ∃ n : Nat, 3 ≤ n := by
  sorry
"""

        result = check_hidden_assumptions(
            normalized_intent={
                "domain": "graph_theory",
                "variables": [{"name": "G", "type": "SimpleGraph V", "role": "graph"}],
                "assumptions": ["every vertex of an undirected graph has degree at least 2"],
                "claim": "If every vertex has degree at least 2, then the graph contains a cycle.",
            },
            lean_code=lean_code,
        )

        self.assertTrue(result.passed)

    def test_assumption_matching_is_stable_under_binder_order_and_surface_forms(self) -> None:
        templates = (
            ("0 < n", "0 < m", "(hm : 0 < m) (hn : 0 < n)"),
            ("n > 0", "m > 0", "(hm : m > 0) (hn : n > 0)"),
            ("n is positive", "m is positive", "(hm : 0 < m) (hn : 0 < n)"),
        )
        for first, second, binders in templates:
            with self.subTest(first=first, second=second):
                lean_code = f"""\
import Mathlib

set_option autoImplicit false

theorem reordered_assumptions (m n : Nat) {binders} :
    n + m = n + m := by
  sorry
"""
                result = check_hidden_assumptions(
                    normalized_intent={
                        "variables": [
                            {"name": "n", "type": "Nat"},
                            {"name": "m", "type": "Nat"},
                        ],
                        "assumptions": [first, second],
                    },
                    lean_code=lean_code,
                )

                self.assertTrue(result.passed)
                self.assertEqual(result.detected_drifts, [])

    def test_unproven_equivalent_assumption_is_warning_not_failure(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem membership_property
    {α : Type*} (S : Set α) (P : α -> Prop)
    (h : ∀ x : α, x ∈ S -> P x) :
    ∀ x : α, x ∈ S -> P x := by
  sorry
"""
        result = check_hidden_assumptions(
            normalized_intent={
                "variables": [
                    {"name": "S", "type": "Set α"},
                    {"name": "P", "type": "α -> Prop"},
                ],
                "assumptions": ["Every member selected from S satisfies P."],
                "claim": "Every member selected from S satisfies P.",
            },
            lean_code=lean_code,
        )

        self.assertTrue(result.passed)
        self.assertEqual(len(result.detected_drifts), 1)
        self.assertEqual(result.detected_drifts[0].severity, "warning")
        self.assertEqual(
            result.detected_drifts[0].evidence["code"],
            "uncertain_assumption_equivalence",
        )

    def test_graph_degree_assumption_allows_two_distinct_neighbors_shape(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem graph_degree_condition_has_cycle
    {V : Type*} (G : SimpleGraph V)
    (hdeg : ∀ v : V, ∃ u w : V, G.Adj v u ∧ G.Adj v w ∧ u ≠ w) :
    ∃ v : V, ∃ p : G.Walk v v, p.IsCycle := by
  sorry
"""

        result = check_hidden_assumptions(
            normalized_intent={
                "domain": "graph_theory",
                "variables": [{"name": "G", "type": "SimpleGraph V", "role": "graph"}],
                "assumptions": [
                    "every vertex of an undirected graph has degree at least 2"
                ],
                "claim": "If every vertex has degree at least 2, then the graph contains a cycle.",
            },
            lean_code=lean_code,
        )

        self.assertTrue(result.passed)

    def test_graph_neighbor_assumption_still_rejects_without_degree_source(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem graph_neighbor_condition_has_cycle
    {V : Type*} (G : SimpleGraph V)
    (hdeg : ∀ v : V, ∃ u w : V, G.Adj v u ∧ G.Adj v w ∧ u ≠ w) :
    ∃ v : V, ∃ p : G.Walk v v, p.IsCycle := by
  sorry
"""

        result = check_hidden_assumptions(
            normalized_intent={
                "domain": "graph_theory",
                "variables": [{"name": "G", "type": "SimpleGraph V", "role": "graph"}],
                "assumptions": ["G is an undirected graph"],
                "claim": "The graph contains a cycle.",
            },
            lean_code=lean_code,
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.detected_drifts[0].category, "extra_assumption")

    def test_unproven_assumption_equivalence_is_review_warning(self) -> None:
        canonical = (
            "If every vertex in an undirected graph has degree at least 2, "
            "then the graph must contain a cycle."
        )
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem graph_degree_condition_has_cycle
    {V : Type*} (G : SimpleGraph V)
    (hdeg : ∀ v : V, ∃ u w : V, G.Adj v u ∧ G.Adj v w ∧ u ≠ w) :
    ∃ v : V, ∃ p : G.Walk v v, p.IsCycle := by
  sorry
"""
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": canonical,
                    "variables": ["V : Type*", "G : SimpleGraph V"],
                    "assumptions": [
                        "Every vertex in an undirected graph has degree at least 2."
                    ],
                    "claim": "The graph contains a cycle.",
                    "ambiguities": [],
                    "confidence": 0.9,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.9,
                    "issues": [],
                    "reasoning": "The graph degree hypothesis and cycle conclusion are preserved.",
                    "confidence": 0.9,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="graph-cycle-underspecified",
                original_problem=canonical,
                canonical_english=canonical,
                normalized_intent={
                    "domain": "graph_theory",
                    "variables": [{"name": "G", "type": "SimpleGraph V", "role": "graph"}],
                    "assumptions": [
                        "every vertex of an undirected graph has degree at least 2"
                    ],
                    "claim": canonical,
                    "formal_choices": [],
                    "ambiguities": [],
                },
                lean_code=lean_code,
                lean_check_result=passing_lean_result(lean_code),
                candidate_confidence=0.86,
            )
        )

        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertTrue(result.hard_gates_passed)
        self.assertTrue(result.hidden_assumption_passed)
        categories = _issue_categories(result.report)
        self.assertIn("extra_assumption", categories)
        evidence_text = str(result.report["hidden_assumption_check"]["detected_drifts"])
        self.assertIn("uncertain_assumption_equivalence", evidence_text)
        self.assertTrue(
            result.report["policy_calibration"]["conservative_review_required"]
        )

    def test_source_absent_graph_fintype_is_extra_assumption(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem graph_degree_condition_has_cycle
    {V : Type*} [Fintype V] (G : SimpleGraph V)
    (hdeg : ∀ v : V, ∃ u w : V, G.Adj v u ∧ G.Adj v w ∧ u ≠ w) :
    ∃ v : V, ∃ p : G.Walk v v, p.IsCycle := by
  sorry
"""

        result = check_hidden_assumptions(
            normalized_intent={
                "domain": "graph_theory",
                "variables": [{"name": "G", "type": "SimpleGraph V", "role": "graph"}],
                "assumptions": [
                    "every vertex of an undirected graph has degree at least 2"
                ],
                "claim": "If every vertex has degree at least 2, then the graph contains a cycle.",
            },
            lean_code=lean_code,
        )

        self.assertFalse(result.passed)
        finiteness_drifts = [
            drift
            for drift in result.detected_drifts
            if "finiteness typeclass" in drift.message
        ]
        self.assertEqual(len(finiteness_drifts), 1)
        self.assertEqual(finiteness_drifts[0].category, "extra_assumption")
        self.assertEqual(finiteness_drifts[0].severity, "fail")

    def test_finite_graph_cycle_fintype_is_allowed(self) -> None:
        canonical = (
            "If every vertex in a finite undirected graph has degree at least "
            "2, then the graph must contain a cycle."
        )
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem finite_graph_degree_condition_has_cycle
    {V : Type*} [Fintype V] (G : SimpleGraph V)
    (hdeg : ∀ v : V, ∃ u w : V, G.Adj v u ∧ G.Adj v w ∧ u ≠ w) :
    ∃ v : V, ∃ p : G.Walk v v, p.IsCycle := by
  sorry
"""
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": canonical,
                    "variables": ["V : Type*", "G : SimpleGraph V"],
                    "assumptions": [
                        "The graph is finite.",
                        "Every vertex in the graph has degree at least 2.",
                    ],
                    "claim": "The graph contains a cycle.",
                    "ambiguities": [],
                    "confidence": 0.9,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.9,
                    "issues": [],
                    "reasoning": "The finite graph assumption, degree hypothesis, and cycle conclusion are preserved.",
                    "confidence": 0.9,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="finite-graph-cycle",
                original_problem=canonical,
                canonical_english=canonical,
                normalized_intent={
                    "domain": "graph_theory",
                    "variables": [{"name": "G", "type": "SimpleGraph V", "role": "graph"}],
                    "assumptions": [
                        "the graph is finite",
                        "every vertex of an undirected graph has degree at least 2",
                    ],
                    "claim": canonical,
                    "formal_choices": [],
                    "ambiguities": [],
                    "semantic_ir_warnings": [
                        "deterministic_normalizer",
                        "llm_normalizer_not_blocking",
                    ],
                },
                lean_code=lean_code,
                lean_check_result=passing_lean_result(lean_code),
                candidate_confidence=0.86,
            )
        )

        self.assertNotEqual(result.verdict, "REJECTED")
        self.assertTrue(result.hard_gates_passed)
        self.assertTrue(result.hidden_assumption_passed)
        self.assertNotIn("ambiguous_original", _issue_categories(result.report))

    def test_universal_condition_with_existential_conclusion_can_reach_review(self) -> None:
        canonical = (
            "If every object satisfies P, then the structure contains at least "
            "one witness satisfying Q."
        )
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": canonical,
                    "variables": ["α : Type*", "P Q : α -> Prop"],
                    "assumptions": ["Every object satisfies P."],
                    "claim": "There is a witness satisfying Q.",
                    "ambiguities": [],
                    "confidence": 0.88,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.9,
                    "issues": [],
                    "reasoning": "The universal hypothesis and existential conclusion are preserved.",
                    "confidence": 0.9,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="universal-existential",
                original_problem=canonical,
                canonical_english=canonical,
                normalized_intent={
                    "domain": "unknown",
                    "variables": [],
                    "assumptions": [],
                    "claim": canonical,
                    "formal_choices": [],
                    "ambiguities": [],
                },
                lean_code=UNIVERSAL_EXISTENTIAL_LEAN,
                lean_check_result=passing_lean_result(UNIVERSAL_EXISTENTIAL_LEAN),
            )
        )

        self.assertNotEqual(result.verdict, "REJECTED")
        self.assertGreaterEqual(result.normalized_score, 0.75)
        self.assertNotIn("wrong_quantifier", _issue_categories(result.report))

    def test_reliable_structured_quantifier_contradiction_is_rejected(self) -> None:
        canonical = "There exists a natural number that equals itself."
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": "For every natural number n, n equals itself.",
                    "variables": ["n : Nat"],
                    "assumptions": [],
                    "claim": "n = n",
                    "ambiguities": [],
                    "confidence": 0.9,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.9,
                    "issues": [],
                    "reasoning": "Soft critic output must not override diagnostics.",
                    "confidence": 0.9,
                },
            }
        )
        normalized_intent = {
            "domain": "number_theory",
            "variables": [{"name": "source_n", "type": "Nat", "role": "object"}],
            "assumptions": [],
            "claim": canonical,
            "formal_choices": [],
            "ambiguities": [],
            "semantic_ir": {
                "quantifiers": [
                    {
                        "kind": "exists",
                        "variables": ["source_n"],
                        "scope": "Nat",
                        "order": 1,
                    }
                ]
            },
        }

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="structured-quantifier-contradiction",
                original_problem=canonical,
                canonical_english=canonical,
                normalized_intent=normalized_intent,
                lean_code=NAT_EQ_SELF_LEAN,
                lean_check_result=passing_lean_result(NAT_EQ_SELF_LEAN),
            )
        )

        self.assertEqual(result.verdict, "REJECTED")
        issue = next(
            item
            for item in result.report["issue_taxonomy"]
            if item["category"] == "wrong_quantifier"
        )
        self.assertEqual(issue["severity"], "fail")
        self.assertTrue(result.report["policy_calibration"]["blocking_semantic_drift"])

    def test_surface_only_quantifier_mismatch_requires_human_review(self) -> None:
        canonical = "There exists a natural number that equals itself."
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": "For every natural number n, n equals itself.",
                    "variables": ["n : Nat"],
                    "assumptions": [],
                    "claim": "n = n",
                    "ambiguities": [],
                    "confidence": 0.9,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.9,
                    "issues": [],
                    "reasoning": "The critic is soft evidence only.",
                    "confidence": 0.9,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="surface-quantifier-warning",
                original_problem=canonical,
                canonical_english=canonical,
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "object"}],
                    "assumptions": [],
                    "claim": canonical,
                    "formal_choices": ["Use existential quantifier for n"],
                    "ambiguities": [],
                },
                lean_code=NAT_EQ_SELF_LEAN,
                lean_check_result=passing_lean_result(NAT_EQ_SELF_LEAN),
            )
        )

        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        issue = next(
            item
            for item in result.report["issue_taxonomy"]
            if item["category"] == "wrong_quantifier"
        )
        self.assertEqual(issue["severity"], "warning")
        self.assertFalse(result.report["policy_calibration"]["blocking_semantic_drift"])

    def test_unmatched_hypothesis_still_fails_when_other_assumptions_exist(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_with_extra_bound (n : Nat) (h : n < 10) :
    n = n := by
  sorry
"""

        result = check_hidden_assumptions(
            normalized_intent={
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": ["n is a natural number"],
            },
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

    def test_critic_fail_without_deterministic_drift_requires_review(self) -> None:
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
        self.assertEqual(result.report["critic"]["effective_verdict"], "UNCERTAIN")
        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertIn("wrong_conclusion", _issue_categories(result.report))
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertNotIn(
            "wrong_conclusion",
            result.report["review_summary"]["fail_categories"],
        )
        self.assertIn(
            "wrong_conclusion",
            result.report["review_summary"]["warning_categories"],
        )

    def test_simple_nat_eq_self_critic_false_fail_is_downgraded(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": "For every natural number n, n is equal to itself.",
                    "variables": ["n : Nat"],
                    "assumptions": [],
                    "claim": "n = n",
                    "ambiguities": [],
                    "confidence": 0.7,
                },
                "critic": {
                    "label": "FAIL",
                    "score": 0.1,
                    "issues": [],
                    "reasoning": "The critic disagreed but did not identify semantic drift.",
                    "confidence": 0.85,
                },
            }
        )
        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="nat-eq-self",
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
                lean_check_result=passing_lean_result(NAT_EQ_SELF_LEAN),
            )
        )

        self.assertEqual(result.report["roundtrip"]["verdict"], "UNCERTAIN")
        self.assertEqual(result.report["critic"]["verdict"], "FAIL")
        self.assertTrue(result.report["critic"]["downgraded"])
        self.assertEqual(result.report["critic"]["effective_verdict"], "UNCERTAIN")
        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertGreaterEqual(result.normalized_score, 0.75)
        self.assertEqual(result.report["detected_drifts"], [])
        self.assertNotIn("wrong_domain", _issue_categories(result.report))
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertIn("critic_failure", result.report["review_summary"]["warning_categories"])
        self.assertTrue(result.report["review_summary"]["critic_downgraded"])
        self.assertIn(
            "critic disagreed",
            result.report["review_summary"]["message"],
        )

    def test_wrong_domain_critic_fail_is_not_downgraded(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": "For every integer n, n is equal to itself.",
                    "variables": ["n : Int"],
                    "assumptions": [],
                    "claim": "n = n",
                    "ambiguities": [],
                    "confidence": 0.9,
                },
                "critic": {
                    "label": "FAIL",
                    "score": 0.2,
                    "issues": ["wrong domain: Nat intent is represented over Int"],
                    "reasoning": "The Lean statement uses Int instead of Nat.",
                    "confidence": 0.95,
                },
            }
        )
        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="wrong-domain",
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
                lean_code=INT_EQ_SELF_LEAN,
                lean_check_result=passing_lean_result(INT_EQ_SELF_LEAN),
            )
        )

        self.assertEqual(result.verdict, "REJECTED")
        self.assertFalse(result.report["critic"]["downgraded"])
        self.assertIn("wrong_domain", _issue_categories(result.report))
        self.assertEqual(
            result.report["primary_rejection_reason"]["category"],
            "wrong_domain",
        )

    def test_contradictory_real_wrong_domain_is_still_rejected(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": "For every integer n, n is equal to itself.",
                    "variables": ["n : Int"],
                    "assumptions": [],
                    "claim": "n = n",
                    "ambiguities": [],
                    "confidence": 0.9,
                },
                "critic": {
                    "label": "FAIL",
                    "score": 0.2,
                    "issues": ["wrong domain: Nat intent is represented over Int"],
                    "reasoning": (
                        "The theorem correctly represents the equality shape, but it uses Int "
                        "instead of Nat."
                    ),
                    "confidence": 0.95,
                },
            }
        )
        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="real-wrong-domain",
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
                lean_code=INT_EQ_SELF_LEAN,
                lean_check_result=passing_lean_result(INT_EQ_SELF_LEAN),
            )
        )

        self.assertEqual(result.verdict, "REJECTED")
        self.assertFalse(result.report["critic"]["downgraded"])
        self.assertEqual(result.report["primary_rejection_reason"]["category"], "wrong_domain")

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

    def test_normalization_accepts_production_field_aliases_and_raw_low_score(self) -> None:
        normalized = normalize_validation_record(
            {
                "candidate_id": "finite-sum-production-aliases",
                "score": 0.54,
                "normalized_score": 0.54,
                "verdict": "REJECTED",
                "report": {
                    "lean_check_result": {
                        "status": LeanCheckStatus.PASS_WITH_SORRY.value,
                        "classification": LeanCheckStatus.PASS_WITH_SORRY.value,
                    },
                    "hard_gates": {"passed": True, "lean_typecheck_passed": True},
                    "hidden_assumption_check": {"passed": True},
                    "roundtrip": {
                        "status": "UNCERTAIN",
                        "confidence": 0.61,
                        "differences": ["Equivalent wording requires review."],
                    },
                    "critic": {
                        "label": "PASS",
                        "score": 0.94,
                        "confidence": 0.93,
                        "issues": [],
                    },
                    "policy_calibration": {
                        "hard_reject": False,
                        "blocking_semantic_drift": False,
                    },
                    "issue_taxonomy": [
                        {
                            "category": "style_issue",
                            "severity": "warning",
                            "message": "Import style warning.",
                        }
                    ],
                    "scoring": {
                        "score": 0.54,
                        "normalized_score": 0.54,
                        "verdict": "REJECTED",
                    },
                },
                "confidence": 0.97,
            }
        )

        self.assertEqual(normalized["validation_verdict"], "HUMAN_REVIEW")
        self.assertGreaterEqual(normalized["validation_score"], 0.75)
        self.assertTrue(normalized["reviewable"])
        self.assertTrue(normalized["passed_lean"])
        self.assertEqual(normalized["raw_normalized_score"], 0.54)
        self.assertEqual(normalized["report"]["scoring"]["verdict"], "HUMAN_REVIEW")
        self.assertGreaterEqual(normalized["report"]["scoring"]["normalized_score"], 0.75)

    def test_fermat_like_nat_pass_with_sorry_is_high_confidence_not_rejected(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "For natural numbers n, a, b, and c, if n is greater than 2 "
                        "and a, b, and c are positive, then a^n + b^n is not equal "
                        "to c^n."
                    ),
                    "variables": ["n", "a", "b", "c"],
                    "assumptions": ["2 < n", "0 < a", "0 < b", "0 < c"],
                    "claim": "a^n + b^n != c^n",
                    "ambiguities": [],
                    "confidence": 0.98,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.98,
                    "issues": [],
                    "reasoning": (
                        "The Lean theorem preserves natural-number variables, "
                        "positivity assumptions, exponent n > 2, and the inequality conclusion."
                    ),
                    "confidence": 0.97,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="fermat-like-nat-pass",
                original_problem=(
                    "For natural numbers n, a, b, and c, if n is greater than 2 "
                    "and a, b, c are positive, then a^n + b^n is not equal to c^n."
                ),
                canonical_english=(
                    "For natural numbers n, a, b, and c, if n > 2 and a, b, c "
                    "are positive, then a^n + b^n != c^n."
                ),
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [
                        {"name": "n", "type": "Nat", "role": "exponent"},
                        {"name": "a", "type": "Nat", "role": "base"},
                        {"name": "b", "type": "Nat", "role": "base"},
                        {"name": "c", "type": "Nat", "role": "base"},
                    ],
                    "assumptions": ["2 < n", "0 < a", "0 < b", "0 < c"],
                    "claim": "a^n + b^n != c^n",
                    "formal_choices": ["Use Nat variables and inequality over Nat powers."],
                    "ambiguities": [],
                },
                lean_code=FERMAT_LIKE_NAT_LEAN,
                lean_check_result=passing_lean_result(FERMAT_LIKE_NAT_LEAN),
            )
        )

        self.assertEqual(result.report["roundtrip"]["verdict"], "PASS")
        self.assertEqual(result.report["critic"]["effective_verdict"], "PASS")
        self.assertEqual(result.verdict, "HIGH_CONFIDENCE")
        self.assertGreaterEqual(result.normalized_score, 0.88)
        self.assertIsNone(result.report["primary_rejection_reason"])

    def test_odd_sum_narrow_imports_not_rejected(self) -> None:
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="odd-sum-narrow-imports",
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
                    "ambiguities": [
                        "The phrase first n odd numbers relies on the standard positive odd indexing."
                    ],
                },
                lean_code=ODD_SUM_NARROW_IMPORTS_LEAN,
                lean_check_result=passing_lean_result(ODD_SUM_NARROW_IMPORTS_LEAN),
            )
        )

        self.assertIn(result.verdict, {"HUMAN_REVIEW", "HIGH_CONFIDENCE"})
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertIn("ambiguous_original", _issue_categories(result.report))
        self.assertIn("ambiguous_original", result.report["review_summary"]["warning_categories"])

    def test_import_only_critic_fail_is_downgraded_to_warning(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    "variables": ["n : Nat"],
                    "assumptions": [],
                    "claim": "The first n odd numbers sum to n squared.",
                    "ambiguities": [],
                    "confidence": 0.95,
                },
                "critic": {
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
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="import-only-difference",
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
                    "ambiguities": [],
                },
                lean_code=ODD_SUM_NARROW_IMPORTS_LEAN,
                lean_check_result=passing_lean_result(ODD_SUM_NARROW_IMPORTS_LEAN),
            )
        )

        self.assertNotEqual(result.verdict, "REJECTED")
        self.assertTrue(result.report["critic"]["downgraded"])
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertNotIn("wrong_domain", result.report["review_summary"]["fail_categories"])
        self.assertIn("import_strategy", _issue_categories(result.report))
        self.assertNotIn("import_strategy", result.report["review_summary"]["fail_categories"])
        self.assertIn(
            "import_strategy",
            result.report["review_summary"]["warning_categories"],
        )

    def test_positive_odd_integers_does_not_require_positive_n(self) -> None:
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="positive-odd-integers",
                original_problem=(
                    "The sum of the first n positive odd integers is n squared."
                ),
                canonical_english=(
                    "For every natural number n, the sum of the first n positive odd "
                    "integers is n squared."
                ),
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "The sum of the first n positive odd integers is n squared.",
                    "formal_choices": [
                        "Use Finset.range n",
                        "Positive modifies odd integers, not the count n",
                    ],
                },
                lean_code=ODD_SUM_LEAN,
                lean_check_result=passing_lean_result(),
            )
        )

        self.assertEqual(result.verdict, "HIGH_CONFIDENCE")
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertNotIn("missing_assumption", _issue_categories(result.report))
        self.assertNotIn("extra_assumption", _issue_categories(result.report))
        self.assertTrue(
            any(
                "positive modifier is attached to odd integers" in note.lower()
                for note in result.report["semantic_diagnostics"]["notes"]
            )
        )

    def test_positive_odd_integers_extra_positive_n_assumption_rejects(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_with_extra_positive_n (n : Nat) (hn : 0 < n) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="positive-odd-extra-assumption",
                original_problem=(
                    "The sum of the first n positive odd integers is n squared."
                ),
                canonical_english=(
                    "For every natural number n, the sum of the first n positive odd "
                    "integers is n squared."
                ),
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "The sum of the first n positive odd integers is n squared.",
                    "formal_choices": [
                        "Use Finset.range n",
                        "Positive modifies odd integers, not the count n",
                    ],
                },
                lean_code=lean_code,
                lean_check_result=passing_lean_result(lean_code),
            )
        )

        self.assertEqual(result.verdict, "REJECTED")
        self.assertEqual(
            result.report["primary_rejection_reason"]["category"],
            "extra_assumption",
        )
        self.assertIn("extra_assumption", _issue_categories(result.report))

    def test_contradictory_critic_issue_is_downgraded(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    "variables": ["n : Nat"],
                    "assumptions": [],
                    "claim": "The first n odd numbers sum to n squared.",
                    "ambiguities": [],
                    "confidence": 0.95,
                },
                "critic": {
                    "label": "FAIL",
                    "score": 0.2,
                    "issues": ["wrong domain: import strategy differs from full Mathlib"],
                    "reasoning": (
                        "The theorem correctly represents the canonical English and "
                        "does not change theorem meaning."
                    ),
                    "confidence": 0.92,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="contradictory-critic",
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
                    "ambiguities": [],
                },
                lean_code=ODD_SUM_NARROW_IMPORTS_LEAN,
                lean_check_result=passing_lean_result(ODD_SUM_NARROW_IMPORTS_LEAN),
            )
        )

        self.assertNotEqual(result.verdict, "REJECTED")
        self.assertTrue(result.report["critic"]["downgraded"])
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertNotIn("wrong_domain", result.report["review_summary"]["fail_categories"])

    def test_contradictory_wrong_domain_with_matching_statement_is_downgraded(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "For every natural number n, the sum of the first n odd numbers is n squared."
                    ),
                    "variables": ["n : Nat"],
                    "assumptions": [],
                    "claim": "The first n odd numbers sum to n squared.",
                    "ambiguities": [],
                    "confidence": 0.95,
                },
                "critic": {
                    "label": "FAIL",
                    "score": 0.2,
                    "issues": ["wrong domain: the theorem uses the wrong domain"],
                    "reasoning": (
                        "The theorem correctly represents the original statement and "
                        "does not change theorem meaning."
                    ),
                    "confidence": 0.9,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="contradictory-wrong-domain",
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
                    "ambiguities": [],
                },
                lean_code=ODD_SUM_NARROW_IMPORTS_LEAN,
                lean_check_result=passing_lean_result(ODD_SUM_NARROW_IMPORTS_LEAN),
            )
        )

        self.assertNotEqual(result.verdict, "REJECTED")
        self.assertTrue(result.report["critic"]["downgraded"])
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertIn("wrong_domain", _issue_categories(result.report))
        self.assertIn("wrong_domain", result.report["review_summary"]["warning_categories"])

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
        self.assertEqual(result.report["roundtrip"]["reason"], "hidden_assumption_failed")
        self.assertEqual(result.report["critic"]["reason"], "hidden_assumption_failed")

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

    def test_lean_pass_critic_pass_no_drift_roundtrip_uncertain_is_human_review(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": "For every natural number n, n is equal to itself.",
                    "variables": ["n : Nat"],
                    "assumptions": [],
                    "claim": "n = n",
                    "ambiguities": ["Notation is terse but preserves the equality statement."],
                    "confidence": 0.56,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.95,
                    "issues": [],
                    "reasoning": "No semantic drift; the Lean theorem preserves the statement.",
                    "confidence": 0.9,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="roundtrip-uncertain-soft-review",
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
                lean_check_result=passing_lean_result(NAT_EQ_SELF_LEAN),
            )
        )

        self.assertEqual(result.report["roundtrip"]["verdict"], "UNCERTAIN")
        self.assertEqual(result.report["critic"]["effective_verdict"], "PASS")
        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertTrue(result.report["policy_calibration"]["soft_warning_review_floor"])
        self.assertIsNone(result.report["primary_rejection_reason"])

    def test_topology_compact_image_ambiguity_is_review_not_rejected(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "A continuous image of a compact set in a topological space is compact."
                    ),
                    "variables": ["X", "Y", "f", "s"],
                    "assumptions": ["f is continuous", "s is compact"],
                    "claim": "The image of s under f is compact.",
                    "ambiguities": ["Mathlib may represent image compactness through Set.image."],
                    "confidence": 0.78,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.92,
                    "issues": [],
                    "reasoning": "The Lean statement preserves compactness, continuity, and image shape.",
                    "confidence": 0.9,
                },
            }
        )
        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="topology-compact-image-ambiguity",
                original_problem=(
                    "The continuous image of a compact set is compact."
                ),
                canonical_english=(
                    "For topological spaces X and Y, a continuous function f : X -> Y "
                    "maps every compact set s to a compact image f '' s."
                ),
                normalized_intent={
                    "domain": "topology",
                    "variables": [
                        {"name": "X", "type": "Type", "role": "topological_space"},
                        {"name": "Y", "type": "Type", "role": "topological_space"},
                        {"name": "f", "type": "X -> Y", "role": "continuous_map"},
                        {"name": "s", "type": "Set X", "role": "compact_set"},
                    ],
                    "assumptions": ["Continuous f", "IsCompact s"],
                    "claim": "IsCompact (f '' s)",
                    "formal_choices": ["Use TopologicalSpace, Continuous, IsCompact, and Set.image."],
                    "ambiguities": ["Equivalent Mathlib APIs may express compact image differently."],
                    "semantic_ir": {
                        "domain_tags": ["topology"],
                        "mathlib_hints": {
                            "imports": [
                                "Mathlib.Topology.Basic",
                                "Mathlib.Topology.Continuous",
                                "Mathlib.Topology.Compactness.Compact",
                            ],
                            "api_names": ["Continuous", "IsCompact", "Set.image"],
                        },
                    },
                },
                lean_code=TOPOLOGY_COMPACT_IMAGE_LEAN,
                lean_check_result=passing_lean_result(TOPOLOGY_COMPACT_IMAGE_LEAN),
            )
        )

        self.assertIn(result.verdict, {"HUMAN_REVIEW", "HIGH_CONFIDENCE"})
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertIn("ambiguous_original", _issue_categories(result.report))

    def test_roundtrip_surface_difference_requires_review(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "For every continuous function f from a compact topological "
                        "space X to a Hausdorff topological space Y, the image or "
                        "range Set.range f is compact."
                    ),
                    "variables": ["X", "Y", "f"],
                    "assumptions": ["X is compact", "Y is Hausdorff", "f is continuous"],
                    "claim": "The image/range of f is compact.",
                    "ambiguities": ["Set.range f is the Mathlib form of the image f(X)."],
                    "confidence": 0.995,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.995,
                    "issues": [],
                    "reasoning": (
                        "The Lean theorem faithfully preserves CompactSpace X, "
                        "T2Space Y, continuity, and compactness of Set.range f."
                    ),
                    "confidence": 0.98,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="topology-compact-space-range-pass",
                original_problem=(
                    "Every continuous function from a compact topological space "
                    "to a Hausdorff topological space has compact image."
                ),
                canonical_english=(
                    "Every continuous function from a compact topological space "
                    "to a Hausdorff topological space has compact image."
                ),
                normalized_intent={
                    "domain": "topology",
                    "variables": [
                        {"name": "X", "type": "Type", "role": "compact_topological_space"},
                        {"name": "Y", "type": "Type", "role": "hausdorff_topological_space"},
                        {"name": "f", "type": "X -> Y", "role": "continuous_function"},
                    ],
                    "assumptions": ["CompactSpace X", "T2Space Y", "Continuous f"],
                    "claim": "IsCompact (Set.range f)",
                    "formal_choices": [
                        "Use [CompactSpace X] for compact topological space.",
                        "Use [T2Space Y] for Hausdorff topological space.",
                        "Use Set.range f for the image f(X).",
                    ],
                    "ambiguities": [],
                },
                lean_code=TOPOLOGY_COMPACT_SPACE_RANGE_LEAN,
                lean_check_result=passing_lean_result(TOPOLOGY_COMPACT_SPACE_RANGE_LEAN),
            )
        )

        self.assertEqual(result.report["roundtrip"]["verdict"], "UNCERTAIN")
        self.assertFalse(result.roundtrip_passed)
        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertGreaterEqual(result.normalized_score, 0.75)
        self.assertEqual(result.report["critic"]["effective_verdict"], "PASS")
        self.assertIsNone(result.report["primary_rejection_reason"])

    def test_topology_compact_space_range_roundtrip_uncertain_is_human_review(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": "The range of f is compact.",
                    "variables": ["f"],
                    "assumptions": [],
                    "claim": "The range of f is compact.",
                    "ambiguities": [
                        "The backtranslation is terse and needs reviewer confirmation."
                    ],
                    "confidence": 0.55,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.35,
                    "issues": [],
                    "reasoning": (
                        "Despite terse backtranslation, the Lean statement preserves "
                        "the compact image theorem without semantic drift."
                    ),
                    "confidence": 0.9,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="topology-compact-space-range-uncertain",
                original_problem=(
                    "Every continuous function from a compact topological space "
                    "to a Hausdorff topological space has compact image."
                ),
                canonical_english=(
                    "Every continuous function from a compact topological space "
                    "to a Hausdorff topological space has compact image."
                ),
                normalized_intent={
                    "domain": "topology",
                    "variables": [
                        {"name": "X", "type": "Type", "role": "compact_topological_space"},
                        {"name": "Y", "type": "Type", "role": "hausdorff_topological_space"},
                        {"name": "f", "type": "X -> Y", "role": "continuous_function"},
                    ],
                    "assumptions": ["CompactSpace X", "T2Space Y", "Continuous f"],
                    "claim": "IsCompact (Set.range f)",
                    "formal_choices": [
                        "Use [CompactSpace X] for compact topological space.",
                        "Use [T2Space Y] for Hausdorff topological space.",
                        "Use Set.range f for the image f(X).",
                    ],
                    "ambiguities": [],
                },
                lean_code=TOPOLOGY_COMPACT_SPACE_RANGE_LEAN,
                lean_check_result=passing_lean_result(TOPOLOGY_COMPACT_SPACE_RANGE_LEAN),
            )
        )

        self.assertEqual(result.report["roundtrip"]["verdict"], "UNCERTAIN")
        self.assertEqual(result.report["critic"]["effective_verdict"], "PASS")
        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertGreaterEqual(result.normalized_score, 0.75)
        self.assertLess(result.report["scoring"]["raw_normalized_score"], 0.55)
        self.assertTrue(result.report["policy_calibration"]["soft_warning_review_floor"])
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertIn(
            "Round-trip backtranslation was uncertain; candidate requires human review.",
            result.report["warnings"],
        )

    def test_critic_fail_ambiguous_original_is_warning_not_blocking(self) -> None:
        provider = MockLLMProvider(
            responses={
                "critic": {
                    "label": "FAIL",
                    "score": 0.2,
                    "issues": ["ambiguous original: first n positive odd integers indexing"],
                    "reasoning": "The original wording leaves an indexing convention implicit.",
                    "confidence": 0.7,
                }
            }
        )
        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="ambiguous-original-fail",
                original_problem="The first n odd numbers sum to n squared.",
                canonical_english="The first n odd numbers sum to n squared.",
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                    "formal_choices": ["Use Finset.range n"],
                },
                lean_code=ODD_SUM_NARROW_IMPORTS_LEAN,
                lean_check_result=passing_lean_result(ODD_SUM_NARROW_IMPORTS_LEAN),
            )
        )

        self.assertNotEqual(result.verdict, "REJECTED")
        self.assertTrue(result.report["critic"]["downgraded"])
        self.assertIn("ambiguous_original", result.report["review_summary"]["warning_categories"])
        self.assertIsNone(result.report["primary_rejection_reason"])

    def test_positive_integer_count_nat_range_sum_not_wrong_domain(self) -> None:
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="positive-integer-count-nat-range",
                original_problem="The sum of the first n odd numbers is n squared.",
                canonical_english=(
                    "For every positive integer n, the sum of the first n odd numbers is n squared."
                ),
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "positive integer", "role": "count"}],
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
                lean_check_result=passing_lean_result(ODD_SUM_POSITIVE_N_LEAN),
            )
        )

        self.assertNotEqual(result.verdict, "REJECTED")
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertNotIn("wrong_domain", result.report["review_summary"]["fail_categories"])
        self.assertNotIn("wrong_domain", _issue_categories(result.report))
        self.assertTrue(result.hidden_assumption_passed)
        self.assertTrue(result.report["hidden_assumption_check"]["hidden_assumption_passed"])

    def test_positive_integer_count_nat_with_mathlib_import_not_rejected(self) -> None:
        lean_code = ODD_SUM_POSITIVE_N_LEAN.replace(
            "import Mathlib.Data.Nat.Basic\n"
            "import Mathlib.Data.Finset.Range\n"
            "import Mathlib.Algebra.BigOperators.Ring.Finset",
            "import Mathlib",
        )
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="positive-integer-count-mathlib-import",
                original_problem="The sum of the first n odd numbers is n squared.",
                canonical_english=(
                    "For every positive integer n, the sum of the first n odd numbers is n squared."
                ),
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Int", "role": "count"}],
                    "assumptions": ["0 < n"],
                    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                    "formal_choices": ["Use Finset.range n", "Use indexed finite sum"],
                    "ambiguities": [],
                },
                lean_code=lean_code,
                lean_check_result=passing_lean_result(lean_code),
            )
        )

        self.assertNotEqual(result.verdict, "REJECTED")
        self.assertIsNone(result.report["primary_rejection_reason"])
        self.assertNotIn("wrong_domain", _issue_categories(result.report))

    def test_true_int_statement_formalized_as_nat_still_rejects(self) -> None:
        provider = MockLLMProvider(
            responses={
                "critic": {
                    "label": "PASS",
                    "score": 1.0,
                    "issues": [],
                    "reasoning": "The critic accepts the equality shape.",
                    "confidence": 0.95,
                }
            }
        )
        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="true-int-to-nat",
                original_problem="For every integer n, n is equal to itself.",
                canonical_english="For every integer n, n is equal to itself.",
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Int", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "n = n",
                    "formal_choices": ["Use Int for n"],
                    "ambiguities": [],
                },
                lean_code=NAT_EQ_SELF_LEAN,
                lean_check_result=passing_lean_result(NAT_EQ_SELF_LEAN),
            )
        )

        self.assertEqual(result.verdict, "REJECTED")
        self.assertEqual(result.report["primary_rejection_reason"]["category"], "wrong_domain")

    def test_fake_random_walk_predicate_formalization_is_rejected(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "A simple symmetric random walk on Z^d is recurrent "
                        "if and only if d is 1 or 2."
                    ),
                    "variables": ["d", "X"],
                    "assumptions": ["X is a simple symmetric random walk on Z^d"],
                    "claim": "X is recurrent iff d = 1 or d = 2",
                    "ambiguities": [],
                    "confidence": 0.86,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.95,
                    "issues": [],
                    "reasoning": "The surface statement mentions random walk recurrence.",
                    "confidence": 0.9,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="bad-random-walk-fake-predicate",
                original_problem=(
                    "A simple symmetric random walk on the integer lattice Z^d "
                    "is recurrent if and only if d is 1 or 2."
                ),
                canonical_english=(
                    "A simple symmetric random walk on the integer lattice Z^d "
                    "is recurrent if and only if d is 1 or 2."
                ),
                normalized_intent={
                    "domain": "probability",
                    "variables": [
                        {"name": "d", "type": "Nat", "role": "lattice_dimension"},
                        {
                            "name": "X",
                            "type": "Nat -> Ω -> (Fin d -> Int)",
                            "role": "random_walk",
                        },
                    ],
                    "assumptions": [
                        "There is a probability space.",
                        "X has the simple symmetric random-walk transition law on Z^d.",
                    ],
                    "claim": "X is recurrent iff d = 1 or d = 2",
                    "formal_choices": [
                        "Use probability/measure context.",
                        "Preserve random-walk law and recurrence notion.",
                    ],
                    "ambiguities": [
                        "Mathlib representation of recurrence may require human mapping."
                    ],
                    "semantic_ir": {
                        "domain_tags": ["probability", "random_walk", "lattice_theory"],
                        "theorem_family": "polya_random_walk_recurrence",
                        "conclusion": {
                            "kind": "dimension_split_recurrence_transience",
                            "statement": "recurrent iff d = 1 or d = 2",
                        },
                    },
                },
                lean_code=BAD_RANDOM_WALK_FAKE_PREDICATE_LEAN,
                lean_check_result=passing_lean_result(BAD_RANDOM_WALK_FAKE_PREDICATE_LEAN),
            )
        )

        self.assertEqual(result.verdict, "REJECTED")
        categories = _issue_categories(result.report)
        self.assertIn("fake_uninterpreted_predicate", categories)
        self.assertIn("erased_core_mathematical_content", categories)
        self.assertIn("schematic_hard_domain_formalization", categories)
        diagnostic_categories = {
            issue["category"]
            for issue in result.report["semantic_diagnostics"]["diagnostic_issues"]
        }
        self.assertIn("fake_uninterpreted_predicate", diagnostic_categories)
        self.assertEqual(
            result.report["primary_rejection_reason"]["category"],
            "fake_uninterpreted_predicate",
        )

    def test_faithful_random_walk_semantic_prelude_is_reviewable(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "For a simple symmetric random walk on the integer lattice "
                        "Z^d, recurrence means almost surely infinitely many "
                        "returns to the origin, and this holds if and only if "
                        "d = 1 or d = 2."
                    ),
                    "variables": ["d", "W"],
                    "assumptions": [
                        "W is a simple symmetric random walk on Z^d",
                        "W starts at the origin almost surely",
                    ],
                    "claim": "W is recurrent iff d = 1 or d = 2",
                    "ambiguities": [
                        "missing_api: random-walk transition law is represented by a semantic prelude"
                    ],
                    "confidence": 0.82,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.74,
                    "issues": [
                        "missing_api: local Mathlib lacks a canonical random-walk API; human review required"
                    ],
                    "reasoning": (
                        "The Lean statement preserves probability measure, process "
                        "on Z^d, recurrence as infinitely many returns, and the "
                        "d = 1 or d = 2 classification."
                    ),
                    "confidence": 0.8,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="faithful-random-walk-semantic-prelude",
                original_problem=POLYA_RANDOM_WALK_PROBLEM,
                canonical_english=POLYA_RANDOM_WALK_CANONICAL,
                normalized_intent=polya_normalizer_response(),
                lean_code=POLYA_RANDOM_WALK_LEAN,
                lean_check_result=passing_lean_result(POLYA_RANDOM_WALK_LEAN),
                candidate_possible_issues=[
                    "missing_api: local Mathlib has no standard simple symmetric random walk on Z^d API.",
                    "modeling_choice: recurrence is represented as almost surely infinitely many returns to origin.",
                ],
            )
        )

        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertGreaterEqual(result.score, 0.75)
        categories = _issue_categories(result.report)
        self.assertNotIn("fake_uninterpreted_predicate", categories)
        self.assertNotIn("erased_core_mathematical_content", categories)
        self.assertTrue(result.hard_gates_passed)

    def test_real_rat_statements_formalized_as_nat_still_reject(self) -> None:
        for domain_type, canonical in (
            ("Real", "For every real number n, n is equal to itself."),
            ("Rat", "For every rational number n, n is equal to itself."),
        ):
            with self.subTest(domain_type=domain_type):
                provider = MockLLMProvider(
                    responses={
                        "critic": {
                            "label": "PASS",
                            "score": 1.0,
                            "issues": [],
                            "reasoning": "The critic accepts the equality shape.",
                            "confidence": 0.95,
                        }
                    }
                )
                result = SemanticValidator(LLMClient(provider)).validate(
                    SemanticValidationInput(
                        candidate_id=f"{domain_type.lower()}-to-nat",
                        original_problem=canonical,
                        canonical_english=canonical,
                        normalized_intent={
                            "domain": "number_theory",
                            "variables": [
                                {"name": "n", "type": domain_type, "role": "quantity"}
                            ],
                            "assumptions": [],
                            "claim": "n = n",
                            "formal_choices": [f"Use {domain_type} for n"],
                            "ambiguities": [],
                        },
                        lean_code=NAT_EQ_SELF_LEAN,
                        lean_check_result=passing_lean_result(NAT_EQ_SELF_LEAN),
                    )
                )

                self.assertEqual(result.verdict, "REJECTED")
                self.assertEqual(
                    result.report["primary_rejection_reason"]["category"],
                    "wrong_domain",
                )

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

    def test_validation_provider_bad_response_is_provider_validation_error(self) -> None:
        provider = MockLLMProvider(responses={"backtranslator": "not json"})
        pipeline = FormalizationPipeline(
            store=InMemoryFormalizationRepository(),
            llm_client=LLMClient(provider, bad_response_retries=0),
            lean_checker=lambda lean_code: passing_lean_result(lean_code),
        )
        task = pipeline.create_task(
            FormalizationInput(
                problem="The sum of the first n odd numbers is n squared.",
                domain_hint="number_theory",
                max_candidates=1,
            ),
            status=TaskStatus.LEAN_CHECKED,
        )
        task.canonical_english = (
            "For every natural number n, the sum of the first n odd numbers is n squared."
        )
        task.normalized_intent = {
            "domain": "number_theory",
            "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
            "assumptions": [],
            "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
            "formal_choices": ["Use Finset.range n"],
        }
        candidate = CandidateResult(
            candidate_id="candidate-provider-error",
            theorem_name="sum_first_n_positive_odd_numbers",
            lean_code=ODD_SUM_NARROW_IMPORTS_LEAN,
            imports=[
                "Mathlib.Algebra.BigOperators.Ring.Finset",
                "Mathlib.Data.Finset.Range",
                "Mathlib.Data.Nat.Basic",
            ],
            formalization_notes=[],
            possible_issues=[],
            confidence=0.8,
            lean_check_result=passing_lean_result(ODD_SUM_NARROW_IMPORTS_LEAN),
        )
        task.candidates = [candidate]
        pipeline.store.save_lean_candidate(task.task_id, candidate.to_dict())

        pipeline.validate_candidates(task, persist=False)

        self.assertEqual(candidate.validation_verdict, "REJECTED")
        self.assertEqual(candidate.validation_report["error_type"], "provider_validation_error")
        self.assertEqual(
            candidate.validation_report["provider_error"]["provider_error_type"],
            "provider_bad_response",
        )
        self.assertNotIn("semantic_mismatch", str(candidate.validation_report))
        self.assertEqual(task.errors[-1]["error_type"], "provider_validation_error")

    def test_same_task_validation_reuses_duplicate_candidate_cache(self) -> None:
        provider = MockLLMProvider()
        pipeline = FormalizationPipeline(
            store=InMemoryFormalizationRepository(),
            llm_client=LLMClient(provider),
            lean_checker=lambda lean_code: passing_lean_result(lean_code),
        )
        task = pipeline.create_task(
            FormalizationInput(
                problem="The sum of the first n odd numbers is n squared.",
                domain_hint="number_theory",
                max_candidates=2,
            ),
            status=TaskStatus.LEAN_CHECKED,
        )
        task.canonical_english = (
            "For every natural number n, the sum of the first n odd numbers is n squared."
        )
        task.normalized_intent = {
            "domain": "number_theory",
            "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
            "assumptions": [],
            "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
            "formal_choices": ["Use Finset.range n"],
        }
        first = CandidateResult(
            candidate_id="candidate-cache-1",
            theorem_name="sum_first_n_positive_odd_numbers_a",
            lean_code=ODD_SUM_NARROW_IMPORTS_LEAN,
            imports=[
                "Mathlib.Algebra.BigOperators.Ring.Finset",
                "Mathlib.Data.Finset.Range",
                "Mathlib.Data.Nat.Basic",
            ],
            formalization_notes=[],
            possible_issues=[],
            confidence=0.8,
            lean_check_result=passing_lean_result(ODD_SUM_NARROW_IMPORTS_LEAN),
        )
        second = CandidateResult(
            candidate_id="candidate-cache-2",
            theorem_name="sum_first_n_positive_odd_numbers_b",
            lean_code=ODD_SUM_NARROW_IMPORTS_LEAN,
            imports=list(first.imports),
            formalization_notes=[],
            possible_issues=[],
            confidence=0.8,
            lean_check_result=passing_lean_result(ODD_SUM_NARROW_IMPORTS_LEAN),
        )
        task.candidates = [first, second]
        for candidate in task.candidates:
            pipeline.store.save_lean_candidate(task.task_id, candidate.to_dict())

        metadata = pipeline.validate_candidates(
            task,
            persist=False,
            run_cache={"llm": {}, "validation": {}, "lean": {}},
        )

        self.assertEqual(metadata["attempt_count"], 1)
        self.assertEqual(metadata["cache_hit_count"], 1)
        self.assertEqual(
            [call.prompt_name for call in provider.calls],
            ["backtranslator", "critic"],
        )
        self.assertFalse(first.validation_runs[-1].get("cache_hit", False))
        self.assertTrue(second.validation_runs[-1]["cache_hit"])
        self.assertTrue(second.validation_report["roundtrip"]["llm_call"]["cache_hit"])
        self.assertNotIn("raw_response", str(second.validation_report))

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

    def test_hard_gate_failed_high_soft_score_is_rejected_with_zero_score(self) -> None:
        result = score_validation(
            hard_gates_passed=False,
            hidden_assumption_passed=True,
            roundtrip_verdict="PASS",
            roundtrip_confidence=1.0,
            critic_verdict="PASS",
            critic_score=1.0,
            lean_code=ODD_SUM_LEAN,
            soft_warning_review_floor=True,
        )

        self.assertEqual(result.verdict, "REJECTED")
        self.assertEqual(result.normalized_score, 0.0)
        self.assertEqual(result.score, 0.0)
        self.assertEqual(result.breakdown.normalized_score, 0.0)

    def test_scoring_policy_clean_pass_is_not_rejected(self) -> None:
        result = score_validation(
            hard_gates_passed=True,
            hidden_assumption_passed=True,
            roundtrip_verdict="PASS",
            roundtrip_confidence=0.95,
            critic_verdict="PASS",
            critic_score=0.95,
            lean_code=NAT_EQ_SELF_LEAN,
            candidate_confidence=0.96,
        )

        self.assertEqual(result.verdict, "HIGH_CONFIDENCE")
        self.assertGreaterEqual(result.normalized_score, 0.88)

    def test_deterministic_normalizer_warning_caps_high_confidence(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "For every natural number n, the sum of the first n "
                        "odd numbers is n squared."
                    ),
                    "variables": ["n : Nat"],
                    "assumptions": [],
                    "claim": "The sum of the first n odd numbers is n squared.",
                    "ambiguities": [],
                    "confidence": 1.0,
                },
                "critic": {
                    "label": "PASS",
                    "score": 1.0,
                    "issues": [],
                    "reasoning": "The statement matches.",
                    "confidence": 1.0,
                },
            }
        )
        validator = SemanticValidator(LLMClient(provider))

        result = validator.validate(
            SemanticValidationInput(
                candidate_id="fallback-warning",
                original_problem="The sum of the first n odd numbers is n squared.",
                canonical_english=(
                    "For every natural number n, the sum of the first n odd "
                    "numbers is n squared."
                ),
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [],
                    "assumptions": [],
                    "claim": (
                        "For every natural number n, the sum of the first n "
                        "odd numbers is n squared."
                    ),
                    "semantic_ir_warnings": [
                        "deterministic_normalizer: live normalize used deterministic local structure",
                        "llm_normalizer_not_blocking: base LLM normalizer was skipped",
                    ],
                    "normalization": {
                        "mode": "deterministic",
                        "llm_used": False,
                        "provider_call_skipped": True,
                    },
                },
                lean_code=ODD_SUM_LEAN,
                lean_check_result=passing_lean_result(ODD_SUM_LEAN),
                candidate_confidence=1.0,
            )
        )

        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertLess(result.normalized_score, 0.88)
        self.assertTrue(
            result.report["policy_calibration"]["conservative_review_required"]
        )
        self.assertIn(
            "conservative_review_cap",
            str(result.report["scoring"].get("score_adjustments") or []),
        )

    def test_trusted_retrieval_continuation_caps_high_confidence(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "For every natural number n, the sum of the first n "
                        "odd numbers is n squared."
                    ),
                    "variables": ["n : Nat"],
                    "assumptions": [],
                    "claim": "The sum of the first n odd numbers is n squared.",
                    "ambiguities": [],
                    "confidence": 1.0,
                },
                "critic": {
                    "label": "PASS",
                    "score": 1.0,
                    "issues": [],
                    "reasoning": "The statement matches.",
                    "confidence": 1.0,
                },
            }
        )
        validator = SemanticValidator(LLMClient(provider))

        result = validator.validate(
            SemanticValidationInput(
                candidate_id="trusted-retrieval-continuation",
                original_problem="The sum of the first n odd numbers is n squared.",
                canonical_english=(
                    "For every natural number n, the sum of the first n odd "
                    "numbers is n squared."
                ),
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": (
                        "For every natural number n, the sum of the first n "
                        "odd numbers is n squared."
                    ),
                },
                lean_code=ODD_SUM_LEAN,
                lean_check_result=passing_lean_result(ODD_SUM_LEAN),
                candidate_confidence=1.0,
                candidate_possible_issues=[
                    "formalizer_provider_failure",
                    "trusted_retrieval_continuation_requires_human_review",
                ],
            )
        )

        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertLess(result.normalized_score, 0.88)
        self.assertTrue(
            result.report["policy_calibration"]["conservative_review_required"]
        )
        self.assertIn(
            "conservative_review_cap",
            str(result.report["scoring"].get("score_adjustments") or []),
        )

    def test_deterministic_normalizer_clean_nat_eq_self_is_review_not_rejected(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": "For every natural number n, n is equal to itself.",
                    "variables": ["n : Nat"],
                    "assumptions": [],
                    "claim": "n = n",
                    "ambiguities": [],
                    "confidence": 1.0,
                },
                "critic": {
                    "label": "PASS",
                    "score": 1.0,
                    "issues": [],
                    "reasoning": "The Lean statement exactly matches n = n for Nat.",
                    "confidence": 1.0,
                },
            }
        )
        validator = SemanticValidator(LLMClient(provider))

        result = validator.validate(
            SemanticValidationInput(
                candidate_id="deterministic-nat-eq-self",
                original_problem="自然数n等于它本身",
                canonical_english="For every natural number n, n is equal to itself.",
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "For every natural number n, n is equal to itself.",
                    "formal_choices": ["Deterministic local normalization used for live formalize."],
                    "ambiguities": [],
                    "semantic_ir_warnings": [
                        "deterministic_normalizer: live normalize used deterministic local structure"
                    ],
                    "normalization": {
                        "mode": "deterministic",
                        "llm_used": False,
                        "provider_call_skipped": True,
                    },
                },
                lean_code=NAT_EQ_SELF_LEAN,
                lean_check_result=passing_lean_result(NAT_EQ_SELF_LEAN),
                candidate_confidence=1.0,
            )
        )

        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertGreaterEqual(result.normalized_score, 0.75)
        self.assertNotEqual(result.normalized_score, 0.54)
        self.assertTrue(
            result.report["policy_calibration"]["conservative_review_required"]
        )

    def test_scoring_policy_uncertain_roundtrip_with_clean_critic_is_human_review(self) -> None:
        result = score_validation(
            hard_gates_passed=True,
            hidden_assumption_passed=True,
            roundtrip_verdict="UNCERTAIN",
            roundtrip_confidence=0.3,
            critic_verdict="PASS",
            critic_score=0.7,
            lean_code=NAT_EQ_SELF_LEAN,
            candidate_confidence=0.9,
        )

        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertGreaterEqual(result.normalized_score, 0.75)

    def test_scoring_policy_critic_fail_requires_review(self) -> None:
        result = score_validation(
            hard_gates_passed=True,
            hidden_assumption_passed=True,
            roundtrip_verdict="PASS",
            roundtrip_confidence=1.0,
            critic_verdict="FAIL",
            critic_score=1.0,
            lean_code=NAT_EQ_SELF_LEAN,
        )

        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertGreaterEqual(result.normalized_score, 0.75)

    def test_scoring_policy_blocking_drift_is_rejected_and_capped(self) -> None:
        result = score_validation(
            hard_gates_passed=True,
            hidden_assumption_passed=True,
            roundtrip_verdict="PASS",
            roundtrip_confidence=1.0,
            critic_verdict="PASS",
            critic_score=1.0,
            lean_code=NAT_EQ_SELF_LEAN,
            blocking_semantic_drift=True,
        )

        self.assertEqual(result.verdict, "REJECTED")
        self.assertLess(result.normalized_score, 0.55)

    def test_scoring_policy_lean_failure_is_rejected_even_with_high_raw_signals(self) -> None:
        result = score_validation(
            hard_gates_passed=False,
            hidden_assumption_passed=True,
            roundtrip_verdict="PASS",
            roundtrip_confidence=1.0,
            critic_verdict="PASS",
            critic_score=1.0,
            lean_code=ODD_SUM_LEAN,
            candidate_confidence=1.0,
        )

        self.assertEqual(result.verdict, "REJECTED")
        self.assertEqual(result.normalized_score, 0.0)

    def test_clean_reviewable_candidate_is_not_rejected_by_stale_low_score(self) -> None:
        validation = {
            "candidate_id": "stale-score-reviewable",
            "lean_typecheck_passed": True,
            "hard_gates_passed": True,
            "hidden_assumption_passed": True,
            "roundtrip_passed": True,
            "critic_passed": True,
            "score": 0.54,
            "normalized_score": 0.54,
            "verdict": "REJECTED",
            "confidence": 0.99,
            "report": {
                "lean_check_result": {
                    "passed": True,
                    "classification": "PASS_WITH_SORRY",
                },
                "hard_gates": {
                    "passed": True,
                    "lean_typecheck_passed": True,
                },
                "hidden_assumption_check": {"passed": True},
                "roundtrip": {
                    "verdict": "PASS",
                    "confidence": 0.99,
                },
                "critic": {
                    "effective_verdict": "PASS",
                    "effective_score": 0.99,
                },
                "policy_calibration": {
                    "hard_reject": False,
                    "blocking_semantic_drift": False,
                    "soft_warning_review_floor": False,
                },
                "issue_taxonomy": [],
                "scoring": {
                    "score": 0.54,
                    "normalized_score": 0.54,
                    "verdict": "REJECTED",
                },
            },
        }

        normalized = normalize_validation_record(validation)
        self.assertNotEqual(normalized["verdict"], "REJECTED")
        self.assertEqual(normalized["verdict"], "HIGH_CONFIDENCE")
        self.assertGreaterEqual(normalized["normalized_score"], 0.88)

    def test_normalize_validation_record_is_idempotent(self) -> None:
        record = {
            "candidate_id": "idempotent",
            "lean_typecheck_passed": True,
            "hard_gates_passed": True,
            "hidden_assumption_passed": True,
            "roundtrip_passed": True,
            "critic_passed": True,
            "score": 0.54,
            "normalized_score": 0.54,
            "verdict": "REJECTED",
            "confidence": 0.99,
            "report": {
                "lean_check_result": {"passed": True, "classification": "PASS_WITH_SORRY"},
                "hard_gates": {"passed": True, "lean_typecheck_passed": True},
                "hidden_assumption_check": {"passed": True},
                "roundtrip": {"verdict": "PASS", "confidence": 0.99},
                "critic": {"effective_verdict": "PASS", "effective_score": 0.99},
                "issue_taxonomy": [
                    {"category": "ambiguous_original", "severity": "warning", "message": "ambiguous"},
                    {"category": "import_strategy", "severity": "info", "message": "imports"},
                    {"category": "style_issue", "severity": "info", "message": "style"},
                ],
                "primary_rejection_reason": None,
                "policy_calibration": {
                    "hard_reject": False,
                    "blocking_semantic_drift": False,
                    "soft_warning_review_floor": False,
                },
                "scoring": {
                    "score": 0.54,
                    "normalized_score": 0.54,
                    "verdict": "REJECTED",
                },
            },
        }

        first = normalize_validation_record(record)
        second = normalize_validation_record(first)
        self.assertEqual(first, second)
        self.assertEqual(first["verdict"], "HUMAN_REVIEW")
        self.assertGreaterEqual(first["normalized_score"], 0.75)
        self.assertFalse(first["blocking_rejection_reasons"])

    def test_warning_only_metadata_does_not_block_reviewable_pass(self) -> None:
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="warning-only-reviewable",
                original_problem="The sum of the first n odd numbers is n squared.",
                canonical_english="For every natural number n, the sum of the first n odd numbers is n squared.",
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                    "formal_choices": ["Use Finset.range n"],
                    "ambiguities": ["Missing API only affects import choice."],
                    "possible_issues": ["missing_api: local Mathlib has no canonical API"],
                },
                lean_code=ODD_SUM_LEAN,
                lean_check_result=passing_lean_result(ODD_SUM_LEAN),
            )
        )

        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertGreaterEqual(result.normalized_score, 0.75)
        self.assertNotIn("missing_api", str(result.report["primary_rejection_reason"]))

    def test_validation_matrix_across_domains(self) -> None:
        cases = [
            (
                "number_theory",
                ODD_SUM_LEAN,
                {
                    "original_problem": "The sum of the first n odd numbers is n squared.",
                    "canonical_english": "For every natural number n, the sum of the first n odd numbers is n squared.",
                    "normalized_intent": {
                        "domain": "number_theory",
                        "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                        "assumptions": [],
                        "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                        "formal_choices": ["Use Finset.range n"],
                        "ambiguities": [],
                    },
                    "lean_check_result": passing_lean_result(ODD_SUM_LEAN),
                    "candidate_possible_issues": [],
                    "expected_verdict": "HIGH_CONFIDENCE",
                    "min_score": 0.88,
                    "responses": {
                        "backtranslator": {
                            "natural_language": "For every natural number n, the sum of the first n odd numbers is n squared.",
                            "variables": ["n : Nat"],
                            "assumptions": [],
                            "claim": "The first n odd numbers sum to n squared.",
                            "ambiguities": [],
                            "confidence": 0.98,
                        },
                        "critic": {
                            "label": "PASS",
                            "score": 0.98,
                            "issues": [],
                            "reasoning": "The Lean theorem preserves the odd-sum identity exactly.",
                            "confidence": 0.98,
                        },
                    },
                },
            ),
            (
                "topology",
                TOPOLOGY_IDEMPOTENT_INTERIOR_LEAN,
                {
                    "original_problem": "The interior operator is idempotent.",
                    "canonical_english": "The interior operator is idempotent.",
                    "normalized_intent": {
                        "domain": "topology",
                        "variables": [
                            {"name": "X", "type": "Type", "role": "topological_space"},
                            {"name": "s", "type": "Set X", "role": "subset"},
                        ],
                        "assumptions": ["TopologicalSpace X"],
                        "claim": "interior (interior s) = interior s",
                        "formal_choices": ["Use the interior operator."],
                        "ambiguities": ["Equivalent topology APIs may vary."],
                    },
                    "lean_check_result": passing_lean_result(TOPOLOGY_IDEMPOTENT_INTERIOR_LEAN),
                    "candidate_possible_issues": [],
                    "expected_verdict": "HUMAN_REVIEW",
                    "min_score": 0.75,
                    "responses": {
                        "backtranslator": {
                            "natural_language": "The interior operator is idempotent.",
                            "variables": ["X : Type", "s : Set X"],
                            "assumptions": ["X has a topology"],
                            "claim": "Taking interior twice is the same as taking it once.",
                            "ambiguities": [],
                            "confidence": 0.5,
                        },
                        "critic": {
                            "label": "PASS",
                            "score": 0.82,
                            "issues": [],
                            "reasoning": "The theorem states idempotence of the interior operator without changing the semantic intent.",
                            "confidence": 0.82,
                        },
                    },
                },
            ),
            (
                "graph_theory",
                BAD_RANDOM_WALK_FAKE_PREDICATE_LEAN,
                {
                    "original_problem": "Every graph contains a cycle.",
                    "canonical_english": "Every graph contains a cycle.",
                    "normalized_intent": {
                        "domain": "graph_theory",
                        "variables": [{"name": "G", "type": "SimpleGraph V", "role": "graph"}],
                        "assumptions": [],
                        "claim": "There exists a cycle",
                        "formal_choices": [],
                        "ambiguities": [],
                    },
                    "lean_check_result": passing_lean_result(BAD_RANDOM_WALK_FAKE_PREDICATE_LEAN),
                    "candidate_possible_issues": [],
                    "expected_verdict": "REJECTED",
                    "min_score": 0.0,
                    "responses": {
                        "backtranslator": {
                            "natural_language": "Every graph contains a cycle.",
                            "variables": ["G"],
                            "assumptions": ["G is a graph"],
                            "claim": "There exists a cycle.",
                            "ambiguities": [],
                            "confidence": 0.95,
                        },
                        "critic": {
                            "label": "PASS",
                            "score": 0.92,
                            "issues": [],
                            "reasoning": "The critic sees no semantic drift in the Lean statement itself.",
                            "confidence": 0.92,
                        },
                    },
                },
            ),
            (
                "analysis",
                LINEAR_EQ_SELF_LEAN,
                {
                    "original_problem": "Every real number is equal to itself.",
                    "canonical_english": "Every real number is equal to itself.",
                    "normalized_intent": {
                        "domain": "real_analysis",
                        "variables": [{"name": "x", "type": "Real", "role": "quantity"}],
                        "assumptions": [],
                        "claim": "x = x",
                        "formal_choices": [],
                        "ambiguities": [],
                    },
                    "lean_check_result": passing_lean_result(LINEAR_EQ_SELF_LEAN),
                    "candidate_possible_issues": [],
                    "expected_verdict": "HIGH_CONFIDENCE",
                    "min_score": 0.88,
                    "responses": {
                        "backtranslator": {
                            "natural_language": "Every real number is equal to itself.",
                            "variables": ["x : Real"],
                            "assumptions": [],
                            "claim": "x is equal to x.",
                            "ambiguities": [],
                            "confidence": 0.98,
                        },
                        "critic": {
                            "label": "PASS",
                            "score": 0.98,
                            "issues": [],
                            "reasoning": "The Lean theorem matches the real-number reflexivity statement.",
                            "confidence": 0.98,
                        },
                    },
                },
            ),
            (
                "probability",
                POLYA_RANDOM_WALK_LEAN,
                {
                    "original_problem": POLYA_RANDOM_WALK_PROBLEM,
                    "canonical_english": POLYA_RANDOM_WALK_CANONICAL,
                    "normalized_intent": polya_normalizer_response(),
                    "lean_check_result": passing_lean_result(POLYA_RANDOM_WALK_LEAN),
                    "candidate_possible_issues": [
                        "missing_api: local Mathlib lacks a canonical random-walk API",
                        "modeling_choice: recurrence is represented as almost surely infinitely many returns to origin",
                    ],
                    "expected_verdict": "HUMAN_REVIEW",
                    "min_score": 0.75,
                    "responses": {
                        "backtranslator": {
                            "natural_language": (
                                "For a simple symmetric random walk on the integer lattice Z^d, recurrence means almost surely infinitely many returns to the origin, and this holds exactly when d = 1 or d = 2."
                            ),
                            "variables": ["d", "X"],
                            "assumptions": [
                                "X is a simple symmetric random walk on Z^d",
                                "X starts at the origin almost surely",
                            ],
                            "claim": "X is recurrent iff d = 1 or d = 2.",
                            "ambiguities": [
                                "missing_api: random-walk transition law is represented by a semantic prelude"
                            ],
                            "confidence": 0.8,
                        },
                        "critic": {
                            "label": "PASS",
                            "score": 0.82,
                            "issues": [
                                "missing_api: local Mathlib lacks a canonical random-walk API; human review required"
                            ],
                            "reasoning": "The theorem preserves probability-space structure and the recurrence classification.",
                            "confidence": 0.82,
                        },
                    },
                },
            ),
            (
                "negative_control",
                BAD_RANDOM_WALK_FAKE_PREDICATE_LEAN,
                {
                    "original_problem": "A simple symmetric random walk on Z^d is recurrent in dimensions one and two.",
                    "canonical_english": "A simple symmetric random walk on Z^d is recurrent in dimensions one and two.",
                    "normalized_intent": polya_normalizer_response(),
                    "lean_check_result": passing_lean_result(BAD_RANDOM_WALK_FAKE_PREDICATE_LEAN),
                    "candidate_possible_issues": [],
                    "expected_verdict": "REJECTED",
                    "min_score": 0.0,
                    "responses": {
                        "backtranslator": {
                            "natural_language": "A simple symmetric random walk on Z^d is recurrent in dimensions one and two.",
                            "variables": ["d", "X"],
                            "assumptions": ["X is a random walk on Z^d"],
                            "claim": "X is recurrent when d = 1 or d = 2.",
                            "ambiguities": [],
                            "confidence": 0.95,
                        },
                        "critic": {
                            "label": "PASS",
                            "score": 0.9,
                            "issues": [],
                            "reasoning": "The Lean statement is internally consistent, but the semantic diagnostics should catch the fake predicate.",
                            "confidence": 0.9,
                        },
                    },
                },
            ),
        ]

        for domain, lean_code, payload in cases:
            with self.subTest(domain=domain):
                provider = MockLLMProvider(responses=payload["responses"])
                result = SemanticValidator(LLMClient(provider)).validate(
                    SemanticValidationInput(
                        candidate_id=f"matrix-{domain}",
                        original_problem=payload["original_problem"],
                        canonical_english=payload["canonical_english"],
                        normalized_intent=payload["normalized_intent"],
                        lean_code=lean_code,
                        lean_check_result=payload["lean_check_result"],
                        candidate_possible_issues=payload["candidate_possible_issues"],
                    )
                )
                self.assertEqual(result.verdict, payload["expected_verdict"])
                self.assertGreaterEqual(result.normalized_score, payload["min_score"])
                if payload["expected_verdict"] == "REJECTED":
                    self.assertLess(result.normalized_score, 0.55)

    def test_semantic_clean_pass_with_low_raw_score_becomes_high_confidence(self) -> None:
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="clean-low-score",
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
                lean_check_result=passing_lean_result(NAT_EQ_SELF_LEAN),
            )
        )

        self.assertEqual(result.verdict, "HIGH_CONFIDENCE")
        self.assertGreaterEqual(result.normalized_score, 0.88)
        self.assertGreaterEqual(result.score, 0.88)

    def test_variable_renaming_and_equivalent_square_surface_are_not_rejected(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem renamed_odd_sum (m : Nat) :
    (Finset.range m).sum (fun j => 2 * j + 1) = m * m := by
  sorry
"""
        result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
            SemanticValidationInput(
                candidate_id="metamorphic-renamed-square",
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
                    "ambiguities": [],
                },
                lean_code=lean_code,
                lean_check_result=passing_lean_result(lean_code),
            )
        )

        self.assertNotEqual(result.verdict, "REJECTED")
        self.assertNotIn(
            "wrong_conclusion",
            result.report["review_summary"]["fail_categories"],
        )
        self.assertNotIn(
            "wrong_object_model",
            result.report["review_summary"]["fail_categories"],
        )

    def test_true_false_empty_hard_domain_theorems_are_rejected(self) -> None:
        for lean_code in (TRUE_PLACEHOLDER_LEAN, FALSE_PLACEHOLDER_LEAN):
            with self.subTest(lean_code=lean_code):
                result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
                    SemanticValidationInput(
                        candidate_id="placeholder-hard-domain",
                        original_problem="Every continuous image of a compact set is compact.",
                        canonical_english="Every continuous image of a compact set is compact.",
                        normalized_intent={
                            "domain": "topology",
                            "variables": [
                                {"name": "X", "type": "Type", "role": "topological_space"},
                                {"name": "f", "type": "continuous_function", "role": "map"},
                            ],
                            "assumptions": ["compact set", "continuous function"],
                            "claim": "the image is compact",
                            "formal_choices": [],
                            "ambiguities": [],
                        },
                        lean_code=lean_code,
                        lean_check_result=passing_lean_result(lean_code),
                    )
                )

                self.assertEqual(result.verdict, "REJECTED")
                categories = _issue_categories(result.report)
                self.assertIn("erased_core_mathematical_content", categories)
                self.assertIn("wrong_conclusion", categories)

    def test_true_false_placeholders_are_rejected_for_ordinary_domains(self) -> None:
        for lean_code in (TRUE_PLACEHOLDER_LEAN, FALSE_PLACEHOLDER_LEAN):
            with self.subTest(lean_code=lean_code):
                result = SemanticValidator(LLMClient(MockLLMProvider())).validate(
                    SemanticValidationInput(
                        candidate_id="placeholder-number-theory",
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
                        lean_code=lean_code,
                        lean_check_result=passing_lean_result(lean_code),
                    )
                )

                self.assertEqual(result.verdict, "REJECTED")
                categories = _issue_categories(result.report)
                self.assertIn("erased_core_mathematical_content", categories)
                self.assertIn("wrong_conclusion", categories)

    def test_topology_fake_predicate_erasure_is_rejected(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": "A predicate says the image of a compact set is compact.",
                    "variables": ["X", "Y", "f", "s"],
                    "assumptions": ["A compact-like predicate holds of s"],
                    "claim": "An image-compact-like predicate holds.",
                    "ambiguities": [],
                    "confidence": 0.95,
                },
                "critic": {
                    "label": "PASS",
                    "score": 0.95,
                    "issues": [],
                    "reasoning": "The surface text mentions compactness.",
                    "confidence": 0.9,
                },
            }
        )
        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="bad-topology-fake-predicate",
                original_problem="The continuous image of a compact set is compact.",
                canonical_english="The continuous image of a compact set is compact.",
                normalized_intent={
                    "domain": "topology",
                    "variables": [
                        {"name": "X", "type": "Type", "role": "topological_space"},
                        {"name": "Y", "type": "Type", "role": "topological_space"},
                        {"name": "f", "type": "X -> Y", "role": "continuous_map"},
                        {"name": "s", "type": "Set X", "role": "compact_set"},
                    ],
                    "assumptions": ["Continuous f", "IsCompact s"],
                    "claim": "IsCompact (f '' s)",
                    "formal_choices": ["Use TopologicalSpace, Continuous, IsCompact, Set.image."],
                    "ambiguities": [],
                    "semantic_ir": {"domain_tags": ["topology"]},
                },
                lean_code=BAD_TOPOLOGY_FAKE_PREDICATE_LEAN,
                lean_check_result=passing_lean_result(BAD_TOPOLOGY_FAKE_PREDICATE_LEAN),
            )
        )

        self.assertEqual(result.verdict, "REJECTED")
        categories = _issue_categories(result.report)
        self.assertIn("fake_uninterpreted_predicate", categories)
        self.assertIn("erased_core_mathematical_content", categories)

    def test_wrong_domain_or_conclusion_is_rejected(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": "For every integer n, n is equal to itself.",
                    "variables": ["n"],
                    "assumptions": [],
                    "claim": "n = n",
                    "ambiguities": [],
                    "confidence": 0.95,
                },
                "critic": {
                    "label": "FAIL",
                    "score": 0.1,
                    "issues": [
                        "wrong_domain: expected natural numbers but Lean uses integers",
                        "wrong_conclusion: self equality does not formalize the odd sum theorem",
                    ],
                    "reasoning": "The Lean theorem has the wrong domain and wrong conclusion.",
                    "confidence": 0.95,
                },
            }
        )
        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="wrong-domain-conclusion",
                original_problem="The sum of the first n odd numbers is n squared.",
                canonical_english="For every natural number n, the sum of the first n odd numbers is n squared.",
                normalized_intent={
                    "domain": "number_theory",
                    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                    "assumptions": [],
                    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                    "formal_choices": ["Use Finset.range n"],
                },
                lean_code=INT_EQ_SELF_LEAN,
                lean_check_result=passing_lean_result(INT_EQ_SELF_LEAN),
            )
        )

        self.assertEqual(result.verdict, "REJECTED")
        categories = _issue_categories(result.report)
        self.assertTrue({"wrong_domain", "wrong_conclusion"} & categories)

    def test_passed_topology_validation_with_warning_is_not_rejected(self) -> None:
        provider = MockLLMProvider(
            responses={
                "backtranslator": {
                    "natural_language": (
                        "A continuous image of a compact set in a topological space is compact."
                    ),
                    "variables": ["X", "Y", "f", "s"],
                    "assumptions": ["f is continuous", "s is compact"],
                    "claim": "The image of s under f is compact.",
                    "ambiguities": [],
                    "confidence": 1.0,
                },
                "critic": {
                    "label": "PASS",
                    "score": 1.0,
                    "issues": [],
                    "reasoning": "No semantic drift; only API presentation may vary.",
                    "confidence": 0.95,
                },
            }
        )

        result = SemanticValidator(LLMClient(provider)).validate(
            SemanticValidationInput(
                candidate_id="topology-pass-warning",
                original_problem=(
                    "The continuous image of a compact set is compact."
                ),
                canonical_english=(
                    "For topological spaces X and Y, a continuous function f maps "
                    "every compact set s to a compact image f '' s."
                ),
                normalized_intent={
                    "domain": "topology",
                    "variables": [
                        {"name": "X", "type": "Type", "role": "topological_space"},
                        {"name": "Y", "type": "Type", "role": "topological_space"},
                        {"name": "f", "type": "X -> Y", "role": "continuous_map"},
                        {"name": "s", "type": "Set X", "role": "compact_set"},
                    ],
                    "assumptions": ["Continuous f", "IsCompact s"],
                    "claim": "IsCompact (f '' s)",
                    "formal_choices": ["Use TopologicalSpace, Continuous, IsCompact, Set.image."],
                    "ambiguities": ["Equivalent Mathlib APIs may express compact image differently."],
                },
                lean_code=TOPOLOGY_COMPACT_IMAGE_LEAN,
                lean_check_result=passing_lean_result(TOPOLOGY_COMPACT_IMAGE_LEAN),
            )
        )

        self.assertEqual(result.verdict, "HUMAN_REVIEW")
        self.assertTrue(result.hard_gates_passed)
        self.assertTrue(result.roundtrip_passed)
        self.assertTrue(result.critic_passed)
        self.assertGreaterEqual(result.normalized_score, 0.75)
        self.assertIsNone(result.report["primary_rejection_reason"])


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
