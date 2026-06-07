"""Offline benchmark runner for the formalization pipeline."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from app.core.pipeline import (
    FormalizationInput,
    FormalizationPipeline,
    FormalizationTask,
    InMemoryTaskStore,
)
from app.db.repositories import create_default_repository
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider, MockResponse
from app.retrieval.service import RetrievalService, RetrievalServiceSettings


JsonDict = dict[str, Any]
DEFAULT_REPORT_DIR = Path("benchmarks/reports")
BenchmarkPipelineFactory = Callable[["RunnerConfig"], FormalizationPipeline]


class BenchmarkDatasetError(ValueError):
    """Raised when a benchmark dataset cannot be loaded."""


@dataclass(frozen=True)
class BenchmarkCase:
    id: str
    domain: str
    language: str
    problem: str
    expected_concepts: list[str] = field(default_factory=list)
    expected_lean_contains: list[str] = field(default_factory=list)
    expected_semantic_label: str | None = None
    expected_drift_categories: list[str] = field(default_factory=list)
    expected_validation_verdict: str | None = None
    notes: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, line_number: int) -> "BenchmarkCase":
        if not isinstance(data, Mapping):
            raise BenchmarkDatasetError(f"Line {line_number}: expected a JSON object")

        required: dict[str, str] = {}
        for field_name in ("id", "domain", "language", "problem"):
            value = data.get(field_name)
            if not isinstance(value, str) or not value.strip():
                required[field_name] = f"{field_name} must be a non-empty string"
        if required:
            details = ", ".join(required.values())
            raise BenchmarkDatasetError(f"Line {line_number}: {details}")

        return cls(
            id=str(data["id"]),
            domain=str(data["domain"]),
            language=str(data["language"]),
            problem=str(data["problem"]),
            expected_concepts=_optional_str_list(
                data,
                "expected_concepts",
                line_number=line_number,
            ),
            expected_lean_contains=_optional_str_list(
                data,
                "expected_lean_contains",
                line_number=line_number,
            ),
            expected_semantic_label=_optional_string(
                data,
                "expected_semantic_label",
                line_number=line_number,
            ),
            expected_drift_categories=_optional_str_list(
                data,
                "expected_drift_categories",
                line_number=line_number,
            ),
            expected_validation_verdict=_optional_string(
                data,
                "expected_validation_verdict",
                line_number=line_number,
            ),
            notes=_optional_notes(data, line_number=line_number),
        )

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class RunnerConfig:
    dataset_path: str
    output_path: str | None = None
    markdown_output_path: str | None = None
    domain: str | None = None
    limit: int | None = None
    mock: bool = True
    max_candidates: int = 1

    def to_report_dict(self) -> JsonDict:
        return {
            "dataset_path": self.dataset_path,
            "domain": self.domain,
            "limit": self.limit,
            "mock": self.mock,
            "max_candidates": self.max_candidates,
            "llm_provider": "mock" if self.mock else "configured",
            "lean_checker": "fake" if self.mock else "configured",
            "external_retrieval": "disabled" if self.mock else "configured",
            "database": "in_memory" if self.mock else "configured",
            "output_path": self.output_path,
            "markdown_output_path": self.markdown_output_path,
        }


def load_jsonl_dataset(path: str | Path) -> list[BenchmarkCase]:
    dataset_path = Path(path)
    try:
        with dataset_path.open("r", encoding="utf-8") as handle:
            return _parse_jsonl(handle)
    except OSError as exc:
        raise BenchmarkDatasetError(
            f"Could not read benchmark dataset {dataset_path}: {exc}"
        ) from exc


def run_benchmark(
    config: RunnerConfig,
    *,
    pipeline_factory: BenchmarkPipelineFactory | None = None,
) -> JsonDict:
    cases = load_jsonl_dataset(config.dataset_path)
    selected_cases = _filter_cases(cases, domain=config.domain, limit=config.limit)
    pipeline = (
        pipeline_factory(config)
        if pipeline_factory is not None
        else create_pipeline_for_config(config)
    )

    per_case_results = [
        _run_case(case, pipeline, max_candidates=config.max_candidates)
        for case in selected_cases
    ]
    metrics = compute_metrics(per_case_results)
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "dataset_path": str(config.dataset_path),
        "runner_config": config.to_report_dict(),
        "metrics": metrics,
        "per_case_results": per_case_results,
    }


def create_pipeline_for_config(config: RunnerConfig) -> FormalizationPipeline:
    if config.mock:
        store = InMemoryTaskStore()
        llm_client = LLMClient(MockLLMProvider(responses=_benchmark_mock_responses()))
        retrieval_service = RetrievalService(
            store,
            settings=RetrievalServiceSettings(enable_external_retrieval=False),
            external_client=None,
        )
        return FormalizationPipeline(
            store=store,
            llm_client=llm_client,
            lean_checker=fake_lean_checker,
            retrieval_service=retrieval_service,
        )

    repository = create_default_repository()
    return FormalizationPipeline(repository=repository)


def fake_lean_checker(lean_code: str) -> LeanCheckResult:
    return LeanCheckResult(
        status=LeanCheckStatus.PASS_WITH_SORRY,
        passed=True,
        stdout="",
        stderr="warning: declaration uses 'sorry'",
        command=("fake", "lake", "env", "lean", "Candidate.lean"),
        timeout_seconds=0.0,
        returncode=0,
        elapsed_seconds=0.0,
        project_dir="/fake/lean/project",
        candidate_path="Candidate.lean",
        sanitized_code=lean_code,
        message=LeanCheckStatus.PASS_WITH_SORRY.value,
    )


def compute_metrics(per_case_results: Sequence[Mapping[str, Any]]) -> JsonDict:
    total_cases = len(per_case_results)
    completed_cases = sum(1 for result in per_case_results if not result.get("runner_error"))
    failed_cases = total_cases - completed_cases
    lean_pass_count = sum(1 for result in per_case_results if result.get("lean_check_passed"))
    verdict_counts = Counter(
        str(result.get("validation_verdict"))
        for result in per_case_results
        if result.get("validation_verdict")
    )
    scores = [
        float(result["validation_score"])
        for result in per_case_results
        if isinstance(result.get("validation_score"), int | float)
    ]
    expected_applicable = [
        result
        for result in per_case_results
        if result.get("expected_contains_applicable")
    ]
    expected_contains_pass_count = sum(
        1 for result in expected_applicable if result.get("expected_contains_passed")
    )
    semantic_label_cases = [
        result
        for result in per_case_results
        if result.get("expected_semantic_label")
    ]
    expected_category_cases = [
        result
        for result in per_case_results
        if result.get("expected_drift_categories")
    ]
    semantic_expected_category_total = sum(
        len(result.get("expected_drift_categories") or [])
        for result in expected_category_cases
    )
    semantic_expected_category_match_count = sum(
        _semantic_category_match_count(result)
        for result in expected_category_cases
    )
    expected_verdict_cases = [
        result
        for result in per_case_results
        if result.get("expected_validation_verdict")
    ]
    expected_validation_verdict_match_count = sum(
        1
        for result in expected_verdict_cases
        if result.get("expected_validation_verdict") == result.get("validation_verdict")
    )
    error_category_counts: Counter[str] = Counter()
    for result in per_case_results:
        for error in result.get("errors") or []:
            category = _error_category(error)
            error_category_counts[category] += 1
        if result.get("runner_error"):
            error_category_counts["runner_error"] += 1

    return {
        "total_cases": total_cases,
        "completed_cases": completed_cases,
        "failed_cases": failed_cases,
        "lean_pass_count": lean_pass_count,
        "lean_pass_rate": _rate(lean_pass_count, total_cases),
        "validation_verdict_counts": dict(sorted(verdict_counts.items())),
        "human_review_count": verdict_counts.get("HUMAN_REVIEW", 0)
        + verdict_counts.get("HIGH_CONFIDENCE", 0),
        "high_confidence_count": verdict_counts.get("HIGH_CONFIDENCE", 0),
        "rejected_count": verdict_counts.get("REJECTED", 0),
        "average_validation_score": (
            sum(scores) / len(scores) if scores else None
        ),
        "expected_contains_pass_count": expected_contains_pass_count,
        "expected_contains_case_count": len(expected_applicable),
        "expected_contains_pass_rate": _rate(
            expected_contains_pass_count,
            len(expected_applicable),
        ),
        "semantic_label_total": len(semantic_label_cases),
        "semantic_expected_category_total": semantic_expected_category_total,
        "semantic_expected_category_match_count": semantic_expected_category_match_count,
        "semantic_expected_category_match_rate": _rate(
            semantic_expected_category_match_count,
            semantic_expected_category_total,
        ),
        "expected_validation_verdict_match_count": expected_validation_verdict_match_count,
        "expected_validation_verdict_match_rate": _rate(
            expected_validation_verdict_match_count,
            len(expected_verdict_cases),
        ),
        "error_category_counts": dict(sorted(error_category_counts.items())),
    }


def write_json_report(report: Mapping[str, Any], output_path: str | Path) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def write_markdown_summary(report: Mapping[str, Any], output_path: str | Path) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    metrics = report.get("metrics") or {}
    lines = [
        "# Benchmark Summary",
        "",
        f"- Timestamp: `{report.get('timestamp')}`",
        f"- Dataset: `{report.get('dataset_path')}`",
        f"- Total cases: `{metrics.get('total_cases')}`",
        f"- Completed cases: `{metrics.get('completed_cases')}`",
        f"- Lean pass rate: `{metrics.get('lean_pass_rate')}`",
        f"- Average validation score: `{metrics.get('average_validation_score')}`",
        f"- Expected contains pass rate: `{metrics.get('expected_contains_pass_rate')}`",
        f"- Verdict counts: `{json.dumps(metrics.get('validation_verdict_counts') or {}, sort_keys=True)}`",
        f"- Error categories: `{json.dumps(metrics.get('error_category_counts') or {}, sort_keys=True)}`",
        "",
        "## Cases",
        "",
    ]
    for result in report.get("per_case_results") or []:
        lines.append(
            "- "
            f"`{result.get('id')}`: status `{result.get('status')}`, "
            f"verdict `{result.get('validation_verdict')}`, "
            f"score `{result.get('validation_score')}`"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    output_path = args.output or default_json_report_path(args.dataset)
    config = RunnerConfig(
        dataset_path=args.dataset,
        output_path=str(output_path),
        markdown_output_path=args.markdown_output,
        domain=args.domain,
        limit=args.limit,
        mock=args.mock,
        max_candidates=args.max_candidates,
    )

    try:
        report = run_benchmark(config)
        write_json_report(report, output_path)
        print(f"Wrote benchmark JSON report to {output_path}")

        if args.markdown_output:
            write_markdown_summary(report, args.markdown_output)
    except BenchmarkDatasetError as exc:
        print(f"benchmark dataset error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"benchmark runner error: {exc}", file=sys.stderr)
        return 1
    return 0


def default_json_report_path(dataset_path: str | Path) -> Path:
    return DEFAULT_REPORT_DIR / f"{Path(dataset_path).stem}.json"


def _parse_jsonl(lines: Iterable[str]) -> list[BenchmarkCase]:
    cases: list[BenchmarkCase] = []
    for line_number, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise BenchmarkDatasetError(
                f"Line {line_number}: invalid JSON: {exc.msg} "
                f"at column {exc.colno}"
            ) from exc
        cases.append(BenchmarkCase.from_dict(data, line_number=line_number))
    return cases


def _run_case(
    case: BenchmarkCase,
    pipeline: FormalizationPipeline,
    *,
    max_candidates: int,
) -> JsonDict:
    try:
        task = pipeline.run(
            FormalizationInput(
                problem=case.problem,
                language_hint=case.language,
                domain_hint=case.domain,
                max_candidates=max_candidates,
            )
        )
        return _case_result(case, task)
    except Exception as exc:
        return {
            "id": case.id,
            "domain": case.domain,
            "language": case.language,
            "problem": case.problem,
            "task_id": None,
            "status": "RUNNER_ERROR",
            "best_candidate_id": None,
            "lean_check_status": None,
            "lean_check_passed": False,
            "validation_score": None,
            "validation_verdict": None,
            "expected_semantic_label": case.expected_semantic_label,
            "expected_drift_categories": list(case.expected_drift_categories),
            "expected_validation_verdict": case.expected_validation_verdict,
            "actual_drift_categories": [],
            "expected_lean_contains": list(case.expected_lean_contains),
            "expected_contains_applicable": bool(case.expected_lean_contains),
            "expected_contains_passed": False if case.expected_lean_contains else None,
            "expected_contains_missing": list(case.expected_lean_contains),
            "warnings": [f"Pipeline raised an exception: {exc}"],
            "errors": [
                {
                    "stage": "runner",
                    "message": "Pipeline raised an exception",
                    "details": {"error": str(exc), "case_id": case.id},
                    "retryable": False,
                }
            ],
            "runner_error": str(exc),
        }


def _case_result(case: BenchmarkCase, task: FormalizationTask) -> JsonDict:
    best_candidate = task.best_candidate
    lean_code = best_candidate.lean_code if best_candidate is not None else None
    expected_check = _check_expected_contains(case.expected_lean_contains, lean_code)
    lean_result = (
        best_candidate.lean_check_result
        if best_candidate is not None
        else task.lean_check_result
    ) or {}
    warnings = list(expected_check["warnings"])
    validation_report = dict(task.validation_report or {})
    actual_drift_categories = _actual_drift_categories(validation_report)

    return {
        "id": case.id,
        "domain": case.domain,
        "language": case.language,
        "problem": case.problem,
        "expected_concepts": list(case.expected_concepts),
        "notes": case.notes,
        "task_id": task.task_id,
        "status": task.status.value,
        "best_candidate_id": (
            best_candidate.candidate_id if best_candidate is not None else None
        ),
        "best_theorem_name": (
            best_candidate.theorem_name if best_candidate is not None else None
        ),
        "lean_check_status": lean_result.get("classification") or lean_result.get("status"),
        "lean_check_passed": bool(lean_result.get("passed")),
        "validation_score": task.validation_score,
        "validation_verdict": task.validation_verdict,
        "expected_semantic_label": case.expected_semantic_label,
        "expected_drift_categories": list(case.expected_drift_categories),
        "expected_validation_verdict": case.expected_validation_verdict,
        "actual_drift_categories": actual_drift_categories,
        "expected_lean_contains": list(case.expected_lean_contains),
        "expected_contains_applicable": bool(case.expected_lean_contains),
        "expected_contains_passed": expected_check["passed"],
        "expected_contains_missing": expected_check["missing"],
        "warnings": warnings,
        "errors": list(task.errors),
        "runner_error": None,
        "best_lean_code": lean_code,
    }


def _check_expected_contains(
    expected_fragments: Sequence[str],
    lean_code: str | None,
) -> JsonDict:
    if not expected_fragments:
        return {"passed": None, "missing": [], "warnings": []}
    if lean_code is None:
        return {
            "passed": False,
            "missing": list(expected_fragments),
            "warnings": ["No best Lean code available for expected_lean_contains check."],
        }

    missing = [fragment for fragment in expected_fragments if fragment not in lean_code]
    warnings = [
        f"Expected Lean fragment not found: {fragment}"
        for fragment in missing
    ]
    return {
        "passed": not missing,
        "missing": missing,
        "warnings": warnings,
    }


def _filter_cases(
    cases: Sequence[BenchmarkCase],
    *,
    domain: str | None,
    limit: int | None,
) -> list[BenchmarkCase]:
    filtered = [
        case for case in cases if domain is None or case.domain == domain
    ]
    if limit is not None:
        return filtered[:limit]
    return filtered


def _optional_str_list(
    data: Mapping[str, Any],
    field_name: str,
    *,
    line_number: int,
) -> list[str]:
    value = data.get(field_name)
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise BenchmarkDatasetError(
            f"Line {line_number}: {field_name} must be a list of strings when present"
        )
    return list(value)


def _optional_notes(data: Mapping[str, Any], *, line_number: int) -> str | None:
    value = data.get("notes")
    if value is None:
        return None
    if not isinstance(value, str):
        raise BenchmarkDatasetError(f"Line {line_number}: notes must be a string when present")
    return value


def _optional_string(
    data: Mapping[str, Any],
    field_name: str,
    *,
    line_number: int,
) -> str | None:
    value = data.get(field_name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise BenchmarkDatasetError(
            f"Line {line_number}: {field_name} must be a string when present"
        )
    return value


def _actual_drift_categories(validation_report: Mapping[str, Any]) -> list[str]:
    categories: list[str] = []
    for field_name in ("issue_taxonomy", "detected_drifts"):
        items = validation_report.get(field_name)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            category = item.get("category")
            if isinstance(category, str) and category not in categories:
                categories.append(category)
    return categories


def _semantic_category_match_count(result: Mapping[str, Any]) -> int:
    actual = set(_optional_result_str_list(result.get("actual_drift_categories")))
    expected = _optional_result_str_list(result.get("expected_drift_categories"))
    return sum(1 for category in expected if category in actual)


def _optional_result_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str)]


def _benchmark_mock_responses() -> dict[str, MockResponse]:
    return {
        "canonicalizer": _canonicalizer_response,
        "normalizer": _normalizer_response,
        "formalizer": _formalizer_response,
        "backtranslator": _backtranslator_response,
        "critic": _critic_response,
    }


def _canonicalizer_response(_prompt_name: str, prompt: str) -> JsonDict:
    input_data = _prompt_input_json(prompt)
    problem = str(input_data.get("problem") or "")
    language_hint = str(input_data.get("language_hint") or "").strip()
    is_group = _looks_like_group(problem)
    return {
        "language": language_hint or ("zh" if _contains_cjk(problem) else "en"),
        "canonical_english": (
            "In any group, the identity element multiplied by any element equals that element."
            if is_group
            else "For every natural number n, the sum of the first n odd numbers is n squared."
        ),
        "ambiguities": [],
        "confidence": 0.93,
    }


def _normalizer_response(_prompt_name: str, prompt: str) -> JsonDict:
    input_data = _prompt_input_json(prompt)
    canonical_english = str(input_data.get("canonical_english") or "")
    domain_hint = str(input_data.get("domain_hint") or "").strip()
    is_group = domain_hint == "group_theory" or _looks_like_group(canonical_english)
    if is_group:
        return {
            "domain": "group_theory",
            "variables": [
                {"name": "G", "type": "Type*", "role": "group"},
                {"name": "a", "type": "G", "role": "element"},
            ],
            "assumptions": ["G is a group"],
            "claim": "1 * a = a",
            "formal_choices": [
                "Use a type G with a Group typeclass",
                "Use 1 for the identity element",
                "Use multiplication notation",
            ],
            "ambiguities": [],
            "confidence": 0.9,
        }
    return {
        "domain": "number_theory",
        "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
        "assumptions": [],
        "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
        "formal_choices": [
            "Use Nat for n",
            "Use zero-based indexing",
            "Use Finset.range n",
            "The kth odd number is 2*k + 1",
        ],
        "ambiguities": [],
        "confidence": 0.91,
    }


def _formalizer_response(_prompt_name: str, prompt: str) -> JsonDict:
    input_data = _prompt_input_json(prompt)
    normalized = input_data.get("normalized_intent") or {}
    domain = normalized.get("domain") if isinstance(normalized, Mapping) else None
    if domain == "group_theory":
        lean_code = (
            "import Mathlib\n\n"
            "set_option autoImplicit false\n\n"
            "theorem group_theory_identity_mul {G : Type*} [Group G] (a : G) :\n"
            "    1 * a = a := by\n"
            "  sorry"
        )
        candidate = {
            "theorem_name": "group_theory_identity_mul",
            "lean_code": lean_code,
            "imports": ["Mathlib"],
            "formalization_notes": [
                "The group identity is represented by 1.",
                "The statement uses the Group typeclass from Mathlib.",
            ],
            "possible_issues": [],
            "confidence": 0.84,
        }
    else:
        lean_code = (
            "import Mathlib\n\n"
            "set_option autoImplicit false\n\n"
            "theorem number_theory_sum_first_n_odd_numbers (n : Nat) :\n"
            "    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by\n"
            "  sorry"
        )
        candidate = {
            "theorem_name": "number_theory_sum_first_n_odd_numbers",
            "lean_code": lean_code,
            "imports": ["Mathlib"],
            "formalization_notes": [
                "Finset.range n represents k = 0,...,n-1.",
                "The kth odd number is represented as 2 * k + 1.",
            ],
            "possible_issues": [],
            "confidence": 0.86,
        }
    return {"candidates": [candidate]}


def _backtranslator_response(_prompt_name: str, prompt: str) -> JsonDict:
    input_data = _prompt_input_json(prompt)
    lean_code = str(input_data.get("lean_code") or "")
    if "group_theory_identity_mul" in lean_code:
        return {
            "natural_language": (
                "In any group G, for every element a, the identity multiplied by a equals a."
            ),
            "variables": ["G : Type*", "a : G"],
            "assumptions": ["Group G"],
            "claim": "The identity element multiplied by a equals a.",
            "ambiguities": [],
            "confidence": 0.88,
        }
    return {
        "natural_language": (
            "For every natural number n, the sum of 2*k+1 over k from 0 to n-1 equals n squared."
        ),
        "variables": ["n : Nat"],
        "assumptions": [],
        "claim": "The first n odd numbers sum to n squared.",
        "ambiguities": [],
        "confidence": 0.88,
    }


def _critic_response(_prompt_name: str, _prompt: str) -> JsonDict:
    return {
        "label": "PASS",
        "score": 0.9,
        "issues": [],
        "reasoning": "Variables, assumptions, and conclusion match the normalized intent.",
        "confidence": 0.87,
    }


def _prompt_input_json(prompt: str) -> JsonDict:
    marker = "## Input JSON\nReturn JSON only. Do not wrap the response in Markdown fences.\n\n"
    if marker not in prompt:
        return {}
    try:
        parsed = json.loads(prompt.split(marker, 1)[1])
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _looks_like_group(text: str) -> bool:
    lowered = text.lower()
    return "group" in lowered or "群" in text


def _contains_cjk(text: str) -> bool:
    return any("\u4e00" <= char <= "\u9fff" for char in text)


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def _error_category(error: Mapping[str, Any]) -> str:
    details = error.get("details")
    if isinstance(details, Mapping) and details.get("category"):
        return str(details["category"])
    stage = error.get("stage")
    return str(stage) if stage else "unknown"


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a local JSONL formalization benchmark.",
    )
    parser.add_argument("--dataset", required=True, help="Path to a JSONL benchmark dataset.")
    parser.add_argument(
        "--output",
        default=None,
        help=(
            "Path to write the JSON report. "
            f"When omitted, writes to {DEFAULT_REPORT_DIR}/<dataset-stem>.json."
        ),
    )
    parser.add_argument(
        "--markdown-output",
        default=None,
        help="Optional path to write a Markdown summary.",
    )
    parser.add_argument("--domain", default=None, help="Optional domain filter.")
    parser.add_argument(
        "--limit",
        type=_non_negative_int,
        default=None,
        help="Optional maximum number of cases.",
    )
    parser.add_argument(
        "--max-candidates",
        type=_positive_int,
        default=1,
        help="Candidates requested per case.",
    )
    parser.add_argument(
        "--mock",
        dest="mock",
        action="store_true",
        default=True,
        help="Use the offline mock LLM, fake Lean checker, in-memory DB, and disabled external retrieval.",
    )
    parser.add_argument(
        "--real",
        dest="mock",
        action="store_false",
        help="Use the configured real pipeline. This may call external services or real Lean depending on env config.",
    )
    return parser


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{value!r} is not an integer") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("value must be non-negative")
    return parsed


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{value!r} is not an integer") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("value must be at least 1")
    return parsed


if __name__ == "__main__":
    raise SystemExit(main())
