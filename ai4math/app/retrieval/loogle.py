"""Loogle external theorem search adapter.

The adapter is intentionally thin and fake-client friendly. Unit tests should
inject a fake transport/client and must not rely on the public Loogle service.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx

from app.retrieval.external import ExternalSearchError, ExternalSearchTimeout
from app.retrieval.models import LOOGLE_SOURCE, RetrievedCandidate, RetrievalRequest


JsonDict = dict[str, Any]
DEFAULT_LOOGLE_BASE_URL = "https://loogle.lean-lang.org/json"
MAX_RAW_STRING_LENGTH = 2000
MAX_RAW_LIST_ITEMS = 20
MAX_RAW_DICT_ITEMS = 50
MAX_RAW_DEPTH = 4


class LoogleHTTPClient(Protocol):
    def get(
        self,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any: ...


class LoogleClient:
    """Search Loogle and normalize responses into retrieved candidates."""

    source = LOOGLE_SOURCE

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_LOOGLE_BASE_URL,
        timeout_seconds: float = 5.0,
        http_client: LoogleHTTPClient | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.base_url = base_url
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client or httpx.Client()

    def search(
        self,
        request: RetrievalRequest,
        *,
        top_k: int,
    ) -> list[RetrievedCandidate]:
        bounded_top_k = min(max(int(top_k), 0), 20)
        if bounded_top_k == 0:
            return []

        params = {
            "q": _query_string(request),
            "limit": bounded_top_k,
        }
        payload = self._request(params)
        raw_results = _extract_results(payload)
        candidates = [
            _normalize_result(raw_result, rank=index + 1, total=max(len(raw_results), 1))
            for index, raw_result in enumerate(raw_results[:bounded_top_k])
        ]
        return [candidate for candidate in candidates if candidate.name or candidate.lean_type]

    def _request(self, params: Mapping[str, Any]) -> Any:
        try:
            response = self._http_client.get(
                self.base_url,
                params=params,
                timeout=self.timeout_seconds,
            )
            if hasattr(response, "raise_for_status"):
                response.raise_for_status()
            if hasattr(response, "json") and callable(response.json):
                return response.json()
            return response
        except httpx.TimeoutException as exc:
            raise ExternalSearchTimeout("Loogle search timed out") from exc
        except httpx.HTTPError as exc:
            raise ExternalSearchError(f"Loogle HTTP request failed: {exc}") from exc
        except ValueError as exc:
            raise ExternalSearchError(f"Loogle response was not valid JSON: {exc}") from exc


def _query_string(request: RetrievalRequest) -> str:
    normalized = request.normalized_intent
    parts = [
        request.canonical_english,
        str(normalized.get("claim") or ""),
        request.domain or "",
    ]
    parts.extend(str(item) for item in normalized.get("formal_choices") or [])
    parts.extend(str(item) for item in normalized.get("assumptions") or [])
    return " ".join(part for part in parts if part).strip()


def _extract_results(payload: Any) -> list[Mapping[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, Mapping)]
    if isinstance(payload, Mapping):
        for key in ("results", "data", "hits", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, Mapping)]
        if payload:
            return [payload]
    return []


def _normalize_result(
    raw_result: Mapping[str, Any],
    *,
    rank: int,
    total: int,
) -> RetrievedCandidate:
    declaration = _first_str(
        raw_result,
        "name",
        "declaration",
        "declarationName",
        "declName",
        "value",
        "title",
    )
    lean_type = _first_str(
        raw_result,
        "lean_type",
        "type",
        "typeText",
        "signature",
        "statement",
    )
    import_module = _first_str(
        raw_result,
        "import_module",
        "module",
        "moduleName",
        "import",
    )
    score = _score(raw_result, rank=rank, total=total)
    return RetrievedCandidate(
        source=LOOGLE_SOURCE,
        name=declaration,
        lean_type=lean_type,
        import_module=import_module,
        score=score,
        why_relevant=_why_relevant(raw_result, declaration, lean_type),
        raw_result=_compact_raw_result(raw_result),
    )


def _first_str(raw_result: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = raw_result.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def _score(raw_result: Mapping[str, Any], *, rank: int, total: int) -> float:
    raw_score = raw_result.get("score")
    if raw_score is not None:
        try:
            score = float(raw_score)
        except (TypeError, ValueError):
            score = 0.0
        if score > 1.0:
            score = score / 100.0
        return round(min(max(score, 0.0), 1.0), 4)

    if total <= 1:
        return 0.75
    rank_score = 0.95 - ((rank - 1) * (0.45 / max(total - 1, 1)))
    return round(min(max(rank_score, 0.5), 0.95), 4)


def _why_relevant(
    raw_result: Mapping[str, Any],
    declaration: str | None,
    lean_type: str | None,
) -> str:
    explanation = _first_str(raw_result, "why_relevant", "explanation", "description", "doc")
    if explanation:
        return explanation[:500]
    if declaration and lean_type:
        return "Loogle result matched the query by declaration name and type."
    if declaration:
        return "Loogle result matched the query by declaration name."
    return "Loogle result matched the query."


def build_loogle_url(base_url: str, query: str, limit: int) -> str:
    """Build a debug URL without performing network IO."""

    return f"{base_url}?{urlencode({'q': query, 'limit': limit})}"


def _compact_raw_result(raw_result: Mapping[str, Any]) -> JsonDict:
    compacted = _compact_value(raw_result, depth=0)
    return dict(compacted) if isinstance(compacted, Mapping) else {}


def _compact_value(value: Any, *, depth: int) -> Any:
    if depth >= MAX_RAW_DEPTH:
        return _summarize_value(value)
    if isinstance(value, Mapping):
        items = list(value.items())
        compacted = {
            str(key): _compact_value(item_value, depth=depth + 1)
            for key, item_value in items[:MAX_RAW_DICT_ITEMS]
        }
        if len(items) > MAX_RAW_DICT_ITEMS:
            compacted["_truncated_keys"] = len(items) - MAX_RAW_DICT_ITEMS
        return compacted
    if isinstance(value, list):
        compacted_list = [
            _compact_value(item, depth=depth + 1)
            for item in value[:MAX_RAW_LIST_ITEMS]
        ]
        if len(value) > MAX_RAW_LIST_ITEMS:
            compacted_list.append({"_truncated_items": len(value) - MAX_RAW_LIST_ITEMS})
        return compacted_list
    if isinstance(value, tuple):
        return _compact_value(list(value), depth=depth)
    if isinstance(value, str):
        if len(value) <= MAX_RAW_STRING_LENGTH:
            return value
        return value[:MAX_RAW_STRING_LENGTH] + f"...[truncated {len(value) - MAX_RAW_STRING_LENGTH} chars]"
    return value


def _summarize_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {"_truncated_nested_mapping": len(value)}
    if isinstance(value, (list, tuple)):
        return {"_truncated_nested_sequence": len(value)}
    if isinstance(value, str):
        return _compact_value(value, depth=0)
    return value
