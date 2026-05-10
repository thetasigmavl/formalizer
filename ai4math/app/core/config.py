"""Environment-backed application configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping


SUPPORTED_LLM_PROVIDERS = {"mock", "openai"}


class ConfigurationError(RuntimeError):
    """Raised when environment configuration is invalid or incomplete."""


@dataclass(frozen=True)
class AppSettings:
    llm_provider: str = "mock"
    openai_api_key: str | None = None
    openai_model: str = "gpt-5.5"
    llm_temperature: float = 0.0
    llm_timeout_seconds: float = 60.0
    database_url: str = "sqlite:///./ai4math.db"


def load_settings(env: Mapping[str, str] | None = None) -> AppSettings:
    env_map = os.environ if env is None else env

    llm_provider = env_map.get("AI4MATH_LLM_PROVIDER", "mock").strip().lower()
    if llm_provider not in SUPPORTED_LLM_PROVIDERS:
        raise ConfigurationError(
            "AI4MATH_LLM_PROVIDER must be one of "
            f"{sorted(SUPPORTED_LLM_PROVIDERS)}, got {llm_provider!r}"
        )

    openai_api_key = _optional_str(env_map.get("OPENAI_API_KEY"))
    openai_model = _optional_str(env_map.get("AI4MATH_OPENAI_MODEL")) or "gpt-5.5"
    llm_temperature = _float_env(
        env_map,
        "AI4MATH_LLM_TEMPERATURE",
        default=0.0,
        minimum=0.0,
    )
    llm_timeout_seconds = _float_env(
        env_map,
        "AI4MATH_LLM_TIMEOUT_SECONDS",
        default=60.0,
        minimum=0.001,
    )
    database_url = _optional_str(env_map.get("AI4MATH_DATABASE_URL")) or "sqlite:///./ai4math.db"

    return AppSettings(
        llm_provider=llm_provider,
        openai_api_key=openai_api_key,
        openai_model=openai_model,
        llm_temperature=llm_temperature,
        llm_timeout_seconds=llm_timeout_seconds,
        database_url=database_url,
    )


def _optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _float_env(
    env: Mapping[str, str],
    name: str,
    *,
    default: float,
    minimum: float,
) -> float:
    raw_value = env.get(name)
    if raw_value is None or not raw_value.strip():
        return default

    try:
        value = float(raw_value)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number, got {raw_value!r}") from exc

    if value < minimum:
        raise ConfigurationError(f"{name} must be at least {minimum}, got {value}")
    return value
