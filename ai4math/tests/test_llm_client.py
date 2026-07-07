from __future__ import annotations

import socket
import unittest
from unittest.mock import patch

from app.core.formalization_context import (
    build_formalization_context,
    compact_normalized_intent_for_formalizer,
)
from app.llm.client import LLMClient, LLMProviderCallError, MalformedLLMResponseError
from app.llm.errors import (
    CONTENT_PARSE_ERROR,
    PROVIDER_BAD_RESPONSE,
    PROVIDER_RETRYABLE_STATUS_ERROR,
    PROVIDER_TIMEOUT,
    PROVIDER_UNKNOWN_ERROR,
)
from app.llm.mock_provider import MockLLMProvider
from app.llm.prompts import load_prompt
from app.llm.schemas import (
    CanonicalizerRequest,
    FormalizerRequest,
    NormalizerRequest,
    NormalizerResponse,
    ProbabilityNormalizerRequest,
)
from app.validation.semantic_ir import load_hard_theorem_benchmark_jsonl


HARD_DATASET = "benchmarks/datasets/hard_theorem_formalization.jsonl"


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
        self.assertIsNotNone(result.data.semantic_ir)
        semantic_ir = result.data.semantic_ir or {}
        self.assertEqual(
            semantic_ir.get("theorem_id"),
            "number_theory_sum_first_n_odd_numbers",
        )
        self.assertIn("number_theory", semantic_ir.get("domain_tags", []))
        self.assertFalse(result.data.semantic_ir_warnings)

    def test_mock_probability_normalizer_enrichment_uses_probability_prompt(self) -> None:
        provider = MockLLMProvider()
        client = LLMClient(provider)
        base = client.normalize(
            NormalizerRequest(
                canonical_english=(
                    "A simple symmetric random walk on Z^d is recurrent iff d is 1 or 2."
                ),
                domain_hint="probability",
            )
        ).data

        enriched = client.normalize_probability(
            ProbabilityNormalizerRequest(
                canonical_english=(
                    "A simple symmetric random walk on Z^d is recurrent iff d is 1 or 2."
                ),
                domain_hint="probability",
                base_normalized_intent=base,
            )
        )

        self.assertEqual(enriched.record.prompt_name, "normalizer_probability")
        self.assertEqual(provider.calls[-1].prompt_name, "normalizer_probability")

    def test_normalizer_response_parses_old_response_without_semantic_ir(self) -> None:
        response = NormalizerResponse.from_dict(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "n = n",
                "formal_choices": ["Use Nat for n"],
                "ambiguities": [],
                "confidence": 0.9,
            }
        )

        serialized = response.to_dict()

        self.assertIsNone(response.semantic_ir)
        self.assertEqual(response.semantic_ir_warnings, [])
        self.assertNotIn("semantic_ir", serialized)
        self.assertNotIn("semantic_ir_warnings", serialized)

    def test_normalizer_response_roundtrips_valid_semantic_ir(self) -> None:
        row = load_hard_theorem_benchmark_jsonl(HARD_DATASET)[0]
        response = NormalizerResponse.from_dict(
            {
                "domain": row.domain,
                "variables": [
                    {"name": item.name, "type": item.type, "role": item.role}
                    for item in row.expected_ir.variables
                ],
                "assumptions": [
                    assumption.statement for assumption in row.expected_ir.assumptions
                ],
                "claim": row.expected_ir.conclusion.statement,
                "formal_choices": list(row.lean_shape_hints),
                "ambiguities": list(row.ambiguity_notes),
                "confidence": 0.77,
                "semantic_ir": row.expected_ir.to_dict(),
            }
        )

        serialized = response.to_dict()

        self.assertEqual(
            serialized["semantic_ir"]["theorem_id"],
            row.expected_ir.theorem_id,
        )
        self.assertEqual(serialized["semantic_ir"]["version"], "semantic_ir_v1")
        self.assertNotIn("semantic_ir_warnings", serialized)

    def test_normalizer_response_keeps_invalid_semantic_ir_as_warning(self) -> None:
        response = NormalizerResponse.from_dict(
            {
                "domain": "number_theory",
                "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
                "assumptions": [],
                "claim": "n = n",
                "formal_choices": [],
                "ambiguities": [],
                "confidence": 0.7,
                "semantic_ir": {
                    "theorem_id": "bad",
                    "source_text": "failed at https://api.example.test/v1 sk-secret",
                },
                "semantic_ir_warnings": [
                    "OPENAI_API_KEY at https://api.example.test api_key=sk-secret"
                ],
            }
        )

        serialized = str(response.to_dict())

        self.assertIsNone(response.semantic_ir)
        self.assertTrue(response.semantic_ir_warnings)
        self.assertIn("semantic_ir validation warning", serialized)
        self.assertNotIn("https://api.example.test", serialized)
        self.assertNotIn("OPENAI_API_KEY", serialized)
        self.assertNotIn("api_key=sk-secret", serialized)
        self.assertNotIn("sk-secret", serialized)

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
        normalized_dict = normalized.to_dict()
        formalization_context = build_formalization_context(
            original_problem="前 n 个奇数之和等于 n 的平方。",
            canonical_english=(
                "For every natural number n, the sum of the first n odd numbers is n squared."
            ),
            normalized_intent=normalized_dict,
            retrieved_candidates=[],
            domain_hint="number_theory",
        )

        result = client.formalize(
            FormalizerRequest(
                original_problem="前 n 个奇数之和等于 n 的平方。",
                canonical_english=(
                    "For every natural number n, the sum of the first n odd numbers is n squared."
                ),
                normalized_intent=compact_normalized_intent_for_formalizer(
                    normalized_dict
                ),
                retrieved_candidates=[],
                formalization_context=formalization_context,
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
        formalizer_call = next(
            call for call in provider.calls if call.prompt_name == "formalizer"
        )
        self.assertIsNone(formalizer_call.response_format)
        self.assertFalse(
            result.record.response_metadata["request_response_format_enabled"]
        )
        self.assertIn('"semantic_ir"', formalizer_call.prompt)
        self.assertIn('"formalization_context"', formalizer_call.prompt)

    def test_formalizer_request_diagnostics_are_sanitized(self) -> None:
        provider = MockLLMProvider()
        client = LLMClient(provider)
        request = FormalizerRequest(
            original_problem="Do not leak sk-test-secret in diagnostics.",
            canonical_english="For every natural number n, n = n.",
            normalized_intent={
                "domain": "number_theory",
                "claim": "n = n",
                "semantic_ir": {"domain_tags": ["number_theory"], "conclusion": "n = n"},
            },
            retrieved_candidates=[],
            formalization_context={"domain_tags": ["number_theory"]},
        )

        diagnostics = client.request_diagnostics(
            "formalizer",
            request,
            provider_options={
                "reasoning_effort": "low",
                "api_key": "sk-test-secret",
            },
        )

        self.assertEqual(diagnostics["prompt_name"], "formalizer")
        self.assertEqual(diagnostics["request_prompt_name"], "formalizer")
        self.assertFalse(diagnostics["response_format_enabled"])
        self.assertFalse(diagnostics["request_response_format_enabled"])
        self.assertEqual(diagnostics["request_reasoning_effort"], "low")
        self.assertEqual(
            diagnostics["request_provider_options"],
            {"reasoning_effort": "low"},
        )
        self.assertIn("prompt_hash", diagnostics)
        self.assertIn("rendered_prompt_chars", diagnostics)
        self.assertIn("input_chars", diagnostics)
        self.assertNotIn("original_problem", diagnostics)
        self.assertNotIn("sk-test-secret", str(diagnostics))

    def test_formalizer_provider_timeout_does_not_use_global_provider_retry(self) -> None:
        class TimeoutProvider:
            provider_name = "openai"
            model_name = "test-model"

            def __init__(self) -> None:
                self.calls = 0

            def complete(
                self,
                *,
                prompt_name: str,
                prompt: str,
                temperature: float,
                max_tokens: int,
                response_format: dict[str, object] | None = None,
                provider_options: dict[str, object] | None = None,
            ) -> str:
                self.calls += 1
                raise TimeoutError("formalizer timed out")

        provider = TimeoutProvider()
        client = LLMClient(
            provider,
            provider_retries=2,
            bad_response_retries=1,
            retry_backoff_seconds=0.0,
        )

        with self.assertRaises(LLMProviderCallError) as context:
            client.formalize(
                FormalizerRequest(
                    original_problem="n = n",
                    canonical_english="For every natural number n, n = n.",
                    normalized_intent={"domain": "number_theory", "claim": "n = n"},
                    retrieved_candidates=[],
                    formalization_context={"domain_tags": ["number_theory"]},
                ),
                provider_options={"reasoning_effort": "low"},
            )

        info = context.exception.error_info
        self.assertEqual(provider.calls, 1)
        self.assertEqual(info.error_type, PROVIDER_TIMEOUT)
        self.assertEqual(info.details["llm_provider_retries_configured"], 0)
        self.assertEqual(info.details["llm_provider_retry_count"], 0)
        self.assertEqual(info.details["llm_attempt_count"], 1)
        self.assertEqual(info.details["request_prompt_name"], "formalizer")
        self.assertFalse(info.details["request_response_format_enabled"])
        self.assertEqual(info.details["request_reasoning_effort"], "low")

    def test_formalizer_prompt_is_compact_core_contract(self) -> None:
        prompt = load_prompt("formalizer")
        normalized_text = " ".join(prompt.text.split())

        self.assertEqual(prompt.version, "v16")
        self.assertLess(len(prompt.text), 3500)
        self.assertIn("(Finset.range n).sum (fun k => ...)", prompt.text)
        self.assertIn("Avoid `∑ k in Finset.range n, ...`", prompt.text)
        self.assertIn("Prefer `Nat`", prompt.text)
        self.assertIn("Unicode alias `ℕ`", prompt.text)
        self.assertIn("Imports are suggestions for checking", prompt.text)
        self.assertIn("candidate_api_hints", prompt.text)
        self.assertIn("validation_friendly_shapes", prompt.text)
        self.assertIn("preferred_statement_shapes", prompt.text)
        self.assertIn("validation risk", prompt.text)
        self.assertIn("existential witness", prompt.text)
        self.assertIn(
            "not permission to invent field projections",
            normalized_text,
        )
        self.assertIn("Do not generate a proof", prompt.text)
        self.assertIn("normalized_intent.semantic_ir", prompt.text)
        self.assertIn("Preserve the canonical theorem statement", normalized_text)
        self.assertIn("formalization_context", prompt.text)
        self.assertIn("retrieved_candidates", prompt.text)
        self.assertIn("max_candidates", prompt.text)
        self.assertIn("Return at most `max_candidates`", prompt.text)
        self.assertIn("return one best candidate", prompt.text)
        self.assertIn("The theorem body must be proof-placeholder style", prompt.text)
        self.assertIn("fresh `Is*`/`Has*` predicate parameters", prompt.text)
        self.assertIn("low-confidence", prompt.text)
        self.assertNotIn("SimpleSymmetricRandomWalk", prompt.text)
        self.assertNotIn("returnsInfinitelyOften", prompt.text)
        self.assertNotIn("HasGraphProperty : ... -> Prop", prompt.text)
        self.assertNotIn("Mathlib.Topology.Compactness.Compact", prompt.text)
        self.assertIn('"lean_code"', prompt.text)
        self.assertNotIn("theorem sum_first_n_odd_numbers (n : Nat)", prompt.text)

    def test_formalization_context_supplies_domain_specific_hints(self) -> None:
        normalized = {
            "domain": "topology",
            "variables": [{"name": "f", "type": "X -> Y", "role": "map"}],
            "assumptions": ["Continuous f", "IsCompact s"],
            "claim": "IsCompact (f '' s)",
            "formal_choices": ["Use Set.image for image."],
            "ambiguities": [],
            "semantic_ir": {
                "domain_tags": ["topology"],
                "mathlib_hints": {
                    "imports": ["Mathlib.Topology.Compactness.Compact"],
                    "api_names": ["Continuous", "IsCompact", "Set.image"],
                },
                "target_lean_shape_hints": ["Bind topological spaces X and Y."],
            },
        }
        compact = compact_normalized_intent_for_formalizer(normalized)
        context = build_formalization_context(
            original_problem="The continuous image of a compact set is compact.",
            canonical_english="The continuous image of a compact set is compact.",
            normalized_intent=normalized,
            retrieved_candidates=[],
            domain_hint="topology",
        )

        self.assertIn("semantic_ir", compact)
        self.assertIn("topology", context["domain_tags"])
        self.assertIn("Mathlib.Topology.Compactness.Compact", context["verified_import_hints"])
        self.assertIn("Continuous", context["verified_api_hints"])
        self.assertIn("IsCompact", context["verified_api_hints"])
        self.assertTrue(
            any("preserve topology" in item for item in context["forbidden_patterns"])
        )

    def test_domain_catalog_api_hints_are_not_marked_verified(self) -> None:
        normalized = {
            "domain": "graph_theory",
            "variables": [],
            "assumptions": [],
            "claim": "If every graph vertex has degree at least two, then it contains a cycle.",
            "formal_choices": [],
            "ambiguities": [],
            "semantic_ir": {
                "domain_tags": ["graph_theory"],
                "conclusion": {
                    "statement": (
                        "If every graph vertex has degree at least two, then it "
                        "contains a cycle."
                    )
                },
            },
        }

        context = build_formalization_context(
            original_problem=normalized["claim"],
            canonical_english=normalized["claim"],
            normalized_intent=normalized,
            retrieved_candidates=[],
            domain_hint="graph_theory",
        )

        self.assertIn("SimpleGraph", context["candidate_api_hints"])
        self.assertIn("SimpleGraph.IsClique", context["candidate_api_hints"])
        self.assertNotIn("SimpleGraph", context.get("verified_api_hints", []))
        self.assertNotIn("SimpleGraph.IsClique", context.get("verified_api_hints", []))
        self.assertTrue(
            any(
                "G.Walk v v" in item and "p.IsCycle" in item
                for item in context.get("validation_friendly_shapes", [])
            )
        )
        self.assertTrue(
            any(
                "two distinct adjacent neighbors" in item
                for item in context.get("validation_friendly_shapes", [])
            )
        )
        self.assertTrue(
            any(
                "SimpleGraph walk/cycle" in item
                for item in context.get("preferred_statement_shapes", [])
            )
        )
        self.assertTrue(
            any("Candidate API hints are not verified" in item for item in context["context_warnings"])
        )
        self.assertTrue(
            any("source-absent typeclass" in item for item in context["context_warnings"])
        )

    def test_semantic_prompts_do_not_require_exact_import_mathlib(self) -> None:
        critic_prompt = load_prompt("critic")
        backtranslator_prompt = load_prompt("backtranslator")

        self.assertEqual(critic_prompt.version, "v4")
        self.assertEqual(backtranslator_prompt.version, "v3")
        self.assertNotIn("It must use import Mathlib", critic_prompt.text)
        self.assertNotIn("It should use import Mathlib", backtranslator_prompt.text)
        self.assertIn(
            "import strategy is not a semantic difference",
            " ".join(critic_prompt.text.split()),
        )
        self.assertIn(
            "imports vs import Mathlib are metadata",
            " ".join(backtranslator_prompt.text.split()),
        )

    def test_compacted_prompts_keep_required_schema_and_safety_constraints(self) -> None:
        canonicalizer = load_prompt("canonicalizer")
        normalizer = load_prompt("normalizer")
        probability_normalizer = load_prompt("normalizer_probability")
        repair = load_prompt("repair")

        self.assertEqual(canonicalizer.version, "v3")
        self.assertEqual(normalizer.version, "v7")
        self.assertEqual(probability_normalizer.version, "v1")
        self.assertEqual(repair.version, "v4")
        for prompt in (canonicalizer, normalizer):
            self.assertIn("Return JSON only", prompt.text)
            self.assertIn('"confidence"', prompt.text)
            self.assertIn("do not", prompt.text.lower())
        self.assertLess(len(normalizer.text), 3500)
        self.assertIn('"semantic_ir"', normalizer.text)
        self.assertIn('"domain_tags"', normalizer.text)
        self.assertIn('"quantifiers"', normalizer.text)
        self.assertIn('"theorem_family"', normalizer.text)
        self.assertIn('"mathlib_hints"', normalizer.text)
        self.assertNotIn("probability_ir", normalizer.text)
        self.assertIn("preserve quantifier order", normalizer.text.lower())
        self.assertIn("linear algebra", normalizer.text)
        self.assertIn('"probability_ir"', probability_normalizer.text)
        self.assertIn("random walks on Z^d", probability_normalizer.text)
        self.assertIn("safe semantic prelude", probability_normalizer.text)
        self.assertIn("normalizer_probability", probability_normalizer.path.name)
        self.assertIn("The theorem body must be by sorry", repair.text)
        self.assertIn("Do not add assumptions", repair.text)
        self.assertIn("semantic_validation_rewrite", repair.text)
        self.assertIn('"candidates"', repair.text)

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
        self.assertIn(
            "raw_response_prefix",
            context.exception.error_info.details["llm_retry_events"][0],
        )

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
        self.assertEqual(result.record.retry_events[0]["retry_mode"], "no_json_mode")
        self.assertEqual(provider.calls[0].response_format, {"type": "json_object"})
        self.assertIsNone(provider.calls[1].response_format)
        self.assertIn("previous response", provider.calls[1].prompt)
        self.assertIn("Return only a JSON object, no markdown.", provider.calls[1].prompt)

    def test_fenced_json_content_is_extracted(self) -> None:
        provider = MockLLMProvider(
            responses={
                "canonicalizer": (
                    "```json\n"
                    '{"language":"en","canonical_english":"For every natural number n, n = n.",'
                    '"ambiguities":[],"confidence":0.99}'
                    "\n```"
                )
            }
        )
        client = LLMClient(provider, bad_response_retries=0)

        result = client.canonicalize(CanonicalizerRequest(problem="n = n."))

        self.assertEqual(result.data.language, "en")
        self.assertEqual(result.record.parse_mode, "fenced_json")
        self.assertEqual(result.record.response_metadata["parse_mode"], "fenced_json")

    def test_noisy_response_extracts_first_json_object(self) -> None:
        provider = MockLLMProvider(
            responses={
                "canonicalizer": (
                    "\ufeffgateway-prefix "
                    '{"language":"en","canonical_english":"For every natural number n, n = n.",'
                    '"ambiguities":[],"confidence":0.99}'
                    " trailing text"
                )
            }
        )
        client = LLMClient(provider, bad_response_retries=0)

        result = client.canonicalize(CanonicalizerRequest(problem="n = n."))

        self.assertEqual(result.data.canonical_english, "For every natural number n, n = n.")
        self.assertEqual(result.record.parse_mode, "extracted_json")

    def test_openai_envelope_content_json_is_unwrapped(self) -> None:
        content = (
            '{"language":"en","canonical_english":"For every natural number n, n = n.",'
            '"ambiguities":[],"confidence":0.99}'
        )
        provider = MockLLMProvider(
            responses={
                "canonicalizer": {
                    "object": "chat.completion",
                    "choices": [{"message": {"content": content}}],
                }
            }
        )
        client = LLMClient(provider, bad_response_retries=0)

        result = client.canonicalize(CanonicalizerRequest(problem="n = n."))

        self.assertEqual(result.data.language, "en")
        self.assertEqual(result.record.parse_mode, "content_json")

    def test_openai_envelope_content_non_json_is_content_parse_error(self) -> None:
        provider = MockLLMProvider(
            responses={
                "canonicalizer": {
                    "object": "chat.completion",
                    "choices": [{"message": {"content": "not json api_key=sk-testsecret"}}],
                }
            }
        )
        client = LLMClient(provider, bad_response_retries=0)

        with self.assertRaises(MalformedLLMResponseError) as context:
            client.canonicalize(CanonicalizerRequest(problem="n = n."))

        info = context.exception.error_info
        self.assertEqual(info.error_type, CONTENT_PARSE_ERROR)
        self.assertEqual(info.details["content_prefix"], "not json api_key=[redacted]")
        self.assertNotIn("sk-testsecret", str(info.to_dict()))

    def test_json_mode_bad_response_retries_no_json_mode_and_succeeds(self) -> None:
        class JsonModeSensitiveProvider:
            provider_name = "openai"
            model_name = "test-model"

            def __init__(self) -> None:
                self.calls: list[dict[str, object]] = []

            def complete(
                self,
                *,
                prompt_name: str,
                prompt: str,
                temperature: float,
                max_tokens: int,
                response_format: dict[str, object] | None = None,
            ) -> str:
                self.calls.append(
                    {
                        "prompt_name": prompt_name,
                        "prompt": prompt,
                        "response_format": response_format,
                    }
                )
                if response_format is not None:
                    return "<html>not json</html>"
                return (
                    '{"language":"en","canonical_english":"For every natural number n, n = n.",'
                    '"ambiguities":[],"confidence":0.99}'
                )

        provider = JsonModeSensitiveProvider()
        client = LLMClient(
            provider,
            bad_response_retries=1,
            provider_retries=0,
            retry_backoff_seconds=0.0,
        )

        result = client.canonicalize(CanonicalizerRequest(problem="n = n."))

        self.assertEqual(result.data.language, "en")
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(provider.calls[0]["response_format"], {"type": "json_object"})
        self.assertIsNone(provider.calls[1]["response_format"])
        self.assertEqual(result.record.retry_events[0]["retry_mode"], "no_json_mode")
        self.assertIn("raw_response_prefix", result.record.retry_events[0])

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

    def test_retryable_provider_error_retries_once_and_stops(self) -> None:
        class BadGatewayError(Exception):
            status_code = 502
            code = "bad_gateway"
            body = {"error": {"message": "Bad gateway: origin error", "code": code}}

        class FailingProvider:
            provider_name = "openai"
            model_name = "test-model"

            def __init__(self) -> None:
                self.calls = 0

            def complete(
                self,
                *,
                prompt_name: str,
                prompt: str,
                temperature: float,
                max_tokens: int,
            ) -> str:
                self.calls += 1
                raise BadGatewayError("Bad gateway: origin error")

        provider = FailingProvider()
        client = LLMClient(
            provider,
            bad_response_retries=0,
            provider_retries=1,
            retry_backoff_seconds=0.0,
        )

        with self.assertRaises(LLMProviderCallError) as context:
            client.canonicalize(CanonicalizerRequest(problem="n = n."))

        self.assertEqual(provider.calls, 2)
        info = context.exception.error_info
        self.assertEqual(info.error_type, PROVIDER_RETRYABLE_STATUS_ERROR)
        self.assertTrue(info.retryable)
        self.assertEqual(info.status_code, 502)
        self.assertEqual(info.details["llm_provider_retry_count"], 1)
        self.assertEqual(info.details["llm_provider_retries_configured"], 1)
        self.assertEqual(info.details["llm_bad_response_retry_count"], 0)
        self.assertEqual(info.details["llm_attempt_count"], 2)

    def test_normalizer_timeout_does_not_inherit_global_provider_retry(self) -> None:
        class TimeoutProvider:
            provider_name = "openai"
            model_name = "test-model"

            def __init__(self) -> None:
                self.calls = 0

            def complete(
                self,
                *,
                prompt_name: str,
                prompt: str,
                temperature: float,
                max_tokens: int,
                response_format=None,
            ) -> str:
                self.calls += 1
                raise TimeoutError("provider timed out")

        provider = TimeoutProvider()
        client = LLMClient(
            provider,
            bad_response_retries=0,
            provider_retries=2,
            retry_backoff_seconds=0.0,
        )

        with self.assertRaises(LLMProviderCallError) as context:
            client.normalize(
                NormalizerRequest(
                    canonical_english="For every natural number n, n = n.",
                    domain_hint="number_theory",
                )
            )

        self.assertEqual(provider.calls, 1)
        info = context.exception.error_info
        self.assertEqual(info.error_type, PROVIDER_TIMEOUT)
        self.assertEqual(info.details["llm_provider_retries_configured"], 0)
        self.assertEqual(info.details["llm_provider_retry_count"], 0)
        self.assertEqual(info.details["llm_attempt_count"], 1)
        self.assertEqual(info.details["request_prompt_name"], "normalizer")
        self.assertGreater(info.details["request_input_chars"], 0)
        self.assertGreater(info.details["request_rendered_prompt_chars"], 0)

    def test_normalizer_records_input_and_prompt_sizes(self) -> None:
        provider = MockLLMProvider()
        client = LLMClient(provider)

        result = client.normalize(
            NormalizerRequest(
                canonical_english="For every natural number n, n = n.",
                domain_hint="number_theory",
            )
        )

        metadata = result.record.response_metadata
        self.assertEqual(metadata["request_prompt_name"], "normalizer")
        self.assertGreater(metadata["request_input_chars"], 0)
        self.assertGreater(metadata["request_rendered_prompt_chars"], 0)

    def test_prompt_hash_and_version_are_recorded(self) -> None:
        provider = MockLLMProvider()
        client = LLMClient(provider)

        result = client.canonicalize(CanonicalizerRequest(problem="A theorem."))

        self.assertEqual(result.record.prompt_version, "v3")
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
