from __future__ import annotations

import unittest

from app.retrieval.external import ExternalSearchError, ExternalSearchTimeout
from app.retrieval.loogle import LoogleClient, MAX_RAW_STRING_LENGTH
from app.retrieval.models import LOOGLE_SOURCE, RetrievalRequest


class FakeResponse:
    def __init__(self, payload: object, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error

    def raise_for_status(self) -> None:
        if self.error is not None:
            raise self.error
        return None

    def json(self) -> object:
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class FakeHTTPClient:
    def __init__(self, payload: object, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls: list[dict[str, object]] = []

    def get(
        self,
        url: str,
        *,
        params: dict[str, object] | None = None,
        timeout: float | None = None,
    ) -> FakeResponse:
        self.calls.append({"url": url, "params": dict(params or {}), "timeout": timeout})
        return FakeResponse(self.payload, self.error)


class TimeoutHTTPClient:
    def get(
        self,
        url: str,
        *,
        params: dict[str, object] | None = None,
        timeout: float | None = None,
    ) -> object:
        import httpx

        raise httpx.TimeoutException("timeout")


class LoogleClientTests(unittest.TestCase):
    def test_normalizes_loogle_results_without_network(self) -> None:
        http_client = FakeHTTPClient(
            {
                "results": [
                    {
                        "declaration": "Nat.succ_eq_add_one",
                        "type": "theorem Nat.succ_eq_add_one (n : Nat) : n.succ = n + 1",
                        "module": "Mathlib.Init.Data.Nat.Basic",
                        "score": 87,
                        "description": "successor as addition by one",
                    }
                ]
            }
        )
        client = LoogleClient(
            base_url="https://loogle.example/json",
            timeout_seconds=2.5,
            http_client=http_client,
        )

        results = client.search(self.request(), top_k=5)

        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(result.source, LOOGLE_SOURCE)
        self.assertEqual(result.name, "Nat.succ_eq_add_one")
        self.assertEqual(result.import_module, "Mathlib.Init.Data.Nat.Basic")
        self.assertEqual(result.score, 0.87)
        self.assertIn("successor", result.why_relevant)
        self.assertEqual(http_client.calls[0]["timeout"], 2.5)
        self.assertEqual(http_client.calls[0]["params"]["limit"], 5)

    def test_result_without_score_gets_rank_score(self) -> None:
        http_client = FakeHTTPClient(
            [
                {"name": "first", "signature": "theorem first : True"},
                {"name": "second", "signature": "theorem second : True"},
            ]
        )
        client = LoogleClient(http_client=http_client)

        results = client.search(self.request(), top_k=2)

        self.assertGreater(results[0].score, results[1].score)
        self.assertEqual(results[0].source, LOOGLE_SOURCE)
        self.assertEqual(results[1].source, LOOGLE_SOURCE)

    def test_timeout_is_normalized(self) -> None:
        client = LoogleClient(http_client=TimeoutHTTPClient())

        with self.assertRaises(ExternalSearchTimeout):
            client.search(self.request(), top_k=1)

    def test_non_200_response_is_normalized(self) -> None:
        import httpx

        http_client = FakeHTTPClient(
            {},
            error=httpx.HTTPStatusError(
                "bad status",
                request=httpx.Request("GET", "https://loogle.example/json"),
                response=httpx.Response(500),
            ),
        )
        client = LoogleClient(http_client=http_client)

        with self.assertRaises(ExternalSearchError) as context:
            client.search(self.request(), top_k=1)

        self.assertIn("Loogle HTTP request failed", str(context.exception))

    def test_malformed_json_is_normalized(self) -> None:
        http_client = FakeHTTPClient(ValueError("not json"))
        client = LoogleClient(http_client=http_client)

        with self.assertRaises(ExternalSearchError) as context:
            client.search(self.request(), top_k=1)

        self.assertIn("not valid JSON", str(context.exception))

    def test_empty_result_returns_empty_list(self) -> None:
        http_client = FakeHTTPClient({"results": []})
        client = LoogleClient(http_client=http_client)

        self.assertEqual(client.search(self.request(), top_k=5), [])

    def test_raw_result_is_compacted(self) -> None:
        long_text = "x" * (MAX_RAW_STRING_LENGTH + 100)
        http_client = FakeHTTPClient(
            {
                "results": [
                    {
                        "name": "large_result",
                        "type": "theorem large_result : True",
                        "doc": long_text,
                        "items": list(range(30)),
                        "nested": {"level1": {"level2": {"level3": {"level4": "too deep"}}}},
                    }
                ]
            }
        )
        client = LoogleClient(http_client=http_client)

        result = client.search(self.request(), top_k=1)[0]

        self.assertLessEqual(
            len(result.raw_result["doc"]),
            MAX_RAW_STRING_LENGTH + 32,
        )
        self.assertIn("truncated", result.raw_result["doc"])
        self.assertEqual(result.raw_result["items"][-1], {"_truncated_items": 10})
        self.assertIn(
            "_truncated_nested_mapping",
            result.raw_result["nested"]["level1"]["level2"]["level3"],
        )

    def request(self) -> RetrievalRequest:
        return RetrievalRequest(
            canonical_english="For every natural number n, n.succ = n + 1.",
            domain="number_theory",
            normalized_intent={
                "claim": "n.succ = n + 1",
                "formal_choices": ["Use Nat"],
                "assumptions": [],
            },
            top_k=5,
        )


if __name__ == "__main__":
    unittest.main()
