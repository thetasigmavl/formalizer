from __future__ import annotations

import copy
import unittest

from app.llm.schemas import NormalizerResponse
from app.validation.semantic_ir import (
    SemanticIR,
    SemanticIRValidationError,
    canonical_ir_summary,
    compare_semantic_ir,
    load_hard_theorem_benchmark_jsonl,
    validate_hard_theorem_benchmark_rows,
    validate_ir_semantics,
)


HARD_DATASET = "benchmarks/datasets/hard_theorem_formalization.jsonl"


class SemanticIRTests(unittest.TestCase):
    def test_schema_validation_and_json_roundtrip(self) -> None:
        ir = SemanticIR.from_dict(_base_ir_dict())

        roundtripped = SemanticIR.from_json(ir.to_json())

        self.assertEqual(roundtripped.to_dict(), ir.to_dict())
        self.assertEqual(canonical_ir_summary(roundtripped), canonical_ir_summary(ir))

    def test_schema_validation_rejects_malformed_ir_with_path(self) -> None:
        data = _base_ir_dict()
        del data["conclusion"]

        with self.assertRaises(SemanticIRValidationError) as context:
            SemanticIR.from_dict(data)

        self.assertIn("expected_ir.conclusion", str(context.exception))
        self.assertIn("must be a JSON object", str(context.exception))

    def test_compare_identical_ir_has_no_failures(self) -> None:
        expected = SemanticIR.from_dict(_base_ir_dict())
        actual = SemanticIR.from_dict(_base_ir_dict())

        result = compare_semantic_ir(expected, actual)

        self.assertTrue(result.matched)
        self.assertEqual(_categories(result), [])

    def test_hard_theorem_dataset_loads_and_validates_expected_ir(self) -> None:
        rows = load_hard_theorem_benchmark_jsonl(HARD_DATASET)
        report = validate_hard_theorem_benchmark_rows(rows)

        self.assertGreaterEqual(len(rows), 25)
        self.assertTrue(report["valid"], report["diagnostics"])
        self.assertEqual(report["failure_count"], 0)
        self.assertTrue(
            {
                "number_theory",
                "combinatorics",
                "graph_theory",
                "real_analysis",
                "topology",
                "probability",
                "measure_theory",
                "linear_algebra",
                "abstract_algebra",
                "order_theory",
                "lattice_theory",
            }.issubset(set(report["domain_counts"]))
        )
        random_walk_cases = [
            row
            for row in rows
            if "random_walk" in row.expected_ir.domain_tags
            or row.domain == "probability"
            and "random walk" in row.natural_language.lower()
        ]
        self.assertGreaterEqual(len(random_walk_cases), 3)

    def test_hard_benchmark_ir_rows_fit_normalizer_semantic_ir_field(self) -> None:
        rows = load_hard_theorem_benchmark_jsonl(HARD_DATASET)

        for row in rows:
            with self.subTest(row=row.id):
                normalized = NormalizerResponse.from_dict(
                    {
                        "domain": row.domain,
                        "variables": [
                            {
                                "name": variable.name,
                                "type": variable.type,
                                "role": variable.role,
                            }
                            for variable in row.expected_ir.variables
                        ],
                        "assumptions": [
                            assumption.statement
                            for assumption in row.expected_ir.assumptions
                        ],
                        "claim": row.expected_ir.conclusion.statement,
                        "formal_choices": list(row.lean_shape_hints),
                        "ambiguities": list(row.ambiguity_notes),
                        "confidence": 0.7,
                        "semantic_ir": row.expected_ir.to_dict(),
                    }
                )

                self.assertIsNotNone(normalized.semantic_ir)
                self.assertEqual(
                    normalized.to_dict()["semantic_ir"]["theorem_id"],
                    row.id,
                )

    def test_missing_domain_diagnostic(self) -> None:
        expected = SemanticIR.from_dict(_base_ir_dict())
        actual = SemanticIR.from_dict(_base_ir_dict(domain_tags=[]))

        result = compare_semantic_ir(expected, actual)

        self.assertFalse(result.matched)
        self.assertIn("missing_domain", _categories(result))

    def test_missing_quantifier_diagnostic(self) -> None:
        expected = SemanticIR.from_dict(_base_ir_dict())
        actual = SemanticIR.from_dict(_base_ir_dict(quantifiers=[]))

        result = compare_semantic_ir(expected, actual)

        self.assertFalse(result.matched)
        self.assertIn("missing_quantifier", _categories(result))

    def test_missing_positivity_assumption_diagnostic(self) -> None:
        result = _compare_missing_assumption("positivity")

        self.assertIn("missing_positivity_assumption", _categories(result))

    def test_missing_finiteness_assumption_diagnostic(self) -> None:
        result = _compare_missing_assumption("finiteness")

        self.assertIn("missing_finiteness_assumption", _categories(result))

    def test_missing_measurability_assumption_diagnostic(self) -> None:
        result = _compare_missing_assumption("measurability")

        self.assertIn("missing_measurability_assumption", _categories(result))

    def test_generic_missing_assumption_diagnostic(self) -> None:
        result = _compare_missing_assumption("continuity")

        self.assertIn("missing_assumption", _categories(result))

    def test_conclusion_strengthened_diagnostic(self) -> None:
        expected = SemanticIR.from_dict(
            _base_ir_dict(
                conclusion={
                    "kind": "existence",
                    "statement": "There exists x with P x.",
                    "strength": "existence",
                    "variables": ["x"],
                },
                validation_expectations={"expected_conclusion_kinds": ["existence"]},
            )
        )
        actual = SemanticIR.from_dict(
            _base_ir_dict(
                conclusion={
                    "kind": "existence",
                    "statement": "There exists a unique x with P x.",
                    "strength": "uniqueness",
                    "variables": ["x"],
                },
                validation_expectations={"expected_conclusion_kinds": ["existence"]},
            )
        )

        result = compare_semantic_ir(expected, actual)

        self.assertFalse(result.matched)
        self.assertIn("stronger_statement", _categories(result))

    def test_conclusion_weakened_diagnostic(self) -> None:
        expected = SemanticIR.from_dict(
            _base_ir_dict(
                conclusion={
                    "kind": "equivalence",
                    "statement": "P iff Q.",
                    "strength": "equivalence",
                    "variables": ["x"],
                },
                validation_expectations={"expected_conclusion_kinds": ["equivalence"]},
            )
        )
        actual = SemanticIR.from_dict(
            _base_ir_dict(
                conclusion={
                    "kind": "equivalence",
                    "statement": "P implies Q.",
                    "strength": "one_direction",
                    "variables": ["x"],
                },
                validation_expectations={"expected_conclusion_kinds": ["equivalence"]},
            )
        )

        result = compare_semantic_ir(expected, actual)

        self.assertFalse(result.matched)
        self.assertIn("weaker_statement", _categories(result))

    def test_ambiguous_theorem_statement_diagnostic(self) -> None:
        ir = SemanticIR.from_dict(
            _base_ir_dict(
                ambiguity_notes=[
                    {
                        "topic": "model_choice",
                        "description": "The object model is underspecified.",
                        "severity": "high",
                    }
                ],
                validation_expectations={
                    "requires_human_ambiguity_resolution": True,
                },
            )
        )

        diagnostics = validate_ir_semantics(ir)

        self.assertIn("ambiguous_theorem_statement", _diagnostic_categories(diagnostics))

    def test_unknown_domain_tag_diagnostic(self) -> None:
        ir = SemanticIR.from_dict(_base_ir_dict(domain_tags=["mystery_math"]))

        diagnostics = validate_ir_semantics(ir)

        self.assertIn("unknown_domain_tag", _diagnostic_categories(diagnostics))
        self.assertEqual(
            _diagnostic_severity(diagnostics, "unknown_domain_tag"),
            "warning",
        )

    def test_domain_tag_normalization_accepts_observed_random_walk_phrase(self) -> None:
        response = NormalizerResponse.from_dict(
            {
                "domain": "probability",
                "variables": [{"name": "d", "type": "Nat", "role": "dimension"}],
                "assumptions": [],
                "claim": "simple symmetric random walk on Z^d is recurrent iff d = 1 or d = 2",
                "formal_choices": [],
                "ambiguities": [],
                "confidence": 0.62,
                "semantic_ir": _base_ir_dict(
                    domain_tags=["probability theory / random walks on lattices"],
                    theorem_family="polya_random_walk_recurrence",
                    conclusion={
                        "kind": "dimension_split_recurrence",
                        "statement": "The walk is recurrent iff d = 1 or d = 2.",
                        "strength": "equivalence",
                        "variables": ["d"],
                    },
                    validation_expectations={
                        "expected_conclusion_kinds": ["dimension_split_recurrence"]
                    },
                ),
            }
        )

        self.assertIsNotNone(response.semantic_ir)
        tags = set((response.semantic_ir or {}).get("domain_tags", []))
        self.assertTrue({"probability", "random_walk", "lattice_theory"}.issubset(tags))
        self.assertFalse(
            any("unknown_domain_tag" in warning for warning in response.semantic_ir_warnings)
        )

    def test_domain_tag_normalization_supports_delimiters(self) -> None:
        ir = SemanticIR.from_dict(
            _base_ir_dict(domain_tags=["topological spaces, linear algebra and graph theory"])
        )

        self.assertEqual(
            ir.domain_tags,
            ["topology", "linear_algebra", "graph_theory"],
        )

    def test_unknown_residual_domain_warns_but_ir_is_retained(self) -> None:
        response = NormalizerResponse.from_dict(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "n = n",
                "formal_choices": [],
                "ambiguities": [],
                "confidence": 0.7,
                "semantic_ir": _base_ir_dict(domain_tags=["number theory / mystery mathematics"]),
            }
        )

        self.assertIsNotNone(response.semantic_ir)
        tags = (response.semantic_ir or {}).get("domain_tags", [])
        self.assertIn("number_theory", tags)
        self.assertIn("mystery_mathematics", tags)
        self.assertTrue(
            any("unknown_domain_tag" in warning for warning in response.semantic_ir_warnings),
            response.semantic_ir_warnings,
        )

    def test_polya_random_walk_metadata_is_represented(self) -> None:
        rows = load_hard_theorem_benchmark_jsonl(HARD_DATASET)
        polya = next(
            row for row in rows if row.id == "prob_polya_random_walk_recurrence"
        )
        ir = polya.expected_ir

        self.assertIn("random_walk", ir.domain_tags)
        self.assertIn("probability", ir.domain_tags)
        self.assertIn("dimension_split_recurrence_transience", ir.conclusion.kind)
        self.assertIn("recurrent", ir.conclusion.statement.lower())
        self.assertIn("transient", ir.conclusion.statement.lower())

        roles = {variable.role for variable in ir.variables}
        self.assertIn("random_walk", roles)
        self.assertIn("lattice_dimension", roles)
        self.assertIn("probability_measure", roles)

        assumption_kinds = {assumption.kind for assumption in ir.assumptions}
        self.assertIn("probability_space", assumption_kinds)
        self.assertIn("random_walk_law", assumption_kinds)
        self.assertTrue(ir.ambiguity_notes)
        self.assertTrue(
            any("recurrence" in note.description.lower() for note in ir.ambiguity_notes)
        )


def _base_ir_dict(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "theorem_id": "sample_ir",
        "source_text": "For every positive natural number n, n is positive.",
        "canonical_statement": "For every natural number n, if 0 < n then n is positive.",
        "domain_tags": ["number_theory"],
        "variables": [
            {
                "name": "n",
                "type": "Nat",
                "role": "quantity",
                "domain": "number_theory",
            }
        ],
        "quantifiers": [
            {
                "kind": "forall",
                "variables": ["n"],
                "scope": "natural numbers",
                "order": 1,
            }
        ],
        "assumptions": [
            {
                "id": "hn_pos",
                "kind": "positivity",
                "statement": "0 < n",
                "variables": ["n"],
            }
        ],
        "conclusion": {
            "kind": "positivity",
            "statement": "0 < n",
            "strength": "exact",
            "variables": ["n"],
        },
        "theorem_family": "positive_nat_identity",
        "ambiguity_notes": [],
        "mathlib_hints": {
            "imports": ["Mathlib"],
            "namespaces": ["Nat"],
            "api_names": ["Nat"],
        },
        "target_lean_shape_hints": ["theorem sample_ir (n : Nat) (hn : 0 < n)"],
        "validation_expectations": {
            "required_assumption_kinds": ["positivity"],
            "expected_conclusion_kinds": ["positivity"],
        },
    }
    cloned = copy.deepcopy(data)
    cloned.update(overrides)
    tags = cloned.get("domain_tags")
    raw_tags = " ".join(tags if isinstance(tags, list) else [str(tags or "")]).lower()
    family = str(cloned.get("theorem_family") or "").lower()
    if "random" in raw_tags or "random_walk" in raw_tags or "polya" in family:
        cloned.setdefault("probability_ir", _minimal_random_walk_probability_ir())
    return cloned


def _minimal_random_walk_probability_ir() -> dict[str, object]:
    return {
        "probability_space": {"sample_space": "Omega", "measure": "P"},
        "measure": {"name": "P", "type": "Measure Omega"},
        "probability_measure": {
            "name": "P",
            "mathlib_hint": "MeasureTheory.IsProbabilityMeasure",
        },
        "stochastic_processes": [
            {"name": "X", "type": "Nat -> Omega -> Fin d -> Int"}
        ],
        "random_walk": {
            "process": "X",
            "time_index": "Nat",
            "state_space": "Fin d -> Int",
        },
        "simple_symmetric_random_walk": {
            "nearest_neighbor": True,
            "symmetric": True,
        },
        "integer_lattice": {
            "notation": "Z^d",
            "lean_representation": "Fin d -> Int",
        },
        "lattice_point": {
            "origin": "origin",
            "lean_representation": "Fin d -> Int",
        },
        "recurrence": {
            "return_state": "origin",
            "almost_sure_infinitely_many_returns": True,
        },
        "dimension_parameter": {"name": "d", "type": "Nat"},
        "classification": {"recurrent_iff": "d = 1 or d = 2"},
        "missing_api": [
            "missing_api: local Mathlib has no standard simple symmetric random walk on Z^d API"
        ],
        "modeling_choices": [
            "modeling_choice: represent Z^d as Fin d -> Int"
        ],
    }


def _compare_missing_assumption(kind: str):
    expected = SemanticIR.from_dict(
        _base_ir_dict(
            assumptions=[
                {
                    "id": f"missing_{kind}",
                    "kind": kind,
                    "statement": f"Required {kind} hypothesis",
                    "variables": ["n"],
                }
            ],
            validation_expectations={"required_assumption_kinds": [kind]},
        )
    )
    actual = SemanticIR.from_dict(
        _base_ir_dict(
            assumptions=[],
            validation_expectations={"expected_conclusion_kinds": ["positivity"]},
        )
    )
    return compare_semantic_ir(expected, actual)


def _categories(result) -> list[str]:
    return _diagnostic_categories(result.diagnostics)


def _diagnostic_categories(diagnostics) -> list[str]:
    return [diagnostic.category for diagnostic in diagnostics]


def _diagnostic_severity(diagnostics, category: str) -> str | None:
    for diagnostic in diagnostics:
        if diagnostic.category == category:
            return diagnostic.severity
    return None


if __name__ == "__main__":
    unittest.main()
