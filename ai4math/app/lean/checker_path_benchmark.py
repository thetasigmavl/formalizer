"""Offline benchmark for Lean checker command paths.

This tool measures only direct checker commands. It does not call the
formalization pipeline, live providers, Loogle, review endpoints, or trusted
write paths. Real Lean/Lake execution is opt-in with ``--run-real``.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from app.lean.checker import (
    DEFAULT_TIMEOUT_SECONDS,
    DIRECT_LEAN_COMMAND_KIND,
    LAKE_ENV_LEAN_COMMAND_KIND,
    PROJECT_DIR,
)
from app.lean.parser import LeanCheckStatus, classify_lean_output


JsonDict = dict[str, Any]
BenchmarkRunner = Callable[
    [Sequence[str], Path, float],
    subprocess.CompletedProcess[str],
]
DEFAULT_REPORT_PATH = Path("benchmarks/reports/lean-checker-path-benchmark.json")
CHECKER_PATH_BENCHMARK_SCOPE = (
    "Lean checker command-path benchmark only; no /formalize, LLM provider, "
    "Loogle, review endpoint, or trusted write path"
)
CLASSIFICATION_DRY_RUN = "DRY_RUN"
CLASSIFICATION_SKIPPED = "SKIPPED"
CLASSIFICATION_NONZERO = "NONZERO_EXIT"


@dataclass(frozen=True)
class CheckerPathBenchmarkCase:
    id: str
    description: str
    command_kind: str
    imports: tuple[str, ...]
    lean_code: str
    heavy: bool = False

    def to_dict(self) -> JsonDict:
        data = asdict(self)
        data["imports"] = list(self.imports)
        return data


@dataclass(frozen=True)
class CheckerPathBenchmarkConfig:
    output_path: str | None = str(DEFAULT_REPORT_PATH)
    markdown_output_path: str | None = None
    project_dir: str | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    repeats: int = 1
    run_real: bool = False
    include_mathlib_heavy: bool = False

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.repeats < 1:
            raise ValueError("repeats must be at least 1")

    def to_report_dict(self) -> JsonDict:
        return {
            "output_path": self.output_path,
            "markdown_output_path": self.markdown_output_path,
            "project_dir": self.project_dir,
            "timeout_seconds": self.timeout_seconds,
            "repeats": self.repeats,
            "run_real": self.run_real,
            "include_mathlib_heavy": self.include_mathlib_heavy,
            "runner_scope": CHECKER_PATH_BENCHMARK_SCOPE,
        }


def default_checker_path_cases() -> tuple[CheckerPathBenchmarkCase, ...]:
    nat_eq_self_init = """\
import Init

set_option autoImplicit false

theorem checker_path_nat_eq_self (n : Nat) : n = n := by
  sorry
"""
    nat_eq_self_std = """\
import Std

set_option autoImplicit false

theorem checker_path_nat_eq_self_std (n : Nat) : n = n := by
  sorry
"""
    nat_eq_self_mathlib = """\
import Mathlib

set_option autoImplicit false

theorem checker_path_nat_eq_self_mathlib (n : Nat) : n = n := by
  sorry
"""
    return (
        CheckerPathBenchmarkCase(
            id="direct_init_nat_eq",
            description="direct lean with import Init and Nat equality",
            command_kind=DIRECT_LEAN_COMMAND_KIND,
            imports=("Init",),
            lean_code=nat_eq_self_init,
        ),
        CheckerPathBenchmarkCase(
            id="lake_init_nat_eq",
            description="lake env lean with import Init and Nat equality",
            command_kind=LAKE_ENV_LEAN_COMMAND_KIND,
            imports=("Init",),
            lean_code=nat_eq_self_init,
        ),
        CheckerPathBenchmarkCase(
            id="lake_std_nat_eq",
            description="lake env lean with import Std and Nat equality",
            command_kind=LAKE_ENV_LEAN_COMMAND_KIND,
            imports=("Std",),
            lean_code=nat_eq_self_std,
        ),
        CheckerPathBenchmarkCase(
            id="lake_mathlib_nat_eq_heavy",
            description="explicit heavy Mathlib import benchmark; opt-in only",
            command_kind=LAKE_ENV_LEAN_COMMAND_KIND,
            imports=("Mathlib",),
            lean_code=nat_eq_self_mathlib,
            heavy=True,
        ),
    )


def run_checker_path_benchmark(
    config: CheckerPathBenchmarkConfig,
    *,
    runner: BenchmarkRunner | None = None,
    cases: Sequence[CheckerPathBenchmarkCase] | None = None,
) -> JsonDict:
    selected_cases = [
        case
        for case in (cases or default_checker_path_cases())
        if config.include_mathlib_heavy or not case.heavy
    ]
    started_at = _utc_now_iso()
    run_rows: list[JsonDict] = []
    for case in selected_cases:
        for repeat_index in range(1, config.repeats + 1):
            run_rows.append(
                run_checker_path_case(
                    case,
                    config,
                    repeat_index=repeat_index,
                    runner=runner,
                )
            )

    report = {
        "timestamp": _utc_now_iso(),
        "started_at": started_at,
        "finished_at": _utc_now_iso(),
        "config": config.to_report_dict(),
        "safety": {
            "scope": CHECKER_PATH_BENCHMARK_SCOPE,
            "does_not_call": [
                "/formalize",
                "LLM providers",
                "Loogle",
                "review endpoints",
            ],
            "trusted_write_boundary": "unchanged; no trusted data is written",
            "mathlib_heavy_default": "disabled unless --include-mathlib-heavy is passed",
        },
        "cases": [case.to_dict() for case in selected_cases],
        "runs": run_rows,
        "metrics": compute_checker_path_metrics(run_rows),
    }
    return report


def run_checker_path_case(
    case: CheckerPathBenchmarkCase,
    config: CheckerPathBenchmarkConfig,
    *,
    repeat_index: int,
    runner: BenchmarkRunner | None = None,
) -> JsonDict:
    if not config.run_real:
        command = _planned_command(case, "Candidate.lean")
        return _skipped_run(
            case,
            config,
            repeat_index=repeat_index,
            command=command,
            classification=CLASSIFICATION_DRY_RUN,
            message="dry run; pass --run-real to execute lean/lake",
        )

    availability_skip = _availability_skip(case, config, runner=runner)
    if availability_skip is not None:
        return _skipped_run(
            case,
            config,
            repeat_index=repeat_index,
            command=_planned_command(case, "Candidate.lean"),
            classification=CLASSIFICATION_SKIPPED,
            message=availability_skip,
        )

    resolved_project_dir = _resolve_project_dir(config.project_dir)
    base_dir = resolved_project_dir if case.command_kind == LAKE_ENV_LEAN_COMMAND_KIND else None
    temp_parent = base_dir / ".ai4math_bench_tmp" if base_dir is not None else Path(tempfile.gettempdir())
    temp_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="checker_path_", dir=temp_parent) as tmp_dir:
        candidate_path = Path(tmp_dir) / "Candidate.lean"
        candidate_path.write_text(case.lean_code, encoding="utf-8")
        cwd = resolved_project_dir if case.command_kind == LAKE_ENV_LEAN_COMMAND_KIND else Path(tmp_dir)
        lean_arg = (
            candidate_path.relative_to(resolved_project_dir).as_posix()
            if case.command_kind == LAKE_ENV_LEAN_COMMAND_KIND
            else candidate_path.name
        )
        command = _planned_command(case, lean_arg)
        return _execute_command(
            case,
            config,
            repeat_index=repeat_index,
            command=command,
            cwd=cwd,
            runner=runner or _run_subprocess,
        )


def compute_checker_path_metrics(runs: Sequence[Mapping[str, Any]]) -> JsonDict:
    by_case: list[JsonDict] = []
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for run in runs:
        grouped.setdefault(str(run.get("case_id")), []).append(run)
    for case_id, rows in sorted(grouped.items()):
        durations = [
            float(row["duration_seconds"])
            for row in rows
            if isinstance(row.get("duration_seconds"), int | float)
        ]
        by_case.append(
            {
                "case_id": case_id,
                "run_count": len(rows),
                "classifications": sorted(
                    {str(row.get("classification")) for row in rows}
                ),
                "duration_seconds_avg": (
                    sum(durations) / len(durations) if durations else None
                ),
            }
        )
    return {
        "total_runs": len(runs),
        "passed_runs": sum(
            1
            for run in runs
            if run.get("classification") == LeanCheckStatus.PASS_WITH_SORRY.value
        ),
        "skipped_runs": sum(
            1
            for run in runs
            if run.get("classification") in {CLASSIFICATION_DRY_RUN, CLASSIFICATION_SKIPPED}
        ),
        "timeout_runs": sum(
            1 for run in runs if run.get("classification") == LeanCheckStatus.TIMEOUT.value
        ),
        "nonzero_runs": sum(
            1 for run in runs if run.get("classification") == CLASSIFICATION_NONZERO
        ),
        "by_case": by_case,
    }


def write_json_report(report: Mapping[str, Any], output_path: str | Path) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def render_markdown_report(report: Mapping[str, Any]) -> str:
    lines = [
        "# Lean Checker Path Benchmark",
        "",
        f"Scope: {CHECKER_PATH_BENCHMARK_SCOPE}",
        "",
        "| Case | Command Kind | Imports | Classification | Seconds | Exit |",
        "|---|---|---|---:|---:|---:|",
    ]
    for row in report.get("runs") or []:
        imports = ", ".join(row.get("imports") or [])
        seconds = _format_seconds(row.get("duration_seconds"))
        exit_status = row.get("exit_status")
        lines.append(
            "| {case} | {kind} | {imports} | {classification} | {seconds} | {exit} |".format(
                case=row.get("case_id"),
                kind=row.get("command_kind"),
                imports=imports,
                classification=row.get("classification"),
                seconds=seconds,
                exit="" if exit_status is None else exit_status,
            )
        )
    lines.append("")
    return "\n".join(lines)


def write_markdown_report(report: Mapping[str, Any], output_path: str | Path) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown_report(report), encoding="utf-8")


def print_summary(report: Mapping[str, Any]) -> None:
    metrics = report.get("metrics") or {}
    print("Lean checker path benchmark")
    print(f"scope: {CHECKER_PATH_BENCHMARK_SCOPE}")
    print(f"run_real: {(report.get('config') or {}).get('run_real')}")
    print(f"include_mathlib_heavy: {(report.get('config') or {}).get('include_mathlib_heavy')}")
    print(f"total_runs: {metrics.get('total_runs')}")
    print(f"passed_runs: {metrics.get('passed_runs')}")
    print(f"skipped_runs: {metrics.get('skipped_runs')}")
    for row in report.get("runs") or []:
        print(
            "case={case} kind={kind} imports={imports} classification={classification} "
            "seconds={seconds} exit={exit_status} message={message}".format(
                case=row.get("case_id"),
                kind=row.get("command_kind"),
                imports=",".join(row.get("imports") or []),
                classification=row.get("classification"),
                seconds=_format_seconds(row.get("duration_seconds")),
                exit_status=row.get("exit_status"),
                message=row.get("message"),
            )
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        config = CheckerPathBenchmarkConfig(
            output_path=args.output,
            markdown_output_path=args.markdown_output,
            project_dir=args.project_dir,
            timeout_seconds=args.timeout,
            repeats=args.repeats,
            run_real=args.run_real,
            include_mathlib_heavy=args.include_mathlib_heavy,
        )
        report = run_checker_path_benchmark(config)
        if args.output:
            write_json_report(report, args.output)
            print(f"Wrote Lean checker path benchmark JSON report to {args.output}")
        if args.markdown_output:
            write_markdown_report(report, args.markdown_output)
            print(
                "Wrote Lean checker path benchmark Markdown report to "
                f"{args.markdown_output}"
            )
        print_summary(report)
    except Exception as exc:
        print(f"checker path benchmark error: {exc}", file=sys.stderr)
        return 1
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark direct lean vs lake env lean checker paths. Defaults to "
            "dry-run and does not execute Lean/Lake unless --run-real is passed."
        )
    )
    parser.add_argument(
        "--run-real",
        action="store_true",
        help="Execute real Lean/Lake commands. Default is dry-run only.",
    )
    parser.add_argument(
        "--include-mathlib-heavy",
        action="store_true",
        help="Include the explicit import Mathlib benchmark. Default excludes it.",
    )
    parser.add_argument(
        "--project-dir",
        default=None,
        help=f"Lake project directory for lake env lean cases. Defaults to {PROJECT_DIR}.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Per-command timeout in seconds.",
    )
    parser.add_argument("--repeats", type=int, default=1, help="Repeat count per case.")
    parser.add_argument(
        "--output",
        default=str(DEFAULT_REPORT_PATH),
        help="JSON output path. Use an empty string to skip writing.",
    )
    parser.add_argument(
        "--markdown-output",
        default=None,
        help="Optional Markdown output path.",
    )
    return parser


def _execute_command(
    case: CheckerPathBenchmarkCase,
    config: CheckerPathBenchmarkConfig,
    *,
    repeat_index: int,
    command: Sequence[str],
    cwd: Path,
    runner: BenchmarkRunner,
) -> JsonDict:
    started = time.monotonic()
    try:
        completed = runner(command, cwd, config.timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        duration = time.monotonic() - started
        return _run_row(
            case,
            config,
            repeat_index=repeat_index,
            command=command,
            classification=LeanCheckStatus.TIMEOUT.value,
            duration_seconds=duration,
            exit_status=None,
            stdout=_coerce_output(exc.stdout),
            stderr=_coerce_output(exc.stderr),
            message="Lean command timed out",
        )
    except FileNotFoundError as exc:
        duration = time.monotonic() - started
        return _run_row(
            case,
            config,
            repeat_index=repeat_index,
            command=command,
            classification=CLASSIFICATION_SKIPPED,
            duration_seconds=duration,
            exit_status=None,
            stdout="",
            stderr=str(exc),
            message="Lean/Lake executable not found",
        )

    duration = time.monotonic() - started
    stdout = _coerce_output(completed.stdout)
    stderr = _coerce_output(completed.stderr)
    classification = _benchmark_classification(stdout, stderr, completed.returncode)
    return _run_row(
        case,
        config,
        repeat_index=repeat_index,
        command=command,
        classification=classification,
        duration_seconds=duration,
        exit_status=completed.returncode,
        stdout=stdout,
        stderr=stderr,
        message=classification,
    )


def _benchmark_classification(stdout: str, stderr: str, returncode: int | None) -> str:
    status = classify_lean_output(stdout, stderr, returncode)
    if status == LeanCheckStatus.OTHER_ERROR and returncode not in (None, 0):
        return CLASSIFICATION_NONZERO
    return status.value


def _skipped_run(
    case: CheckerPathBenchmarkCase,
    config: CheckerPathBenchmarkConfig,
    *,
    repeat_index: int,
    command: Sequence[str],
    classification: str,
    message: str,
) -> JsonDict:
    return _run_row(
        case,
        config,
        repeat_index=repeat_index,
        command=command,
        classification=classification,
        duration_seconds=0.0,
        exit_status=None,
        stdout="",
        stderr="",
        message=message,
    )


def _run_row(
    case: CheckerPathBenchmarkCase,
    config: CheckerPathBenchmarkConfig,
    *,
    repeat_index: int,
    command: Sequence[str],
    classification: str,
    duration_seconds: float,
    exit_status: int | None,
    stdout: str,
    stderr: str,
    message: str,
) -> JsonDict:
    return {
        "case_id": case.id,
        "description": case.description,
        "repeat_index": repeat_index,
        "command_kind": case.command_kind,
        "imports": list(case.imports),
        "command": list(command),
        "duration_seconds": duration_seconds,
        "exit_status": exit_status,
        "classification": classification,
        "stdout_preview": _preview(stdout),
        "stderr_preview": _preview(stderr),
        "timeout_seconds": config.timeout_seconds,
        "heavy": case.heavy,
        "message": message,
    }


def _availability_skip(
    case: CheckerPathBenchmarkCase,
    config: CheckerPathBenchmarkConfig,
    *,
    runner: BenchmarkRunner | None,
) -> str | None:
    if runner is not None:
        return None
    if case.command_kind == DIRECT_LEAN_COMMAND_KIND:
        if shutil.which("lean") is None:
            return "lean executable not found on PATH"
        return None
    if case.command_kind == LAKE_ENV_LEAN_COMMAND_KIND:
        if shutil.which("lake") is None:
            return "lake executable not found on PATH"
        project_dir = _resolve_project_dir(config.project_dir)
        missing = _missing_lake_project_files(project_dir)
        if missing:
            return (
                f"Lake project directory {project_dir} is missing required file(s): "
                + ", ".join(missing)
            )
        return None
    return f"unsupported command kind {case.command_kind!r}"


def _missing_lake_project_files(project_dir: Path) -> list[str]:
    missing = [
        name
        for name in ("lean-toolchain", "lake-manifest.json")
        if not (project_dir / name).is_file()
    ]
    if not (project_dir / "lakefile.toml").is_file() and not (
        project_dir / "lakefile.lean"
    ).is_file():
        missing.append("lakefile.toml or lakefile.lean")
    return missing


def _planned_command(case: CheckerPathBenchmarkCase, lean_arg: str) -> tuple[str, ...]:
    if case.command_kind == DIRECT_LEAN_COMMAND_KIND:
        return ("lean", lean_arg)
    if case.command_kind == LAKE_ENV_LEAN_COMMAND_KIND:
        return ("lake", "env", "lean", lean_arg)
    raise ValueError(f"unsupported command kind {case.command_kind!r}")


def _resolve_project_dir(project_dir: str | None) -> Path:
    return Path(project_dir).expanduser() if project_dir else PROJECT_DIR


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


def _preview(value: str, *, max_chars: int = 500) -> str:
    if len(value) <= max_chars:
        return value
    return value[:max_chars] + "...<truncated>"


def _format_seconds(value: object) -> str:
    if isinstance(value, int | float):
        return f"{float(value):.3f}"
    return "n/a"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


if __name__ == "__main__":
    raise SystemExit(main())
