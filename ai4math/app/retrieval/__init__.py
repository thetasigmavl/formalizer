"""Retrieval interfaces and database/external retrievers."""

from app.retrieval.external import ExternalSearchClient, ExternalSearchError, ExternalSearchTimeout
from app.retrieval.loogle import LoogleClient
from app.retrieval.models import (
    LOOGLE_SOURCE,
    RetrievedCandidate,
    RetrievalRequest,
    RetrievalResult,
    RetrievalWarning,
)
from app.retrieval.service import (
    MAX_EXTERNAL_RETRIEVAL_TOP_K,
    RetrievalService,
    RetrievalServiceSettings,
)
from app.retrieval.trusted_db import TrustedDBRetriever

__all__ = (
    "ExternalSearchClient",
    "ExternalSearchError",
    "ExternalSearchTimeout",
    "LOOGLE_SOURCE",
    "LoogleClient",
    "MAX_EXTERNAL_RETRIEVAL_TOP_K",
    "RetrievalRequest",
    "RetrievalResult",
    "RetrievalWarning",
    "RetrievalService",
    "RetrievalServiceSettings",
    "RetrievedCandidate",
    "TrustedDBRetriever",
)
