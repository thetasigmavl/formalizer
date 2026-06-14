"""Retrieval service for formalizer context assembly."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from app.retrieval.external import (
    ExternalSearchClient,
    ExternalSearchError,
    ExternalSearchTimeout,
)
from app.retrieval.loogle import LoogleClient
from app.retrieval.models import (
    RetrievedCandidate,
    RetrievalRequest,
    RetrievalResult,
    RetrievalWarning,
)
from app.retrieval.semantic_ir import (
    DEFAULT_MAX_SEMANTIC_SUBQUERIES,
    SemanticRetrievalPlan,
    SemanticRetrievalPlanError,
    build_semantic_retrieval_plan,
    sanitize_error_text,
    sanitize_warning_details,
    score_candidate_for_semantic_ir,
    semantic_candidate_key,
    with_semantic_metadata,
)
from app.retrieval.trusted_db import TrustedDBRetriever, TrustedExampleRepository
from app.validation.semantic_ir import SemanticIR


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

    def retrieve_for_semantic_ir(
        self,
        *,
        semantic_ir: SemanticIR | Mapping[str, Any] | str | None,
        canonical_english: str,
        normalized_intent: Mapping[str, Any] | None = None,
        domain: str | None = None,
        top_k: int = 5,
        max_subqueries: int = DEFAULT_MAX_SEMANTIC_SUBQUERIES,
    ) -> RetrievalResult:
        """Retrieve using a bounded semantic-IR plan, falling back safely.

        The returned type is the existing RetrievalResult so public API and
        prompt-facing compression remain backward-compatible.
        """

        fallback_request = RetrievalRequest(
            canonical_english=canonical_english,
            domain=domain or _domain_from_intent(normalized_intent),
            normalized_intent=normalized_intent or {},
            top_k=top_k,
        )
        warnings: list[RetrievalWarning] = []
        if semantic_ir is None:
            fallback = self.retrieve(fallback_request)
            return RetrievalResult(
                candidates=fallback.candidates,
                warnings=[
                    *fallback.warnings,
                    RetrievalWarning(
                        source="semantic_ir",
                        category="missing_semantic_ir",
                        message=(
                            "Semantic IR was not available for retrieval; "
                            "used lexical retrieval fallback."
                        ),
                        retryable=False,
                    ),
                ],
            )

        try:
            plan = build_semantic_retrieval_plan(
                semantic_ir=semantic_ir,
                canonical_english=canonical_english,
                normalized_intent=normalized_intent,
                top_k=top_k,
                max_subqueries=max_subqueries,
            )
        except SemanticRetrievalPlanError as exc:
            fallback = self.retrieve(fallback_request)
            return RetrievalResult(
                candidates=fallback.candidates,
                warnings=[
                    *fallback.warnings,
                    RetrievalWarning(
                        source="semantic_ir",
                        category="invalid_semantic_ir",
                        message=(
                            "Semantic IR could not be used for retrieval; "
                            "used lexical retrieval fallback."
                        ),
                        details={"error": sanitize_error_text(str(exc))},
                        retryable=False,
                    ),
                ],
            )

        candidates, semantic_warnings = self._retrieve_with_plan(plan)
        warnings.extend(semantic_warnings)
        reranked = self._dedupe_and_rerank(candidates, plan, top_k=top_k)
        return RetrievalResult(
            candidates=reranked,
            warnings=warnings,
            metadata=_semantic_plan_metadata(plan),
        )

    def _external_top_k(self) -> int:
        hard_limit = min(
            max(int(self.settings.external_retrieval_max_top_k), 1),
            MAX_EXTERNAL_RETRIEVAL_TOP_K,
        )
        return min(max(int(self.settings.external_retrieval_top_k), 0), hard_limit)

    def _retrieve_with_plan(
        self,
        plan: SemanticRetrievalPlan,
    ) -> tuple[list[tuple[RetrievedCandidate, str]], list[RetrievalWarning]]:
        candidates: list[tuple[RetrievedCandidate, str]] = []
        warnings: list[RetrievalWarning] = []
        for query in plan.queries:
            request = query.to_request(top_k=plan.top_k)
            candidates.extend(
                (candidate, query.query_type)
                for candidate in self.trusted_db.retrieve(request)
            )

            if not (
                self.settings.enable_external_retrieval
                and self.external_client is not None
            ):
                continue
            try:
                candidates.extend(
                    (candidate, query.query_type)
                    for candidate in self.external_client.search(
                        request,
                        top_k=self._external_top_k(),
                    )
                )
            except ExternalSearchTimeout as exc:
                warnings.append(
                    self._external_warning(
                        category="timeout",
                        message=(
                            "External theorem search timed out for a semantic "
                            "retrieval subquery; continuing with local retrieval."
                        ),
                        exc=exc,
                    )
                )
            except ExternalSearchError as exc:
                warnings.append(
                    self._external_warning(
                        category="external_search_error",
                        message=(
                            "External theorem search failed for a semantic "
                            "retrieval subquery; continuing with local retrieval."
                        ),
                        exc=exc,
                    )
                )
            except Exception as exc:
                warnings.append(
                    self._external_warning(
                        category="unexpected_error",
                        message=(
                            "External theorem search failed unexpectedly for a "
                            "semantic retrieval subquery; continuing with local retrieval."
                        ),
                        exc=exc,
                    )
                )
        return candidates, warnings

    def _dedupe_and_rerank(
        self,
        observed_candidates: list[tuple[RetrievedCandidate, str]],
        plan: SemanticRetrievalPlan,
        *,
        top_k: int,
    ) -> list[RetrievedCandidate]:
        grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for candidate, query_type in observed_candidates:
            key = semantic_candidate_key(candidate)
            group = grouped.setdefault(
                key,
                {
                    "candidate": candidate,
                    "query_types": [],
                    "scores": [],
                },
            )
            current = group["candidate"]
            if candidate.score > current.score:
                group["candidate"] = candidate
            group["query_types"].append(query_type)
            group["scores"].append(candidate.score)

        reranked: list[RetrievedCandidate] = []
        for group in grouped.values():
            candidate = group["candidate"]
            score = score_candidate_for_semantic_ir(
                candidate,
                plan,
                observed_query_types=group["query_types"],
            )
            reranked.append(
                with_semantic_metadata(
                    candidate,
                    plan=plan,
                    score=score,
                    observed_query_types=group["query_types"],
                    observed_original_scores=group["scores"],
                )
            )

        reranked.sort(
            key=lambda item: (
                -item.score,
                0 if item.source == "trusted_db" else 1,
                item.name or "",
                item.import_module or "",
            )
        )
        bounded_top_k = min(max(int(top_k), 0), 20)
        return reranked[:bounded_top_k]

    def _external_warning(
        self,
        *,
        category: str,
        message: str,
        exc: Exception,
    ) -> RetrievalWarning:
        source = self.external_client.source if self.external_client is not None else "external"
        return RetrievalWarning(
            source=source,
            category=category,
            message=message,
            details=sanitize_warning_details({"error": sanitize_error_text(str(exc))}),
            retryable=True,
        )


def _domain_from_intent(normalized_intent: Mapping[str, Any] | None) -> str | None:
    if not isinstance(normalized_intent, Mapping):
        return None
    domain = normalized_intent.get("domain")
    return str(domain) if domain is not None else None


def _semantic_plan_metadata(plan: SemanticRetrievalPlan) -> dict[str, Any]:
    return {
        "semantic_retrieval_plan": {
            "theorem_id": plan.semantic_ir.theorem_id,
            "domain_tags": list(plan.semantic_ir.domain_tags),
            "theorem_family": plan.semantic_ir.theorem_family,
            "query_count": len(plan.queries),
            "query_types": [query.query_type for query in plan.queries],
            "query_terms": {
                query.query_type: list(query.semantic_terms)
                for query in plan.queries
            },
            "context": {
                "imports": list(plan.context.imports),
                "namespaces": list(plan.context.namespaces),
                "api_names": list(plan.context.api_names),
                "expression_hints": list(plan.context.expression_hints),
                "conclusion_kind": plan.context.conclusion_kind,
            },
        }
    }
