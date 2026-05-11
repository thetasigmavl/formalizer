"""Retrieval service for formalizer context assembly."""

from __future__ import annotations

from dataclasses import dataclass

from app.retrieval.external import (
    ExternalSearchClient,
    ExternalSearchError,
    ExternalSearchTimeout,
)
from app.retrieval.loogle import LoogleClient
from app.retrieval.models import RetrievalRequest, RetrievalResult, RetrievalWarning
from app.retrieval.trusted_db import TrustedDBRetriever, TrustedExampleRepository


MAX_EXTERNAL_RETRIEVAL_TOP_K = 20


@dataclass(frozen=True)
class RetrievalServiceSettings:
    enable_external_retrieval: bool = False
    retrieval_timeout_seconds: float = 5.0
    external_retrieval_top_k: int = 5
    external_retrieval_max_top_k: int = MAX_EXTERNAL_RETRIEVAL_TOP_K
    loogle_base_url: str = "https://loogle.lean-lang.org/json"


class RetrievalService:
    """Run trusted-example retrieval, optionally supplemented by external search."""

    def __init__(
        self,
        repository: TrustedExampleRepository,
        *,
        settings: RetrievalServiceSettings | None = None,
        external_client: ExternalSearchClient | None = None,
    ) -> None:
        self.settings = settings or RetrievalServiceSettings()
        self.trusted_db = TrustedDBRetriever(repository)
        self.external_client = external_client
        if self.settings.enable_external_retrieval and self.external_client is None:
            self.external_client = LoogleClient(
                base_url=self.settings.loogle_base_url,
                timeout_seconds=self.settings.retrieval_timeout_seconds,
            )

    def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        trusted_candidates = self.trusted_db.retrieve(request)
        candidates = list(trusted_candidates)
        warnings: list[RetrievalWarning] = []

        if self.settings.enable_external_retrieval and self.external_client is not None:
            try:
                candidates.extend(
                    self.external_client.search(
                        request,
                        top_k=self._external_top_k(),
                    )
                )
            except ExternalSearchTimeout as exc:
                warnings.append(
                    RetrievalWarning(
                        source=self.external_client.source,
                        category="timeout",
                        message="External theorem search timed out; continuing with local retrieval.",
                        details={"error": str(exc)},
                        retryable=True,
                    )
                )
            except ExternalSearchError as exc:
                warnings.append(
                    RetrievalWarning(
                        source=self.external_client.source,
                        category="external_search_error",
                        message="External theorem search failed; continuing with local retrieval.",
                        details={"error": str(exc)},
                        retryable=True,
                    )
                )
            except Exception as exc:
                warnings.append(
                    RetrievalWarning(
                        source=self.external_client.source,
                        category="unexpected_error",
                        message="External theorem search failed unexpectedly; continuing with local retrieval.",
                        details={"error": str(exc)},
                        retryable=True,
                    )
                )

        return RetrievalResult(candidates=candidates, warnings=warnings)

    def _external_top_k(self) -> int:
        hard_limit = min(
            max(int(self.settings.external_retrieval_max_top_k), 1),
            MAX_EXTERNAL_RETRIEVAL_TOP_K,
        )
        return min(max(int(self.settings.external_retrieval_top_k), 0), hard_limit)
