"""Offline deployment-readiness preflight checks for P4E.

This module is intentionally not imported by application startup. It is an
operator-run helper that checks local Python/import/Alembic wiring without
reading env files, connecting to production services, or invoking Lean/LLMs.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import io
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(DEFAULT_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(DEFAULT_REPO_ROOT))

from app.core.observability import REDACTED, redact


FORBIDDEN_ENV_FILE_NAMES = {".env.local", ".env.production"}
SECRET_ENV_NAMES = (
    "OPENAI_API_KEY",
    "AI4MATH_API_KEYS",
    "AI4MATH_REDIS_URL",
    "AI4MATH_OPENAI_BASE_URL",
)
IMPORT_CHECKS = (
    ("fastapi", "FastAPI"),
    ("app.core.config", "app config"),
    ("app.db.session", "DB session"),
    ("alembic.command", "Alembic command"),
    ("app.core.formalize_queue", "queue"),
    ("app.core.formalize_queue_admin", "queue-admin"),
    ("app.core.operator_diagnostics", "operator-diagnostics"),
    ("app.api.rate_limit", "rate limit"),
    ("app.core.observability", "observability"),
)
CORE_TABLES = {
    "formalization_tasks",
    "formalize_queue_jobs",
    "normalized_intents",
    "retrieved_candidates",
    "lean_candidates",
    "validation_runs",
    "human_reviews",
    "accepted_formalizations",
    "alembic_version",
}


class PreflightError(RuntimeError):
    """Raised when the offline preflight cannot safely complete."""


@dataclass(frozen=True)
class CheckResult:
    label: str
    ok: bool
    message: str


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = parse_args(argv)
        repo_root = args.repo_root.resolve()
        results = run_preflight(
            repo_root,
            env=os.environ,
            run_targeted_unittest=args.run_targeted_unittest,
        )
    except PreflightError as exc:
        print(f"preflight: failed: {redact(str(exc))}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(
            f"preflight: failed unexpectedly: {type(exc).__name__}: {redact(str(exc))}",
            file=sys.stderr,
        )
        return 1

    failed = [result for result in results if not result.ok]
    for result in results:
        stream = sys.stdout if result.ok else sys.stderr
        status = "ok" if result.ok else "failed"
        print(f"{result.label}: {status}: {redact(result.message)}", file=stream)

    if failed:
        print("preflight: failed", file=sys.stderr)
        return 1
    print("preflight: ok")
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run offline P4E deployment-readiness checks without reading env "
            "files or contacting live providers."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=DEFAULT_REPO_ROOT,
        help="Repository root. Defaults to the parent of deploy/.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Rejected by design; preflight never reads env files.",
    )
    parser.add_argument(
        "--run-targeted-unittest",
        action="store_true",
        help="Also run a narrow offline unittest smoke for migration tests.",
    )
    args = parser.parse_args(argv)
    reject_env_file_arg(args.env_file)
    return args


def run_preflight(
    repo_root: Path,
    *,
    env: Mapping[str, str],
    run_targeted_unittest: bool = False,
) -> list[CheckResult]:
    if not repo_root.exists():
        raise PreflightError(f"repo root does not exist: {repo_root}")
    if not (repo_root / "alembic.ini").is_file():
        raise PreflightError(f"alembic.ini not found under repo root: {repo_root}")

    results: list[CheckResult] = []
    results.append(check_python_runtime())
    results.append(check_no_env_file_loaded())
    results.extend(check_env_presence(env))
    results.extend(check_imports())
    results.extend(check_offline_settings())
    results.extend(check_alembic_sqlite_smoke(repo_root))
    if run_targeted_unittest:
        results.append(run_targeted_unittest_smoke(repo_root))
    return results


def reject_env_file_arg(env_file: Path | None) -> None:
    if env_file is None:
        return
    if env_file.name in FORBIDDEN_ENV_FILE_NAMES:
        raise PreflightError(f"refusing to read {env_file.name}")
    raise PreflightError("preflight does not accept env files; pass process env only")


def check_python_runtime() -> CheckResult:
    executable = Path(sys.executable)
    venv = os.environ.get("VIRTUAL_ENV")
    venv_note = "venv-present" if venv else "venv-not-detected"
    return CheckResult(
        "python",
        True,
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro} "
        f"at {executable.name}; {venv_note}",
    )


def check_no_env_file_loaded() -> CheckResult:
    return CheckResult(
        "env-files",
        True,
        ".env.local and .env.production are not read by this preflight",
    )


def check_env_presence(env: Mapping[str, str]) -> list[CheckResult]:
    results: list[CheckResult] = []
    for name in SECRET_ENV_NAMES:
        status = "present" if bool(env.get(name)) else "missing"
        results.append(CheckResult(f"env:{name}", True, status))
    return results


def check_imports() -> list[CheckResult]:
    results: list[CheckResult] = []
    for module_name, label in IMPORT_CHECKS:
        try:
            importlib.import_module(module_name)
        except Exception as exc:
            results.append(
                CheckResult(
                    f"import:{label}",
                    False,
                    f"{type(exc).__name__}: {exc}",
                )
            )
        else:
            results.append(CheckResult(f"import:{label}", True, module_name))
    return results


def check_offline_settings() -> list[CheckResult]:
    from app.api.rate_limit import create_rate_limiter
    from app.core.config import AppSettings, load_settings
    from app.core.formalize_queue import FormalizeQueueConfig
    from app.core.observability import ObservabilityConfig, configure_observability
    from app.db.session import create_database_engine, create_session_factory

    results: list[CheckResult] = []
    safe_env = {
        "AI4MATH_LLM_PROVIDER": "mock",
        "AI4MATH_ENABLE_EXTERNAL_RETRIEVAL": "false",
        "AI4MATH_RATE_LIMIT_ENABLED": "true",
        "AI4MATH_RATE_LIMIT_BACKEND": "memory",
        "AI4MATH_REQUIRE_API_KEY": "false",
        "AI4MATH_DATABASE_URL": "sqlite:///:memory:",
        "AI4MATH_ASYNC_FORMALIZE_ENABLED": "true",
        "AI4MATH_STRUCTURED_LOGS": "true",
    }
    settings = load_settings(safe_env)
    results.append(CheckResult("settings", True, "offline mock settings load"))

    engine = create_database_engine("sqlite:///:memory:")
    create_session_factory(engine)
    results.append(CheckResult("db-session", True, "in-memory SQLite engine/session"))

    queue_config = FormalizeQueueConfig(
        max_concurrent=1,
        queue_max_size=2,
        lease_seconds=30,
        lease_heartbeat_seconds=5,
    )
    results.append(
        CheckResult(
            "queue-config",
            queue_config.lease_heartbeat_seconds == 5,
            "single-process DB queue config with heartbeat",
        )
    )

    limiter = create_rate_limiter(settings)
    results.append(
        CheckResult(
            "rate-limit",
            limiter is not None,
            "memory backend created without Redis",
        )
    )

    configure_observability(ObservabilityConfig(log_level="INFO", structured_logs=True))
    redacted = redact(
        {
            "OPENAI_API_KEY": "sk-preflightsecret123456",
            "redis_url": "redis://default:password@redis.example:6379/0",
        }
    )
    if redacted.get("OPENAI_API_KEY") != REDACTED or "password" in str(redacted):
        results.append(CheckResult("observability", False, "redaction check failed"))
    else:
        results.append(CheckResult("observability", True, "structured logs/redaction"))

    AppSettings()
    results.append(CheckResult("app-settings-defaults", True, "constructible"))
    return results


def check_alembic_sqlite_smoke(repo_root: Path) -> list[CheckResult]:
    from alembic import command
    from alembic.script import ScriptDirectory
    from sqlalchemy import inspect

    results: list[CheckResult] = []
    with tempfile.TemporaryDirectory(prefix="ai4math-p4e-preflight-") as tmp_dir:
        db_path = Path(tmp_dir) / "preflight.sqlite3"
        database_url = f"sqlite:///{db_path}"
        config = alembic_config(repo_root, database_url)

        with _quiet_alembic_stdout():
            command.upgrade(config, "head")

        from app.db.session import create_database_engine

        engine = create_database_engine(database_url)
        inspector = inspect(engine)
        missing_tables = CORE_TABLES - set(inspector.get_table_names())
        if missing_tables:
            results.append(
                CheckResult(
                    "alembic-upgrade-head",
                    False,
                    f"missing tables: {sorted(missing_tables)}",
                )
            )
        else:
            results.append(
                CheckResult(
                    "alembic-upgrade-head",
                    True,
                    "temporary SQLite schema reached head",
                )
            )

        with engine.connect() as connection:
            current_revisions = [
                str(row[0])
                for row in connection.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).fetchall()
            ]
        heads = list(ScriptDirectory.from_config(config).get_heads())
        current_text = ",".join(sorted(current_revisions))
        heads_text = ",".join(sorted(heads))
        results.append(
            CheckResult(
                "alembic-current",
                bool(current_revisions) and set(current_revisions).issubset(set(heads)),
                current_text or "no current revision found",
            )
        )
        results.append(
            CheckResult(
                "alembic-heads",
                bool(heads),
                heads_text or "no heads found",
            )
        )
    return results


def alembic_config(repo_root: Path, database_url: str) -> Any:
    from alembic.config import Config

    config = Config(str(repo_root / "alembic.ini"))
    config.set_main_option("script_location", str(repo_root / "app/db/migrations/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def run_targeted_unittest_smoke(repo_root: Path) -> CheckResult:
    command_line = [
        sys.executable,
        "-m",
        "unittest",
        "tests.test_database_migrations.DatabaseMigrationTests."
        "test_alembic_upgrade_head_creates_core_tables_on_sqlite",
    ]
    env = os.environ.copy()
    env.update(
        {
            "AI4MATH_LLM_PROVIDER": "mock",
            "AI4MATH_ENABLE_EXTERNAL_RETRIEVAL": "false",
            "AI4MATH_RATE_LIMIT_BACKEND": "memory",
        }
    )
    completed = subprocess.run(
        command_line,
        cwd=repo_root,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
        check=False,
    )
    if completed.returncode != 0:
        output = "\n".join([completed.stdout, completed.stderr]).strip()
        return CheckResult(
            "targeted-unittest",
            False,
            output[-2000:] or f"returncode={completed.returncode}",
        )
    return CheckResult("targeted-unittest", True, "database migration smoke passed")


@contextlib.contextmanager
def _quiet_alembic_stdout() -> Any:
    stdout_buffer = io.StringIO()
    stderr_buffer = io.StringIO()
    with contextlib.redirect_stdout(stdout_buffer), contextlib.redirect_stderr(
        stderr_buffer
    ):
        yield


if __name__ == "__main__":
    raise SystemExit(main())
