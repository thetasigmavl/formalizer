"""Configured formalizer LLM route construction."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from app.core.config import AppSettings
from app.core.llm_factory import create_llm_client
from app.llm.client import LLMClient


@dataclass(frozen=True)
class FormalizerRoute:
    name: str
    llm_client: LLMClient
    model: str
    is_primary: bool = False


def build_formalizer_routes(
    *,
    settings: AppSettings,
    primary_llm_client: LLMClient,
) -> list[FormalizerRoute]:
    """Return primary plus explicitly configured fallback formalizer routes."""

    primary_model = settings.formalizer_model or settings.openai_model
    primary_route_client = primary_llm_client
    if (
        settings.llm_provider == "openai"
        and settings.formalizer_model
        and _normalized_model(settings.formalizer_model)
        != _normalized_model(_client_model_name(primary_llm_client))
    ):
        primary_route_client = create_llm_client(
            _settings_with_openai_model(settings, settings.formalizer_model)
        )
    routes = [
        FormalizerRoute(
            name="primary",
            llm_client=primary_route_client,
            model=_client_model_name(primary_route_client) or primary_model,
            is_primary=True,
        )
    ]
    if settings.llm_provider != "openai":
        return routes

    seen = {_normalized_model(routes[0].model)}
    for index, model in enumerate(
        _fallback_models(
            primary_model=primary_model,
            fallback_models=settings.formalizer_fallback_models,
        ),
        start=1,
    ):
        normalized = _normalized_model(model)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        route_settings = _settings_with_openai_model(settings, model)
        routes.append(
            FormalizerRoute(
                name=f"fallback_{index}",
                llm_client=create_llm_client(route_settings),
                model=model,
            )
        )
    return routes


def _fallback_models(
    *,
    primary_model: str,
    fallback_models: Iterable[str],
) -> list[str]:
    models: list[str] = []
    seen = {_normalized_model(primary_model)}
    for model in fallback_models:
        text = str(model).strip()
        normalized = _normalized_model(text)
        if not text or normalized in seen:
            continue
        seen.add(normalized)
        models.append(text)
    return models


def _settings_with_openai_model(settings: AppSettings, model: str) -> AppSettings:
    return AppSettings(
        llm_provider=settings.llm_provider,
        openai_api_key=settings.openai_api_key,
        openai_model=model,
        openai_base_url=settings.openai_base_url,
        openai_org_id=settings.openai_org_id,
        openai_project_id=settings.openai_project_id,
        formalizer_model=settings.formalizer_model,
        formalizer_fallback_models=(),
        formalizer_max_tokens=settings.formalizer_max_tokens,
        llm_temperature=settings.llm_temperature,
        llm_timeout_seconds=settings.llm_timeout_seconds,
        llm_bad_response_retries=settings.llm_bad_response_retries,
        llm_provider_retries=settings.llm_provider_retries,
        enable_normalizer_llm_enrichment=settings.enable_normalizer_llm_enrichment,
        llm_retry_backoff_seconds=settings.llm_retry_backoff_seconds,
        lean_project_dir=settings.lean_project_dir,
        lean_timeout_seconds=settings.lean_timeout_seconds,
        lean_checker_backend=settings.lean_checker_backend,
        lean_import_strategy=settings.lean_import_strategy,
        lean_checker_fast_path_enabled=settings.lean_checker_fast_path_enabled,
        lean_checker_fast_path_fallback_enabled=(
            settings.lean_checker_fast_path_fallback_enabled
        ),
        lean_full_mathlib_fallback_timeout_seconds=(
            settings.lean_full_mathlib_fallback_timeout_seconds
        ),
        lean_worker_command=settings.lean_worker_command,
        lean_worker_startup_timeout_seconds=settings.lean_worker_startup_timeout_seconds,
        lean_worker_max_checks=settings.lean_worker_max_checks,
        database_url=settings.database_url,
        enable_external_retrieval=settings.enable_external_retrieval,
        retrieval_timeout_seconds=settings.retrieval_timeout_seconds,
        external_retrieval_top_k=settings.external_retrieval_top_k,
        external_retrieval_max_top_k=settings.external_retrieval_max_top_k,
        loogle_base_url=settings.loogle_base_url,
        require_api_key=settings.require_api_key,
        product_api_keys=settings.product_api_keys,
        rate_limit_enabled=settings.rate_limit_enabled,
        rate_limit_backend=settings.rate_limit_backend,
        rate_limit_requests_per_minute=settings.rate_limit_requests_per_minute,
        rate_limit_burst=settings.rate_limit_burst,
        redis_url=settings.redis_url,
        rate_limit_key_prefix=settings.rate_limit_key_prefix,
        async_formalize_enabled=settings.async_formalize_enabled,
        formalize_max_concurrent=settings.formalize_max_concurrent,
        formalize_queue_max_size=settings.formalize_queue_max_size,
        formalize_queue_lease_seconds=settings.formalize_queue_lease_seconds,
        formalize_queue_lease_heartbeat_seconds=(
            settings.formalize_queue_lease_heartbeat_seconds
        ),
        formalize_queue_poll_seconds=settings.formalize_queue_poll_seconds,
        log_level=settings.log_level,
        structured_logs=settings.structured_logs,
        log_include_input_preview=settings.log_include_input_preview,
    )


def _normalized_model(model: str | None) -> str:
    return str(model or "").strip().casefold()


def _client_model_name(client: object) -> str | None:
    provider = getattr(client, "provider", None)
    model_name = getattr(provider, "model_name", None)
    if model_name is None:
        return None
    text = str(model_name).strip()
    return text or None
