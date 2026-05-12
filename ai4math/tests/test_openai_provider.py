from __future__ import annotations

import unittest
from unittest.mock import patch

from app.llm.client import LLMClient, MalformedLLMResponseError
from app.llm.openai_provider import OpenAIProvider, OpenAIProviderError
from app.llm.schemas import CanonicalizerRequest


class FakeChatCompletionsClient:
    def __init__(self, output_text: str, error: Exception | None = None) -> None:
        self.output_text = output_text
        self.error = error
        self.calls: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return {
            "choices": [
                {
                    "message": {
                        "content": self.output_text,
                    }
                }
            ]
        }


class FakeChatClient:
    def __init__(self, output_text: str, error: Exception | None = None) -> None:
        self.completions = FakeChatCompletionsClient(output_text, error)


class FakeOpenAIClient:
    def __init__(self, output_text: str, error: Exception | None = None) -> None:
        self.chat = FakeChatClient(output_text, error)


class OpenAIProviderTests(unittest.TestCase):
    def test_openai_provider_uses_fake_client_and_parses_json(self) -> None:
        fake_client = FakeOpenAIClient(
            '{"language":"en","canonical_english":"For every natural number n, n = n.",'
            '"ambiguities":[],"confidence":0.99}'
        )
        provider = OpenAIProvider(
            api_key="test-key",
            model_name="test-model",
            timeout_seconds=12.5,
            client=fake_client,
        )
        client = LLMClient(provider)

        result = client.canonicalize(CanonicalizerRequest(problem="n equals itself."))

        self.assertEqual(result.data.language, "en")
        self.assertEqual(result.record.provider, "openai")
        self.assertEqual(result.record.model, "test-model")
        self.assertEqual(result.record.prompt_name, "canonicalizer")
        self.assertEqual(result.record.parsed_response["confidence"], 0.99)
        self.assertEqual(
            result.record.provider_config,
            {
                "provider": "openai",
                "model": "test-model",
                "base_url_configured": False,
            },
        )

        [call] = fake_client.chat.completions.calls
        self.assertEqual(call["model"], "test-model")
        self.assertEqual(call["response_format"], {"type": "json_object"})
        self.assertIn("JSON", str(call["messages"]))
        self.assertIn("canonical English", str(call["messages"]))

    def test_malformed_json_from_openai_provider_fails(self) -> None:
        fake_client = FakeOpenAIClient("not json")
        provider = OpenAIProvider(
            api_key="test-key",
            model_name="test-model",
            client=fake_client,
        )
        client = LLMClient(provider)

        with self.assertRaises(MalformedLLMResponseError) as context:
            client.canonicalize(CanonicalizerRequest(problem="n equals itself."))

        message = str(context.exception)
        self.assertIn("Malformed JSON", message)
        self.assertIn("openai", message)
        self.assertIn("canonicalizer", message)

    def test_openai_provider_strips_key_before_redacting_errors(self) -> None:
        fake_client = FakeOpenAIClient(
            "",
            error=RuntimeError("invalid_api_key: test-key was rejected"),
        )
        provider = OpenAIProvider(
            api_key=" test-key ",
            model_name="test-model",
            client=fake_client,
        )

        with self.assertRaises(OpenAIProviderError) as context:
            provider.complete(
                prompt_name="canonicalizer",
                prompt="Return JSON.",
                temperature=0.0,
                max_tokens=10,
            )

        message = str(context.exception)
        self.assertIn("[redacted]", message)
        self.assertNotIn("test-key", message)

    def test_openai_provider_records_base_url_configured_without_endpoint_value(self) -> None:
        fake_client = FakeOpenAIClient(
            '{"language":"en","canonical_english":"For every natural number n, n = n.",'
            '"ambiguities":[],"confidence":0.99}'
        )
        provider = OpenAIProvider(
            api_key="test-key",
            model_name="test-model",
            base_url="https://gateway.example/v1",
            organization="org-test",
            project="proj-test",
            client=fake_client,
        )
        client = LLMClient(provider)

        result = client.canonicalize(CanonicalizerRequest(problem="n equals itself."))

        self.assertTrue(provider.base_url_configured)
        self.assertEqual(result.record.provider, "openai")
        self.assertEqual(result.record.model, "test-model")
        self.assertEqual(result.record.provider_config["base_url_configured"], True)
        self.assertNotIn("gateway.example", str(result.record.to_dict()))
        self.assertNotIn("test-key", str(result.record.to_dict()))

    def test_openai_provider_build_client_passes_optional_sdk_parameters(self) -> None:
        constructed: dict[str, object] = {}

        class FakeSDKOpenAI:
            def __init__(self, **kwargs: object) -> None:
                constructed.update(kwargs)

        with patch.dict("sys.modules", {"openai": type("OpenAIModule", (), {"OpenAI": FakeSDKOpenAI})}):
            OpenAIProvider(
                api_key="test-key",
                model_name="test-model",
                base_url="https://gateway.example/v1",
                organization="org-test",
                project="proj-test",
                timeout_seconds=12.5,
            )

        self.assertEqual(constructed["api_key"], "test-key")
        self.assertEqual(constructed["base_url"], "https://gateway.example/v1")
        self.assertEqual(constructed["organization"], "org-test")
        self.assertEqual(constructed["project"], "proj-test")
        self.assertEqual(constructed["timeout"], 12.5)

    def test_openai_provider_build_client_defaults_to_no_base_url(self) -> None:
        constructed: dict[str, object] = {}

        class FakeSDKOpenAI:
            def __init__(self, **kwargs: object) -> None:
                constructed.update(kwargs)

        with patch.dict("sys.modules", {"openai": type("OpenAIModule", (), {"OpenAI": FakeSDKOpenAI})}):
            provider = OpenAIProvider(api_key="test-key", model_name="test-model")

        self.assertFalse(provider.base_url_configured)
        self.assertIsNone(constructed["base_url"])
        self.assertIsNone(constructed["organization"])
        self.assertIsNone(constructed["project"])

    def test_openai_provider_error_redaction_hides_key_with_base_url_configured(self) -> None:
        fake_client = FakeOpenAIClient(
            "",
            error=RuntimeError(
                "invalid_api_key: test-key was rejected by https://gateway.example/v1"
            ),
        )
        provider = OpenAIProvider(
            api_key="test-key",
            model_name="test-model",
            base_url="https://gateway.example/v1",
            client=fake_client,
        )

        with self.assertRaises(OpenAIProviderError) as context:
            provider.complete(
                prompt_name="canonicalizer",
                prompt="Return JSON.",
                temperature=0.0,
                max_tokens=10,
            )

        message = str(context.exception)
        self.assertIn("base_url_configured=True", message)
        self.assertIn("[redacted]", message)
        self.assertIn("[redacted_base_url]", message)
        self.assertNotIn("test-key", message)
        self.assertNotIn("gateway.example", message)


if __name__ == "__main__":
    unittest.main()
