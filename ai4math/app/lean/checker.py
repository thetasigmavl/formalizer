"""Lean checker entry point for theorem candidates."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Callable, Protocol, Sequence

from app.lean.imports import (
    DEFAULT_LEAN_IMPORT_STRATEGY,
    GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
    LEAN_IMPORT_STRATEGY_ENV,
    normalize_import_strategy,
    plan_generated_imports,
    rewrite_to_generated_imports,
    rewrite_to_mathlib_import,
)
from app.lean.parser import LeanCheckStatus, classify_lean_output
from app.lean.sanitizer import SanitizationError, sanitize_lean_candidate


PROJECT_DIR = Path(__file__).resolve().parent / "project"
LEAN_PROJECT_DIR_ENV = "AI4MATH_LEAN_PROJECT_DIR"
LEAN_CHECKER_BACKEND_ENV = "AI4MATH_LEAN_CHECKER_BACKEND"
LEAN_WORKER_COMMAND_ENV = "AI4MATH_LEAN_WORKER_COMMAND"
DEFAULT_LEAN_CHECKER_BACKEND = "subprocess"
WORKER_LEAN_CHECKER_BACKEND = "worker"
SUPPORTED_LEAN_CHECKER_BACKENDS = frozenset(
    {DEFAULT_LEAN_CHECKER_BACKEND, WORKER_LEAN_CHECKER_BACKEND}
)
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_WORKER_STARTUP_TIMEOUT_SECONDS = 30.0
DEFAULT_WORKER_MAX_CHECKS = 100

CommandRunner = Callable[[Sequence[str], Path, float], subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class LeanCheckResult:
    status: LeanCheckStatus
    passed: bool
    stdout: str
    stderr: str
    command: tuple[str, ...]
    timeout_seconds: float
    returncode: int | None
    elapsed_seconds: float
    project_dir: str
    candidate_path: str | None
    sanitized_code: str | None
    message: str
    rejected_by_sanitizer: bool = False
    sanitizer_reason: str | None = None
    import_strategy: str = DEFAULT_LEAN_IMPORT_STRATEGY
    import_attempts: tuple[dict[str, object], ...] = ()
    import_fallback_used: bool = False

    @property
    def classification(self) -> str:
        return self.status.value

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["status"] = self.status.value
        data["classification"] = self.status.value
        return data


class LeanCheckerBackend(Protocol):
    """Backend contract for checking a single Lean theorem candidate."""

    name: str

    def check(self, lean_code: str) -> LeanCheckResult:
        """Return the normalized Lean check result for one candidate."""

    def close(self) -> None:
        """Release backend resources, if any."""


class SubprocessLeanCheckerBackend:
    """Check one Lean theorem candidate through `lake env lean`."""

    name = DEFAULT_LEAN_CHECKER_BACKEND

    def __init__(
        self,
        *,
        project_dir: Path | str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        runner: CommandRunner | None = None,
    ) -> None:
        self.project_dir = _resolve_project_dir(project_dir)
        _validate_project_dir(self.project_dir)
        self.timeout_seconds = timeout_seconds
        self.runner = runner or _run_subprocess

    def check(self, lean_code: str) -> LeanCheckResult:
        start = time.monotonic()

        try:
            sanitized = sanitize_lean_candidate(lean_code)
        except SanitizationError as exc:
            return LeanCheckResult(
                status=LeanCheckStatus.OTHER_ERROR,
                passed=False,
                stdout="",
                stderr=str(exc),
                command=(),
                timeout_seconds=self.timeout_seconds,
                returncode=None,
                elapsed_seconds=time.monotonic() - start,
                project_dir=str(self.project_dir),
                candidate_path=None,
                sanitized_code=None,
                message=f"Rejected by sanitizer: {exc}",
                rejected_by_sanitizer=True,
                sanitizer_reason=exc.reason,
            )

        tmp_root = self.project_dir / ".ai4math_tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="candidate_", dir=tmp_root) as tmp_dir_name:
            candidate_path = Path(tmp_dir_name) / "Candidate.lean"
            candidate_path.write_text(sanitized.code, encoding="utf-8")
            lean_path = candidate_path.relative_to(self.project_dir).as_posix()
            command = ("lake", "env", "lean", lean_path)

            try:
                completed = self.runner(command, self.project_dir, self.timeout_seconds)
            except subprocess.TimeoutExpired as exc:
                elapsed = time.monotonic() - start
                stdout = _coerce_output(exc.stdout)
                stderr = _coerce_output(exc.stderr)
                return LeanCheckResult(
                    status=LeanCheckStatus.TIMEOUT,
                    passed=False,
                    stdout=stdout,
                    stderr=stderr,
                    command=command,
                    timeout_seconds=self.timeout_seconds,
                    returncode=None,
                    elapsed_seconds=elapsed,
                    project_dir=str(self.project_dir),
                    candidate_path=lean_path,
                    sanitized_code=sanitized.code,
                    message="Lean check timed out",
                )
            except FileNotFoundError as exc:
                elapsed = time.monotonic() - start
                return LeanCheckResult(
                    status=LeanCheckStatus.OTHER_ERROR,
                    passed=False,
                    stdout="",
                    stderr=str(exc),
                    command=command,
                    timeout_seconds=self.timeout_seconds,
                    returncode=None,
                    elapsed_seconds=elapsed,
                    project_dir=str(self.project_dir),
                    candidate_path=lean_path,
                    sanitized_code=sanitized.code,
                    message="Could not execute lake; ensure Lean/Lake is installed and on PATH",
                )

            stdout = _coerce_output(completed.stdout)
            stderr = _coerce_output(completed.stderr)
            status = classify_lean_output(stdout, stderr, completed.returncode)
            passed = status == LeanCheckStatus.PASS_WITH_SORRY

            return LeanCheckResult(
                status=status,
                passed=passed,
                stdout=stdout,
                stderr=stderr,
                command=command,
                timeout_seconds=self.timeout_seconds,
                returncode=completed.returncode,
                elapsed_seconds=time.monotonic() - start,
                project_dir=str(self.project_dir),
                candidate_path=lean_path,
                sanitized_code=sanitized.code,
                message=status.value,
            )

    def close(self) -> None:
        return None


class LeanChecker:
    """Facade for the configured Lean checker backend."""

    def __init__(
        self,
        *,
        project_dir: Path | str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        runner: CommandRunner | None = None,
        backend_name: str | None = None,
        backend: LeanCheckerBackend | None = None,
        worker_command: str | Sequence[str] | None = None,
        worker_startup_timeout_seconds: float = DEFAULT_WORKER_STARTUP_TIMEOUT_SECONDS,
        worker_max_checks: int = DEFAULT_WORKER_MAX_CHECKS,
        import_strategy: str | None = None,
    ) -> None:
        self.backend = backend or create_lean_checker_backend(
            backend_name,
            project_dir=project_dir,
            timeout_seconds=timeout_seconds,
            runner=runner,
            worker_command=worker_command,
            worker_startup_timeout_seconds=worker_startup_timeout_seconds,
            worker_max_checks=worker_max_checks,
        )
        self.backend_name = self.backend.name
        self.import_strategy = _resolve_import_strategy(import_strategy)

        if isinstance(self.backend, SubprocessLeanCheckerBackend):
            self.project_dir = self.backend.project_dir
            self.timeout_seconds = self.backend.timeout_seconds
            self.runner = self.backend.runner

    def check(self, lean_code: str) -> LeanCheckResult:
        start = time.monotonic()
        try:
            sanitized = sanitize_lean_candidate(lean_code)
        except SanitizationError as exc:
            return _sanitizer_rejection_result(
                exc,
                backend=self.backend,
                import_strategy=self.import_strategy,
                elapsed_seconds=time.monotonic() - start,
            )

        if self.import_strategy == GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY:
            return self._check_generated_with_mathlib_fallback(sanitized.code, start)

        mathlib_code = rewrite_to_mathlib_import(sanitized.code)
        result = self.backend.check(mathlib_code)
        attempt = _import_attempt_record("mathlib", result, ("Mathlib",), reason="default")
        return replace(
            result,
            elapsed_seconds=time.monotonic() - start,
            import_strategy=self.import_strategy,
            import_attempts=(attempt,),
            import_fallback_used=False,
        )

    def _check_generated_with_mathlib_fallback(
        self,
        sanitized_code: str,
        start: float,
    ) -> LeanCheckResult:
        attempts: list[dict[str, object]] = []
        plan = plan_generated_imports(sanitized_code)
        if plan.safe:
            generated_code = rewrite_to_generated_imports(sanitized_code, plan.modules)
            generated_result = self.backend.check(generated_code)
            generated_attempt = _import_attempt_record(
                "generated",
                generated_result,
                plan.modules,
                reason=plan.reason,
            )
            attempts.append(generated_attempt)
            if (
                generated_result.passed
                and generated_result.status == LeanCheckStatus.PASS_WITH_SORRY
            ):
                return replace(
                    generated_result,
                    elapsed_seconds=time.monotonic() - start,
                    import_strategy=self.import_strategy,
                    import_attempts=tuple(attempts),
                    import_fallback_used=False,
                )
        else:
            attempts.append(
                {
                    "attempt": "generated",
                    "imports": list(plan.modules),
                    "status": "SKIPPED",
                    "passed": False,
                    "reason": plan.reason,
                }
            )

        mathlib_code = rewrite_to_mathlib_import(sanitized_code)
        fallback_result = self.backend.check(mathlib_code)
        attempts.append(
            _import_attempt_record(
                "mathlib_fallback",
                fallback_result,
                ("Mathlib",),
                reason="full Mathlib fallback",
            )
        )
        return replace(
            fallback_result,
            elapsed_seconds=time.monotonic() - start,
            import_strategy=self.import_strategy,
            import_attempts=tuple(attempts),
            import_fallback_used=True,
        )

    def close(self) -> None:
        self.backend.close()


def check_lean_candidate(
    lean_code: str,
    *,
    project_dir: Path | str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    runner: CommandRunner | None = None,
    backend_name: str | None = None,
    worker_command: str | Sequence[str] | None = None,
    worker_startup_timeout_seconds: float = DEFAULT_WORKER_STARTUP_TIMEOUT_SECONDS,
    worker_max_checks: int = DEFAULT_WORKER_MAX_CHECKS,
    import_strategy: str | None = None,
) -> LeanCheckResult:
    checker = LeanChecker(
        project_dir=project_dir,
        timeout_seconds=timeout_seconds,
        runner=runner,
        backend_name=backend_name,
        worker_command=worker_command,
        worker_startup_timeout_seconds=worker_startup_timeout_seconds,
        worker_max_checks=worker_max_checks,
        import_strategy=import_strategy,
    )
    try:
        return checker.check(lean_code)
    finally:
        checker.close()


def create_lean_checker_backend(
    backend_name: str | None = None,
    *,
    project_dir: Path | str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    runner: CommandRunner | None = None,
    worker_command: str | Sequence[str] | None = None,
    worker_startup_timeout_seconds: float = DEFAULT_WORKER_STARTUP_TIMEOUT_SECONDS,
    worker_max_checks: int = DEFAULT_WORKER_MAX_CHECKS,
) -> LeanCheckerBackend:
    resolved_backend = _resolve_backend_name(backend_name)
    if resolved_backend == DEFAULT_LEAN_CHECKER_BACKEND:
        return SubprocessLeanCheckerBackend(
            project_dir=project_dir,
            timeout_seconds=timeout_seconds,
            runner=runner,
        )
    if resolved_backend == WORKER_LEAN_CHECKER_BACKEND:
        if runner is not None:
            raise ValueError("runner injection is supported only for the subprocess backend")
        resolved_project_dir = _resolve_project_dir(project_dir)
        _validate_project_dir(resolved_project_dir)
        resolved_worker_command = _resolve_worker_command(worker_command)
        if not resolved_worker_command:
            raise ValueError(
                f"{LEAN_WORKER_COMMAND_ENV} is required when "
                f"{LEAN_CHECKER_BACKEND_ENV}=worker"
            )
        if worker_startup_timeout_seconds <= 0:
            raise ValueError("AI4MATH_LEAN_WORKER_STARTUP_TIMEOUT_SECONDS must be positive")
        if worker_max_checks < 1:
            raise ValueError("AI4MATH_LEAN_WORKER_MAX_CHECKS must be at least 1")

        from app.lean.worker_backend import JSONLinesLeanWorkerBackend

        return JSONLinesLeanWorkerBackend(
            project_dir=resolved_project_dir,
            timeout_seconds=timeout_seconds,
            worker_command=resolved_worker_command,
            startup_timeout_seconds=worker_startup_timeout_seconds,
            max_checks=worker_max_checks,
        )

    raise ValueError(
        f"{LEAN_CHECKER_BACKEND_ENV} must be one of "
        f"{sorted(SUPPORTED_LEAN_CHECKER_BACKENDS)}, got {resolved_backend!r}"
    )


def _resolve_backend_name(backend_name: str | None = None) -> str:
    raw_backend = backend_name
    if raw_backend is None:
        raw_backend = os.environ.get(LEAN_CHECKER_BACKEND_ENV)

    normalized = (raw_backend or DEFAULT_LEAN_CHECKER_BACKEND).strip().lower()
    if not normalized:
        normalized = DEFAULT_LEAN_CHECKER_BACKEND

    if normalized not in SUPPORTED_LEAN_CHECKER_BACKENDS:
        raise ValueError(
            f"{LEAN_CHECKER_BACKEND_ENV} must be one of "
            f"{sorted(SUPPORTED_LEAN_CHECKER_BACKENDS)}, got {normalized!r}"
        )
    return normalized


def _resolve_import_strategy(import_strategy: str | None = None) -> str:
    raw_strategy = import_strategy
    if raw_strategy is None:
        raw_strategy = os.environ.get(LEAN_IMPORT_STRATEGY_ENV)
    return normalize_import_strategy(raw_strategy)


def _resolve_worker_command(command: str | Sequence[str] | None = None) -> str | tuple[str, ...] | None:
    if command is not None:
        if isinstance(command, str):
            normalized = command.strip()
            return normalized or None
        normalized_parts = tuple(str(part) for part in command if str(part))
        return normalized_parts or None

    env_command = os.environ.get(LEAN_WORKER_COMMAND_ENV)
    if env_command is None:
        return None
    normalized = env_command.strip()
    return normalized or None


def _resolve_project_dir(project_dir: Path | str | None = None) -> Path:
    if project_dir is not None:
        return Path(project_dir).expanduser()

    env_project_dir = os.environ.get(LEAN_PROJECT_DIR_ENV)
    if env_project_dir:
        return Path(env_project_dir).expanduser()

    return PROJECT_DIR


def _validate_project_dir(project_dir: Path) -> None:
    if not project_dir.exists():
        raise ValueError(f"Lean project directory does not exist: {project_dir}")
    if not project_dir.is_dir():
        raise ValueError(f"Lean project path is not a directory: {project_dir}")

    missing = [
        name
        for name in ("lean-toolchain", "lake-manifest.json")
        if not (project_dir / name).is_file()
    ]
    if not (project_dir / "lakefile.toml").is_file() and not (
        project_dir / "lakefile.lean"
    ).is_file():
        missing.append("lakefile.toml or lakefile.lean")
    if missing:
        missing_text = ", ".join(missing)
        raise ValueError(
            f"Lean project directory {project_dir} is missing required file(s): "
            f"{missing_text}"
        )


def _run_subprocess(
    command: Sequence[str],
    cwd: Path,
    timeout_seconds: float,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(command),
        cwd=str(cwd),
        timeout=timeout_seconds,
        capture_output=True,
        text=True,
        check=False,
    )


def _coerce_output(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _sanitizer_rejection_result(
    exc: SanitizationError,
    *,
    backend: LeanCheckerBackend,
    import_strategy: str,
    elapsed_seconds: float,
) -> LeanCheckResult:
    project_dir = getattr(backend, "project_dir", PROJECT_DIR)
    timeout_seconds = getattr(backend, "timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    command = tuple(getattr(backend, "worker_command", ()))
    return LeanCheckResult(
        status=LeanCheckStatus.OTHER_ERROR,
        passed=False,
        stdout="",
        stderr=str(exc),
        command=command,
        timeout_seconds=float(timeout_seconds),
        returncode=None,
        elapsed_seconds=elapsed_seconds,
        project_dir=str(project_dir),
        candidate_path=None,
        sanitized_code=None,
        message=f"Rejected by sanitizer: {exc}",
        rejected_by_sanitizer=True,
        sanitizer_reason=exc.reason,
        import_strategy=import_strategy,
        import_attempts=(),
        import_fallback_used=False,
    )


def _import_attempt_record(
    attempt: str,
    result: LeanCheckResult,
    imports: Sequence[str],
    *,
    reason: str,
) -> dict[str, object]:
    return {
        "attempt": attempt,
        "imports": list(imports),
        "status": result.status.value,
        "passed": result.passed,
        "returncode": result.returncode,
        "elapsed_seconds": round(result.elapsed_seconds, 6),
        "reason": reason,
    }


def main(argv: Sequence[str] | None = None) -> int:
    cli = argparse.ArgumentParser(description="Check a Lean theorem candidate with lake env lean.")
    cli.add_argument("file", nargs="?", help="Lean candidate file. Reads stdin when omitted.")
    cli.add_argument(
        "--project-dir",
        default=None,
        help=f"Path to the Lean Lake project. Defaults to ${LEAN_PROJECT_DIR_ENV} or {PROJECT_DIR}.",
    )
    cli.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS, help="Timeout in seconds.")
    cli.add_argument(
        "--backend",
        default=None,
        help=f"Lean checker backend. Defaults to ${LEAN_CHECKER_BACKEND_ENV} or subprocess.",
    )
    cli.add_argument(
        "--worker-command",
        default=None,
        help=f"JSON-lines worker command. Required when backend is worker.",
    )
    cli.add_argument(
        "--import-strategy",
        default=None,
        help=(
            f"Lean import strategy. Defaults to ${LEAN_IMPORT_STRATEGY_ENV} "
            f"or {DEFAULT_LEAN_IMPORT_STRATEGY}."
        ),
    )
    args = cli.parse_args(argv)

    if args.file:
        lean_code = Path(args.file).read_text(encoding="utf-8")
    else:
        import sys

        lean_code = sys.stdin.read()

    result = check_lean_candidate(
        lean_code,
        project_dir=args.project_dir,
        timeout_seconds=args.timeout,
        backend_name=args.backend,
        worker_command=args.worker_command,
        import_strategy=args.import_strategy,
    )
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
