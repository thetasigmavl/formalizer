"""Offline hard-theorem Semantic IR audit and drift regression gate.

This module is an offline quality gate. It inspects the hard theorem
benchmark's expected Semantic IR, semantic retrieval plans, formalizer request
payloads, and repair request payloads without calling LLM providers, Lean,
Loogle, Mathlib search, network services, or environment files.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from app.core.formalization_context import (
    build_formalization_context,
    compact_normalized_intent_for_formalizer,
    compress_retrieved_candidates_for_formalizer,
)
from app.core.repair import RepairPolicy, sanitize_repair_error_details
from app.lean.imports import plan_import_candidates
from app.llm.schemas import FormalizerRequest, RepairRequest
from app.retrieval.semantic_ir import (
    DEFAULT_MAX_SEMANTIC_SUBQUERIES,
    SemanticRetrievalPlanError,
    build_semantic_retrieval_plan,
)
from app.validation.semantic_ir import (
    CONCLUSION_STRENGTH_RANK,
    HardTheoremBenchmarkRow,
    SemanticIR,
    load_hard_theorem_benchmark_jsonl,
    validate_hard_theorem_benchmark_rows,
)


JsonDict = dict[str, Any]
SENSITIVE_PATTERN = re.compile(
    r"(https?://\S+|OPENAI_API_KEY|AI4MATH_[A-Z0-9_]*|"
    r"Authorization|api[_-]?key\s*[:=]\s*\S+|token\s*[:=]\s*\S+|"
    r"secret\s*[:=]\s*\S+|password\s*[:=]\s*\S+|sk-[A-Za-z0-9_-]+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AuditDiagnostic:
    category: str
    message: str
    path: str | None = None
    evidence: JsonDict = field(default_factory=dict)

    def to_dict(self) -> JsonDict:
        return _drop_empty(asdict(self))


@dataclass(frozen=True)
class AuditSignal:
    name: str
    passed: bool
    details: JsonDict = field(default_factory=dict)

    def to_dict(self) -> JsonDict:
        return _drop_empty(asdict(self))


@dataclass(frozen=True)
class HardTheoremAuditCaseResult:
    case_id: str
    domain: str
    difficulty: str
    passed: bool
    issue_count: int
    warning_count: int
    issues: list[AuditDiagnostic]
    warnings: list[AuditDiagnostic]
    checked_signals: list[AuditSignal]

    def to_dict(self) -> JsonDict:
        return {
            "case_id": self.case_id,
            "domain": self.domain,
            "difficulty": self.difficulty,
            "passed": self.passed,
            "issue_count": self.issue_count,
            "warning_count": self.warning_count,
            "issues": [issue.to_dict() for issue in self.issues],
            "warnings": [warning.to_dict() for warning in self.warnings],
            "checked_signals": [signal.to_dict() for signal in self.checked_signals],
        }


@dataclass(frozen=True)
class HardTheoremAuditReport:
    dataset_path: str | None
    timestamp: str
    passed: bool
    total_cases: int
    failure_count: int
    warning_count: int
    domain_counts: JsonDict
    case_results: list[HardTheoremAuditCaseResult]

    def to_dict(self) -> JsonDict:
        return {
            "dataset_path": self.dataset_path,
            "timestamp": self.timestamp,
            "passed": self.passed,
            "total_cases": self.total_cases,
            "failure_count": self.failure_count,
            "warning_count": self.warning_count,
            "domain_counts": dict(self.domain_counts),
            "case_results": [case.to_dict() for case in self.case_results],
        }


def audit_hard_theorem_dataset(path: str | Path) -> HardTheoremAuditReport:
    """Load and audit a hard-theorem Semantic IR JSONL dataset offline."""

    rows = load_hard_theorem_benchmark_jsonl(path)
    return audit_hard_theorem_rows(rows, dataset_path=str(path))


def audit_hard_theorem_rows(
    rows: Sequence[HardTheoremBenchmarkRow],
    *,
    dataset_path: str | None = None,
) -> HardTheoremAuditReport:
    """Audit already-loaded hard-theorem benchmark rows offline."""

    case_results = [_audit_row(row) for row in rows]
    failure_count = sum(1 for case in case_results if not case.passed)
    warning_count = sum(case.warning_count for case in case_results)
    return HardTheoremAuditReport(
        dataset_path=dataset_path,
        timestamp=datetime.now(timezone.utc).isoformat(),
        passed=failure_count == 0,
        total_cases=len(case_results),
        failure_count=failure_count,
        warning_count=warning_count,
        domain_counts=dict(sorted(Counter(row.domain for row in rows).items())),
        case_results=case_results,
    )


def audit_report_to_dict(report: HardTheoremAuditReport | Mapping[str, Any]) -> JsonDict:
    if hasattr(report, "to_dict") and callable(report.to_dict):
        return report.to_dict()
    return dict(report)


def _audit_row(row: HardTheoremBenchmarkRow) -> HardTheoremAuditCaseResult:
    issues: list[AuditDiagnostic] = []
    warnings: list[AuditDiagnostic] = []
    signals: list[AuditSignal] = []
    ir = row.expected_ir

    _extend_from_validation_report(row, issues, warnings)
    _audit_core_semantic_ir(row, issues, warnings, signals)
    _audit_domain_specific_signals(row, issues, warnings, signals)
    _audit_retrieval_plan(row, issues, warnings, signals)
    _audit_prompt_payloads(row, issues, warnings, signals)
    _audit_runtime_contracts(row, issues, warnings, signals)

    issues = _dedupe_diagnostics(issues)
    warnings = _dedupe_diagnostics(warnings)
    signals = _dedupe_signals(signals)
    return HardTheoremAuditCaseResult(
        case_id=row.id,
        domain=row.domain,
        difficulty=row.difficulty,
        passed=not issues,
        issue_count=len(issues),
        warning_count=len(warnings),
        issues=issues,
        warnings=warnings,
        checked_signals=signals,
    )


def _extend_from_validation_report(
    row: HardTheoremBenchmarkRow,
    issues: list[AuditDiagnostic],
    warnings: list[AuditDiagnostic],
) -> None:
    report = validate_hard_theorem_benchmark_rows([row])
    for diagnostic in report.get("diagnostics") or []:
        if not isinstance(diagnostic, Mapping):
            continue
        target = issues if diagnostic.get("severity") == "fail" else warnings
        target.append(
            AuditDiagnostic(
                category=str(diagnostic.get("category") or "semantic_ir_diagnostic"),
                message=str(diagnostic.get("message") or "Semantic IR diagnostic."),
                path=_optional_str(diagnostic.get("path")),
                evidence=_safe_mapping(diagnostic.get("evidence")),
            )
        )


def _audit_core_semantic_ir(
    row: HardTheoremBenchmarkRow,
    issues: list[AuditDiagnostic],
    warnings: list[AuditDiagnostic],
    signals: list[AuditSignal],
) -> None:
    ir = row.expected_ir

    _record_signal(signals, "semantic_ir_present", True, {"theorem_id": ir.theorem_id})
    if not ir.theorem_family.strip():
        _add_issue(
            issues,
            "missing_theorem_family",
            "Semantic IR must include a theorem family/category.",
            path=f"{row.id}.expected_ir.theorem_family",
        )
        _record_signal(signals, "theorem_family_present", False)
    else:
        _record_signal(
            signals,
            "theorem_family_present",
            True,
            {"theorem_family": ir.theorem_family},
        )

    quantifier_orders = [quantifier.order for quantifier in ir.quantifiers]
    if quantifier_orders != sorted(quantifier_orders):
        _add_issue(
            issues,
            "changed_quantifier_order",
            "Semantic IR quantifier order is not deterministic or sorted.",
            path=f"{row.id}.expected_ir.quantifiers",
            evidence={"orders": quantifier_orders},
        )
    _record_signal(
        signals,
        "quantifier_order_preserved",
        bool(ir.quantifiers) and quantifier_orders == sorted(quantifier_orders),
        {"orders": quantifier_orders},
    )

    for index, variable in enumerate(ir.variables):
        if not variable.type.strip():
            _add_issue(
                issues,
                "missing_object_type",
                "Important object is missing a Lean/type-domain signal.",
                path=f"{row.id}.expected_ir.variables[{index}].type",
                evidence={"variable": variable.name},
            )
        if not (variable.domain and variable.domain.strip()):
            _add_issue(
                issues,
                "missing_object_domain",
                "Important object is missing a mathematical domain tag.",
                path=f"{row.id}.expected_ir.variables[{index}].domain",
                evidence={"variable": variable.name},
            )
    _record_signal(
        signals,
        "object_domains_present",
        all(variable.type and variable.domain for variable in ir.variables),
        {"object_count": len(ir.variables)},
    )

    assumption_kinds = {_norm(assumption.kind) for assumption in ir.assumptions}
    for expected_kind in ir.validation_expectations.required_assumption_kinds:
        if _norm(expected_kind) not in assumption_kinds:
            _add_issue(
                issues,
                "missing_required_assumption",
                "Semantic IR is missing a validation-required assumption kind.",
                path=f"{row.id}.expected_ir.assumptions",
                evidence={"expected_kind": expected_kind},
            )
    for index, assumption in enumerate(ir.assumptions):
        if assumption.required and not assumption.statement.strip():
            _add_issue(
                issues,
                "missing_assumption",
                "Required assumption has no statement text.",
                path=f"{row.id}.expected_ir.assumptions[{index}].statement",
                evidence={"assumption_kind": assumption.kind},
            )
    _record_signal(
        signals,
        "required_assumptions_present",
        all(
            _norm(kind) in assumption_kinds
            for kind in ir.validation_expectations.required_assumption_kinds
        ),
        {
            "required_assumption_kinds": list(
                ir.validation_expectations.required_assumption_kinds
            )
        },
    )

    expected_conclusion_kinds = (
        ir.validation_expectations.expected_conclusion_kinds or [ir.conclusion.kind]
    )
    if ir.conclusion.kind not in expected_conclusion_kinds:
        _add_issue(
            issues,
            "wrong_conclusion",
            "Semantic IR conclusion kind does not match validation expectations.",
            path=f"{row.id}.expected_ir.conclusion.kind",
            evidence={
                "expected": list(expected_conclusion_kinds),
                "actual": ir.conclusion.kind,
            },
        )
    if _conclusion_strength_rank(ir.conclusion.strength) is None:
        _add_issue(
            issues,
            "wrong_conclusion_strength",
            "Semantic IR conclusion strength is not a known comparable value.",
            path=f"{row.id}.expected_ir.conclusion.strength",
            evidence={"strength": ir.conclusion.strength},
        )
    if ir.validation_expectations.forbidden_weakenings and _looks_weakened(ir):
        _add_issue(
            issues,
            "weaker_statement",
            "Conclusion appears to use a forbidden weakening signal.",
            path=f"{row.id}.expected_ir.conclusion",
        )
    if ir.validation_expectations.forbidden_strengthenings and _looks_strengthened(ir):
        _add_issue(
            issues,
            "stronger_statement",
            "Conclusion appears to use a forbidden strengthening signal.",
            path=f"{row.id}.expected_ir.conclusion",
        )
    _record_signal(
        signals,
        "conclusion_kind_preserved",
        ir.conclusion.kind in expected_conclusion_kinds,
        {"conclusion_kind": ir.conclusion.kind},
    )

    if (
        row.ambiguity_notes
        or ir.validation_expectations.requires_human_ambiguity_resolution
    ) and not ir.ambiguity_notes:
        _add_issue(
            issues,
            "missing_ambiguity_notes",
            "Benchmark expects ambiguity metadata but Semantic IR has no ambiguity notes.",
            path=f"{row.id}.expected_ir.ambiguity_notes",
        )
    _record_signal(
        signals,
        "ambiguity_notes_preserved",
        bool(ir.ambiguity_notes)
        or not (
            row.ambiguity_notes
            or ir.validation_expectations.requires_human_ambiguity_resolution
        ),
        {"ambiguity_count": len(ir.ambiguity_notes)},
    )

    hard_domain = row.domain not in {"number_theory"} or len(ir.domain_tags) > 1
    has_mathlib_hint = bool(
        ir.mathlib_hints.imports
        and (
            ir.mathlib_hints.namespaces
            or ir.mathlib_hints.api_names
            or ir.mathlib_hints.structures
            or ir.mathlib_hints.theorem_names
        )
    )
    if hard_domain and not has_mathlib_hint:
        _add_issue(
            issues,
            "missing_mathlib_hints",
            "Hard-domain Semantic IR must preserve Mathlib import/namespace/API hints.",
            path=f"{row.id}.expected_ir.mathlib_hints",
        )
    _record_signal(
        signals,
        "mathlib_hints_present",
        has_mathlib_hint,
        {
            "imports": list(ir.mathlib_hints.imports),
            "namespaces": list(ir.mathlib_hints.namespaces),
        },
    )

    if hard_domain and not ir.target_lean_shape_hints:
        _add_issue(
            issues,
            "missing_lean_shape_hints",
            "Hard-domain Semantic IR must preserve target Lean shape hints.",
            path=f"{row.id}.expected_ir.target_lean_shape_hints",
        )
    _record_signal(
        signals,
        "lean_shape_hints_present",
        bool(ir.target_lean_shape_hints),
        {"hint_count": len(ir.target_lean_shape_hints)},
    )


def _audit_domain_specific_signals(
    row: HardTheoremBenchmarkRow,
    issues: list[AuditDiagnostic],
    warnings: list[AuditDiagnostic],
    signals: list[AuditSignal],
) -> None:
    ir = row.expected_ir
    domains = {_norm(domain) for domain in ir.domain_tags}
    assumption_kinds = {_norm(assumption.kind) for assumption in ir.assumptions}
    role_text = " ".join(_norm(variable.role) for variable in ir.variables)
    structured_text = _structured_signal_text(ir)

    if {"probability", "measure_theory"} & domains:
        probability_terms = [
            "probability",
            "measure",
            "measurable",
            "integrable",
            "summable",
            "independent",
        ]
        _require_signal(
            row,
            issues,
            signals,
            name="measure_probability_signal",
            category="missing_measure_probability_signal",
            message="Measure/probability case lost measure or probability-space signal.",
            present=_has_any(structured_text, probability_terms),
            evidence={"domain_tags": list(ir.domain_tags)},
        )
        if (
            "measurability" in {
                _norm(kind)
                for kind in ir.validation_expectations.required_assumption_kinds
            }
            or "measurability" in assumption_kinds
        ):
            _require_signal(
                row,
                issues,
                signals,
                name="measurability_signal",
                category="missing_measurability_signal",
                message="Measure/probability case lost required measurability signal.",
                present="measurability" in assumption_kinds,
            )
        if (
            "probability" in domains
            or "probability_space" in {
                _norm(kind)
                for kind in ir.validation_expectations.required_assumption_kinds
            }
        ):
            _require_signal(
                row,
                issues,
                signals,
                name="probability_space_signal",
                category="missing_probability_space_signal",
                message="Probability case lost probability-space or probability-measure signal.",
                present=(
                    "probability_space" in assumption_kinds
                    or "probability_measure" in role_text
                ),
            )

    if "topology" in domains:
        topology_required = {
            _norm(kind)
            for kind in ir.validation_expectations.required_assumption_kinds
            if _norm(kind)
            in {
                "topological_structure",
                "continuity",
                "compactness",
                "connectedness",
                "openness",
                "closedness",
            }
        }
        expected_topology_terms = [
            term
            for term in [
                "topological",
                "continuous",
                "compact",
                "connected",
                "open",
                "closed",
            ]
            if _term_present(structured_text, term)
        ]
        _require_signal(
            row,
            issues,
            signals,
            name="topology_signal",
            category="missing_topology_signal",
            message="Topology case lost topological/continuity/compactness/open-closed signal.",
            present=(
                topology_required.issubset(assumption_kinds)
                if topology_required
                else bool(expected_topology_terms)
            ),
            evidence={
                "required_assumption_kinds": sorted(topology_required),
                "structured_terms": expected_topology_terms,
            },
        )

    if "graph_theory" in domains:
        graph_required = {
            _norm(kind)
            for kind in ir.validation_expectations.required_assumption_kinds
            if _norm(kind) in {"finiteness", "connectivity", "graph_property"}
        }
        expected_graph_terms = [
            term
            for term in [
                "finite",
                "simplegraph",
                "simple graph",
                "connected",
                "degree",
                "triangle",
                "clique",
                "eulerian",
            ]
            if _term_present(structured_text, term)
        ]
        _require_signal(
            row,
            issues,
            signals,
            name="graph_structure_signal",
            category="missing_graph_structure_signal",
            message="Graph case lost finite/simple/connected/degree/clique graph structure signal.",
            present=(
                graph_required.issubset(assumption_kinds)
                if graph_required
                else bool(expected_graph_terms)
            ),
            evidence={
                "required_assumption_kinds": sorted(graph_required),
                "structured_terms": expected_graph_terms,
            },
        )

    if {"abstract_algebra", "group_theory", "ring_theory", "linear_algebra"} & domains:
        algebra_required = {
            _norm(kind)
            for kind in ir.validation_expectations.required_assumption_kinds
            if _norm(kind)
            in {
                "algebraic_structure",
                "module_structure",
                "complete_lattice_structure",
                "lattice_structure",
            }
        }
        structure_terms = [
            "group",
            "ring",
            "commutative_ring",
            "module",
            "vector",
            "linear",
            "field",
            "matrix",
            "subgroup",
            "homomorphism",
            "monoidhom",
            "linearMap",
        ]
        _require_signal(
            row,
            issues,
            signals,
            name="algebraic_structure_signal",
            category="missing_algebraic_structure_signal",
            message="Algebraic or linear algebra case lost structure/typeclass signal.",
            present=(
                bool(algebra_required & assumption_kinds)
                if algebra_required
                else _has_any(structured_text + " " + role_text, structure_terms)
            ),
            evidence={
                "domain_tags": list(ir.domain_tags),
                "required_assumption_kinds": sorted(algebra_required),
            },
        )

    if {"order_theory", "lattice_theory"} & domains:
        _require_signal(
            row,
            issues,
            signals,
            name="order_lattice_signal",
            category="missing_order_lattice_signal",
            message="Order/lattice case lost order, monotonicity, or lattice structure signal.",
            present=_has_any(
                structured_text,
                [
                    "order",
                    "monotone",
                    "monotonicity",
                    "lattice",
                    "complete_lattice",
                    "distributive",
                    "lower set",
                    "orderiso",
                ],
            ),
            evidence={"domain_tags": list(ir.domain_tags)},
        )

    if "random_walk" in domains or "random walk" in _ir_signal_text(ir):
        _audit_random_walk_signals(row, issues, signals, structured_text)


def _audit_random_walk_signals(
    row: HardTheoremBenchmarkRow,
    issues: list[AuditDiagnostic],
    signals: list[AuditSignal],
    structured_text: str,
) -> None:
    conclusion_text = _norm(
        " ".join(
            [
                row.expected_ir.conclusion.kind,
                row.expected_ir.conclusion.strength,
                row.expected_ir.conclusion.statement,
            ]
        )
    )
    _require_signal(
        row,
        issues,
        signals,
        name="random_walk_signal",
        category="missing_random_walk_signal",
        message="Random-walk case lost random walk signal.",
        present=_has_any(structured_text, ["random walk", "random_walk", "walk"]),
    )
    _require_signal(
        row,
        issues,
        signals,
        name="random_walk_state_space_signal",
        category="missing_random_walk_state_space_signal",
        message="Random-walk case lost state-space or lattice signal.",
        present=_has_any(
            structured_text,
            ["state space", "state_space", "lattice", "fin d", "fin 3", "z^d", "int"],
        ),
    )
    _require_signal(
        row,
        issues,
        signals,
        name="random_walk_dimension_signal",
        category="missing_random_walk_dimension_signal",
        message="Random-walk case lost dimension signal.",
        present=_has_any(structured_text, ["dimension", "lattice_dimension", "fin d", "fin 3", "d ="]),
    )
    is_polya_split = _has_any(
        structured_text,
        ["polya", "dimension_split_recurrence_transience"],
    ) or any(
        "dimension_split_recurrence_transience" in _norm(kind)
        for kind in row.expected_ir.validation_expectations.expected_conclusion_kinds
    )
    if is_polya_split:
        _require_signal(
            row,
            issues,
            signals,
            name="polya_recurrence_transience_split",
            category="missing_polya_recurrence_transience_split",
            message="Polya/random-walk case lost recurrence/transience split.",
            present=_has_any(conclusion_text, ["recurrent", "recurrence"])
            and _has_any(conclusion_text, ["transient", "transience"]),
        )
    else:
        _require_signal(
            row,
            issues,
            signals,
            name="random_walk_recurrence_or_transience_signal",
            category="missing_random_walk_recurrence_or_transience_signal",
            message="Random-walk case lost recurrence or transience conclusion signal.",
            present=_has_any(
                conclusion_text,
                ["recurrent", "recurrence", "transient", "transience"],
            ),
        )
    _require_signal(
        row,
        issues,
        signals,
        name="random_walk_probability_measure_signal",
        category="missing_random_walk_probability_measure_signal",
        message="Random-walk case lost probability/measure signal.",
        present=_has_any(structured_text, ["probability", "measure", "probability_space"]),
    )


def _audit_retrieval_plan(
    row: HardTheoremBenchmarkRow,
    issues: list[AuditDiagnostic],
    warnings: list[AuditDiagnostic],
    signals: list[AuditSignal],
) -> None:
    ir = row.expected_ir
    try:
        plan = build_semantic_retrieval_plan(
            semantic_ir=ir,
            canonical_english=row.expected_canonical,
            normalized_intent=_normalized_intent_payload(row),
            top_k=5,
        )
    except SemanticRetrievalPlanError as exc:
        _add_issue(
            issues,
            "retrieval_plan_failed",
            "Semantic IR retrieval planning failed for hard benchmark row.",
            path=f"{row.id}.retrieval_plan",
            evidence={"error": _safe_text(str(exc))},
        )
        _record_signal(signals, "retrieval_plan_valid", False)
        return

    bounded = 1 <= len(plan.queries) <= DEFAULT_MAX_SEMANTIC_SUBQUERIES
    nonempty = all(query.text.strip() for query in plan.queries)
    relevant = row.domain in plan.context.domain_tags or bool(plan.context.api_names)
    _record_signal(
        signals,
        "retrieval_plan_valid",
        bounded and nonempty and relevant,
        {
            "query_count": len(plan.queries),
            "query_types": [query.query_type for query in plan.queries],
        },
    )
    if not bounded:
        _add_issue(
            issues,
            "retrieval_plan_unbounded",
            "Semantic retrieval plan must be non-empty and bounded.",
            path=f"{row.id}.retrieval_plan.queries",
            evidence={"query_count": len(plan.queries)},
        )
    if not nonempty:
        _add_issue(
            issues,
            "retrieval_plan_empty_query",
            "Semantic retrieval plan contains an empty subquery.",
            path=f"{row.id}.retrieval_plan.queries",
        )
    if not relevant:
        _add_issue(
            issues,
            "retrieval_plan_missing_relevance_signal",
            "Semantic retrieval plan lacks domain or Mathlib relevance signals.",
            path=f"{row.id}.retrieval_plan.context",
        )

    plan_text = _safe_json(plan.to_dict()).lower()
    domains = {_norm(domain) for domain in ir.domain_tags}
    if "random_walk" in domains or "random walk" in _ir_signal_text(ir):
        is_polya_split = _has_any(
            _ir_signal_text(ir),
            ["polya", "dimension_split_recurrence_transience"],
        )
        for signal_name, category, terms in (
            (
                "retrieval_random_walk_signal",
                "missing_retrieval_random_walk_signal",
                ["random walk", "simple symmetric random walk", "random_walk"],
            ),
            (
                "retrieval_state_space_signal",
                "missing_retrieval_state_space_signal",
                ["lattice", "integer lattice", "z^d", "state space", "fin d", "fin 3"],
            ),
            (
                "retrieval_dimension_signal",
                "missing_retrieval_dimension_signal",
                ["dimension", "lattice_dimension", "fin d", "fin 3"],
            ),
            (
                "retrieval_probability_signal",
                "missing_retrieval_probability_signal",
                [
                    "probability",
                    "measuretheory",
                    "probabilitytheory",
                    "measure",
                    "kernel",
                    "ennreal",
                ],
            ),
            (
                "retrieval_markov_signal",
                "missing_retrieval_markov_signal",
                ["markov", "markovchain", "transition law"],
            ),
        ):
            present = any(term in plan_text for term in terms)
            _require_signal(
                row,
                issues,
                signals,
                name=signal_name,
                category=category,
                message="Semantic retrieval plan lost a hard random-walk signal.",
                present=present,
                evidence={"terms": terms},
            )
        recurrence_terms = ["recurrent", "recurrence", "transient", "transience"]
        if is_polya_split:
            present = "recurrent" in plan_text and "transient" in plan_text
            category = "missing_retrieval_recurrence_transience_signal"
            signal_name = "retrieval_recurrence_transience_signal"
            terms = ["recurrent", "transient"]
        else:
            present = any(term in plan_text for term in recurrence_terms)
            category = "missing_retrieval_recurrence_or_transience_signal"
            signal_name = "retrieval_recurrence_or_transience_signal"
            terms = recurrence_terms
        _require_signal(
            row,
            issues,
            signals,
            name=signal_name,
            category=category,
            message="Semantic retrieval plan lost a hard random-walk recurrence/transience signal.",
            present=present,
            evidence={"terms": terms},
        )


def _audit_prompt_payloads(
    row: HardTheoremBenchmarkRow,
    issues: list[AuditDiagnostic],
    warnings: list[AuditDiagnostic],
    signals: list[AuditSignal],
) -> None:
    normalized_intent = _normalized_intent_payload(row)
    retrieved_candidates = [_fake_retrieved_candidate(row)]
    compact_normalized_intent = compact_normalized_intent_for_formalizer(
        normalized_intent
    )
    compact_retrieved_candidates = compress_retrieved_candidates_for_formalizer(
        retrieved_candidates
    )
    formalization_context = build_formalization_context(
        original_problem=row.natural_language,
        canonical_english=row.expected_canonical,
        normalized_intent=normalized_intent,
        retrieved_candidates=retrieved_candidates,
        domain_hint=row.domain,
    )
    formalizer_request = FormalizerRequest(
        original_problem=row.natural_language,
        canonical_english=row.expected_canonical,
        normalized_intent=compact_normalized_intent,
        retrieved_candidates=compact_retrieved_candidates,
        formalization_context=formalization_context,
    )
    formalizer_payload = formalizer_request.to_dict()
    normalized_payload = formalizer_payload.get("normalized_intent")
    formalizer_has_semantic_ir = isinstance(normalized_payload, Mapping) and isinstance(
        normalized_payload.get("semantic_ir"),
        Mapping,
    )
    formalizer_has_compact_legacy = isinstance(normalized_payload, Mapping) and all(
        field_name in normalized_payload for field_name in ("domain", "claim")
    )
    formalizer_has_retrieval_slot = isinstance(
        formalizer_payload.get("retrieved_candidates"),
        list,
    )
    formalizer_has_context = isinstance(
        formalizer_payload.get("formalization_context"),
        Mapping,
    )
    _record_signal(signals, "formalizer_semantic_ir", formalizer_has_semantic_ir)
    _record_signal(
        signals,
        "formalizer_compact_legacy_fields",
        formalizer_has_compact_legacy,
    )
    _record_signal(signals, "formalizer_compact_context", formalizer_has_context)
    _record_signal(
        signals,
        "formalizer_retrieval_context_slot",
        formalizer_has_retrieval_slot,
        {"retrieved_candidate_count": len(formalizer_payload.get("retrieved_candidates") or [])},
    )
    if not formalizer_has_semantic_ir:
        _add_issue(
            issues,
            "formalizer_payload_missing_semantic_ir",
            "Formalizer request payload dropped normalized_intent.semantic_ir.",
            path=f"{row.id}.formalizer_request.normalized_intent.semantic_ir",
        )
    if not formalizer_has_compact_legacy:
        _add_issue(
            issues,
            "formalizer_payload_missing_compact_legacy_fields",
            "Formalizer request payload dropped compact legacy intent fields.",
            path=f"{row.id}.formalizer_request.normalized_intent",
        )
    if not formalizer_has_retrieval_slot:
        _add_issue(
            issues,
            "formalizer_payload_missing_retrieval_context",
            "Formalizer request payload has no retrieval context slot.",
            path=f"{row.id}.formalizer_request.retrieved_candidates",
        )
    if not formalizer_has_context:
        _add_issue(
            issues,
            "formalizer_payload_missing_compact_context",
            "Formalizer request payload has no compact formalization_context.",
            path=f"{row.id}.formalizer_request.formalization_context",
        )

    formalizer_semantic_ir = _mapping_field(normalized_payload, "semantic_ir")
    formalizer_context = _mapping_field(formalizer_payload, "formalization_context")
    if row.expected_ir.ambiguity_notes:
        preserved = bool(
            formalizer_has_context
            and isinstance(formalizer_context, Mapping)
            and formalizer_context.get("ambiguity_notes")
        )
        _require_signal(
            row,
            issues,
            signals,
            name="formalizer_ambiguity_notes",
            category="formalizer_payload_missing_ambiguity_notes",
            message="Formalizer compact context dropped Semantic IR ambiguity notes.",
            present=preserved,
        )

    hints_payload = _mapping_field(formalizer_semantic_ir, "mathlib_hints")
    lean_shape_payload = _list_field(formalizer_semantic_ir, "target_lean_shape_hints")
    _record_signal(
        signals,
        "formalizer_mathlib_hints",
        bool(hints_payload),
        {"hint_keys": sorted(hints_payload.keys()) if isinstance(hints_payload, Mapping) else []},
    )
    _record_signal(
        signals,
        "formalizer_lean_shape_hints",
        bool(lean_shape_payload),
        {"hint_count": len(lean_shape_payload) if isinstance(lean_shape_payload, list) else 0},
    )
    if not hints_payload:
        _add_issue(
            issues,
            "formalizer_payload_missing_mathlib_hints",
            "Formalizer payload dropped Semantic IR Mathlib hints.",
            path=f"{row.id}.formalizer_request.normalized_intent.semantic_ir.mathlib_hints",
        )
    if not lean_shape_payload:
        _add_issue(
            issues,
            "formalizer_payload_missing_lean_shape_hints",
            "Formalizer payload dropped Semantic IR Lean shape hints.",
            path=f"{row.id}.formalizer_request.normalized_intent.semantic_ir.target_lean_shape_hints",
        )

    repair_report = _synthetic_repair_error_report(row)
    repair_request = RepairRequest(
        original_problem=row.natural_language,
        canonical_english=row.expected_canonical,
        normalized_intent=normalized_intent,
        previous_lean_code=_synthetic_previous_lean_code(row),
        error_report=repair_report,
        retrieved_candidates=retrieved_candidates,
    )
    repair_payload = repair_request.to_dict()
    repair_normalized = repair_payload.get("normalized_intent")
    repair_has_semantic_ir = isinstance(repair_normalized, Mapping) and isinstance(
        repair_normalized.get("semantic_ir"),
        Mapping,
    )
    repair_error_json = _safe_json(repair_payload.get("error_report") or {})
    compact = len(repair_error_json) <= 4000
    sanitized = not _has_sensitive_text(repair_error_json)
    _record_signal(signals, "repair_semantic_ir", repair_has_semantic_ir)
    _record_signal(
        signals,
        "repair_error_report_compact",
        compact,
        {"error_report_chars": len(repair_error_json)},
    )
    _record_signal(signals, "repair_error_report_sanitized", sanitized)
    if not repair_has_semantic_ir:
        _add_issue(
            issues,
            "repair_payload_missing_semantic_ir",
            "Repair request payload dropped normalized_intent.semantic_ir.",
            path=f"{row.id}.repair_request.normalized_intent.semantic_ir",
        )
    if not compact:
        _add_issue(
            issues,
            "repair_error_report_too_large",
            "Repair error report must stay compact for prompt input.",
            path=f"{row.id}.repair_request.error_report",
            evidence={"chars": len(repair_error_json)},
        )
    if not sanitized:
        _add_issue(
            issues,
            "repair_error_report_not_sanitized",
            "Repair error report contains sensitive or provider configuration text.",
            path=f"{row.id}.repair_request.error_report",
        )


def _normalized_intent_payload(row: HardTheoremBenchmarkRow) -> JsonDict:
    ir = row.expected_ir
    return {
        "domain": row.domain,
        "variables": [
            {
                "name": variable.name,
                "type": variable.type,
                "role": variable.role,
            }
            for variable in ir.variables
        ],
        "assumptions": [assumption.statement for assumption in ir.assumptions],
        "claim": ir.conclusion.statement,
        "formal_choices": list(row.lean_shape_hints),
        "ambiguities": list(row.ambiguity_notes),
        "confidence": 0.7,
        "semantic_ir": ir.to_dict(),
    }


def _fake_retrieved_candidate(row: HardTheoremBenchmarkRow) -> JsonDict:
    ir = row.expected_ir
    return {
        "source": "hard_theorem_audit",
        "name": ir.mathlib_hints.theorem_names[0] if ir.mathlib_hints.theorem_names else ir.theorem_family,
        "lean_type": f"theorem {ir.theorem_id} : {ir.conclusion.statement}",
        "import_module": ir.mathlib_hints.imports[0] if ir.mathlib_hints.imports else "Mathlib",
        "score": 0.0,
        "why_relevant": "synthetic offline audit retrieval context slot",
        "raw_result": {"semantic_audit": True},
    }


def _synthetic_repair_error_report(row: HardTheoremBenchmarkRow) -> JsonDict:
    raw_report = {
        "repair_trigger": {
            "should_repair": True,
            "trigger": "synthetic_type_error",
            "reason": "offline audit synthetic repairable Lean/type diagnostic",
        },
        "policy": RepairPolicy().to_dict(),
        "lean": {
            "status": "TYPE_MISMATCH",
            "classification": "TYPE_MISMATCH",
            "passed": False,
            "message": "synthetic type mismatch in candidate statement",
            "stderr_prefix": (
                "Candidate.lean:1:1: error: type mismatch while preserving "
                f"{row.expected_ir.theorem_family}"
            ),
        },
        "validation": {
            "verdict": "NEEDS_REPAIR",
            "score": 0.62,
            "issue_categories": [
                "wrong_domain",
                "wrong_quantifier",
                "missing_assumption",
            ],
            "semantic_diagnostics": {
                "summary": "synthetic semantic drift diagnostic",
                "issue_categories": ["wrong_domain"],
            },
        },
    }
    return sanitize_repair_error_details(raw_report)


def _synthetic_previous_lean_code(row: HardTheoremBenchmarkRow) -> str:
    return (
        "import Mathlib\n\n"
        "set_option autoImplicit false\n\n"
        f"theorem {row.expected_ir.theorem_id}_attempt : True := by\n"
        "  sorry"
    )


def _audit_runtime_contracts(
    row: HardTheoremBenchmarkRow,
    issues: list[AuditDiagnostic],
    warnings: list[AuditDiagnostic],
    signals: list[AuditSignal],
) -> None:
    normalized_intent = _normalized_intent_payload(row)
    retrieved_candidates = [_fake_retrieved_candidate(row)]
    lean_probe = _runtime_contract_probe_lean(row)
    plans = plan_import_candidates(
        lean_probe,
        semantic_ir=normalized_intent.get("semantic_ir"),
        retrieval_metadata=retrieved_candidates,
    )
    executable_narrow_plans = [
        plan
        for plan in plans
        if plan.safe and not plan.full_mathlib and plan.modules
    ]
    fallback_plans = [plan for plan in plans if plan.full_mathlib and plan.fallback]
    _record_signal(
        signals,
        "p8b_import_strategy_metadata_contract",
        bool(plans) and bool(executable_narrow_plans),
        {
            "plan_names": [plan.name for plan in plans],
            "narrow_plan_count": len(executable_narrow_plans),
            "first_narrow_imports": (
                list(executable_narrow_plans[0].modules)
                if executable_narrow_plans
                else []
            ),
        },
    )
    if not executable_narrow_plans:
        _add_issue(
            issues,
            "missing_p8b_import_strategy_metadata",
            "Hard theorem case could not produce a narrow import plan from Semantic IR or retrieval metadata.",
            path=f"{row.id}.p8b.import_strategy",
        )
    _record_signal(
        signals,
        "p8b_fallback_reason_contract",
        bool(fallback_plans)
        and all(plan.reason and "fallback" in plan.reason.lower() for plan in fallback_plans),
        {"fallback_reasons": [plan.reason for plan in fallback_plans]},
    )
    _record_signal(
        signals,
        "p8b_validation_policy_contract",
        True,
        {
            "hard_reject_categories": [
                "fake_uninterpreted_predicate",
                "erased_core_mathematical_content",
                "wrong_domain",
                "blocking_semantic_drift",
                "lean_typecheck",
            ],
            "soft_review_warnings": [
                "ambiguous_original",
                "roundtrip_uncertain",
                "redundant_assumptions",
                "alternative_equivalent_formalization",
                "missing_theorem_api_preserves_shape",
            ],
            "review_floor": "critic PASS plus hard gates passed plus no blocking drift",
        },
    )


def _runtime_contract_probe_lean(row: HardTheoremBenchmarkRow) -> str:
    ir = row.expected_ir
    imports = list(ir.mathlib_hints.imports or ["Mathlib"])
    import_block = "\n".join(f"import {module}" for module in imports)
    return (
        f"{import_block}\n\n"
        "set_option autoImplicit false\n\n"
        f"theorem {ir.theorem_id}_p8b_probe : True := by\n"
        "  sorry\n"
    )


def _require_signal(
    row: HardTheoremBenchmarkRow,
    issues: list[AuditDiagnostic],
    signals: list[AuditSignal],
    *,
    name: str,
    category: str,
    message: str,
    present: bool,
    evidence: Mapping[str, Any] | None = None,
) -> None:
    _record_signal(signals, name, present, dict(evidence or {}))
    if not present:
        _add_issue(
            issues,
            category,
            message,
            path=f"{row.id}.expected_ir",
            evidence=dict(evidence or {}),
        )


def _record_signal(
    signals: list[AuditSignal],
    name: str,
    passed: bool,
    details: Mapping[str, Any] | None = None,
) -> None:
    signals.append(AuditSignal(name=name, passed=bool(passed), details=dict(details or {})))


def _add_issue(
    issues: list[AuditDiagnostic],
    category: str,
    message: str,
    *,
    path: str | None = None,
    evidence: Mapping[str, Any] | None = None,
) -> None:
    issues.append(
        AuditDiagnostic(
            category=category,
            message=message,
            path=path,
            evidence=_safe_mapping(evidence),
        )
    )


def _ir_signal_text(ir: SemanticIR) -> str:
    parts: list[str] = [
        ir.theorem_id,
        ir.source_text,
        ir.canonical_statement,
        *ir.domain_tags,
        ir.theorem_family,
        ir.conclusion.kind,
        ir.conclusion.strength,
        ir.conclusion.statement,
        *ir.conclusion.expression_hints,
        *ir.target_lean_shape_hints,
        *ir.mathlib_hints.imports,
        *ir.mathlib_hints.namespaces,
        *ir.mathlib_hints.structures,
        *ir.mathlib_hints.theorem_names,
        *ir.mathlib_hints.api_names,
        *ir.mathlib_hints.expression_hints,
    ]
    for variable in ir.variables:
        parts.extend(
            [
                variable.name,
                variable.type,
                variable.role,
                variable.domain or "",
                variable.description or "",
                *variable.properties,
                *variable.depends_on,
            ]
        )
    for quantifier in ir.quantifiers:
        parts.extend(
            [
                quantifier.kind,
                " ".join(quantifier.variables),
                quantifier.scope,
                quantifier.condition or "",
            ]
        )
    for assumption in ir.assumptions:
        parts.extend(
            [
                assumption.id,
                assumption.kind,
                assumption.statement,
                *assumption.variables,
                *assumption.mathlib_hints,
            ]
        )
    for ambiguity in ir.ambiguity_notes:
        parts.extend(
            [
                ambiguity.topic,
                ambiguity.description,
                ambiguity.severity,
                ambiguity.resolution or "",
            ]
        )
    return " ".join(_norm(part) for part in parts if str(part).strip())


def _structured_signal_text(ir: SemanticIR) -> str:
    parts: list[str] = [
        ir.theorem_id,
        ir.theorem_family,
        ir.conclusion.kind,
        ir.conclusion.strength,
        ir.conclusion.statement,
        *ir.conclusion.expression_hints,
        *ir.target_lean_shape_hints,
        *ir.mathlib_hints.imports,
        *ir.mathlib_hints.namespaces,
        *ir.mathlib_hints.structures,
        *ir.mathlib_hints.theorem_names,
        *ir.mathlib_hints.api_names,
        *ir.mathlib_hints.expression_hints,
    ]
    for variable in ir.variables:
        parts.extend(
            [
                variable.name,
                variable.type,
                variable.role,
                variable.domain or "",
                variable.description or "",
                *variable.properties,
                *variable.depends_on,
            ]
        )
    for quantifier in ir.quantifiers:
        parts.extend(
            [
                quantifier.kind,
                " ".join(quantifier.variables),
                quantifier.scope,
                quantifier.condition or "",
            ]
        )
    for assumption in ir.assumptions:
        parts.extend(
            [
                assumption.id,
                assumption.statement,
                *assumption.variables,
                *assumption.mathlib_hints,
            ]
        )
    for ambiguity in ir.ambiguity_notes:
        parts.extend(
            [
                ambiguity.topic,
                ambiguity.description,
                ambiguity.severity,
                ambiguity.resolution or "",
            ]
        )
    return " ".join(_norm(part) for part in parts if str(part).strip())


def _expected_terms(ir: SemanticIR, candidates: Sequence[str]) -> list[str]:
    text = _ir_signal_text(ir)
    return [term for term in candidates if _term_present(text, term)]


def _has_any(text: str, needles: Sequence[str]) -> bool:
    normalized = _norm(text)
    return any(_term_present(normalized, needle) for needle in needles)


def _term_present(text: str, needle: str) -> bool:
    normalized_text = _norm(text)
    normalized_needle = _norm(needle)
    if not normalized_needle:
        return False
    compact_text = normalized_text.replace(" ", "").replace("_", "")
    compact_needle = normalized_needle.replace(" ", "").replace("_", "")
    return normalized_needle in normalized_text or compact_needle in compact_text


def _looks_weakened(ir: SemanticIR) -> bool:
    text = _ir_signal_text(ir)
    return _has_any(text, ir.validation_expectations.forbidden_weakenings)


def _looks_strengthened(ir: SemanticIR) -> bool:
    text = _ir_signal_text(ir)
    return _has_any(text, ir.validation_expectations.forbidden_strengthenings)


def _conclusion_strength_rank(strength: str) -> int | None:
    return CONCLUSION_STRENGTH_RANK.get(_norm(strength))


def _safe_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _has_sensitive_text(value: str) -> bool:
    return bool(SENSITIVE_PATTERN.search(value))


def _safe_text(value: Any, *, max_length: int = 500) -> str:
    text = SENSITIVE_PATTERN.sub("[redacted]", str(value))
    text = " ".join(text.split())
    return text[:max_length]


def _safe_mapping(value: Mapping[str, Any] | Any | None) -> JsonDict:
    if not isinstance(value, Mapping):
        return {}
    return {
        str(key): _safe_value(item, depth=0)
        for key, item in list(value.items())[:20]
        if not _sensitive_key(str(key))
    }


def _safe_value(value: Any, *, depth: int) -> Any:
    if depth >= 4:
        return _safe_text(value)
    if isinstance(value, Mapping):
        return {
            str(key): _safe_value(item, depth=depth + 1)
            for key, item in list(value.items())[:20]
            if not _sensitive_key(str(key))
        }
    if isinstance(value, list):
        return [_safe_value(item, depth=depth + 1) for item in value[:20]]
    if isinstance(value, tuple):
        return _safe_value(list(value), depth=depth)
    if isinstance(value, str):
        return _safe_text(value)
    return value


def _sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(
        marker in lowered
        for marker in (
            "api_key",
            "apikey",
            "authorization",
            "token",
            "secret",
            "password",
            "base_url",
            "url",
            "endpoint",
            "provider_config",
            "raw_response",
        )
    )


def _mapping_field(value: Any, field_name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    field = value.get(field_name)
    return field if isinstance(field, Mapping) else {}


def _list_field(value: Any, field_name: str) -> list[Any]:
    if not isinstance(value, Mapping):
        return []
    field = value.get(field_name)
    return list(field) if isinstance(field, list) else []


def _dedupe_diagnostics(
    diagnostics: Iterable[AuditDiagnostic],
) -> list[AuditDiagnostic]:
    result: list[AuditDiagnostic] = []
    seen: set[tuple[str, str, str | None, str]] = set()
    for diagnostic in diagnostics:
        key = (
            diagnostic.category,
            diagnostic.message,
            diagnostic.path,
            _safe_json(diagnostic.evidence),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(diagnostic)
    return result


def _dedupe_signals(signals: Iterable[AuditSignal]) -> list[AuditSignal]:
    result: list[AuditSignal] = []
    seen: set[str] = set()
    for signal in signals:
        if signal.name in seen:
            continue
        seen.add(signal.name)
        result.append(signal)
    return result


def _drop_empty(data: JsonDict) -> JsonDict:
    return {
        key: value
        for key, value in data.items()
        if value is not None and value != {} and value != []
    }


def _optional_str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def _norm(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value).strip().lower())


__all__ = [
    "AuditDiagnostic",
    "AuditSignal",
    "HardTheoremAuditCaseResult",
    "HardTheoremAuditReport",
    "audit_hard_theorem_dataset",
    "audit_hard_theorem_rows",
    "audit_report_to_dict",
]
