"""Offline semantic diagnostics for Lean theorem statements.

AriaScorer v0 is deterministic report metadata. It does not call Lean, LLMs,
Mathlib, Loogle, network services, or environment files.
"""

from __future__ import annotations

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
    lean_typeclasses = _lean_typeclasses_from_binders(binders)
    lean_domains_or_types = _ordered_unique(
        token
        for token in DOMAIN_TYPES
        if re.search(rf"\b{re.escape(token)}\b", lean_code)
    )
    lean_terms = _ordered_unique(
        token
        for token, pattern in _operator_patterns().items()
        if re.search(pattern, lean_code)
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
        "normalized_claim_terms": _normalized_claim_terms(normalized_intent, normalized_text),
        "normalized_modifier_attachments": _modifier_attachments(normalized_intent),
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
                    severity="warning",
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
                    severity="warning",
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
                    severity="warning",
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
                    severity="warning",
                    source="diagnostics",
                    message="Lean object model lacks inverse structure required by the claim.",
                    evidence=evidence,
                )
            )
    return issues


def _quantifier_issues(features: Mapping[str, Any], lean_code: str) -> list[SemanticIssue]:
    text = str(features.get("normalized_text") or "").lower()
    expects_exists = bool(
        re.search(r"\bthere exists\b|\bexists\b|\bexistence\b|∃", text)
    )
    expects_universal = bool(
        re.search(r"\bfor every\b|\bfor all\b|\bevery\b|\bany\b|∀", text)
    )
    lean_has_exists = bool(re.search(r"∃|\bExists\b|\bexists\b", lean_code))
    lean_has_binder_universal = bool(features.get("lean_binders"))
    issues: list[SemanticIssue] = []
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
                },
            )
        )
    if expects_universal and lean_has_exists:
        issues.append(
            SemanticIssue(
                category="wrong_quantifier",
                severity="warning",
                source="diagnostics",
                message="Normalized intent expects a universal statement but Lean surface uses an existential quantifier.",
                evidence={"expected": "forall", "actual": "exists"},
            )
        )
    return issues


def _assumption_issues(
    features: Mapping[str, Any],
    lean_code: str,
    existing_categories: set[str],
    notes: list[str],
) -> list[SemanticIssue]:
    assumptions = _string_list(features.get("normalized_assumptions"))
    modifier_attachments = _string_list(features.get("normalized_modifier_attachments"))
    issues: list[SemanticIssue] = []
    for assumption in assumptions:
        if _mentions_positive_assumption(assumption) and not _lean_has_positive_assumption(
            lean_code
        ):
            issues.append(
                SemanticIssue(
                    category="missing_assumption",
                    severity="warning",
                    source="diagnostics",
                    message="Positive assumption is not visible in Lean.",
                    evidence={"expected": assumption, "actual": None},
                )
            )

    if "positive_odd_integers" in modifier_attachments:
        notes.append(
            "The positive modifier is attached to odd integers, not to the count variable n."
        )
    if "extra_assumption" in existing_categories:
        notes.append("Existing hidden-assumption gate already recorded an extra assumption.")
    return issues


def _indexing_issues(
    features: Mapping[str, Any],
    lean_code: str,
    context: Mapping[str, Any],
) -> list[SemanticIssue]:
    text = str(features.get("normalized_text") or "").lower()
    expects_range_n = "finset.range n" in text or "zero-based" in text
    if not expects_range_n:
        return []
    if re.search(r"Finset\.range\s*\(\s*n\s*\+\s*1\s*\)", lean_code) or re.search(
        r"Finset\.range\s*\(\s*1\s*\+\s*n\s*\)",
        lean_code,
    ):
        evidence: JsonDict = {
            "expected": "Finset.range n",
            "actual": "Finset.range (n + 1)",
        }
        range_context = _context_reference(context, "Finset.range")
        if range_context is not None:
            evidence["mathlib_context"] = range_context
        return [
            SemanticIssue(
                category="off_by_one",
                severity="warning",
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
    for term, lean_aliases in {
        "sum": {"sum", "Finset.range"},
        "square": {"pow", "^"},
        "inverse": {"inverse"},
        "identity": {"identity"},
        "odd": {"odd_shape"},
    }.items():
        if term not in claim_terms:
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
                severity="warning",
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


def _normalized_variables(normalized_intent: Mapping[str, Any]) -> list[JsonDict]:
    variables = normalized_intent.get("variables")
    if not isinstance(variables, list):
        return []
    return [dict(item) for item in variables if isinstance(item, Mapping)]


def _normalized_claim_terms(normalized_intent: Mapping[str, Any], text: str) -> list[str]:
    terms: list[str] = []
    claim = str(normalized_intent.get("claim") or "")
    source = f"{claim} {text}".lower()
    if "sum" in source or "∑" in source:
        terms.append("sum")
    if "product" in source or "prod" in source or "∏" in source:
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
    warning_count = sum(1 for issue in issues if issue.severity == "warning")
    return max(0.0, min(1.0, 1.0 - 0.15 * warning_count))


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
