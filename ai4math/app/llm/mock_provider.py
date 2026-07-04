"""Deterministic mock provider for LLM client tests and local development."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping


MockResponse = Mapping[str, Any] | str
MockResponseFactory = Callable[[str, str], MockResponse]


@dataclass(frozen=True)
class MockLLMProviderCall:
    prompt_name: str
    prompt: str
    temperature: float
    max_tokens: int
    response_format: Mapping[str, object] | None = None
    provider_options: Mapping[str, object] | None = None


class MockLLMProvider:
    provider_name = "mock"

    def __init__(
        self,
        responses: Mapping[str, MockResponse | MockResponseFactory] | None = None,
        *,
        model_name: str = "mock-ai4math-llm",
    ) -> None:
        self.model_name = model_name
        self.responses = dict(_default_responses())
        if responses:
            self.responses.update(responses)
        self.calls: list[MockLLMProviderCall] = []

    def complete(
        self,
        *,
        prompt_name: str,
        prompt: str,
        temperature: float,
        max_tokens: int,
        response_format: Mapping[str, object] | None = None,
        provider_options: Mapping[str, object] | None = None,
    ) -> str:
        self.calls.append(
            MockLLMProviderCall(
                prompt_name=prompt_name,
                prompt=prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
                provider_options=provider_options,
            )
        )
        try:
            response = self.responses[prompt_name]
        except KeyError as exc:
            raise ValueError(f"No mock response configured for prompt {prompt_name!r}") from exc

        if callable(response):
            response = response(prompt_name, prompt)
        if isinstance(response, str):
            return response
        return json.dumps(response, ensure_ascii=False)


def _default_responses() -> dict[str, MockResponse]:
    lean_code = (
        "import Mathlib\n\n"
        "set_option autoImplicit false\n\n"
        "theorem number_theory_sum_first_n_odd_numbers (n : Nat) :\n"
        "    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by\n"
        "  sorry"
    )
    candidate = {
        "theorem_name": "number_theory_sum_first_n_odd_numbers",
        "lean_code": lean_code,
        "imports": ["Mathlib"],
        "formalization_notes": [
            "Finset.range n represents k = 0,...,n-1.",
            "Use parser-stable method syntax: (Finset.range n).sum (fun k => ...).",
            "The kth odd number is represented as 2 * k + 1.",
        ],
        "possible_issues": [],
        "confidence": 0.86,
    }
    normalized = {
        "domain": "number_theory",
        "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
        "assumptions": [],
        "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
        "formal_choices": [
            "Use Nat for n",
            "Use zero-based indexing",
            "Use Finset.range n",
            "Use parser-stable (Finset.range n).sum (fun k => ...) syntax",
            "The kth odd number is 2*k + 1",
        ],
        "ambiguities": [],
        "confidence": 0.91,
        "semantic_ir": {
            "theorem_id": "number_theory_sum_first_n_odd_numbers",
            "source_text": (
                "For every natural number n, the sum of the first n odd numbers "
                "is n squared."
            ),
            "canonical_statement": (
                "For every natural number n, the sum of the first n odd numbers "
                "is n squared."
            ),
            "domain_tags": ["number_theory"],
            "variables": [
                {
                    "name": "n",
                    "type": "Nat",
                    "role": "count",
                    "domain": "number_theory",
                    "description": "number of odd terms in the finite sum",
                },
                {
                    "name": "k",
                    "type": "Nat",
                    "role": "finite_sum_index",
                    "domain": "number_theory",
                    "depends_on": ["n"],
                },
            ],
            "quantifiers": [
                {
                    "kind": "forall",
                    "variables": ["n"],
                    "scope": "natural numbers",
                    "order": 1,
                }
            ],
            "assumptions": [],
            "conclusion": {
                "kind": "finite_sum_identity",
                "statement": "sum over k in Finset.range n of 2*k + 1 equals n^2",
                "strength": "exact",
                "variables": ["n"],
                "expression_hints": [
                    "(Finset.range n).sum",
                    "2 * k + 1",
                    "n ^ 2",
                ],
            },
            "theorem_family": "finite_sum_odd_numbers",
            "ambiguity_notes": [],
            "mathlib_hints": {
                "imports": ["Mathlib"],
                "namespaces": ["Finset", "Nat"],
                "structures": ["Finset"],
                "theorem_names": [],
                "api_names": ["Finset.range", "Finset.sum"],
                "expression_hints": [
                    "(Finset.range n).sum (fun k => 2 * k + 1)",
                    "n ^ 2",
                ],
            },
            "target_lean_shape_hints": [
                "Bind n : Nat",
                "Use (Finset.range n).sum (fun k => 2 * k + 1)",
                "Use theorem statement with by sorry body",
            ],
            "validation_expectations": {
                "expected_conclusion_kinds": ["finite_sum_identity"],
                "forbidden_strengthenings": ["adding n > 0"],
            },
            "version": "semantic_ir_v1",
            "metadata": {"origin": "mock_provider"},
        },
    }
    return {
        "canonicalizer": {
            "language": "zh",
            "canonical_english": (
                "For every natural number n, the sum of the first n odd numbers is n squared."
            ),
            "ambiguities": [],
            "confidence": 0.93,
        },
        "normalizer": normalized,
        "normalizer_probability": normalized,
        "formalizer": {"candidates": [candidate]},
        "backtranslator": {
            "natural_language": (
                "For every natural number n, the sum of 2*k+1 over k from 0 to n-1 equals n squared."
            ),
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "The first n odd numbers sum to n squared.",
            "ambiguities": [],
            "confidence": 0.88,
        },
        "critic": {
            "label": "PASS",
            "score": 0.9,
            "issues": [],
            "reasoning": "Variables, indexing, and conclusion match the normalized intent.",
            "confidence": 0.87,
        },
        "repair": {
            "candidates": [candidate],
            "repair_notes": ["Preserved the original assumptions and theorem shape."],
            "unresolved_issues": [],
            "confidence": 0.82,
        },
    }
