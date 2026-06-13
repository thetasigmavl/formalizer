"""Offline concept/dependency diagnostics for semantic validation reports.

P3B diagnostics are deterministic metadata only. They use normalized intent,
Lean surface syntax, and the offline fixture Mathlib context. They do not call
Lean, Mathlib, Loogle, providers, network services, or environment files.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping


JsonDict = dict[str, Any]
CONCEPT_DIAGNOSTICS_VERSION = "concept_diagnostics_fixture_v0"


@dataclass(frozen=True)
class ConceptNode:
    concept_id: str
    label: str
    domain: str
    aliases: list[str] = field(default_factory=list)
    semantic_tags: list[str] = field(default_factory=list)
    requires: list[str] = field(default_factory=list)
    implies: list[str] = field(default_factory=list)
    stronger_than: list[str] = field(default_factory=list)
    weaker_than: list[str] = field(default_factory=list)
    conflicts_with: list[str] = field(default_factory=list)
    description: str = ""

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class ConceptOccurrence:
    concept_id: str
    source: str
    evidence: str
    confidence: float = 1.0

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class ConceptDiagnosticResult:
    expected_concepts: list[JsonDict]
    actual_concepts: list[JsonDict]
    matched_concepts: list[str]
    missing_concepts: list[str]
    extra_concepts: list[str]
    stronger_concepts: list[JsonDict]
    weaker_concepts: list[JsonDict]
    dependency_warnings: list[JsonDict]
    model_mismatch_warnings: list[JsonDict]
    concept_graph_notes: list[str]
    summary: str
    version: str = CONCEPT_DIAGNOSTICS_VERSION

    def to_dict(self) -> JsonDict:
        return asdict(self)


def fixture_concept_graph() -> dict[str, ConceptNode]:
    """Return the offline fixture concept graph used by P3B diagnostics."""

    nodes = [
        ConceptNode(
            concept_id="natural_number",
            label="Natural number",
            domain="number_theory",
            aliases=["Nat", "natural number", "nonnegative integer"],
            semantic_tags=["natural_number", "number_theory", "discrete"],
            conflicts_with=["integer", "real_number", "rational_number"],
            description="The natural-number domain, represented by Nat in Lean.",
        ),
        ConceptNode(
            concept_id="integer",
            label="Integer",
            domain="number_theory",
            aliases=["Int", "integer"],
            semantic_tags=["integer", "number_theory"],
            conflicts_with=["natural_number", "real_number", "rational_number"],
            description="The integer domain, represented by Int in Lean.",
        ),
        ConceptNode(
            concept_id="real_number",
            label="Real number",
            domain="number_theory",
            aliases=["Real", "real"],
            semantic_tags=["real_number", "analysis", "ordered_field"],
            conflicts_with=["natural_number", "integer", "rational_number"],
            description="The real-number domain.",
        ),
        ConceptNode(
            concept_id="rational_number",
            label="Rational number",
            domain="number_theory",
            aliases=["Rat", "rational"],
            semantic_tags=["rational_number", "number_theory", "field"],
            conflicts_with=["natural_number", "integer", "real_number"],
            description="The rational-number domain.",
        ),
        ConceptNode(
            concept_id="finite_set",
            label="Finite set",
            domain="finite_sum",
            aliases=["Finset", "finite set"],
            semantic_tags=["finite_set", "collection"],
            description="A finite collection used to index finite operators.",
        ),
        ConceptNode(
            concept_id="list",
            label="List",
            domain="collection",
            aliases=["List", "list", "lists"],
            semantic_tags=["list", "collection", "ordered_collection"],
            description="A finite ordered sequence represented by List in Lean.",
        ),
        ConceptNode(
            concept_id="set",
            label="Set",
            domain="collection",
            aliases=["Set", "set", "sets"],
            semantic_tags=["set", "collection", "membership"],
            description="A set represented by Set in Lean.",
        ),
        ConceptNode(
            concept_id="membership",
            label="Membership",
            domain="collection",
            aliases=["∈", "mem", "member", "membership", "belongs to", "in"],
            semantic_tags=["membership", "relation"],
            description="Membership relation for lists, sets, finsets, or other collections.",
        ),
        ConceptNode(
            concept_id="finite_index_range",
            label="Finite index range",
            domain="finite_sum",
            aliases=["Finset.range", "range", "first n"],
            semantic_tags=["finite_index_range", "finite_set", "zero_based"],
            requires=["natural_number"],
            implies=["finite_set"],
            description="A finite Nat-index range, usually zero based in Finset.range.",
        ),
        ConceptNode(
            concept_id="finite_sum",
            label="Finite sum",
            domain="finite_sum",
            aliases=["Finset.sum", "sum", "∑"],
            semantic_tags=["finite_sum", "sum"],
            requires=["finite_index_range", "finite_set"],
            description="A finite summation over a finite range or finite set.",
        ),
        ConceptNode(
            concept_id="zero_based_indexing",
            label="Zero-based indexing",
            domain="finite_sum",
            aliases=["zero-based", "0 to n-1", "k=0"],
            semantic_tags=["zero_based", "indexing"],
            description="Indexing convention used by Finset.range n.",
        ),
        ConceptNode(
            concept_id="odd_number",
            label="Odd number",
            domain="number_theory",
            aliases=["odd", "2*k+1", "2 * k + 1"],
            semantic_tags=["odd_number", "number_theory"],
            description="Numbers of the form 2k+1.",
        ),
        ConceptNode(
            concept_id="even_number",
            label="Even number",
            domain="number_theory",
            aliases=["even", "2*k", "2 * k"],
            semantic_tags=["even_number", "number_theory"],
            description="Numbers divisible by two.",
        ),
        ConceptNode(
            concept_id="square",
            label="Square",
            domain="number_theory",
            aliases=["square", "squared", "^ 2", "n^2"],
            semantic_tags=["square", "power"],
            implies=["power"],
            description="A second power.",
        ),
        ConceptNode(
            concept_id="power",
            label="Power",
            domain="algebra",
            aliases=["^", "Pow.pow", "power"],
            semantic_tags=["power", "exponentiation"],
            description="Power or repeated multiplication notation.",
        ),
        ConceptNode(
            concept_id="equality",
            label="Equality",
            domain="logic",
            aliases=["=", "Eq"],
            semantic_tags=["equality", "relation"],
            description="Equality relation between two expressions.",
        ),
        ConceptNode(
            concept_id="order_relation",
            label="Order relation",
            domain="order",
            aliases=["<", ">", "≤", "≥", "less than", "greater than"],
            semantic_tags=["order", "inequality"],
            description="Order or inequality relation.",
        ),
        ConceptNode(
            concept_id="positive_assumption",
            label="Positive assumption",
            domain="order",
            aliases=["positive", "0 < n", "n > 0"],
            semantic_tags=["positive_assumption", "order"],
            requires=["order_relation"],
            description="A positivity assumption for a variable.",
        ),
        ConceptNode(
            concept_id="algebraic_structure",
            label="Algebraic structure",
            domain="group_theory",
            aliases=["structure", "typeclass"],
            semantic_tags=["algebraic_structure"],
            description="A type with algebraic operations or laws.",
        ),
        ConceptNode(
            concept_id="semigroup",
            label="Semigroup",
            domain="group_theory",
            aliases=["Semigroup"],
            semantic_tags=["semigroup"],
            requires=["multiplication", "associative_operation"],
            implies=["multiplication", "associative_operation", "algebraic_structure"],
            weaker_than=["monoid", "group", "commutative_group"],
            description="An associative multiplication structure.",
        ),
        ConceptNode(
            concept_id="monoid",
            label="Monoid",
            domain="group_theory",
            aliases=["Monoid"],
            semantic_tags=["monoid"],
            requires=["multiplication", "identity_element", "associative_operation"],
            implies=[
                "semigroup",
                "multiplication",
                "identity_element",
                "associative_operation",
                "algebraic_structure",
            ],
            weaker_than=["group", "commutative_group"],
            description="A semigroup with identity, but not necessarily inverse.",
        ),
        ConceptNode(
            concept_id="group",
            label="Group",
            domain="group_theory",
            aliases=["Group", "group"],
            semantic_tags=["group"],
            requires=["multiplication", "identity_element", "inverse", "associative_operation"],
            implies=[
                "monoid",
                "semigroup",
                "inverse",
                "identity_element",
                "multiplication",
                "associative_operation",
                "algebraic_structure",
            ],
            stronger_than=["monoid", "semigroup"],
            weaker_than=["commutative_group"],
            description="A monoid with inverse for every element.",
        ),
        ConceptNode(
            concept_id="commutative_group",
            label="Commutative group",
            domain="group_theory",
            aliases=["CommGroup", "commutative group", "abelian group"],
            semantic_tags=["commutative_group", "commutative", "stronger_than_group"],
            implies=[
                "group",
                "monoid",
                "semigroup",
                "commutativity",
                "inverse",
                "identity_element",
                "multiplication",
                "associative_operation",
                "algebraic_structure",
            ],
            stronger_than=["group", "monoid", "semigroup"],
            description="A group with commutative multiplication.",
        ),
        ConceptNode(
            concept_id="multiplication",
            label="Multiplication",
            domain="algebra",
            aliases=["*", "times", "Mul.mul"],
            semantic_tags=["multiplication", "binary_operator"],
            description="A multiplication operation.",
        ),
        ConceptNode(
            concept_id="identity_element",
            label="Identity element",
            domain="group_theory",
            aliases=["identity", "one", "1", "One.one"],
            semantic_tags=["identity", "one"],
            description="An element that acts neutrally under multiplication.",
        ),
        ConceptNode(
            concept_id="inverse",
            label="Inverse",
            domain="group_theory",
            aliases=["inverse", "⁻¹", "Inv.inv"],
            semantic_tags=["inverse", "requires_inverse_structure"],
            requires=["group"],
            description="An inverse operation, requiring an inverse-capable structure.",
        ),
        ConceptNode(
            concept_id="associative_operation",
            label="Associative operation",
            domain="algebra",
            aliases=["associative", "associativity"],
            semantic_tags=["associative_operation"],
            description="An operation satisfying associativity.",
        ),
        ConceptNode(
            concept_id="commutativity",
            label="Commutativity",
            domain="algebra",
            aliases=["commutative", "commutes", "abelian"],
            semantic_tags=["commutativity", "commutative"],
            description="A law stating that multiplication commutes.",
        ),
        ConceptNode(
            concept_id="group_element",
            label="Group element",
            domain="group_theory",
            aliases=["element", "a : G"],
            semantic_tags=["group_element"],
            requires=["group"],
            description="An element of a group-like carrier type.",
        ),
    ]
    return {node.concept_id: node for node in nodes}


def extract_expected_concepts(normalized_intent: Mapping[str, Any]) -> list[ConceptOccurrence]:
    """Extract expected concepts from normalized intent."""

    text = _normalized_text(normalized_intent)
    lowered = text.lower()
    occurrences: list[ConceptOccurrence] = []

    for variable in _variables(normalized_intent):
        type_expr = str(variable.get("type") or "")
        role = str(variable.get("role") or "")
        name = str(variable.get("name") or "")
        evidence = f"variable {name or '<unnamed>'}: {type_expr}"
        _add_domain_occurrences(occurrences, type_expr, "normalized_intent", evidence)
        if _looks_group_context(type_expr) or _looks_group_context(text):
            _add_occurrence(occurrences, "group_element", "normalized_intent", evidence, 0.85)
        if role == "element" and _looks_group_context(text):
            _add_occurrence(occurrences, "group_element", "normalized_intent", evidence, 0.95)

    _add_domain_occurrences(occurrences, text, "normalized_intent", "normalized intent text")

    if "group_theory" in lowered or re.search(r"\bgroup\b|\bGroup\b", text):
        _add_occurrence(occurrences, "group", "normalized_intent", "group-theory intent")
        _add_occurrence(
            occurrences,
            "algebraic_structure",
            "normalized_intent",
            "group-theory intent",
        )
        _add_occurrence(occurrences, "group_element", "normalized_intent", "group context", 0.85)
    if re.search(r"\bcommutative group\b|\bCommGroup\b|\babelian group\b", text, re.IGNORECASE):
        _add_occurrence(occurrences, "commutativity", "normalized_intent", "commutative group intent")
        _add_occurrence(
            occurrences,
            "commutative_group",
            "normalized_intent",
            "commutative group intent",
        )
    elif re.search(r"\bcommutative\b|\bcommutes\b|\babelian\b", lowered):
        _add_occurrence(occurrences, "commutativity", "normalized_intent", "commutative intent")
        if "group" in _occurrence_ids(occurrences):
            _add_occurrence(
                occurrences,
                "commutative_group",
                "normalized_intent",
                "commutative group context",
            )

    if _mentions_sum(text):
        _add_occurrence(occurrences, "finite_sum", "normalized_intent", "sum in claim")
    if _mentions_finite_range(text):
        _add_occurrence(
            occurrences,
            "finite_index_range",
            "normalized_intent",
            "finite range/indexing choice",
        )
    if re.search(r"\blist\b|\blists\b|\bList\b", text, re.IGNORECASE):
        _add_occurrence(occurrences, "list", "normalized_intent", "list intent")
    if re.search(r"\bset\b|\bsets\b|\bSet\b", text, re.IGNORECASE):
        _add_occurrence(occurrences, "set", "normalized_intent", "set intent")
    if re.search(r"∈|\bmember\b|\bmembership\b|\bbelongs to\b|\bin\b", lowered):
        _add_occurrence(occurrences, "membership", "normalized_intent", "membership intent")
    if re.search(r"\bzero[- ]based\b|k\s*=\s*0|0\s+to\s+n\s*-\s*1", lowered):
        _add_occurrence(
            occurrences,
            "zero_based_indexing",
            "normalized_intent",
            "zero-based indexing intent",
        )
    if re.search(r"\bodd\b|2\s*\*\s*k\s*\+\s*1|2\*k\s*\+\s*1", lowered):
        _add_occurrence(occurrences, "odd_number", "normalized_intent", "odd number claim")
    if re.search(r"\beven\b|2\s*\*\s*k(?!\s*\+)|2\*k(?!\s*\+)", lowered):
        _add_occurrence(occurrences, "even_number", "normalized_intent", "even number claim")
    if re.search(r"\bsquare\b|\bsquared\b|\bn\s*\^\s*2\b|\^\s*2\b", lowered):
        _add_occurrence(occurrences, "square", "normalized_intent", "square claim")
        _add_occurrence(occurrences, "power", "normalized_intent", "square uses power")
    elif re.search(r"\^", text):
        _add_occurrence(occurrences, "power", "normalized_intent", "power notation")
    if "=" in text or re.search(r"\bequal\b|\bequals\b", lowered):
        _add_occurrence(occurrences, "equality", "normalized_intent", "equality claim")
    if re.search(r"0\s*<|>\s*0", lowered) or (
        re.search(r"\bpositive\b", lowered)
        and not _positive_modifier_attaches_to_sequence(lowered)
    ):
        _add_occurrence(
            occurrences,
            "positive_assumption",
            "normalized_intent",
            "positive assumption",
        )
        _add_occurrence(occurrences, "order_relation", "normalized_intent", "positivity uses order")
    elif re.search(r"<|>|≤|≥|\border\b|\bless than\b|\bgreater than\b", lowered):
        _add_occurrence(occurrences, "order_relation", "normalized_intent", "order relation")
    if re.search(r"\binverse\b|⁻¹", lowered):
        _add_occurrence(occurrences, "inverse", "normalized_intent", "inverse in claim")
    if re.search(r"\bidentity\b|\bone\b", lowered):
        _add_occurrence(occurrences, "identity_element", "normalized_intent", "identity in claim")
    if re.search(r"\bmultiplication\b|\btimes\b|\*", lowered):
        _add_occurrence(occurrences, "multiplication", "normalized_intent", "multiplication in claim")

    return occurrences


def extract_actual_concepts(
    lean_code: str,
    mathlib_context: Mapping[str, Any] | None,
) -> list[ConceptOccurrence]:
    """Extract actual concepts from Lean surface syntax and offline context."""

    occurrences: list[ConceptOccurrence] = []
    for item in _resolved_items(mathlib_context):
        canonical_name = str(item.get("canonical_name") or "")
        evidence = f"resolved Mathlib fixture {canonical_name}"
        for concept_id in _concepts_from_mathlib_item(item):
            _add_occurrence(occurrences, concept_id, "mathlib_context", evidence, 0.95)

    _add_surface_concepts(occurrences, _lean_statement_surface(lean_code))
    return occurrences


def run_concept_diagnostics(
    normalized_intent: Mapping[str, Any],
    lean_code: str,
    mathlib_context: Mapping[str, Any] | None = None,
) -> ConceptDiagnosticResult:
    """Run P3B concept/dependency diagnostics as validation-report metadata."""

    graph = fixture_concept_graph()
    expected = extract_expected_concepts(normalized_intent)
    actual = extract_actual_concepts(lean_code, mathlib_context)
    expected_ids = set(_occurrence_ids(expected))
    actual_ids = set(_occurrence_ids(actual))
    compatible_pairs = _compatible_concept_pairs(
        normalized_intent=normalized_intent,
        lean_code=lean_code,
        expected_ids=expected_ids,
        actual_ids=actual_ids,
    )
    expected_closure = _implied_closure(expected_ids, graph)
    actual_closure = _implied_closure(actual_ids, graph)

    matched = sorted(
        expected_ids.intersection(actual_closure).union(
            expected_id for expected_id, _actual_id in compatible_pairs
        )
    )
    compatible_expected_ids = {expected_id for expected_id, _actual_id in compatible_pairs}
    compatible_actual_ids = {actual_id for _expected_id, actual_id in compatible_pairs}
    missing = sorted(expected_ids.difference(actual_closure).difference(compatible_expected_ids))
    extra = sorted(
        concept_id
        for concept_id in actual_ids.difference(expected_closure)
        if concept_id in graph
        and concept_id not in compatible_actual_ids
    )

    stronger = _stronger_concepts(expected_ids, actual_ids, graph)
    weaker = _weaker_concepts(expected_ids, actual_ids, graph)
    dependency_warnings = _dependency_warnings(
        expected_ids=expected_ids,
        actual_ids=actual_ids,
        actual_closure=actual_closure,
        graph=graph,
        lean_code=lean_code,
    )
    model_warnings = _model_mismatch_warnings(
        expected_ids=expected_ids,
        actual_ids=actual_ids,
        actual_closure=actual_closure,
        compatible_pairs=compatible_pairs,
    )
    notes = _concept_graph_notes(normalized_intent, mathlib_context)
    warnings_count = (
        len(stronger)
        + len(weaker)
        + len(dependency_warnings)
        + len(model_warnings)
    )
    summary = (
        "Concept diagnostics compared "
        f"{len(expected_ids)} expected and {len(actual_ids)} actual concepts: "
        f"{len(matched)} matched, {len(missing)} missing, {len(extra)} extra, "
        f"{warnings_count} warning(s)."
    )

    return ConceptDiagnosticResult(
        expected_concepts=[occurrence.to_dict() for occurrence in expected],
        actual_concepts=[occurrence.to_dict() for occurrence in actual],
        matched_concepts=matched,
        missing_concepts=missing,
        extra_concepts=extra,
        stronger_concepts=stronger,
        weaker_concepts=weaker,
        dependency_warnings=dependency_warnings,
        model_mismatch_warnings=model_warnings,
        concept_graph_notes=notes,
        summary=summary,
    )


def _stronger_concepts(
    expected_ids: set[str],
    actual_ids: set[str],
    graph: Mapping[str, ConceptNode],
) -> list[JsonDict]:
    warnings: list[JsonDict] = []
    for actual_id in sorted(actual_ids):
        node = graph.get(actual_id)
        if node is None:
            continue
        for weaker_id in node.stronger_than:
            if weaker_id in expected_ids and weaker_id != actual_id:
                warnings.append(
                    {
                        "category": "stronger_concept",
                        "severity": "warning",
                        "expected": weaker_id,
                        "actual": actual_id,
                        "message": (
                            f"Actual concept {actual_id} is stronger than expected "
                            f"{weaker_id}."
                        ),
                    }
                )
    return warnings


def _weaker_concepts(
    expected_ids: set[str],
    actual_ids: set[str],
    graph: Mapping[str, ConceptNode],
) -> list[JsonDict]:
    warnings: list[JsonDict] = []
    for actual_id in sorted(actual_ids):
        node = graph.get(actual_id)
        if node is None:
            continue
        for stronger_id in node.weaker_than:
            if stronger_id in expected_ids and stronger_id != actual_id:
                warnings.append(
                    {
                        "category": "weaker_concept",
                        "severity": "warning",
                        "expected": stronger_id,
                        "actual": actual_id,
                        "message": (
                            f"Actual concept {actual_id} is weaker than expected "
                            f"{stronger_id}."
                        ),
                    }
                )
    return warnings


def _dependency_warnings(
    *,
    expected_ids: set[str],
    actual_ids: set[str],
    actual_closure: set[str],
    graph: Mapping[str, ConceptNode],
    lean_code: str,
) -> list[JsonDict]:
    warnings: list[JsonDict] = []
    if "inverse" in expected_ids and not _has_inverse_capability(actual_closure):
        warnings.append(
            {
                "category": "missing_dependency",
                "severity": "warning",
                "concept": "inverse",
                "requires": ["group", "commutative_group", "inverse"],
                "message": "Expected inverse but actual concepts lack inverse-capable structure.",
            }
        )
    if "finite_sum" in expected_ids and not actual_closure.intersection(
        {"finite_index_range", "finite_set"}
    ):
        warnings.append(
            {
                "category": "missing_dependency",
                "severity": "warning",
                "concept": "finite_sum",
                "requires": ["finite_index_range", "finite_set"],
                "message": "Expected finite sum but actual concepts lack a finite range or set.",
            }
        )
    if "finite_sum" in actual_ids and not actual_closure.intersection(
        {"finite_index_range", "finite_set"}
    ):
        warnings.append(
            {
                "category": "missing_dependency",
                "severity": "warning",
                "concept": "finite_sum",
                "requires": ["finite_index_range", "finite_set"],
                "message": "Actual finite sum lacks a visible finite range or finite set.",
            }
        )
    if "positive_assumption" in expected_ids and not (
        "order_relation" in actual_closure or _lean_has_positive_surface(lean_code)
    ):
        warnings.append(
            {
                "category": "missing_dependency",
                "severity": "warning",
                "concept": "positive_assumption",
                "requires": ["order_relation"],
                "message": "Expected positivity assumption but actual statement lacks visible order evidence.",
            }
        )

    for concept_id in sorted(expected_ids.intersection(actual_ids)):
        node = graph.get(concept_id)
        if node is None:
            continue
        if concept_id == "finite_sum":
            continue
        missing_requires = [
            required for required in node.requires if required not in actual_closure
        ]
        if missing_requires:
            warnings.append(
                {
                    "category": "missing_dependency",
                    "severity": "warning",
                    "concept": concept_id,
                    "requires": missing_requires,
                    "message": (
                        f"Concept {concept_id} is present but required dependencies "
                        f"are not visible: {', '.join(missing_requires)}."
                    ),
                }
            )
    return _dedupe_warning_dicts(warnings)


def _model_mismatch_warnings(
    *,
    expected_ids: set[str],
    actual_ids: set[str],
    actual_closure: set[str],
    compatible_pairs: set[tuple[str, str]] | None = None,
) -> list[JsonDict]:
    warnings: list[JsonDict] = []
    compatible_pairs = compatible_pairs or set()
    domain_mismatches = {
        "natural_number": ["integer", "real_number", "rational_number"],
        "integer": ["natural_number", "real_number", "rational_number"],
        "real_number": ["natural_number", "integer", "rational_number"],
        "rational_number": ["natural_number", "integer", "real_number"],
    }
    for expected_id, conflicting_ids in domain_mismatches.items():
        if expected_id not in expected_ids:
            continue
        actual_conflicts = [
            item
            for item in conflicting_ids
            if item in actual_ids and (expected_id, item) not in compatible_pairs
        ]
        if actual_conflicts:
            warnings.append(
                {
                    "category": "wrong_domain_model",
                    "severity": "warning",
                    "expected": expected_id,
                    "actual": actual_conflicts,
                    "message": (
                        "Actual Lean domain/model differs from explicit normalized intent."
                    ),
                }
            )

    if "group" in expected_ids and "commutative_group" in actual_ids:
        warnings.append(
            {
                "category": "overspecified_algebraic_structure",
                "severity": "warning",
                "expected": "group",
                "actual": "commutative_group",
                "message": "Actual Lean structure is commutative although intent only expected group.",
            }
        )
    if "group" in expected_ids and "monoid" in actual_ids and "group" not in actual_closure:
        warnings.append(
            {
                "category": "wrong_object_model",
                "severity": "warning",
                "expected": "group",
                "actual": "monoid",
                "message": "Actual object model is monoid, which lacks group inverse requirements.",
            }
        )
    if "inverse" in expected_ids and "monoid" in actual_ids and "inverse" not in actual_closure:
        warnings.append(
            {
                "category": "wrong_object_model",
                "severity": "warning",
                "expected": "inverse",
                "actual": "monoid_without_inverse",
                "message": "Expected inverse capability but actual monoid context has no inverse.",
            }
        )
    return _dedupe_warning_dicts(warnings)


def _compatible_concept_pairs(
    *,
    normalized_intent: Mapping[str, Any],
    lean_code: str,
    expected_ids: set[str],
    actual_ids: set[str],
) -> set[tuple[str, str]]:
    if "integer" not in expected_ids or "natural_number" not in actual_ids:
        return set()
    if not _positive_integer_count_nat_context(normalized_intent, lean_code):
        return set()
    return {("integer", "natural_number")}


def _concept_graph_notes(
    normalized_intent: Mapping[str, Any],
    mathlib_context: Mapping[str, Any] | None,
) -> list[str]:
    notes: list[str] = []
    raw_ambiguities = normalized_intent.get("ambiguities")
    if isinstance(raw_ambiguities, list):
        ambiguities = [str(item) for item in raw_ambiguities]
    else:
        ambiguities = []
    relevant = [
        item
        for item in ambiguities
        if re.search(r"index|order|domain", item, re.IGNORECASE)
    ]
    if relevant:
        notes.append(
            "Normalized intent ambiguity recorded for concept graph only: "
            + "; ".join(relevant[:3])
            + "."
        )
    unresolved = _unresolved_symbols(mathlib_context)
    if unresolved:
        notes.append(
            "Unresolved Mathlib context symbols are informational only: "
            + ", ".join(unresolved[:5])
            + "."
        )
    return notes


def _concepts_from_mathlib_item(item: Mapping[str, Any]) -> list[str]:
    canonical_name = str(item.get("canonical_name") or "")
    tags = {str(tag) for tag in item.get("semantic_tags") or []}
    concepts: list[str] = []

    canonical_map = {
        "Nat": ["natural_number"],
        "Int": ["integer"],
        "Real": ["real_number"],
        "Rat": ["rational_number"],
        "Finset": ["finite_set"],
        "Finset.range": [
            "finite_index_range",
            "finite_set",
            "zero_based_indexing",
            "natural_number",
        ],
        "Finset.sum": ["finite_sum"],
        "List": ["list"],
        "Set": ["set"],
        "Membership.mem": ["membership"],
        "List.Mem": ["membership", "list"],
        "Set.Mem": ["membership", "set"],
        "Group": [
            "group",
            "monoid",
            "semigroup",
            "inverse",
            "identity_element",
            "multiplication",
            "associative_operation",
            "algebraic_structure",
        ],
        "CommGroup": [
            "commutative_group",
            "group",
            "monoid",
            "semigroup",
            "commutativity",
            "inverse",
            "identity_element",
            "multiplication",
            "associative_operation",
            "algebraic_structure",
        ],
        "Monoid": [
            "monoid",
            "semigroup",
            "identity_element",
            "multiplication",
            "associative_operation",
            "algebraic_structure",
        ],
        "Semigroup": [
            "semigroup",
            "multiplication",
            "associative_operation",
            "algebraic_structure",
        ],
        "Inv.inv": ["inverse"],
        "OfNat.ofNat 1 / One.one": ["identity_element"],
        "One.one": ["identity_element"],
        "Mul.mul": ["multiplication"],
        "Pow.pow": ["power"],
        "Eq": ["equality"],
        "LT.lt": ["order_relation"],
        "GT.gt": ["order_relation"],
        "LE.le": ["order_relation"],
        "GE.ge": ["order_relation"],
    }
    concepts.extend(canonical_map.get(canonical_name, []))

    tag_map = {
        "natural_number": ["natural_number"],
        "integer": ["integer"],
        "real_number": ["real_number"],
        "rational_number": ["rational_number"],
        "finite_set": ["finite_set"],
        "finite_index_range": ["finite_index_range"],
        "zero_based": ["zero_based_indexing"],
        "finite_sum": ["finite_sum"],
        "sum": ["finite_sum"],
        "list": ["list"],
        "set": ["set"],
        "membership": ["membership"],
        "group": ["group"],
        "commutative": ["commutativity"],
        "commutative_group": ["commutative_group"],
        "monoid": ["monoid"],
        "semigroup": ["semigroup"],
        "multiplication": ["multiplication"],
        "identity": ["identity_element"],
        "one": ["identity_element"],
        "inverse": ["inverse"],
        "requires_inverse_structure": ["inverse"],
        "equality": ["equality"],
        "order": ["order_relation"],
        "strict_inequality": ["order_relation"],
        "less_than": ["order_relation"],
        "greater_than": ["order_relation"],
        "weak_inequality": ["order_relation"],
        "power": ["power"],
        "exponentiation": ["power"],
        "odd_number": ["odd_number"],
        "even_number": ["even_number"],
    }
    for tag in tags:
        concepts.extend(tag_map.get(tag, []))
    return _ordered_unique(concepts)


def _add_surface_concepts(occurrences: list[ConceptOccurrence], lean_code: str) -> None:
    for pattern, concept_id, evidence in [
        (r"\bNat\b", "natural_number", "Lean surface Nat"),
        (r"\bInt\b", "integer", "Lean surface Int"),
        (r"\bReal\b", "real_number", "Lean surface Real"),
        (r"\bRat\b", "rational_number", "Lean surface Rat"),
        (r"Finset\.range", "finite_index_range", "Lean surface Finset.range"),
        (r"Finset\.range", "finite_set", "Lean surface Finset.range"),
        (r"Finset\.range", "zero_based_indexing", "Lean surface Finset.range"),
        (r"\.sum|\bFinset\.sum\b", "finite_sum", "Lean surface finite sum"),
        (r"\bList\b", "list", "Lean surface List"),
        (r"\bSet\b", "set", "Lean surface Set"),
        (r"∈|\bMembership\.mem\b|\bList\.Mem\b|\bSet\.Mem\b", "membership", "Lean surface membership"),
        (r"2\s*\*\s*[A-Za-z_][A-Za-z0-9_']*\s*\+\s*1", "odd_number", "Lean surface odd-number shape"),
        (r"\bOdd\b|\bNat\.Odd\b", "odd_number", "Lean surface odd predicate"),
        (r"\bEven\b|\bNat\.Even\b|2\s*\*\s*[A-Za-z_][A-Za-z0-9_']*(?!\s*\+)", "even_number", "Lean surface even-number shape"),
        (r"\bCommGroup\b", "commutative_group", "Lean surface CommGroup"),
        (r"\bCommGroup\b", "group", "Lean surface CommGroup"),
        (r"\bCommGroup\b", "commutativity", "Lean surface CommGroup"),
        (r"\bGroup\b", "group", "Lean surface Group"),
        (r"\bMonoid\b", "monoid", "Lean surface Monoid"),
        (r"\bSemigroup\b", "semigroup", "Lean surface Semigroup"),
        (
            r"\[(?:CommGroup|Group)\s+G\].*\([A-Za-z][A-Za-z0-9_']*\s*:\s*G\)",
            "group_element",
            "Lean surface group element binder",
        ),
        (r"⁻¹|\binv\b", "inverse", "Lean surface inverse"),
        (r"\*", "multiplication", "Lean surface multiplication"),
        (r"(^|[^A-Za-z0-9_])1([^A-Za-z0-9_]|$)", "identity_element", "Lean surface one"),
        (r"\^\s*2\b", "square", "Lean surface square power"),
        (r"\^", "power", "Lean surface power"),
        (r"=", "equality", "Lean surface equality"),
        (r"<|>|≤|≥", "order_relation", "Lean surface order operator"),
    ]:
        if re.search(pattern, lean_code):
            _add_occurrence(occurrences, concept_id, "lean_symbol", evidence, 0.75)


def _add_domain_occurrences(
    occurrences: list[ConceptOccurrence],
    text: str,
    source: str,
    evidence: str,
) -> None:
    lowered = text.lower()
    if re.search(r"\bNat\b|\bnatural number\b|\bnatural numbers\b", text, re.IGNORECASE):
        _add_occurrence(occurrences, "natural_number", source, evidence)
    if re.search(r"\bInt\b|\binteger\b|\bintegers\b", text, re.IGNORECASE):
        _add_occurrence(occurrences, "integer", source, evidence)
    if re.search(r"\bReal\b|\breal number\b|\breal numbers\b", text, re.IGNORECASE):
        _add_occurrence(occurrences, "real_number", source, evidence)
    if re.search(r"\bRat\b|\brational number\b|\brational numbers\b", text, re.IGNORECASE):
        _add_occurrence(occurrences, "rational_number", source, evidence)
    if "group_theory" in lowered:
        _add_occurrence(occurrences, "group", source, evidence)


def _positive_integer_count_nat_context(
    normalized_intent: Mapping[str, Any],
    lean_code: str,
) -> bool:
    text = _normalized_text(normalized_intent)
    variable_name = _positive_integer_count_variable(normalized_intent, text)
    if variable_name is None:
        return False
    if not _mentions_finite_sum(text):
        return False
    if not _mentions_finite_range_for_variable(text, variable_name):
        return False
    return (
        _lean_has_nat_binder(lean_code, variable_name)
        and _lean_has_positive_assumption_for_var(lean_code, variable_name)
        and _lean_has_finset_range_sum_for_var(lean_code, variable_name)
    )


def _positive_integer_count_variable(
    normalized_intent: Mapping[str, Any],
    text: str,
) -> str | None:
    evidence_text = _positive_integer_evidence_text(normalized_intent)
    for variable in _variables(normalized_intent):
        name = str(variable.get("name") or "")
        if not name:
            continue
        type_expr = str(variable.get("type") or "")
        role = str(variable.get("role") or "")
        if not _has_positive_integer_evidence(
            name=name,
            type_expr=type_expr,
            evidence_text=evidence_text,
        ):
            continue
        if _looks_like_count_role(role, text, name):
            return name
    if _has_positive_integer_evidence(
        name="n",
        type_expr="",
        evidence_text=evidence_text,
    ) and _looks_like_count_role("", text, "n"):
        return "n"
    return None


def _positive_integer_evidence_text(normalized_intent: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for key in ("assumptions", "formal_choices"):
        value = normalized_intent.get(key)
        if isinstance(value, list):
            parts.extend(str(item) for item in value)
    return " ".join(parts)


def _has_positive_integer_evidence(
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


def _mentions_positive_var(text: str, variable_name: str) -> bool:
    lowered = text.lower()
    name = re.escape(variable_name.lower())
    return bool(
        re.search(rf"\b{name}\b[^.;,\n]{{0,40}}\bpositive\b", lowered)
        or re.search(rf"\bpositive\b[^.;,\n]{{0,40}}\b{name}\b", lowered)
        or re.search(rf"\b0\s*<\s*{name}\b", lowered)
        or re.search(rf"\b{name}\s*>\s*0\b", lowered)
    )


def _looks_like_count_role(role: str, text: str, variable_name: str) -> bool:
    role_text = role.lower()
    if any(
        token in role_text
        for token in ("count", "quantity", "index", "length", "number")
    ):
        return True
    return _mentions_finite_range_for_variable(text, variable_name)


def _mentions_finite_sum(text: str) -> bool:
    return bool(re.search(r"\bsum(?:\b|_|\{)|∑|Finset\.sum|\.sum", text, re.IGNORECASE))


def _mentions_finite_range_for_variable(text: str, variable_name: str) -> bool:
    name = re.escape(variable_name)
    return bool(
        re.search(rf"\bfirst\s+{name}\b", text, re.IGNORECASE)
        or re.search(rf"\bFinset\.range\s+{name}\b", text, re.IGNORECASE)
        or re.search(rf"\brange\s+{name}\b", text, re.IGNORECASE)
        or re.search(rf"\b0\s+to\s+{name}\s*-\s*1\b", text, re.IGNORECASE)
        or re.search(r"\bindexed\s+sum\b", text, re.IGNORECASE)
        or re.search(r"\bfinite\s+sum\b", text, re.IGNORECASE)
    )


def _lean_statement_surface(lean_code: str) -> str:
    marker = re.search(r"(?<![A-Za-z0-9_'])theorem(?![A-Za-z0-9_'])", lean_code)
    if not marker:
        return lean_code
    body_marker = lean_code.find(":=", marker.end())
    return lean_code[marker.start() :] if body_marker == -1 else lean_code[marker.start() : body_marker]


def _lean_has_nat_binder(lean_code: str, variable_name: str) -> bool:
    statement = _lean_statement_surface(lean_code)
    name = re.escape(variable_name)
    return bool(re.search(rf"\({name}\s*:\s*Nat\)", statement))


def _lean_has_positive_assumption_for_var(lean_code: str, variable_name: str) -> bool:
    statement = _lean_statement_surface(lean_code)
    name = re.escape(variable_name)
    return bool(
        re.search(rf"\([^)]*:\s*0\s*<\s*{name}\s*\)", statement)
        or re.search(rf"\([^)]*:\s*{name}\s*>\s*0\s*\)", statement)
        or re.search(rf"\b0\s*<\s*{name}\b", statement)
        or re.search(rf"\b{name}\s*>\s*0\b", statement)
    )


def _lean_has_finset_range_sum_for_var(lean_code: str, variable_name: str) -> bool:
    statement = _lean_statement_surface(lean_code)
    name = re.escape(variable_name)
    return bool(
        re.search(rf"Finset\.range\s+{name}\b", statement)
        and re.search(r"\.sum|\bFinset\.sum\b", statement)
    )


def _positive_modifier_attaches_to_sequence(text: str) -> bool:
    return bool(
        re.search(
            r"\bpositive\s+odd\s+(?:integer|integers|number|numbers)\b",
            text,
        )
        or re.search(
            r"\bfirst\s+n\s+positive\s+odd\s+(?:integer|integers|number|numbers)\b",
            text,
        )
    )


def _mentions_sum(text: str) -> bool:
    return bool(re.search(r"\bsum(?:\b|_|\{)|∑|Finset\.sum|\.sum", text, re.IGNORECASE))


def _mentions_finite_range(text: str) -> bool:
    return bool(
        re.search(
            r"Finset\.range|\bfirst\s+n\b|\brange\b|k\s*=\s*0|0\s+to\s+n\s*-\s*1",
            text,
            re.IGNORECASE,
        )
    )


def _looks_group_context(text: str) -> bool:
    return bool(re.search(r"\bgroup\b|\bGroup\b|\bCommGroup\b|group_theory", text))


def _variables(normalized_intent: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    variables = normalized_intent.get("variables")
    if not isinstance(variables, list):
        return []
    return [item for item in variables if isinstance(item, Mapping)]


def _resolved_items(mathlib_context: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    if not isinstance(mathlib_context, Mapping):
        return []
    items = mathlib_context.get("resolved_items")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, Mapping)]


def _unresolved_symbols(mathlib_context: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(mathlib_context, Mapping):
        return []
    unresolved = mathlib_context.get("unresolved_symbols")
    if not isinstance(unresolved, list):
        return []
    return _ordered_unique(str(item) for item in unresolved if str(item))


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


def _add_occurrence(
    occurrences: list[ConceptOccurrence],
    concept_id: str,
    source: str,
    evidence: str,
    confidence: float = 1.0,
) -> None:
    key = (concept_id, source, evidence)
    if any((item.concept_id, item.source, item.evidence) == key for item in occurrences):
        return
    occurrences.append(
        ConceptOccurrence(
            concept_id=concept_id,
            source=source,
            evidence=evidence,
            confidence=confidence,
        )
    )


def _occurrence_ids(occurrences: list[ConceptOccurrence]) -> list[str]:
    return _ordered_unique(item.concept_id for item in occurrences)


def _implied_closure(
    concept_ids: set[str],
    graph: Mapping[str, ConceptNode],
) -> set[str]:
    closure = set(concept_ids)
    changed = True
    while changed:
        changed = False
        for concept_id in list(closure):
            node = graph.get(concept_id)
            if node is None:
                continue
            for implied in node.implies:
                if implied not in closure:
                    closure.add(implied)
                    changed = True
    return closure


def _has_inverse_capability(actual_closure: set[str]) -> bool:
    return bool(actual_closure.intersection({"inverse", "group", "commutative_group"}))


def _lean_has_positive_surface(lean_code: str) -> bool:
    return bool(re.search(r"0\s*<|>\s*0|≤|≥|<|>", lean_code))


def _dedupe_warning_dicts(warnings: list[JsonDict]) -> list[JsonDict]:
    result: list[JsonDict] = []
    seen: set[str] = set()
    for warning in warnings:
        key = repr(sorted(warning.items()))
        if key in seen:
            continue
        seen.add(key)
        result.append(warning)
    return result


def _ordered_unique(values: Any) -> list[str]:
    result: list[str] = []
    for value in values:
        item = str(value)
        if item not in result:
            result.append(item)
    return result
