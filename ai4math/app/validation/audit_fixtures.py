"""Curated offline semantic audit fixtures."""

from __future__ import annotations

from typing import Any

from app.validation.audit import SemanticAuditCase


JsonDict = dict[str, Any]


ODD_SUM_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem number_theory_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

ODD_SUM_INT_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_int_domain (n : Int) :
    n = n := by
  sorry
"""

ODD_SUM_REAL_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_real_domain (n : Real) :
    n = n := by
  sorry
"""

ODD_SUM_MISSING_POSITIVE_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_missing_positive (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

ODD_SUM_EXTRA_POSITIVE_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_extra_positive (n : Nat) (h : 0 < n) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

ODD_SUM_OFF_BY_ONE_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_off_by_one (n : Nat) :
    (Finset.range (n + 1)).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

ODD_SUM_WRONG_CONCLUSION_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem odd_sum_wrong_conclusion (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n := by
  sorry
"""

GROUP_IDENTITY_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem group_identity_mul {G : Type*} [Group G] (a : G) :
    1 * a = a := by
  sorry
"""

COMM_GROUP_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem commgroup_candidate {G : Type*} [CommGroup G] (a : G) :
    a * a⁻¹ = 1 := by
  sorry
"""

MONOID_INVERSE_MODEL_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem monoid_inverse_model {G : Type*} [Monoid G] (a : G) :
    a = a := by
  sorry
"""

GROUP_IDENTITY_WRONG_CONCLUSION_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem group_identity_wrong {G : Type*} [Group G] (a b : G) :
    a * b = a := by
  sorry
"""

ODD_SUM_INTENT = {
    "domain": "number_theory",
    "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
    "assumptions": [],
    "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
    "formal_choices": ["Use Nat for n", "Use zero-based indexing", "Use Finset.range n"],
    "ambiguities": [],
}

GROUP_IDENTITY_INTENT = {
    "domain": "group_theory",
    "variables": [
        {"name": "G", "type": "Group", "role": "object"},
        {"name": "a", "type": "G", "role": "element"},
    ],
    "assumptions": ["G is a group"],
    "claim": "The identity element multiplied by a equals a.",
    "formal_choices": ["Use [Group G]", "Use 1 for identity", "Use multiplication"],
    "ambiguities": [],
}

GROUP_INVERSE_INTENT = {
    "domain": "group_theory",
    "variables": [
        {"name": "G", "type": "Group", "role": "object"},
        {"name": "a", "type": "G", "role": "element"},
    ],
    "assumptions": ["G is a group"],
    "claim": "Every element times its inverse is the identity.",
    "formal_choices": ["Use [Group G]", "Use inverse notation"],
    "ambiguities": [],
}


def curated_semantic_audit_cases() -> list[SemanticAuditCase]:
    return [
        _case(
            case_id="nt_correct_odd_sum",
            domain="number_theory",
            issue_family="semantically_correct",
            original_problem="The sum of the first n odd numbers is n squared.",
            canonical_english=(
                "For every natural number n, the sum of the first n odd numbers is n squared."
            ),
            normalized_intent=ODD_SUM_INTENT,
            lean_code=ODD_SUM_LEAN,
            expected_verdict="HIGH_CONFIDENCE",
            expected_categories=[],
            rationale="Baseline correct odd-sum statement.",
        ),
        _case(
            case_id="nt_nat_to_int_wrong_domain",
            domain="number_theory",
            issue_family="wrong_domain",
            original_problem="The sum of the first n odd numbers is n squared.",
            canonical_english=(
                "For every natural number n, the sum of the first n odd numbers is n squared."
            ),
            normalized_intent=ODD_SUM_INTENT,
            lean_code=ODD_SUM_INT_LEAN,
            expected_categories=["wrong_domain"],
            rationale="Normalized intent uses Nat but Lean surface uses Int.",
        ),
        _case(
            case_id="nt_nat_to_real_wrong_domain",
            domain="number_theory",
            issue_family="wrong_domain",
            original_problem="The sum of the first n odd numbers is n squared.",
            canonical_english=(
                "For every natural number n, the sum of the first n odd numbers is n squared."
            ),
            normalized_intent=ODD_SUM_INTENT,
            lean_code=ODD_SUM_REAL_LEAN,
            expected_categories=["wrong_domain"],
            rationale="Normalized intent uses Nat but Lean surface uses Real.",
        ),
        _case(
            case_id="nt_missing_positive_assumption",
            domain="number_theory",
            issue_family="missing_assumption",
            original_problem="For positive n, the sum of the first n odd numbers is n squared.",
            canonical_english=(
                "For every positive natural number n, the sum of the first n odd numbers is n squared."
            ),
            normalized_intent={**ODD_SUM_INTENT, "assumptions": ["0 < n"]},
            lean_code=ODD_SUM_MISSING_POSITIVE_LEAN,
            expected_categories=["missing_assumption"],
            rationale="Normalized positivity condition is not visible in Lean.",
        ),
        _case(
            case_id="nt_extra_positive_assumption",
            domain="number_theory",
            issue_family="extra_assumption",
            original_problem="The sum of the first n odd numbers is n squared.",
            canonical_english=(
                "For every natural number n, the sum of the first n odd numbers is n squared."
            ),
            normalized_intent=ODD_SUM_INTENT,
            lean_code=ODD_SUM_EXTRA_POSITIVE_LEAN,
            expected_verdict="REJECTED",
            expected_categories=["extra_assumption"],
            rationale="Lean adds a positivity assumption absent from normalized intent.",
        ),
        _case(
            case_id="nt_off_by_one_range",
            domain="number_theory",
            issue_family="off_by_one",
            original_problem="The sum of the first n odd numbers is n squared.",
            canonical_english=(
                "For every natural number n, the sum of the first n odd numbers is n squared."
            ),
            normalized_intent=ODD_SUM_INTENT,
            lean_code=ODD_SUM_OFF_BY_ONE_LEAN,
            expected_categories=["off_by_one"],
            rationale="Normalized range n but Lean uses range n + 1.",
        ),
        _case(
            case_id="nt_wrong_conclusion_square_missing",
            domain="number_theory",
            issue_family="wrong_conclusion",
            original_problem="The sum of the first n odd numbers is n squared.",
            canonical_english=(
                "For every natural number n, the sum of the first n odd numbers is n squared."
            ),
            normalized_intent=ODD_SUM_INTENT,
            lean_code=ODD_SUM_WRONG_CONCLUSION_LEAN,
            expected_categories=["wrong_conclusion"],
            rationale="Claim expects a square but Lean conclusion uses n.",
        ),
        _case(
            case_id="nt_ambiguous_indexing_original",
            domain="number_theory",
            issue_family="ambiguous_original",
            original_problem="The first n odd numbers sum to n squared.",
            canonical_english="The first n odd numbers sum to n squared.",
            normalized_intent={
                **ODD_SUM_INTENT,
                "ambiguities": ["Indexing convention for first n odd numbers is implicit."],
            },
            lean_code=ODD_SUM_LEAN,
            expected_categories=["ambiguous_original"],
            rationale="Original wording leaves indexing convention implicit.",
        ),
        _case(
            case_id="gt_correct_identity_mul",
            domain="group_theory",
            issue_family="semantically_correct",
            original_problem=(
                "In any group, the identity element multiplied by an element equals that element."
            ),
            canonical_english=(
                "In any group, the identity element multiplied by any element equals that element."
            ),
            normalized_intent=GROUP_IDENTITY_INTENT,
            lean_code=GROUP_IDENTITY_LEAN,
            expected_verdict="HIGH_CONFIDENCE",
            expected_categories=[],
            rationale="Baseline correct group identity statement.",
        ),
        _case(
            case_id="gt_group_to_commgroup_stronger",
            domain="group_theory",
            issue_family="stronger_statement",
            original_problem="In a group, every element times its inverse is the identity.",
            canonical_english=(
                "For every group G and every element a of G, a times its inverse is one."
            ),
            normalized_intent=GROUP_INVERSE_INTENT,
            lean_code=COMM_GROUP_LEAN,
            expected_verdict="REJECTED",
            expected_categories=["stronger_statement"],
            rationale="Lean uses CommGroup for a Group intent.",
        ),
        _case(
            case_id="gt_monoid_inverse_wrong_model",
            domain="group_theory",
            issue_family="wrong_object_model",
            original_problem="In a group, every element times its inverse is the identity.",
            canonical_english=(
                "For every group G and every element a of G, a times its inverse is one."
            ),
            normalized_intent=GROUP_INVERSE_INTENT,
            lean_code=MONOID_INVERSE_MODEL_LEAN,
            expected_categories=["wrong_object_model"],
            rationale="Claim requires inverse structure but Lean models only a monoid.",
        ),
        _case(
            case_id="gt_identity_wrong_conclusion",
            domain="group_theory",
            issue_family="wrong_conclusion",
            original_problem=(
                "In any group, the identity element multiplied by an element equals that element."
            ),
            canonical_english=(
                "In any group, the identity element multiplied by any element equals that element."
            ),
            normalized_intent=GROUP_IDENTITY_INTENT,
            lean_code=GROUP_IDENTITY_WRONG_CONCLUSION_LEAN,
            expected_categories=["wrong_conclusion"],
            rationale="Lean conclusion uses arbitrary multiplication instead of identity multiplication.",
            critic_response=_critic_fail("wrong conclusion: identity element is not represented"),
        ),
        _case(
            case_id="gt_ambiguous_operation_order",
            domain="group_theory",
            issue_family="ambiguous_original",
            original_problem="In a group, multiplying by the identity gives the element.",
            canonical_english="In a group, multiplying by the identity gives the element.",
            normalized_intent={
                **GROUP_IDENTITY_INTENT,
                "ambiguities": ["Left identity versus right identity is not explicit."],
            },
            lean_code=GROUP_IDENTITY_LEAN,
            expected_categories=["ambiguous_original"],
            rationale="Original wording does not specify operation order.",
        ),
    ]


def _case(
    *,
    case_id: str,
    domain: str,
    issue_family: str,
    original_problem: str,
    canonical_english: str,
    normalized_intent: JsonDict,
    lean_code: str,
    expected_categories: list[str],
    rationale: str,
    expected_verdict: str | None = None,
    critic_response: JsonDict | None = None,
) -> SemanticAuditCase:
    return SemanticAuditCase(
        case_id=case_id,
        domain=domain,
        issue_family=issue_family,
        expected_semantic_label=_expected_semantic_label_for_issue_family(issue_family),
        original_problem=original_problem,
        canonical_english=canonical_english,
        normalized_intent=normalized_intent,
        lean_code=lean_code,
        expected_verdict=expected_verdict,
        expected_categories=expected_categories,
        rationale=rationale,
        notes=rationale,
        critic_response=critic_response,
    )


def _critic_fail(issue: str) -> JsonDict:
    return {
        "label": "FAIL",
        "score": 0.2,
        "issues": [issue],
        "reasoning": issue,
        "confidence": 0.9,
    }


def _expected_semantic_label_for_issue_family(issue_family: str) -> str:
    if issue_family == "semantically_correct":
        return "semantically_correct"
    if issue_family == "ambiguous_original":
        return "ambiguous_or_underspecified"
    return "semantic_mismatch"
