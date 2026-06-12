"""Offline P2C.9 decision gate for Lean import-strategy benchmark reports."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.lean.direct_benchmark import (
    CASE_GROUP_HEAVY,
    CASE_GROUP_LIGHT,
    CASE_GROUP_REPRESENTATIVE,
    DECISION_CANDIDATE_FOR_OPT_IN,
    DIRECT_CHECKER_SCOPE,
    compute_case_strategy_summary,
)
from app.lean.imports import (
    DEFAULT_LEAN_IMPORT_STRATEGY,
    GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
    MATHLIB_IMPORT_STRATEGY,
)
from app.lean.parser import LeanCheckStatus


JsonDict = dict[str, Any]
P2C9_PHASE = "P2C.9"
P2C9_DECISION_LIMITED_OPT_IN = "limited_opt_in_candidate"
P2C9_DECISION_KEEP_MATHLIB = "keep_mathlib_default"
DEFAULT_MIN_SPEEDUP_RATIO = 2.0
DEFAULT_MIN_RUNS_PER_STRATEGY = 1
DEFAULT_ALLOWED_CASE_GROUPS = (CASE_GROUP_LIGHT, CASE_GROUP_REPRESENTATIVE)
VALID_DECISION_CASE_GROUPS = (
    CASE_GROUP_LIGHT,
    CASE_GROUP_REPRESENTATIVE,
    CASE_GROUP_HEAVY,
)
_PASS_STATUS = LeanCheckStatus.PASS_WITH_SORRY.value


@dataclass(frozen=True)
class ImportStrategyDecisionConfig:
    """Conservative gates for considering a limited narrow-import opt-in."""

    min_speedup_ratio: float = DEFAULT_MIN_SPEEDUP_RATIO
    min_runs_per_strategy: int = DEFAULT_MIN_RUNS_PER_STRATEGY
    allowed_case_groups: tuple[str, ...] = DEFAULT_ALLOWED_CASE_GROUPS
    require_representative_case: bool = True

    def __post_init__(self) -> None:
        if self.min_speedup_ratio <= 1.0:
            raise ValueError("min_speedup_ratio must be greater than 1.0")
        if self.min_runs_per_strategy < 1:
            raise ValueError("min_runs_per_strategy must be at least 1")
        if not self.allowed_case_groups:
            raise ValueError("allowed_case_groups must not be empty")
        object.__setattr__(
            self,
            "allowed_case_groups",
            _normalize_case_groups(self.allowed_case_groups),
        )

    def to_dict(self) -> JsonDict:
        data = asdict(self)
        data["allowed_case_groups"] = list(self.allowed_case_groups)
        return data


def analyze_import_strategy_report(
    report: Mapping[str, Any],
    *,
    config: ImportStrategyDecisionConfig | None = None,
) -> JsonDict:
    """Analyze one direct-checker benchmark report without running Lean."""

    return analyze_import_strategy_reports((report,), config=config)


def analyze_import_strategy_reports(
    reports: Sequence[Mapping[str, Any]],
    *,
    config: ImportStrategyDecisionConfig | None = None,
) -> JsonDict:
    """Return a conservative P2C.9 decision for one or more benchmark reports."""

    decision_config = config or ImportStrategyDecisionConfig()
    report_list = list(reports)
    blocking_reasons = _global_blocking_reasons(report_list)
    warnings = _global_warnings(report_list)
    runs = _combined_runs(report_list)
    case_groups = _case_group_map(report_list)
    per_case_strategy = compute_case_strategy_summary(runs)
    case_evaluations = _evaluate_cases(
        per_case_strategy,
        case_groups=case_groups,
        config=decision_config,
    )

    candidate_case_ids = [
        row["case_id"]
        for row in case_evaluations
        if row["eligible_for_limited_opt_in"] is True
    ]
    blocked_case_ids = [
        row["case_id"]
        for row in case_evaluations
        if row["eligible_for_analysis"] is True
        and row["eligible_for_limited_opt_in"] is not True
    ]
    excluded_case_ids = [
        row["case_id"]
        for row in case_evaluations
        if row["eligible_for_analysis"] is not True
    ]

    if not case_evaluations:
        blocking_reasons.append("no benchmark runs were found")
    if not any(row["eligible_for_analysis"] is True for row in case_evaluations):
        blocking_reasons.append("no benchmark cases are eligible for this decision gate")
    if not candidate_case_ids:
        blocking_reasons.append(
            "no eligible case satisfied PASS_WITH_SORRY, no-fallback, and speedup gates"
        )
    if decision_config.require_representative_case and not any(
        row["eligible_for_limited_opt_in"] is True
        and row["case_group"] == CASE_GROUP_REPRESENTATIVE
        for row in case_evaluations
    ):
        blocking_reasons.append(
            "at least one representative-group candidate is required before production opt-in"
        )

    ready = not blocking_reasons and bool(candidate_case_ids)
    decision = (
        P2C9_DECISION_LIMITED_OPT_IN if ready else P2C9_DECISION_KEEP_MATHLIB
    )

    return {
        "phase": P2C9_PHASE,
        "decision": decision,
        "ready_for_limited_opt_in": ready,
        "production_default": DEFAULT_LEAN_IMPORT_STRATEGY,
        "opt_in_strategy": GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
        "recommended_import_strategy": (
            GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY
            if ready
            else DEFAULT_LEAN_IMPORT_STRATEGY
        ),
        "recommended_scope": (
            "limited to candidate_case_ids; this is not a production default switch"
            if ready
            else "keep production on the current configured import strategy"
        ),
        "candidate_case_ids": candidate_case_ids,
        "blocked_case_ids": blocked_case_ids,
        "excluded_case_ids": excluded_case_ids,
        "blocking_reasons": _dedupe(blocking_reasons),
        "warnings": _dedupe(warnings),
        "config": decision_config.to_dict(),
        "report_metadata": [_report_metadata(report) for report in report_list],
        "case_evaluations": case_evaluations,
        "safety": {
            "scope": DIRECT_CHECKER_SCOPE,
            "does_not_call": [
                "Lean",
                "/formalize",
                "LLM providers",
                "Loogle",
                "review endpoints",
            ],
            "latency_scope": (
                "direct checker evidence only; this does not represent live "
                "/formalize latency"
            ),
            "semantic_scope": (
                "does not decide semantic equivalence; validation and human "
                "review boundaries are unchanged"
            ),
            "trusted_write_boundary": "unchanged; no trusted data is written",
            "pass_rule": "only PASS_WITH_SORRY benchmark runs count as passes",
        },
    }


def load_json_report(path: str | Path) -> JsonDict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json_report(report: Mapping[str, Any], output_path: str | Path) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def print_decision_summary(decision_report: Mapping[str, Any]) -> None:
    print("p2c9 Lean import-strategy decision")
    print("scope: direct checker reports only; no Lean or live /formalize run")
    print(f"decision: {decision_report.get('decision')}")
    print(f"ready_for_limited_opt_in: {decision_report.get('ready_for_limited_opt_in')}")
    print(f"production_default: {decision_report.get('production_default')}")
    print(f"recommended_import_strategy: {decision_report.get('recommended_import_strategy')}")
    print(
        "candidate_case_ids: "
        + ",".join(decision_report.get("candidate_case_ids") or [])
    )
    for reason in decision_report.get("blocking_reasons") or []:
        print(f"blocking_reason: {reason}")
    for warning in decision_report.get("warnings") or []:
        print(f"warning: {warning}")
    for row in decision_report.get("case_evaluations") or []:
        print(
            "case={case_id} group={group} eligible={eligible} candidate={candidate} "
            "speedup_ratio={ratio} generated_avg={generated_avg} mathlib_avg={mathlib_avg} "
            "fallback_rate={fallback_rate} reasons={reasons}".format(
                case_id=row.get("case_id"),
                group=row.get("case_group"),
                eligible=row.get("eligible_for_analysis"),
                candidate=row.get("eligible_for_limited_opt_in"),
                ratio=_format_float(row.get("speedup_ratio")),
                generated_avg=_format_float(row.get("generated_avg_seconds")),
                mathlib_avg=_format_float(row.get("mathlib_avg_seconds")),
                fallback_rate=_format_float(row.get("generated_fallback_rate")),
                reasons="; ".join(row.get("reasons") or []),
            )
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        config = ImportStrategyDecisionConfig(
            min_speedup_ratio=args.min_speedup_ratio,
            min_runs_per_strategy=args.min_runs_per_strategy,
            allowed_case_groups=tuple(
                args.allowed_case_group or DEFAULT_ALLOWED_CASE_GROUPS
            ),
            require_representative_case=not args.allow_light_only,
        )
        reports = [load_json_report(path) for path in args.report]
        decision_report = analyze_import_strategy_reports(reports, config=config)
        if args.output:
            write_json_report(decision_report, args.output)
            print(f"Wrote P2C.9 decision JSON report to {args.output}")
        print_decision_summary(decision_report)
    except Exception as exc:
        print(f"p2c9 decision error: {exc}", file=sys.stderr)
        return 1
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Analyze P2C.8 direct Lean checker benchmark JSON reports for the "
            "P2C.9 narrow-import opt-in decision gate. This does not run Lean."
        )
    )
    parser.add_argument(
        "report",
        nargs="+",
        help="One or more JSON reports produced by app.lean.direct_benchmark.",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional JSON decision report path.",
    )
    parser.add_argument(
        "--min-speedup-ratio",
        type=float,
        default=DEFAULT_MIN_SPEEDUP_RATIO,
        help=(
            "Required mathlib_avg_seconds / generated_avg_seconds ratio. "
            f"Defaults to {DEFAULT_MIN_SPEEDUP_RATIO}."
        ),
    )
    parser.add_argument(
        "--min-runs-per-strategy",
        type=int,
        default=DEFAULT_MIN_RUNS_PER_STRATEGY,
        help=(
            "Required completed runs per case and import strategy. "
            f"Defaults to {DEFAULT_MIN_RUNS_PER_STRATEGY}."
        ),
    )
    parser.add_argument(
        "--allowed-case-group",
        action="append",
        choices=VALID_DECISION_CASE_GROUPS,
        default=None,
        help=(
            "Case group eligible for opt-in analysis. May be repeated. "
            "Defaults to light and representative; heavy is excluded unless requested."
        ),
    )
    parser.add_argument(
        "--allow-light-only",
        action="store_true",
        help="Do not require a representative-group candidate case.",
    )
    return parser


def _evaluate_cases(
    per_case_strategy: Sequence[Mapping[str, Any]],
    *,
    case_groups: Mapping[str, str],
    config: ImportStrategyDecisionConfig,
) -> list[JsonDict]:
    by_case: dict[str, dict[str, Mapping[str, Any]]] = {}
    candidate_names: dict[str, str | None] = {}
    for row in per_case_strategy:
        case_id = str(row.get("case_id"))
        strategy = str(row.get("import_strategy"))
        by_case.setdefault(case_id, {})[strategy] = row
        if row.get("candidate_name"):
            candidate_names[case_id] = str(row.get("candidate_name"))

    evaluations: list[JsonDict] = []
    for case_id in sorted(by_case):
        generated = by_case[case_id].get(GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY)
        mathlib = by_case[case_id].get(MATHLIB_IMPORT_STRATEGY)
        case_group = case_groups.get(case_id, "unknown")
        reasons: list[str] = []
        eligible_for_analysis = case_group in config.allowed_case_groups
        if not eligible_for_analysis:
            reasons.append(f"case_group {case_group!r} is not eligible for opt-in")
        if case_group == CASE_GROUP_HEAVY and CASE_GROUP_HEAVY not in config.allowed_case_groups:
            reasons.append("heavy cases are excluded by default")

        generated_stats = _strategy_stats(generated)
        mathlib_stats = _strategy_stats(mathlib)
        speedup_ratio = _speedup_ratio(
            generated_stats["avg_seconds"],
            mathlib_stats["avg_seconds"],
        )
        fallback_rate = _rate(
            generated_stats["fallback_count"],
            generated_stats["run_count"],
        )

        if generated is None or mathlib is None:
            reasons.append(
                "both mathlib and generated_with_mathlib_fallback results are required"
            )
        else:
            reasons.extend(_strategy_reasons("generated", generated_stats, config))
            reasons.extend(_strategy_reasons("mathlib", mathlib_stats, config))
            if generated_stats["fallback_count"] > 0:
                reasons.append(
                    "generated strategy used full Mathlib fallback on at least one run"
                )
            if speedup_ratio is None:
                reasons.append("missing reliable elapsed time for speedup comparison")
            elif speedup_ratio < config.min_speedup_ratio:
                reasons.append(
                    "speedup ratio "
                    f"{speedup_ratio:.3f} is below required "
                    f"{config.min_speedup_ratio:.3f}"
                )

        eligible_for_limited_opt_in = eligible_for_analysis and not reasons
        classification = (
            DECISION_CANDIDATE_FOR_OPT_IN
            if eligible_for_limited_opt_in
            else "not_ready"
        )

        evaluations.append(
            {
                "case_id": case_id,
                "candidate_name": candidate_names.get(case_id),
                "case_group": case_group,
                "eligible_for_analysis": eligible_for_analysis,
                "eligible_for_limited_opt_in": eligible_for_limited_opt_in,
                "classification": classification,
                "reasons": _dedupe(reasons),
                "generated_run_count": generated_stats["run_count"],
                "mathlib_run_count": mathlib_stats["run_count"],
                "generated_passed_count": generated_stats["passed_count"],
                "mathlib_passed_count": mathlib_stats["passed_count"],
                "generated_fallback_count": generated_stats["fallback_count"],
                "generated_fallback_rate": fallback_rate,
                "generated_avg_seconds": generated_stats["avg_seconds"],
                "mathlib_avg_seconds": mathlib_stats["avg_seconds"],
                "speedup_ratio": speedup_ratio,
                "generated_statuses": generated_stats["statuses"],
                "mathlib_statuses": mathlib_stats["statuses"],
            }
        )
    return evaluations


def _strategy_reasons(
    label: str,
    stats: Mapping[str, Any],
    config: ImportStrategyDecisionConfig,
) -> list[str]:
    reasons: list[str] = []
    run_count = int(stats["run_count"])
    passed_count = int(stats["passed_count"])
    statuses = set(stats["statuses"])
    if run_count < config.min_runs_per_strategy:
        reasons.append(
            f"{label} strategy has {run_count} run(s), fewer than required "
            f"{config.min_runs_per_strategy}"
        )
    if passed_count != run_count or statuses != {_PASS_STATUS}:
        reasons.append(f"{label} strategy did not reliably produce PASS_WITH_SORRY")
    return reasons


def _strategy_stats(row: Mapping[str, Any] | None) -> JsonDict:
    if row is None:
        return {
            "run_count": 0,
            "passed_count": 0,
            "fallback_count": 0,
            "avg_seconds": None,
            "statuses": [],
        }
    return {
        "run_count": int(row.get("run_count") or 0),
        "passed_count": int(row.get("passed_count") or 0),
        "fallback_count": int(row.get("fallback_count") or 0),
        "avg_seconds": _optional_float(row.get("avg_seconds")),
        "statuses": list(row.get("statuses") or []),
    }


def _global_blocking_reasons(reports: Sequence[Mapping[str, Any]]) -> list[str]:
    reasons: list[str] = []
    if not reports:
        return ["at least one benchmark report is required"]
    for index, report in enumerate(reports, start=1):
        label = _report_label(report, index)
        if report.get("completed") is not True:
            reasons.append(f"{label} is not a completed benchmark report")
        if report.get("aborted") is True:
            reasons.append(f"{label} was aborted")
    return reasons


def _global_warnings(reports: Sequence[Mapping[str, Any]]) -> list[str]:
    warnings: list[str] = []
    for index, report in enumerate(reports, start=1):
        label = _report_label(report, index)
        safety = report.get("safety") or {}
        summary = report.get("summary") or {}
        scope_values = [
            str(safety.get("scope") or ""),
            str(summary.get("scope") or ""),
            str((report.get("config") or {}).get("runner_scope") or ""),
        ]
        if not any("direct" in value.lower() and "checker" in value.lower() for value in scope_values):
            warnings.append(f"{label} does not explicitly declare direct-checker scope")
        if report.get("error_count") not in (None, 0):
            warnings.append(f"{label} records error_count={report.get('error_count')}")
    return warnings


def _combined_runs(reports: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    runs: list[Mapping[str, Any]] = []
    for report in reports:
        for run in report.get("runs") or []:
            if isinstance(run, Mapping):
                runs.append(run)
    return runs


def _case_group_map(reports: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    groups: dict[str, str] = {}
    for report in reports:
        for case in report.get("cases") or []:
            if not isinstance(case, Mapping):
                continue
            case_id = case.get("id")
            group = case.get("group")
            if case_id and group:
                groups[str(case_id)] = str(group)
        for run in report.get("runs") or []:
            if not isinstance(run, Mapping):
                continue
            case_id = run.get("case_id")
            group = run.get("case_group")
            if case_id and group and str(case_id) not in groups:
                groups[str(case_id)] = str(group)
    return groups


def _report_metadata(report: Mapping[str, Any]) -> JsonDict:
    return {
        "timestamp": report.get("timestamp"),
        "started_at": report.get("started_at"),
        "finished_at": report.get("finished_at"),
        "completed": report.get("completed"),
        "aborted": report.get("aborted"),
        "planned_runs": report.get("planned_runs"),
        "completed_runs": report.get("completed_runs"),
        "error_count": report.get("error_count"),
        "case_group": (report.get("config") or {}).get("case_group"),
    }


def _report_label(report: Mapping[str, Any], index: int) -> str:
    timestamp = report.get("timestamp")
    if timestamp:
        return f"report {index} ({timestamp})"
    return f"report {index}"


def _speedup_ratio(generated_avg: object, mathlib_avg: object) -> float | None:
    generated = _optional_float(generated_avg)
    mathlib = _optional_float(mathlib_avg)
    if generated is None or mathlib is None or generated <= 0:
        return None
    return mathlib / generated


def _rate(count: object, total: object) -> float | None:
    if not isinstance(count, int | float) or not isinstance(total, int | float):
        return None
    if total <= 0:
        return None
    return float(count) / float(total)


def _optional_float(value: object) -> float | None:
    if isinstance(value, int | float):
        return float(value)
    return None


def _format_float(value: object) -> str:
    if isinstance(value, int | float):
        return f"{float(value):.3f}"
    return "n/a"


def _dedupe(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _normalize_case_groups(groups: Sequence[object]) -> tuple[str, ...]:
    normalized = tuple(_dedupe([str(group) for group in groups]))
    unknown = [group for group in normalized if group not in VALID_DECISION_CASE_GROUPS]
    if unknown:
        raise ValueError(f"unknown allowed_case_groups: {', '.join(unknown)}")
    return normalized


if __name__ == "__main__":
    raise SystemExit(main())
