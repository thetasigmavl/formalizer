"""Retrieval service for formalizer context assembly."""

from __future__ import annotations

from app.retrieval.models import RetrievalRequest, RetrievalResult
from app.retrieval.trusted_db import TrustedDBRetriever, TrustedExampleRepository


class RetrievalService:
    """Run Phase 7 trusted-example retrieval."""

    def __init__(self, repository: TrustedExampleRepository) -> None:
        self.trusted_db = TrustedDBRetriever(repository)

    def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        return RetrievalResult(candidates=self.trusted_db.retrieve(request))
