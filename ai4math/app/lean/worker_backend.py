"""Experimental JSON-lines Lean checker worker backend.

This backend supervises a long-lived subprocess and talks to it with one JSON
request and one JSON response per line. It is an opt-in protocol scaffold for a
future warm Lean/Mathlib checker; it does not by itself prove any latency
improvement.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.lean.sanitizer import SanitizationError, sanitize_lean_candidate
from app.lean.sanitizer import semantic_prelude_allowed_for_intent


class JSONLinesLeanWorkerBackend:
    """Check candidates through a single-flight JSON-lines worker process."""

    name = "worker"

    def __init__(
        self,
        *,
        project_dir: Path,
        timeout_seconds: float,
        worker_command: str | Sequence[str],
        startup_timeout_seconds: float = 30.0,
        max_checks: int = 100,
    ) -> None:
        self.project_dir = project_dir
        self.timeout_seconds = timeout_seconds
        self.worker_command = _normalize_command(worker_command)
        self.startup_timeout_seconds = startup_timeout_seconds
        self.max_checks = max_checks
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._checks_since_start = 0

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
                command=tuple(self.worker_command),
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
                checker_command_kind="worker",
            )

        with self._lock:
            if self._checks_since_start >= self.max_checks:
                self._restart_worker()
            try:
                process = self._ensure_worker()
            except Exception as exc:
                elapsed = time.monotonic() - start
                self._restart_worker()
                return _failed_result(
                    status=LeanCheckStatus.OTHER_ERROR,
                    command=self.worker_command,
                    timeout_seconds=self.timeout_seconds,
                    elapsed_seconds=elapsed,
                    project_dir=self.project_dir,
                    sanitized_code=sanitized.code,
                    stderr=str(exc),
                    message="Lean worker failed to start",
                )
            request_id = str(uuid.uuid4())
            request = {
                "id": request_id,
                "method": "check",
                "project_dir": str(self.project_dir),
                "timeout_seconds": self.timeout_seconds,
                "lean_code": sanitized.code,
            }

            try:
                _write_json_line(process, request)
                line = _readline_with_timeout(process, self.timeout_seconds)
            except TimeoutError:
                elapsed = time.monotonic() - start
                self._restart_worker()
                return LeanCheckResult(
                    status=LeanCheckStatus.TIMEOUT,
                    passed=False,
                    stdout="",
                    stderr="Worker check timed out",
                    command=tuple(self.worker_command),
                    timeout_seconds=self.timeout_seconds,
                    returncode=None,
                    elapsed_seconds=elapsed,
                    project_dir=str(self.project_dir),
                    candidate_path=None,
                    sanitized_code=sanitized.code,
                    message="Lean worker check timed out",
                    checker_backend=self.name,
                    checker_command_kind="worker",
                )
            except Exception as exc:
                elapsed = time.monotonic() - start
                returncode = process.poll()
                self._restart_worker()
                return _failed_result(
                    status=LeanCheckStatus.OTHER_ERROR,
                    command=self.worker_command,
                    timeout_seconds=self.timeout_seconds,
                    elapsed_seconds=elapsed,
                    project_dir=self.project_dir,
                    sanitized_code=sanitized.code,
                    stderr=str(exc),
                    message="Lean worker protocol failed",
                    returncode=returncode,
                )

            elapsed = time.monotonic() - start
            response = _parse_response_line(line)
            result = _response_to_result(
                response,
                request_id=request_id,
                command=self.worker_command,
                timeout_seconds=self.timeout_seconds,
                elapsed_seconds=elapsed,
                project_dir=self.project_dir,
                sanitized_code=sanitized.code,
            )
            self._checks_since_start += 1
            returncode = _immediate_returncode(process)
            if returncode is not None:
                self._restart_worker()
                return _failed_result(
                    status=LeanCheckStatus.OTHER_ERROR,
                    command=self.worker_command,
                    timeout_seconds=self.timeout_seconds,
                    elapsed_seconds=elapsed,
                    project_dir=self.project_dir,
                    sanitized_code=sanitized.code,
                    stderr="Lean worker exited after check response",
                    message="Lean worker protocol violation",
                    returncode=returncode,
                )
            if result.status in {LeanCheckStatus.TIMEOUT, LeanCheckStatus.OTHER_ERROR}:
                if _is_protocol_failure(result):
                    self._restart_worker()
            return result

    def close(self) -> None:
        with self._lock:
            self._terminate_worker()

    def _ensure_worker(self) -> subprocess.Popen[str]:
        if _process_running(self._process):
            return self._process

        self._process = subprocess.Popen(
            self.worker_command,
            cwd=str(self.project_dir),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=_worker_environment(self.project_dir),
        )
        self._checks_since_start = 0
        try:
            _ping_worker(self._process, self.startup_timeout_seconds)
        except Exception:
            self._terminate_worker()
            raise
        return self._process

    def _restart_worker(self) -> None:
        self._terminate_worker()
        self._process = None
        self._checks_since_start = 0

    def _terminate_worker(self) -> None:
        process = self._process
        if process is None:
            return
        self._process = None
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=self.startup_timeout_seconds)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=1)
        finally:
            _close_pipe(process.stdin)
            _close_pipe(process.stdout)
            _close_pipe(process.stderr)


def _response_to_result(
    response: Mapping[str, Any] | None,
    *,
    request_id: str,
    command: Sequence[str],
    timeout_seconds: float,
    elapsed_seconds: float,
    project_dir: Path,
    sanitized_code: str,
) -> LeanCheckResult:
    if response is None:
        return _failed_result(
            status=LeanCheckStatus.OTHER_ERROR,
            command=command,
            timeout_seconds=timeout_seconds,
            elapsed_seconds=elapsed_seconds,
            project_dir=project_dir,
            sanitized_code=sanitized_code,
            stderr="Invalid JSON from Lean worker",
            message="Lean worker returned invalid JSON",
        )

    if response.get("id") != request_id:
        return _failed_result(
            status=LeanCheckStatus.OTHER_ERROR,
            command=command,
            timeout_seconds=timeout_seconds,
            elapsed_seconds=elapsed_seconds,
            project_dir=project_dir,
            sanitized_code=sanitized_code,
            stderr="Lean worker response id did not match request id",
            message="Lean worker protocol violation",
        )

    raw_status = response.get("status")
    try:
        status = LeanCheckStatus(str(raw_status))
    except ValueError:
        return _failed_result(
            status=LeanCheckStatus.OTHER_ERROR,
            command=command,
            timeout_seconds=timeout_seconds,
            elapsed_seconds=elapsed_seconds,
            project_dir=project_dir,
            sanitized_code=sanitized_code,
            stderr=f"Invalid Lean worker status: {raw_status!r}",
            message="Lean worker returned invalid status",
        )

    raw_passed = response.get("passed", False)
    if not isinstance(raw_passed, bool):
        return _failed_result(
            status=LeanCheckStatus.OTHER_ERROR,
            command=command,
            timeout_seconds=timeout_seconds,
            elapsed_seconds=elapsed_seconds,
            project_dir=project_dir,
            sanitized_code=sanitized_code,
            stderr="Lean worker passed field must be boolean",
            message="Lean worker protocol violation",
        )
    if raw_passed and status != LeanCheckStatus.PASS_WITH_SORRY:
        return _failed_result(
            status=LeanCheckStatus.OTHER_ERROR,
            command=command,
            timeout_seconds=timeout_seconds,
            elapsed_seconds=elapsed_seconds,
            project_dir=project_dir,
            sanitized_code=sanitized_code,
            stderr="Lean worker set passed=true for a failing status",
            message="Lean worker protocol violation",
        )
    if status == LeanCheckStatus.PASS_WITH_SORRY and not raw_passed:
        return _failed_result(
            status=LeanCheckStatus.OTHER_ERROR,
            command=command,
            timeout_seconds=timeout_seconds,
            elapsed_seconds=elapsed_seconds,
            project_dir=project_dir,
            sanitized_code=sanitized_code,
            stderr="Lean worker returned PASS_WITH_SORRY with passed=false",
            message="Lean worker protocol violation",
        )

    passed = raw_passed
    stdout = _coerce_text(response.get("stdout"))
    stderr = _coerce_text(response.get("stderr"))
    returncode = response.get("returncode")
    if returncode is not None and not isinstance(returncode, int):
        return _failed_result(
            status=LeanCheckStatus.OTHER_ERROR,
            command=command,
            timeout_seconds=timeout_seconds,
            elapsed_seconds=elapsed_seconds,
            project_dir=project_dir,
            sanitized_code=sanitized_code,
            stderr="Lean worker returncode must be integer or null",
            message="Lean worker protocol violation",
        )
    if returncode not in (None, 0) and passed:
        return _failed_result(
            status=LeanCheckStatus.OTHER_ERROR,
            command=command,
            timeout_seconds=timeout_seconds,
            elapsed_seconds=elapsed_seconds,
            project_dir=project_dir,
            sanitized_code=sanitized_code,
            stderr="Lean worker returned nonzero exit with passed=true",
            message="Lean worker protocol violation",
            returncode=returncode,
        )

    return LeanCheckResult(
        status=status,
        passed=passed,
        stdout=stdout,
        stderr=stderr,
        command=tuple(command),
        timeout_seconds=timeout_seconds,
        returncode=returncode,
        elapsed_seconds=elapsed_seconds,
        project_dir=str(project_dir),
        candidate_path=_optional_text(response.get("candidate_path")),
        sanitized_code=sanitized_code,
        message=_optional_text(response.get("message")) or status.value,
        checker_backend="worker",
        checker_command_kind="worker",
    )


def _failed_result(
    *,
    status: LeanCheckStatus,
    command: Sequence[str],
    timeout_seconds: float,
    elapsed_seconds: float,
    project_dir: Path,
    sanitized_code: str,
    stderr: str,
    message: str,
    returncode: int | None = None,
) -> LeanCheckResult:
    return LeanCheckResult(
        status=status,
        passed=False,
        stdout="",
        stderr=stderr,
        command=tuple(command),
        timeout_seconds=timeout_seconds,
        returncode=returncode,
        elapsed_seconds=elapsed_seconds,
        project_dir=str(project_dir),
        candidate_path=None,
        sanitized_code=sanitized_code,
        message=message,
        checker_backend="worker",
        checker_command_kind="worker",
    )


def _normalize_command(command: str | Sequence[str]) -> tuple[str, ...]:
    if isinstance(command, str):
        parts = tuple(shlex.split(command))
    else:
        parts = tuple(str(part) for part in command)
    if not parts:
        raise ValueError("AI4MATH_LEAN_WORKER_COMMAND cannot be empty")
    return parts


def _write_json_line(process: subprocess.Popen[str], payload: Mapping[str, Any]) -> None:
    if process.poll() is not None:
        raise RuntimeError("Lean worker process is not running")
    if process.stdin is None:
        raise RuntimeError("Lean worker stdin is closed")
    process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
    process.stdin.flush()


def _ping_worker(process: subprocess.Popen[str], timeout_seconds: float) -> None:
    request_id = str(uuid.uuid4())
    _write_json_line(process, {"id": request_id, "method": "ping"})
    line = _readline_with_timeout(process, timeout_seconds)
    response = _parse_response_line(line)
    if response is None:
        raise RuntimeError("Lean worker returned invalid startup JSON")
    if response.get("id") != request_id or response.get("ready") is not True:
        raise RuntimeError("Lean worker failed startup readiness check")


def _readline_with_timeout(process: subprocess.Popen[str], timeout_seconds: float) -> str:
    if process.stdout is None:
        raise RuntimeError("Lean worker stdout is closed")

    line_holder: list[str] = []
    error_holder: list[BaseException] = []

    def read_line() -> None:
        try:
            line_holder.append(process.stdout.readline())
        except BaseException as exc:  # pragma: no cover - defensive pipe handling
            error_holder.append(exc)

    reader = threading.Thread(target=read_line, daemon=True)
    reader.start()
    reader.join(timeout_seconds)
    if reader.is_alive():
        raise TimeoutError("Lean worker check timed out")
    if error_holder:
        raise RuntimeError(str(error_holder[0]))
    if not line_holder or line_holder[0] == "":
        raise RuntimeError("Lean worker exited without a response")
    return line_holder[0]


def _parse_response_line(line: str) -> Mapping[str, Any] | None:
    try:
        response = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(response, Mapping):
        return None
    return response


def _process_running(process: subprocess.Popen[str] | None) -> bool:
    return process is not None and process.poll() is None


def _immediate_returncode(process: subprocess.Popen[str]) -> int | None:
    returncode = process.poll()
    if returncode is not None:
        return returncode
    try:
        process.wait(timeout=0.01)
    except subprocess.TimeoutExpired:
        return None
    return process.returncode


def _worker_environment(project_dir: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for name in ("PATH", "HOME", "ELAN_HOME", "LAKE_HOME", "LANG", "LC_ALL"):
        value = os.environ.get(name)
        if value:
            env[name] = value
    env["AI4MATH_LEAN_PROJECT_DIR"] = str(project_dir)
    return env


def _is_protocol_failure(result: LeanCheckResult) -> bool:
    message = result.message.lower()
    return "protocol" in message or "invalid" in message or "worker returned" in message


def _coerce_text(value: object) -> str:
    if value is None:
        return ""
    return str(value)


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text or None


def _close_pipe(pipe: object) -> None:
    close = getattr(pipe, "close", None)
    if close is not None:
        close()
