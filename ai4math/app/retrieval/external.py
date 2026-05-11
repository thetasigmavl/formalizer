"""External theorem search client interfaces."""

from __future__ import annotations

from typing import Any, Protocol

from app.retrieval.models import RetrievedCandidate, RetrievalRequest


JsonDict = dict[str, Any]


class ExternalSearchError(RuntimeError):
    """Raised when an external theorem search provider fails."""


class ExternalSearchTimeout(ExternalSearchError):
    """Raised when an external theorem search provider times out."""


class ExternalSearchClient(Protocol):
    source: str

    def search(
        self,
        request: RetrievalRequest,
        *,
        top_k: int,
    ) -> list[RetrievedCandidate]:
        """Return normalized retrieved candidates from an external source."""
