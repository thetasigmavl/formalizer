"""Direct Lean checker benchmark for operator-owned runtime experiments."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from app.lean.checker import (
    DEFAULT_LEAN_CHECKER_BACKEND,
    DEFAULT_TIMEOUT_SECONDS,
    LEAN_CHECKER_BACKEND_ENV,
    LEAN_PROJECT_DIR_ENV,
    LeanCheckResult,
    check_lean_candidate,
)
from app.lean.imports import (
    DEFAULT_LEAN_IMPORT_STRATEGY,
    GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
    LEAN_IMPORT_STRATEGY_ENV,
    normalize_import_strategy,
)


JsonDict = dict[str, Any]
CheckCallable = Callable[..., LeanCheckResult]
DEFAULT_REPORT_PATH = Path("benchmarks/reports/p2c7-lean-import-strategy.json")
DEFAULT_STRATEGIES = (
    DEFAULT_LEAN_IMPORT_STRATEGY,
    GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
)
DIRECT_CHECKER_SCOPE = (
    "direct Lean checker benchmark only; no live /formalize, LLM provider, "
    "Loogle, review endpoint, or trusted write path"
)
DECISION_CANDIDATE_FOR_OPT_IN = "candidate_for_opt_in"
DECISION_FALLBACK_REQUIRED = "fallback_required"
DECISION_NOT_READY = "not_ready"
_PASS_STATUS = "PASS_WITH_SORRY"


@dataclass(frozen=True)
class DirectBenchmarkCase:
    id: str
    description: str
    lean_code: str
    candidate_name: str | None = None
    import_expectation: str = "measure"

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class DirectBenchmarkConfig:
    output_path: str | None = str(DEFAULT_REPORT_PATH)
    project_dir: str | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    backend_name: str = DEFAULT_LEAN_CHECKER_BACKEND
    import_strategies: tuple[str, ...] = DEFAULT_STRATEGIES
    repeats: int = 1
    case_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.repeats < 1:
            raise ValueError("repeats must be at least 1")
        normalized_strategies = tuple(
            normalize_import_strategy(strategy) for strategy in self.import_strategies
        )
        object.__setattr__(self, "import_strategies", normalized_strategies)

    def to_report_dict(self) -> JsonDict:
        return {
            "output_path": self.output_path,
            "project_dir": self.project_dir,
            "timeout_seconds": self.timeout_seconds,
            "backend_name": self.backend_name,
            "import_strategies": list(self.import_strategies),
            "repeats": self.repeats,
            "case_ids": list(self.case_ids),
            "runner_scope": DIRECT_CHECKER_SCOPE,
        }


def default_benchmark_cases() -> tuple[DirectBenchmarkCase, ...]:
    """Return controlled theorem-statement checks for import-strategy timing."""

    return (
        DirectBenchmarkCase(
            id="init_true",
            description="Minimal theorem statement with a safe Init import.",
            candidate_name="p2c5_init_true",
            import_expectation="expected narrow generated-import pass",
            lean_code="""\
import Init

set_option autoImplicit false

theorem p2c5_init_true : True := by
  sorry
""",
        ),
        DirectBenchmarkCase(
            id="nat_identity",
            description="Nat statement with a narrow Mathlib import.",
            candidate_name="p2c5_nat_identity",
            import_expectation="expected narrow generated-import pass",
            lean_code="""\
import Mathlib.Data.Nat.Basic

set_option autoImplicit false

theorem p2c5_nat_identity (n : Nat) : n = n := by
  sorry
""",
        ),
        DirectBenchmarkCase(
            id="nat_arithmetic",
            description="Nat arithmetic theorem-statement candidate with addition.",
            candidate_name="p2c7_nat_zero_add",
            import_expectation="expected narrow generated-import pass",
            lean_code="""\
import Mathlib.Data.Nat.Basic

set_option autoImplicit false

theorem p2c7_nat_zero_add (n : Nat) : 0 + n = n := by
  sorry
""",
        ),
        DirectBenchmarkCase(
            id="finset_odd_sum",
            description=(
                "Production-shaped finite-sum statement with generated imports "
                "that may need Mathlib fallback."
            ),
            candidate_name="p2c5_sum_first_n_odd_numbers",
            import_expectation="measure; finite sums may still need fallback",
            lean_code="""\
import Mathlib.Algebra.BigOperators.Ring.Finset
import Mathlib.Data.Finset.Range
import Mathlib.Data.Nat.Basic

set_option autoImplicit false

theorem p2c5_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
""",
        ),
        DirectBenchmarkCase(
            id="int_arithmetic",
            description="Simple Int arithmetic theorem-statement candidate.",
            candidate_name="p2c7_int_add_comm",
            import_expectation="expected narrow generated-import pass",
            lean_code="""\
import Mathlib.Data.Int.Basic

set_option autoImplicit false

theorem p2c7_int_add_comm (a b : Int) : a + b = b + a := by
  sorry
""",
        ),
        DirectBenchmarkCase(
            id="list_append_nil",
            description="Simple List theorem-statement candidate.",
            candidate_name="p2c7_list_append_nil",
            import_expectation="expected narrow generated-import pass",
            lean_code="""\
import Mathlib.Data.List.Basic

set_option autoImplicit false

theorem p2c7_list_append_nil {alpha : Type} (xs : List alpha) :
    xs ++ [] = xs := by
  sorry
""",
        ),
        DirectBenchmarkCase(
            id="function_injective_comp",
            description="Simple function theorem-statement candidate.",
            candidate_name="p2c7_function_injective_comp",
            import_expectation="expected narrow generated-import pass",
            lean_code="""\
import Mathlib.Logic.Function.Basic

set_option autoImplicit false

theorem p2c7_function_injective_comp {alpha beta gamma : Type}
    {f : alpha -> beta} {g : beta -> gamma}
    (hf : Function.Injective f) (hg : Function.Injective g) :
    Function.Injective (fun x => g (f x)) := by
  sorry
""",
        ),
        DirectBenchmarkCase(
            id="generated_import_fallback_probe",
            description=(
                "Realistic theorem statement with a safe but intentionally "
                "too-narrow generated import, expected to require full Mathlib fallback."
            ),
            candidate_name="p2c7_finset_sum_bad_narrow_import",
            import_expectation="expected fallback; safe module token is intentionally incomplete",
            lean_code="""\
import Mathlib.Data.Nat.Basic

set_option autoImplicit false

theorem p2c7_finset_sum_bad_narrow_import (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
""",
        ),
        DirectBenchmarkCase(
            id="invalid_import_module_fallback",
            description=(
                "Theorem statement with a safe-looking but nonexistent generated "
                "import module; the checker must use Mathlib fallback."
            ),
            candidate_name="p2c7_invalid_import_module_fallback",
            import_expectation="expected fallback; invalid safe module must not bypass fallback",
            lean_code="""\
import Mathlib.Ai4Math.GeneratedImportProbe.DoesNotExist

set_option autoImplicit false

theorem p2c7_invalid_import_module_fallback (n : Nat) : n = n := by
  sorry
""",
        ),
    )


def run_direct_benchmark(
    config: DirectBenchmarkConfig,
    *,
    checker: CheckCallable = check_lean_candidate,
    cases: Sequence[DirectBenchmarkCase] | None = None,
) -> JsonDict:
    selected_cases = select_cases(cases or default_benchmark_cases(), config.case_ids)
    runs: list[JsonDict] = []

    for strategy in config.import_strategies:
        for case in selected_cases:
            for repeat_index in range(1, config.repeats + 1):
                result = checker(
                    case.lean_code,
                    project_dir=config.project_dir,
                    timeout_seconds=config.timeout_seconds,
                    backend_name=config.backend_name,
                    import_strategy=strategy,
                )
                runs.append(run_result_to_dict(case, strategy, repeat_index, result))

    metrics = compute_metrics(runs)
    summary = compute_summary(runs)
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "config": config.to_report_dict(),
        "safety": {
            "scope": "direct Lean checker benchmark",
            "does_not_call": ["/formalize", "LLM providers", "Loogle", "review endpoints"],
            "trusted_write_boundary": "unchanged; no trusted data is written",
            "pass_rule": "reported from LeanCheckResult; only PASS_WITH_SORRY means passed",
            "latency_scope": (
                "direct checker only; does not represent live /formalize latency "
                "unless separately verified"
            ),
        },
        "cases": [case.to_dict() for case in selected_cases],
        "runs": runs,
        "metrics": metrics,
        "summary": summary,
    }


def select_cases(
    cases: Sequence[DirectBenchmarkCase],
    case_ids: Sequence[str] = (),
) -> tuple[DirectBenchmarkCase, ...]:
    if not case_ids:
        return tuple(cases)

    by_id = {case.id: case for case in cases}
    missing = [case_id for case_id in case_ids if case_id not in by_id]
    if missing:
        raise ValueError(f"Unknown benchmark case id(s): {', '.join(missing)}")
    return tuple(by_id[case_id] for case_id in case_ids)


def run_result_to_dict(
    case: DirectBenchmarkCase,
    strategy: str,
    repeat_index: int,
    result: LeanCheckResult,
) -> JsonDict:
    return {
        "case_id": case.id,
        "candidate_name": case.candidate_name or case.id,
        "description": case.description,
        "repeat_index": repeat_index,
        "import_strategy": strategy,
        "status": result.status.value,
        "classification": result.classification,
        "passed": result.passed,
        "elapsed_seconds": result.elapsed_seconds,
        "timeout_seconds": result.timeout_seconds,
        "returncode": result.returncode,
        "project_dir": result.project_dir,
        "candidate_path": result.candidate_path,
        "command": list(result.command),
        "message": result.message,
        "rejected_by_sanitizer": result.rejected_by_sanitizer,
        "sanitizer_reason": result.sanitizer_reason,
        "import_attempts": list(result.import_attempts),
        "import_fallback_used": result.import_fallback_used,
        "stderr_tail": _tail(result.stderr),
        "stdout_tail": _tail(result.stdout),
    }


def compute_metrics(runs: Sequence[Mapping[str, Any]]) -> JsonDict:
    grouped: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for run in runs:
        key = (str(run.get("case_id")), str(run.get("import_strategy")))
        grouped.setdefault(key, []).append(run)

    by_case_strategy = []
    for (case_id, strategy), strategy_runs in sorted(grouped.items()):
        elapsed_values = [
            float(run["elapsed_seconds"])
            for run in strategy_runs
            if isinstance(run.get("elapsed_seconds"), int | float)
        ]
        passed_count = sum(1 for run in strategy_runs if run.get("passed") is True)
        fallback_count = sum(
            1 for run in strategy_runs if run.get("import_fallback_used") is True
        )
        statuses = sorted({str(run.get("status")) for run in strategy_runs})
        by_case_strategy.append(
            {
                "case_id": case_id,
                "import_strategy": strategy,
                "run_count": len(strategy_runs),
                "passed_count": passed_count,
                "fallback_count": fallback_count,
                "statuses": statuses,
                "elapsed_seconds_min": min(elapsed_values) if elapsed_values else None,
                "elapsed_seconds_max": max(elapsed_values) if elapsed_values else None,
                "elapsed_seconds_avg": (
                    sum(elapsed_values) / len(elapsed_values) if elapsed_values else None
                ),
            }
        )

    return {
        "total_runs": len(runs),
        "passed_runs": sum(1 for run in runs if run.get("passed") is True),
        "fallback_runs": sum(
            1 for run in runs if run.get("import_fallback_used") is True
        ),
        "by_case_strategy": by_case_strategy,
    }


def compute_summary(runs: Sequence[Mapping[str, Any]]) -> JsonDict:
    per_case_strategy = compute_case_strategy_summary(runs)
    decisions = compute_case_decisions(per_case_strategy)
    return {
        "scope": DIRECT_CHECKER_SCOPE,
        "latency_note": (
            "Direct checker results do not represent live /formalize latency "
            "unless the live pipeline is separately benchmarked."
        ),
        "per_case_strategy": per_case_strategy,
        "case_decisions": decisions,
    }


def compute_case_strategy_summary(runs: Sequence[Mapping[str, Any]]) -> list[JsonDict]:
    grouped: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for run in runs:
        key = (str(run.get("case_id")), str(run.get("import_strategy")))
        grouped.setdefault(key, []).append(run)

    rows: list[JsonDict] = []
    for (case_id, strategy), strategy_runs in sorted(grouped.items()):
        elapsed_values = _reliable_elapsed_values(strategy_runs)
        passed_count = _passed_count(strategy_runs)
        fallback_count = _fallback_count(strategy_runs)
        failed_count = len(strategy_runs) - passed_count
        rows.append(
            {
                "case_id": case_id,
                "candidate_name": _first_nonempty(strategy_runs, "candidate_name"),
                "import_strategy": strategy,
                "run_count": len(strategy_runs),
                "passed_count": passed_count,
                "failed_count": failed_count,
                "fallback_count": fallback_count,
                "avg_seconds": (
                    sum(elapsed_values) / len(elapsed_values) if elapsed_values else None
                ),
                "statuses": sorted({str(run.get("status")) for run in strategy_runs}),
            }
        )
    return rows


def compute_case_decisions(
    per_case_strategy: Sequence[Mapping[str, Any]],
) -> list[JsonDict]:
    by_case: dict[str, dict[str, Mapping[str, Any]]] = {}
    candidate_names: dict[str, str | None] = {}
    for row in per_case_strategy:
        case_id = str(row.get("case_id"))
        strategy = str(row.get("import_strategy"))
        by_case.setdefault(case_id, {})[strategy] = row
        if row.get("candidate_name"):
            candidate_names[case_id] = str(row.get("candidate_name"))

    decisions: list[JsonDict] = []
    for case_id in sorted(by_case):
        generated = by_case[case_id].get(GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY)
        mathlib = by_case[case_id].get(DEFAULT_LEAN_IMPORT_STRATEGY)
        classification, reason = classify_case_decision(generated, mathlib)
        decisions.append(
            {
                "case_id": case_id,
                "candidate_name": candidate_names.get(case_id),
                "classification": classification,
                "reason": reason,
                "generated_avg_seconds": _optional_float(
                    generated.get("avg_seconds") if generated else None
                ),
                "mathlib_avg_seconds": _optional_float(
                    mathlib.get("avg_seconds") if mathlib else None
                ),
                "generated_statuses": list(generated.get("statuses") or [])
                if generated
                else [],
                "mathlib_statuses": list(mathlib.get("statuses") or []) if mathlib else [],
                "generated_fallback_count": int(generated.get("fallback_count") or 0)
                if generated
                else 0,
            }
        )
    return decisions


def classify_case_decision(
    generated: Mapping[str, Any] | None,
    mathlib: Mapping[str, Any] | None,
) -> tuple[str, str]:
    if generated is None or mathlib is None:
        return (
            DECISION_NOT_READY,
            "both mathlib and generated_with_mathlib_fallback results are required",
        )

    generated_runs = int(generated.get("run_count") or 0)
    mathlib_runs = int(mathlib.get("run_count") or 0)
    generated_passed = int(generated.get("passed_count") or 0)
    mathlib_passed = int(mathlib.get("passed_count") or 0)
    generated_fallback = int(generated.get("fallback_count") or 0)
    generated_statuses = {str(status) for status in generated.get("statuses") or []}
    mathlib_statuses = {str(status) for status in mathlib.get("statuses") or []}
    generated_avg = _optional_float(generated.get("avg_seconds"))
    mathlib_avg = _optional_float(mathlib.get("avg_seconds"))

    if generated_runs < 1 or mathlib_runs < 1:
        return DECISION_NOT_READY, "one or both strategies have no runs"
    if generated_passed != generated_runs or generated_statuses != {_PASS_STATUS}:
        return (
            DECISION_NOT_READY,
            "generated strategy did not produce reliable PASS_WITH_SORRY results",
        )
    if mathlib_passed != mathlib_runs or mathlib_statuses != {_PASS_STATUS}:
        return (
            DECISION_NOT_READY,
            "mathlib baseline did not produce reliable PASS_WITH_SORRY results",
        )
    if generated_fallback > 0:
        return (
            DECISION_FALLBACK_REQUIRED,
            "generated strategy succeeded only with full Mathlib fallback on at least one run",
        )
    if generated_avg is None or mathlib_avg is None:
        return DECISION_NOT_READY, "missing reliable elapsed time for comparison"
    if generated_avg < mathlib_avg:
        return (
            DECISION_CANDIDATE_FOR_OPT_IN,
            "generated strategy passed without fallback and was faster than mathlib",
        )
    return (
        DECISION_NOT_READY,
        "generated strategy passed without fallback but was not faster than mathlib",
    )


def write_json_report(report: Mapping[str, Any], output_path: str | Path) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def print_summary(report: Mapping[str, Any]) -> None:
    metrics = report.get("metrics") or {}
    print("p2c7 direct Lean checker benchmark")
    print("scope: direct checker only; not a live /formalize latency benchmark")
    print(f"total_runs: {metrics.get('total_runs')}")
    print(f"passed_runs: {metrics.get('passed_runs')}")
    print(f"fallback_runs: {metrics.get('fallback_runs')}")
    summary = report.get("summary") or {}
    for row in summary.get("per_case_strategy") or metrics.get("by_case_strategy") or []:
        print(
            "case={case_id} strategy={strategy} runs={runs} passed={passed} "
            "failed={failed} fallback={fallback} avg_seconds={avg} statuses={statuses}".format(
                case_id=row.get("case_id"),
                strategy=row.get("import_strategy"),
                runs=row.get("run_count"),
                passed=row.get("passed_count"),
                failed=row.get("failed_count", "n/a"),
                fallback=row.get("fallback_count"),
                avg=_format_seconds(
                    row.get("avg_seconds", row.get("elapsed_seconds_avg"))
                ),
                statuses=",".join(row.get("statuses") or []),
            )
        )
    for decision in summary.get("case_decisions") or []:
        print(
            "decision case={case_id} classification={classification} "
            "generated_avg={generated_avg} mathlib_avg={mathlib_avg} "
            "generated_fallback={fallback} reason={reason}".format(
                case_id=decision.get("case_id"),
                classification=decision.get("classification"),
                generated_avg=_format_seconds(decision.get("generated_avg_seconds")),
                mathlib_avg=_format_seconds(decision.get("mathlib_avg_seconds")),
                fallback=decision.get("generated_fallback_count"),
                reason=decision.get("reason"),
            )
        )


def print_case_list(cases: Sequence[DirectBenchmarkCase] | None = None) -> None:
    print("p2c7 direct Lean checker benchmark cases")
    print("scope: direct checker only; listing cases does not run Lean")
    for case in cases or default_benchmark_cases():
        print(
            "{case_id}\t{candidate_name}\t{expectation}\t{description}".format(
                case_id=case.id,
                candidate_name=case.candidate_name or case.id,
                expectation=case.import_expectation,
                description=case.description,
            )
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        if args.list_cases:
            print_case_list()
            return 0
        config = DirectBenchmarkConfig(
            output_path=args.output,
            project_dir=args.project_dir,
            timeout_seconds=args.timeout,
            backend_name=args.backend,
            import_strategies=tuple(args.strategy) or DEFAULT_STRATEGIES,
            repeats=args.repeats,
            case_ids=tuple(args.case),
        )
        report = run_direct_benchmark(config)
        if args.output:
            write_json_report(report, args.output)
            print(f"Wrote P2C.7 benchmark JSON report to {args.output}")
        print_summary(report)
    except Exception as exc:
        print(f"p2c7 benchmark error: {exc}", file=sys.stderr)
        return 1
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run operator-approved direct Lean checker benchmarks for P2C.7. "
            "This does not call /formalize, LLM providers, Loogle, or review endpoints."
        )
    )
    parser.add_argument(
        "--list-cases",
        action="store_true",
        help="Print available benchmark case ids and exit without running Lean.",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_REPORT_PATH),
        help="JSON report path. Use an empty string to skip writing.",
    )
    parser.add_argument(
        "--project-dir",
        default=None,
        help=f"Lean project directory. Defaults to ${LEAN_PROJECT_DIR_ENV} or checker default.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Per-check timeout in seconds.",
    )
    parser.add_argument(
        "--backend",
        default=DEFAULT_LEAN_CHECKER_BACKEND,
        help=f"Checker backend. Defaults to ${LEAN_CHECKER_BACKEND_ENV} or subprocess.",
    )
    parser.add_argument(
        "--strategy",
        action="append",
        default=[],
        help=(
            f"Import strategy to run. May be repeated. Defaults to "
            f"{DEFAULT_LEAN_IMPORT_STRATEGY} and "
            f"{GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY}. "
            f"Equivalent to ${LEAN_IMPORT_STRATEGY_ENV} values."
        ),
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=1,
        help="Repeat count per case and strategy.",
    )
    parser.add_argument(
        "--case",
        action="append",
        default=[],
        help="Benchmark case id to run. May be repeated. Defaults to all cases.",
    )
    return parser


def _tail(value: str, *, max_chars: int = 2000) -> str:
    if len(value) <= max_chars:
        return value
    return value[-max_chars:]


def _format_seconds(value: object) -> str:
    if isinstance(value, int | float):
        return f"{float(value):.3f}"
    return "n/a"


def _reliable_elapsed_values(strategy_runs: Sequence[Mapping[str, Any]]) -> list[float]:
    values: list[float] = []
    for run in strategy_runs:
        elapsed = run.get("elapsed_seconds")
        if not isinstance(elapsed, int | float):
            continue
        values.append(float(elapsed))
    return values


def _passed_count(strategy_runs: Sequence[Mapping[str, Any]]) -> int:
    return sum(1 for run in strategy_runs if run.get("passed") is True)


def _fallback_count(strategy_runs: Sequence[Mapping[str, Any]]) -> int:
    return sum(1 for run in strategy_runs if run.get("import_fallback_used") is True)


def _first_nonempty(
    strategy_runs: Sequence[Mapping[str, Any]],
    key: str,
) -> str | None:
    for run in strategy_runs:
        value = run.get(key)
        if value:
            return str(value)
    return None


def _optional_float(value: object) -> float | None:
    if isinstance(value, int | float):
        return float(value)
    return None


if __name__ == "__main__":
    raise SystemExit(main())
