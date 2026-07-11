"""Offline semantic diagnostics for Lean theorem statements.

AriaScorer v0 is deterministic report metadata. It does not call Lean, LLMs,
Mathlib, Loogle, network services, or environment files.
"""

from __future__ import annotations

import ast
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

from app.validation.assumption_check import (
    TYPECLASS_STRENGTH,
    extract_theorem_binders,
)
from app.validation.taxonomy import SemanticIssue


JsonDict = dict[str, Any]
SCORE_VERSION = "aria_scorer_v0"
DOMAIN_TYPES = ("Nat", "Int", "Real", "Rat")
TYPECLASSES = ("CommGroup", "Group", "Monoid", "Semigroup")
DOMAIN_OBJECT_MODEL_MARKERS: dict[str, tuple[str, ...]] = {
    "graph_theory": ("SimpleGraph", "Adj", "edge", "degree", "cycle", "Walk", "IsClique"),
    "topology": (
        "TopologicalSpace",
        "Continuous",
        "IsCompact",
        "CompactSpace",
        "IsClosed",
        "Set",
        "Filter",
    ),
    "probability": (
        "Measure",
        "IsProbabilityMeasure",
        "ProbabilityTheory",
        "PMF",
        "Kernel",
        "∀ᵐ",
        "ae",
        "SimpleSymmetricRandomWalk",
        "returnsInfinitelyOften",
        "Recurrent",
    ),
    "random_walk": (
        "Measure",
        "IsProbabilityMeasure",
        "ProbabilityTheory",
        "PMF",
        "Kernel",
        "∀ᵐ",
        "Fin",
        "Int",
        "SimpleSymmetricRandomWalk",
        "returnsInfinitelyOften",
        "Recurrent",
        "origin",
    ),
    "measure_theory": (
        "Measure",
        "Measurable",
        "MeasurableSet",
        "ENNReal",
        "lintegral",
        "∀ᵐ",
        "ae",
    ),
    "linear_algebra": ("LinearMap", "Module", "Matrix", "finrank", "Submodule", "Basis"),
    "group_theory": ("Group", "Monoid", "Subgroup", "MulEquiv", "MonoidHom", "⁻¹"),
    "abstract_algebra": (
        "Group",
        "Monoid",
        "Ring",
        "CommRing",
        "Module",
        "Ideal",
        "MulEquiv",
        "RingHom",
    ),
    "ring_theory": ("Ring", "CommRing", "Ideal", "Polynomial", "RingHom"),
    "analysis": ("Real", "Tendsto", "Continuous", "Filter", "Metric", "Normed"),
    "real_analysis": ("Real", "Tendsto", "Continuous", "Filter", "Metric", "Normed"),
}
FAKE_ABSTRACTION_HARD_DOMAINS = {
    "graph_theory",
    "lattice_theory",
    "linear_algebra",
    "measure_theory",
    "order_theory",
    "probability",
    "random_walk",
    "topology",
}
FAKE_PREDICATE_NAME_KEYWORDS = {
    "compact",
    "connected",
    "graph",
    "integrable",
    "markov",
    "measurable",
    "measure",
    "nullity",
    "probability",
    "random",
    "randomwalk",
    "rank",
    "recurrent",
    "recurrence",
    "transient",
    "walk",
}


@dataclass(frozen=True)
class SemanticDiagnosticsResult:
    score: float
    score_version: str
    extracted_features: JsonDict
    matched_concepts: list[str] = field(default_factory=list)
    grounded_context_summary: JsonDict = field(default_factory=dict)
    diagnostic_issues: list[JsonDict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> JsonDict:
        return asdict(self)


def run_semantic_diagnostics(
    normalized_intent: Mapping[str, Any],
    lean_code: str,
    existing_issues: list[Mapping[str, Any]] | None = None,
    mathlib_context: Mapping[str, Any] | None = None,
) -> SemanticDiagnosticsResult:
    features = _extract_features(normalized_intent, lean_code)
    context = _context_view(mathlib_context)
    grounded_context_summary = _grounded_context_summary(context)
    existing_categories = _existing_categories(existing_issues or [])
    issues: list[SemanticIssue] = []
    notes: list[str] = _string_list(grounded_context_summary.get("notes"))

    issues.extend(_domain_issues(features, lean_code, context))
    issues.extend(_quantifier_issues(features, lean_code))
    issues.extend(_typeclass_issues(features, context))
    issues.extend(_assumption_issues(features, lean_code, existing_categories, notes))
    issues.extend(_indexing_issues(features, lean_code, context))
    issues.extend(_surface_conclusion_issues(features, lean_code))
    issues.extend(_structured_conclusion_issues(normalized_intent, lean_code))
    issues.extend(_placeholder_conclusion_issues(normalized_intent, features, lean_code))
    issues.extend(_fake_abstraction_issues(normalized_intent, features, lean_code))
    issues.extend(_missing_domain_object_model_issues(normalized_intent, lean_code))
    issues.extend(_ambiguity_issues(normalized_intent, grounded_context_summary, notes))

    issues = _dedupe_issues(issues)
    matched_concepts = _matched_concepts(features, lean_code)
    score = _diagnostic_score(issues)
    return SemanticDiagnosticsResult(
        score=score,
        score_version=SCORE_VERSION,
        extracted_features=features,
        matched_concepts=matched_concepts,
        grounded_context_summary=grounded_context_summary,
        diagnostic_issues=[issue.to_dict() for issue in issues],
        warnings=_unique_messages(issue.message for issue in issues if issue.severity == "warning"),
        notes=_unique_messages(notes),
    )


def _extract_features(normalized_intent: Mapping[str, Any], lean_code: str) -> JsonDict:
    binders = extract_theorem_binders(lean_code)
    lean_statement = _lean_statement_surface(lean_code)
    lean_typeclasses = _lean_typeclasses_from_binders(binders)
    lean_domains_or_types = _ordered_unique(
        token
        for token in DOMAIN_TYPES
        if re.search(rf"\b{re.escape(token)}\b", lean_statement)
    )
    lean_terms = _ordered_unique(
        token
        for token, pattern in _operator_patterns().items()
        if re.search(pattern, lean_statement)
    )
    normalized_text = _normalized_text(normalized_intent)
    return {
        "lean_binders": [binder.to_dict() for binder in binders],
        "lean_typeclasses": lean_typeclasses,
        "lean_domains_or_types": lean_domains_or_types,
        "lean_operators_or_terms": lean_terms,
        "normalized_domains": _normalized_domains(normalized_intent, normalized_text),
        "normalized_variables": _normalized_variables(normalized_intent),
        "normalized_assumptions": _string_list(normalized_intent.get("assumptions")),
        "normalized_formal_choices": _string_list(normalized_intent.get("formal_choices")),
        "normalized_claim_terms": _normalized_claim_terms(normalized_intent, normalized_text),
        "normalized_modifier_attachments": _modifier_attachments(normalized_intent),
        "normalized_quantifier_contract": _normalized_quantifier_contract(
            normalized_intent
        ),
        "normalized_text": normalized_text,
    }


def _domain_issues(
    features: Mapping[str, Any],
    lean_code: str,
    context: Mapping[str, Any],
) -> list[SemanticIssue]:
    expected = [
        item
        for item in features.get("normalized_domains", [])
        if item in DOMAIN_TYPES
    ]
    actual = [
        item
        for item in features.get("lean_domains_or_types", [])
        if item in DOMAIN_TYPES
    ]
    if not expected:
        return []
    issues: list[SemanticIssue] = []
    for expected_type in expected:
        if expected_type in actual:
            continue
        other_actual = [item for item in actual if item != expected_type]
        if _positive_integer_count_nat_compatible(
            expected_type=expected_type,
            actual_types=other_actual,
            features=features,
            lean_code=lean_code,
        ):
            continue
        if _random_walk_lattice_int_modeled_by_zd(
            expected_type=expected_type,
            actual_types=other_actual,
            features=features,
            lean_code=lean_code,
        ):
            continue
        if _positive_odd_integer_summand_nat_compatible(
            expected_type=expected_type,
            actual_types=other_actual,
            features=features,
            lean_code=lean_code,
        ):
            continue
        if other_actual:
            evidence: JsonDict = {"expected": expected_type, "actual": other_actual}
            expected_context = _context_reference(context, expected_type)
            actual_context = _context_references(context, other_actual)
            if expected_context is not None:
                evidence["expected_context"] = expected_context
            if actual_context:
                evidence["actual_context"] = actual_context
            issues.append(
                SemanticIssue(
                    category="wrong_domain",
                    severity="fail",
                    source="diagnostics",
                    message="Lean domain differs from normalized intent.",
                    evidence=evidence,
                )
            )
    return issues


def _typeclass_issues(
    features: Mapping[str, Any],
    context: Mapping[str, Any],
) -> list[SemanticIssue]:
    expected = [
        item for item in features.get("normalized_domains", []) if item in TYPECLASSES
    ]
    actual = [
        item for item in features.get("lean_typeclasses", []) if item in TYPECLASSES
    ]
    issues: list[SemanticIssue] = []
    for actual_class in actual:
        matching_expected = _matching_typeclass(actual_class, expected)
        if matching_expected and _is_stronger_typeclass(actual_class, matching_expected):
            evidence: JsonDict = {"expected": matching_expected, "actual": actual_class}
            expected_context = _context_reference(context, matching_expected)
            actual_context = _context_reference(context, actual_class)
            if expected_context is not None:
                evidence["expected_context"] = expected_context
            if actual_context is not None:
                evidence["actual_context"] = actual_context
            issues.append(
                SemanticIssue(
                    category="stronger_statement",
                    severity="fail",
                    source="diagnostics",
                    message="Lean uses a stronger typeclass than normalized intent.",
                    evidence=evidence,
                )
            )
        weaker_expected = _weaker_than_expected_typeclass(actual_class, expected)
        if weaker_expected is not None:
            evidence = {"expected": weaker_expected, "actual": actual_class}
            expected_context = _context_reference(context, weaker_expected)
            actual_context = _context_reference(context, actual_class)
            if expected_context is not None:
                evidence["expected_context"] = expected_context
            if actual_context is not None:
                evidence["actual_context"] = actual_context
            issues.append(
                SemanticIssue(
                    category="weaker_statement",
                    severity="fail",
                    source="diagnostics",
                    message="Lean uses a weaker typeclass than normalized intent.",
                    evidence=evidence,
                )
            )
        if (
            actual_class == "Monoid"
            and "Group" in expected
            and "inverse" in _string_list(features.get("normalized_claim_terms"))
        ):
            evidence = {
                "expected": "Group",
                "expected_capability": "inverse",
                "actual": actual_class,
                "actual_capability": "no_inverse",
            }
            expected_context = _context_reference(context, "Group")
            actual_context = _context_reference(context, actual_class)
            if expected_context is not None:
                evidence["expected_context"] = expected_context
            if actual_context is not None:
                evidence["actual_context"] = actual_context
            issues.append(
                SemanticIssue(
                    category="wrong_object_model",
                    severity="fail",
                    source="diagnostics",
                    message="Lean object model lacks inverse structure required by the claim.",
                    evidence=evidence,
                )
            )
    return issues


def _quantifier_issues(features: Mapping[str, Any], lean_code: str) -> list[SemanticIssue]:
    text = str(features.get("normalized_text") or "").lower()
    statement = _lean_statement_surface(lean_code)
    quantifier_contract = features.get("normalized_quantifier_contract")
    contract_kind = (
        str(quantifier_contract.get("kind") or "")
        if isinstance(quantifier_contract, Mapping)
        else ""
    )
    reliable_contract = bool(
        isinstance(quantifier_contract, Mapping)
        and quantifier_contract.get("reliable")
    )
    candidate_outer_kind = _candidate_outer_quantifier(features, lean_code)
    if reliable_contract and contract_kind in {"exists", "forall"}:
        if candidate_outer_kind == contract_kind:
            return []
        return [
            SemanticIssue(
                category="wrong_quantifier",
                severity="fail",
                source="diagnostics",
                message=(
                    "Reliable structured quantifier contract conflicts with the "
                    "outer quantifier in the Lean theorem statement."
                ),
                evidence={
                    "expected": contract_kind,
                    "actual": candidate_outer_kind or "no_outer_quantifier",
                    "contract": dict(quantifier_contract),
                },
            )
        ]
    expects_exists = contract_kind == "exists" or bool(
        re.search(r"\bthere exists\b|\bexists\b|\bexistence\b|∃", text)
    )
    expects_universal = contract_kind == "forall" or bool(
        re.search(r"\bfor every\b|\bfor all\b|\bevery\b|\bany\b|∀", text)
    )
    lean_has_exists = bool(re.search(r"∃|\bExists\b|\bexists\b", statement))
    lean_has_binder_universal = bool(features.get("lean_binders"))
    issues: list[SemanticIssue] = []
    internal_probability_exists = _probability_internal_exists_is_modeled(
        features,
        statement,
    )
    if internal_probability_exists:
        expects_universal = False
    if expects_exists and not lean_has_exists:
        issues.append(
            SemanticIssue(
                category="wrong_quantifier",
                severity="warning",
                source="diagnostics",
                message="Normalized intent expects an existential statement but Lean surface has no existential quantifier.",
                evidence={
                    "expected": "exists",
                    "actual": "universal_binders" if lean_has_binder_universal else "no_exists",
                    "contract": dict(quantifier_contract)
                    if isinstance(quantifier_contract, Mapping)
                    else None,
                },
            )
        )
    if (
        expects_universal
        and lean_has_exists
        and not internal_probability_exists
        and not _universal_intent_allows_existential_conclusion(features, statement)
    ):
        issues.append(
            SemanticIssue(
                category="wrong_quantifier",
                severity="warning",
                source="diagnostics",
                message="Normalized intent expects a universal statement but Lean surface uses an existential quantifier.",
                evidence={
                    "expected": "forall",
                    "actual": "exists",
                    "contract": dict(quantifier_contract)
                    if isinstance(quantifier_contract, Mapping)
                    else None,
                },
            )
        )
    return issues


def _candidate_outer_quantifier(
    features: Mapping[str, Any],
    lean_code: str,
) -> str | None:
    if features.get("lean_binders"):
        return "forall"
    conclusion = _lean_top_level_conclusion_surface(lean_code)
    if re.match(r"^\s*\(*\s*(?:∃|Exists\b|exists\b)", conclusion):
        return "exists"
    if re.match(r"^\s*\(*\s*(?:∀|forall\b)", conclusion):
        return "forall"
    return None


def _lean_top_level_conclusion_surface(lean_code: str) -> str:
    statement = _lean_statement_surface(lean_code)
    marker = re.search(r"(?<![A-Za-z0-9_'])theorem(?![A-Za-z0-9_'])", statement)
    start = marker.end() if marker else 0
    stack: list[str] = []
    closing = {"(": ")", "{": "}", "[": "]"}
    for index in range(start, len(statement)):
        char = statement[index]
        if char in closing:
            stack.append(closing[char])
        elif stack and char == stack[-1]:
            stack.pop()
        elif char == ":" and not stack:
            return statement[index + 1 :].strip()
    return ""


def _universal_intent_allows_existential_conclusion(
    features: Mapping[str, Any],
    lean_code: str,
) -> bool:
    """Accept forall-object theorems whose conclusion asserts a witness exists.

    Many theorem statements have the form "for every object satisfying H, there
    exists a witness/structure". The earlier surface check treated the
    existential witness as contradicting words like "every", which made
    semantically plausible Lean statements look like wrong-quantifier drift.
    """

    text = str(features.get("normalized_text") or "").lower()
    if re.search(r"\bthere exists\b|\bexists\b|\bexistence\b|∃", text):
        return True
    if not features.get("lean_binders"):
        return False
    statement = _lean_statement_surface(lean_code)
    if "∃" not in statement and not re.search(r"\bExists\b|\bexists\b", statement):
        return False
    existential_surface = bool(
        re.search(
            r"\b(?:has|have|contains?|contain|admits?|admit|possesses?|possess|"
            r"includes?|include)\s+(?:a|an|some|at\s+least\s+one)\b",
            text,
        )
        or re.search(r"\bthere\s+is\s+(?:a|an|some)\b", text)
        or re.search(r"\bnonempty\b|\bnon-empty\b", text)
    )
    if not existential_surface:
        return False
    return bool(
        "->" in statement
        or "→" in statement
        or re.search(r"∀\s+[A-Za-z_]", statement)
        or re.search(r"\([^)]*:\s*[^)]*\)", statement)
    )


def _assumption_issues(
    features: Mapping[str, Any],
    lean_code: str,
    existing_categories: set[str],
    notes: list[str],
) -> list[SemanticIssue]:
    assumptions = _string_list(features.get("normalized_assumptions"))
    modifier_attachments = _string_list(features.get("normalized_modifier_attachments"))
    issues: list[SemanticIssue] = []
    checked_positive_variables: set[str] = set()
    for assumption in assumptions:
        if _mentions_positive_assumption(assumption) and not _lean_has_positive_assumption(
            lean_code
        ):
            issues.append(
                SemanticIssue(
                    category="missing_assumption",
                    severity="fail",
                    source="diagnostics",
                    message="Positive assumption is not visible in Lean.",
                    evidence={"expected": assumption, "actual": None},
                )
            )

    for variable_name in _explicit_positive_claim_variables(features):
        if variable_name in checked_positive_variables:
            continue
        checked_positive_variables.add(variable_name)
        if _lean_has_positive_assumption_for_var(lean_code, variable_name):
            continue
        issues.append(
            SemanticIssue(
                category="missing_assumption",
                severity="fail",
                source="diagnostics",
                message="An explicit positive-variable condition is missing from Lean.",
                evidence={
                    "code": "explicit_positive_variable_missing",
                    "variable": variable_name,
                },
            )
        )

    if "positive_odd_integers" in modifier_attachments:
        notes.append(
            "The positive modifier is attached to odd integers, not to the count variable n."
        )
    if "extra_assumption" in existing_categories:
        notes.append("Existing hidden-assumption gate already recorded an extra assumption.")
    return issues


def _explicit_positive_claim_variables(features: Mapping[str, Any]) -> list[str]:
    if "positive_odd_integers" in _string_list(
        features.get("normalized_modifier_attachments")
    ):
        return []
    text = str(features.get("normalized_text") or "")
    normalized_names = {
        str(item.get("name") or "")
        for item in features.get("normalized_variables", [])
        if isinstance(item, Mapping) and item.get("name")
    }
    if not normalized_names:
        return []
    variables: list[str] = []
    patterns = (
        r"\bpositive\s+(?:natural\s+number|integer|int)\s+([A-Za-z_][A-Za-z0-9_']*)\b",
        r"\bpositive\s+([A-Za-z_][A-Za-z0-9_']*)\b",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            variable = match.group(1)
            if variable in normalized_names and variable not in variables:
                variables.append(variable)
    return variables


def _indexing_issues(
    features: Mapping[str, Any],
    lean_code: str,
    context: Mapping[str, Any],
) -> list[SemanticIssue]:
    text = str(features.get("normalized_text") or "").lower()
    expects_range_n = bool(
        "finset.range n" in text
        or "zero-based" in text
        or re.search(r"\bfirst\s+[A-Za-z_][A-Za-z0-9_']*\b", text)
    )
    if not expects_range_n:
        return []
    off_by_one_match = re.search(
        r"Finset\.range\s*\(\s*(?P<variable>[A-Za-z_][A-Za-z0-9_']*)\s*\+\s*1\s*\)",
        lean_code,
    ) or re.search(
        r"Finset\.range\s*\(\s*1\s*\+\s*(?P<variable>[A-Za-z_][A-Za-z0-9_']*)\s*\)",
        lean_code,
    )
    if off_by_one_match:
        variable = off_by_one_match.group("variable")
        evidence: JsonDict = {
            "expected": f"Finset.range {variable}",
            "actual": f"Finset.range ({variable} + 1)",
        }
        range_context = _context_reference(context, "Finset.range")
        if range_context is not None:
            evidence["mathlib_context"] = range_context
        return [
            SemanticIssue(
                category="off_by_one",
                severity="fail",
                source="diagnostics",
                message="Lean range appears off by one.",
                evidence=evidence,
            )
        ]
    return []


def _surface_conclusion_issues(features: Mapping[str, Any], lean_code: str) -> list[SemanticIssue]:
    issues: list[SemanticIssue] = []
    claim_terms = set(_string_list(features.get("normalized_claim_terms")))
    lean_terms = set(_string_list(features.get("lean_operators_or_terms")))
    probability_mode = _probability_semantic_mode(features)
    for term, lean_aliases in {
        "sum": {"sum", "Finset.range"},
        "square": {"pow", "^"},
        "inverse": {"inverse"},
        "identity": {"identity"},
        "odd": {"odd_shape"},
    }.items():
        if term not in claim_terms:
            continue
        if probability_mode and term == "sum" and _probability_sum_intent_is_modeled(
            features,
            lean_code,
        ):
            continue
        if not lean_terms.intersection(lean_aliases):
            issues.append(
                SemanticIssue(
                    category="wrong_conclusion",
                    severity="warning",
                    source="diagnostics",
                    message="Lean surface is missing an expected claim term.",
                    evidence={"expected_term": term, "lean_terms": sorted(lean_terms)},
                )
            )
    if "sum" in claim_terms and "product" in lean_terms:
        issues.append(
            SemanticIssue(
                category="wrong_conclusion",
                severity="fail",
                source="diagnostics",
                message="Lean surface uses product where the normalized claim expects a sum.",
                evidence={
                    "expected_operator": "sum",
                    "actual_operator": "product",
                    "lean_terms": sorted(lean_terms),
                },
            )
        )
    return issues


def _structured_conclusion_issues(
    normalized_intent: Mapping[str, Any],
    lean_code: str,
) -> list[SemanticIssue]:
    issues: list[SemanticIssue] = []
    conclusion = _lean_conclusion_surface(lean_code)
    actual_equality = _split_top_level_equality(conclusion)
    expected_equality = _split_top_level_equality(
        str(normalized_intent.get("claim") or "")
    )
    if actual_equality is not None:
        expected_signature = _expected_polynomial_rhs_signature(
            normalized_intent,
            expected_equality,
        )
        actual_signature = _polynomial_signature(actual_equality[1])
        if (
            expected_signature is not None
            and actual_signature is not None
            and expected_signature != actual_signature
        ):
            issues.append(
                SemanticIssue(
                    category="wrong_conclusion",
                    severity="fail",
                    source="diagnostics",
                    message="Lean equality has a different polynomial right-hand side.",
                    evidence={
                        "code": "symbolic_equality_rhs_mismatch",
                        "expected_signature": list(expected_signature),
                        "actual_signature": list(actual_signature),
                    },
                )
            )

    expected_element = _expected_aggregate_element_expression(normalized_intent)
    actual_element = _lean_aggregate_element_expression(lean_code)
    if expected_element is not None and actual_element is not None:
        expected_signature = _polynomial_signature(expected_element)
        actual_signature = _polynomial_signature(actual_element)
        if (
            expected_signature is not None
            and actual_signature is not None
            and expected_signature != actual_signature
        ):
            issues.append(
                SemanticIssue(
                    category="wrong_object_model",
                    severity="fail",
                    source="diagnostics",
                    message="Lean finite aggregate uses a different element expression.",
                    evidence={
                        "code": "aggregate_element_expression_mismatch",
                        "expected_signature": list(expected_signature),
                        "actual_signature": list(actual_signature),
                    },
                )
            )

    issues.extend(_extra_element_binder_issues(normalized_intent, lean_code))
    return issues


def _expected_polynomial_rhs_signature(
    normalized_intent: Mapping[str, Any],
    expected_equality: tuple[str, str] | None,
) -> tuple[tuple[int, int], ...] | None:
    if expected_equality is not None:
        symbolic = _polynomial_signature(expected_equality[1])
        if symbolic is not None:
            return symbolic

    text_parts = [str(normalized_intent.get("claim") or "")]
    semantic_ir = normalized_intent.get("semantic_ir") or normalized_intent.get(
        "expected_ir"
    )
    if isinstance(semantic_ir, Mapping):
        conclusion = semantic_ir.get("conclusion")
        if isinstance(conclusion, Mapping):
            text_parts.append(str(conclusion.get("statement") or ""))
        elif isinstance(conclusion, str):
            text_parts.append(conclusion)
    text = " ".join(text_parts).casefold()
    squared = re.search(
        r"\b(?:is|equals?)\s+(?P<variable>[a-z][a-z0-9_']*)\s+squared\b",
        text,
    ) or re.search(
        r"\b(?:the\s+)?square\s+of\s+(?P<variable>[a-z][a-z0-9_']*)\b",
        text,
    )
    if squared is None:
        return None
    return ((2, 1),)


def _split_top_level_equality(expression: str) -> tuple[str, str] | None:
    stack: list[str] = []
    opening = {"(": ")", "[": "]", "{": "}"}
    closing = set(opening.values())
    for index, char in enumerate(expression):
        if char in opening:
            stack.append(opening[char])
            continue
        if char in closing:
            if stack and stack[-1] == char:
                stack.pop()
            continue
        if char != "=" or stack:
            continue
        before = expression[index - 1] if index else ""
        after = expression[index + 1] if index + 1 < len(expression) else ""
        if before in {":", "<", ">", "!", "="} or after in {">", "="}:
            continue
        left = expression[:index].strip()
        right = expression[index + 1 :].strip()
        if left and right:
            return left, right
    return None


def _polynomial_signature(expression: str) -> tuple[tuple[int, int], ...] | None:
    source = re.sub(r"\s+", "", str(expression or "")).replace("^", "**")
    if not source or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_']*|[A-Za-z0-9_+'*()\-]+", source):
        return None
    try:
        node = ast.parse(source, mode="eval").body
    except (SyntaxError, ValueError):
        return None

    names = {item.id for item in ast.walk(node) if isinstance(item, ast.Name)}
    if len(names) > 1:
        return None
    polynomial = _polynomial_from_ast(node)
    if polynomial is None:
        return None
    return tuple(sorted((degree, coefficient) for degree, coefficient in polynomial.items() if coefficient))


def _polynomial_from_ast(node: ast.AST) -> dict[int, int] | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return {0: int(node.value)}
    if isinstance(node, ast.Name):
        return {1: 1}
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _polynomial_from_ast(node.operand)
        if value is None:
            return None
        sign = -1 if isinstance(node.op, ast.USub) else 1
        return {degree: sign * coefficient for degree, coefficient in value.items()}
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        left = _polynomial_from_ast(node.left)
        right = _polynomial_from_ast(node.right)
        if left is None or right is None:
            return None
        sign = -1 if isinstance(node.op, ast.Sub) else 1
        result = dict(left)
        for degree, coefficient in right.items():
            result[degree] = result.get(degree, 0) + sign * coefficient
        return result
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        left = _polynomial_from_ast(node.left)
        right = _polynomial_from_ast(node.right)
        if left is None or right is None:
            return None
        result: dict[int, int] = {}
        for left_degree, left_coefficient in left.items():
            for right_degree, right_coefficient in right.items():
                degree = left_degree + right_degree
                result[degree] = (
                    result.get(degree, 0) + left_coefficient * right_coefficient
                )
        return result
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
        if not isinstance(node.right, ast.Constant) or not isinstance(node.right.value, int):
            return None
        exponent = int(node.right.value)
        if exponent < 0 or exponent > 6:
            return None
        base = _polynomial_from_ast(node.left)
        if base is None:
            return None
        result = {0: 1}
        for _ in range(exponent):
            product: dict[int, int] = {}
            for left_degree, left_coefficient in result.items():
                for right_degree, right_coefficient in base.items():
                    degree = left_degree + right_degree
                    product[degree] = (
                        product.get(degree, 0)
                        + left_coefficient * right_coefficient
                    )
            result = product
        return result
    return None


def _expected_aggregate_element_expression(
    normalized_intent: Mapping[str, Any],
) -> str | None:
    claim = str(normalized_intent.get("claim") or "")
    symbolic = re.search(
        r"\bsum_\{[^}]*\}\^\{[^}]*\}\s*\((?P<expression>[^()]*)\)",
        claim,
        re.IGNORECASE,
    )
    if symbolic:
        return symbolic.group("expression").strip()
    if re.search(
        r"\bfirst\s+[A-Za-z_][A-Za-z0-9_']*\s+(?:positive\s+)?odd\s+"
        r"(?:numbers?|integers?)\b",
        claim,
        re.IGNORECASE,
    ):
        return "2*k+1"
    for choice in _string_list(normalized_intent.get("formal_choices")):
        match = re.search(
            r"\b(?:kth|term)\b[^.;\n]{0,100}?\bis\s+(?P<expression>[^.;\n]+)",
            choice,
            re.IGNORECASE,
        )
        if match:
            return match.group("expression").strip()
    return None


def _lean_aggregate_element_expression(lean_code: str) -> str | None:
    statement = _lean_statement_surface(lean_code)
    match = re.search(
        r"\.(?:sum|prod)\s*\(\s*fun\s+[A-Za-z_][A-Za-z0-9_']*\s*=>\s*(?P<expression>[^()\n]+?)\s*\)",
        statement,
    )
    return match.group("expression").strip() if match else None


def _extra_element_binder_issues(
    normalized_intent: Mapping[str, Any],
    lean_code: str,
) -> list[SemanticIssue]:
    expected_by_type: dict[str, int] = {}
    for variable in _normalized_variables(normalized_intent):
        type_expr = re.sub(r"\s+", " ", str(variable.get("type") or "")).strip()
        role = str(variable.get("role") or "").lower()
        if not type_expr or type_expr in {"Type", "Type*", "Group"}:
            continue
        if any(marker in role for marker in ("object", "group", "space", "type")):
            continue
        expected_by_type[type_expr] = expected_by_type.get(type_expr, 0) + 1
    if not expected_by_type:
        return []

    actual_names_by_type: dict[str, list[str]] = {}
    for binder in extract_theorem_binders(lean_code):
        type_expr = re.sub(r"\s+", " ", str(binder.type_expr or "")).strip()
        if binder.bracket not in {"()", "{}"} or type_expr not in expected_by_type:
            continue
        actual_names_by_type.setdefault(type_expr, []).extend(binder.names)

    conclusion = _lean_conclusion_surface(lean_code)
    extras: list[JsonDict] = []
    for type_expr, names in actual_names_by_type.items():
        expected_count = expected_by_type[type_expr]
        if len(names) <= expected_count:
            continue
        used_names = [
            name
            for name in names
            if re.search(rf"\b{re.escape(name)}\b", conclusion)
        ]
        if len(used_names) > expected_count:
            extras.append(
                {
                    "type": type_expr,
                    "expected_count": expected_count,
                    "actual_names_in_conclusion": used_names,
                }
            )
    if not extras:
        return []
    return [
        SemanticIssue(
            category="wrong_conclusion",
            severity="fail" if _normalized_structure_is_reliable(normalized_intent) else "warning",
            source="diagnostics",
            message="Lean conclusion depends on extra element binders absent from normalized intent.",
            evidence={"code": "extra_conclusion_element_binder", "extras": extras},
        )
    ]


def _probability_semantic_mode(features: Mapping[str, Any]) -> bool:
    text = str(features.get("normalized_text") or "").lower()
    return any(
        marker in text
        for marker in (
            "probability",
            "probability_ir",
            "random walk",
            "stochastic process",
            "expectation",
            "markov chain",
            "hitting time",
            "borel",
            "recurrence",
            "recurrent",
            "recurrently",
            "returns to the origin",
            "infinitely many returns",
            "transient",
        )
    )


def _probability_sum_intent_is_modeled(
    features: Mapping[str, Any],
    lean_code: str,
) -> bool:
    text = str(features.get("normalized_text") or "").lower()
    statement = _lean_statement_surface(lean_code)
    if "+" in statement:
        return True
    if "sum of the probabilities" in text and (
        "Summable" in statement or "summable" in statement or "A n" in statement
    ):
        return True
    return False


def _probability_internal_exists_is_modeled(
    features: Mapping[str, Any],
    lean_code: str,
) -> bool:
    if not _probability_semantic_mode(features):
        return False
    text = str(features.get("normalized_text") or "").lower()
    claim_text = _probability_claim_text(features)
    statement = _lean_statement_surface(lean_code)
    if "∃" not in statement and "exists" not in statement.lower():
        return False
    if (
        "transient" in claim_text
        and "∀ᵐ" in statement
        and "∃" in statement
        and re.search(r"∀\s+n\b", statement) is not None
    ):
        return True
    if (
        any(marker in claim_text for marker in ("recurrent", "recurrence", "returns to the origin"))
        and "∀ᵐ" in statement
        and "∃" in statement
        and ("origin" in statement or "= 0" in statement)
    ):
        return True
    if (
        ("borel" in claim_text or "infinitely many" in claim_text)
        and "∀" in statement
        and "∃" in statement
        and "A n" in statement
    ):
        return True
    if any(marker in claim_text for marker in ("hitting time", "first time")):
        return "X" in statement and "∈" in statement and ("<" in statement or "≤" in statement)
    return False


def _probability_claim_text(features: Mapping[str, Any]) -> str:
    text = str(features.get("normalized_text") or "").lower()
    marker = "benchmark normalizer uses"
    if marker in text:
        text = text.split(marker, 1)[0]
    marker = "missing_api:"
    if marker in text:
        text = text.split(marker, 1)[0]
    return text


def _placeholder_conclusion_issues(
    normalized_intent: Mapping[str, Any],
    features: Mapping[str, Any],
    lean_code: str,
) -> list[SemanticIssue]:
    conclusion = _lean_conclusion_surface(lean_code)
    if not re.fullmatch(r"\(?\s*(?:True|False)\s*\)?", conclusion):
        return []
    if _intent_explicitly_allows_truth_placeholder(normalized_intent, features):
        return []
    evidence = {
        "lean_conclusion": conclusion,
        "domain_tags": _semantic_domain_tags(normalized_intent),
        "expected_concepts": sorted(_expected_hard_concepts(normalized_intent, features))[:16],
    }
    return [
        SemanticIssue(
            category="erased_core_mathematical_content",
            severity="fail",
            source="diagnostics",
            message="Lean theorem conclusion is a True/False placeholder.",
            evidence=evidence,
        ),
        SemanticIssue(
            category="wrong_conclusion",
            severity="fail",
            source="diagnostics",
            message="Lean theorem conclusion does not preserve the mathematical claim.",
            evidence=evidence,
        ),
    ]


def _intent_explicitly_allows_truth_placeholder(
    normalized_intent: Mapping[str, Any],
    features: Mapping[str, Any],
) -> bool:
    text = f"{_normalized_text(normalized_intent)} {features.get('normalized_text') or ''}".lower()
    return bool(
        re.search(r"\b(?:true|false)\s+(?:proposition|statement|claim)\b", text)
        or re.search(r"\bproposition\s+(?:is\s+)?(?:true|false)\b", text)
        or re.search(r"\btruth\s+value\b", text)
    )


def _fake_abstraction_issues(
    normalized_intent: Mapping[str, Any],
    features: Mapping[str, Any],
    lean_code: str,
) -> list[SemanticIssue]:
    if not _hard_domain_fake_abstraction_applies(normalized_intent, features):
        return []
    if _intent_explicitly_allows_abstract_predicates(normalized_intent):
        return []

    statement = _lean_statement_surface(lean_code)
    suspicious: list[JsonDict] = []
    expected_concepts = _expected_hard_concepts(normalized_intent, features)
    for binder in extract_theorem_binders(lean_code):
        type_expr = binder.type_expr or ""
        if binder.bracket != "()" or not binder.names:
            continue
        if not _binder_type_is_predicate_parameter(type_expr):
            continue
        for name in binder.names:
            if not _is_suspicious_predicate_parameter(
                name=name,
                type_expr=type_expr,
                statement=statement,
                expected_concepts=expected_concepts,
            ):
                continue
            suspicious.append(
                {
                    "name": name,
                    "type": type_expr,
                    "binder": binder.raw,
                    "used_in_statement": _name_occurs_in_statement(name, statement),
                }
            )

    if not suspicious:
        return []

    evidence = {
        "predicate_parameters": suspicious,
        "domain_tags": _semantic_domain_tags(normalized_intent),
        "expected_concepts": sorted(expected_concepts)[:16],
    }
    return [
        SemanticIssue(
            category="fake_uninterpreted_predicate",
            severity="fail",
            source="diagnostics",
            message=(
                "Lean candidate introduces arbitrary predicate parameters for "
                "core hard-domain concepts."
            ),
            evidence=evidence,
        ),
        SemanticIssue(
            category="erased_core_mathematical_content",
            severity="fail",
            source="diagnostics",
            message=(
                "Core theorem content appears erased behind uninterpreted "
                "predicate parameters."
            ),
            evidence=evidence,
        ),
        SemanticIssue(
            category="schematic_hard_domain_formalization",
            severity="fail",
            source="diagnostics",
            message=(
                "Hard-domain statement is schematic rather than grounded in "
                "Mathlib structures or retrieved context."
            ),
            evidence=evidence,
        ),
    ]


def _missing_domain_object_model_issues(
    normalized_intent: Mapping[str, Any],
    lean_code: str,
) -> list[SemanticIssue]:
    domain_tags = set(_semantic_domain_tags(normalized_intent))
    if not domain_tags:
        return []
    statement = _lean_statement_surface(lean_code)
    missing: list[JsonDict] = []
    for tag in sorted(domain_tags):
        markers = DOMAIN_OBJECT_MODEL_MARKERS.get(tag)
        if not markers:
            continue
        if any(marker in statement for marker in markers):
            continue
        if (
            tag == "measure_theory"
            and domain_tags & {"probability", "random_walk"}
            and any(
                marker in statement
                for marker in (
                    "SimpleSymmetricRandomWalk",
                    "returnsInfinitelyOften",
                    "Recurrent",
                )
            )
        ):
            continue
        missing.append({"domain": tag, "expected_markers": list(markers)[:10]})
    if not missing:
        return []
    evidence = {
        "domain_tags": sorted(domain_tags),
        "missing_models": missing,
        "lean_statement": statement[:500],
    }
    return [
        SemanticIssue(
            category="wrong_domain",
            severity="warning",
            source="diagnostics",
            message="Lean statement lacks the object model expected for the normalized domain.",
            evidence=evidence,
        ),
        SemanticIssue(
            category="erased_core_mathematical_content",
            severity="warning",
            source="diagnostics",
            message="Core domain content appears absent from the Lean statement.",
            evidence=evidence,
        ),
    ]


def _hard_domain_fake_abstraction_applies(
    normalized_intent: Mapping[str, Any],
    features: Mapping[str, Any],
) -> bool:
    domain_tags = set(_semantic_domain_tags(normalized_intent))
    if domain_tags & FAKE_ABSTRACTION_HARD_DOMAINS:
        return True
    text = str(features.get("normalized_text") or "").lower()
    return any(
        marker in text
        for marker in (
            "compact",
            "connected",
            "graph",
            "integrable",
            "linear algebra",
            "markov",
            "measurable",
            "measure",
            "probability",
            "random walk",
            "rank-nullity",
            "rank nullity",
            "recurrent",
            "topological",
        )
    )


def _semantic_domain_tags(normalized_intent: Mapping[str, Any]) -> list[str]:
    tags: list[str] = []
    domain = normalized_intent.get("domain")
    if isinstance(domain, str) and domain:
        tags.append(domain)
    semantic_ir = normalized_intent.get("semantic_ir") or normalized_intent.get("expected_ir")
    if isinstance(semantic_ir, Mapping):
        raw_tags = semantic_ir.get("domain_tags")
        if isinstance(raw_tags, list):
            tags.extend(str(item) for item in raw_tags if str(item).strip())
    return _ordered_unique(tags)


def _intent_explicitly_allows_abstract_predicates(
    normalized_intent: Mapping[str, Any],
) -> bool:
    text = _normalized_text(normalized_intent).lower()
    semantic_ir = normalized_intent.get("semantic_ir") or normalized_intent.get("expected_ir")
    if isinstance(semantic_ir, Mapping):
        text = f"{text} {semantic_ir}".lower()
    return bool(
        re.search(r"\b(?:abstract|arbitrary|uninterpreted)\s+predicate\b", text)
        or re.search(r"\bpredicate\s+parameter\b", text)
        or re.search(r"\bfor\s+(?:every|any|all)\s+predicate\b", text)
        or re.search(r"\b[pq]\s*:\s*[^,\n;]+(?:->|→)\s*prop\b", text)
    )


def _binder_type_is_predicate_parameter(type_expr: str) -> bool:
    return bool(re.search(r"(?:->|→)\s*Prop\b\s*$", type_expr.strip()))


def _is_suspicious_predicate_parameter(
    *,
    name: str,
    type_expr: str,
    statement: str,
    expected_concepts: set[str],
) -> bool:
    words = set(_identifier_words(name))
    lowered = name.lower()
    contains_core_keyword = bool(words & FAKE_PREDICATE_NAME_KEYWORDS) or any(
        keyword in lowered for keyword in FAKE_PREDICATE_NAME_KEYWORDS
    )
    starts_like_predicate = bool(re.match(r"^(?:Is|Has)[A-Z_]", name))
    if contains_core_keyword and _name_occurs_in_statement(name, statement):
        return True
    if starts_like_predicate and contains_core_keyword:
        return True
    if starts_like_predicate and expected_concepts and _name_occurs_in_statement(name, statement):
        return True
    type_words = set(_identifier_words(type_expr))
    return bool(
        contains_core_keyword
        or (
            starts_like_predicate
            and bool(type_words & (expected_concepts | FAKE_PREDICATE_NAME_KEYWORDS))
        )
    )


def _expected_hard_concepts(
    normalized_intent: Mapping[str, Any],
    features: Mapping[str, Any],
) -> set[str]:
    text_parts = [
        str(features.get("normalized_text") or ""),
        " ".join(_semantic_domain_tags(normalized_intent)),
    ]
    semantic_ir = normalized_intent.get("semantic_ir") or normalized_intent.get("expected_ir")
    if isinstance(semantic_ir, Mapping):
        for key in ("theorem_id", "canonical_statement", "theorem_family"):
            value = semantic_ir.get(key)
            if isinstance(value, str):
                text_parts.append(value)
        for key in ("variables", "assumptions", "ambiguity_notes", "target_lean_shape_hints"):
            value = semantic_ir.get(key)
            if isinstance(value, list):
                text_parts.extend(str(item) for item in value)
        conclusion = semantic_ir.get("conclusion")
        if isinstance(conclusion, Mapping):
            text_parts.extend(str(item) for item in conclusion.values())
        hints = semantic_ir.get("mathlib_hints")
        if isinstance(hints, Mapping):
            text_parts.extend(str(item) for item in hints.values())
        probability_ir = semantic_ir.get("probability_ir")
        if isinstance(probability_ir, Mapping):
            text_parts.extend(str(item) for item in probability_ir.values())
    return set(_identifier_words(" ".join(text_parts)))


def _identifier_words(text: str) -> list[str]:
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text))
    return [
        token.lower()
        for token in re.findall(r"[A-Za-z][A-Za-z0-9]*", spaced.replace("_", " "))
        if len(token) > 2
    ]


def _name_occurs_in_statement(name: str, statement: str) -> bool:
    return bool(re.search(rf"\b{re.escape(name)}\b", statement))


def _ambiguity_issues(
    normalized_intent: Mapping[str, Any],
    grounded_context_summary: Mapping[str, Any],
    notes: list[str],
) -> list[SemanticIssue]:
    ambiguities = _string_list(normalized_intent.get("ambiguities"))
    if not ambiguities:
        return []
    context_symbols = _string_list(grounded_context_summary.get("used_context_symbols"))
    evidence: Any = ambiguities
    if context_symbols:
        evidence = {
            "ambiguities": ambiguities,
            "context_symbols": context_symbols[:5],
        }
        notes.append(
            "Ambiguous normalized intent has resolved Mathlib context symbols: "
            + ", ".join(context_symbols[:5])
            + "."
        )
    return [
        SemanticIssue(
            category="ambiguous_original",
            severity="warning",
            source="diagnostics",
            message="Normalized intent has unresolved ambiguity.",
            evidence=evidence,
        )
    ]


def _lean_typeclasses_from_binders(binders: Any) -> list[str]:
    classes: list[str] = []
    for binder in binders:
        type_expr = getattr(binder, "type_expr", None) or ""
        for item in TYPECLASSES:
            if re.search(rf"\b{item}\b", type_expr) and item not in classes:
                classes.append(item)
    return classes


def _lean_statement_surface(lean_code: str) -> str:
    marker = re.search(r"(?<![A-Za-z0-9_'])theorem(?![A-Za-z0-9_'])", lean_code)
    if not marker:
        return lean_code
    body_marker = lean_code.find(":=", marker.end())
    return lean_code[marker.start() :] if body_marker == -1 else lean_code[marker.start() : body_marker]


def _lean_conclusion_surface(lean_code: str) -> str:
    statement = _lean_statement_surface(lean_code)
    if ":" not in statement:
        return ""
    return re.sub(r"\s+", " ", statement.rsplit(":", 1)[-1]).strip()


def _positive_integer_count_nat_compatible(
    *,
    expected_type: str,
    actual_types: list[str],
    features: Mapping[str, Any],
    lean_code: str,
) -> bool:
    """Accept Nat as the Lean carrier for a positive-integer finite count.

    This is intentionally narrow: a general Int theorem formalized over Nat is
    still wrong-domain drift. The compatibility only applies when normalized
    intent uses a positive integer as a count/index for a first-n finite sum,
    and the Lean statement exposes the Nat range plus the positivity premise.
    """

    if expected_type != "Int":
        return False
    if "Nat" not in actual_types:
        return False
    if any(item in actual_types for item in ("Real", "Rat")):
        return False
    count_variable = _positive_integer_count_variable(features)
    if count_variable is None:
        return False
    if not _normalized_has_finite_count_sum_context(features, count_variable):
        return False
    if not _lean_has_nat_count_range_sum(lean_code, count_variable):
        return False
    return _lean_has_positive_assumption_for_var(lean_code, count_variable)


def _random_walk_lattice_int_modeled_by_zd(
    *,
    expected_type: str,
    actual_types: list[str],
    features: Mapping[str, Any],
    lean_code: str,
) -> bool:
    if expected_type != "Int":
        return False
    if "Nat" not in actual_types:
        return False
    text = str(features.get("normalized_text") or "").lower()
    if not (
        "random walk" in text
        or "random_walk" in text
        or "integer lattice" in text
        or "z^d" in text
    ):
        return False
    return bool(
        re.search(r"\babbrev\s+Zd\s*\(\s*d\s*:\s*Nat\s*\)\s*:=\s*Fin\s+d\s*->\s*Int", lean_code)
        and re.search(r"\bX\s*:\s*Nat\s*->\s*[A-Za-z_][A-Za-z0-9_']*\s*->\s*Zd\s+d\b", lean_code)
    )


def _positive_odd_integer_summand_nat_compatible(
    *,
    expected_type: str,
    actual_types: list[str],
    features: Mapping[str, Any],
    lean_code: str,
) -> bool:
    """Accept Nat/Finset.range for first-n positive odd integer sums.

    The word "integer" describes the summands in this idiom, not a requirement
    that the count variable or finite range carrier be modeled over Int.
    """

    if expected_type != "Int":
        return False
    if "Nat" not in actual_types:
        return False
    if any(item in actual_types for item in ("Real", "Rat")):
        return False
    text = str(features.get("normalized_text") or "").lower()
    claim_terms = set(_string_list(features.get("normalized_claim_terms")))
    has_sum_intent = "sum" in claim_terms or re.search(r"\bsum(?:\b|_|\{)|∑", text)
    if not has_sum_intent:
        return False
    if not re.search(r"\b(?:positive\s+)?odd\s+integers?\b", text):
        return False
    statement = _lean_statement_surface(lean_code)
    return bool(
        re.search(r"\(\s*n\s*:\s*Nat\s*\)", statement)
        and re.search(r"\bFinset\.range\s+n\b", statement)
        and re.search(r"\.sum|\bFinset\.sum\b", statement)
        and re.search(r"2\s*\*\s*[A-Za-z_][A-Za-z0-9_']*\s*\+\s*1", statement)
    )


def _positive_integer_count_variable(features: Mapping[str, Any]) -> str | None:
    normalized_text = str(features.get("normalized_text") or "")
    assumption_choice_text = " ".join(
        [
            *_string_list(features.get("normalized_assumptions")),
            *_string_list(features.get("normalized_formal_choices")),
        ]
    )
    for variable in features.get("normalized_variables", []):
        if not isinstance(variable, Mapping):
            continue
        name = str(variable.get("name") or "")
        type_expr = str(variable.get("type") or "")
        role = str(variable.get("role") or "")
        if not name:
            continue
        if not _has_positive_integer_count_evidence(
            name=name,
            type_expr=type_expr,
            evidence_text=assumption_choice_text,
        ):
            continue
        if not _looks_like_count_role(role, normalized_text, name):
            continue
        return name
    if _has_positive_integer_count_evidence(
        name="n",
        type_expr="",
        evidence_text=assumption_choice_text,
    ) and _looks_like_count_role("", normalized_text, "n"):
        return "n"
    return None


def _has_positive_integer_count_evidence(
    *,
    name: str,
    type_expr: str,
    evidence_text: str,
) -> bool:
    if _mentions_positive_integer_type(type_expr):
        return True
    if _mentions_positive_integer_for_var(evidence_text, name):
        return True
    return _mentions_integer_type(type_expr) and _mentions_positive_var(evidence_text, name)


def _mentions_positive_integer_type(text: str) -> bool:
    lowered = text.lower()
    return bool(
        re.search(r"\bpositive\s+(?:integer|integers|int)\b", lowered)
        or re.search(r"\b(?:integer|int)\b[^.;,\n]{0,40}\bpositive\b", lowered)
    )


def _mentions_integer_type(text: str) -> bool:
    return bool(re.search(r"\b(?:Int|integer|integers)\b", text, re.IGNORECASE))


def _mentions_positive_var(text: str, variable_name: str) -> bool:
    lowered = text.lower()
    name = re.escape(variable_name.lower())
    return bool(
        re.search(rf"\b{name}\b[^.;,\n]{{0,40}}\bpositive\b", lowered)
        or re.search(rf"\bpositive\b[^.;,\n]{{0,40}}\b{name}\b", lowered)
        or re.search(rf"\b0\s*<\s*{name}\b", lowered)
        or re.search(rf"\b{name}\s*>\s*0\b", lowered)
    )


def _mentions_positive_integer_for_var(text: str, variable_name: str) -> bool:
    lowered = text.lower()
    name = re.escape(variable_name.lower())
    return bool(
        re.search(
            rf"\b{name}\b[^.;,\n]{{0,40}}\bpositive\s+(?:integer|int)\b",
            lowered,
        )
        or re.search(
            rf"\bpositive\s+(?:integer|int)\b[^.;,\n]{{0,40}}\b{name}\b",
            lowered,
        )
        or re.search(rf"\b0\s*<\s*{name}\b", lowered)
        or re.search(rf"\b{name}\s*>\s*0\b", lowered)
    )


def _looks_like_count_role(role: str, normalized_text: str, variable_name: str) -> bool:
    role_text = role.lower()
    text = normalized_text.lower()
    if any(
        token in role_text
        for token in ("count", "quantity", "index", "length", "number")
    ):
        return True
    name = re.escape(variable_name)
    return bool(
        re.search(rf"\bfirst\s+{name}\b", text)
        or re.search(rf"\brange\s+{name}\b", text)
        or re.search(rf"\bfinset\.range\s+{name}\b", text)
        or re.search(rf"\b0\s+to\s+{name}\s*-\s*1\b", text)
        or re.search(rf"\bk\s*=\s*0\b[^.;,\n]{{0,80}}\b{name}\s*-\s*1\b", text)
    )


def _normalized_has_finite_count_sum_context(
    features: Mapping[str, Any],
    variable_name: str,
) -> bool:
    text = str(features.get("normalized_text") or "").lower()
    claim_terms = set(_string_list(features.get("normalized_claim_terms")))
    has_sum_intent = "sum" in claim_terms or re.search(r"\bsum(?:\b|_|\{)|∑", text)
    if not has_sum_intent:
        return False
    name = re.escape(variable_name)
    return bool(
        re.search(rf"\bfirst\s+{name}\b", text)
        or re.search(rf"\bfinset\.range\s+{name}\b", text)
        or re.search(rf"\brange\s+{name}\b", text)
        or re.search(rf"\b0\s+to\s+{name}\s*-\s*1\b", text)
        or re.search(rf"\bindexed\s+sum\b", text)
        or re.search(r"\bfinite\s+sum\b", text)
    )


def _lean_has_nat_count_range_sum(lean_code: str, variable_name: str) -> bool:
    statement = _lean_statement_surface(lean_code)
    name = re.escape(variable_name)
    return bool(
        re.search(rf"\({name}\s*:\s*Nat\)", statement)
        and re.search(rf"Finset\.range\s+{name}\b", statement)
        and re.search(r"\.sum|\bFinset\.sum\b", statement)
    )


def _lean_has_positive_assumption_for_var(lean_code: str, variable_name: str) -> bool:
    statement = _lean_statement_surface(lean_code)
    name = re.escape(variable_name)
    return bool(
        re.search(rf"\([^)]*:\s*0\s*<\s*{name}\s*\)", statement)
        or re.search(rf"\([^)]*:\s*{name}\s*>\s*0\s*\)", statement)
        or re.search(rf"\b0\s*<\s*{name}\b", statement)
        or re.search(rf"\b{name}\s*>\s*0\b", statement)
    )


def _normalized_domains(normalized_intent: Mapping[str, Any], text: str) -> list[str]:
    domains: list[str] = []
    for item in DOMAIN_TYPES:
        if re.search(rf"\b{item}\b", text):
            domains.append(item)
    if re.search(r"\bnatural number\b", text, re.IGNORECASE):
        domains.append("Nat")
    if re.search(r"\binteger\b", text, re.IGNORECASE):
        domains.append("Int")
    if re.search(r"\breal\b", text, re.IGNORECASE):
        domains.append("Real")
    if re.search(r"\brational\b", text, re.IGNORECASE):
        domains.append("Rat")
    if re.search(r"\bcommutative group\b|\bCommGroup\b", text, re.IGNORECASE):
        domains.append("CommGroup")
    if re.search(r"\bgroup\b|\bGroup\b|group_theory", text, re.IGNORECASE):
        domains.append("Group")
    domain_value = normalized_intent.get("domain")
    if isinstance(domain_value, str) and domain_value == "group_theory":
        domains.append("Group")
    return _ordered_unique(domains)


def _normalized_quantifier_contract(
    normalized_intent: Mapping[str, Any],
) -> JsonDict:
    semantic_ir = normalized_intent.get("semantic_ir") or normalized_intent.get(
        "expected_ir"
    )
    if isinstance(semantic_ir, Mapping):
        quantifiers = semantic_ir.get("quantifiers")
        if isinstance(quantifiers, list):
            ordered = sorted(
                (
                    item
                    for item in quantifiers
                    if isinstance(item, Mapping)
                    and str(item.get("kind") or "").lower() in {"forall", "exists"}
                ),
                key=lambda item: int(item.get("order") or 0),
            )
            if ordered:
                return {
                    "kind": str(ordered[0].get("kind") or "").lower(),
                    "variables": list(ordered[0].get("variables") or []),
                    "reliable": _normalized_structure_is_reliable(normalized_intent),
                    "source": "semantic_ir.quantifiers",
                }

    choices = " ".join(_string_list(normalized_intent.get("formal_choices"))).lower()
    claim = str(normalized_intent.get("claim") or "").lower()
    if "existential quantifier" in choices and re.search(
        r"\bthere exists\b|\bexists\b|∃", claim
    ):
        return {
            "kind": "exists",
            "reliable": False,
            "source": "explicit_formal_choice_surface",
        }
    if "universal quantifier" in choices and re.search(
        r"\bfor every\b|\bfor all\b|∀", claim
    ):
        return {
            "kind": "forall",
            "reliable": False,
            "source": "explicit_formal_choice_surface",
        }
    return {"kind": None, "reliable": False, "source": "surface_heuristic"}


def _normalized_structure_is_reliable(
    normalized_intent: Mapping[str, Any],
) -> bool:
    normalization = normalized_intent.get("normalization")
    if isinstance(normalization, Mapping):
        if str(normalization.get("mode") or "").lower() == "deterministic":
            return False
    warnings = normalized_intent.get("semantic_ir_warnings")
    if isinstance(warnings, str):
        warning_text = warnings.lower()
    elif isinstance(warnings, list):
        warning_text = " ".join(str(item) for item in warnings).lower()
    else:
        warning_text = ""
    return not any(
        marker in warning_text
        for marker in (
            "deterministic_normalizer",
            "incomplete",
            "invalid",
            "malformed",
            "missing semantic",
        )
    )


def _normalized_variables(normalized_intent: Mapping[str, Any]) -> list[JsonDict]:
    variables = normalized_intent.get("variables")
    if not isinstance(variables, list):
        return []
    return [dict(item) for item in variables if isinstance(item, Mapping)]


def _normalized_claim_terms(normalized_intent: Mapping[str, Any], text: str) -> list[str]:
    terms: list[str] = []
    claim = str(normalized_intent.get("claim") or "")
    source = _normalized_claim_text(normalized_intent, fallback=claim).lower()
    if re.search(r"\bsum\b|∑", source):
        terms.append("sum")
    if re.search(r"\bproduct\b|\bprod\b|∏", source):
        terms.append("product")
    if "odd" in source or re.search(r"2\s*\*\s*k\s*\+\s*1|2\*k\s*\+\s*1", source):
        terms.append("odd")
    if "even" in source or re.search(r"2\s*\*\s*k(?!\s*\+)", source):
        terms.append("even")
    if "n^2" in source or "n ^ 2" in source or "square" in source or "squared" in source:
        terms.append("square")
    if "inverse" in source or "⁻¹" in source:
        terms.append("inverse")
    if "identity" in source or re.search(r"\b1\b", claim):
        terms.append("identity")
    return _ordered_unique(terms)


def _normalized_claim_text(
    normalized_intent: Mapping[str, Any],
    *,
    fallback: str,
) -> str:
    parts: list[str] = [fallback]
    semantic_ir = normalized_intent.get("semantic_ir") or normalized_intent.get("expected_ir")
    if isinstance(semantic_ir, Mapping):
        for key in ("canonical_statement", "source_text"):
            value = semantic_ir.get(key)
            if isinstance(value, str):
                parts.append(value)
        conclusion = semantic_ir.get("conclusion")
        if isinstance(conclusion, Mapping):
            for key in ("statement", "kind"):
                value = conclusion.get(key)
                if isinstance(value, str):
                    parts.append(value)
    return " ".join(parts)


def _matched_concepts(features: Mapping[str, Any], lean_code: str) -> list[str]:
    concepts: list[str] = []
    for domain in _string_list(features.get("normalized_domains")):
        if re.search(rf"\b{re.escape(domain)}\b", lean_code):
            concepts.append(domain)
    for term in _string_list(features.get("normalized_claim_terms")):
        if term == "sum" and ".sum" in lean_code:
            concepts.append("sum")
        if term == "square" and "^ 2" in lean_code:
            concepts.append("square")
        if term == "inverse" and "⁻¹" in lean_code:
            concepts.append("inverse")
        if term == "identity" and re.search(r"(^|[^A-Za-z0-9_])1([^A-Za-z0-9_]|$)", lean_code):
            concepts.append("identity")
    return _ordered_unique(concepts)


def _operator_patterns() -> dict[str, str]:
    return {
        "Finset.range": r"Finset\.range",
        "sum": r"\.sum|\bsum\b",
        "product": r"\.prod|\bFinset\.prod\b|\bprod\b",
        "odd_shape": r"2\s*\*\s*[A-Za-z_][A-Za-z0-9_']*\s*\+\s*1",
        "^": r"\^",
        "pow": r"\bpow\b",
        "inverse": r"⁻¹|\binv\b|\.symm",
        "identity": r"(^|[^A-Za-z0-9_])1([^A-Za-z0-9_]|$)",
        "multiplication": r"\*",
    }


def _matching_typeclass(actual: str, expected: list[str]) -> str | None:
    if actual in expected:
        return actual
    if actual == "CommGroup" and "Group" in expected:
        return "Group"
    return None


def _weaker_than_expected_typeclass(actual: str, expected: list[str]) -> str | None:
    for expected_class in expected:
        if TYPECLASS_STRENGTH.get(actual, 0) < TYPECLASS_STRENGTH.get(expected_class, 0):
            return expected_class
    return None


def _is_stronger_typeclass(actual: str, expected: str) -> bool:
    return TYPECLASS_STRENGTH.get(actual, 0) > TYPECLASS_STRENGTH.get(expected, 0)


def _context_view(mathlib_context: Mapping[str, Any] | None) -> JsonDict:
    if not isinstance(mathlib_context, Mapping):
        return {"by_canonical_name": {}, "unresolved_symbols": []}

    by_canonical_name: dict[str, JsonDict] = {}
    resolved_items = mathlib_context.get("resolved_items")
    if isinstance(resolved_items, list):
        for item in resolved_items:
            if not isinstance(item, Mapping):
                continue
            canonical_name = item.get("canonical_name")
            if not isinstance(canonical_name, str) or not canonical_name:
                continue
            by_canonical_name[canonical_name] = {
                "canonical_name": canonical_name,
                "semantic_tags": _string_list(item.get("semantic_tags")),
                "description": str(item.get("description") or ""),
                "kind": str(item.get("kind") or ""),
                "mathlib_area": str(item.get("mathlib_area") or ""),
            }

    unresolved_symbols = [
        str(item)
        for item in _string_list(mathlib_context.get("unresolved_symbols"))
        if item
    ]
    return {
        "by_canonical_name": by_canonical_name,
        "unresolved_symbols": _ordered_unique(unresolved_symbols),
    }


def _grounded_context_summary(context: Mapping[str, Any]) -> JsonDict:
    by_canonical_name = context.get("by_canonical_name")
    items = by_canonical_name if isinstance(by_canonical_name, Mapping) else {}
    used_context_symbols = _ordered_unique(str(name) for name in items)
    relevant_semantic_tags = _ordered_unique(
        tag
        for item in items.values()
        if isinstance(item, Mapping)
        for tag in _string_list(item.get("semantic_tags"))
    )
    unresolved_symbols = _string_list(context.get("unresolved_symbols"))
    notes: list[str] = []
    if used_context_symbols:
        notes.append(
            "Diagnostics grounded explanations in offline Mathlib context for: "
            + ", ".join(used_context_symbols[:5])
            + "."
        )
    if unresolved_symbols:
        notes.append(
            "Unresolved Mathlib context symbols are metadata only: "
            + ", ".join(unresolved_symbols[:5])
            + "."
        )
    return {
        "used_context_symbols": used_context_symbols,
        "relevant_semantic_tags": relevant_semantic_tags,
        "unresolved_symbols": unresolved_symbols,
        "notes": notes,
    }


def _context_reference(
    context: Mapping[str, Any],
    canonical_name: str,
) -> JsonDict | None:
    by_canonical_name = context.get("by_canonical_name")
    if not isinstance(by_canonical_name, Mapping):
        return None
    item = by_canonical_name.get(canonical_name)
    if not isinstance(item, Mapping):
        return None
    reference: JsonDict = {
        "canonical_name": str(item.get("canonical_name") or canonical_name),
        "semantic_tags": _string_list(item.get("semantic_tags")),
    }
    description = str(item.get("description") or "")
    if description:
        reference["description"] = description
    return reference


def _context_references(
    context: Mapping[str, Any],
    canonical_names: list[str],
) -> list[JsonDict]:
    references: list[JsonDict] = []
    for canonical_name in canonical_names:
        reference = _context_reference(context, canonical_name)
        if reference is not None:
            references.append(reference)
    return references


def _mentions_positive_assumption(text: str) -> bool:
    lowered = text.lower()
    return (
        "0 <" in lowered
        or "> 0" in lowered
        or "positive" in lowered
        or "positivity" in lowered
    )


def _lean_has_positive_assumption(lean_code: str) -> bool:
    return bool(
        re.search(r"\([^)]*:\s*0\s*<[^)]*\)", lean_code)
        or re.search(r"\([^)]*:\s*[^)]*>\s*0[^)]*\)", lean_code)
    )


def _diagnostic_score(issues: list[SemanticIssue]) -> float:
    failure_count = sum(1 for issue in issues if issue.severity == "fail")
    warning_count = sum(1 for issue in issues if issue.severity == "warning")
    return max(
        0.0,
        min(1.0, 1.0 - 0.5 * failure_count - 0.15 * warning_count),
    )


def _dedupe_issues(issues: list[SemanticIssue]) -> list[SemanticIssue]:
    result: list[SemanticIssue] = []
    seen: set[tuple[str, str, str]] = set()
    for issue in issues:
        key = (issue.category, issue.source, _stable_evidence_key(issue.evidence))
        if key in seen:
            continue
        seen.add(key)
        result.append(issue)
    return result


def _stable_evidence_key(evidence: Any) -> str:
    try:
        return str(sorted(_jsonable_evidence(evidence).items()))  # type: ignore[union-attr]
    except AttributeError:
        return repr(_jsonable_evidence(evidence))


def _jsonable_evidence(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable_evidence(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable_evidence(item) for item in value]
    return value


def _normalized_text(normalized_intent: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for key in ("domain", "claim"):
        value = normalized_intent.get(key)
        if isinstance(value, str):
            parts.append(value)
    for key in ("variables", "assumptions", "formal_choices", "ambiguities"):
        value = normalized_intent.get(key)
        if isinstance(value, list):
            parts.extend(str(item) for item in value)
    return " ".join(parts)


def _modifier_attachments(normalized_intent: Mapping[str, Any]) -> list[str]:
    """Identify common natural-language modifier attachments in normalized text.

    This is intentionally narrow. The recurring regression is that "first n
    positive odd integers" attaches positive to the odd integers being summed,
    not to the count variable n.
    """

    text = _normalized_text(normalized_intent).lower()
    attachments: list[str] = []
    if re.search(
        r"\bpositive\s+odd\s+(?:integer|integers|number|numbers)\b",
        text,
    ) or re.search(
        r"\bfirst\s+n\s+positive\s+odd\s+(?:integer|integers|number|numbers)\b",
        text,
    ):
        attachments.append("positive_odd_integers")
    return attachments


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def _ordered_unique(values: Any) -> list[str]:
    result: list[str] = []
    for value in values:
        item = str(value)
        if item not in result:
            result.append(item)
    return result


def _unique_messages(values: Any) -> list[str]:
    return _ordered_unique(values)


def _existing_categories(existing_issues: list[Mapping[str, Any]]) -> set[str]:
    return {
        str(issue.get("category"))
        for issue in existing_issues
        if isinstance(issue, Mapping) and issue.get("category")
    }
