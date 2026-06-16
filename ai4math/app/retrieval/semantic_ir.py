"""Semantic-IR-aware retrieval planning and deterministic reranking.

This module does not call Lean, Loogle, Mathlib search, LLM providers, or the
network. It converts validated theorem intent metadata into a small set of
retrieval requests and scores already-normalized retrieval candidates against
that intent.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from app.retrieval.models import (
    EXTERNAL_RETRIEVAL_SOURCES,
    RetrievedCandidate,
    RetrievalRequest,
    RetrievalSource,
    TRUSTED_DB_SOURCE,
)
from app.validation.semantic_ir import (
    MathlibHints,
    SemanticIR,
    SemanticIRValidationError,
)


JsonDict = dict[str, Any]
SemanticQueryKind = Literal[
    "canonical",
    "lean_shape",
    "mathlib_hints",
    "theorem_family",
]

DEFAULT_MAX_SEMANTIC_SUBQUERIES = 4
MAX_CONTEXT_ITEMS = 8
MAX_CONTEXT_TEXT_CHARS = 180
MAX_RAW_METADATA_ITEMS = 12
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_]+")
URL_PATTERN = re.compile(r"https?://\S+")


class SemanticRetrievalPlanError(ValueError):
    """Raised when semantic retrieval planning cannot use the supplied IR."""


@dataclass(frozen=True)
class DomainRetrievalHints:
    keywords: tuple[str, ...] = ()
    namespaces: tuple[str, ...] = ()
    imports: tuple[str, ...] = ()
    api_names: tuple[str, ...] = ()
    missing_api: tuple[str, ...] = ()


PROBABILITY_RANDOM_WALK_CATALOG: dict[str, tuple[str, ...]] = {
    "confirmed_modules": (
        "Mathlib.MeasureTheory.Measure.MeasureSpace",
        "Mathlib.MeasureTheory.Measure.Typeclasses.Probability",
        "Mathlib.Probability.ProbabilityMassFunction.Basic",
        "Mathlib.Probability.Independence.Basic",
        "Mathlib.Probability.Process.HittingTime",
        "Mathlib.Probability.Kernel.Basic",
        "Mathlib.Probability.BorelCantelli",
        "Mathlib.Data.Fin.Basic",
        "Mathlib.Data.Int.Basic",
        "Mathlib.Data.Set.Basic",
    ),
    "confirmed_identifiers": (
        "MeasureTheory.Measure",
        "MeasureTheory.IsProbabilityMeasure",
        "MeasureTheory.ae",
        "MeasurableSet",
        "PMF",
        "Indep",
        "IndepFun",
        "iIndepFun",
        "ProbabilityTheory.Kernel",
        "ProbabilityTheory.IsMarkovKernel",
        "MeasureTheory.hittingBtwn",
        "MeasureTheory.hittingAfter",
        "Filter.Eventually",
        "Fin",
        "Int",
        "Set.range",
    ),
    "missing_api": (
        "No local Mathlib simple symmetric random walk on Z^d API was found.",
        "No local Mathlib Polya recurrence theorem identifier was found.",
        "No local Mathlib canonical recurrence/transience predicate for random walks was found.",
        "No local Mathlib MarkovChain structure matching discrete-time chains was found.",
    ),
}


DOMAIN_RETRIEVAL_HINTS: dict[str, DomainRetrievalHints] = {
    "number_theory": DomainRetrievalHints(
        keywords=("prime", "divisibility", "modular arithmetic", "congruence"),
        namespaces=("Nat", "Int", "ZMod"),
        api_names=("Nat.Prime", "Nat.ModEq", "Prime", "Modeq"),
    ),
    "group_theory": DomainRetrievalHints(
        keywords=("group", "subgroup", "homomorphism", "quotient", "isomorphism"),
        namespaces=("Subgroup", "MonoidHom", "QuotientGroup"),
        api_names=("Group", "Subgroup", "MulEquiv", "MonoidHom"),
    ),
    "abstract_algebra": DomainRetrievalHints(
        keywords=("algebraic structure", "ring", "group", "module", "isomorphism"),
        namespaces=("Subgroup", "RingHom", "LinearMap", "Ideal"),
        api_names=("Group", "Ring", "CommRing", "MulEquiv", "RingEquiv"),
    ),
    "ring_theory": DomainRetrievalHints(
        keywords=("ring", "ideal", "polynomial", "commutative ring"),
        namespaces=("Ideal", "Polynomial", "RingHom"),
        api_names=("CommRing", "Ideal", "Polynomial"),
    ),
    "linear_algebra": DomainRetrievalHints(
        keywords=("linear map", "matrix", "basis", "dimension", "rank", "kernel"),
        namespaces=("LinearMap", "Matrix", "Module"),
        api_names=("LinearMap", "Matrix", "finrank", "Module.finrank"),
    ),
    "topology": DomainRetrievalHints(
        keywords=("topological space", "continuous", "compact", "connected", "image"),
        namespaces=("Set", "Filter", "TopologicalSpace"),
        api_names=("Continuous", "IsCompact", "IsConnected", "Set.image"),
    ),
    "analysis": DomainRetrievalHints(
        keywords=("limit", "continuity", "convergence", "uniform", "filter"),
        namespaces=("Filter", "Metric", "UniformSpace"),
        api_names=("Tendsto", "Continuous", "UniformSpace"),
    ),
    "real_analysis": DomainRetrievalHints(
        keywords=("real", "sequence", "limit", "continuous", "integral"),
        namespaces=("Real", "Filter", "Metric"),
        api_names=("Real", "Tendsto", "Continuous"),
    ),
    "measure_theory": DomainRetrievalHints(
        keywords=("measure", "measurable", "almost everywhere", "integral"),
        namespaces=("MeasureTheory", "Filter"),
        api_names=("Measure", "Kernel", "MeasurableSet", "AEStronglyMeasurable", "ae", "ENNReal"),
    ),
    "probability": DomainRetrievalHints(
        keywords=(
            "probability",
            "measure",
            "random variable",
            "almost surely",
            "independent",
            "Markov",
            "transition kernel",
        ),
        namespaces=("MeasureTheory", "ProbabilityTheory", "Filter"),
        imports=(
            "Mathlib.MeasureTheory.Measure.Typeclasses.Probability",
            "Mathlib.Probability.ProbabilityMassFunction.Basic",
            "Mathlib.Probability.Independence.Basic",
            "Mathlib.Probability.Process.HittingTime",
            "Mathlib.Probability.Kernel.Basic",
            "Mathlib.Probability.BorelCantelli",
        ),
        api_names=(
            "Measure",
            "IsProbabilityMeasure",
            "Kernel",
            "IsMarkovKernel",
            "PMF",
            "Indep",
            "IndepFun",
            "iIndepFun",
            "ae",
            "hittingAfter",
            "hittingBtwn",
            "Tendsto",
            "ENNReal",
        ),
    ),
    "random_walk": DomainRetrievalHints(
        keywords=(
            "random walk",
            "simple symmetric random walk",
            "Markov chain",
            "Markov",
            "transition law",
            "state space",
            "integer lattice",
            "Z^d",
            "lattice",
            "dimension",
            "recurrent",
            "recurrence",
            "transient",
            "transience",
            "return probability",
            "probability",
            "measure",
        ),
        namespaces=("MeasureTheory", "ProbabilityTheory", "Fin", "Int", "Pi"),
        imports=(
            "Mathlib.MeasureTheory.Measure.Typeclasses.Probability",
            "Mathlib.Probability.ProbabilityMassFunction.Basic",
            "Mathlib.Probability.Process.HittingTime",
            "Mathlib.Probability.Kernel.Basic",
            "Mathlib.Data.Fin.Basic",
            "Mathlib.Data.Int.Basic",
        ),
        api_names=(
            "Measure",
            "IsProbabilityMeasure",
            "Kernel",
            "IsMarkovKernel",
            "PMF",
            "ae",
            "hittingAfter",
            "hittingBtwn",
            "Filter.Eventually",
            "Fin",
            "Int",
            "Pi",
        ),
        missing_api=PROBABILITY_RANDOM_WALK_CATALOG["missing_api"],
    ),
    "graph_theory": DomainRetrievalHints(
        keywords=("simple graph", "finite graph", "edge", "clique", "degree"),
        namespaces=("SimpleGraph", "Finset"),
        api_names=("SimpleGraph", "SimpleGraph.IsClique", "Fintype.card"),
    ),
    "combinatorics": DomainRetrievalHints(
        keywords=("finite", "coloring", "Finset", "cardinality", "injective"),
        namespaces=("Finset", "Fintype", "Function"),
        api_names=("Finset.card", "Fintype.card", "Function.Injective"),
    ),
    "order_theory": DomainRetrievalHints(
        keywords=("order", "monotone", "fixed point", "complete lattice"),
        namespaces=("Order", "Set"),
        api_names=("Monotone", "CompleteLattice", "OrderIso"),
    ),
    "lattice_theory": DomainRetrievalHints(
        keywords=("lattice", "integer lattice", "complete lattice", "distributive", "lower set"),
        namespaces=("Order", "Set"),
        api_names=("Lattice", "CompleteLattice", "DistributiveLattice", "OrderIso"),
    ),
    "set_theory": DomainRetrievalHints(
        keywords=("set", "subset", "image", "union", "finite set"),
        namespaces=("Set", "Finset"),
        api_names=("Set", "Finset", "Set.image"),
    ),
}


@dataclass(frozen=True)
class SemanticRetrievalContext:
    theorem_id: str
    domain_tags: list[str]
    theorem_family: str
    imports: list[str] = field(default_factory=list)
    namespaces: list[str] = field(default_factory=list)
    structures: list[str] = field(default_factory=list)
    theorem_names: list[str] = field(default_factory=list)
    api_names: list[str] = field(default_factory=list)
    expression_hints: list[str] = field(default_factory=list)
    target_lean_shape_hints: list[str] = field(default_factory=list)
    assumption_kinds: list[str] = field(default_factory=list)
    conclusion_kind: str | None = None
    conclusion_strength: str | None = None
    ambiguity_topics: list[str] = field(default_factory=list)
    missing_api: list[str] = field(default_factory=list)
    probability_catalog: JsonDict = field(default_factory=dict)

    @classmethod
    def from_ir(cls, ir: SemanticIR) -> "SemanticRetrievalContext":
        domain_hints = _domain_hints(ir.domain_tags)
        probability_terms = _probability_ir_terms(ir)
        probability_imports = _probability_ir_imports(ir)
        missing_api = _bounded_unique(
            [
                *domain_hints.missing_api,
                *_probability_ir_missing_api(ir),
            ],
            limit=12,
        )
        return cls(
            theorem_id=ir.theorem_id,
            domain_tags=_unique_sorted(ir.domain_tags),
            theorem_family=ir.theorem_family,
            imports=_bounded_unique(
                [*ir.mathlib_hints.imports, *domain_hints.imports, *probability_imports]
            ),
            namespaces=_bounded_unique(
                [*ir.mathlib_hints.namespaces, *domain_hints.namespaces]
            ),
            structures=_bounded_unique(ir.mathlib_hints.structures),
            theorem_names=_bounded_unique(ir.mathlib_hints.theorem_names),
            api_names=_bounded_unique(
                [*ir.mathlib_hints.api_names, *domain_hints.api_names, *probability_terms]
            ),
            expression_hints=_bounded_unique(
                [
                    *ir.mathlib_hints.expression_hints,
                    *ir.conclusion.expression_hints,
                    *domain_hints.keywords,
                    *probability_terms,
                ]
            ),
            target_lean_shape_hints=_bounded_unique(ir.target_lean_shape_hints),
            assumption_kinds=_bounded_unique(assumption.kind for assumption in ir.assumptions),
            conclusion_kind=ir.conclusion.kind,
            conclusion_strength=ir.conclusion.strength,
            ambiguity_topics=_bounded_unique(note.topic for note in ir.ambiguity_notes),
            missing_api=missing_api,
            probability_catalog=(
                {
                    "confirmed_modules": list(PROBABILITY_RANDOM_WALK_CATALOG["confirmed_modules"]),
                    "confirmed_identifiers": list(PROBABILITY_RANDOM_WALK_CATALOG["confirmed_identifiers"]),
                    "missing_api": list(missing_api),
                }
                if {"probability", "random_walk"} & set(ir.domain_tags)
                else {}
            ),
        )

    def to_dict(self) -> JsonDict:
        return _drop_empty(asdict(self))


@dataclass(frozen=True)
class SemanticRetrievalQuery:
    query_type: SemanticQueryKind
    text: str
    weight: float
    domain: str | None
    normalized_intent: JsonDict
    semantic_terms: list[str] = field(default_factory=list)

    def to_request(self, *, top_k: int) -> RetrievalRequest:
        return RetrievalRequest(
            canonical_english=self.text,
            domain=self.domain,
            normalized_intent=self.normalized_intent,
            top_k=top_k,
        )

    def to_dict(self) -> JsonDict:
        return {
            "query_type": self.query_type,
            "text": self.text,
            "weight": self.weight,
            "domain": self.domain,
            "normalized_intent": dict(self.normalized_intent),
            "semantic_terms": list(self.semantic_terms),
        }


@dataclass(frozen=True)
class SemanticRetrievalPlan:
    canonical_english: str
    top_k: int
    semantic_ir: SemanticIR
    context: SemanticRetrievalContext
    queries: list[SemanticRetrievalQuery]
    max_subqueries: int = DEFAULT_MAX_SEMANTIC_SUBQUERIES

    def to_dict(self) -> JsonDict:
        return {
            "canonical_english": self.canonical_english,
            "top_k": self.top_k,
            "semantic_ir": {
                "theorem_id": self.semantic_ir.theorem_id,
                "domain_tags": list(self.semantic_ir.domain_tags),
                "theorem_family": self.semantic_ir.theorem_family,
                "conclusion_kind": self.semantic_ir.conclusion.kind,
            },
            "context": self.context.to_dict(),
            "queries": [query.to_dict() for query in self.queries],
            "max_subqueries": self.max_subqueries,
        }


@dataclass(frozen=True)
class SemanticCandidateScore:
    score: float
    base_score: float
    semantic_score: float
    source_priority: float
    signals: list[str]
    matched_terms: list[str]

    def to_dict(self) -> JsonDict:
        return {
            "score": self.score,
            "base_score": self.base_score,
            "semantic_score": self.semantic_score,
            "source_priority": self.source_priority,
            "signals": list(self.signals),
            "matched_terms": list(self.matched_terms),
        }


def build_semantic_retrieval_plan(
    *,
    semantic_ir: SemanticIR | Mapping[str, Any] | str,
    canonical_english: str | None = None,
    normalized_intent: Mapping[str, Any] | None = None,
    top_k: int = 5,
    max_subqueries: int = DEFAULT_MAX_SEMANTIC_SUBQUERIES,
) -> SemanticRetrievalPlan:
    """Build a bounded deterministic semantic retrieval plan."""

    ir = coerce_semantic_ir(semantic_ir)
    max_queries = min(max(int(max_subqueries), 1), DEFAULT_MAX_SEMANTIC_SUBQUERIES)
    bounded_top_k = min(max(int(top_k), 0), 20)
    resolved_canonical = _clean_text(canonical_english or ir.canonical_statement)
    context = SemanticRetrievalContext.from_ir(ir)
    primary_domain = ir.domain_tags[0] if ir.domain_tags else None
    base_intent = _semantic_normalized_intent(ir, normalized_intent)

    query_specs: list[tuple[SemanticQueryKind, float, list[str]]] = [
        (
            "canonical",
            1.0,
            [
                resolved_canonical,
                ir.canonical_statement,
                ir.conclusion.statement,
                *_assumption_statements(ir),
                *_ambiguity_text(ir),
            ],
        ),
        (
            "lean_shape",
            0.92,
            [
                *_variable_shape_text(ir),
                *_quantifier_text(ir),
                *_assumption_mathlib_hints(ir),
                ir.conclusion.statement,
                *ir.conclusion.expression_hints,
                *ir.target_lean_shape_hints,
            ],
        ),
        (
            "mathlib_hints",
            0.88,
            [
                *_mathlib_hint_text(ir.mathlib_hints),
                *_domain_hint_text(ir.domain_tags),
                *ir.conclusion.expression_hints,
            ],
        ),
        (
            "theorem_family",
            0.84,
            [
                ir.theorem_family,
                *_humanized_identifiers([ir.theorem_family]),
                *ir.domain_tags,
                *_variable_role_text(ir),
                *_assumption_kind_text(ir),
                ir.conclusion.kind,
                ir.conclusion.strength,
                ir.conclusion.statement,
            ],
        ),
    ]

    queries: list[SemanticRetrievalQuery] = []
    seen_text: set[str] = set()
    for query_type, weight, parts in query_specs:
        text = _compact_query(parts)
        norm = _norm_text(text)
        if not text or norm in seen_text:
            continue
        seen_text.add(norm)
        semantic_terms = _query_terms(query_type, ir, text)
        query_intent = dict(base_intent)
        query_intent["semantic_retrieval"] = {
            "query_type": query_type,
            "theorem_id": ir.theorem_id,
            "theorem_family": ir.theorem_family,
            "domain_tags": list(ir.domain_tags),
            "mathlib_context": context.to_dict(),
        }
        if query_type == "mathlib_hints":
            query_intent["formal_choices"] = _bounded_unique(
                [
                    *query_intent.get("formal_choices", []),
                    *context.imports,
                    *context.namespaces,
                    *context.api_names,
                    *context.expression_hints,
                    *context.missing_api,
                ],
                limit=16,
            )
        queries.append(
            SemanticRetrievalQuery(
                query_type=query_type,
                text=text,
                weight=weight,
                domain=primary_domain,
                normalized_intent=query_intent,
                semantic_terms=semantic_terms,
            )
        )
        if len(queries) >= max_queries:
            break

    if not queries:
        raise SemanticRetrievalPlanError("semantic IR produced no retrieval queries")

    return SemanticRetrievalPlan(
        canonical_english=resolved_canonical,
        top_k=bounded_top_k,
        semantic_ir=ir,
        context=context,
        queries=queries,
        max_subqueries=max_queries,
    )


def coerce_semantic_ir(value: SemanticIR | Mapping[str, Any] | str) -> SemanticIR:
    if isinstance(value, SemanticIR):
        return value
    if isinstance(value, str):
        try:
            return SemanticIR.from_json(value)
        except SemanticIRValidationError as exc:
            raise SemanticRetrievalPlanError(str(exc)) from exc
    if isinstance(value, Mapping):
        try:
            return SemanticIR.from_dict(value, path="semantic_ir")
        except SemanticIRValidationError as exc:
            raise SemanticRetrievalPlanError(str(exc)) from exc
    raise SemanticRetrievalPlanError(
        f"semantic IR must be an object or JSON string, got {type(value).__name__}"
    )


def score_candidate_for_semantic_ir(
    candidate: RetrievedCandidate,
    plan: SemanticRetrievalPlan,
    *,
    observed_query_types: Sequence[str] = (),
) -> SemanticCandidateScore:
    """Compute a transparent deterministic semantic relevance score."""

    candidate_text = _candidate_text(candidate)
    candidate_tokens = _tokens(candidate_text)
    name_tokens = _tokens(candidate.name or "")
    import_text = candidate.import_module or ""
    import_tokens = _tokens(import_text)

    domain_terms = _domain_terms(plan.semantic_ir.domain_tags)
    family_terms = _tokens(
        " ".join([plan.semantic_ir.theorem_family, *_humanized_identifiers([plan.semantic_ir.theorem_family])])
    )
    object_terms = _object_terms(plan.semantic_ir)
    assumption_terms = _assumption_terms(plan.semantic_ir)
    conclusion_terms = _conclusion_terms(plan.semantic_ir)
    import_terms = _tokens(
        " ".join([*plan.context.imports, *plan.context.namespaces])
    )
    api_terms = _tokens(
        " ".join(
            [
                *plan.context.theorem_names,
                *plan.context.api_names,
                *plan.context.structures,
                *plan.context.expression_hints,
            ]
        )
    )

    components: list[float] = []
    signals: list[str] = []
    matched_terms: set[str] = set()

    def add_component(
        label: str,
        terms: set[str],
        *,
        weight: float,
        tokens: set[str] | None = None,
        minimum: float = 0.0,
    ) -> None:
        target_tokens = tokens if tokens is not None else candidate_tokens
        overlap = terms & target_tokens
        if terms and overlap:
            ratio = len(overlap) / max(len(terms), 1)
            value = min(weight, minimum + ratio * (weight * 0.45) + len(overlap) * 0.025)
            components.append(value)
            signals.append(f"{label} match: {', '.join(sorted(overlap)[:6])}")
            matched_terms.update(overlap)

    add_component("domain", domain_terms, weight=0.18, minimum=0.08)
    add_component("theorem family", family_terms, weight=0.14, minimum=0.06)
    add_component("object/type", object_terms, weight=0.18, minimum=0.06)
    add_component("assumption", assumption_terms, weight=0.14, minimum=0.05)
    add_component("conclusion", conclusion_terms, weight=0.18, minimum=0.07)
    add_component(
        "import/namespace",
        import_terms,
        weight=0.09,
        tokens=candidate_tokens | import_tokens,
        minimum=0.04,
    )
    add_component(
        "Mathlib API/name",
        api_terms,
        weight=0.16,
        tokens=candidate_tokens | name_tokens | import_tokens,
        minimum=0.06,
    )

    if observed_query_types:
        query_bonus = min(0.08, 0.02 * len(set(observed_query_types)))
        components.append(query_bonus)
        signals.append(
            "matched semantic subqueries: "
            + ", ".join(sorted(set(observed_query_types)))
        )

    semantic_score = min(1.0, sum(components))
    source_priority = _source_priority(candidate.source)
    base_score = min(max(float(candidate.score), 0.0), 1.0)
    final_score = min(
        1.0,
        base_score * 0.45 + semantic_score * 0.45 + source_priority,
    )
    if not signals:
        signals.append("no strong semantic IR signal")
    return SemanticCandidateScore(
        score=round(final_score, 4),
        base_score=round(base_score, 4),
        semantic_score=round(semantic_score, 4),
        source_priority=round(source_priority, 4),
        signals=_bounded_unique(signals, limit=10),
        matched_terms=_bounded_unique(sorted(matched_terms), limit=24),
    )


def semantic_candidate_key(candidate: RetrievedCandidate) -> tuple[str, str, str, str]:
    return (
        candidate.source,
        _norm_text(candidate.name or ""),
        _norm_text(candidate.lean_type or ""),
        _norm_text(candidate.import_module or ""),
    )


def with_semantic_metadata(
    candidate: RetrievedCandidate,
    *,
    plan: SemanticRetrievalPlan,
    score: SemanticCandidateScore,
    observed_query_types: Sequence[str],
    observed_original_scores: Sequence[float],
) -> RetrievedCandidate:
    raw_result = sanitize_raw_result(candidate.raw_result)
    raw_result["semantic_retrieval"] = {
        "theorem_id": plan.semantic_ir.theorem_id,
        "domain_tags": list(plan.semantic_ir.domain_tags),
        "theorem_family": plan.semantic_ir.theorem_family,
        "matched_query_types": sorted(set(observed_query_types)),
        "original_scores": [
            round(float(item), 4) for item in list(observed_original_scores)[:MAX_RAW_METADATA_ITEMS]
        ],
        "score": score.to_dict(),
        "context": plan.context.to_dict(),
    }
    why = _merge_relevance(candidate.why_relevant, score.signals)
    return RetrievedCandidate(
        source=candidate.source,
        name=candidate.name,
        lean_type=candidate.lean_type,
        import_module=candidate.import_module,
        score=score.score,
        why_relevant=why,
        raw_result=raw_result,
    )


def sanitize_raw_result(raw_result: Mapping[str, Any]) -> JsonDict:
    compacted = _sanitize_value(raw_result, depth=0)
    return dict(compacted) if isinstance(compacted, Mapping) else {}


def sanitize_warning_details(details: Mapping[str, Any]) -> JsonDict:
    sanitized = _sanitize_value(details, depth=0)
    return dict(sanitized) if isinstance(sanitized, Mapping) else {}


def sanitize_error_text(text: str) -> str:
    without_urls = URL_PATTERN.sub("[redacted-url]", text)
    for marker in ("api_key", "apikey", "authorization", "token", "secret", "password"):
        without_urls = re.sub(
            rf"{marker}\s*[:=]\s*\S+",
            f"{marker}=[redacted]",
            without_urls,
            flags=re.IGNORECASE,
        )
    for env_name in ("OPENAI_API_KEY", "AI4MATH_API_KEYS", "AUTHORIZATION"):
        without_urls = without_urls.replace(env_name, "[redacted-env]")
    return without_urls[:500]


def _semantic_normalized_intent(
    ir: SemanticIR,
    normalized_intent: Mapping[str, Any] | None,
) -> JsonDict:
    base = dict(normalized_intent or {})
    return {
        "domain": base.get("domain") or (ir.domain_tags[0] if ir.domain_tags else None),
        "variables": [variable.to_dict() for variable in ir.variables],
        "assumptions": [assumption.statement for assumption in ir.assumptions],
        "claim": ir.conclusion.statement,
        "formal_choices": _bounded_unique(
            [
                *base.get("formal_choices", []),
                *ir.target_lean_shape_hints,
                *ir.mathlib_hints.expression_hints,
                *ir.conclusion.expression_hints,
                *_probability_ir_terms(ir),
                *_probability_ir_missing_api(ir),
            ],
            limit=16,
        ),
        "ambiguities": [
            note.description for note in ir.ambiguity_notes
        ],
        "semantic_ir_summary": {
            "theorem_id": ir.theorem_id,
            "domain_tags": list(ir.domain_tags),
            "theorem_family": ir.theorem_family,
            "conclusion_kind": ir.conclusion.kind,
            "assumption_kinds": [assumption.kind for assumption in ir.assumptions],
            "probability_ir": (
                ir.probability_ir.to_dict()
                if ir.probability_ir is not None
                else None
            ),
        },
    }


def _domain_hints(domain_tags: Sequence[str]) -> DomainRetrievalHints:
    keywords: list[str] = []
    namespaces: list[str] = []
    imports: list[str] = []
    api_names: list[str] = []
    missing_api: list[str] = []
    for tag in domain_tags:
        hints = DOMAIN_RETRIEVAL_HINTS.get(tag)
        if hints is None:
            continue
        keywords.extend(hints.keywords)
        namespaces.extend(hints.namespaces)
        imports.extend(hints.imports)
        api_names.extend(hints.api_names)
        missing_api.extend(hints.missing_api)
    return DomainRetrievalHints(
        keywords=tuple(_bounded_unique(keywords, limit=24)),
        namespaces=tuple(_bounded_unique(namespaces, limit=16)),
        imports=tuple(_bounded_unique(imports, limit=8)),
        api_names=tuple(_bounded_unique(api_names, limit=24)),
        missing_api=tuple(_bounded_unique(missing_api, limit=12)),
    )


def _domain_hint_text(domain_tags: Sequence[str]) -> list[str]:
    hints = _domain_hints(domain_tags)
    return [
        *domain_tags,
        *hints.keywords,
        *hints.namespaces,
        *hints.imports,
        *hints.api_names,
        *hints.missing_api,
    ]


def _mathlib_hint_text(hints: MathlibHints) -> list[str]:
    return [
        *hints.imports,
        *hints.namespaces,
        *hints.structures,
        *hints.theorem_names,
        *hints.api_names,
        *hints.expression_hints,
    ]


def _variable_shape_text(ir: SemanticIR) -> list[str]:
    parts: list[str] = []
    for variable in ir.variables:
        parts.append(
            " ".join(
                _drop_blank(
                    [
                        variable.name,
                        variable.type,
                        variable.role,
                        variable.domain,
                        variable.description,
                        *variable.properties,
                    ]
                )
            )
        )
    return parts


def _variable_role_text(ir: SemanticIR) -> list[str]:
    parts: list[str] = []
    for variable in ir.variables:
        parts.extend(
            _drop_blank(
                [
                    variable.role,
                    variable.domain,
                    *variable.properties,
                    *_humanized_identifiers([variable.role, variable.type]),
                ]
            )
        )
    return parts


def _quantifier_text(ir: SemanticIR) -> list[str]:
    return [
        " ".join([quantifier.kind, *quantifier.variables, quantifier.scope])
        for quantifier in sorted(ir.quantifiers, key=lambda item: item.order)
    ]


def _assumption_statements(ir: SemanticIR) -> list[str]:
    return [assumption.statement for assumption in ir.assumptions]


def _assumption_mathlib_hints(ir: SemanticIR) -> list[str]:
    parts: list[str] = []
    for assumption in ir.assumptions:
        parts.extend([assumption.kind, assumption.statement, *assumption.mathlib_hints])
    return parts


def _assumption_kind_text(ir: SemanticIR) -> list[str]:
    return [
        text
        for assumption in ir.assumptions
        for text in [assumption.kind, *_humanized_identifiers([assumption.kind])]
    ]


def _probability_ir_terms(ir: SemanticIR) -> list[str]:
    probability_ir = ir.probability_ir
    if probability_ir is None:
        return []
    data = probability_ir.to_dict()
    terms: list[str] = []
    for key, value in data.items():
        if key == "missing_api":
            continue
        terms.append(key)
        terms.extend(_flatten_probability_value(value))
    return _bounded_unique(terms, limit=40)


def _probability_ir_imports(ir: SemanticIR) -> list[str]:
    if not ({"probability", "random_walk"} & set(ir.domain_tags)):
        return []
    return list(PROBABILITY_RANDOM_WALK_CATALOG["confirmed_modules"])


def _probability_ir_missing_api(ir: SemanticIR) -> list[str]:
    probability_ir = ir.probability_ir
    if probability_ir is None:
        return []
    return list(probability_ir.missing_api)


def _flatten_probability_value(value: Any) -> list[str]:
    if isinstance(value, Mapping):
        parts: list[str] = []
        for key, item in value.items():
            parts.append(str(key))
            parts.extend(_flatten_probability_value(item))
        return parts
    if isinstance(value, list):
        return [
            item
            for entry in value
            for item in _flatten_probability_value(entry)
        ]
    if value is None:
        return []
    return [str(value)]


def _ambiguity_text(ir: SemanticIR) -> list[str]:
    return [
        " ".join(_drop_blank([note.topic, note.description, note.resolution]))
        for note in ir.ambiguity_notes
    ]


def _query_terms(query_type: str, ir: SemanticIR, text: str) -> list[str]:
    terms = _tokens(text)
    if query_type == "mathlib_hints":
        terms |= _tokens(" ".join(_mathlib_hint_text(ir.mathlib_hints)))
        terms |= _tokens(" ".join(_probability_ir_terms(ir)))
    if query_type == "theorem_family":
        terms |= _tokens(ir.theorem_family)
    return _bounded_unique(sorted(terms), limit=32)


def _compact_query(parts: Iterable[Any]) -> str:
    return _clean_text(" ".join(str(part) for part in parts if str(part).strip()))


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _norm_text(text: str) -> str:
    return " ".join(sorted(_tokens(text)))


def _tokens(text: str) -> set[str]:
    return {
        token.lower()
        for token in TOKEN_PATTERN.findall(text)
        if len(token) > 1 and token.lower() not in _STOPWORDS
    }


def _drop_blank(items: Iterable[Any]) -> list[str]:
    return [str(item).strip() for item in items if str(item or "").strip()]


def _bounded_unique(items: Iterable[Any], *, limit: int = MAX_CONTEXT_ITEMS) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for item in items:
        text = _clean_text(str(item))
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(text[:MAX_CONTEXT_TEXT_CHARS])
        if len(unique) >= limit:
            break
    return unique


def _unique_sorted(items: Iterable[str]) -> list[str]:
    return sorted({item for item in items if item})


def _humanized_identifiers(items: Iterable[str]) -> list[str]:
    humanized: list[str] = []
    for item in items:
        text = re.sub(r"([a-z])([A-Z])", r"\1 \2", item)
        text = text.replace("_", " ").replace(".", " ")
        if text != item:
            humanized.append(text)
    return humanized


def _candidate_text(candidate: RetrievedCandidate) -> str:
    raw = sanitize_raw_result(candidate.raw_result)
    raw_parts: list[str] = []
    for key in (
        "name",
        "declaration",
        "type",
        "signature",
        "module",
        "description",
        "doc",
        "matched_tokens",
    ):
        value = raw.get(key)
        if value is not None:
            raw_parts.append(str(value))
    return " ".join(
        _drop_blank(
            [
                candidate.name,
                candidate.lean_type,
                candidate.import_module,
                candidate.why_relevant,
                *raw_parts,
            ]
        )
    )


def _domain_terms(domain_tags: Sequence[str]) -> set[str]:
    hints = _domain_hints(domain_tags)
    return _tokens(
        " ".join(
            [
                *domain_tags,
                *_humanized_identifiers(domain_tags),
                *hints.keywords,
                *hints.namespaces,
                *hints.api_names,
            ]
        )
    )


def _object_terms(ir: SemanticIR) -> set[str]:
    return _tokens(
        " ".join(
            [
                *_variable_shape_text(ir),
                *_variable_role_text(ir),
                *ir.target_lean_shape_hints,
                *_probability_ir_terms(ir),
            ]
        )
    )


def _assumption_terms(ir: SemanticIR) -> set[str]:
    return _tokens(" ".join([*_assumption_statements(ir), *_assumption_kind_text(ir)]))


def _conclusion_terms(ir: SemanticIR) -> set[str]:
    return _tokens(
        " ".join(
            [
                ir.conclusion.kind,
                ir.conclusion.strength,
                ir.conclusion.statement,
                *ir.conclusion.expression_hints,
                *_probability_ir_terms(ir),
            ]
        )
    )


def _source_priority(source: RetrievalSource) -> float:
    if source == TRUSTED_DB_SOURCE:
        return 0.10
    if source in EXTERNAL_RETRIEVAL_SOURCES:
        return 0.04
    return 0.02


def _merge_relevance(existing: str, signals: Sequence[str]) -> str:
    pieces = _bounded_unique([existing, *signals], limit=8)
    return "; ".join(pieces)[:700]


def _sanitize_value(value: Any, *, depth: int) -> Any:
    if depth >= 4:
        return _summarize_value(value)
    if isinstance(value, Mapping):
        result: JsonDict = {}
        for key, item_value in list(value.items())[:MAX_RAW_METADATA_ITEMS]:
            key_text = str(key)
            if _sensitive_key(key_text):
                continue
            sanitized = _sanitize_value(item_value, depth=depth + 1)
            if sanitized is not None:
                result[key_text] = sanitized
        return result
    if isinstance(value, list):
        return [
            item
            for item in (_sanitize_value(item, depth=depth + 1) for item in value[:MAX_RAW_METADATA_ITEMS])
            if item is not None
        ]
    if isinstance(value, tuple):
        return _sanitize_value(list(value), depth=depth)
    if isinstance(value, str):
        sanitized = sanitize_error_text(value)
        if sanitized == "[redacted-url]" or URL_PATTERN.search(value):
            return None
        return sanitized[:MAX_CONTEXT_TEXT_CHARS]
    return value


def _summarize_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {"_truncated_nested_mapping": len(value)}
    if isinstance(value, (list, tuple)):
        return {"_truncated_nested_sequence": len(value)}
    if isinstance(value, str):
        return sanitize_error_text(value)[:MAX_CONTEXT_TEXT_CHARS]
    return value


def _sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(
        marker in lowered
        for marker in (
            "url",
            "uri",
            "endpoint",
            "base_url",
            "api_key",
            "apikey",
            "authorization",
            "token",
            "secret",
            "password",
            "env",
        )
    )


def _drop_empty(data: Mapping[str, Any]) -> JsonDict:
    return {
        key: value
        for key, value in data.items()
        if value is not None and value != [] and value != {}
    }


_STOPWORDS = {
    "and",
    "are",
    "for",
    "from",
    "has",
    "have",
    "into",
    "such",
    "that",
    "the",
    "then",
    "this",
    "with",
    "every",
    "there",
    "exists",
    "forall",
    "using",
}
