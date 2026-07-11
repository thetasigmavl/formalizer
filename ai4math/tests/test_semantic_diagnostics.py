from __future__ import annotations

import unittest

from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.validation import SemanticValidationInput, SemanticValidator
from app.validation.mathlib_context import build_fixture_mathlib_context
from app.validation.semantic_diagnostics import run_semantic_diagnostics


NAT_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem nat_statement (n : Nat) :
    n = n := by
  sorry
"""

NAT_WITH_INT_IMPORT_LEAN = """\
import Mathlib.Data.Int.Basic

set_option autoImplicit false

theorem nat_statement_with_int_import (n : Nat) :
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

MONOID_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem monoid_candidate {G : Type*} [Monoid G] (a : G) :
    a = a := by
  sorry
"""

UNTYPED_SURFACE_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem proposition_surface :
    True := by
  sorry
"""

RANGE_OFF_BY_ONE_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_off_by_one (n : Nat) :
    (Finset.range (n + 1)).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

ODD_SUM_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

ODD_SUM_POSITIVE_N_LEAN = """\
import Mathlib.Data.Nat.Basic
import Mathlib.Data.Finset.Range
import Mathlib.Algebra.BigOperators.Ring.Finset

set_option autoImplicit false

theorem odd_sum_positive_n (n : Nat) (hn : 0 < n) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

UNIVERSAL_HAS_EXISTENTIAL_CONCLUSION_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem universal_has_existential_conclusion {α : Type*} (P Q : α -> Prop) :
    (∀ x : α, P x) -> ∃ x : α, Q x := by
  sorry
"""

EXISTENTIAL_NAT_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem existential_nat_statement :
    ∃ k : Nat, k = k := by
  sorry
"""


def structured_quantifier_intent(
    kind: str,
    *,
    claim: str,
    variable_name: str = "n",
) -> dict[str, object]:
    return {
        "domain": "number_theory",
        "variables": [
            {"name": variable_name, "type": "Nat", "role": "quantified_object"}
        ],
        "assumptions": [],
        "claim": claim,
        "formal_choices": [],
        "ambiguities": [],
        "semantic_ir": {
            "quantifiers": [
                {
                    "kind": kind,
                    "variables": [variable_name],
                    "scope": "Nat",
                    "order": 1,
                }
            ]
        },
    }


class SemanticDiagnosticsTests(unittest.TestCase):
    def test_nat_int_mismatch_is_blocking_wrong_domain(self) -> None:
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
        issue = _diagnostic_issue(result.to_dict(), "wrong_domain")
        self.assertEqual(issue["source"], "diagnostics")
        self.assertEqual(issue["severity"], "fail")
        self.assertEqual(issue["evidence"]["expected"], "Nat")
        self.assertEqual(issue["evidence"]["actual"], ["Int"])
        self.assertLess(result.score, 1.0)

    def test_positive_integer_count_nat_range_sum_is_compatible_domain(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "positive integer", "role": "count"}],
                "assumptions": [],
                "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                "formal_choices": [
                    "Use Finset.range n",
                    "Use zero-based indexing",
                    "n is a positive integer count variable",
                ],
            },
            ODD_SUM_POSITIVE_N_LEAN,
        )

        report = result.to_dict()
        self.assertNotIn("wrong_domain", _diagnostic_categories(report))
        self.assertIn("Int", report["extracted_features"]["normalized_domains"])
        self.assertIn("Nat", report["extracted_features"]["lean_domains_or_types"])

    def test_positive_integer_without_count_range_context_is_wrong_domain(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "positive integer", "role": "quantity"}],
                "assumptions": [],
                "claim": "n = n",
                "formal_choices": ["n is a positive integer"],
            },
            NAT_LEAN,
        )

        self.assertIn("wrong_domain", _diagnostic_categories(result.to_dict()))

    def test_missing_lean_domain_does_not_force_wrong_domain(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "True",
                "formal_choices": ["Use Nat for n"],
            },
            UNTYPED_SURFACE_LEAN,
        )

        self.assertNotIn("wrong_domain", _diagnostic_categories(result.to_dict()))

    def test_import_module_names_do_not_count_as_actual_domains(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "n = n",
                "formal_choices": ["Use Nat for n"],
            },
            NAT_WITH_INT_IMPORT_LEAN,
        )

        report = result.to_dict()
        self.assertEqual(report["extracted_features"]["lean_domains_or_types"], ["Nat"])
        self.assertNotIn("wrong_domain", _diagnostic_categories(report))

    def test_group_commgroup_is_blocking_stronger_statement(self) -> None:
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
        self.assertEqual(
            _diagnostic_issue(result.to_dict(), "stronger_statement")["severity"],
            "fail",
        )

    def test_commgroup_context_tags_ground_stronger_statement_evidence(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "group_theory",
                "variables": [{"name": "G", "type": "Group", "role": "object"}],
                "assumptions": ["G is a group"],
                "claim": "Every element times its inverse is the identity.",
                "formal_choices": ["Use [Group G]."],
            },
            COMM_GROUP_LEAN,
            mathlib_context=build_fixture_mathlib_context(COMM_GROUP_LEAN),
        )

        issue = _diagnostic_issue(result.to_dict(), "stronger_statement")
        evidence_text = str(issue["evidence"])
        self.assertIn("CommGroup", evidence_text)
        self.assertIn("stronger_than_group", evidence_text)
        self.assertIn("commutative", evidence_text)
        self.assertIn("stronger_than_group", result.grounded_context_summary["relevant_semantic_tags"])

    def test_group_monoid_inverse_claim_is_blocking_wrong_object_model(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "group_theory",
                "variables": [{"name": "G", "type": "Group", "role": "object"}],
                "assumptions": ["G is a group"],
                "claim": "Every element times its inverse is the identity.",
                "formal_choices": ["Use [Group G]."],
            },
            MONOID_LEAN,
        )

        categories = _diagnostic_categories(result.to_dict())
        self.assertTrue({"wrong_object_model", "weaker_statement"}.intersection(categories))
        self.assertEqual(
            _diagnostic_issue(result.to_dict(), "wrong_object_model")["severity"],
            "fail",
        )

    def test_monoid_context_tags_ground_inverse_model_evidence(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "group_theory",
                "variables": [{"name": "G", "type": "Group", "role": "object"}],
                "assumptions": ["G is a group"],
                "claim": "Every element times its inverse is the identity.",
                "formal_choices": ["Use [Group G]."],
            },
            MONOID_LEAN,
            mathlib_context=build_fixture_mathlib_context(MONOID_LEAN),
        )

        issue = _diagnostic_issue(result.to_dict(), "wrong_object_model")
        evidence_text = str(issue["evidence"])
        self.assertIn("Monoid", evidence_text)
        self.assertIn("no_inverse", evidence_text)
        self.assertIn("monoid", evidence_text)

    def test_explicit_positive_assumption_missing_is_blocking(self) -> None:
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
        self.assertEqual(
            _diagnostic_issue(result.to_dict(), "missing_assumption")["severity"],
            "fail",
        )

    def test_finset_range_off_by_one_is_blocking(self) -> None:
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
        self.assertEqual(
            _diagnostic_issue(result.to_dict(), "off_by_one")["severity"],
            "fail",
        )

    def test_positive_odd_integer_modifier_does_not_require_positive_n(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "The sum of the first n positive odd integers is n squared.",
                "formal_choices": [
                    "Use Finset.range n",
                    "Positive modifies odd integers, not the count n",
                ],
            },
            ODD_SUM_LEAN,
        )

        report = result.to_dict()
        self.assertIn(
            "positive_odd_integers",
            report["extracted_features"]["normalized_modifier_attachments"],
        )
        self.assertNotIn("missing_assumption", _diagnostic_categories(report))
        self.assertTrue(
            any(
                "positive modifier is attached to odd integers" in note.lower()
                for note in result.notes
            )
        )

    def test_wrong_quantifier_has_stable_evidence(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "There exists a natural number n such that n = n.",
                "formal_choices": ["Use existential quantifier for n"],
            },
            NAT_LEAN,
        )

        issue = _diagnostic_issue(result.to_dict(), "wrong_quantifier")
        self.assertEqual(issue["evidence"]["expected"], "exists")
        self.assertEqual(issue["evidence"]["actual"], "universal_binders")
        self.assertEqual(issue["severity"], "warning")

    def test_reliable_exists_contract_rejects_universal_candidate(self) -> None:
        result = run_semantic_diagnostics(
            structured_quantifier_intent(
                "exists",
                claim="There exists a natural number such that it equals itself.",
            ),
            NAT_LEAN,
        )

        issue = _diagnostic_issue(result.to_dict(), "wrong_quantifier")
        self.assertEqual(issue["severity"], "fail")
        self.assertEqual(issue["evidence"]["expected"], "exists")
        self.assertEqual(issue["evidence"]["actual"], "forall")

    def test_reliable_forall_contract_rejects_outer_existential_candidate(self) -> None:
        result = run_semantic_diagnostics(
            structured_quantifier_intent(
                "forall",
                claim="Every natural number equals itself.",
            ),
            EXISTENTIAL_NAT_LEAN,
        )

        issue = _diagnostic_issue(result.to_dict(), "wrong_quantifier")
        self.assertEqual(issue["severity"], "fail")
        self.assertEqual(issue["evidence"]["expected"], "forall")
        self.assertEqual(issue["evidence"]["actual"], "exists")

    def test_reliable_forall_contract_allows_existential_conclusion(self) -> None:
        intent = structured_quantifier_intent(
            "forall",
            claim=(
                "For every structure satisfying the condition, there exists a witness."
            ),
            variable_name="structure",
        )
        result = run_semantic_diagnostics(
            intent,
            UNIVERSAL_HAS_EXISTENTIAL_CONCLUSION_LEAN,
        )

        self.assertNotIn("wrong_quantifier", _diagnostic_categories(result.to_dict()))

    def test_reliable_quantifier_comparison_ignores_names_order_and_theorem_name(self) -> None:
        candidates = (
            """\
import Mathlib
set_option autoImplicit false
theorem renamed_a (z m : Nat) : z = z := by
  sorry
""",
            """\
import Mathlib
set_option autoImplicit false
theorem unrelated_name (m : Nat) (z : Nat) : z = z := by
  sorry
""",
        )
        intent = structured_quantifier_intent(
            "exists",
            claim="There exists a natural number that equals itself.",
            variable_name="source_variable",
        )
        for candidate in candidates:
            with self.subTest(candidate=candidate.splitlines()[2]):
                issue = _diagnostic_issue(
                    run_semantic_diagnostics(intent, candidate).to_dict(),
                    "wrong_quantifier",
                )
                self.assertEqual(issue["severity"], "fail")
                self.assertEqual(issue["evidence"]["actual"], "forall")

    def test_universal_statement_may_have_existential_conclusion(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "unknown",
                "variables": [],
                "assumptions": [],
                "claim": (
                    "If every object satisfies P, then the structure contains "
                    "at least one witness satisfying Q."
                ),
                "formal_choices": [],
            },
            UNIVERSAL_HAS_EXISTENTIAL_CONCLUSION_LEAN,
        )

        self.assertNotIn("wrong_quantifier", _diagnostic_categories(result.to_dict()))

    def test_graph_cycle_existential_conclusion_is_not_quantifier_drift(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem graph_min_degree_contains_cycle {V : Type*} [Fintype V] [DecidableEq V]
    (G : SimpleGraph V) :
    (∀ v : V, 2 ≤ G.degree v) ->
      ∃ n : Nat, 3 ≤ n ∧ ∃ c : ZMod n -> V,
        Function.Injective c ∧ ∀ i : ZMod n, G.Adj (c i) (c (i + 1)) := by
  sorry
"""
        result = run_semantic_diagnostics(
            {
                "domain": "graph_theory",
                "variables": [],
                "assumptions": [],
                "claim": (
                    "If every vertex in an undirected graph has degree at least "
                    "2, then the graph must contain a cycle."
                ),
                "formal_choices": [],
                "semantic_ir": {
                    "domain_tags": ["graph_theory"],
                    "conclusion": {
                        "statement": (
                            "If every vertex in an undirected graph has degree "
                            "at least 2, then the graph must contain a cycle."
                        )
                    },
                },
            },
            lean_code,
        )

        self.assertNotIn("wrong_quantifier", _diagnostic_categories(result.to_dict()))

    def test_finset_range_context_tags_ground_off_by_one_evidence(self) -> None:
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
                "formal_choices": ["Use zero-based indexing", "Use Finset.range n"],
            },
            RANGE_OFF_BY_ONE_LEAN,
            mathlib_context=build_fixture_mathlib_context(RANGE_OFF_BY_ONE_LEAN),
        )

        issue = _diagnostic_issue(result.to_dict(), "off_by_one")
        evidence_text = str(issue["evidence"])
        self.assertIn("Finset.range", evidence_text)
        self.assertTrue(
            "finite_index_range" in evidence_text or "zero_based" in evidence_text
        )

    def test_nat_int_domain_context_tags_ground_wrong_domain_evidence(self) -> None:
        mathlib_context = _context_with_items(
            [
                {
                    "canonical_name": "Nat",
                    "semantic_tags": ["natural_number"],
                    "description": "Natural numbers.",
                },
                {
                    "canonical_name": "Int",
                    "semantic_tags": ["integer"],
                    "description": "Integers.",
                },
            ]
        )
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "n = n",
                "formal_choices": ["Use Nat for n"],
            },
            INT_LEAN,
            mathlib_context=mathlib_context,
        )

        issue = _diagnostic_issue(result.to_dict(), "wrong_domain")
        evidence_text = str(issue["evidence"])
        self.assertIn("natural_number", evidence_text)
        self.assertIn("integer", evidence_text)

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
        self.assertEqual(result.warnings.count("Normalized intent has unresolved ambiguity."), 1)

    def test_ambiguity_with_context_adds_note_without_duplicate_warning(self) -> None:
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
            mathlib_context=build_fixture_mathlib_context(NAT_LEAN),
        )

        self.assertEqual(result.warnings.count("Normalized intent has unresolved ambiguity."), 1)
        self.assertTrue(any("resolved Mathlib context" in note for note in result.notes))

    def test_diagnostic_issues_are_deduplicated_by_category_source_evidence(self) -> None:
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

        issues = [
            issue
            for issue in result.diagnostic_issues
            if issue["category"] == "off_by_one"
        ]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["severity"], "fail")
        self.assertNotIn("Lean range appears off by one.", result.warnings)

    def test_grounded_context_summary_surfaces_resolved_tags_and_unresolved_info(self) -> None:
        mathlib_context = {
            "resolved_items": [
                {
                    "canonical_name": "Nat",
                    "semantic_tags": ["natural_number", "number_theory"],
                    "description": "Natural numbers.",
                }
            ],
            "unresolved_symbols": ["MysteryType"],
        }
        result = run_semantic_diagnostics(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "n = n",
                "formal_choices": ["Use Nat for n"],
            },
            NAT_LEAN,
            mathlib_context=mathlib_context,
        )

        summary = result.grounded_context_summary
        self.assertEqual(summary["used_context_symbols"], ["Nat"])
        self.assertIn("natural_number", summary["relevant_semantic_tags"])
        self.assertEqual(summary["unresolved_symbols"], ["MysteryType"])
        self.assertTrue(any("metadata only" in note for note in summary["notes"]))
        self.assertNotIn("MysteryType", str(result.diagnostic_issues))

    def test_blocking_diagnostics_reject_wrong_domain_even_when_critic_passes(self) -> None:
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

        self.assertEqual(result.verdict, "REJECTED")
        self.assertIn("semantic_diagnostics", result.report)
        self.assertIn("wrong_domain", _issue_categories(result.report))
        self.assertEqual(
            result.report["primary_rejection_reason"]["category"],
            "wrong_domain",
        )


def _diagnostic_categories(report: dict[str, object]) -> set[str]:
    issues = report.get("diagnostic_issues")
    if not isinstance(issues, list):
        return set()
    return {
        issue["category"]
        for issue in issues
        if isinstance(issue, dict) and isinstance(issue.get("category"), str)
    }


def _diagnostic_issue(report: dict[str, object], category: str) -> dict[str, object]:
    issues = report.get("diagnostic_issues")
    if isinstance(issues, list):
        for issue in issues:
            if isinstance(issue, dict) and issue.get("category") == category:
                return issue
    raise AssertionError(f"missing diagnostic issue {category}")


def _issue_categories(report: dict[str, object]) -> set[str]:
    issues = report.get("issue_taxonomy")
    if not isinstance(issues, list):
        return set()
    return {
        issue["category"]
        for issue in issues
        if isinstance(issue, dict) and isinstance(issue.get("category"), str)
    }


def _context_with_items(items: list[dict[str, object]]) -> dict[str, object]:
    return {
        "resolved_items": [
            {
                "symbol": item["canonical_name"],
                "canonical_name": item["canonical_name"],
                "kind": item.get("kind", "type"),
                "mathlib_area": item.get("mathlib_area", "fixture"),
                "description": item.get("description", ""),
                "semantic_tags": item.get("semantic_tags", []),
                "aliases": [item["canonical_name"]],
                "source": "fixture",
                "confidence": 1.0,
                "type_signature": item.get("type_signature"),
            }
            for item in items
        ],
        "unresolved_symbols": [],
    }


if __name__ == "__main__":
    unittest.main()
