"""Environment-backed application configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse

from app.lean.imports import (
    DEFAULT_LEAN_IMPORT_STRATEGY,
    LEAN_IMPORT_STRATEGY_ENV,
    SUPPORTED_LEAN_IMPORT_STRATEGIES,
)
from app.retrieval.service import MAX_EXTERNAL_RETRIEVAL_TOP_K


SUPPORTED_LLM_PROVIDERS = {"mock", "openai"}
SUPPORTED_LEAN_CHECKER_BACKENDS = {"subprocess", "worker"}
SUPPORTED_RATE_LIMIT_BACKENDS = {"memory", "redis"}
SUPPORTED_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
MAX_LLM_BAD_RESPONSE_RETRIES = 2
MAX_LLM_PROVIDER_RETRIES = 2


class ConfigurationError(RuntimeError):
    """Raised when environment configuration is invalid or incomplete."""


@dataclass(frozen=True)
class AppSettings:
    llm_provider: str = "mock"
    openai_api_key: str | None = None
    openai_model: str = "gpt-5.5"
    openai_base_url: str | None = None
    openai_org_id: str | None = None
    openai_project_id: str | None = None
    llm_temperature: float = 0.0
    llm_timeout_seconds: float = 60.0
    llm_bad_response_retries: int = 1
    llm_provider_retries: int = 1
    normalizer_provider_retries: int = 0
    normalizer_bad_response_retries: int = 1
    normalizer_probability_provider_retries: int = 0
    normalizer_probability_bad_response_retries: int = 0
    llm_retry_backoff_seconds: float = 0.1
    lean_project_dir: str | None = None
    lean_timeout_seconds: float = 30.0
    lean_checker_backend: str = "subprocess"
    lean_import_strategy: str = DEFAULT_LEAN_IMPORT_STRATEGY
    lean_checker_fast_path_enabled: bool = True
    lean_checker_fast_path_fallback_enabled: bool = True
    lean_full_mathlib_fallback_timeout_seconds: float = 120.0
    lean_worker_command: str | None = None
    lean_worker_startup_timeout_seconds: float = 30.0
    lean_worker_max_checks: int = 100
    database_url: str = "sqlite:///./ai4math.db"
    enable_external_retrieval: bool = False
    retrieval_timeout_seconds: float = 5.0
    external_retrieval_top_k: int = 5
    external_retrieval_max_top_k: int = 20
    loogle_base_url: str = "https://loogle.lean-lang.org/json"
    require_api_key: bool = False
    product_api_keys: tuple[str, ...] = ()
    rate_limit_enabled: bool = False
    rate_limit_backend: str = "memory"
    rate_limit_requests_per_minute: int = 30
    rate_limit_burst: int = 30
    redis_url: str | None = None
    rate_limit_key_prefix: str = "ai4math:rate-limit"
    async_formalize_enabled: bool = True
    formalize_max_concurrent: int = 2
    formalize_queue_max_size: int = 2
    formalize_queue_lease_seconds: float = 1200.0
    formalize_queue_lease_heartbeat_seconds: float | None = None
    formalize_queue_poll_seconds: float = 1.0
    log_level: str = "INFO"
    structured_logs: bool = True
    log_include_input_preview: bool = False

    def __post_init__(self) -> None:
        normalized_keys = _normalize_api_keys(self.product_api_keys)
        object.__setattr__(self, "product_api_keys", normalized_keys)
        normalized_backend = self.lean_checker_backend.strip().lower()
        if normalized_backend not in SUPPORTED_LEAN_CHECKER_BACKENDS:
            raise ConfigurationError(
                "AI4MATH_LEAN_CHECKER_BACKEND must be one of "
                f"{sorted(SUPPORTED_LEAN_CHECKER_BACKENDS)}, got {normalized_backend!r}"
            )
        object.__setattr__(self, "lean_checker_backend", normalized_backend)
        normalized_import_strategy = self.lean_import_strategy.strip().lower()
        if normalized_import_strategy not in SUPPORTED_LEAN_IMPORT_STRATEGIES:
            raise ConfigurationError(
                f"{LEAN_IMPORT_STRATEGY_ENV} must be one of "
                f"{sorted(SUPPORTED_LEAN_IMPORT_STRATEGIES)}, "
                f"got {normalized_import_strategy!r}"
            )
        object.__setattr__(self, "lean_import_strategy", normalized_import_strategy)
        normalized_worker_command = _optional_str(self.lean_worker_command)
        object.__setattr__(self, "lean_worker_command", normalized_worker_command)
        if normalized_backend == "worker" and normalized_worker_command is None:
            raise ConfigurationError(
                "AI4MATH_LEAN_CHECKER_BACKEND=worker requires "
                "AI4MATH_LEAN_WORKER_COMMAND"
            )
        if self.lean_worker_startup_timeout_seconds <= 0:
            raise ConfigurationError(
                "AI4MATH_LEAN_WORKER_STARTUP_TIMEOUT_SECONDS must be at least 0.001"
            )
        if self.lean_full_mathlib_fallback_timeout_seconds < 0:
            raise ConfigurationError(
                "AI4MATH_LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS must be at least 0.0"
            )
        if self.lean_worker_max_checks < 1:
            raise ConfigurationError(
                "AI4MATH_LEAN_WORKER_MAX_CHECKS must be at least 1"
            )
        if self.llm_bad_response_retries < 0:
            raise ConfigurationError(
                "AI4MATH_LLM_BAD_RESPONSE_RETRIES must be at least 0"
            )
        if self.llm_bad_response_retries > MAX_LLM_BAD_RESPONSE_RETRIES:
            raise ConfigurationError(
                "AI4MATH_LLM_BAD_RESPONSE_RETRIES must be at most "
                f"{MAX_LLM_BAD_RESPONSE_RETRIES}"
            )
        if self.llm_provider_retries < 0:
            raise ConfigurationError(
                "AI4MATH_LLM_PROVIDER_RETRIES must be at least 0"
            )
        if self.llm_provider_retries > MAX_LLM_PROVIDER_RETRIES:
            raise ConfigurationError(
                "AI4MATH_LLM_PROVIDER_RETRIES must be at most "
                f"{MAX_LLM_PROVIDER_RETRIES}"
            )
        _validate_retry_count(
            self.normalizer_provider_retries,
            env_name="AI4MATH_NORMALIZER_PROVIDER_RETRIES",
            maximum=MAX_LLM_PROVIDER_RETRIES,
        )
        _validate_retry_count(
            self.normalizer_bad_response_retries,
            env_name="AI4MATH_NORMALIZER_BAD_RESPONSE_RETRIES",
            maximum=MAX_LLM_BAD_RESPONSE_RETRIES,
        )
        _validate_retry_count(
            self.normalizer_probability_provider_retries,
            env_name="AI4MATH_NORMALIZER_PROBABILITY_PROVIDER_RETRIES",
            maximum=MAX_LLM_PROVIDER_RETRIES,
        )
        _validate_retry_count(
            self.normalizer_probability_bad_response_retries,
            env_name="AI4MATH_NORMALIZER_PROBABILITY_BAD_RESPONSE_RETRIES",
            maximum=MAX_LLM_BAD_RESPONSE_RETRIES,
        )
        if self.llm_retry_backoff_seconds < 0:
            raise ConfigurationError(
                "AI4MATH_LLM_RETRY_BACKOFF_SECONDS must be at least 0"
            )
        if self.require_api_key and not normalized_keys:
            raise ConfigurationError(
                "AI4MATH_REQUIRE_API_KEY=true requires AI4MATH_API_KEYS to include "
                "at least one product API key"
            )
        normalized_rate_limit_backend = self.rate_limit_backend.strip().lower()
        if normalized_rate_limit_backend not in SUPPORTED_RATE_LIMIT_BACKENDS:
            raise ConfigurationError(
                "AI4MATH_RATE_LIMIT_BACKEND must be one of "
                f"{sorted(SUPPORTED_RATE_LIMIT_BACKENDS)}, "
                f"got {normalized_rate_limit_backend!r}"
            )
        object.__setattr__(
            self,
            "rate_limit_backend",
            normalized_rate_limit_backend,
        )
        normalized_redis_url = _optional_str(self.redis_url)
        object.__setattr__(self, "redis_url", normalized_redis_url)
        normalized_rate_limit_key_prefix = _optional_str(self.rate_limit_key_prefix)
        if normalized_rate_limit_key_prefix is None:
            raise ConfigurationError(
                "AI4MATH_RATE_LIMIT_KEY_PREFIX must not be empty"
            )
        normalized_rate_limit_key_prefix = normalized_rate_limit_key_prefix.rstrip(":")
        if not normalized_rate_limit_key_prefix:
            raise ConfigurationError(
                "AI4MATH_RATE_LIMIT_KEY_PREFIX must not be empty"
            )
        object.__setattr__(
            self,
            "rate_limit_key_prefix",
            normalized_rate_limit_key_prefix,
        )
        if normalized_rate_limit_backend == "redis" and normalized_redis_url is None:
            raise ConfigurationError(
                "AI4MATH_RATE_LIMIT_BACKEND=redis requires AI4MATH_REDIS_URL"
            )
        if self.formalize_max_concurrent < 1:
            raise ConfigurationError(
                "AI4MATH_FORMALIZE_MAX_CONCURRENT must be at least 1"
            )
        if self.formalize_queue_max_size < 1:
            raise ConfigurationError(
                "AI4MATH_FORMALIZE_QUEUE_MAX_SIZE must be at least 1"
            )
        if self.formalize_queue_lease_seconds <= 0:
            raise ConfigurationError(
                "AI4MATH_FORMALIZE_QUEUE_LEASE_SECONDS must be positive"
            )
        normalized_heartbeat = self.formalize_queue_lease_heartbeat_seconds
        if normalized_heartbeat is None:
            normalized_heartbeat = min(60.0, self.formalize_queue_lease_seconds / 3.0)
        if normalized_heartbeat <= 0:
            raise ConfigurationError(
                "AI4MATH_FORMALIZE_QUEUE_LEASE_HEARTBEAT_SECONDS must be positive"
            )
        if normalized_heartbeat >= self.formalize_queue_lease_seconds:
            raise ConfigurationError(
                "AI4MATH_FORMALIZE_QUEUE_LEASE_HEARTBEAT_SECONDS must be less than "
                "AI4MATH_FORMALIZE_QUEUE_LEASE_SECONDS"
            )
        object.__setattr__(
            self,
            "formalize_queue_lease_heartbeat_seconds",
            normalized_heartbeat,
        )
        if self.formalize_queue_poll_seconds <= 0:
            raise ConfigurationError(
                "AI4MATH_FORMALIZE_QUEUE_POLL_SECONDS must be positive"
            )
        normalized_log_level = self.log_level.strip().upper()
        if normalized_log_level not in SUPPORTED_LOG_LEVELS:
            raise ConfigurationError(
                "AI4MATH_LOG_LEVEL must be one of "
                f"{sorted(SUPPORTED_LOG_LEVELS)}, got {normalized_log_level!r}"
            )
        object.__setattr__(self, "log_level", normalized_log_level)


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
    openai_base_url = _optional_url(env_map.get("AI4MATH_OPENAI_BASE_URL"))
    openai_org_id = _optional_str(env_map.get("AI4MATH_OPENAI_ORG_ID"))
    openai_project_id = _optional_str(env_map.get("AI4MATH_OPENAI_PROJECT_ID"))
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
    llm_bad_response_retries = _int_env(
        env_map,
        "AI4MATH_LLM_BAD_RESPONSE_RETRIES",
        default=1,
        minimum=0,
    )
    if llm_bad_response_retries > MAX_LLM_BAD_RESPONSE_RETRIES:
        raise ConfigurationError(
            "AI4MATH_LLM_BAD_RESPONSE_RETRIES must be at most "
            f"{MAX_LLM_BAD_RESPONSE_RETRIES}"
        )
    llm_provider_retries = _int_env(
        env_map,
        "AI4MATH_LLM_PROVIDER_RETRIES",
        default=1,
        minimum=0,
    )
    if llm_provider_retries > MAX_LLM_PROVIDER_RETRIES:
        raise ConfigurationError(
            "AI4MATH_LLM_PROVIDER_RETRIES must be at most "
            f"{MAX_LLM_PROVIDER_RETRIES}"
        )
    normalizer_provider_retries = _int_env(
        env_map,
        "AI4MATH_NORMALIZER_PROVIDER_RETRIES",
        default=0,
        minimum=0,
    )
    if normalizer_provider_retries > MAX_LLM_PROVIDER_RETRIES:
        raise ConfigurationError(
            "AI4MATH_NORMALIZER_PROVIDER_RETRIES must be at most "
            f"{MAX_LLM_PROVIDER_RETRIES}"
        )
    normalizer_bad_response_retries = _int_env(
        env_map,
        "AI4MATH_NORMALIZER_BAD_RESPONSE_RETRIES",
        default=1,
        minimum=0,
    )
    if normalizer_bad_response_retries > MAX_LLM_BAD_RESPONSE_RETRIES:
        raise ConfigurationError(
            "AI4MATH_NORMALIZER_BAD_RESPONSE_RETRIES must be at most "
            f"{MAX_LLM_BAD_RESPONSE_RETRIES}"
        )
    normalizer_probability_provider_retries = _int_env(
        env_map,
        "AI4MATH_NORMALIZER_PROBABILITY_PROVIDER_RETRIES",
        default=0,
        minimum=0,
    )
    if normalizer_probability_provider_retries > MAX_LLM_PROVIDER_RETRIES:
        raise ConfigurationError(
            "AI4MATH_NORMALIZER_PROBABILITY_PROVIDER_RETRIES must be at most "
            f"{MAX_LLM_PROVIDER_RETRIES}"
        )
    normalizer_probability_bad_response_retries = _int_env(
        env_map,
        "AI4MATH_NORMALIZER_PROBABILITY_BAD_RESPONSE_RETRIES",
        default=0,
        minimum=0,
    )
    if normalizer_probability_bad_response_retries > MAX_LLM_BAD_RESPONSE_RETRIES:
        raise ConfigurationError(
            "AI4MATH_NORMALIZER_PROBABILITY_BAD_RESPONSE_RETRIES must be at most "
            f"{MAX_LLM_BAD_RESPONSE_RETRIES}"
        )
    llm_retry_backoff_seconds = _float_env(
        env_map,
        "AI4MATH_LLM_RETRY_BACKOFF_SECONDS",
        default=0.1,
        minimum=0.0,
    )
    lean_timeout_seconds = _float_env(
        env_map,
        "AI4MATH_LEAN_TIMEOUT_SECONDS",
        default=30.0,
        minimum=0.001,
    )
    lean_project_dir = _optional_existing_directory(
        env_map.get("AI4MATH_LEAN_PROJECT_DIR"),
        "AI4MATH_LEAN_PROJECT_DIR",
    )
    lean_checker_backend = _choice_env(
        env_map,
        "AI4MATH_LEAN_CHECKER_BACKEND",
        default="subprocess",
        choices=SUPPORTED_LEAN_CHECKER_BACKENDS,
    )
    lean_import_strategy = _choice_env(
        env_map,
        LEAN_IMPORT_STRATEGY_ENV,
        default=DEFAULT_LEAN_IMPORT_STRATEGY,
        choices=set(SUPPORTED_LEAN_IMPORT_STRATEGIES),
    )
    lean_checker_fast_path_enabled = _bool_env(
        env_map,
        "AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED",
        default=True,
    )
    lean_checker_fast_path_fallback_enabled = _bool_env(
        env_map,
        "AI4MATH_LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED",
        default=True,
    )
    lean_full_mathlib_fallback_timeout_seconds = _float_env(
        env_map,
        "AI4MATH_LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS",
        default=120.0,
        minimum=0.0,
    )
    lean_worker_command = _optional_str(env_map.get("AI4MATH_LEAN_WORKER_COMMAND"))
    lean_worker_startup_timeout_seconds = _float_env(
        env_map,
        "AI4MATH_LEAN_WORKER_STARTUP_TIMEOUT_SECONDS",
        default=30.0,
        minimum=0.001,
    )
    lean_worker_max_checks = _int_env(
        env_map,
        "AI4MATH_LEAN_WORKER_MAX_CHECKS",
        default=100,
        minimum=1,
    )
    database_url = _optional_str(env_map.get("AI4MATH_DATABASE_URL")) or "sqlite:///./ai4math.db"
    enable_external_retrieval = _bool_env(
        env_map,
        "AI4MATH_ENABLE_EXTERNAL_RETRIEVAL",
        default=False,
    )
    retrieval_timeout_seconds = _float_env(
        env_map,
        "AI4MATH_RETRIEVAL_TIMEOUT_SECONDS",
        default=5.0,
        minimum=0.001,
    )
    external_retrieval_max_top_k = _int_env(
        env_map,
        "AI4MATH_EXTERNAL_RETRIEVAL_MAX_TOP_K",
        default=20,
        minimum=1,
    )
    external_retrieval_max_top_k = min(
        external_retrieval_max_top_k,
        MAX_EXTERNAL_RETRIEVAL_TOP_K,
    )
    external_retrieval_top_k = _int_env(
        env_map,
        "AI4MATH_EXTERNAL_RETRIEVAL_TOP_K",
        default=5,
        minimum=0,
    )
    external_retrieval_top_k = min(
        external_retrieval_top_k,
        external_retrieval_max_top_k,
    )
    loogle_base_url = (
        _optional_str(env_map.get("AI4MATH_LOOGLE_BASE_URL"))
        or "https://loogle.lean-lang.org/json"
    )
    require_api_key = _bool_env(
        env_map,
        "AI4MATH_REQUIRE_API_KEY",
        default=False,
    )
    product_api_keys = _api_keys_env(env_map.get("AI4MATH_API_KEYS"))
    if require_api_key and not product_api_keys:
        raise ConfigurationError(
            "AI4MATH_REQUIRE_API_KEY=true requires AI4MATH_API_KEYS to include "
            "at least one product API key"
        )
    rate_limit_enabled = _bool_env(
        env_map,
        "AI4MATH_RATE_LIMIT_ENABLED",
        default=False,
    )
    rate_limit_backend = _choice_env(
        env_map,
        "AI4MATH_RATE_LIMIT_BACKEND",
        default="memory",
        choices=SUPPORTED_RATE_LIMIT_BACKENDS,
    )
    rate_limit_requests_per_minute = _int_env(
        env_map,
        "AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE",
        default=30,
        minimum=1,
    )
    redis_url = _optional_str(env_map.get("AI4MATH_REDIS_URL"))
    rate_limit_key_prefix = (
        _optional_str(env_map.get("AI4MATH_RATE_LIMIT_KEY_PREFIX"))
        or "ai4math:rate-limit"
    )
    rate_limit_burst = _int_env(
        env_map,
        "AI4MATH_RATE_LIMIT_BURST",
        default=30,
        minimum=1,
    )
    async_formalize_enabled = _bool_env(
        env_map,
        "AI4MATH_ASYNC_FORMALIZE_ENABLED",
        default=True,
    )
    formalize_max_concurrent = _int_env(
        env_map,
        "AI4MATH_FORMALIZE_MAX_CONCURRENT",
        default=2,
        minimum=1,
    )
    formalize_queue_max_size = _int_env(
        env_map,
        "AI4MATH_FORMALIZE_QUEUE_MAX_SIZE",
        default=2,
        minimum=1,
    )
    formalize_queue_lease_seconds = _float_env(
        env_map,
        "AI4MATH_FORMALIZE_QUEUE_LEASE_SECONDS",
        default=1200.0,
        minimum=0.001,
    )
    formalize_queue_lease_heartbeat_seconds = _optional_float_env(
        env_map,
        "AI4MATH_FORMALIZE_QUEUE_LEASE_HEARTBEAT_SECONDS",
        minimum=0.001,
    )
    formalize_queue_poll_seconds = _float_env(
        env_map,
        "AI4MATH_FORMALIZE_QUEUE_POLL_SECONDS",
        default=1.0,
        minimum=0.001,
    )
    log_level = _log_level_env(env_map)
    structured_logs = _bool_env(
        env_map,
        "AI4MATH_STRUCTURED_LOGS",
        default=True,
    )
    log_include_input_preview = _bool_env(
        env_map,
        "AI4MATH_LOG_INCLUDE_INPUT_PREVIEW",
        default=False,
    )

    return AppSettings(
        llm_provider=llm_provider,
        openai_api_key=openai_api_key,
        openai_model=openai_model,
        openai_base_url=openai_base_url,
        openai_org_id=openai_org_id,
        openai_project_id=openai_project_id,
        llm_temperature=llm_temperature,
        llm_timeout_seconds=llm_timeout_seconds,
        llm_bad_response_retries=llm_bad_response_retries,
        llm_provider_retries=llm_provider_retries,
        normalizer_provider_retries=normalizer_provider_retries,
        normalizer_bad_response_retries=normalizer_bad_response_retries,
        normalizer_probability_provider_retries=(
            normalizer_probability_provider_retries
        ),
        normalizer_probability_bad_response_retries=(
            normalizer_probability_bad_response_retries
        ),
        llm_retry_backoff_seconds=llm_retry_backoff_seconds,
        lean_project_dir=lean_project_dir,
        lean_timeout_seconds=lean_timeout_seconds,
        lean_checker_backend=lean_checker_backend,
        lean_import_strategy=lean_import_strategy,
        lean_checker_fast_path_enabled=lean_checker_fast_path_enabled,
        lean_checker_fast_path_fallback_enabled=(
            lean_checker_fast_path_fallback_enabled
        ),
        lean_full_mathlib_fallback_timeout_seconds=(
            lean_full_mathlib_fallback_timeout_seconds
        ),
        lean_worker_command=lean_worker_command,
        lean_worker_startup_timeout_seconds=lean_worker_startup_timeout_seconds,
        lean_worker_max_checks=lean_worker_max_checks,
        database_url=database_url,
        enable_external_retrieval=enable_external_retrieval,
        retrieval_timeout_seconds=retrieval_timeout_seconds,
        external_retrieval_top_k=external_retrieval_top_k,
        external_retrieval_max_top_k=external_retrieval_max_top_k,
        loogle_base_url=loogle_base_url,
        require_api_key=require_api_key,
        product_api_keys=product_api_keys,
        rate_limit_enabled=rate_limit_enabled,
        rate_limit_backend=rate_limit_backend,
        rate_limit_requests_per_minute=rate_limit_requests_per_minute,
        rate_limit_burst=rate_limit_burst,
        redis_url=redis_url,
        rate_limit_key_prefix=rate_limit_key_prefix,
        async_formalize_enabled=async_formalize_enabled,
        formalize_max_concurrent=formalize_max_concurrent,
        formalize_queue_max_size=formalize_queue_max_size,
        formalize_queue_lease_seconds=formalize_queue_lease_seconds,
        formalize_queue_lease_heartbeat_seconds=(
            formalize_queue_lease_heartbeat_seconds
        ),
        formalize_queue_poll_seconds=formalize_queue_poll_seconds,
        log_level=log_level,
        structured_logs=structured_logs,
        log_include_input_preview=log_include_input_preview,
    )


def _optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _optional_url(value: str | None) -> str | None:
    normalized = _optional_str(value)
    if normalized is None:
        return None

    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConfigurationError(
            "AI4MATH_OPENAI_BASE_URL must be an absolute http(s) URL"
        )
    return normalized


def _optional_existing_directory(value: str | None, name: str) -> str | None:
    normalized = _optional_str(value)
    if normalized is None:
        return None

    path = Path(os.path.expandvars(normalized)).expanduser()
    if not path.exists():
        raise ConfigurationError(f"{name} must point to an existing directory, got {path}")
    if not path.is_dir():
        raise ConfigurationError(f"{name} must point to a directory, got {path}")
    return str(path)


def _api_keys_env(value: str | None) -> tuple[str, ...]:
    if value is None:
        return ()
    return _normalize_api_keys(value.split(","))


def _normalize_api_keys(values: object) -> tuple[str, ...]:
    if isinstance(values, str):
        raw_values = values.split(",")
    else:
        raw_values = values  # type: ignore[assignment]
    return tuple(str(key).strip() for key in raw_values if str(key).strip())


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


def _optional_float_env(
    env: Mapping[str, str],
    name: str,
    *,
    minimum: float,
) -> float | None:
    raw_value = env.get(name)
    if raw_value is None or not raw_value.strip():
        return None

    try:
        value = float(raw_value)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number, got {raw_value!r}") from exc

    if value < minimum:
        raise ConfigurationError(f"{name} must be at least {minimum}, got {value}")
    return value


def _int_env(
    env: Mapping[str, str],
    name: str,
    *,
    default: int,
    minimum: int,
) -> int:
    raw_value = env.get(name)
    if raw_value is None or not raw_value.strip():
        return default

    try:
        value = int(raw_value)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer, got {raw_value!r}") from exc

    if value < minimum:
        raise ConfigurationError(f"{name} must be at least {minimum}, got {value}")
    return value


def _validate_retry_count(value: int, *, env_name: str, maximum: int) -> None:
    if value < 0:
        raise ConfigurationError(f"{env_name} must be at least 0")
    if value > maximum:
        raise ConfigurationError(f"{env_name} must be at most {maximum}")


def _bool_env(
    env: Mapping[str, str],
    name: str,
    *,
    default: bool,
) -> bool:
    raw_value = env.get(name)
    if raw_value is None or not raw_value.strip():
        return default

    normalized = raw_value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(
        f"{name} must be a boolean value like true/false, got {raw_value!r}"
    )


def _choice_env(
    env: Mapping[str, str],
    name: str,
    *,
    default: str,
    choices: set[str],
) -> str:
    raw_value = env.get(name)
    if raw_value is None or not raw_value.strip():
        return default

    normalized = raw_value.strip().lower()
    if normalized not in choices:
        raise ConfigurationError(
            f"{name} must be one of {sorted(choices)}, got {normalized!r}"
        )
    return normalized


def _log_level_env(env: Mapping[str, str]) -> str:
    raw_value = env.get("AI4MATH_LOG_LEVEL")
    if raw_value is None or not raw_value.strip():
        return "INFO"

    normalized = raw_value.strip().upper()
    if normalized not in SUPPORTED_LOG_LEVELS:
        raise ConfigurationError(
            "AI4MATH_LOG_LEVEL must be one of "
            f"{sorted(SUPPORTED_LOG_LEVELS)}, got {normalized!r}"
        )
    return normalized
