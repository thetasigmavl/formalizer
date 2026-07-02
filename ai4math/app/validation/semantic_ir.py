"""Structured semantic IR for theorem formalization benchmarks.

This module is offline-only infrastructure. It validates and compares
structured theorem intent metadata without calling Lean, LLM providers,
Mathlib search, Loogle, network services, or environment files.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


JsonDict = dict[str, Any]
SEMANTIC_IR_VERSION = "semantic_ir_v1"

KNOWN_DOMAIN_TAGS = {
    "abstract_algebra",
    "algebra",
    "analysis",
    "combinatorics",
    "graph_theory",
    "group_theory",
    "lattice_theory",
    "linear_algebra",
    "logic",
    "measure_theory",
    "number_theory",
    "order_theory",
    "probability",
    "random_walk",
    "real_analysis",
    "ring_theory",
    "set_theory",
    "topology",
}

DOMAIN_TAG_ALIASES: dict[str, tuple[str, ...]] = {
    "abstract_algebra": ("abstract_algebra",),
    "algebra": ("abstract_algebra",),
    "algebraic_structures": ("abstract_algebra",),
    "analysis": ("analysis",),
    "combinatorics": ("combinatorics",),
    "combinatorial": ("combinatorics",),
    "graph": ("graph_theory",),
    "graphs": ("graph_theory",),
    "graph_theory": ("graph_theory",),
    "group": ("group_theory",),
    "groups": ("group_theory",),
    "group_theory": ("group_theory",),
    "lattice": ("lattice_theory",),
    "lattices": ("lattice_theory",),
    "lattice_theory": ("lattice_theory",),
    "linear_algebra": ("linear_algebra",),
    "logic": ("logic",),
    "measure": ("measure_theory",),
    "measure_theory": ("measure_theory",),
    "number": ("number_theory",),
    "number_theory": ("number_theory",),
    "order": ("order_theory",),
    "orders": ("order_theory",),
    "order_theory": ("order_theory",),
    "probability": ("probability",),
    "probability_theory": ("probability",),
    "random_walk": ("random_walk", "probability"),
    "random_walks": ("random_walk", "probability"),
    "simple_random_walk": ("random_walk", "probability"),
    "simple_random_walks": ("random_walk", "probability"),
    "simple_symmetric_random_walk": ("random_walk", "probability"),
    "simple_symmetric_random_walks": ("random_walk", "probability"),
    "random_walk_on_lattice": ("random_walk", "lattice_theory", "probability"),
    "random_walk_on_lattices": ("random_walk", "lattice_theory", "probability"),
    "random_walks_on_lattice": ("random_walk", "lattice_theory", "probability"),
    "random_walks_on_lattices": ("random_walk", "lattice_theory", "probability"),
    "random_walk_on_integer_lattice": (
        "random_walk",
        "lattice_theory",
        "probability",
    ),
    "random_walk_on_integer_lattices": (
        "random_walk",
        "lattice_theory",
        "probability",
    ),
    "random_walks_on_integer_lattice": (
        "random_walk",
        "lattice_theory",
        "probability",
    ),
    "random_walks_on_integer_lattices": (
        "random_walk",
        "lattice_theory",
        "probability",
    ),
    "real_analysis": ("real_analysis",),
    "ring": ("ring_theory",),
    "rings": ("ring_theory",),
    "ring_theory": ("ring_theory",),
    "set": ("set_theory",),
    "sets": ("set_theory",),
    "set_theory": ("set_theory",),
    "topological_space": ("topology",),
    "topological_spaces": ("topology",),
    "topology": ("topology",),
}

DOMAIN_TAG_SPLIT_PATTERN = re.compile(r"\s*(?:/|,|;|&|\band\b)\s*", re.IGNORECASE)

ASSUMPTION_KIND_DIAGNOSTICS = {
    "positivity": "missing_positivity_assumption",
    "positive": "missing_positivity_assumption",
    "finiteness": "missing_finiteness_assumption",
    "finite": "missing_finiteness_assumption",
    "measurability": "missing_measurability_assumption",
    "measurable": "missing_measurability_assumption",
}

CONCLUSION_STRENGTH_RANK = {
    "none": 0,
    "existence": 1,
    "one_direction": 2,
    "bound": 2,
    "lower_bound": 2,
    "upper_bound": 2,
    "almost_sure": 3,
    "exact": 3,
    "equivalence": 3,
    "if_and_only_if": 3,
    "classification": 4,
    "uniqueness": 4,
}


class SemanticIRValidationError(ValueError):
    """Raised when semantic IR JSON is malformed."""


@dataclass(frozen=True)
class IRDiagnostic:
    category: str
    severity: str
    message: str
    path: str | None = None
    evidence: JsonDict = field(default_factory=dict)

    def to_dict(self) -> JsonDict:
        return _drop_empty(asdict(self))


@dataclass(frozen=True)
class DomainTagNormalizationResult:
    domain_tags: list[str]
    diagnostics: list[IRDiagnostic] = field(default_factory=list)

    def to_dict(self) -> JsonDict:
        return {
            "domain_tags": list(self.domain_tags),
            "diagnostics": [diagnostic.to_dict() for diagnostic in self.diagnostics],
        }


@dataclass(frozen=True)
class IRVariable:
    name: str
    type: str
    role: str
    domain: str | None = None
    description: str | None = None
    properties: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, path: str = "variable") -> "IRVariable":
        data = _require_mapping(data, path)
        return cls(
            name=_require_str(data, "name", path=path),
            type=_require_str(data, "type", path=path),
            role=_require_str(data, "role", path=path),
            domain=_optional_str(data, "domain", path=path),
            description=_optional_str(data, "description", path=path),
            properties=_optional_str_list(data, "properties", path=path),
            depends_on=_optional_str_list(data, "depends_on", path=path),
        )

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class IRQuantifier:
    kind: str
    variables: list[str]
    scope: str
    order: int
    condition: str | None = None

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        path: str = "quantifier",
    ) -> "IRQuantifier":
        data = _require_mapping(data, path)
        return cls(
            kind=_require_str(data, "kind", path=path),
            variables=_require_nonempty_str_list(data, "variables", path=path),
            scope=_require_str(data, "scope", path=path),
            order=_require_int(data, "order", path=path),
            condition=_optional_str(data, "condition", path=path),
        )

    def to_dict(self) -> JsonDict:
        return _drop_empty(asdict(self))


@dataclass(frozen=True)
class IRAssumption:
    id: str
    kind: str
    statement: str
    variables: list[str] = field(default_factory=list)
    required: bool = True
    mathlib_hints: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        path: str = "assumption",
    ) -> "IRAssumption":
        data = _require_mapping(data, path)
        return cls(
            id=_require_str(data, "id", path=path),
            kind=_require_str(data, "kind", path=path),
            statement=_require_str(data, "statement", path=path),
            variables=_optional_str_list(data, "variables", path=path),
            required=_optional_bool(data, "required", path=path, default=True),
            mathlib_hints=_optional_str_list(data, "mathlib_hints", path=path),
        )

    def to_dict(self) -> JsonDict:
        return _drop_empty(asdict(self))


@dataclass(frozen=True)
class IRConclusion:
    kind: str
    statement: str
    strength: str = "exact"
    variables: list[str] = field(default_factory=list)
    expression_hints: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        path: str = "conclusion",
    ) -> "IRConclusion":
        data = _require_mapping(data, path)
        return cls(
            kind=_require_str(data, "kind", path=path),
            statement=_require_str(data, "statement", path=path),
            strength=_optional_str(data, "strength", path=path) or "exact",
            variables=_optional_str_list(data, "variables", path=path),
            expression_hints=_optional_str_list(data, "expression_hints", path=path),
        )

    def to_dict(self) -> JsonDict:
        return _drop_empty(asdict(self))


@dataclass(frozen=True)
class IRAmbiguity:
    topic: str
    description: str
    severity: str = "medium"
    resolution: str | None = None

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        path: str = "ambiguity",
    ) -> "IRAmbiguity":
        data = _require_mapping(data, path)
        severity = _optional_str(data, "severity", path=path) or "medium"
        if severity not in {"low", "medium", "high"}:
            raise SemanticIRValidationError(
                f"{path}.severity must be one of low, medium, high"
            )
        return cls(
            topic=_require_str(data, "topic", path=path),
            description=_require_str(data, "description", path=path),
            severity=severity,
            resolution=_optional_str(data, "resolution", path=path),
        )

    def to_dict(self) -> JsonDict:
        return _drop_empty(asdict(self))


@dataclass(frozen=True)
class MathlibHints:
    imports: list[str] = field(default_factory=list)
    namespaces: list[str] = field(default_factory=list)
    structures: list[str] = field(default_factory=list)
    theorem_names: list[str] = field(default_factory=list)
    api_names: list[str] = field(default_factory=list)
    expression_hints: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        path: str = "mathlib_hints",
    ) -> "MathlibHints":
        data = _require_mapping(data, path)
        return cls(
            imports=_optional_str_list(data, "imports", path=path),
            namespaces=_optional_str_list(data, "namespaces", path=path),
            structures=_optional_str_list(data, "structures", path=path),
            theorem_names=_optional_str_list(data, "theorem_names", path=path),
            api_names=_optional_str_list(data, "api_names", path=path),
            expression_hints=_optional_str_list(data, "expression_hints", path=path),
        )

    def to_dict(self) -> JsonDict:
        return _drop_empty(asdict(self))


@dataclass(frozen=True)
class ProbabilitySemanticIR:
    probability_space: JsonDict = field(default_factory=dict)
    measure: JsonDict = field(default_factory=dict)
    probability_measure: JsonDict = field(default_factory=dict)
    events: list[JsonDict] = field(default_factory=list)
    random_variables: list[JsonDict] = field(default_factory=list)
    stochastic_processes: list[JsonDict] = field(default_factory=list)
    distributions: list[JsonDict] = field(default_factory=list)
    independence: list[JsonDict] = field(default_factory=list)
    almost_sure: list[JsonDict] = field(default_factory=list)
    probability_one: list[JsonDict] = field(default_factory=list)
    expectation: list[JsonDict] = field(default_factory=list)
    markov_chain: JsonDict = field(default_factory=dict)
    random_walk: JsonDict = field(default_factory=dict)
    simple_symmetric_random_walk: JsonDict = field(default_factory=dict)
    integer_lattice: JsonDict = field(default_factory=dict)
    lattice_point: JsonDict = field(default_factory=dict)
    recurrence: JsonDict = field(default_factory=dict)
    transience: JsonDict = field(default_factory=dict)
    hitting_time: JsonDict = field(default_factory=dict)
    return_time: JsonDict = field(default_factory=dict)
    dimension_parameter: JsonDict = field(default_factory=dict)
    classification: JsonDict = field(default_factory=dict)
    missing_api: list[str] = field(default_factory=list)
    modeling_choices: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        path: str = "probability_ir",
    ) -> "ProbabilitySemanticIR":
        data = _require_mapping(data, path)
        return cls(
            probability_space=_optional_json_mapping(data, "probability_space", path=path),
            measure=_optional_json_mapping(data, "measure", path=path),
            probability_measure=_optional_json_mapping(data, "probability_measure", path=path),
            events=_optional_mapping_list(data, "events", path=path),
            random_variables=_optional_mapping_list(data, "random_variables", path=path),
            stochastic_processes=_optional_mapping_list(data, "stochastic_processes", path=path),
            distributions=_optional_mapping_list(data, "distributions", path=path),
            independence=_optional_mapping_list(data, "independence", path=path),
            almost_sure=_optional_mapping_list(data, "almost_sure", path=path),
            probability_one=_optional_mapping_list(data, "probability_one", path=path),
            expectation=_optional_mapping_list(data, "expectation", path=path),
            markov_chain=_optional_json_mapping(data, "markov_chain", path=path),
            random_walk=_optional_json_mapping(data, "random_walk", path=path),
            simple_symmetric_random_walk=_optional_json_mapping(
                data,
                "simple_symmetric_random_walk",
                path=path,
            ),
            integer_lattice=_optional_json_mapping(data, "integer_lattice", path=path),
            lattice_point=_optional_json_mapping(data, "lattice_point", path=path),
            recurrence=_optional_json_mapping(data, "recurrence", path=path),
            transience=_optional_json_mapping(data, "transience", path=path),
            hitting_time=_optional_json_mapping(data, "hitting_time", path=path),
            return_time=_optional_json_mapping(data, "return_time", path=path),
            dimension_parameter=_optional_json_mapping(data, "dimension_parameter", path=path),
            classification=_optional_json_mapping(data, "classification", path=path),
            missing_api=_optional_str_list(data, "missing_api", path=path),
            modeling_choices=_optional_str_list(data, "modeling_choices", path=path),
        )

    def to_dict(self) -> JsonDict:
        return _drop_empty(asdict(self))


@dataclass(frozen=True)
class ValidationExpectations:
    required_assumption_kinds: list[str] = field(default_factory=list)
    expected_conclusion_kinds: list[str] = field(default_factory=list)
    forbidden_strengthenings: list[str] = field(default_factory=list)
    forbidden_weakenings: list[str] = field(default_factory=list)
    small_model_expectations: list[str] = field(default_factory=list)
    requires_human_ambiguity_resolution: bool = False

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        path: str = "validation_expectations",
    ) -> "ValidationExpectations":
        data = _require_mapping(data, path)
        return cls(
            required_assumption_kinds=_optional_str_list(
                data,
                "required_assumption_kinds",
                path=path,
            ),
            expected_conclusion_kinds=_optional_str_list(
                data,
                "expected_conclusion_kinds",
                path=path,
            ),
            forbidden_strengthenings=_optional_str_list(
                data,
                "forbidden_strengthenings",
                path=path,
            ),
            forbidden_weakenings=_optional_str_list(
                data,
                "forbidden_weakenings",
                path=path,
            ),
            small_model_expectations=_optional_str_list(
                data,
                "small_model_expectations",
                path=path,
            ),
            requires_human_ambiguity_resolution=_optional_bool(
                data,
                "requires_human_ambiguity_resolution",
                path=path,
                default=False,
            ),
        )

    def to_dict(self) -> JsonDict:
        return _drop_empty(asdict(self))


@dataclass(frozen=True)
class SemanticIR:
    theorem_id: str
    source_text: str
    canonical_statement: str
    domain_tags: list[str]
    variables: list[IRVariable]
    quantifiers: list[IRQuantifier]
    assumptions: list[IRAssumption]
    conclusion: IRConclusion
    theorem_family: str
    ambiguity_notes: list[IRAmbiguity]
    mathlib_hints: MathlibHints
    target_lean_shape_hints: list[str]
    validation_expectations: ValidationExpectations
    probability_ir: ProbabilitySemanticIR | None = None
    version: str = SEMANTIC_IR_VERSION
    metadata: JsonDict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, path: str = "expected_ir") -> "SemanticIR":
        data = _require_mapping(data, path)
        version = _optional_str(data, "version", path=path) or SEMANTIC_IR_VERSION
        return cls(
            theorem_id=_require_str(data, "theorem_id", path=path),
            source_text=_require_str(data, "source_text", path=path),
            canonical_statement=_require_str(data, "canonical_statement", path=path),
            domain_tags=_require_domain_tags(data, path=path),
            variables=[
                IRVariable.from_dict(item, path=f"{path}.variables[{index}]")
                for index, item in enumerate(_require_list(data, "variables", path=path))
            ],
            quantifiers=[
                IRQuantifier.from_dict(item, path=f"{path}.quantifiers[{index}]")
                for index, item in enumerate(_require_list(data, "quantifiers", path=path))
            ],
            assumptions=[
                IRAssumption.from_dict(item, path=f"{path}.assumptions[{index}]")
                for index, item in enumerate(_require_list(data, "assumptions", path=path))
            ],
            conclusion=IRConclusion.from_dict(
                _require_mapping_field(data, "conclusion", path=path),
                path=f"{path}.conclusion",
            ),
            theorem_family=_require_str(data, "theorem_family", path=path),
            ambiguity_notes=[
                IRAmbiguity.from_dict(item, path=f"{path}.ambiguity_notes[{index}]")
                for index, item in enumerate(
                    _require_list(data, "ambiguity_notes", path=path)
                )
            ],
            mathlib_hints=MathlibHints.from_dict(
                _require_mapping_field(data, "mathlib_hints", path=path),
                path=f"{path}.mathlib_hints",
            ),
            target_lean_shape_hints=_require_str_list(
                data,
                "target_lean_shape_hints",
                path=path,
            ),
            validation_expectations=ValidationExpectations.from_dict(
                _require_mapping_field(data, "validation_expectations", path=path),
                path=f"{path}.validation_expectations",
            ),
            probability_ir=(
                ProbabilitySemanticIR.from_dict(
                    _require_mapping_field(data, "probability_ir", path=path),
                    path=f"{path}.probability_ir",
                )
                if data.get("probability_ir") is not None
                else None
            ),
            version=version,
            metadata=dict(_optional_mapping(data, "metadata", path=path) or {}),
        )

    @classmethod
    def from_json(cls, raw: str) -> "SemanticIR":
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SemanticIRValidationError(
                f"semantic IR JSON is invalid at column {exc.colno}: {exc.msg}"
            ) from exc
        return cls.from_dict(data)

    def to_dict(self) -> JsonDict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)


@dataclass(frozen=True)
class IRComparisonResult:
    matched: bool
    diagnostics: list[IRDiagnostic]
    expected_summary: str
    actual_summary: str

    def to_dict(self) -> JsonDict:
        return {
            "matched": self.matched,
            "diagnostics": [diagnostic.to_dict() for diagnostic in self.diagnostics],
            "expected_summary": self.expected_summary,
            "actual_summary": self.actual_summary,
        }


@dataclass(frozen=True)
class HardTheoremBenchmarkRow:
    id: str
    domain: str
    difficulty: str
    natural_language: str
    expected_canonical: str
    expected_ir: SemanticIR
    lean_shape_hints: list[str]
    required_import_hints: list[str]
    ambiguity_notes: list[str]
    acceptance_notes: list[str]

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        line_number: int,
    ) -> "HardTheoremBenchmarkRow":
        path = f"line {line_number}"
        data = _require_mapping(data, path)
        row_id = _require_str(data, "id", path=path)
        expected_ir_data = _require_mapping_field(data, "expected_ir", path=path)
        expected_ir = SemanticIR.from_dict(
            _with_legacy_probability_ir(expected_ir_data, path=f"{path}.expected_ir"),
            path=f"{path}.expected_ir",
        )
        if expected_ir.theorem_id != row_id:
            raise SemanticIRValidationError(
                f"{path}.expected_ir.theorem_id must match row id {row_id!r}"
            )
        return cls(
            id=row_id,
            domain=_require_str(data, "domain", path=path),
            difficulty=str(_require_string_or_int(data, "difficulty", path=path)),
            natural_language=_require_str(data, "natural_language", path=path),
            expected_canonical=_require_str(data, "expected_canonical", path=path),
            expected_ir=expected_ir,
            lean_shape_hints=_require_str_list(data, "lean_shape_hints", path=path),
            required_import_hints=_require_str_list(
                data,
                "required_import_hints",
                path=path,
            ),
            ambiguity_notes=_require_str_list(data, "ambiguity_notes", path=path),
            acceptance_notes=_require_str_list(data, "acceptance_notes", path=path),
        )

    def to_dict(self) -> JsonDict:
        return {
            "id": self.id,
            "domain": self.domain,
            "difficulty": self.difficulty,
            "natural_language": self.natural_language,
            "expected_canonical": self.expected_canonical,
            "expected_ir": self.expected_ir.to_dict(),
            "lean_shape_hints": list(self.lean_shape_hints),
            "required_import_hints": list(self.required_import_hints),
            "ambiguity_notes": list(self.ambiguity_notes),
            "acceptance_notes": list(self.acceptance_notes),
        }


def load_hard_theorem_benchmark_jsonl(path: str | Path) -> list[HardTheoremBenchmarkRow]:
    dataset_path = Path(path)
    rows: list[HardTheoremBenchmarkRow] = []
    try:
        with dataset_path.open("r", encoding="utf-8") as handle:
            for line_number, raw_line in enumerate(handle, start=1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise SemanticIRValidationError(
                        f"Line {line_number}: invalid JSON at column {exc.colno}: {exc.msg}"
                    ) from exc
                try:
                    rows.append(
                        HardTheoremBenchmarkRow.from_dict(
                            data,
                            line_number=line_number,
                        )
                    )
                except SemanticIRValidationError as exc:
                    raise SemanticIRValidationError(f"Line {line_number}: {exc}") from exc
    except OSError as exc:
        raise SemanticIRValidationError(
            f"Could not read hard theorem benchmark dataset {dataset_path}: {exc}"
        ) from exc
    return rows


def validate_hard_theorem_benchmark_rows(
    rows: Sequence[HardTheoremBenchmarkRow],
) -> JsonDict:
    diagnostics: list[JsonDict] = []
    seen_ids: set[str] = set()
    domain_counts = Counter(row.domain for row in rows)
    difficulty_counts = Counter(row.difficulty for row in rows)

    for row in rows:
        if row.id in seen_ids:
            diagnostics.append(
                IRDiagnostic(
                    category="duplicate_benchmark_id",
                    severity="fail",
                    message="Benchmark id appears more than once.",
                    path=row.id,
                    evidence={"id": row.id},
                ).to_dict()
            )
        seen_ids.add(row.id)
        if row.domain not in row.expected_ir.domain_tags:
            diagnostics.append(
                IRDiagnostic(
                    category="missing_domain",
                    severity="fail",
                    message="Row domain is not represented in expected_ir.domain_tags.",
                    path=row.id,
                    evidence={
                        "row_domain": row.domain,
                        "ir_domain_tags": list(row.expected_ir.domain_tags),
                    },
                ).to_dict()
            )
        if row.expected_canonical != row.expected_ir.canonical_statement:
            diagnostics.append(
                IRDiagnostic(
                    category="canonical_mismatch",
                    severity="fail",
                    message="Row expected_canonical must match expected_ir.canonical_statement.",
                    path=row.id,
                ).to_dict()
            )
        for diagnostic in validate_ir_semantics(row.expected_ir, path=row.id):
            diagnostics.append(diagnostic.to_dict())

    failure_count = sum(1 for diagnostic in diagnostics if diagnostic.get("severity") == "fail")
    warning_count = sum(
        1 for diagnostic in diagnostics if diagnostic.get("severity") == "warning"
    )
    return {
        "valid": failure_count == 0,
        "total_rows": len(rows),
        "failure_count": failure_count,
        "warning_count": warning_count,
        "domain_counts": dict(sorted(domain_counts.items())),
        "difficulty_counts": dict(sorted(difficulty_counts.items())),
        "diagnostics": diagnostics,
    }


def validate_hard_theorem_benchmark_jsonl(path: str | Path) -> JsonDict:
    rows = load_hard_theorem_benchmark_jsonl(path)
    report = validate_hard_theorem_benchmark_rows(rows)
    report["dataset_path"] = str(path)
    return report


def _with_legacy_probability_ir(data: Mapping[str, Any], *, path: str) -> JsonDict:
    migrated = dict(data)
    if migrated.get("probability_ir") is None and _has_legacy_probability_ir(data, path=path):
        derived = _derive_probability_ir_from_raw(data, path=path)
        if derived is not None:
            migrated["probability_ir"] = derived.to_dict()
    return migrated


def _has_legacy_probability_ir(data: Mapping[str, Any], *, path: str) -> bool:
    domain_tags = set(_require_domain_tags(data, path=path))
    if not ({"probability", "random_walk"} & domain_tags):
        return False
    theorem_id = _optional_str(data, "theorem_id", path=path) or ""
    if theorem_id.startswith(("prob_", "measure_")):
        return True
    metadata = _optional_mapping(data, "metadata", path=path) or {}
    return bool(metadata.get("legacy_probability_ir"))


def canonical_ir_summary(ir: SemanticIR | Mapping[str, Any]) -> str:
    semantic_ir = _coerce_ir(ir, path="ir")
    quantifiers = ";".join(
        f"{item.order}:{_norm(item.kind)}({','.join(item.variables)})->{_norm(item.scope)}"
        for item in sorted(semantic_ir.quantifiers, key=lambda item: item.order)
    )
    variables = ";".join(
        (
            f"{_norm(variable.name)}:{_norm(variable.type)}"
            f"/{_norm(variable.domain or '')}:{_norm(variable.role)}"
            f"[{','.join(_sorted_norm(variable.properties))}]"
        )
        for variable in semantic_ir.variables
    )
    assumptions = ";".join(
        f"{_norm(item.kind)}:{','.join(_sorted_norm(item.variables))}:{_norm(item.statement)}"
        for item in sorted(semantic_ir.assumptions, key=lambda item: item.id)
    )
    conclusion = (
        f"{_norm(semantic_ir.conclusion.kind)}:"
        f"{_norm(semantic_ir.conclusion.strength)}:"
        f"{_norm(semantic_ir.conclusion.statement)}"
    )
    hints = ",".join(_sorted_norm(semantic_ir.mathlib_hints.imports))
    domains = ",".join(_sorted_norm(semantic_ir.domain_tags))
    probability = _probability_ir_summary(semantic_ir.probability_ir)
    return (
        f"id={_norm(semantic_ir.theorem_id)}|domains={domains}|"
        f"family={_norm(semantic_ir.theorem_family)}|vars={variables}|"
        f"quantifiers={quantifiers}|assumptions={assumptions}|"
        f"conclusion={conclusion}|imports={hints}|probability={probability}"
    )


def compare_semantic_ir(
    expected: SemanticIR | Mapping[str, Any],
    actual: SemanticIR | Mapping[str, Any],
) -> IRComparisonResult:
    expected_ir = _coerce_ir(expected, path="expected")
    actual_ir = _coerce_ir(actual, path="actual")
    diagnostics: list[IRDiagnostic] = []

    diagnostics.extend(validate_ir_semantics(actual_ir, path="actual"))
    diagnostics.extend(_domain_diagnostics(expected_ir, actual_ir))
    diagnostics.extend(_variable_domain_diagnostics(expected_ir, actual_ir))
    diagnostics.extend(_quantifier_diagnostics(expected_ir, actual_ir))
    diagnostics.extend(_assumption_diagnostics(expected_ir, actual_ir))
    diagnostics.extend(_conclusion_diagnostics(expected_ir, actual_ir))
    diagnostics.extend(_ambiguity_diagnostics(expected_ir, actual_ir))

    deduped = _dedupe_diagnostics(diagnostics)
    return IRComparisonResult(
        matched=not any(diagnostic.severity == "fail" for diagnostic in deduped),
        diagnostics=deduped,
        expected_summary=canonical_ir_summary(expected_ir),
        actual_summary=canonical_ir_summary(actual_ir),
    )


def validate_ir_semantics(
    ir: SemanticIR | Mapping[str, Any],
    *,
    path: str = "ir",
) -> list[IRDiagnostic]:
    semantic_ir = _coerce_ir(ir, path=path)
    diagnostics: list[IRDiagnostic] = []
    if not semantic_ir.domain_tags:
        diagnostics.append(
            IRDiagnostic(
                category="missing_domain",
                severity="fail",
                message="Semantic IR must include at least one domain tag.",
                path=f"{path}.domain_tags",
            )
        )
    for tag in semantic_ir.domain_tags:
        if tag not in KNOWN_DOMAIN_TAGS:
            diagnostics.append(
                IRDiagnostic(
                    category="unknown_domain_tag",
                    severity="warning",
                    message="Semantic IR uses an unknown domain tag.",
                    path=f"{path}.domain_tags",
                    evidence={"domain_tag": tag},
                )
            )
    if not semantic_ir.quantifiers:
        diagnostics.append(
            IRDiagnostic(
                category="missing_quantifier",
                severity="fail",
                message="Semantic IR must explicitly represent quantifier structure.",
                path=f"{path}.quantifiers",
            )
        )
    if not semantic_ir.conclusion.statement.strip():
        diagnostics.append(
            IRDiagnostic(
                category="wrong_conclusion",
                severity="fail",
                message="Semantic IR conclusion statement is empty.",
                path=f"{path}.conclusion.statement",
            )
        )
    for ambiguity in semantic_ir.ambiguity_notes:
        diagnostics.append(
            IRDiagnostic(
                category="ambiguous_theorem_statement",
                severity="warning",
                message="The theorem statement carries explicit ambiguity metadata.",
                path=f"{path}.ambiguity_notes",
                evidence={
                    "topic": ambiguity.topic,
                    "severity": ambiguity.severity,
                    "resolution": ambiguity.resolution,
                },
            )
        )
    if semantic_ir.validation_expectations.requires_human_ambiguity_resolution:
        diagnostics.append(
            IRDiagnostic(
                category="ambiguous_theorem_statement",
                severity="warning",
                message="Validation expectations require human ambiguity resolution.",
                path=f"{path}.validation_expectations.requires_human_ambiguity_resolution",
            )
        )
    diagnostics.extend(_probability_ir_diagnostics(semantic_ir, path=path))
    return _dedupe_diagnostics(diagnostics)


def _domain_diagnostics(expected: SemanticIR, actual: SemanticIR) -> list[IRDiagnostic]:
    diagnostics: list[IRDiagnostic] = []
    actual_domains = set(actual.domain_tags)
    for domain in expected.domain_tags:
        if domain not in actual_domains:
            diagnostics.append(
                IRDiagnostic(
                    category="missing_domain",
                    severity="fail",
                    message="Actual IR is missing an expected domain tag.",
                    path="actual.domain_tags",
                    evidence={"expected_domain": domain, "actual_domains": list(actual.domain_tags)},
                )
            )
    return diagnostics


def _variable_domain_diagnostics(expected: SemanticIR, actual: SemanticIR) -> list[IRDiagnostic]:
    diagnostics: list[IRDiagnostic] = []
    actual_by_name = {variable.name: variable for variable in actual.variables}
    for expected_variable in expected.variables:
        actual_variable = actual_by_name.get(expected_variable.name)
        if actual_variable is None:
            diagnostics.append(
                IRDiagnostic(
                    category="missing_variable",
                    severity="fail",
                    message="Actual IR is missing an expected variable or object.",
                    path="actual.variables",
                    evidence={"expected_variable": expected_variable.name},
                )
            )
            continue
        if expected_variable.domain and not actual_variable.domain:
            diagnostics.append(
                IRDiagnostic(
                    category="missing_domain",
                    severity="fail",
                    message="Actual variable is missing an expected domain.",
                    path=f"actual.variables.{actual_variable.name}.domain",
                    evidence={
                        "variable": actual_variable.name,
                        "expected_domain": expected_variable.domain,
                    },
                )
            )
    return diagnostics


def _quantifier_diagnostics(expected: SemanticIR, actual: SemanticIR) -> list[IRDiagnostic]:
    diagnostics: list[IRDiagnostic] = []
    actual_quantifiers = list(actual.quantifiers)
    for expected_quantifier in expected.quantifiers:
        if not any(
            _quantifier_matches(expected_quantifier, actual_quantifier)
            for actual_quantifier in actual_quantifiers
        ):
            diagnostics.append(
                IRDiagnostic(
                    category="missing_quantifier",
                    severity="fail",
                    message="Actual IR is missing an expected quantifier.",
                    path="actual.quantifiers",
                    evidence={
                        "expected_kind": expected_quantifier.kind,
                        "expected_variables": list(expected_quantifier.variables),
                    },
                )
            )
    return diagnostics


def _assumption_diagnostics(expected: SemanticIR, actual: SemanticIR) -> list[IRDiagnostic]:
    diagnostics: list[IRDiagnostic] = []
    actual_assumptions = list(actual.assumptions)
    for expected_assumption in expected.assumptions:
        if not expected_assumption.required:
            continue
        if any(
            _assumption_matches(expected_assumption, actual_assumption)
            for actual_assumption in actual_assumptions
        ):
            continue
        diagnostics.append(
            IRDiagnostic(
                category=_assumption_category(expected_assumption.kind),
                severity="fail",
                message="Actual IR is missing a required assumption.",
                path="actual.assumptions",
                evidence={
                    "expected_kind": expected_assumption.kind,
                    "expected_statement": expected_assumption.statement,
                    "expected_variables": list(expected_assumption.variables),
                },
            )
        )

    actual_kinds = {_norm(assumption.kind) for assumption in actual_assumptions}
    for expected_kind in expected.validation_expectations.required_assumption_kinds:
        if _norm(expected_kind) not in actual_kinds:
            diagnostics.append(
                IRDiagnostic(
                    category=_assumption_category(expected_kind),
                    severity="fail",
                    message="Actual IR is missing a validation-required assumption kind.",
                    path="actual.assumptions",
                    evidence={"expected_kind": expected_kind},
                )
            )
    return diagnostics


def _conclusion_diagnostics(expected: SemanticIR, actual: SemanticIR) -> list[IRDiagnostic]:
    diagnostics: list[IRDiagnostic] = []
    expected_kinds = expected.validation_expectations.expected_conclusion_kinds or [
        expected.conclusion.kind
    ]
    if actual.conclusion.kind not in expected_kinds:
        diagnostics.append(
            IRDiagnostic(
                category="wrong_conclusion",
                severity="fail",
                message="Actual IR conclusion kind differs from expected conclusion kind.",
                path="actual.conclusion.kind",
                evidence={
                    "expected": expected_kinds,
                    "actual": actual.conclusion.kind,
                },
            )
        )

    expected_rank = CONCLUSION_STRENGTH_RANK.get(_norm(expected.conclusion.strength))
    actual_rank = CONCLUSION_STRENGTH_RANK.get(_norm(actual.conclusion.strength))
    if expected_rank is not None and actual_rank is not None:
        if actual_rank > expected_rank:
            diagnostics.append(
                IRDiagnostic(
                    category="stronger_statement",
                    severity="fail",
                    message="Actual IR conclusion is structurally stronger than expected.",
                    path="actual.conclusion.strength",
                    evidence={
                        "expected": expected.conclusion.strength,
                        "actual": actual.conclusion.strength,
                    },
                )
            )
        elif actual_rank < expected_rank:
            diagnostics.append(
                IRDiagnostic(
                    category="weaker_statement",
                    severity="fail",
                    message="Actual IR conclusion is structurally weaker than expected.",
                    path="actual.conclusion.strength",
                    evidence={
                        "expected": expected.conclusion.strength,
                        "actual": actual.conclusion.strength,
                    },
                )
            )
    return diagnostics


def _ambiguity_diagnostics(expected: SemanticIR, actual: SemanticIR) -> list[IRDiagnostic]:
    if expected.ambiguity_notes and not actual.ambiguity_notes:
        return [
            IRDiagnostic(
                category="ambiguous_theorem_statement",
                severity="fail",
                message="Actual IR is missing expected ambiguity metadata.",
                path="actual.ambiguity_notes",
                evidence={
                    "expected_topics": [
                        ambiguity.topic for ambiguity in expected.ambiguity_notes
                    ]
                },
            )
        ]
    return []


def _probability_ir_diagnostics(semantic_ir: SemanticIR, *, path: str) -> list[IRDiagnostic]:
    if not ({"probability", "random_walk"} & set(semantic_ir.domain_tags)):
        return []

    probability_ir = semantic_ir.probability_ir
    if probability_ir is None:
        severity = "fail" if "random_walk" in semantic_ir.domain_tags else "warning"
        return [
            IRDiagnostic(
                category="missing_probability_semantic_ir",
                severity=severity,
                message=(
                    "Probability and random-walk intents must use structured "
                    "probability_ir fields rather than only prose notes."
                ),
                path=f"{path}.probability_ir",
            )
        ]

    diagnostics: list[IRDiagnostic] = []
    required_for_probability = (
        ("probability_space", probability_ir.probability_space),
        ("measure", probability_ir.measure),
        ("probability_measure", probability_ir.probability_measure),
    )
    for field_name, value in required_for_probability:
        if not value:
            diagnostics.append(
                IRDiagnostic(
                    category="missing_probability_semantic_ir",
                    severity="warning",
                    message=f"Probability IR is missing structured {field_name}.",
                    path=f"{path}.probability_ir.{field_name}",
                )
            )

    if "random_walk" not in semantic_ir.domain_tags:
        return diagnostics

    required_for_random_walk = (
        ("stochastic_processes", probability_ir.stochastic_processes),
        ("random_walk", probability_ir.random_walk),
        ("simple_symmetric_random_walk", probability_ir.simple_symmetric_random_walk),
        ("integer_lattice", probability_ir.integer_lattice),
        ("lattice_point", probability_ir.lattice_point),
        ("dimension_parameter", probability_ir.dimension_parameter),
    )
    for field_name, value in required_for_random_walk:
        if not value:
            diagnostics.append(
                IRDiagnostic(
                    category="missing_random_walk_semantic_ir",
                    severity="fail",
                    message=f"Random-walk IR is missing structured {field_name}.",
                    path=f"{path}.probability_ir.{field_name}",
                )
            )

    has_recurrence_or_transience = bool(probability_ir.recurrence or probability_ir.transience)
    if not has_recurrence_or_transience:
        diagnostics.append(
            IRDiagnostic(
                category="missing_random_walk_semantic_ir",
                severity="fail",
                message="Random-walk IR must include recurrence or transience structure.",
                path=f"{path}.probability_ir",
            )
        )

    classification_text = _norm(str(probability_ir.classification))
    conclusion_text = _norm(semantic_ir.conclusion.statement)
    if (
        ("iff" in conclusion_text or "if and only if" in conclusion_text or "d = 1" in conclusion_text)
        and not probability_ir.classification
    ):
        diagnostics.append(
            IRDiagnostic(
                category="missing_random_walk_semantic_ir",
                severity="fail",
                message="Random-walk classification statements must include structured classification metadata.",
                path=f"{path}.probability_ir.classification",
            )
        )
    if probability_ir.classification and not (
        "1" in classification_text and "2" in classification_text
    ):
        diagnostics.append(
            IRDiagnostic(
                category="wrong_conclusion",
                severity="warning",
                message="Structured random-walk classification does not expose dimensions 1 and 2.",
                path=f"{path}.probability_ir.classification",
                evidence={"classification": probability_ir.classification},
            )
        )
    return diagnostics


def _quantifier_matches(expected: IRQuantifier, actual: IRQuantifier) -> bool:
    return (
        _norm(expected.kind) == _norm(actual.kind)
        and set(expected.variables).issubset(set(actual.variables))
    )


def _assumption_matches(expected: IRAssumption, actual: IRAssumption) -> bool:
    if _norm(expected.kind) != _norm(actual.kind):
        return False
    expected_variables = set(expected.variables)
    actual_variables = set(actual.variables)
    if expected_variables and actual_variables and not expected_variables.intersection(actual_variables):
        return False
    expected_tokens = _semantic_tokens(expected.statement)
    actual_tokens = _semantic_tokens(actual.statement)
    if not expected_tokens:
        return True
    overlap = expected_tokens.intersection(actual_tokens)
    return len(overlap) >= max(1, min(3, len(expected_tokens)))


def _assumption_category(kind: str) -> str:
    normalized = _norm(kind)
    return ASSUMPTION_KIND_DIAGNOSTICS.get(normalized, "missing_assumption")


def _coerce_ir(ir: SemanticIR | Mapping[str, Any], *, path: str) -> SemanticIR:
    if isinstance(ir, SemanticIR):
        return ir
    return SemanticIR.from_dict(ir, path=path)


def _dedupe_diagnostics(diagnostics: Iterable[IRDiagnostic]) -> list[IRDiagnostic]:
    deduped: list[IRDiagnostic] = []
    seen: set[tuple[str, str, str, str | None]] = set()
    for diagnostic in diagnostics:
        key = (
            diagnostic.category,
            diagnostic.severity,
            diagnostic.message,
            diagnostic.path,
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(diagnostic)
    return deduped


def _semantic_tokens(text: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-zA-Z0-9_]+", text.lower())
        if len(token) > 2 and token not in {"the", "and", "for", "all", "with"}
    }


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", str(value).strip().lower())


def _sorted_norm(values: Iterable[str]) -> list[str]:
    return sorted(_norm(value) for value in values if str(value).strip())


def _probability_ir_summary(probability_ir: ProbabilitySemanticIR | None) -> str:
    if probability_ir is None:
        return ""
    data = probability_ir.to_dict()
    parts: list[str] = []
    for key in (
        "probability_space",
        "measure",
        "probability_measure",
        "stochastic_processes",
        "random_walk",
        "simple_symmetric_random_walk",
        "integer_lattice",
        "lattice_point",
        "recurrence",
        "transience",
        "dimension_parameter",
        "classification",
        "missing_api",
    ):
        value = data.get(key)
        if value:
            parts.append(f"{_norm(key)}:{_norm(str(value))}")
    return ";".join(parts)


def _derive_probability_ir_from_raw(
    data: Mapping[str, Any],
    *,
    path: str,
) -> ProbabilitySemanticIR | None:
    domain_tags = _require_domain_tags(data, path=path)
    if not ({"probability", "random_walk"} & set(domain_tags)):
        return None

    variables = [
        item
        for item in _require_list(data, "variables", path=path)
        if isinstance(item, Mapping)
    ]
    assumptions = [
        item
        for item in _require_list(data, "assumptions", path=path)
        if isinstance(item, Mapping)
    ]
    conclusion = _require_mapping_field(data, "conclusion", path=path)
    mathlib_hints = _require_mapping_field(data, "mathlib_hints", path=path)
    source_text = _require_str(data, "source_text", path=path)
    canonical_statement = _require_str(data, "canonical_statement", path=path)
    theorem_family = _require_str(data, "theorem_family", path=path)
    text = " ".join(
        [
            source_text,
            canonical_statement,
            theorem_family,
            str(conclusion),
            str(variables),
            str(assumptions),
            str(mathlib_hints),
        ]
    ).lower()
    measure_vars = _variables_with_role(variables, "probability_measure")
    sample_space_vars = _variables_with_role(variables, "sample_space")
    event_vars = _variables_with_role(variables, "event")
    rv_vars = _variables_with_role(variables, "random_variable")
    process_vars = _variables_with_role(variables, "random_walk") or _variables_with_role(
        variables,
        "process",
    )
    dimension_vars = _variables_with_role(variables, "dimension")
    lattice_vars = [
        item
        for item in variables
        if "Fin" in str(item.get("type") or "") and "Int" in str(item.get("type") or "")
    ]

    probability_space = (
        {
            "sample_space": _first_name(sample_space_vars) or "Omega",
            "measure": _first_name(measure_vars) or "P",
            "assumptions": _assumption_statements_by_kind(assumptions, "probability_space"),
        }
        if measure_vars or "probability" in text
        else {}
    )
    measure = (
        {
            "name": _first_name(measure_vars) or "P",
            "type": _first_type(measure_vars) or "Measure Omega",
        }
        if measure_vars or "measure" in text
        else {}
    )
    probability_measure = (
        {
            "name": _first_name(measure_vars) or "P",
            "is_probability_measure": True,
            "mathlib_hint": "MeasureTheory.IsProbabilityMeasure",
        }
        if probability_space
        else {}
    )
    random_walk = {}
    simple_symmetric_random_walk = {}
    integer_lattice = {}
    lattice_point = {}
    dimension_parameter = {}
    recurrence = {}
    transience = {}
    classification = {}
    missing_api: list[str] = []
    modeling_choices: list[str] = []

    if "random_walk" in domain_tags or "random walk" in text:
        process_name = _first_name(process_vars) or "S"
        fixed_dimension = _fixed_lattice_dimension(text)
        dimension_name = _first_name(dimension_vars) or ("d" if "z^d" in text else "")
        state_type = _first_type(lattice_vars) or _first_type(process_vars)
        random_walk = {
            "process": process_name,
            "time_index": "Nat",
            "state_space": state_type or "Fin d -> Int",
            "law_assumptions": _assumption_statements_by_kind(assumptions, "random_walk_law"),
        }
        simple_symmetric_random_walk = {
            "process": process_name,
            "nearest_neighbor": "nearest" in text or "simple" in text,
            "symmetric": "symmetric" in text,
            "started_at_origin": "origin" in text or "started at 0" in text,
        }
        integer_lattice = {
            "notation": "Z^d" if "z^d" in text or "integer lattice" in text else "Z",
            "lean_representation": state_type or "Fin d -> Int",
        }
        lattice_point = {
            "origin": "origin" if "origin" in text else "0",
            "lean_representation": state_type or "Fin d -> Int",
        }
        if dimension_name or fixed_dimension:
            dimension_parameter = {
                "name": dimension_name or "fixed_dimension",
                "type": "Nat",
                "value": fixed_dimension,
                "assumptions": _assumption_statements_by_kind(assumptions, "positivity"),
            }
        if "recurrent" in text or "recurrence" in text or "infinitely" in text:
            recurrence = {
                "return_state": "origin" if "origin" in text else "0",
                "almost_sure_infinitely_many_returns": True,
                "expression": "forall ae omega, forall N, exists n >= N, X n omega = origin",
            }
        if "transient" in text or "transience" in text or "finitely many" in text:
            transience = {
                "return_state": "origin" if "origin" in text else "0",
                "almost_sure_finitely_many_returns": True,
            }
        if "d = 1" in text or "dimension" in text and ("1" in text and "2" in text):
            classification = {
                "parameter": dimension_name or "d",
                "recurrent_iff": "d = 1 or d = 2",
                "transient_when": "3 <= d" if "3" in text else "",
                "strength": str(conclusion.get("strength") or ""),
            }
        missing_api = [
            "missing_api: local Mathlib has no standard simple symmetric random walk on Z^d API",
            "missing_api: local Mathlib has no Polya recurrence theorem identifier",
            "missing_api: local Mathlib has no canonical random-walk recurrence/transience predicate",
        ]
        modeling_choices = [
            "modeling_choice: represent Z^d lattice points as Fin d -> Int",
            "modeling_choice: represent recurrence as almost surely infinitely many returns to origin",
        ]

    return ProbabilitySemanticIR(
        probability_space=probability_space,
        measure=measure,
        probability_measure=probability_measure,
        events=[_compact_variable(item) for item in event_vars],
        random_variables=[_compact_variable(item) for item in rv_vars],
        stochastic_processes=[_compact_variable(item) for item in process_vars],
        distributions=[
            {"assumption": str(item.get("statement"))}
            for item in assumptions
            if "distribution" in str(item.get("kind") or "").lower()
        ],
        independence=[
            {"assumption": str(item.get("statement"))}
            for item in assumptions
            if "independ" in str(item.get("kind") or "").lower()
        ],
        almost_sure=(
            [{"claim": str(conclusion.get("statement") or "")}]
            if "almost" in text or "ae" in text
            else []
        ),
        probability_one=(
            [{"claim": str(conclusion.get("statement") or "")}]
            if "probability one" in text or "almost surely" in text
            else []
        ),
        expectation=(
            [{"claim": str(conclusion.get("statement") or "")}]
            if "expectation" in text or "expected" in text
            else []
        ),
        markov_chain={"transition_model": "kernel_or_pmf"} if "markov" in text else {},
        random_walk=random_walk,
        simple_symmetric_random_walk=simple_symmetric_random_walk,
        integer_lattice=integer_lattice,
        lattice_point=lattice_point,
        recurrence=recurrence,
        transience=transience,
        dimension_parameter=dimension_parameter,
        classification=classification,
        missing_api=missing_api,
        modeling_choices=modeling_choices,
    )


def _variables_with_role(variables: list[Mapping[str, Any]], marker: str) -> list[Mapping[str, Any]]:
    lowered_marker = marker.lower()
    return [
        variable
        for variable in variables
        if lowered_marker in str(variable.get("role") or "").lower()
        or lowered_marker in str(variable.get("type") or "").lower()
    ]


def _fixed_lattice_dimension(text: str) -> str | None:
    if "one-dimensional" in text or "one dimensional" in text or " z " in f" {text} ":
        return "1"
    if "two-dimensional" in text or "two dimensional" in text or "z squared" in text:
        return "2"
    if "three-dimensional" in text or "three dimensional" in text or "z cubed" in text:
        return "3"
    match = re.search(r"\bFin\s+([0-9]+)\s*->\s*Int\b", text, re.IGNORECASE)
    if match:
        return match.group(1)
    return None


def _first_name(variables: list[Mapping[str, Any]]) -> str | None:
    for variable in variables:
        name = variable.get("name")
        if isinstance(name, str) and name.strip():
            return name
    return None


def _first_type(variables: list[Mapping[str, Any]]) -> str | None:
    for variable in variables:
        type_expr = variable.get("type")
        if isinstance(type_expr, str) and type_expr.strip():
            return type_expr
    return None


def _compact_variable(variable: Mapping[str, Any]) -> JsonDict:
    return _drop_empty(
        {
            "name": variable.get("name"),
            "type": variable.get("type"),
            "role": variable.get("role"),
            "properties": variable.get("properties"),
        }
    )


def _assumption_statements_by_kind(
    assumptions: list[Mapping[str, Any]],
    marker: str,
) -> list[str]:
    lowered_marker = marker.lower()
    return [
        str(assumption.get("statement"))
        for assumption in assumptions
        if lowered_marker in str(assumption.get("kind") or "").lower()
        and str(assumption.get("statement") or "").strip()
    ]


def _drop_empty(data: JsonDict) -> JsonDict:
    return {
        key: value
        for key, value in data.items()
        if value is not None and value != [] and value != {}
    }


def _require_mapping(data: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(data, Mapping):
        raise SemanticIRValidationError(f"{path} must be a JSON object")
    return data


def _optional_mapping(data: Mapping[str, Any], field_name: str, *, path: str) -> Mapping[str, Any] | None:
    value = data.get(field_name)
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise SemanticIRValidationError(f"{path}.{field_name} must be a JSON object")
    return value


def _optional_json_mapping(data: Mapping[str, Any], field_name: str, *, path: str) -> JsonDict:
    value = _optional_mapping(data, field_name, path=path)
    return dict(value or {})


def _optional_mapping_list(data: Mapping[str, Any], field_name: str, *, path: str) -> list[JsonDict]:
    value = data.get(field_name)
    if value is None:
        return []
    if not isinstance(value, list):
        raise SemanticIRValidationError(f"{path}.{field_name} must be a list")
    items: list[JsonDict] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise SemanticIRValidationError(
                f"{path}.{field_name}[{index}] must be a JSON object"
            )
        items.append(dict(item))
    return items


def _require_mapping_field(data: Mapping[str, Any], field_name: str, *, path: str) -> Mapping[str, Any]:
    value = data.get(field_name)
    if not isinstance(value, Mapping):
        raise SemanticIRValidationError(f"{path}.{field_name} must be a JSON object")
    return value


def _require_domain_tags(data: Mapping[str, Any], *, path: str) -> list[str]:
    value = data.get("domain_tags")
    if isinstance(value, str):
        raw_tags = [value]
    elif isinstance(value, list):
        if any(not isinstance(item, str) or not item.strip() for item in value):
            raise SemanticIRValidationError(
                f"{path}.domain_tags must be a list of non-empty strings"
            )
        raw_tags = list(value)
    else:
        raise SemanticIRValidationError(f"{path}.domain_tags must be a list")
    return normalize_domain_tags(raw_tags, path=f"{path}.domain_tags").domain_tags


def normalize_domain_tags(
    raw_tags: Sequence[str],
    *,
    path: str = "domain_tags",
) -> DomainTagNormalizationResult:
    """Normalize natural-language or canonical domain tags.

    Unknown residual fragments are retained as sanitized snake_case tags and
    reported as warnings so a mostly valid Semantic IR remains usable.
    """

    domain_tags: list[str] = []
    diagnostics: list[IRDiagnostic] = []
    for index, raw_tag in enumerate(raw_tags):
        if not isinstance(raw_tag, str) or not raw_tag.strip():
            raise SemanticIRValidationError(f"{path}[{index}] must be a non-empty string")
        for fragment in _split_domain_tag(raw_tag):
            slug = _domain_slug(fragment)
            if not slug:
                continue
            mapped_tags = DOMAIN_TAG_ALIASES.get(slug)
            if mapped_tags is None and slug in KNOWN_DOMAIN_TAGS:
                mapped_tags = (slug,)
            if mapped_tags is None:
                mapped_tags = (slug,)
                diagnostics.append(
                    IRDiagnostic(
                        category="unknown_domain_tag",
                        severity="warning",
                        message="Semantic IR uses an unknown residual domain tag.",
                        path=path,
                        evidence={"domain_tag": slug, "raw_domain_tag": raw_tag},
                    )
                )
            for mapped_tag in mapped_tags:
                if mapped_tag not in domain_tags:
                    domain_tags.append(mapped_tag)
    return DomainTagNormalizationResult(
        domain_tags=domain_tags,
        diagnostics=_dedupe_diagnostics(diagnostics),
    )


def _split_domain_tag(raw_tag: str) -> list[str]:
    return [
        fragment.strip()
        for fragment in DOMAIN_TAG_SPLIT_PATTERN.split(raw_tag)
        if fragment.strip()
    ]


def _domain_slug(value: str) -> str:
    text = value.strip().lower()
    text = text.replace("ℤ", "z").replace("z^d", "z d")
    text = re.sub(r"[^a-z0-9]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text


def _require_list(data: Mapping[str, Any], field_name: str, *, path: str) -> list[Any]:
    value = data.get(field_name)
    if not isinstance(value, list):
        raise SemanticIRValidationError(f"{path}.{field_name} must be a list")
    return list(value)


def _require_str(data: Mapping[str, Any], field_name: str, *, path: str) -> str:
    value = data.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise SemanticIRValidationError(f"{path}.{field_name} must be a non-empty string")
    return value


def _optional_str(data: Mapping[str, Any], field_name: str, *, path: str) -> str | None:
    value = data.get(field_name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise SemanticIRValidationError(f"{path}.{field_name} must be a string")
    stripped = value.strip()
    return stripped or None


def _require_str_list(data: Mapping[str, Any], field_name: str, *, path: str) -> list[str]:
    value = _require_list(data, field_name, path=path)
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise SemanticIRValidationError(
            f"{path}.{field_name} must be a list of non-empty strings"
        )
    return list(value)


def _require_nonempty_str_list(
    data: Mapping[str, Any],
    field_name: str,
    *,
    path: str,
) -> list[str]:
    value = _require_str_list(data, field_name, path=path)
    if not value:
        raise SemanticIRValidationError(f"{path}.{field_name} must not be empty")
    return value


def _optional_str_list(data: Mapping[str, Any], field_name: str, *, path: str) -> list[str]:
    value = data.get(field_name)
    if value is None:
        return []
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise SemanticIRValidationError(
            f"{path}.{field_name} must be a list of non-empty strings when present"
        )
    return list(value)


def _require_int(data: Mapping[str, Any], field_name: str, *, path: str) -> int:
    value = data.get(field_name)
    if not isinstance(value, int):
        raise SemanticIRValidationError(f"{path}.{field_name} must be an integer")
    return value


def _require_string_or_int(data: Mapping[str, Any], field_name: str, *, path: str) -> str | int:
    value = data.get(field_name)
    if isinstance(value, str) and value.strip():
        return value
    if isinstance(value, int):
        return value
    raise SemanticIRValidationError(f"{path}.{field_name} must be a non-empty string or integer")


def _optional_bool(
    data: Mapping[str, Any],
    field_name: str,
    *,
    path: str,
    default: bool,
) -> bool:
    value = data.get(field_name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise SemanticIRValidationError(f"{path}.{field_name} must be a boolean")
    return value
