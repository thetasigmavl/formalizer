"""Factory helpers for configured LLM providers."""

from __future__ import annotations

from app.core.config import AppSettings, ConfigurationError, load_settings
from app.llm.client import LLMClient, RetryBudget
from app.llm.mock_provider import MockLLMProvider
from app.llm.openai_provider import OpenAIProvider


def create_llm_client(settings: AppSettings | None = None) -> LLMClient:
    resolved_settings = settings or load_settings()
    provider = create_llm_provider(resolved_settings)
    return LLMClient(
        provider,
        default_temperature=resolved_settings.llm_temperature,
        bad_response_retries=resolved_settings.llm_bad_response_retries,
        provider_retries=resolved_settings.llm_provider_retries,
        prompt_retry_budgets={
            "normalizer": RetryBudget(
                provider_retries=resolved_settings.normalizer_provider_retries,
                bad_response_retries=(
                    resolved_settings.normalizer_bad_response_retries
                ),
            ),
            "normalizer_probability": RetryBudget(
                provider_retries=(
                    resolved_settings.normalizer_probability_provider_retries
                ),
                bad_response_retries=(
                    resolved_settings.normalizer_probability_bad_response_retries
                ),
            ),
        },
        retry_backoff_seconds=resolved_settings.llm_retry_backoff_seconds,
    )


def create_llm_provider(settings: AppSettings | None = None) -> MockLLMProvider | OpenAIProvider:
    resolved_settings = settings or load_settings()

    if resolved_settings.llm_provider == "mock":
        return MockLLMProvider()

    if resolved_settings.llm_provider == "openai":
        if not resolved_settings.openai_api_key:
            raise ConfigurationError(
                "AI4MATH_LLM_PROVIDER=openai requires OPENAI_API_KEY to be set"
            )
        return OpenAIProvider(
            api_key=resolved_settings.openai_api_key,
            model_name=resolved_settings.openai_model,
            base_url=resolved_settings.openai_base_url,
            organization=resolved_settings.openai_org_id,
            project=resolved_settings.openai_project_id,
            timeout_seconds=resolved_settings.llm_timeout_seconds,
        )

    raise ConfigurationError(
        "AI4MATH_LLM_PROVIDER must be one of ['mock', 'openai'], "
        f"got {resolved_settings.llm_provider!r}"
    )
