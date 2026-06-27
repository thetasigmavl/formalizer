from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import httpx

from app.llm.client import LLMClient, MalformedLLMResponseError
from app.llm.errors import (
    PROVIDER_AUTH_ERROR,
    PROVIDER_BAD_RESPONSE,
    PROVIDER_CONFIG_ERROR,
    PROVIDER_NETWORK_ERROR,
    PROVIDER_QUOTA_EXCEEDED,
    PROVIDER_RATE_LIMITED,
    PROVIDER_RETRYABLE_STATUS_ERROR,
    PROVIDER_TIMEOUT,
)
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


class FakeMalformedOpenAIClient:
    class _Completions:
        def create(self, **kwargs: object) -> object:
            return {"unexpected": True}

    class _Chat:
        def __init__(self) -> None:
            self.completions = FakeMalformedOpenAIClient._Completions()

    def __init__(self) -> None:
        self.chat = self._Chat()


class FakeProviderHttpError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.body = {"error": {"message": message, "code": code}}


class FakeProviderTimeoutError(TimeoutError):
    pass


class FakeProviderConnectionError(ConnectionError):
    pass


def _chat_completion_payload(content: str) -> dict[str, object]:
    return {
        "object": "chat.completion",
        "choices": [
            {
                "message": {
                    "content": content,
                }
            }
        ],
    }


def _chat_completion_response(
    content: str,
    *,
    content_type: str = "application/json",
) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": content_type},
        content=json.dumps(_chat_completion_payload(content)).encode("utf-8"),
    )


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
                organization="org-test",
                project="proj-test",
                timeout_seconds=12.5,
            )

        self.assertEqual(constructed["api_key"], "test-key")
        self.assertIsNone(constructed["base_url"])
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

    def test_openai_provider_classifies_daily_limit_quota_errors(self) -> None:
        provider = OpenAIProvider(
            api_key="test-key",
            model_name="test-model",
            client=FakeOpenAIClient(
                "",
                error=FakeProviderHttpError(
                    "DAILY_LIMIT_EXCEEDED: USAGE_LIMIT_EXCEEDED",
                    status_code=429,
                    code="DAILY_LIMIT_EXCEEDED",
                ),
            ),
        )

        with self.assertRaises(OpenAIProviderError) as context:
            provider.complete(
                prompt_name="canonicalizer",
                prompt="Return JSON.",
                temperature=0.0,
                max_tokens=10,
            )

        info = context.exception.error_info
        self.assertIsNotNone(info)
        self.assertEqual(info.error_type, PROVIDER_QUOTA_EXCEEDED)
        self.assertEqual(info.status_code, 429)
        self.assertEqual(info.provider_code, "DAILY_LIMIT_EXCEEDED")
        self.assertTrue(info.retryable)

    def test_openai_provider_classifies_generic_rate_limit_errors(self) -> None:
        provider = OpenAIProvider(
            api_key="test-key",
            model_name="test-model",
            client=FakeOpenAIClient(
                "",
                error=FakeProviderHttpError(
                    "Too many requests",
                    status_code=429,
                    code="rate_limit_exceeded",
                ),
            ),
        )

        with self.assertRaises(OpenAIProviderError) as context:
            provider.complete(
                prompt_name="canonicalizer",
                prompt="Return JSON.",
                temperature=0.0,
                max_tokens=10,
            )

        self.assertEqual(context.exception.error_info.error_type, PROVIDER_RATE_LIMITED)
        self.assertEqual(context.exception.error_info.status_code, 429)

    def test_openai_provider_classifies_auth_timeout_network_and_bad_response(self) -> None:
        auth_provider = OpenAIProvider(
            api_key="test-key",
            model_name="test-model",
            client=FakeOpenAIClient(
                "",
                error=FakeProviderHttpError(
                    "invalid_api_key",
                    status_code=401,
                    code="invalid_api_key",
                ),
            ),
        )
        timeout_provider = OpenAIProvider(
            api_key="test-key",
            model_name="test-model",
            client=FakeOpenAIClient("", error=FakeProviderTimeoutError("request timed out")),
        )
        network_provider = OpenAIProvider(
            api_key="test-key",
            model_name="test-model",
            client=FakeOpenAIClient(
                "",
                error=FakeProviderConnectionError("Temporary failure in name resolution"),
            ),
        )
        bad_response_provider = OpenAIProvider(
            api_key="test-key",
            model_name="test-model",
            client=FakeMalformedOpenAIClient(),
        )

        for provider, expected_type in (
            (auth_provider, PROVIDER_AUTH_ERROR),
            (timeout_provider, PROVIDER_TIMEOUT),
            (network_provider, PROVIDER_NETWORK_ERROR),
            (bad_response_provider, PROVIDER_BAD_RESPONSE),
        ):
            with self.subTest(expected_type=expected_type):
                with self.assertRaises(OpenAIProviderError) as context:
                    provider.complete(
                        prompt_name="canonicalizer",
                        prompt="Return JSON.",
                        temperature=0.0,
                        max_tokens=10,
                    )
                self.assertEqual(context.exception.error_info.error_type, expected_type)

    def test_openai_provider_direct_httpx_extracts_application_json_content(self) -> None:
        requests: list[httpx.Request] = []
        content = (
            '{"language":"en","canonical_english":"For every natural number n, n = n.",'
            '"ambiguities":[],"confidence":0.99}'
        )

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return _chat_completion_response(content)

        with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
            provider = OpenAIProvider(
                api_key="test-key",
                model_name="test-model",
                base_url="https://gateway.example/v1",
                timeout_seconds=12.5,
                http_client=http_client,
            )

            output = provider.complete(
                prompt_name="canonicalizer",
                prompt="Return canonical English.",
                temperature=0.25,
                max_tokens=123,
            )

        self.assertEqual(output, content)
        [request] = requests
        self.assertEqual(str(request.url), "https://gateway.example/v1/chat/completions")
        self.assertEqual(request.headers["authorization"], "Bearer test-key")
        payload = json.loads(request.content.decode("utf-8"))
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["temperature"], 0.25)
        self.assertEqual(payload["max_tokens"], 123)
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertIn("JSON", payload["messages"][0]["content"])
        self.assertEqual(payload["messages"][1]["content"], "Return canonical English.")
        self.assertEqual(provider.last_response_metadata["http_status"], 200)
        self.assertIn("application/json", str(provider.last_response_metadata["content_type"]))
        self.assertTrue(provider.last_response_metadata["request_response_format_enabled"])
        self.assertIn("raw_response_prefix", provider.last_response_metadata)

    def test_openai_provider_direct_httpx_accepts_event_stream_header_plain_json(
        self,
    ) -> None:
        content = (
            '{"language":"en","canonical_english":"For every natural number n, n = n.",'
            '"ambiguities":[],"confidence":0.99}'
        )

        def handler(_request: httpx.Request) -> httpx.Response:
            return _chat_completion_response(
                content,
                content_type="text/event-stream",
            )

        with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
            provider = OpenAIProvider(
                api_key="test-key",
                model_name="test-model",
                base_url="https://gateway.example/v1",
                http_client=http_client,
            )

            output = provider.complete(
                prompt_name="canonicalizer",
                prompt="Return JSON.",
                temperature=0.0,
                max_tokens=10,
            )

        self.assertEqual(output, content)
        self.assertEqual(provider.last_response_metadata["http_status"], 200)
        self.assertIn("text/event-stream", str(provider.last_response_metadata["content_type"]))

    def test_openai_provider_direct_httpx_extracts_sse_data_content(self) -> None:
        content = (
            '{"language":"en","canonical_english":"For every natural number n, n = n.",'
            '"ambiguities":[],"confidence":0.99}'
        )
        body = (
            "data: "
            + json.dumps(_chat_completion_payload(content))
            + "\n\n"
            + "data: [DONE]\n\n"
        )

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=body.encode("utf-8"),
            )

        with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
            provider = OpenAIProvider(
                api_key="test-key",
                model_name="test-model",
                base_url="https://gateway.example/v1",
                http_client=http_client,
            )

            output = provider.complete(
                prompt_name="canonicalizer",
                prompt="Return JSON.",
                temperature=0.0,
                max_tokens=10,
            )

        self.assertEqual(output, content)
        self.assertEqual(provider.last_response_metadata["http_status"], 200)
        self.assertIn("text/event-stream", str(provider.last_response_metadata["content_type"]))

    def test_openai_provider_direct_httpx_extracts_sse_delta_content(self) -> None:
        content = (
            '{"language":"en","canonical_english":"For every natural number n, n = n.",'
            '"ambiguities":[],"confidence":0.99}'
        )
        body = (
            "data: "
            + json.dumps({"choices": [{"delta": {"content": content[:40]}}]})
            + "\n\n"
            + "data: "
            + json.dumps({"choices": [{"delta": {"content": content[40:]}}]})
            + "\n\n"
            + "data: [DONE]\n\n"
        )

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=body.encode("utf-8"),
            )

        with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
            provider = OpenAIProvider(
                api_key="test-key",
                model_name="test-model",
                base_url="https://gateway.example/v1",
                http_client=http_client,
            )

            output = provider.complete(
                prompt_name="canonicalizer",
                prompt="Return JSON.",
                temperature=0.0,
                max_tokens=10,
            )

        self.assertEqual(output, content)

    def test_openai_provider_direct_httpx_non_json_body_includes_safe_prefix(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=b"<html>gateway error api_key=test-key</html>",
            )

        with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
            provider = OpenAIProvider(
                api_key="test-key",
                model_name="test-model",
                base_url="https://gateway.example/v1",
                http_client=http_client,
            )

            with self.assertRaises(OpenAIProviderError) as context:
                provider.complete(
                    prompt_name="canonicalizer",
                    prompt="Return JSON.",
                    temperature=0.0,
                    max_tokens=10,
                )

        info = context.exception.error_info
        self.assertEqual(info.error_type, PROVIDER_BAD_RESPONSE)
        self.assertEqual(info.status_code, 200)
        self.assertEqual(info.details["http_status"], 200)
        self.assertIn("text/html", str(info.details["content_type"]))
        self.assertIn("<html>gateway error", str(info.details["raw_response_prefix"]))
        self.assertIn("[redacted]", str(info.details["raw_response_prefix"]))
        self.assertNotIn("test-key", str(info.to_dict()))

    def test_openai_provider_direct_httpx_json_mode_fallback_records_diagnostics(self) -> None:
        requests: list[httpx.Request] = []
        content = (
            '{"language":"en","canonical_english":"For every natural number n, n = n.",'
            '"ambiguities":[],"confidence":0.99}'
        )

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if len(requests) == 1:
                return httpx.Response(
                    200,
                    headers={"content-type": "text/html"},
                    content=b"<html>upstream proxy api_key=test-key</html>",
                )
            return _chat_completion_response(content)

        with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
            provider = OpenAIProvider(
                api_key="test-key",
                model_name="test-model",
                base_url="https://gateway.example/v1",
                http_client=http_client,
            )
            client = LLMClient(
                provider,
                bad_response_retries=1,
                provider_retries=0,
                retry_backoff_seconds=0.0,
            )

            result = client.canonicalize(CanonicalizerRequest(problem="n = n."))

        self.assertEqual(result.data.language, "en")
        self.assertEqual(len(requests), 2)
        first_payload = json.loads(requests[0].content.decode("utf-8"))
        second_payload = json.loads(requests[1].content.decode("utf-8"))
        self.assertEqual(first_payload["response_format"], {"type": "json_object"})
        self.assertNotIn("response_format", second_payload)
        retry = result.record.retry_events[0]
        self.assertEqual(retry["error_type"], PROVIDER_BAD_RESPONSE)
        self.assertEqual(retry["retry_mode"], "no_json_mode")
        self.assertEqual(retry["http_status"], 200)
        self.assertIn("text/html", str(retry["content_type"]))
        self.assertIn("[redacted]", str(retry["raw_response_prefix"]))
        self.assertNotIn("test-key", str(retry))

    def test_openai_provider_direct_httpx_classifies_502_status_errors(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                502,
                json={
                    "error": {
                        "message": "Bad gateway for test-key",
                        "code": "bad_gateway",
                    }
                },
            )

        with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
            provider = OpenAIProvider(
                api_key="test-key",
                model_name="test-model",
                base_url="https://gateway.example/v1",
                http_client=http_client,
            )

            with self.assertRaises(OpenAIProviderError) as context:
                provider.complete(
                    prompt_name="canonicalizer",
                    prompt="Return JSON.",
                    temperature=0.0,
                    max_tokens=10,
                )

        info = context.exception.error_info
        self.assertEqual(info.error_type, PROVIDER_RETRYABLE_STATUS_ERROR)
        self.assertEqual(info.status_code, 502)
        self.assertEqual(info.provider_code, "bad_gateway")
        self.assertTrue(info.retryable)
        self.assertIn("[redacted]", str(context.exception))
        self.assertNotIn("test-key", str(context.exception))

    def test_openai_provider_direct_httpx_classifies_subscription_and_model_config_errors(self) -> None:
        responses = [
            httpx.Response(
                403,
                json={
                    "error": {
                        "message": "SUBSCRIPTION_NOT_FOUND: No active subscription found",
                        "code": "SUBSCRIPTION_NOT_FOUND",
                    }
                },
            ),
            httpx.Response(
                404,
                json={
                    "error": {
                        "message": "model_not_found",
                        "code": "model_not_found",
                    }
                },
            ),
        ]

        for response in responses:
            with self.subTest(status=response.status_code):
                def handler(_request: httpx.Request, response: httpx.Response = response) -> httpx.Response:
                    return response

                with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
                    provider = OpenAIProvider(
                        api_key="test-key",
                        model_name="test-model",
                        base_url="https://gateway.example/v1",
                        http_client=http_client,
                    )

                    with self.assertRaises(OpenAIProviderError) as context:
                        provider.complete(
                            prompt_name="canonicalizer",
                            prompt="Return JSON.",
                            temperature=0.0,
                            max_tokens=10,
                        )

                self.assertEqual(context.exception.error_info.error_type, PROVIDER_CONFIG_ERROR)
                self.assertEqual(context.exception.error_info.status_code, response.status_code)

    def test_openai_provider_direct_httpx_classifies_timeout_and_network_errors(
        self,
    ) -> None:
        def timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.TimeoutException(
                "request timed out for test-key",
                request=request,
            )

        def network_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(
                "Temporary failure in name resolution for test-key",
                request=request,
            )

        for handler, expected_type in (
            (timeout_handler, PROVIDER_TIMEOUT),
            (network_handler, PROVIDER_NETWORK_ERROR),
        ):
            with self.subTest(expected_type=expected_type):
                with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
                    provider = OpenAIProvider(
                        api_key="test-key",
                        model_name="test-model",
                        base_url="https://gateway.example/v1",
                        http_client=http_client,
                    )

                    with self.assertRaises(OpenAIProviderError) as context:
                        provider.complete(
                            prompt_name="canonicalizer",
                            prompt="Return JSON.",
                            temperature=0.0,
                            max_tokens=10,
                        )

                self.assertEqual(context.exception.error_info.error_type, expected_type)
                self.assertTrue(context.exception.error_info.retryable)
                self.assertNotIn("test-key", str(context.exception))
                self.assertNotIn("gateway.example", str(context.exception))


if __name__ == "__main__":
    unittest.main()
