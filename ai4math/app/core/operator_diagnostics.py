"""Operator-only local diagnostics for deployment and restore readiness.

This module is not imported by FastAPI startup and is not wired to any HTTP
route. It prints a redacted JSON summary for local operator use.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url
from sqlalchemy import inspect, text
from app.core.config import AppSettings, load_settings
from app.core.observability import REDACTED, redact
from app.db.repositories import (
    FORMALIZE_QUEUE_OPEN_STATES,
    SqlAlchemyFormalizationRepository,
)
from app.db.session import create_database_engine, create_session_factory


DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_TABLES = {
    "formalization_tasks",
    "formalize_queue_jobs",
    "normalized_intents",
    "retrieved_candidates",
    "lean_candidates",
    "validation_runs",
    "human_reviews",
    "accepted_formalizations",
}
FORBIDDEN_ENV_FILE_NAMES = {".env.local", ".env.production"}
SECRET_PROBE = {
    "OPENAI_API_KEY": "sk-diagnosticsecret123456",
    "AI4MATH_API_KEYS": "diagnostic-product-secret",
    "authorization": "Bearer diagnostic-token-value",
    "redis_url": "redis://default:diagnostic-password@redis.example:6379/0",
}
DB_URL_PATTERN = re.compile(
    r"(?i)\b(?:sqlite|postgresql(?:\+[A-Za-z0-9_]+)?|postgres)://[^\s'\",)]+"
)

JsonDict = dict[str, Any]


class OperatorDiagnosticsError(RuntimeError):
    """Raised when diagnostics cannot be assembled safely."""


@dataclass(frozen=True)
class DiagnosticsResult:
    payload: JsonDict
    exit_code: int


def run_operator_diagnostics(
    *,
    settings: AppSettings | None = None,
    repo_root: Path | None = None,
    sqlite_backup_path: Path | None = None,
    fail_on_stale: bool = False,
) -> DiagnosticsResult:
    """Return a redacted operator diagnostics payload and intended exit code."""

    resolved_settings = settings or load_operator_settings()
    resolved_repo_root = (repo_root or DEFAULT_REPO_ROOT).resolve()
    generated_at = datetime.now(timezone.utc)
    checks: JsonDict = {}
    warnings: list[JsonDict] = []
    errors: list[JsonDict] = []

    checks["config"] = safe_config_summary(resolved_settings)
    checks["observability"] = observability_summary(resolved_settings)
    checks["redaction"] = redaction_sanity_check()

    db_result = db_connectivity_and_schema_check(resolved_settings.database_url)
    checks["database"] = db_result
    _extend_problems(db_result, warnings=warnings, errors=errors)

    alembic_result = alembic_status_check(
        resolved_settings.database_url,
        repo_root=resolved_repo_root,
    )
    checks["alembic"] = alembic_result
    _extend_problems(alembic_result, warnings=warnings, errors=errors)

    queue_result = queue_status_check(resolved_settings.database_url)
    checks["queue"] = queue_result
    _extend_problems(queue_result, warnings=warnings, errors=errors)
    stale_count = int(queue_result.get("summary", {}).get("stale_running_count") or 0)
    if stale_count > 0:
        stale_warning = {
            "check": "queue",
            "message": f"{stale_count} stale RUNNING queue job(s) detected",
        }
        warnings.append(stale_warning)
        if fail_on_stale:
            errors.append({**stale_warning, "fail_on_stale": True})

    if sqlite_backup_path is not None:
        restore_result = verify_sqlite_backup_restore_readiness(
            sqlite_backup_path,
            repo_root=resolved_repo_root,
        )
        checks["sqlite_restore_readiness"] = restore_result
        _extend_problems(restore_result, warnings=warnings, errors=errors)

    ok = not errors
    payload = {
        "operation": "operator_diagnostics",
        "generated_at": generated_at,
        "ok": ok,
        "read_only": True,
        "checks": checks,
        "warnings": warnings,
        "errors": errors,
    }
    return DiagnosticsResult(payload=redact(payload), exit_code=0 if ok else 1)


def safe_config_summary(settings: AppSettings) -> JsonDict:
    return {
        "database_kind": database_kind(settings.database_url),
        "async_formalize_enabled": settings.async_formalize_enabled,
        "formalize_max_concurrent": settings.formalize_max_concurrent,
        "formalize_queue_max_size": settings.formalize_queue_max_size,
        "formalize_queue_lease_seconds": settings.formalize_queue_lease_seconds,
        "formalize_queue_lease_heartbeat_seconds": (
            settings.formalize_queue_lease_heartbeat_seconds
        ),
        "rate_limit_enabled": settings.rate_limit_enabled,
        "rate_limit_backend": settings.rate_limit_backend,
        "rate_limit_requests_per_minute": settings.rate_limit_requests_per_minute,
        "rate_limit_burst": settings.rate_limit_burst,
        "redis_configured": bool(settings.redis_url),
        "product_auth_required": settings.require_api_key,
        "product_key_count": len(settings.product_api_keys),
        "external_retrieval_enabled": settings.enable_external_retrieval,
        "llm_provider": settings.llm_provider,
        "llm_bad_response_retries": settings.llm_bad_response_retries,
        "lean_checker_backend": settings.lean_checker_backend,
        "lean_import_strategy": settings.lean_import_strategy,
        "lean_checker_fast_path_enabled": settings.lean_checker_fast_path_enabled,
        "lean_fast_path_enabled": settings.lean_checker_fast_path_enabled,
        "lean_checker_fast_path_fallback_enabled": (
            settings.lean_checker_fast_path_fallback_enabled
        ),
    }


def observability_summary(settings: AppSettings) -> JsonDict:
    return {
        "log_level": settings.log_level,
        "structured_logs": settings.structured_logs,
        "log_include_input_preview": settings.log_include_input_preview,
    }


def redaction_sanity_check() -> JsonDict:
    redacted = redact(SECRET_PROBE)
    as_text = json.dumps(redacted, default=_json_default, sort_keys=True)
    leaked = any(str(value) in as_text for value in SECRET_PROBE.values())
    return {
        "ok": not leaked
        and redacted.get("OPENAI_API_KEY") == REDACTED
        and redacted.get("AI4MATH_API_KEYS") == REDACTED,
        "sensitive_values_redacted": not leaked,
    }


def db_connectivity_and_schema_check(database_url: str) -> JsonDict:
    missing_sqlite = _missing_sqlite_database(database_url)
    if missing_sqlite is not None:
        return missing_sqlite
    engine = create_database_engine(database_url)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            inspector = inspect(connection)
            tables = set(inspector.get_table_names())
    except Exception as exc:
        return {
            "ok": False,
            "database_kind": database_kind(database_url),
            "connectivity": False,
            "error": _safe_error(exc),
        }
    finally:
        engine.dispose()

    missing_tables = sorted(CORE_TABLES - tables)
    return {
        "ok": not missing_tables,
        "database_kind": database_kind(database_url),
        "connectivity": True,
        "core_schema_ok": not missing_tables,
        "missing_core_tables": missing_tables,
        "table_count": len(tables),
    }


def alembic_status_check(database_url: str, *, repo_root: Path) -> JsonDict:
    missing_sqlite = _missing_sqlite_database(database_url)
    if missing_sqlite is not None:
        return {
            "ok": False,
            "heads": [],
            "current": [],
            "error": missing_sqlite["error"],
        }
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        config = Config(str(repo_root / "alembic.ini"))
        config.set_main_option(
            "script_location",
            str(repo_root / "app/db/migrations/alembic"),
        )
        config.set_main_option("sqlalchemy.url", database_url)
        heads = sorted(ScriptDirectory.from_config(config).get_heads())
    except Exception as exc:
        return {
            "ok": False,
            "heads": [],
            "current": [],
            "error": _safe_error(exc),
        }

    engine = create_database_engine(database_url)
    try:
        with engine.connect() as connection:
            current = [
                str(row[0])
                for row in connection.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).fetchall()
            ]
    except Exception as exc:
        return {
            "ok": False,
            "heads": heads,
            "current": [],
            "error": _safe_error(exc),
        }
    finally:
        engine.dispose()

    current_sorted = sorted(current)
    return {
        "ok": bool(heads)
        and bool(current_sorted)
        and set(current_sorted).issubset(set(heads)),
        "heads": heads,
        "current": current_sorted,
        "at_head": bool(heads) and set(current_sorted) == set(heads),
    }


def queue_status_check(database_url: str) -> JsonDict:
    missing_sqlite = _missing_sqlite_database(database_url)
    if missing_sqlite is not None:
        return {
            "ok": False,
            "summary": {},
            "stale_running_count": None,
            "error": missing_sqlite["error"],
        }
    engine = create_database_engine(database_url)
    try:
        repository = SqlAlchemyFormalizationRepository(create_session_factory(engine))
        summary = dict(repository.summarize_formalize_queue_jobs())
        return {
            "ok": True,
            "summary": summary,
            "open_states": sorted(FORMALIZE_QUEUE_OPEN_STATES),
            "stale_running_count": summary.get("stale_running_count", 0),
        }
    except Exception as exc:
        return {
            "ok": False,
            "summary": {},
            "stale_running_count": None,
            "error": _safe_error(exc),
        }
    finally:
        engine.dispose()


def verify_sqlite_backup_restore_readiness(
    backup_path: Path | str,
    *,
    repo_root: Path | None = None,
) -> JsonDict:
    """Verify an explicitly provided SQLite backup by copying it to temp."""

    source = Path(backup_path)
    if _is_forbidden_env_file_path(source):
        return {
            "ok": False,
            "backup_path_status": "forbidden_env_file",
            "error": f"refusing to read {source.name}",
        }
    if not source.exists():
        return {
            "ok": False,
            "backup_path_status": "missing",
            "error": "backup path does not exist",
        }
    if source.is_dir():
        return {
            "ok": False,
            "backup_path_status": "directory",
            "error": "backup path is a directory",
        }

    source_stat_before = source.stat()
    with tempfile.TemporaryDirectory(prefix="ai4math-restore-check-") as tmp_dir:
        copied_path = Path(tmp_dir) / "restore-check.sqlite3"
        shutil.copy2(source, copied_path)
        integrity = sqlite_integrity_check(copied_path)
        schema = sqlite_schema_smoke(copied_path)
        alembic = alembic_status_check(
            f"sqlite:///{copied_path}",
            repo_root=(repo_root or DEFAULT_REPO_ROOT).resolve(),
        )

    source_stat_after = source.stat()
    source_unchanged = (
        source_stat_before.st_size == source_stat_after.st_size
        and source_stat_before.st_mtime_ns == source_stat_after.st_mtime_ns
    )
    schema_or_alembic_ok = bool(schema.get("ok") or alembic.get("ok"))
    ok = bool(source_unchanged and integrity.get("ok") and schema_or_alembic_ok)
    return {
        "ok": ok,
        "backup_path_status": "file",
        "copied_to_temp": True,
        "source_unchanged": source_unchanged,
        "schema_or_alembic_ok": schema_or_alembic_ok,
        "sqlite_integrity": integrity,
        "schema": schema,
        "alembic": alembic,
    }


def sqlite_integrity_check(sqlite_path: Path) -> JsonDict:
    cli_result = _sqlite_integrity_check_cli(sqlite_path)
    if cli_result is not None:
        return cli_result
    return _sqlite_integrity_check_python(sqlite_path)


def sqlite_schema_smoke(sqlite_path: Path) -> JsonDict:
    try:
        with sqlite3.connect(str(sqlite_path)) as connection:
            rows = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
    except sqlite3.Error as exc:
        return {"ok": False, "error": _safe_error(exc)}
    tables = {str(row[0]) for row in rows}
    missing_tables = sorted(CORE_TABLES - tables)
    return {
        "ok": not missing_tables,
        "missing_core_tables": missing_tables,
        "table_count": len(tables),
    }


def database_kind(database_url: str) -> str:
    scheme = urlsplit(database_url).scheme.lower()
    if scheme.startswith("sqlite"):
        return "sqlite"
    if scheme.startswith("postgresql") or scheme.startswith("postgres"):
        return "postgresql"
    return "other"


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    try:
        settings = load_operator_settings(database_url=args.database_url)
        result = run_operator_diagnostics(
            settings=settings,
            repo_root=args.repo_root,
            sqlite_backup_path=args.sqlite_backup,
            fail_on_stale=args.fail_on_stale,
        )
    except Exception as exc:
        payload = {
            "operation": "operator_diagnostics",
            "ok": False,
            "errors": [{"check": "startup", "message": _safe_error(exc)}],
        }
        print(json.dumps(redact(payload), default=_json_default, sort_keys=True))
        return 1

    print(json.dumps(result.payload, default=_json_default, indent=2, sort_keys=True))
    return result.exit_code


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run operator-only local diagnostics. No public endpoint is created."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=DEFAULT_REPO_ROOT,
        help="Repository root containing alembic.ini.",
    )
    parser.add_argument(
        "--sqlite-backup",
        type=Path,
        default=None,
        help="Explicit SQLite backup path to verify by copying to a temp dir.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help=(
            "Database URL for diagnostics. Defaults to AI4MATH_DATABASE_URL "
            "from the process environment or the app default; it is never "
            "printed."
        ),
    )
    parser.add_argument(
        "--fail-on-stale",
        action="store_true",
        help="Return nonzero when stale RUNNING queue jobs are found.",
    )
    return parser


def load_operator_settings(
    *,
    env: Mapping[str, str] | None = None,
    database_url: str | None = None,
) -> AppSettings:
    """Load only diagnostics-safe settings from process env.

    This intentionally does not read raw provider keys, product API keys, or
    Redis URLs. Presence-only placeholders satisfy config validation when an
    operator has configured those features.
    """

    env_map = os.environ if env is None else env
    allowed_names = {
        "AI4MATH_LLM_PROVIDER",
        "AI4MATH_ENABLE_EXTERNAL_RETRIEVAL",
        "AI4MATH_LLM_BAD_RESPONSE_RETRIES",
        "AI4MATH_LEAN_IMPORT_STRATEGY",
        "AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED",
        "AI4MATH_LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED",
        "AI4MATH_RATE_LIMIT_ENABLED",
        "AI4MATH_RATE_LIMIT_BACKEND",
        "AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE",
        "AI4MATH_RATE_LIMIT_BURST",
        "AI4MATH_REQUIRE_API_KEY",
        "AI4MATH_ASYNC_FORMALIZE_ENABLED",
        "AI4MATH_FORMALIZE_MAX_CONCURRENT",
        "AI4MATH_FORMALIZE_QUEUE_MAX_SIZE",
        "AI4MATH_FORMALIZE_QUEUE_LEASE_SECONDS",
        "AI4MATH_FORMALIZE_QUEUE_LEASE_HEARTBEAT_SECONDS",
        "AI4MATH_FORMALIZE_QUEUE_POLL_SECONDS",
        "AI4MATH_LOG_LEVEL",
        "AI4MATH_STRUCTURED_LOGS",
        "AI4MATH_LOG_INCLUDE_INPUT_PREVIEW",
    }
    safe_env = {
        name: env_map[name]
        for name in allowed_names
        if name in env_map and env_map[name].strip()
    }
    if database_url is not None:
        safe_env["AI4MATH_DATABASE_URL"] = database_url
    elif "AI4MATH_DATABASE_URL" in env_map and env_map["AI4MATH_DATABASE_URL"].strip():
        safe_env["AI4MATH_DATABASE_URL"] = env_map["AI4MATH_DATABASE_URL"]

    if safe_env.get("AI4MATH_REQUIRE_API_KEY", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    } and "AI4MATH_API_KEYS" in env_map:
        safe_env["AI4MATH_API_KEYS"] = "configured-placeholder"

    if safe_env.get("AI4MATH_RATE_LIMIT_BACKEND", "").strip().lower() == "redis":
        if "AI4MATH_REDIS_URL" in env_map:
            safe_env["AI4MATH_REDIS_URL"] = "redis://configured"

    return load_settings(safe_env)


def _sqlite_integrity_check_cli(sqlite_path: Path) -> JsonDict | None:
    sqlite3_bin = shutil.which("sqlite3")
    if sqlite3_bin is None:
        return None
    completed = subprocess.run(
        [sqlite3_bin, str(sqlite_path), "PRAGMA integrity_check;"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
    )
    output = completed.stdout.strip()
    ok = completed.returncode == 0 and output == "ok"
    return {
        "ok": ok,
        "method": "sqlite3-cli",
        "result": output or "no output",
        "error": completed.stderr.strip() if completed.returncode != 0 else None,
    }


def _sqlite_integrity_check_python(sqlite_path: Path) -> JsonDict:
    try:
        with sqlite3.connect(str(sqlite_path)) as connection:
            rows = connection.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.Error as exc:
        return {
            "ok": False,
            "method": "python-sqlite3",
            "error": _safe_error(exc),
        }
    results = [str(row[0]) for row in rows]
    return {
        "ok": results == ["ok"],
        "method": "python-sqlite3",
        "result": results,
    }


def _missing_sqlite_database(database_url: str) -> JsonDict | None:
    if database_kind(database_url) != "sqlite":
        return None
    try:
        url = make_url(database_url)
    except Exception as exc:
        return {
            "ok": False,
            "database_kind": "sqlite",
            "connectivity": False,
            "error": _safe_error(exc),
        }
    database = url.database
    if database in {None, "", ":memory:"}:
        return None
    path = Path(database).expanduser()
    if _is_forbidden_env_file_path(path):
        return {
            "ok": False,
            "database_kind": "sqlite",
            "connectivity": False,
            "error": f"refusing to read {path.name} as a SQLite database",
        }
    if not path.is_absolute():
        path = Path.cwd() / path
    if path.exists():
        return None
    return {
        "ok": False,
        "database_kind": "sqlite",
        "connectivity": False,
        "error": "SQLite database file does not exist; refusing to create it",
    }


def _is_forbidden_env_file_path(path: Path) -> bool:
    return path.name in FORBIDDEN_ENV_FILE_NAMES


def _extend_problems(
    result: Mapping[str, Any],
    *,
    warnings: list[JsonDict],
    errors: list[JsonDict],
) -> None:
    if result.get("ok"):
        return
    target = errors
    target.append(
        {
            "check": result.get("operation") or result.get("check") or "diagnostic",
            "message": str(result.get("error") or "check failed"),
        }
    )


def _safe_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    text = DB_URL_PATTERN.sub("[REDACTED_DB_URL]", text)
    return str(redact(text))


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
