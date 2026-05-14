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
    ) -> str:
        self.calls.append(
            MockLLMProviderCall(
                prompt_name=prompt_name,
                prompt=prompt,
                temperature=temperature,
                max_tokens=max_tokens,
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
