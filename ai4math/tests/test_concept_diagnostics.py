from __future__ import annotations

import unittest

from app.validation.concept_diagnostics import (
    extract_actual_concepts,
    extract_expected_concepts,
    fixture_concept_graph,
    run_concept_diagnostics,
)
from app.validation.mathlib_context import build_fixture_mathlib_context


ODD_SUM_INTENT = {
    "domain": "number_theory",
    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
    "assumptions": [],
    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
    "formal_choices": ["Use Nat", "Use Finset.range n", "Use zero-based indexing"],
    "ambiguities": [],
}

ODD_SUM_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem number_theory_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

ODD_SUM_POSITIVE_N_NARROW_IMPORTS_LEAN = """\
import Mathlib.Data.Nat.Basic
import Mathlib.Data.Finset.Range
import Mathlib.Algebra.BigOperators.Ring.Finset

set_option autoImplicit false

theorem sum_first_n_positive_odd_numbers (n : Nat) (hn : 0 < n) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

INT_DOMAIN_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_int_domain (n : Int) :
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

MONOID_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem monoid_candidate {G : Type*} [Monoid G] (a : G) :
    a = a := by
  sorry
"""

SET_MEMBERSHIP_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem set_membership_candidate (s : Set Nat) (n : Nat) :
    n ∈ s -> n ∈ s := by
  sorry
"""

LIST_MEMBERSHIP_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem list_membership_candidate (xs : List Nat) (n : Nat) :
    n ∈ xs -> n ∈ xs := by
  sorry
"""

GROUP_INVERSE_INTENT = {
    "domain": "group_theory",
    "variables": [
        {"name": "G", "type": "Group", "role": "object"},
        {"name": "a", "type": "G", "role": "element"},
    ],
    "assumptions": ["G is a group"],
    "claim": "Every element times its inverse is the identity.",
    "formal_choices": ["Use [Group G]", "Use inverse notation", "Use multiplication"],
    "ambiguities": [],
}


class ConceptDiagnosticsTests(unittest.TestCase):
    def test_fixture_graph_has_required_nodes_and_relationships(self) -> None:
        graph = fixture_concept_graph()

        for concept_id in (
            "natural_number",
            "integer",
            "finite_sum",
            "finite_index_range",
            "group",
            "commutative_group",
            "monoid",
            "semigroup",
            "list",
            "set",
            "membership",
            "inverse",
            "identity_element",
            "even_number",
        ):
            self.assertIn(concept_id, graph)
        self.assertIn("group", graph["commutative_group"].stronger_than)
        self.assertIn("monoid", graph["group"].implies)
        self.assertIn("inverse", graph["group"].implies)
        self.assertIn("identity_element", graph["group"].implies)
        self.assertIn("finite_index_range", graph["finite_sum"].requires)
        self.assertIn("finite_set", graph["finite_sum"].requires)

    def test_expected_extraction_for_odd_sum_intent(self) -> None:
        concepts = _ids(extract_expected_concepts(ODD_SUM_INTENT))

        self.assertTrue(
            {
                "natural_number",
                "finite_sum",
                "finite_index_range",
                "odd_number",
                "square",
                "power",
                "equality",
            }.issubset(concepts)
        )

    def test_expected_extraction_for_group_inverse_intent(self) -> None:
        concepts = _ids(extract_expected_concepts(GROUP_INVERSE_INTENT))

        self.assertTrue(
            {
                "group",
                "algebraic_structure",
                "group_element",
                "inverse",
                "identity_element",
                "multiplication",
            }.issubset(concepts)
        )

    def test_expected_extraction_for_positive_intent(self) -> None:
        concepts = _ids(
            extract_expected_concepts({**ODD_SUM_INTENT, "assumptions": ["0 < n"]})
        )

        self.assertIn("positive_assumption", concepts)
        self.assertIn("order_relation", concepts)

    def test_expected_extraction_keeps_positive_odd_modifier_off_n(self) -> None:
        concepts = _ids(
            extract_expected_concepts(
                {
                    **ODD_SUM_INTENT,
                    "claim": "The sum of the first n positive odd integers is n squared.",
                    "formal_choices": [
                        "Use Finset.range n",
                        "Positive modifies odd integers, not the count n",
                    ],
                }
            )
        )

        self.assertIn("odd_number", concepts)
        self.assertNotIn("positive_assumption", concepts)
        self.assertNotIn("order_relation", concepts)

    def test_expected_extraction_for_list_set_membership_and_even(self) -> None:
        set_concepts = _ids(
            extract_expected_concepts(
                {
                    "domain": "set_order",
                    "variables": [
                        {"name": "s", "type": "Set Nat", "role": "collection"},
                        {"name": "n", "type": "Nat", "role": "element"},
                    ],
                    "assumptions": [],
                    "claim": "If n belongs to the set s, then n is in s.",
                    "formal_choices": ["Use Set membership"],
                }
            )
        )
        list_concepts = _ids(
            extract_expected_concepts(
                {
                    "domain": "set_order",
                    "variables": [
                        {"name": "xs", "type": "List Nat", "role": "collection"},
                        {"name": "n", "type": "Nat", "role": "element"},
                    ],
                    "assumptions": [],
                    "claim": "If n belongs to the list xs, then n is in xs.",
                    "formal_choices": ["Use List membership"],
                }
            )
        )
        even_concepts = _ids(
            extract_expected_concepts(
                {
                    "domain": "number_theory",
                    "variables": [{"name": "k", "type": "Nat", "role": "index"}],
                    "assumptions": [],
                    "claim": "2*k is even.",
                    "formal_choices": ["Use the even-number shape 2*k"],
                }
            )
        )

        self.assertTrue({"set", "membership", "natural_number"}.issubset(set_concepts))
        self.assertTrue({"list", "membership", "natural_number"}.issubset(list_concepts))
        self.assertIn("even_number", even_concepts)

    def test_actual_extraction_for_odd_sum_lean(self) -> None:
        concepts = _ids(
            extract_actual_concepts(ODD_SUM_LEAN, build_fixture_mathlib_context(ODD_SUM_LEAN))
        )

        self.assertTrue(
            {
                "natural_number",
                "finite_sum",
                "finite_index_range",
                "finite_set",
                "zero_based_indexing",
                "power",
                "equality",
            }.issubset(concepts)
        )

    def test_actual_extraction_for_commgroup_lean(self) -> None:
        concepts = _ids(
            extract_actual_concepts(COMM_GROUP_LEAN, build_fixture_mathlib_context(COMM_GROUP_LEAN))
        )

        self.assertTrue(
            {"commutative_group", "group", "commutativity", "inverse"}.issubset(
                concepts
            )
        )

    def test_actual_extraction_for_monoid_lean_has_no_inverse(self) -> None:
        concepts = _ids(
            extract_actual_concepts(MONOID_LEAN, build_fixture_mathlib_context(MONOID_LEAN))
        )

        self.assertTrue({"monoid", "identity_element", "multiplication"}.issubset(concepts))
        self.assertNotIn("inverse", concepts)

    def test_actual_extraction_for_set_and_list_membership(self) -> None:
        set_concepts = _ids(
            extract_actual_concepts(
                SET_MEMBERSHIP_LEAN,
                build_fixture_mathlib_context(SET_MEMBERSHIP_LEAN),
            )
        )
        list_concepts = _ids(
            extract_actual_concepts(
                LIST_MEMBERSHIP_LEAN,
                build_fixture_mathlib_context(LIST_MEMBERSHIP_LEAN),
            )
        )

        self.assertTrue({"set", "membership", "natural_number"}.issubset(set_concepts))
        self.assertTrue({"list", "membership", "natural_number"}.issubset(list_concepts))

    def test_correct_odd_sum_has_no_missing_critical_concepts(self) -> None:
        result = run_concept_diagnostics(
            ODD_SUM_INTENT,
            ODD_SUM_LEAN,
            build_fixture_mathlib_context(ODD_SUM_LEAN),
        )

        self.assertNotIn("natural_number", result.missing_concepts)
        self.assertNotIn("finite_sum", result.missing_concepts)
        self.assertNotIn("finite_index_range", result.missing_concepts)
        self.assertEqual(result.dependency_warnings, [])

    def test_nat_expected_int_actual_warns_wrong_domain_model(self) -> None:
        result = run_concept_diagnostics(
            ODD_SUM_INTENT,
            INT_DOMAIN_LEAN,
            build_fixture_mathlib_context(INT_DOMAIN_LEAN),
        )

        self.assertIn("natural_number", result.missing_concepts)
        self.assertTrue(
            any(
                warning["category"] == "wrong_domain_model"
                and warning["expected"] == "natural_number"
                and "integer" in warning["actual"]
                for warning in result.model_mismatch_warnings
            )
        )

    def test_positive_integer_count_nat_range_sum_is_compatible_model(self) -> None:
        intent = {
            "domain": "number_theory",
            "variables": [{"name": "n", "type": "positive integer", "role": "count"}],
            "assumptions": [],
            "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
            "formal_choices": [
                "Use Finset.range n",
                "Use indexed finite sum",
                "n is a positive integer count variable",
            ],
            "ambiguities": [],
        }
        result = run_concept_diagnostics(
            intent,
            ODD_SUM_POSITIVE_N_NARROW_IMPORTS_LEAN,
            build_fixture_mathlib_context(ODD_SUM_POSITIVE_N_NARROW_IMPORTS_LEAN),
        )

        self.assertIn("integer", result.matched_concepts)
        self.assertNotIn("integer", result.missing_concepts)
        self.assertFalse(
            any(
                warning["category"] == "wrong_domain_model"
                and warning["expected"] == "integer"
                for warning in result.model_mismatch_warnings
            )
        )

    def test_import_module_names_do_not_create_actual_domain_concepts(self) -> None:
        result = run_concept_diagnostics(
            {
                "domain": "abstract",
                "variables": [{"name": "x", "type": "MysteryType", "role": "object"}],
                "assumptions": [],
                "claim": "x = x",
                "formal_choices": [],
            },
            ODD_SUM_POSITIVE_N_NARROW_IMPORTS_LEAN.replace(
                "(n : Nat) (hn : 0 < n)",
                "(x : MysteryType)",
            ).replace(
                "(Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2",
                "x = x",
            ),
            None,
        )

        actual_ids = _ids_from_dicts(result.actual_concepts)
        self.assertNotIn("natural_number", actual_ids)

    def test_group_expected_commgroup_actual_reports_stronger_concept(self) -> None:
        result = run_concept_diagnostics(
            GROUP_INVERSE_INTENT,
            COMM_GROUP_LEAN,
            build_fixture_mathlib_context(COMM_GROUP_LEAN),
        )

        self.assertTrue(
            any(
                item["expected"] == "group" and item["actual"] == "commutative_group"
                for item in result.stronger_concepts
            )
        )
        self.assertTrue(
            any(
                item["category"] == "overspecified_algebraic_structure"
                for item in result.model_mismatch_warnings
            )
        )

    def test_group_inverse_expected_monoid_actual_reports_model_mismatch(self) -> None:
        result = run_concept_diagnostics(
            GROUP_INVERSE_INTENT,
            MONOID_LEAN,
            build_fixture_mathlib_context(MONOID_LEAN),
        )

        self.assertIn("group", result.missing_concepts)
        self.assertIn("inverse", result.missing_concepts)
        self.assertTrue(result.weaker_concepts)
        self.assertTrue(result.dependency_warnings)
        self.assertTrue(
            any(item["category"] == "wrong_object_model" for item in result.model_mismatch_warnings)
        )

    def test_finite_sum_without_range_reports_dependency_warning(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem missing_range_sum (n : Nat) :
    n = n := by
  sorry
"""
        result = run_concept_diagnostics(
            ODD_SUM_INTENT,
            lean_code,
            build_fixture_mathlib_context(lean_code),
        )

        self.assertTrue(
            any(item["concept"] == "finite_sum" for item in result.dependency_warnings)
        )

    def test_unresolved_symbols_are_notes_only(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem unknown_statement (x : MysteryType) :
    Custom.Namespace.foo x = x := by
  sorry
"""
        result = run_concept_diagnostics(
            {
                "domain": "abstract",
                "variables": [{"name": "x", "type": "MysteryType", "role": "object"}],
                "assumptions": [],
                "claim": "foo x = x",
                "formal_choices": [],
            },
            lean_code,
            build_fixture_mathlib_context(lean_code),
        )

        self.assertTrue(any("Unresolved Mathlib context symbols" in note for note in result.concept_graph_notes))
        self.assertEqual(result.dependency_warnings, [])
        self.assertEqual(result.model_mismatch_warnings, [])

    def test_malformed_ambiguities_are_ignored(self) -> None:
        for ambiguities in (None, 3, "ambiguous index"):
            with self.subTest(ambiguities=ambiguities):
                result = run_concept_diagnostics(
                    {"ambiguities": ambiguities},
                    "theorem t : 1 = 1 := by sorry",
                    None,
                )

                self.assertIsInstance(result.concept_graph_notes, list)


def _ids(occurrences: list[object]) -> set[str]:
    return {getattr(item, "concept_id") for item in occurrences}


def _ids_from_dicts(occurrences: list[dict[str, object]]) -> set[str]:
    return {
        item["concept_id"]
        for item in occurrences
        if isinstance(item.get("concept_id"), str)
    }


if __name__ == "__main__":
    unittest.main()
