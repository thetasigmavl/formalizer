from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from app.core.formalization_context import build_formalization_context
from app.core.formalizer_diagnostics import (
    build_formalizer_request_from_benchmark_row,
    collect_benchmark_formalizer_diagnostics,
    formalizer_request_diagnostics,
    main as formalizer_diagnostics_main,
)
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.llm.schemas import FormalizerRequest
from app.validation.semantic_ir import load_hard_theorem_benchmark_jsonl


HARD_DATASET = "benchmarks/datasets/hard_theorem_formalization.jsonl"


class FormalizerDiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rows = load_hard_theorem_benchmark_jsonl(HARD_DATASET)

    def test_benchmark_diagnostics_cover_existing_domains(self) -> None:
        client = LLMClient(MockLLMProvider())

        diagnostics = collect_benchmark_formalizer_diagnostics(
            llm_client=client,
            dataset_path=HARD_DATASET,
        )

        domains = {item["domain"] for item in diagnostics}
        self.assertIn("number_theory", domains)
        self.assertIn("graph_theory", domains)
        self.assertIn("topology", domains)
        self.assertTrue({"abstract_algebra", "group_theory"} & domains)
        self.assertTrue({"real_analysis", "analysis", "order_theory"} & domains)
        self.assertTrue({"probability", "measure_theory"} & domains)
        for item in diagnostics:
            self.assertEqual(item["prompt_name"], "formalizer")
            self.assertIn("prompt_version", item)
            self.assertIn("prompt_hash", item)
            self.assertIn("input_chars", item)
            self.assertIn("rendered_prompt_chars", item)
            self.assertIn("formalizer_input_chars", item)
            self.assertIn("retrieved_context_chars", item)
            self.assertIn("normalized_intent_chars", item)
            self.assertIn("formalization_context_chars", item)
            self.assertIn("formalization_context_domain_tags", item)
            self.assertIn("max_tokens", item)
            self.assertFalse(item["response_format_enabled"])
            self.assertNotIn("natural_language", item)

    def test_diagnostics_cli_dry_run_does_not_require_live_provider(self) -> None:
        stream = io.StringIO()

        with redirect_stdout(stream):
            exit_code = formalizer_diagnostics_main(
                ["--dataset", HARD_DATASET, "--limit", "2"]
            )

        self.assertEqual(exit_code, 0)
        lines = [line for line in stream.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        first = json.loads(lines[0])
        self.assertEqual(first["provider"], "mock")
        self.assertEqual(first["prompt_name"], "formalizer")
        self.assertFalse(first["response_format_enabled"])

    def test_renamed_variables_keep_same_request_shape_without_special_branch(self) -> None:
        client = LLMClient(MockLLMProvider())
        request_a = _nat_identity_request(variable_name="n", language="en")
        request_b = _nat_identity_request(variable_name="m", language="zh")

        diag_a = formalizer_request_diagnostics(
            llm_client=client,
            request=request_a,
            size_metadata={"candidate_count_requested": 1},
        )
        diag_b = formalizer_request_diagnostics(
            llm_client=client,
            request=request_b,
            size_metadata={"candidate_count_requested": 1},
        )

        self.assertEqual(diag_a["prompt_name"], diag_b["prompt_name"])
        self.assertEqual(diag_a["prompt_version"], diag_b["prompt_version"])
        self.assertFalse(diag_a["response_format_enabled"])
        self.assertFalse(diag_b["response_format_enabled"])
        for diagnostics in (diag_a, diag_b):
            serialized = str(diagnostics)
            self.assertNotIn("special", serialized.lower())
            self.assertNotIn("branch", serialized.lower())
            self.assertNotIn("自然数", serialized)
            self.assertNotIn("degree at least 2", serialized)

    def test_same_domain_different_theorem_families_use_same_diagnostics_path(self) -> None:
        client = LLMClient(MockLLMProvider())
        number_theory_rows = [
            row for row in self.rows if row.domain == "number_theory"
        ][:2]
        self.assertEqual(len(number_theory_rows), 2)

        diagnostics = []
        for row in number_theory_rows:
            request, size_metadata = build_formalizer_request_from_benchmark_row(row)
            diagnostics.append(
                formalizer_request_diagnostics(
                    llm_client=client,
                    request=request,
                    size_metadata=size_metadata,
                )
            )

        self.assertEqual(
            {item["prompt_name"] for item in diagnostics},
            {"formalizer"},
        )
        self.assertEqual(
            {item["prompt_version"] for item in diagnostics},
            {diagnostics[0]["prompt_version"]},
        )
        self.assertTrue(
            all(not item["response_format_enabled"] for item in diagnostics)
        )

    def test_runtime_code_has_no_specific_problem_or_domain_only_branch(self) -> None:
        runtime_paths = [
            Path("app/core/pipeline.py"),
            Path("app/core/formalization_context.py"),
            Path("app/core/formalizer_diagnostics.py"),
            Path("app/llm/client.py"),
            Path("app/validation/semantic_diagnostics.py"),
        ]
        forbidden_literals = (
            "无向图每个顶点度数都 >= 2",
            "degree at least 2",
            "graph" + "_only",
            "formalizer" + "_graph",
            "graph_cycle_min_degree",
            "benchmark id",
            "task_id ==",
        )

        for path in runtime_paths:
            text = path.read_text(encoding="utf-8")
            for forbidden in forbidden_literals:
                self.assertNotIn(forbidden, text, msg=f"{forbidden!r} in {path}")


def _nat_identity_request(*, variable_name: str, language: str) -> FormalizerRequest:
    canonical = f"For every natural number {variable_name}, {variable_name} = {variable_name}."
    original = (
        canonical
        if language == "en"
        else f"对于自然数{variable_name}，{variable_name}等于它本身。"
    )
    normalized_intent = {
        "domain": "number_theory",
        "variables": [{"name": variable_name, "type": "Nat", "role": "quantity"}],
        "assumptions": [],
        "claim": f"{variable_name} = {variable_name}",
        "formal_choices": ["Use Nat for natural numbers"],
        "ambiguities": [],
        "confidence": 0.7,
        "semantic_ir": {
            "domain_tags": ["number_theory"],
            "variables": [
                {
                    "name": variable_name,
                    "type": "Nat",
                    "role": "quantity",
                }
            ],
            "quantifiers": [
                {
                    "kind": "forall",
                    "variables": [variable_name],
                    "scope": "natural numbers",
                    "order": 1,
                }
            ],
            "assumptions": [],
            "conclusion": {
                "kind": "identity",
                "statement": f"{variable_name} = {variable_name}",
                "variables": [variable_name],
            },
            "mathlib_hints": {"imports": ["Mathlib"], "api_names": ["Nat"]},
            "target_lean_shape_hints": ["theorem identity (n : Nat) : n = n"],
            "validation_expectations": {
                "expected_conclusion_kinds": ["identity"],
            },
        },
    }
    context = build_formalization_context(
        original_problem=original,
        canonical_english=canonical,
        normalized_intent=normalized_intent,
        retrieved_candidates=[],
        domain_hint="number_theory",
    )
    return FormalizerRequest(
        original_problem=original,
        canonical_english=canonical,
        normalized_intent=normalized_intent,
        retrieved_candidates=[],
        formalization_context=context,
    )


if __name__ == "__main__":
    unittest.main()
