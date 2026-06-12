from __future__ import annotations

import socket
import unittest
from unittest.mock import patch

from app.llm.client import LLMClient, LLMProviderCallError, MalformedLLMResponseError
from app.llm.errors import PROVIDER_BAD_RESPONSE, PROVIDER_UNKNOWN_ERROR
from app.llm.mock_provider import MockLLMProvider
from app.llm.prompts import load_prompt
from app.llm.schemas import (
    CanonicalizerRequest,
    FormalizerRequest,
    NormalizerRequest,
)


class LLMClientTests(unittest.TestCase):
    def test_mock_canonicalizer_returns_parseable_json(self) -> None:
        provider = MockLLMProvider()
        client = LLMClient(provider)

        result = client.canonicalize(
            CanonicalizerRequest(
                problem="前 n 个奇数之和等于 n 的平方。",
                language_hint="zh",
            )
        )

        self.assertEqual(result.data.language, "zh")
        self.assertIn("natural number n", result.data.canonical_english)
        self.assertEqual(result.record.provider, "mock")
        self.assertEqual(result.record.prompt_name, "canonicalizer")
        self.assertEqual(provider.calls[0].prompt_name, "canonicalizer")

    def test_mock_normalizer_returns_structured_intent(self) -> None:
        provider = MockLLMProvider()
        client = LLMClient(provider)

        result = client.normalize(
            NormalizerRequest(
                canonical_english=(
                    "For every natural number n, the sum of the first n odd numbers is n squared."
                ),
                domain_hint="number_theory",
            )
        )

        self.assertEqual(result.data.variables[0].name, "n")
        self.assertEqual(result.data.assumptions, [])
        self.assertIn("n^2", result.data.claim)
        self.assertIn("Use Finset.range n", result.data.formal_choices)

    def test_mock_formalizer_returns_theorem_candidate(self) -> None:
        provider = MockLLMProvider()
        client = LLMClient(provider)
        normalized = client.normalize(
            NormalizerRequest(
                canonical_english=(
                    "For every natural number n, the sum of the first n odd numbers is n squared."
                )
            )
        ).data

        result = client.formalize(
            FormalizerRequest(
                original_problem="前 n 个奇数之和等于 n 的平方。",
                canonical_english=(
                    "For every natural number n, the sum of the first n odd numbers is n squared."
                ),
                normalized_intent=normalized,
                retrieved_candidates=[],
            )
        )

        self.assertGreaterEqual(len(result.data.candidates), 1)
        candidate = result.data.candidates[0]
        self.assertEqual(candidate.imports, ["Mathlib"])
        self.assertIn("import Mathlib", candidate.lean_code)
        self.assertIn("set_option autoImplicit false", candidate.lean_code)
        self.assertIn("theorem ", candidate.lean_code)
        self.assertIn("sorry", candidate.lean_code)
        self.assertIn("(n : Nat)", candidate.lean_code)
        self.assertIn("(Finset.range n).sum (fun k => 2 * k + 1)", candidate.lean_code)
        self.assertNotIn("∑", candidate.lean_code)
        self.assertNotIn("ℕ", candidate.lean_code)
        self.assertTrue(
            any(
                "(Finset.range n).sum (fun k => ...)" in note
                for note in candidate.formalization_notes
            )
        )

    def test_formalizer_prompt_guides_parser_stable_finset_sum_syntax(self) -> None:
        prompt = load_prompt("formalizer")

        self.assertEqual(prompt.version, "v5")
        self.assertIn("(Finset.range n).sum (fun k => ...)", prompt.text)
        self.assertIn("Avoid `∑ k in Finset.range n, ...`", prompt.text)
        self.assertIn("prefer `Nat`", prompt.text)
        self.assertIn("Unicode alias `ℕ`", prompt.text)
        self.assertIn("Prefer a safe narrower import", prompt.text)
        self.assertIn("Use import Mathlib when a safe narrower import is not known", prompt.text)
        self.assertIn("Mathlib.Algebra.BigOperators.Ring.Finset", prompt.text)
        self.assertIn("Mathlib.Data.Finset.Range", prompt.text)
        self.assertIn("Mathlib.Data.Nat.Basic", prompt.text)
        self.assertIn("Imports are suggestions for the checker", prompt.text)
        self.assertIn("Import strategy is not part of the theorem semantics", prompt.text)
        self.assertIn("Do not generate a proof", prompt.text)
        self.assertIn("The theorem body must be by sorry", prompt.text)
        self.assertIn("theorem sum_first_n_odd_numbers (n : Nat)", prompt.text)
        self.assertIn(
            "(Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by",
            prompt.text,
        )

    def test_semantic_prompts_do_not_require_exact_import_mathlib(self) -> None:
        critic_prompt = load_prompt("critic")
        backtranslator_prompt = load_prompt("backtranslator")

        self.assertEqual(critic_prompt.version, "v2")
        self.assertEqual(backtranslator_prompt.version, "v2")
        self.assertNotIn("It must use import Mathlib", critic_prompt.text)
        self.assertNotIn("It should use import Mathlib", backtranslator_prompt.text)
        self.assertIn("import strategy is not a semantic difference", critic_prompt.text)
        self.assertIn("imports are metadata", backtranslator_prompt.text)

    def test_formalizer_candidate_imports_are_backward_compatible(self) -> None:
        lean_code = (
            "import Init\n\n"
            "set_option autoImplicit false\n\n"
            "theorem init_true_candidate : True := by\n"
            "  sorry"
        )
        provider = MockLLMProvider(
            responses={
                "formalizer": {
                    "candidates": [
                        {
                            "theorem_name": "init_true_candidate",
                            "lean_code": lean_code,
                            "formalization_notes": [],
                            "possible_issues": [],
                            "confidence": 0.8,
                        }
                    ]
                }
            }
        )
        client = LLMClient(provider)

        result = client.formalize(
            FormalizerRequest(
                original_problem="True.",
                canonical_english="True.",
                normalized_intent={},
                retrieved_candidates=[],
            )
        )

        candidate = result.data.candidates[0]
        self.assertEqual(candidate.imports, [])
        self.assertEqual(candidate.lean_code, lean_code)

    def test_malformed_json_fails_with_clear_error(self) -> None:
        provider = MockLLMProvider(responses={"canonicalizer": "not json at all"})
        client = LLMClient(provider)

        with self.assertRaises(MalformedLLMResponseError) as context:
            client.canonicalize(CanonicalizerRequest(problem="A theorem."))

        message = str(context.exception)
        self.assertIn("Malformed JSON", message)
        self.assertIn("canonicalizer", message)
        self.assertIn("mock", message)

    def test_provider_call_error_is_wrapped_with_context(self) -> None:
        class FailingProvider:
            provider_name = "failing"
            model_name = "test-model"

            def complete(
                self,
                *,
                prompt_name: str,
                prompt: str,
                temperature: float,
                max_tokens: int,
            ) -> str:
                raise RuntimeError("upstream request failed")

        client = LLMClient(FailingProvider())

        with self.assertRaises(LLMProviderCallError) as context:
            client.canonicalize(CanonicalizerRequest(problem="A theorem."))

        message = str(context.exception)
        self.assertIn("Provider request failed", message)
        self.assertIn("failing", message)
        self.assertIn("test-model", message)
        self.assertIn("canonicalizer", message)
        self.assertEqual(context.exception.error_info.error_type, PROVIDER_UNKNOWN_ERROR)

    def test_malformed_json_is_classified_as_bad_provider_response(self) -> None:
        provider = MockLLMProvider(responses={"canonicalizer": "not json at all"})
        client = LLMClient(provider)

        with self.assertRaises(MalformedLLMResponseError) as context:
            client.canonicalize(CanonicalizerRequest(problem="A theorem."))

        self.assertEqual(context.exception.error_info.error_type, PROVIDER_BAD_RESPONSE)
        self.assertFalse(context.exception.error_info.retryable)
        self.assertEqual(
            context.exception.error_info.details["llm_bad_response_retry_count"],
            1,
        )
        self.assertEqual(context.exception.error_info.details["llm_attempt_count"], 2)

    def test_bad_response_retries_once_and_then_succeeds(self) -> None:
        responses = iter(
            [
                "not json",
                {
                    "language": "en",
                    "canonical_english": "For every natural number n, n = n.",
                    "ambiguities": [],
                    "confidence": 0.99,
                },
            ]
        )
        provider = MockLLMProvider(
            responses={
                "canonicalizer": lambda _name, _prompt: next(responses),
            }
        )
        client = LLMClient(provider, bad_response_retries=1)

        result = client.canonicalize(CanonicalizerRequest(problem="n = n."))

        self.assertEqual(result.data.language, "en")
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(result.record.attempt_count, 2)
        self.assertEqual(result.record.retry_count, 1)
        self.assertEqual(
            result.record.retry_events[0]["error_type"],
            PROVIDER_BAD_RESPONSE,
        )
        self.assertIn("previous response", provider.calls[1].prompt)

    def test_bad_response_retry_exhaustion_keeps_clear_error_type(self) -> None:
        provider = MockLLMProvider(responses={"canonicalizer": "not json"})
        client = LLMClient(provider, bad_response_retries=1)

        with self.assertRaises(MalformedLLMResponseError) as context:
            client.canonicalize(CanonicalizerRequest(problem="n = n."))

        info = context.exception.error_info
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(info.error_type, PROVIDER_BAD_RESPONSE)
        self.assertEqual(info.details["llm_bad_response_retry_count"], 1)
        self.assertEqual(info.details["llm_bad_response_retries_configured"], 1)
        self.assertEqual(info.details["llm_attempt_count"], 2)

    def test_prompt_hash_and_version_are_recorded(self) -> None:
        provider = MockLLMProvider()
        client = LLMClient(provider)

        result = client.canonicalize(CanonicalizerRequest(problem="A theorem."))

        self.assertEqual(result.record.prompt_version, "v2")
        self.assertEqual(len(result.record.prompt_hash), 64)
        self.assertEqual(result.record.parsed_response["language"], "zh")
        self.assertTrue(result.record.raw_response.startswith("{"))

    def test_mock_provider_does_not_use_network_or_openai_api(self) -> None:
        provider = MockLLMProvider()
        client = LLMClient(provider)

        with patch.object(socket, "create_connection", side_effect=AssertionError("network used")):
            result = client.canonicalize(CanonicalizerRequest(problem="A theorem."))

        self.assertEqual(result.record.provider, "mock")
        self.assertEqual(len(provider.calls), 1)


if __name__ == "__main__":
    unittest.main()
