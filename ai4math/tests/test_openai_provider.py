from __future__ import annotations

import unittest

from app.llm.client import LLMClient, MalformedLLMResponseError
from app.llm.openai_provider import OpenAIProvider
from app.llm.schemas import CanonicalizerRequest


class FakeChatCompletionsClient:
    def __init__(self, output_text: str) -> None:
        self.output_text = output_text
        self.calls: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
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
    def __init__(self, output_text: str) -> None:
        self.completions = FakeChatCompletionsClient(output_text)


class FakeOpenAIClient:
    def __init__(self, output_text: str) -> None:
        self.chat = FakeChatClient(output_text)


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


if __name__ == "__main__":
    unittest.main()
