from __future__ import annotations

import copy
import unittest

from app.retrieval.semantic_ir import DEFAULT_MAX_SEMANTIC_SUBQUERIES
from app.validation.hard_theorem_audit import (
    audit_hard_theorem_dataset,
    audit_hard_theorem_rows,
)
from app.validation.semantic_ir import (
    HardTheoremBenchmarkRow,
    load_hard_theorem_benchmark_jsonl,
)


HARD_DATASET = "benchmarks/datasets/hard_theorem_formalization.jsonl"


class HardTheoremAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rows = load_hard_theorem_benchmark_jsonl(HARD_DATASET)

    def test_audit_passes_current_hard_theorem_dataset(self) -> None:
        report = audit_hard_theorem_dataset(HARD_DATASET).to_dict()

        self.assertTrue(report["passed"], _issues(report))
        self.assertGreaterEqual(report["total_cases"], 25)
        self.assertEqual(report["failure_count"], 0)
        self.assertIn("probability", report["domain_counts"])
        self.assertIn("topology", report["domain_counts"])

    def test_audit_fails_when_quantifier_removed(self) -> None:
        row = _mutated_row(
            self.rows,
            "linear_rank_nullity_finite_dimensional",
            lambda data: data["expected_ir"].update({"quantifiers": []}),
        )

        report = audit_hard_theorem_rows([row]).to_dict()

        self.assertFalse(report["passed"])
        self.assertIn("missing_quantifier", _categories(report))

    def test_audit_fails_when_variable_domain_removed(self) -> None:
        row = _mutated_row(
            self.rows,
            "topology_compact_image_continuous",
            lambda data: data["expected_ir"]["variables"][0].pop("domain"),
        )

        report = audit_hard_theorem_rows([row]).to_dict()

        self.assertFalse(report["passed"])
        self.assertIn("missing_object_domain", _categories(report))

    def test_audit_fails_when_required_assumption_removed(self) -> None:
        def mutate(data):
            assumptions = data["expected_ir"]["assumptions"]
            data["expected_ir"]["assumptions"] = [
                item for item in assumptions if item["kind"] != "connectivity"
            ]

        row = _mutated_row(self.rows, "graph_eulerian_circuit_even_degree", mutate)

        report = audit_hard_theorem_rows([row]).to_dict()

        self.assertFalse(report["passed"])
        self.assertIn("missing_required_assumption", _categories(report))

    def test_audit_detects_missing_probability_space_signal(self) -> None:
        def mutate(data):
            ir = data["expected_ir"]
            ir["assumptions"] = [
                item for item in ir["assumptions"] if item["kind"] != "probability_space"
            ]
            ir["variables"] = [
                {
                    **item,
                    "role": item["role"].replace("probability_measure", "measure"),
                    "domain": "measure_theory" if item["domain"] == "probability" else item["domain"],
                }
                for item in ir["variables"]
            ]
            ir["source_text"] = ir["source_text"].replace("probability", "measure")
            ir["canonical_statement"] = ir["canonical_statement"].replace("probability", "measure")
            data["expected_canonical"] = ir["canonical_statement"]

        row = _mutated_row(self.rows, "prob_borel_cantelli_first", mutate)

        report = audit_hard_theorem_rows([row]).to_dict()

        self.assertFalse(report["passed"])
        self.assertIn("missing_probability_space_signal", _categories(report))

    def test_audit_detects_missing_measurability_signal(self) -> None:
        def mutate(data):
            ir = data["expected_ir"]
            ir["assumptions"] = [
                item for item in ir["assumptions"] if item["kind"] != "measurability"
            ]
            ir["mathlib_hints"]["api_names"] = [
                item for item in ir["mathlib_hints"]["api_names"] if "Measurable" not in item
            ]

        row = _mutated_row(self.rows, "measure_tonelli_nonnegative", mutate)

        report = audit_hard_theorem_rows([row]).to_dict()

        self.assertFalse(report["passed"])
        self.assertIn("missing_measurability_signal", _categories(report))

    def test_audit_detects_missing_topology_signal(self) -> None:
        def mutate(data):
            ir = data["expected_ir"]
            ir["source_text"] = "A mapped set has a property."
            ir["canonical_statement"] = "A mapped set has a property."
            data["expected_canonical"] = ir["canonical_statement"]
            ir["assumptions"] = []
            ir["conclusion"]["statement"] = "The image has the target property."
            ir["mathlib_hints"] = {
                "imports": ["Mathlib"],
                "namespaces": [],
                "structures": [],
                "theorem_names": [],
                "api_names": [],
                "expression_hints": [],
            }
            ir["target_lean_shape_hints"] = ["Bind source and target spaces."]
            for variable in ir["variables"]:
                variable["role"] = "object"
                variable["description"] = ""

        row = _mutated_row(self.rows, "topology_compact_image_continuous", mutate)

        report = audit_hard_theorem_rows([row]).to_dict()

        self.assertFalse(report["passed"])
        self.assertIn("missing_topology_signal", _categories(report))

    def test_audit_detects_missing_graph_finiteness_or_connectivity_signal(self) -> None:
        def mutate(data):
            ir = data["expected_ir"]
            ir["assumptions"] = [
                item
                for item in ir["assumptions"]
                if item["kind"] not in {"finiteness", "connectivity"}
            ]
            ir["source_text"] = "A graph has a circuit property."
            ir["canonical_statement"] = "A graph has a circuit property."
            data["expected_canonical"] = ir["canonical_statement"]
            for variable in ir["variables"]:
                variable["role"] = "graph_object"
                variable["properties"] = []

        row = _mutated_row(self.rows, "graph_eulerian_circuit_even_degree", mutate)

        report = audit_hard_theorem_rows([row]).to_dict()

        self.assertFalse(report["passed"])
        self.assertIn("missing_graph_structure_signal", _categories(report))

    def test_audit_detects_missing_algebraic_structure_signal(self) -> None:
        def mutate(data):
            ir = data["expected_ir"]
            ir["variables"] = [
                {**item, "type": "Type", "role": "object", "domain": "set_theory"}
                for item in ir["variables"]
            ]
            ir["assumptions"] = [
                item for item in ir["assumptions"] if item["kind"] != "algebraic_structure"
            ]
            ir["source_text"] = "A function has an isomorphic quotient property."
            ir["canonical_statement"] = ir["source_text"]
            data["expected_canonical"] = ir["canonical_statement"]
            ir["mathlib_hints"] = {
                "imports": ["Mathlib"],
                "namespaces": ["Set"],
                "structures": [],
                "theorem_names": [],
                "api_names": [],
                "expression_hints": [],
            }

        row = _mutated_row(self.rows, "algebra_first_isomorphism_group", mutate)

        report = audit_hard_theorem_rows([row]).to_dict()

        self.assertFalse(report["passed"])
        self.assertIn("missing_algebraic_structure_signal", _categories(report))

    def test_audit_detects_missing_polya_dimension_or_recurrence_split(self) -> None:
        def mutate(data):
            ir = data["expected_ir"]
            ir["variables"] = [
                item for item in ir["variables"] if item["role"] != "lattice_dimension"
            ]
            ir["quantifiers"] = [
                {
                    **item,
                    "variables": ["S"],
                    "scope": item["scope"].replace("dimension d", "state space"),
                }
                for item in ir["quantifiers"]
            ]
            ir["conclusion"]["statement"] = "The random walk has a return property."
            ir["conclusion"]["kind"] = "return_property"
            ir["theorem_family"] = "random_walk_return_property"
            ir["target_lean_shape_hints"] = [
                hint
                for hint in ir["target_lean_shape_hints"]
                if "dimension" not in hint.lower()
            ]

        row = _mutated_row(self.rows, "prob_polya_random_walk_recurrence", mutate)

        report = audit_hard_theorem_rows([row]).to_dict()

        self.assertFalse(report["passed"])
        categories = set(_categories(report))
        self.assertTrue(
            {
                "missing_random_walk_dimension_signal",
                "missing_polya_recurrence_transience_split",
            }
            & categories,
            categories,
        )

    def test_retrieval_plan_audit_records_bounded_queries_and_domain_signals(self) -> None:
        row = _row(self.rows, "prob_polya_random_walk_recurrence")

        report = audit_hard_theorem_rows([row]).to_dict()
        signals = _signals(report)

        self.assertTrue(signals["retrieval_plan_valid"]["passed"])
        self.assertLessEqual(
            signals["retrieval_plan_valid"]["details"]["query_count"],
            DEFAULT_MAX_SEMANTIC_SUBQUERIES,
        )
        self.assertTrue(signals["retrieval_random_walk_signal"]["passed"])
        self.assertTrue(signals["retrieval_dimension_signal"]["passed"])
        self.assertTrue(signals["retrieval_recurrence_transience_signal"]["passed"])
        self.assertTrue(signals["retrieval_probability_signal"]["passed"])
        self.assertTrue(signals["retrieval_markov_signal"]["passed"])

    def test_formalizer_prompt_input_audit_includes_semantic_ir(self) -> None:
        row = _row(self.rows, "topology_connected_image_continuous")

        report = audit_hard_theorem_rows([row]).to_dict()
        signals = _signals(report)

        self.assertTrue(signals["formalizer_semantic_ir"]["passed"])
        self.assertTrue(signals["formalizer_compact_legacy_fields"]["passed"])
        self.assertTrue(signals["formalizer_compact_context"]["passed"])
        self.assertTrue(signals["formalizer_retrieval_context_slot"]["passed"])
        self.assertTrue(signals["formalizer_mathlib_hints"]["passed"])
        self.assertTrue(signals["formalizer_lean_shape_hints"]["passed"])

    def test_repair_prompt_input_audit_includes_semantic_ir_and_sanitized_error_report(self) -> None:
        row = _row(self.rows, "measure_dominated_convergence_real")

        report = audit_hard_theorem_rows([row]).to_dict()
        signals = _signals(report)

        self.assertTrue(signals["repair_semantic_ir"]["passed"])
        self.assertTrue(signals["repair_error_report_compact"]["passed"])
        self.assertTrue(signals["repair_error_report_sanitized"]["passed"])

    def test_p8b_runtime_contract_signals_are_recorded(self) -> None:
        row = _row(self.rows, "topology_compact_image_continuous")

        report = audit_hard_theorem_rows([row]).to_dict()
        signals = _signals(report)

        self.assertTrue(signals["p8b_import_strategy_metadata_contract"]["passed"])
        self.assertGreater(
            signals["p8b_import_strategy_metadata_contract"]["details"][
                "narrow_plan_count"
            ],
            0,
        )
        self.assertTrue(signals["p8b_fallback_reason_contract"]["passed"])
        self.assertTrue(signals["p8b_validation_policy_contract"]["passed"])
        self.assertIn(
            "fake_uninterpreted_predicate",
            signals["p8b_validation_policy_contract"]["details"][
                "hard_reject_categories"
            ],
        )
        self.assertIn(
            "roundtrip_uncertain",
            signals["p8b_validation_policy_contract"]["details"][
                "soft_review_warnings"
            ],
        )


def _row(rows, row_id: str):
    return next(row for row in rows if row.id == row_id)


def _mutated_row(rows, row_id: str, mutate):
    data = copy.deepcopy(_row(rows, row_id).to_dict())
    mutate(data)
    return HardTheoremBenchmarkRow.from_dict(data, line_number=1)


def _categories(report):
    return [
        issue["category"]
        for case in report["case_results"]
        for issue in case["issues"]
    ]


def _issues(report):
    return [
        (case["case_id"], issue)
        for case in report["case_results"]
        for issue in case["issues"]
    ]


def _signals(report):
    case = report["case_results"][0]
    return {signal["name"]: signal for signal in case["checked_signals"]}


if __name__ == "__main__":
    unittest.main()
