"""Lean checker entry point for theorem candidates."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from app.lean.imports import (
    DEFAULT_LEAN_IMPORT_STRATEGY,
    GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
    ImportCandidatePlan,
    InitFastPathPlan,
    LEAN_IMPORT_STRATEGY_ENV,
    extract_top_import_modules,
    normalize_import_strategy,
    plan_init_fast_path,
    plan_import_candidates,
    rewrite_to_init_import,
    rewrite_to_generated_imports,
    rewrite_to_mathlib_import,
)
from app.lean.parser import LeanCheckStatus, classify_lean_output
from app.lean.sanitizer import (
    SanitizationError,
    SanitizedCandidate,
    sanitize_lean_candidate,
    semantic_prelude_allowed_for_intent,
)


PROJECT_DIR = Path(__file__).resolve().parent / "project"
LEAN_PROJECT_DIR_ENV = "AI4MATH_LEAN_PROJECT_DIR"
LEAN_CHECKER_BACKEND_ENV = "AI4MATH_LEAN_CHECKER_BACKEND"
LEAN_WORKER_COMMAND_ENV = "AI4MATH_LEAN_WORKER_COMMAND"
LEAN_CHECKER_FAST_PATH_ENABLED_ENV = "AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED"
LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED_ENV = (
    "AI4MATH_LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED"
)
LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_ENV = (
    "AI4MATH_LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS"
)
DEFAULT_LEAN_CHECKER_BACKEND = "subprocess"
WORKER_LEAN_CHECKER_BACKEND = "worker"
SUPPORTED_LEAN_CHECKER_BACKENDS = frozenset(
    {DEFAULT_LEAN_CHECKER_BACKEND, WORKER_LEAN_CHECKER_BACKEND}
)
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS = 120.0
DEFAULT_WORKER_STARTUP_TIMEOUT_SECONDS = 30.0
DEFAULT_WORKER_MAX_CHECKS = 100
DIRECT_LEAN_COMMAND_KIND = "direct_lean"
LAKE_ENV_LEAN_COMMAND_KIND = "lake_env_lean"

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
    checker_backend: str = DEFAULT_LEAN_CHECKER_BACKEND
    checker_command_kind: str = LAKE_ENV_LEAN_COMMAND_KIND
    fast_path_attempted: bool = False
    fast_path_used: bool = False
    fast_path_fallback_reason: str | None = None
    checked_imports: tuple[str, ...] = ()
    original_imports: tuple[str, ...] = ()
    import_minimized: bool = False
    inferred_imports: tuple[str, ...] = ()
    import_inference_reason: str | None = None
    full_mathlib_used: bool = False
    fallback_warning: str | None = None
    full_mathlib_fallback_timeout_seconds: float | None = None
    fallback_skipped_due_budget: bool = False
    fallback_timeout: bool = False
    fallback_reason: str | None = None
    cache_hit: bool = False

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

    def check(
        self,
        lean_code: str,
        *,
        semantic_ir: Mapping[str, object] | None = None,
        retrieval_metadata: Sequence[Mapping[str, object]] | None = None,
    ) -> LeanCheckResult:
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

    def check(
        self,
        lean_code: str,
        *,
        semantic_ir: Mapping[str, Any] | None = None,
        retrieval_metadata: Sequence[Mapping[str, Any]] | None = None,
    ) -> LeanCheckResult:
        start = time.monotonic()

        try:
            sanitized = sanitize_lean_candidate(
                lean_code,
                allow_semantic_prelude=semantic_prelude_allowed_for_intent(
                    semantic_ir
                ),
            )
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
                checker_backend=self.name,
                checker_command_kind=LAKE_ENV_LEAN_COMMAND_KIND,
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
                    checker_backend=self.name,
                    checker_command_kind=LAKE_ENV_LEAN_COMMAND_KIND,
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
                    checker_backend=self.name,
                    checker_command_kind=LAKE_ENV_LEAN_COMMAND_KIND,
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
                checker_backend=self.name,
                checker_command_kind=LAKE_ENV_LEAN_COMMAND_KIND,
            )

    def close(self) -> None:
        return None

    def check_direct(self, lean_code: str) -> LeanCheckResult:
        return self._check_with_command_kind(
            lean_code,
            command_kind=DIRECT_LEAN_COMMAND_KIND,
        )

    def _check_with_command_kind(
        self,
        lean_code: str,
        *,
        command_kind: str,
    ) -> LeanCheckResult:
        if command_kind == LAKE_ENV_LEAN_COMMAND_KIND:
            return self.check(lean_code)
        if command_kind != DIRECT_LEAN_COMMAND_KIND:
            raise ValueError(f"Unsupported Lean command kind: {command_kind}")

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
                checker_backend=self.name,
                checker_command_kind=command_kind,
            )

        tmp_root = self.project_dir / ".ai4math_tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="candidate_", dir=tmp_root) as tmp_dir_name:
            candidate_path = Path(tmp_dir_name) / "Candidate.lean"
            candidate_path.write_text(sanitized.code, encoding="utf-8")
            lean_path = candidate_path.relative_to(self.project_dir).as_posix()
            command = ("lean", lean_path)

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
                    checker_backend=self.name,
                    checker_command_kind=command_kind,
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
                    message="Could not execute lean; ensure Lean is installed and on PATH",
                    checker_backend=self.name,
                    checker_command_kind=command_kind,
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
                checker_backend=self.name,
                checker_command_kind=command_kind,
            )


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
        fast_path_enabled: bool | None = None,
        fast_path_fallback_enabled: bool | None = None,
        full_mathlib_fallback_timeout_seconds: float | None = None,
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
        self.fast_path_enabled = _resolve_bool_flag(
            fast_path_enabled,
            LEAN_CHECKER_FAST_PATH_ENABLED_ENV,
            default=True,
        )
        self.fast_path_fallback_enabled = _resolve_bool_flag(
            fast_path_fallback_enabled,
            LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED_ENV,
            default=True,
        )
        self.full_mathlib_fallback_timeout_seconds = _resolve_timeout_setting(
            full_mathlib_fallback_timeout_seconds,
            LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_ENV,
            default=DEFAULT_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS,
        )
        self._result_cache: dict[str, LeanCheckResult] = {}
        self._result_cache_order: list[str] = []
        self._result_cache_max_entries = 128

        if isinstance(self.backend, SubprocessLeanCheckerBackend):
            self.project_dir = self.backend.project_dir
            self.timeout_seconds = self.backend.timeout_seconds
            self.runner = self.backend.runner

    def check(
        self,
        lean_code: str,
        *,
        semantic_ir: Mapping[str, Any] | None = None,
        retrieval_metadata: Sequence[Mapping[str, Any]] | None = None,
    ) -> LeanCheckResult:
        start = time.monotonic()
        try:
            sanitized = sanitize_lean_candidate(
                lean_code,
                allow_semantic_prelude=semantic_prelude_allowed_for_intent(
                    semantic_ir
                ),
            )
        except SanitizationError as exc:
            return _sanitizer_rejection_result(
                exc,
                backend=self.backend,
                import_strategy=self.import_strategy,
                elapsed_seconds=time.monotonic() - start,
            )

        cache_key = _lean_result_cache_key(
            sanitized.code,
            backend_name=self.backend_name,
            import_strategy=self.import_strategy,
            fast_path_enabled=self.fast_path_enabled,
            fast_path_fallback_enabled=self.fast_path_fallback_enabled,
            full_mathlib_fallback_timeout_seconds=(
                self.full_mathlib_fallback_timeout_seconds
            ),
            semantic_ir=semantic_ir,
            retrieval_metadata=retrieval_metadata,
        )
        cached_result = self._result_cache.get(cache_key)
        if cached_result is not None:
            return replace(
                cached_result,
                elapsed_seconds=time.monotonic() - start,
                cache_hit=True,
            )

        fast_path_skip_reason: str | None = None
        fast_path_original_imports: tuple[str, ...] = ()
        result: LeanCheckResult
        if self.fast_path_enabled:
            plan = plan_init_fast_path(
                sanitized.code,
                import_inserted=sanitized.import_inserted,
                allow_mathlib_minimization=True,
            )
            fast_path_original_imports = plan.original_modules
            if plan.safe and isinstance(self.backend, SubprocessLeanCheckerBackend):
                result = self._check_init_fast_path(
                    sanitized,
                    start,
                    plan,
                    semantic_ir=semantic_ir,
                    retrieval_metadata=retrieval_metadata,
                )
                self._remember_result(cache_key, result)
                return result
            if plan.safe:
                fast_path_skip_reason = (
                    "direct Init fast path requires subprocess backend"
                )
            else:
                fast_path_skip_reason = plan.reason
        else:
            fast_path_skip_reason = "direct Init fast path disabled"

        result = self._check_without_fast_path(
            sanitized.code,
            start,
            semantic_ir=semantic_ir,
            retrieval_metadata=retrieval_metadata,
        )
        result = replace(
            result,
            fast_path_attempted=False,
            fast_path_used=False,
            fast_path_fallback_reason=fast_path_skip_reason,
            original_imports=fast_path_original_imports or result.original_imports,
        )
        self._remember_result(cache_key, result)
        return result

    def _check_init_fast_path(
        self,
        sanitized: SanitizedCandidate,
        start: float,
        plan: InitFastPathPlan,
        *,
        semantic_ir: Mapping[str, Any] | None = None,
        retrieval_metadata: Sequence[Mapping[str, Any]] | None = None,
    ) -> LeanCheckResult:
        init_code = rewrite_to_init_import(sanitized.code)
        direct_result = self.backend.check_direct(init_code)
        attempts = (
            _import_attempt_record(
                "init_fast_path",
                direct_result,
                plan.checked_modules,
                reason=plan.reason,
            ),
        )
        if (
            direct_result.passed
            and direct_result.status == LeanCheckStatus.PASS_WITH_SORRY
        ):
            return replace(
                direct_result,
                elapsed_seconds=time.monotonic() - start,
                import_strategy=self.import_strategy,
                import_attempts=attempts,
                import_fallback_used=False,
                checker_backend=self.backend_name,
                checker_command_kind=DIRECT_LEAN_COMMAND_KIND,
                fast_path_attempted=True,
                fast_path_used=True,
                fast_path_fallback_reason=None,
                checked_imports=plan.checked_modules,
                original_imports=plan.original_modules,
                import_minimized=plan.import_minimized,
                inferred_imports=(
                    plan.checked_modules if plan.import_minimized else ()
                ),
                import_inference_reason=(
                    plan.reason if plan.import_minimized else None
                ),
            )

        fallback_reason = (
            f"direct Init fast path returned {direct_result.status.value}"
        )
        if not (
            self.fast_path_fallback_enabled
            and not plan.explicit_init_only
            and direct_result.status
            in {LeanCheckStatus.IMPORT_ERROR, LeanCheckStatus.UNKNOWN_IDENTIFIER}
        ):
            return replace(
                direct_result,
                elapsed_seconds=time.monotonic() - start,
                import_strategy=self.import_strategy,
                import_attempts=attempts,
                import_fallback_used=False,
                checker_backend=self.backend_name,
                checker_command_kind=DIRECT_LEAN_COMMAND_KIND,
                fast_path_attempted=True,
                fast_path_used=True,
                fast_path_fallback_reason=None,
                checked_imports=plan.checked_modules,
                original_imports=plan.original_modules,
                import_minimized=plan.import_minimized,
                inferred_imports=(
                    plan.checked_modules if plan.import_minimized else ()
                ),
                import_inference_reason=(
                    plan.reason if plan.import_minimized else None
                ),
            )

        fallback_result = self._check_without_fast_path(
            sanitized.code,
            start,
            semantic_ir=semantic_ir,
            retrieval_metadata=retrieval_metadata,
        )
        return replace(
            fallback_result,
            fast_path_attempted=True,
            fast_path_used=False,
            fast_path_fallback_reason=fallback_reason,
            original_imports=plan.original_modules,
            import_minimized=plan.import_minimized or fallback_result.import_minimized,
            inferred_imports=(
                fallback_result.inferred_imports
                or (plan.checked_modules if plan.import_minimized else ())
            ),
            import_inference_reason=(
                fallback_result.import_inference_reason
                or (plan.reason if plan.import_minimized else None)
            ),
            import_attempts=(
                *attempts,
                *_fallback_attempts_after_fast_path(fallback_result),
            ),
        )

    def _check_without_fast_path(
        self,
        sanitized_code: str,
        start: float,
        *,
        semantic_ir: Mapping[str, object] | None = None,
        retrieval_metadata: Sequence[Mapping[str, object]] | None = None,
    ) -> LeanCheckResult:
        if self.import_strategy == GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY:
            return self._check_generated_with_mathlib_fallback(
                sanitized_code,
                start,
                semantic_ir=semantic_ir,
                retrieval_metadata=retrieval_metadata,
            )
        mathlib_code = rewrite_to_mathlib_import(sanitized_code)
        result = self.backend.check(
            mathlib_code,
            semantic_ir=semantic_ir,
            retrieval_metadata=retrieval_metadata,
        )
        attempt = _import_attempt_record(
            "mathlib",
            result,
            ("Mathlib",),
            reason="default full Mathlib import strategy",
            full_mathlib=True,
        )
        original_imports, _unsafe_tokens = extract_top_import_modules(sanitized_code)
        return replace(
            result,
            elapsed_seconds=time.monotonic() - start,
            import_strategy=self.import_strategy,
            import_attempts=(attempt,),
            import_fallback_used=False,
            checker_backend=self.backend_name,
            checker_command_kind=result.checker_command_kind,
            checked_imports=("Mathlib",),
            original_imports=original_imports,
            full_mathlib_used=True,
        )

    def _check_generated_with_mathlib_fallback(
        self,
        sanitized_code: str,
        start: float,
        *,
        semantic_ir: Mapping[str, object] | None = None,
        retrieval_metadata: Sequence[Mapping[str, object]] | None = None,
    ) -> LeanCheckResult:
        attempts: list[dict[str, object]] = []
        plans = plan_import_candidates(
            sanitized_code,
            semantic_ir=semantic_ir,
            retrieval_metadata=retrieval_metadata,
        )
        original_imports = next(
            (tuple(plan.original_modules) for plan in plans if plan.original_modules),
            ("Mathlib",),
        )
        last_result: LeanCheckResult | None = None
        last_plan = None
        first_inferred_plan: ImportCandidatePlan | None = None
        prior_plan_issue = False
        fallback_warning: str | None = None
        for plan in plans:
            if not plan.safe:
                attempts.append(
                    {
                        "attempt": plan.name,
                        "imports": list(plan.modules),
                        "status": "SKIPPED",
                        "passed": False,
                        "returncode": None,
                        "elapsed_seconds": 0.0,
                        "reason": plan.reason,
                        "stderr_summary": "",
                        "stdout_summary": "",
                        "original_imports": list(plan.original_modules),
                        "inferred": plan.inferred,
                        "import_minimized": plan.import_minimized,
                        "fallback_used": False,
                        "full_mathlib": plan.full_mathlib,
                    }
                )
                if not plan.fallback:
                    prior_plan_issue = True
                continue

            if plan.inferred and not plan.full_mathlib and first_inferred_plan is None:
                first_inferred_plan = plan

            if plan.fallback:
                if last_result is not None and not _generated_import_failure_allows_mathlib_fallback(
                    last_result.status
                ):
                    return _annotate_import_strategy_result(
                        last_result,
                        start=start,
                        backend_name=self.backend_name,
                        import_strategy=self.import_strategy,
                        attempts=attempts,
                        plan=last_plan,
                        fallback_used=False,
                        fallback_warning=None,
                        inference_plan=first_inferred_plan,
                    )
                if not _full_mathlib_fallback_budget_allows_attempt(
                    self.full_mathlib_fallback_timeout_seconds
                ):
                    skipped = {
                        "attempt": plan.name,
                        "imports": list(plan.modules),
                        "status": "SKIPPED",
                        "passed": False,
                        "returncode": None,
                        "elapsed_seconds": 0.0,
                        "reason": (
                            "full Mathlib fallback skipped because "
                            f"{LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_ENV} is 0"
                        ),
                        "stderr_summary": "",
                        "stdout_summary": "",
                        "original_imports": list(plan.original_modules),
                        "inferred": plan.inferred,
                        "import_minimized": plan.import_minimized,
                        "fallback_used": True,
                        "full_mathlib": True,
                        "fallback_skipped_due_budget": True,
                        "fallback_timeout": False,
                    }
                    attempts.append(skipped)
                    base_result = last_result or _skipped_full_mathlib_result(
                        sanitized_code,
                        start,
                        backend=self.backend,
                        import_strategy=self.import_strategy,
                        full_mathlib_fallback_timeout_seconds=(
                            self.full_mathlib_fallback_timeout_seconds
                        ),
                        reason=str(skipped["reason"]),
                    )
                    return _annotate_import_strategy_result(
                        base_result,
                        start=start,
                        backend_name=self.backend_name,
                        import_strategy=self.import_strategy,
                        attempts=attempts,
                        plan=last_plan or plan,
                        fallback_used=False,
                        fallback_warning=str(skipped["reason"]),
                        inference_plan=first_inferred_plan,
                        fallback_skipped_due_budget=True,
                        fallback_reason=str(skipped["reason"]),
                    )
                fallback_warning = (
                    "full Mathlib fallback used after narrow import plans; "
                    "this can be slow and should be diagnosed"
                )

            attempt_fallback_used = bool(prior_plan_issue or plan.fallback)
            candidate_code = (
                rewrite_to_mathlib_import(sanitized_code)
                if plan.full_mathlib
                else rewrite_to_generated_imports(sanitized_code, plan.modules)
            )
            if plan.full_mathlib:
                result = _check_backend_with_temporary_timeout(
                    self.backend,
                    candidate_code,
                    self.full_mathlib_fallback_timeout_seconds,
                    semantic_ir=semantic_ir,
                    retrieval_metadata=retrieval_metadata,
                )
            else:
                result = self.backend.check(
                    candidate_code,
                    semantic_ir=semantic_ir,
                    retrieval_metadata=retrieval_metadata,
                )
            attempts.append(
                _import_attempt_record(
                    plan.name,
                    result,
                    plan.modules,
                    reason=plan.reason,
                    fallback_used=attempt_fallback_used,
                    full_mathlib=plan.full_mathlib,
                )
                | {
                    "original_imports": list(plan.original_modules),
                    "inferred": plan.inferred,
                    "import_minimized": plan.import_minimized,
                    "fallback_skipped_due_budget": False,
                    "fallback_timeout": bool(plan.full_mathlib and result.status == LeanCheckStatus.TIMEOUT),
                }
            )
            last_result = result
            last_plan = plan
            if result.passed and result.status == LeanCheckStatus.PASS_WITH_SORRY:
                return _annotate_import_strategy_result(
                    result,
                    start=start,
                    backend_name=self.backend_name,
                    import_strategy=self.import_strategy,
                    attempts=attempts,
                    plan=plan,
                    fallback_used=attempt_fallback_used,
                    fallback_warning=fallback_warning,
                    inference_plan=first_inferred_plan,
                    fallback_timeout=bool(
                        plan.full_mathlib and result.status == LeanCheckStatus.TIMEOUT
                    ),
                    fallback_reason=fallback_warning if plan.full_mathlib else None,
                )
            if not plan.fallback:
                prior_plan_issue = True
            if not _generated_import_failure_allows_mathlib_fallback(result.status):
                return _annotate_import_strategy_result(
                    result,
                    start=start,
                    backend_name=self.backend_name,
                    import_strategy=self.import_strategy,
                    attempts=attempts,
                    plan=plan,
                    fallback_used=attempt_fallback_used if plan.fallback else False,
                    fallback_warning=fallback_warning if plan.fallback else None,
                    inference_plan=first_inferred_plan,
                    fallback_timeout=bool(
                        plan.full_mathlib and result.status == LeanCheckStatus.TIMEOUT
                    ),
                    fallback_reason=fallback_warning if plan.full_mathlib else None,
                )

        if last_result is not None:
            return _annotate_import_strategy_result(
                last_result,
                start=start,
                backend_name=self.backend_name,
                import_strategy=self.import_strategy,
                attempts=attempts,
                plan=last_plan,
                fallback_used=bool(last_plan and getattr(last_plan, "fallback", False)),
                fallback_warning=fallback_warning,
                inference_plan=first_inferred_plan,
                fallback_timeout=bool(
                    last_plan
                    and getattr(last_plan, "full_mathlib", False)
                    and last_result.status == LeanCheckStatus.TIMEOUT
                ),
                fallback_reason=fallback_warning
                if last_plan and getattr(last_plan, "full_mathlib", False)
                else None,
            )

        attempts.append(
            {
                "attempt": "generated",
                "imports": [],
                "status": "SKIPPED",
                "passed": False,
                "reason": "no import plans were produced",
                "original_imports": [],
                "inferred": False,
                "import_minimized": False,
                "fallback_used": False,
                "full_mathlib": False,
            }
        )
        if not _full_mathlib_fallback_budget_allows_attempt(
            self.full_mathlib_fallback_timeout_seconds
        ):
            reason = (
                "full Mathlib fallback skipped because "
                f"{LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_ENV} is 0"
            )
            attempts.append(
                {
                    "attempt": "mathlib_fallback",
                    "imports": ["Mathlib"],
                    "status": "SKIPPED",
                    "passed": False,
                    "returncode": None,
                    "elapsed_seconds": 0.0,
                    "reason": reason,
                    "stderr_summary": "",
                    "stdout_summary": "",
                    "fallback_used": True,
                    "full_mathlib": True,
                    "fallback_skipped_due_budget": True,
                    "fallback_timeout": False,
                }
            )
            return _skipped_full_mathlib_result(
                sanitized_code,
                start,
                backend=self.backend,
                import_strategy=self.import_strategy,
                full_mathlib_fallback_timeout_seconds=(
                    self.full_mathlib_fallback_timeout_seconds
                ),
                attempts=tuple(attempts),
                original_imports=original_imports,
                reason=reason,
            )
        mathlib_result = _check_backend_with_temporary_timeout(
            self.backend,
            rewrite_to_mathlib_import(sanitized_code),
            self.full_mathlib_fallback_timeout_seconds,
            semantic_ir=semantic_ir,
            retrieval_metadata=retrieval_metadata,
        )
        attempts.append(
            _import_attempt_record(
                "mathlib_fallback",
                mathlib_result,
                ("Mathlib",),
                reason="full Mathlib fallback because no import plans were executable",
                fallback_used=True,
                full_mathlib=True,
            )
        )
        return replace(
            mathlib_result,
            elapsed_seconds=time.monotonic() - start,
            import_strategy=self.import_strategy,
            import_attempts=tuple(attempts),
            import_fallback_used=True,
            checker_backend=self.backend_name,
            checker_command_kind=mathlib_result.checker_command_kind,
            checked_imports=("Mathlib",),
            original_imports=original_imports,
            full_mathlib_used=True,
            full_mathlib_fallback_timeout_seconds=self.full_mathlib_fallback_timeout_seconds,
            fallback_timeout=mathlib_result.status == LeanCheckStatus.TIMEOUT,
            fallback_reason="full Mathlib fallback because no import plans were executable",
            fallback_warning=(
                "full Mathlib fallback used because no import plans were executable"
            ),
        )

    def close(self) -> None:
        self.backend.close()

    def _remember_result(self, cache_key: str, result: LeanCheckResult) -> None:
        if cache_key in self._result_cache:
            self._result_cache[cache_key] = replace(result, cache_hit=False)
            return
        self._result_cache[cache_key] = replace(result, cache_hit=False)
        self._result_cache_order.append(cache_key)
        while len(self._result_cache_order) > self._result_cache_max_entries:
            old_key = self._result_cache_order.pop(0)
            self._result_cache.pop(old_key, None)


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
    fast_path_enabled: bool | None = None,
    fast_path_fallback_enabled: bool | None = None,
    full_mathlib_fallback_timeout_seconds: float | None = None,
    semantic_ir: Mapping[str, Any] | None = None,
    retrieval_metadata: Sequence[Mapping[str, Any]] | None = None,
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
        fast_path_enabled=fast_path_enabled,
        fast_path_fallback_enabled=fast_path_fallback_enabled,
        full_mathlib_fallback_timeout_seconds=full_mathlib_fallback_timeout_seconds,
    )
    try:
        return checker.check(
            lean_code,
            semantic_ir=semantic_ir,
            retrieval_metadata=retrieval_metadata,
        )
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


def _resolve_bool_flag(
    explicit: bool | None,
    env_name: str,
    *,
    default: bool,
) -> bool:
    if explicit is not None:
        return bool(explicit)
    raw_value = os.environ.get(env_name)
    if raw_value is None or not raw_value.strip():
        return default
    normalized = raw_value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(
        f"{env_name} must be a boolean value like true/false, got {raw_value!r}"
    )


def _resolve_timeout_setting(
    explicit: float | None,
    env_name: str,
    *,
    default: float,
) -> float:
    raw_value: object = explicit
    if raw_value is None:
        raw_value = os.environ.get(env_name)
    if raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
        return float(default)
    try:
        timeout = float(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{env_name} must be a non-negative number") from exc
    if timeout < 0:
        raise ValueError(f"{env_name} must be a non-negative number")
    return timeout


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


def _check_backend_with_temporary_timeout(
    backend: LeanCheckerBackend,
    lean_code: str,
    timeout_seconds: float,
    *,
    semantic_ir: Mapping[str, Any] | None = None,
    retrieval_metadata: Sequence[Mapping[str, Any]] | None = None,
) -> LeanCheckResult:
    original_timeout = getattr(backend, "timeout_seconds", None)
    if original_timeout is None:
        return backend.check(
            lean_code,
            semantic_ir=semantic_ir,
            retrieval_metadata=retrieval_metadata,
        )
    setattr(backend, "timeout_seconds", timeout_seconds)
    try:
        return backend.check(
            lean_code,
            semantic_ir=semantic_ir,
            retrieval_metadata=retrieval_metadata,
        )
    finally:
        setattr(backend, "timeout_seconds", original_timeout)


def _full_mathlib_fallback_budget_allows_attempt(timeout_seconds: float) -> bool:
    return timeout_seconds > 0


def _skipped_full_mathlib_result(
    sanitized_code: str,
    start: float,
    *,
    backend: LeanCheckerBackend,
    import_strategy: str,
    full_mathlib_fallback_timeout_seconds: float | None = None,
    attempts: Sequence[Mapping[str, object]] = (),
    original_imports: Sequence[str] = (),
    reason: str,
) -> LeanCheckResult:
    project_dir = getattr(backend, "project_dir", PROJECT_DIR)
    backend_name = getattr(backend, "name", DEFAULT_LEAN_CHECKER_BACKEND)
    timeout_seconds = float(getattr(backend, "timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
    return LeanCheckResult(
        status=LeanCheckStatus.TIMEOUT,
        passed=False,
        stdout="",
        stderr=reason,
        command=(),
        timeout_seconds=timeout_seconds,
        returncode=None,
        elapsed_seconds=time.monotonic() - start,
        project_dir=str(project_dir),
        candidate_path=None,
        sanitized_code=sanitized_code,
        message=reason,
        import_strategy=import_strategy,
        import_attempts=tuple(dict(attempt) for attempt in attempts),
        import_fallback_used=False,
        checker_backend=backend_name,
        checker_command_kind=LAKE_ENV_LEAN_COMMAND_KIND,
        checked_imports=(),
        original_imports=tuple(original_imports),
        full_mathlib_used=False,
        fallback_warning=reason,
        full_mathlib_fallback_timeout_seconds=full_mathlib_fallback_timeout_seconds,
        fallback_skipped_due_budget=True,
        fallback_timeout=False,
        fallback_reason=reason,
    )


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
    backend_name = getattr(backend, "name", DEFAULT_LEAN_CHECKER_BACKEND)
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
        checker_backend=backend_name,
        checker_command_kind=_command_kind_for_backend(backend_name, command),
    )


def _import_attempt_record(
    attempt: str,
    result: LeanCheckResult,
    imports: Sequence[str],
    *,
    reason: str,
    fallback_used: bool = False,
    full_mathlib: bool = False,
) -> dict[str, object]:
    return {
        "attempt": attempt,
        "imports": list(imports),
        "status": result.status.value,
        "passed": result.passed,
        "returncode": result.returncode,
        "elapsed_seconds": round(result.elapsed_seconds, 6),
        "reason": reason,
        "checker_command_kind": result.checker_command_kind,
        "stderr_summary": _diagnostic_summary(result.stderr),
        "stdout_summary": _diagnostic_summary(result.stdout),
        "fallback_used": fallback_used,
        "full_mathlib": full_mathlib,
        "fallback_timeout": bool(full_mathlib and result.status == LeanCheckStatus.TIMEOUT),
    }


def _annotate_import_strategy_result(
    result: LeanCheckResult,
    *,
    start: float,
    backend_name: str,
    import_strategy: str,
    attempts: Sequence[Mapping[str, object]],
    plan: ImportCandidatePlan | None,
    fallback_used: bool,
    fallback_warning: str | None,
    inference_plan: ImportCandidatePlan | None = None,
    fallback_skipped_due_budget: bool = False,
    fallback_timeout: bool = False,
    fallback_reason: str | None = None,
) -> LeanCheckResult:
    checked_imports = tuple(plan.modules) if plan is not None else result.checked_imports
    original_imports = (
        tuple(plan.original_modules or plan.modules)
        if plan is not None
        else _original_imports_from_result(result)
    )
    inferred_imports = (
        tuple(plan.modules)
        if plan is not None and plan.inferred
        else tuple(inference_plan.modules)
        if inference_plan is not None
        else result.inferred_imports
    )
    import_minimized = bool(
        (plan.import_minimized if plan is not None else False)
        or (inference_plan.import_minimized if inference_plan is not None else False)
        or result.import_minimized
    )
    import_inference_reason = (
        plan.reason
        if plan is not None and plan.inferred
        else inference_plan.reason
        if inference_plan is not None
        else result.import_inference_reason
    )
    return replace(
        result,
        elapsed_seconds=time.monotonic() - start,
        import_strategy=import_strategy,
        import_attempts=tuple(dict(attempt) for attempt in attempts),
        import_fallback_used=fallback_used,
        checker_backend=backend_name,
        checker_command_kind=result.checker_command_kind,
        checked_imports=checked_imports,
        original_imports=original_imports,
        import_minimized=import_minimized,
        inferred_imports=inferred_imports,
        import_inference_reason=import_inference_reason,
        full_mathlib_used=bool(
            plan and plan.full_mathlib and not fallback_skipped_due_budget
        ),
        fallback_warning=fallback_warning,
        full_mathlib_fallback_timeout_seconds=(
            result.timeout_seconds
            if plan is not None and plan.full_mathlib and not fallback_skipped_due_budget
            else result.full_mathlib_fallback_timeout_seconds
        ),
        fallback_skipped_due_budget=fallback_skipped_due_budget,
        fallback_timeout=bool(fallback_timeout and not fallback_skipped_due_budget),
        fallback_reason=fallback_reason,
    )


def _fallback_attempts_after_fast_path(
    result: LeanCheckResult,
) -> tuple[dict[str, object], ...]:
    if result.import_attempts:
        return result.import_attempts
    imports = result.checked_imports or ("Mathlib",)
    return (
        _import_attempt_record(
            "fallback",
            result,
            imports,
            reason="fallback after direct Init fast path",
        ),
    )


def _generated_import_failure_allows_mathlib_fallback(
    status: LeanCheckStatus,
) -> bool:
    return status in {
        LeanCheckStatus.IMPORT_ERROR,
        LeanCheckStatus.UNKNOWN_IDENTIFIER,
    }


def _diagnostic_summary(value: str | None, *, limit: int = 800) -> str:
    if not value:
        return ""
    redacted = re.sub(
        r"(https?://\S+|OPENAI_API_KEY|AI4MATH_[A-Z0-9_]*|"
        r"Authorization|api[_-]?key\s*[:=]\s*\S+|token\s*[:=]\s*\S+|"
        r"secret\s*[:=]\s*\S+|password\s*[:=]\s*\S+|sk-[A-Za-z0-9_-]+)",
        "[REDACTED]",
        value,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(r"\s+", " ", redacted).strip()
    if len(normalized) <= limit:
        return normalized
    return normalized[: limit - 3] + "..."


def _original_imports_from_result(result: LeanCheckResult) -> tuple[str, ...]:
    if result.original_imports:
        return result.original_imports
    if result.checked_imports:
        return result.checked_imports
    return ()


def _lean_result_cache_key(
    sanitized_code: str,
    *,
    backend_name: str,
    import_strategy: str,
    fast_path_enabled: bool,
    fast_path_fallback_enabled: bool,
    full_mathlib_fallback_timeout_seconds: float,
    semantic_ir: Mapping[str, Any] | None = None,
    retrieval_metadata: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    payload = {
        "backend_name": backend_name,
        "import_strategy": import_strategy,
        "fast_path_enabled": fast_path_enabled,
        "fast_path_fallback_enabled": fast_path_fallback_enabled,
        "full_mathlib_fallback_timeout_seconds": full_mathlib_fallback_timeout_seconds,
        "semantic_ir": semantic_ir or {},
        "retrieval_metadata": list(retrieval_metadata or []),
        "sanitized_code": sanitized_code,
    }
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _command_kind_for_backend(backend_name: str, command: Sequence[str]) -> str:
    if backend_name == WORKER_LEAN_CHECKER_BACKEND:
        return WORKER_LEAN_CHECKER_BACKEND
    if tuple(command[:1]) == ("lean",):
        return DIRECT_LEAN_COMMAND_KIND
    return LAKE_ENV_LEAN_COMMAND_KIND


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
    cli.add_argument(
        "--disable-fast-path",
        action="store_true",
        help=f"Disable Init-safe direct lean fast path (${LEAN_CHECKER_FAST_PATH_ENABLED_ENV}).",
    )
    cli.add_argument(
        "--disable-fast-path-fallback",
        action="store_true",
        help=(
            "Disable fallback from direct Init fast path to the normal checker "
            f"(${LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED_ENV})."
        ),
    )
    cli.add_argument(
        "--full-mathlib-fallback-timeout",
        type=float,
        default=None,
        help=(
            "Timeout in seconds for full Mathlib fallback only. "
            f"Defaults to ${LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_ENV} or "
            f"{DEFAULT_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS}; 0 skips fallback."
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
        fast_path_enabled=False if args.disable_fast_path else None,
        fast_path_fallback_enabled=(
            False if args.disable_fast_path_fallback else None
        ),
        full_mathlib_fallback_timeout_seconds=args.full_mathlib_fallback_timeout,
    )
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
