"""Offline benchmark runner for the formalization pipeline."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from app.core.pipeline import (
    FormalizationInput,
    FormalizationPipeline,
    FormalizationTask,
    InMemoryTaskStore,
)
from app.core.repair import RepairPolicy
from app.db.repositories import create_default_repository
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider, MockResponse
from app.llm.schemas import NormalizerResponse
from app.probability_examples import (
    POLYA_RANDOM_WALK_CANONICAL,
    POLYA_RANDOM_WALK_PROBLEM,
    polya_candidate,
    polya_normalizer_response,
)
from app.retrieval.service import RetrievalService, RetrievalServiceSettings
from app.validation.hard_theorem_audit import audit_hard_theorem_dataset
from app.validation.semantic_ir import (
    SemanticIRValidationError,
    validate_hard_theorem_benchmark_jsonl,
)
from app.validation.service import (
    SemanticValidationInput,
    SemanticValidationResult,
    SemanticValidator,
)


JsonDict = dict[str, Any]
DEFAULT_REPORT_DIR = Path("benchmarks/reports")
SENSITIVE_PATTERN = re.compile(
    r"(https?://\S+|OPENAI_API_KEY|AI4MATH_[A-Z0-9_]*|"
    r"Authorization|api[_-]?key\s*[:=]\s*\S+|token\s*[:=]\s*\S+|"
    r"secret\s*[:=]\s*\S+|password\s*[:=]\s*\S+|sk-[A-Za-z0-9_-]+)",
    re.IGNORECASE,
)
BenchmarkPipelineFactory = Callable[["RunnerConfig"], FormalizationPipeline]
MOCK_FIXTURE_MARKER = "P3C fixture:"
SEMANTICALLY_CORRECT_LABEL = "semantically_correct"
SEMANTIC_MISMATCH_LABEL = "semantic_mismatch"
AMBIGUOUS_OR_UNDERSPECIFIED_LABEL = "ambiguous_or_underspecified"
HARD_GATE_FAILURE_LABEL = "hard_gate_failure"
UNKNOWN_SEMANTIC_LABEL = "unknown"
SEMANTIC_MISMATCH_CATEGORIES = {
    "wrong_conclusion",
    "wrong_domain",
    "wrong_object_model",
    "wrong_quantifier",
    "off_by_one",
    "stronger_statement",
    "weaker_statement",
    "missing_assumption",
    "extra_assumption",
}
SEMANTIC_HARD_GATE_CATEGORIES = {
    "lean_typecheck",
    "statement_shape",
    "auto_implicit",
    "proof_placeholder",
    "hard_gate_failure",
}
ALLOWED_SEMANTIC_LABELS = {
    SEMANTICALLY_CORRECT_LABEL,
    SEMANTIC_MISMATCH_LABEL,
    AMBIGUOUS_OR_UNDERSPECIFIED_LABEL,
    HARD_GATE_FAILURE_LABEL,
    UNKNOWN_SEMANTIC_LABEL,
}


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
            expected_semantic_label=_optional_semantic_label(
                data,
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
    fail_on_semantic_regression: bool = False
    fail_on_p3_regression: bool = False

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
            "fail_on_semantic_regression": self.fail_on_semantic_regression,
            "fail_on_p3_regression": self.fail_on_p3_regression,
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
            validator=_StructuredMockSemanticValidator(llm_client),
            retrieval_service=retrieval_service,
            repair_policy=RepairPolicy(enable_repair=False),
        )

    repository = create_default_repository()
    return FormalizationPipeline(repository=repository)


class _StructuredMockSemanticValidator(SemanticValidator):
    """Use optional structured intent emitted by benchmark-only mock fixtures."""

    def validate(
        self,
        request: SemanticValidationInput,
        *,
        llm_cache: dict[str, Any] | None = None,
    ) -> SemanticValidationResult:
        prompt = (
            "## Input JSON\nReturn JSON only. Do not wrap the response in Markdown "
            "fences.\n\n"
            + json.dumps(
                {
                    "canonical_english": request.canonical_english,
                    "domain_hint": str(request.normalized_intent.get("domain") or ""),
                }
            )
        )
        mock_intent = NormalizerResponse.from_dict(
            _normalizer_response("normalizer", prompt)
        ).to_dict()
        if isinstance(mock_intent.get("semantic_ir"), Mapping):
            request = replace(request, normalized_intent=mock_intent)
        return super().validate(request, llm_cache=llm_cache)


def fake_lean_checker(lean_code: str) -> LeanCheckResult:
    imports = _fake_checked_imports(lean_code)
    if "p3c_hard_gate_failure" in lean_code:
        return LeanCheckResult(
            status=LeanCheckStatus.SYNTAX_ERROR,
            passed=False,
            stdout="",
            stderr="error: synthetic P3C hard gate fixture",
            command=("fake", "lake", "env", "lean", "Candidate.lean"),
            timeout_seconds=0.0,
            returncode=1,
            elapsed_seconds=0.0,
            project_dir="/fake/lean/project",
            candidate_path="Candidate.lean",
            sanitized_code=lean_code,
            message=LeanCheckStatus.SYNTAX_ERROR.value,
            import_attempts=(
                _fake_import_attempt(
                    status=LeanCheckStatus.SYNTAX_ERROR.value,
                    passed=False,
                    imports=imports,
                ),
            ),
            checked_imports=imports,
            original_imports=imports,
            full_mathlib_used="Mathlib" in imports,
        )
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
        import_attempts=(
            _fake_import_attempt(
                status=LeanCheckStatus.PASS_WITH_SORRY.value,
                passed=True,
                imports=imports,
            ),
        ),
        checked_imports=imports,
        original_imports=imports,
        full_mathlib_used="Mathlib" in imports,
    )


def _fake_checked_imports(lean_code: str) -> tuple[str, ...]:
    imports: list[str] = []
    for line in lean_code.splitlines():
        stripped = line.strip()
        if not stripped.startswith("import "):
            continue
        imports.extend(stripped.removeprefix("import ").split())
    return tuple(imports or ["Mathlib"])


def _fake_import_attempt(
    *,
    status: str,
    passed: bool,
    imports: Sequence[str],
) -> JsonDict:
    return {
        "attempt": "mock_generated",
        "imports": list(imports),
        "status": status,
        "passed": passed,
        "elapsed_seconds": 0.0,
        "reason": "mock benchmark Lean checker; import metadata contract fixture",
        "stderr_summary": "warning: declaration uses 'sorry'" if passed else "synthetic P3C hard gate fixture",
        "stdout_summary": "",
        "fallback_used": False,
        "full_mathlib": "Mathlib" in imports,
    }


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
    semantic_label_match_count = sum(
        1 for result in semantic_label_cases if _semantic_label_matches(result)
    )
    semantic_false_accept_count = sum(
        1 for result in semantic_label_cases if _semantic_false_accept(result)
    )
    semantic_false_reject_count = sum(
        1 for result in semantic_label_cases if _semantic_false_reject(result)
    )
    semantic_unknown_count = sum(
        1
        for result in semantic_label_cases
        if _semantic_result_label(result) == UNKNOWN_SEMANTIC_LABEL
    )
    known_mismatch_high_confidence_count = sum(
        1
        for result in semantic_label_cases
        if result.get("expected_semantic_label")
        in {
            SEMANTIC_MISMATCH_LABEL,
            AMBIGUOUS_OR_UNDERSPECIFIED_LABEL,
            HARD_GATE_FAILURE_LABEL,
        }
        and result.get("validation_verdict") == "HIGH_CONFIDENCE"
    )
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
    import_fallback_used_count = sum(
        1 for result in per_case_results if result.get("import_fallback_used")
    )
    full_mathlib_used_count = sum(
        1 for result in per_case_results if result.get("full_mathlib_used")
    )
    import_attempt_count = sum(
        len(result.get("import_attempts") or [])
        for result in per_case_results
    )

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
        "semantic_label_match_count": semantic_label_match_count,
        "semantic_label_match_rate": _rate(
            semantic_label_match_count,
            len(semantic_label_cases),
        ),
        "semantic_false_accept_count": semantic_false_accept_count,
        "semantic_false_reject_count": semantic_false_reject_count,
        "semantic_unknown_count": semantic_unknown_count,
        "semantic_known_mismatch_high_confidence_count": known_mismatch_high_confidence_count,
        "semantic_expected_label_counts": _semantic_expected_label_counts(
            semantic_label_cases
        ),
        "semantic_actual_label_counts": _semantic_actual_label_counts(
            semantic_label_cases
        ),
        "semantic_confusion_matrix": _semantic_confusion_matrix(
            semantic_label_cases
        ),
        "semantic_per_category_summary": _semantic_per_category_summary(
            expected_category_cases
        ),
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
        "import_fallback_used_count": import_fallback_used_count,
        "full_mathlib_used_count": full_mathlib_used_count,
        "import_attempt_count": import_attempt_count,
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
        f"- Semantic label match rate: `{metrics.get('semantic_label_match_rate')}`",
        f"- Semantic false accepts: `{metrics.get('semantic_false_accept_count')}`",
        f"- Semantic false rejects: `{metrics.get('semantic_false_reject_count')}`",
        f"- Semantic unknown labels: `{metrics.get('semantic_unknown_count')}`",
        f"- Semantic known mismatch HIGH_CONFIDENCE: `{metrics.get('semantic_known_mismatch_high_confidence_count')}`",
        f"- Semantic category match rate: `{metrics.get('semantic_expected_category_match_rate')}`",
        f"- Verdict counts: `{json.dumps(metrics.get('validation_verdict_counts') or {}, sort_keys=True)}`",
        f"- Semantic confusion matrix: `{json.dumps(metrics.get('semantic_confusion_matrix') or {}, sort_keys=True)}`",
        f"- Per-category semantic summary: `{json.dumps(metrics.get('semantic_per_category_summary') or {}, sort_keys=True)}`",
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
    if args.validate_ir_only:
        try:
            report = validate_hard_theorem_benchmark_jsonl(args.dataset)
            write_json_report(report, output_path)
            print(f"Wrote semantic IR benchmark validation report to {output_path}")
            return 0 if report.get("valid") is True else 1
        except SemanticIRValidationError as exc:
            print(f"semantic IR benchmark dataset error: {exc}", file=sys.stderr)
            return 2
    if args.audit_semantic_ir:
        try:
            report = audit_hard_theorem_dataset(args.dataset).to_dict()
            write_json_report(report, output_path)
            print(f"Wrote hard theorem semantic IR audit report to {output_path}")
            return 0 if report.get("passed") is True else 1
        except SemanticIRValidationError as exc:
            print(f"semantic IR benchmark dataset error: {exc}", file=sys.stderr)
            return 2

    config = RunnerConfig(
        dataset_path=args.dataset,
        output_path=str(output_path),
        markdown_output_path=args.markdown_output,
        domain=args.domain,
        limit=args.limit,
        mock=args.mock,
        max_candidates=args.max_candidates,
        fail_on_semantic_regression=args.fail_on_semantic_regression,
        fail_on_p3_regression=args.fail_on_p3_regression,
    )

    try:
        report = run_benchmark(config)
        write_json_report(report, output_path)
        print(f"Wrote benchmark JSON report to {output_path}")

        if args.markdown_output:
            write_markdown_summary(report, args.markdown_output)
        if args.fail_on_semantic_regression or args.fail_on_p3_regression:
            gate_reasons = semantic_regression_gate_reasons(report.get("metrics") or {})
            if gate_reasons:
                print(
                    "semantic regression gate failed: "
                    + "; ".join(gate_reasons),
                    file=sys.stderr,
                )
                return 1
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
            "lean_import_strategy": None,
            "import_attempts": [],
            "import_attempt_count": 0,
            "import_fallback_used": False,
            "full_mathlib_used": False,
            "checked_imports": [],
            "original_imports": [],
            "import_fallback_reason": None,
            "fallback_warning": None,
            "validation_score": None,
            "validation_verdict": None,
            "expected_semantic_label": case.expected_semantic_label,
            "actual_semantic_label": UNKNOWN_SEMANTIC_LABEL,
            "semantic_label_match": (
                case.expected_semantic_label == UNKNOWN_SEMANTIC_LABEL
                if case.expected_semantic_label is not None
                else None
            ),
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
    lean_check_status = lean_result.get("classification") or lean_result.get("status")
    actual_semantic_label = derive_actual_semantic_label(
        validation_report,
        validation_verdict=task.validation_verdict,
        lean_check_status=lean_check_status,
    )
    import_attempts = _lean_import_attempts(lean_result)
    import_fallback_reason = _lean_import_fallback_reason(lean_result, import_attempts)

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
        "lean_check_status": lean_check_status,
        "lean_check_passed": bool(lean_result.get("passed")),
        "lean_import_strategy": lean_result.get("import_strategy"),
        "import_attempts": import_attempts,
        "import_attempt_count": len(import_attempts),
        "import_fallback_used": bool(lean_result.get("import_fallback_used")),
        "full_mathlib_used": bool(
            lean_result.get("full_mathlib_used")
            or any(attempt.get("full_mathlib") for attempt in import_attempts)
        ),
        "checked_imports": list(lean_result.get("checked_imports") or []),
        "original_imports": list(lean_result.get("original_imports") or []),
        "import_fallback_reason": import_fallback_reason,
        "fallback_warning": lean_result.get("fallback_warning"),
        "validation_score": task.validation_score,
        "validation_verdict": task.validation_verdict,
        "expected_semantic_label": case.expected_semantic_label,
        "actual_semantic_label": actual_semantic_label,
        "semantic_label_match": (
            case.expected_semantic_label == actual_semantic_label
            if case.expected_semantic_label is not None
            else None
        ),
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


def _lean_import_attempts(lean_result: Mapping[str, Any]) -> list[JsonDict]:
    attempts = lean_result.get("import_attempts")
    if not isinstance(attempts, list | tuple):
        return []
    sanitized: list[JsonDict] = []
    for attempt in attempts:
        if not isinstance(attempt, Mapping):
            continue
        item = {
            "attempt": attempt.get("attempt"),
            "imports": list(attempt.get("imports") or []),
            "status": attempt.get("status"),
            "passed": bool(attempt.get("passed")),
            "elapsed_seconds": attempt.get("elapsed_seconds"),
            "reason": _safe_text(attempt.get("reason"), limit=240),
            "stderr_summary": _safe_text(attempt.get("stderr_summary"), limit=240),
            "stdout_summary": _safe_text(attempt.get("stdout_summary"), limit=240),
            "fallback_used": bool(attempt.get("fallback_used")),
            "full_mathlib": bool(attempt.get("full_mathlib")),
        }
        sanitized.append(item)
    return sanitized


def _lean_import_fallback_reason(
    lean_result: Mapping[str, Any],
    attempts: Sequence[Mapping[str, Any]],
) -> str | None:
    warning = lean_result.get("fallback_warning")
    if isinstance(warning, str) and warning.strip():
        return _safe_text(warning, limit=240)
    for attempt in reversed(attempts):
        if attempt.get("fallback_used") or attempt.get("full_mathlib"):
            reason = attempt.get("reason")
            if isinstance(reason, str) and reason.strip():
                return _safe_text(reason, limit=240)
    return None


def _safe_text(value: Any, *, limit: int = 500) -> str:
    text = SENSITIVE_PATTERN.sub("[REDACTED]", str(value))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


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


def _optional_semantic_label(
    data: Mapping[str, Any],
    *,
    line_number: int,
) -> str | None:
    label = _optional_string(
        data,
        "expected_semantic_label",
        line_number=line_number,
    )
    if label is None or label in ALLOWED_SEMANTIC_LABELS:
        return label
    allowed = ", ".join(sorted(ALLOWED_SEMANTIC_LABELS))
    raise BenchmarkDatasetError(
        f"Line {line_number}: expected_semantic_label must be one of: {allowed}"
    )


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


def _blocking_drift_categories(validation_report: Mapping[str, Any]) -> list[str]:
    categories: list[str] = []
    for field_name in ("issue_taxonomy", "detected_drifts"):
        items = validation_report.get(field_name)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            category = item.get("category")
            if (
                isinstance(category, str)
                and str(item.get("severity") or "").lower() == "fail"
                and category not in categories
            ):
                categories.append(category)
    return categories


def _diagnostic_warning_drift_categories(
    validation_report: Mapping[str, Any],
) -> list[str]:
    categories: list[str] = []
    items = validation_report.get("issue_taxonomy")
    if not isinstance(items, list):
        return categories
    for item in items:
        if not isinstance(item, Mapping):
            continue
        category = item.get("category")
        if (
            isinstance(category, str)
            and str(item.get("source") or "").lower() == "diagnostics"
            and str(item.get("severity") or "").lower() == "warning"
            and category not in categories
        ):
            categories.append(category)
    return categories


def derive_actual_semantic_label(
    validation_report: Mapping[str, Any] | None,
    *,
    validation_verdict: str | None,
    lean_check_status: str | None,
) -> str:
    """Derive a benchmark-only semantic label from validation artifacts."""

    report = validation_report if isinstance(validation_report, Mapping) else {}
    if report.get("error_type") == "provider_validation_error":
        return UNKNOWN_SEMANTIC_LABEL
    if _is_hard_gate_failure(report, lean_check_status):
        return HARD_GATE_FAILURE_LABEL

    categories = set(_actual_drift_categories(report))
    blocking_categories = set(_blocking_drift_categories(report))
    diagnostic_warning_categories = set(
        _diagnostic_warning_drift_categories(report)
    )
    if "ambiguous_original" in categories:
        return AMBIGUOUS_OR_UNDERSPECIFIED_LABEL
    if (
        blocking_categories | diagnostic_warning_categories
    ).intersection(SEMANTIC_MISMATCH_CATEGORIES):
        return SEMANTIC_MISMATCH_LABEL
    if validation_verdict == "HIGH_CONFIDENCE":
        return SEMANTICALLY_CORRECT_LABEL
    if validation_verdict == "HUMAN_REVIEW" and _clean_human_review_semantic_pass(report):
        return SEMANTICALLY_CORRECT_LABEL
    if validation_verdict == "HUMAN_REVIEW" and _has_downgraded_critic_false_reject(report):
        return SEMANTICALLY_CORRECT_LABEL
    return UNKNOWN_SEMANTIC_LABEL


def semantic_regression_gate_reasons(metrics: Mapping[str, Any]) -> list[str]:
    reasons: list[str] = []
    false_accepts = int(metrics.get("semantic_false_accept_count") or 0)
    if false_accepts > 0:
        reasons.append(f"semantic_false_accept_count={false_accepts}")
    unknowns = int(metrics.get("semantic_unknown_count") or 0)
    if unknowns > 0:
        reasons.append(f"semantic_unknown_count={unknowns}")
    false_rejects = int(metrics.get("semantic_false_reject_count") or 0)
    if false_rejects > 0:
        reasons.append(f"semantic_false_reject_count={false_rejects}")
    mismatch_high_confidence = int(
        metrics.get("semantic_known_mismatch_high_confidence_count") or 0
    )
    if mismatch_high_confidence > 0:
        reasons.append(
            "semantic_known_mismatch_high_confidence_count="
            f"{mismatch_high_confidence}"
        )
    label_total = int(metrics.get("semantic_label_total") or 0)
    match_rate = metrics.get("semantic_label_match_rate")
    if label_total > 0 and (match_rate is None or float(match_rate) < 1.0):
        reasons.append(f"semantic_label_match_rate={match_rate}")
    category_total = int(metrics.get("semantic_expected_category_total") or 0)
    category_match_rate = metrics.get("semantic_expected_category_match_rate")
    if category_total > 0 and (
        category_match_rate is None or float(category_match_rate) < 1.0
    ):
        reasons.append(
            f"semantic_expected_category_match_rate={category_match_rate}"
        )
    return reasons


def _is_hard_gate_failure(
    validation_report: Mapping[str, Any],
    lean_check_status: str | None,
) -> bool:
    resolved_lean_status = lean_check_status or _report_lean_check_status(validation_report)
    if resolved_lean_status and resolved_lean_status != LeanCheckStatus.PASS_WITH_SORRY.value:
        return True

    hard_gates = validation_report.get("hard_gates")
    if isinstance(hard_gates, Mapping):
        if hard_gates.get("passed") is False:
            return True
        if hard_gates.get("lean_typecheck_passed") is False:
            return True
        issues = hard_gates.get("issues")
        if isinstance(issues, list) and issues:
            return True

    categories = set(_actual_drift_categories(validation_report))
    return bool(categories.intersection(SEMANTIC_HARD_GATE_CATEGORIES))


def _has_downgraded_critic_false_reject(validation_report: Mapping[str, Any]) -> bool:
    critic_calibration = validation_report.get("critic_calibration")
    critic_report = validation_report.get("critic")
    if isinstance(critic_calibration, Mapping):
        return bool(critic_calibration.get("downgraded"))
    if isinstance(critic_report, Mapping):
        return bool(critic_report.get("downgraded"))
    return False


def _clean_human_review_semantic_pass(validation_report: Mapping[str, Any]) -> bool:
    hard_gates = validation_report.get("hard_gates")
    if not isinstance(hard_gates, Mapping) or hard_gates.get("passed") is not True:
        return False
    hidden = validation_report.get("hidden_assumption_check")
    if isinstance(hidden, Mapping) and hidden.get("passed") is False:
        return False
    if set(_blocking_drift_categories(validation_report)).intersection(
        SEMANTIC_MISMATCH_CATEGORIES
    ):
        return False
    roundtrip = validation_report.get("roundtrip")
    critic = validation_report.get("critic")
    roundtrip_verdict = (
        str(roundtrip.get("verdict") or "").upper()
        if isinstance(roundtrip, Mapping)
        else ""
    )
    critic_verdict = (
        str(critic.get("effective_verdict") or critic.get("verdict") or "").upper()
        if isinstance(critic, Mapping)
        else ""
    )
    return roundtrip_verdict in {"PASS", "UNCERTAIN", "FAIL"} and critic_verdict in {
        "PASS",
        "UNCERTAIN",
        "FAIL",
    }


def _report_lean_check_status(validation_report: Mapping[str, Any]) -> str | None:
    lean_check_result = validation_report.get("lean_check_result")
    if not isinstance(lean_check_result, Mapping):
        return None
    status = lean_check_result.get("classification") or lean_check_result.get("status")
    return str(status) if isinstance(status, str) and status else None


def _semantic_label_matches(result: Mapping[str, Any]) -> bool:
    if result.get("semantic_label_match") is not None:
        return bool(result.get("semantic_label_match"))
    expected = result.get("expected_semantic_label")
    return bool(expected) and expected == _semantic_result_label(result)


def _semantic_false_accept(result: Mapping[str, Any]) -> bool:
    expected = result.get("expected_semantic_label")
    if not expected or expected == SEMANTICALLY_CORRECT_LABEL:
        return False
    return (
        _semantic_result_label(result) == SEMANTICALLY_CORRECT_LABEL
        or result.get("validation_verdict") == "HIGH_CONFIDENCE"
    )


def _semantic_false_reject(result: Mapping[str, Any]) -> bool:
    expected = result.get("expected_semantic_label")
    if expected != SEMANTICALLY_CORRECT_LABEL:
        return False
    return (
        _semantic_result_label(result) != SEMANTICALLY_CORRECT_LABEL
        or result.get("validation_verdict") == "REJECTED"
    )


def _semantic_result_label(result: Mapping[str, Any]) -> str:
    label = result.get("actual_semantic_label")
    return str(label) if isinstance(label, str) and label else UNKNOWN_SEMANTIC_LABEL


def _semantic_expected_label_counts(results: Sequence[Mapping[str, Any]]) -> JsonDict:
    counts = Counter(
        str(result.get("expected_semantic_label"))
        for result in results
        if result.get("expected_semantic_label")
    )
    return dict(sorted(counts.items()))


def _semantic_actual_label_counts(results: Sequence[Mapping[str, Any]]) -> JsonDict:
    counts = Counter(_semantic_result_label(result) for result in results)
    return dict(sorted(counts.items()))


def _semantic_confusion_matrix(results: Sequence[Mapping[str, Any]]) -> JsonDict:
    matrix: dict[str, Counter[str]] = {}
    for result in results:
        expected = result.get("expected_semantic_label")
        if not expected:
            continue
        expected_label = str(expected)
        matrix.setdefault(expected_label, Counter())[_semantic_result_label(result)] += 1
    return {
        expected: dict(sorted(actual_counts.items()))
        for expected, actual_counts in sorted(matrix.items())
    }


def _semantic_per_category_summary(results: Sequence[Mapping[str, Any]]) -> JsonDict:
    summary: dict[str, JsonDict] = {}
    for result in results:
        actual = set(_optional_result_str_list(result.get("actual_drift_categories")))
        for category in _optional_result_str_list(result.get("expected_drift_categories")):
            item = summary.setdefault(category, {"expected": 0, "matched": 0, "failed": 0})
            item["expected"] += 1
            if category in actual:
                item["matched"] += 1
            else:
                item["failed"] += 1
    return {
        category: {
            **counts,
            "match_rate": _rate(int(counts["matched"]), int(counts["expected"])),
        }
        for category, counts in sorted(summary.items())
    }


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
    fixture = _mock_fixture_id(problem)
    if _looks_like_polya_random_walk(problem):
        return {
            "language": language_hint or ("zh" if _contains_cjk(problem) else "en"),
            "canonical_english": POLYA_RANDOM_WALK_CANONICAL,
            "ambiguities": [
                "Local Mathlib random-walk and Polya recurrence APIs are not canonical."
            ],
            "confidence": 0.86,
        }
    if _looks_like_probability_process(problem):
        return {
            "language": language_hint or ("zh" if _contains_cjk(problem) else "en"),
            "canonical_english": _probability_canonical(problem),
            "ambiguities": _probability_ambiguities(problem),
            "confidence": 0.84,
        }
    is_group = _looks_like_group(problem) or fixture in {
        "group_correct",
        "stronger_statement",
        "wrong_object_model",
    }
    return {
        "language": language_hint or ("zh" if _contains_cjk(problem) else "en"),
        "canonical_english": (
            _fixture_canonical_english(fixture)
            or (
                "In any group, the identity element multiplied by any element equals that element."
                if is_group
                else "For every natural number n, the sum of the first n odd numbers is n squared."
            )
        ),
        "ambiguities": (
            ["The original statement is ambiguous or under-specified."]
            if fixture == "ambiguous_original"
            else []
        ),
        "confidence": 0.93,
    }


def _normalizer_response(_prompt_name: str, prompt: str) -> JsonDict:
    input_data = _prompt_input_json(prompt)
    canonical_english = str(input_data.get("canonical_english") or "")
    domain_hint = str(input_data.get("domain_hint") or "").strip()
    fixture = _mock_fixture_id(canonical_english)
    if _looks_like_polya_random_walk(canonical_english):
        return polya_normalizer_response()
    if domain_hint == "probability" or _looks_like_probability_process(canonical_english):
        return _probability_normalizer_response(canonical_english)
    is_group = domain_hint == "group_theory" or _looks_like_group(canonical_english)
    if fixture == "wrong_quantifier":
        return {
            "domain": "number_theory",
            "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
            "assumptions": [],
            "claim": "There exists a natural number n such that n = n.",
            "formal_choices": ["Use existential quantifier for n"],
            "ambiguities": [],
            "confidence": 0.9,
            "semantic_ir": _mock_quantifier_semantic_ir(
                canonical_statement=(
                    "There exists a natural number n such that n = n."
                ),
                kind="exists",
                variable_name="n",
                variable_type="Nat",
            ),
        }
    if fixture in {"nat_eq_self_false_critic", "order_correct"} or _looks_like_nat_eq_self(canonical_english):
        return {
            "domain": "number_theory",
            "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
            "assumptions": [],
            "claim": "n = n" if fixture != "order_correct" else "n <= n",
            "formal_choices": ["Use Nat for n"],
            "ambiguities": [],
            "confidence": 0.94,
        }
    if fixture in {"set_membership_correct", "list_membership_correct"}:
        collection_type = "Set Nat" if fixture == "set_membership_correct" else "List Nat"
        return {
            "domain": "set_order",
            "variables": [
                {"name": "s", "type": collection_type, "role": "collection"},
                {"name": "n", "type": "Nat", "role": "element"},
            ],
            "assumptions": [],
            "claim": "If n is in the collection, then n is in the collection.",
            "formal_choices": [
                "Use Set membership"
                if fixture == "set_membership_correct"
                else "Use List membership"
            ],
            "ambiguities": [],
            "confidence": 0.92,
        }
    if is_group:
        claim = "1 * a = a"
        assumptions = ["G is a group"]
        ambiguities: list[str] = []
        if fixture in {"stronger_statement", "wrong_object_model", "weaker_statement"}:
            claim = "a * a⁻¹ = 1"
        if fixture == "ambiguous_original":
            ambiguities = ["Left identity versus right identity is not explicit."]
        return {
            "domain": "group_theory",
            "variables": [
                {"name": "G", "type": "Type*", "role": "group"},
                {"name": "a", "type": "G", "role": "element"},
            ],
            "assumptions": assumptions,
            "claim": claim,
            "formal_choices": [
                "Use a type G with a Group typeclass",
                "Use 1 for the identity element",
                "Use multiplication notation",
            ],
            "ambiguities": ambiguities,
            "confidence": 0.9,
        }
    assumptions = ["0 < n"] if fixture == "missing_assumption" else []
    ambiguities = (
        ["Indexing convention for first n odd numbers is implicit."]
        if fixture == "ambiguous_original"
        else []
    )
    claim = "sum_{k=0}^{n-1} (2*k + 1) = n^2"
    formal_choices = [
        "Use Nat for n",
        "Use zero-based indexing",
        "Use Finset.range n",
        "The kth odd number is 2*k + 1",
    ]
    if fixture == "positive_odd_integers_correct":
        claim = "sum of the first n positive odd integers equals n^2"
        formal_choices.append("Positive modifies odd integers, not the count n")
    if fixture == "positive_integers_wrong_object":
        claim = "sum of the first n positive integers equals n*(n+1)/2"
        formal_choices = [
            "Use Nat for n",
            "Use Finset.range n",
            "The kth positive integer is k + 1",
        ]
    return {
        "domain": "number_theory",
        "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
        "assumptions": assumptions,
        "claim": claim,
        "formal_choices": formal_choices,
        "ambiguities": ambiguities,
        "confidence": 0.91,
    }


def _mock_quantifier_semantic_ir(
    *,
    canonical_statement: str,
    kind: str,
    variable_name: str,
    variable_type: str,
) -> JsonDict:
    return {
        "theorem_id": "benchmark_structured_quantifier_contract",
        "source_text": canonical_statement,
        "canonical_statement": canonical_statement,
        "domain_tags": ["number_theory"],
        "variables": [
            {
                "name": variable_name,
                "type": variable_type,
                "role": "quantified_object",
            }
        ],
        "quantifiers": [
            {
                "kind": kind,
                "variables": [variable_name],
                "scope": variable_type,
                "order": 1,
            }
        ],
        "assumptions": [],
        "conclusion": {
            "kind": "equality",
            "statement": f"{variable_name} = {variable_name}",
            "strength": "exact",
            "variables": [variable_name],
        },
        "theorem_family": "quantified_equality",
        "ambiguity_notes": [],
        "mathlib_hints": {
            "imports": ["Mathlib"],
            "namespaces": [],
            "structures": [],
            "theorem_names": [],
            "api_names": [],
            "expression_hints": [],
        },
        "target_lean_shape_hints": [f"Use an outer {kind} quantifier"],
        "validation_expectations": {
            "expected_conclusion_kinds": ["equality"],
        },
        "version": "semantic_ir_v1",
        "metadata": {"origin": "benchmark_mock_structured_fixture"},
    }


def _formalizer_response(_prompt_name: str, prompt: str) -> JsonDict:
    input_data = _prompt_input_json(prompt)
    original_problem = str(input_data.get("original_problem") or "")
    canonical_english = str(input_data.get("canonical_english") or "")
    fixture = _mock_fixture_id(original_problem) or _mock_fixture_id(canonical_english)
    if _looks_like_polya_random_walk(original_problem) or _looks_like_polya_random_walk(canonical_english):
        return {"candidates": [polya_candidate()]}
    normalized = input_data.get("normalized_intent") or {}
    domain = normalized.get("domain") if isinstance(normalized, Mapping) else None
    if domain == "probability" or _looks_like_probability_process(original_problem) or _looks_like_probability_process(canonical_english):
        return {"candidates": [_probability_candidate(original_problem or canonical_english)]}
    if fixture is not None:
        return {"candidates": [_fixture_candidate(fixture, domain)]}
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


def _fixture_candidate(fixture: str, domain: str | None) -> JsonDict:
    if domain == "group_theory":
        if fixture == "stronger_statement":
            return _candidate(
                theorem_name="p3c_stronger_statement",
                lean_code=(
                    "import Mathlib\n\n"
                    "set_option autoImplicit false\n\n"
                    "theorem p3c_stronger_statement {G : Type*} [CommGroup G] (a : G) :\n"
                    "    a * a⁻¹ = 1 := by\n"
                    "  sorry"
                ),
                notes=["P3C fixture uses CommGroup to trigger stronger_statement."],
                possible_issues=[fixture],
            )
        if fixture == "wrong_object_model":
            return _candidate(
                theorem_name="p3c_wrong_object_model",
                lean_code=(
                    "import Mathlib\n\n"
                    "set_option autoImplicit false\n\n"
                    "theorem p3c_wrong_object_model {G : Type*} [Monoid G] (a : G) :\n"
                    "    a = a := by\n"
                    "  sorry"
                ),
                notes=["P3C fixture uses Monoid for an inverse claim."],
                possible_issues=[fixture],
            )
        if fixture == "weaker_statement":
            return _candidate(
                theorem_name="p3d_weaker_statement",
                lean_code=(
                    "import Mathlib\n\n"
                    "set_option autoImplicit false\n\n"
                    "theorem p3d_weaker_statement {G : Type*} [Monoid G] (a : G) :\n"
                    "    a = a := by\n"
                    "  sorry"
                ),
                notes=["P3D fixture weakens a group inverse intent to Monoid reflexivity."],
                possible_issues=[fixture],
            )
        return _candidate(
            theorem_name="group_theory_identity_mul",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem group_theory_identity_mul {G : Type*} [Group G] (a : G) :\n"
                "    1 * a = a := by\n"
                "  sorry"
            ),
            notes=[
                "The group identity is represented by 1.",
                "The statement uses the Group typeclass from Mathlib.",
            ],
        )

    if fixture == "set_membership_correct":
        return _candidate(
            theorem_name="p3d_set_membership_correct",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3d_set_membership_correct (s : Set Nat) (n : Nat) :\n"
                "    n ∈ s -> n ∈ s := by\n"
                "  sorry"
            ),
            notes=["P3D fixture uses Set membership."],
        )
    if fixture == "list_membership_correct":
        return _candidate(
            theorem_name="p3d_list_membership_correct",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3d_list_membership_correct (xs : List Nat) (n : Nat) :\n"
                "    n ∈ xs -> n ∈ xs := by\n"
                "  sorry"
            ),
            notes=["P3D fixture uses List membership."],
        )
    if fixture == "order_correct":
        return _candidate(
            theorem_name="p3d_order_correct",
            lean_code=(
                "import Std\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3d_order_correct (n : Nat) :\n"
                "    n <= n := by\n"
                "  sorry"
            ),
            imports=["Std"],
            notes=["P3D fixture uses a simple order/equality statement."],
        )
    if fixture == "wrong_domain":
        return _candidate(
            theorem_name="p3c_wrong_domain",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3c_wrong_domain (n : Int) :\n"
                "    n = n := by\n"
                "  sorry"
            ),
            notes=["P3C fixture uses Int for a Nat intent."],
            possible_issues=[fixture],
        )
    if fixture == "wrong_domain_real":
        return _candidate(
            theorem_name="p3d_wrong_domain_real",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3d_wrong_domain_real (n : Real) :\n"
                "    n = n := by\n"
                "  sorry"
            ),
            notes=["P3D fixture uses Real for a Nat intent."],
            possible_issues=["wrong_domain"],
        )
    if fixture == "extra_assumption":
        return _candidate(
            theorem_name="p3d_extra_assumption",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3d_extra_assumption (n : Nat) (hn : 0 < n) :\n"
                "    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by\n"
                "  sorry"
            ),
            notes=["P3D fixture adds hn : 0 < n absent from normalized intent."],
            possible_issues=[fixture],
        )
    if fixture == "nat_eq_self_false_critic":
        return _candidate(
            theorem_name="nat_eq_self",
            lean_code=(
                "import Std\n\n"
                "set_option autoImplicit false\n\n"
                "theorem nat_eq_self (n : Nat) : n = n := by\n"
                "  sorry"
            ),
            imports=["Std"],
            notes=["P3D fixture is a simple correct Nat reflexivity statement."],
        )
    if fixture == "import_only_correct":
        return _candidate(
            theorem_name="p3d_import_only_correct",
            lean_code=(
                "import Mathlib.Algebra.BigOperators.Ring.Finset\n"
                "import Mathlib.Data.Finset.Range\n"
                "import Mathlib.Data.Nat.Basic\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3d_import_only_correct (n : Nat) :\n"
                "    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by\n"
                "  sorry"
            ),
            imports=[
                "Mathlib.Algebra.BigOperators.Ring.Finset",
                "Mathlib.Data.Finset.Range",
                "Mathlib.Data.Nat.Basic",
            ],
            notes=["P3D fixture uses narrow imports only."],
        )
    if fixture == "positive_odd_integers_correct":
        return _candidate(
            theorem_name="p3d_positive_odd_integers_correct",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3d_positive_odd_integers_correct (n : Nat) :\n"
                "    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by\n"
                "  sorry"
            ),
            notes=["P3D fixture keeps positive attached to odd integers, not n."],
        )
    if fixture == "off_by_one":
        return _candidate(
            theorem_name="p3c_off_by_one",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3c_off_by_one (n : Nat) :\n"
                "    (Finset.range (n + 1)).sum (fun k => 2 * k + 1) = n ^ 2 := by\n"
                "  sorry"
            ),
            notes=["P3C fixture uses Finset.range (n + 1)."],
            possible_issues=[fixture],
        )
    if fixture == "all_numbers_wrong_object":
        return _candidate(
            theorem_name="p3d_all_numbers_wrong_object",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3d_all_numbers_wrong_object (n : Nat) :\n"
                "    (Finset.range n).sum (fun k => k) = n ^ 2 := by\n"
                "  sorry"
            ),
            notes=["P3D fixture sums all range values instead of odd numbers."],
            possible_issues=["wrong_object_model"],
        )
    if fixture == "sum_as_product":
        return _candidate(
            theorem_name="p3d_sum_as_product",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3d_sum_as_product (n : Nat) :\n"
                "    (Finset.range n).prod (fun k => 2 * k + 1) = n ^ 2 := by\n"
                "  sorry"
            ),
            notes=["P3D fixture uses product instead of sum."],
            possible_issues=["wrong_conclusion"],
        )
    if fixture == "wrong_quantifier":
        return _candidate(
            theorem_name="p3d_wrong_quantifier",
            lean_code=(
                "import Std\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3d_wrong_quantifier (n : Nat) :\n"
                "    n = n := by\n"
                "  sorry"
            ),
            imports=["Std"],
            notes=["P3D fixture uses universal binder for existential intent."],
            possible_issues=[fixture],
        )
    if fixture == "positive_integers_wrong_object":
        return _candidate(
            theorem_name="p3d_positive_integers_wrong_object",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3d_positive_integers_wrong_object (n : Nat) :\n"
                "    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by\n"
                "  sorry"
            ),
            notes=["P3D fixture formalizes positive integers as odd numbers."],
            possible_issues=["wrong_object_model"],
        )
    if fixture == "wrong_conclusion":
        return _candidate(
            theorem_name="p3c_wrong_conclusion",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3c_wrong_conclusion (n : Nat) :\n"
                "    (Finset.range n).sum (fun k => 2 * k + 1) = n := by\n"
                "  sorry"
            ),
            notes=["P3C fixture changes the conclusion from n squared to n."],
            possible_issues=[fixture],
        )
    if fixture == "hard_gate_failure":
        return _candidate(
            theorem_name="p3c_hard_gate_failure",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3c_hard_gate_failure (n : Nat) :\n"
                "    n = n := by\n"
                "  sorry"
            ),
            notes=["P3C fixture makes the fake checker return SYNTAX_ERROR."],
            possible_issues=[fixture],
        )
    if fixture == "missing_assumption":
        return _candidate(
            theorem_name="p3c_missing_assumption",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3c_missing_assumption (n : Nat) :\n"
                "    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by\n"
                "  sorry"
            ),
            notes=["P3C fixture omits the normalized positivity assumption."],
            possible_issues=[fixture],
        )
    if fixture == "ambiguous_original":
        return _candidate(
            theorem_name="p3c_ambiguous_original",
            lean_code=(
                "import Mathlib\n\n"
                "set_option autoImplicit false\n\n"
                "theorem p3c_ambiguous_original (n : Nat) :\n"
                "    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by\n"
                "  sorry"
            ),
            notes=["P3C fixture keeps a plausible Lean statement for ambiguous original wording."],
            possible_issues=[fixture],
        )
    return _candidate(
        theorem_name="number_theory_sum_first_n_odd_numbers",
        lean_code=(
            "import Mathlib\n\n"
            "set_option autoImplicit false\n\n"
            "theorem number_theory_sum_first_n_odd_numbers (n : Nat) :\n"
            "    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by\n"
            "  sorry"
        ),
        notes=[
            "Finset.range n represents k = 0,...,n-1.",
            "The kth odd number is represented as 2 * k + 1.",
        ],
    )


def _candidate(
    *,
    theorem_name: str,
    lean_code: str,
    notes: list[str],
    imports: list[str] | None = None,
    possible_issues: list[str] | None = None,
) -> JsonDict:
    return {
        "theorem_name": theorem_name,
        "lean_code": lean_code,
        "imports": list(imports or ["Mathlib"]),
        "formalization_notes": notes,
        "possible_issues": list(possible_issues or []),
        "confidence": 0.7 if possible_issues else 0.86,
    }


def _probability_candidate(problem: str) -> JsonDict:
    lowered = problem.lower()
    theorem_name = "probability_benchmark_reviewable_statement"
    body = "A = A"
    extra_params = "(A B : Set Omega)"
    extra_assumptions = "(hA : MeasurableSet A) (hB : MeasurableSet B)"
    notes = [
        "Uses a real probability space with MeasureTheory.Measure.",
        "Keeps events as measurable Set Omega objects.",
    ]
    possible_issues = [
        "missing_api: exact Mathlib theorem/API mapping may need human review",
        "modeling: benchmark fixture preserves probability objects but does not prove the theorem",
    ]

    if "complement" in lowered:
        theorem_name = "probability_complement_review"
        extra_params = "(A : Set Omega)"
        extra_assumptions = "(hA : MeasurableSet A)"
        body = "mu Aᶜ = 1 - mu A"
    elif "union" in lowered and "disjoint" in lowered:
        theorem_name = "probability_disjoint_union_review"
        extra_assumptions = "(hA : MeasurableSet A) (hB : MeasurableSet B) (hDisjoint : Disjoint A B)"
        body = "mu (A ∪ B) = mu A + mu B"
    elif "union" in lowered and "at most" in lowered:
        theorem_name = "probability_union_bound_review"
        body = "mu (A ∪ B) <= mu A + mu B"
    elif "independent" in lowered:
        theorem_name = "probability_independence_product_review"
        extra_assumptions = "(hA : MeasurableSet A) (hB : MeasurableSet B) (hInd : ProbabilityTheory.IndepSet A B mu)"
        body = "mu (A ∩ B) = mu A * mu B"
        notes.append("Includes a Mathlib independence API marker for retrieval/validation.")
    elif "transient" in lowered:
        theorem_name = "probability_random_walk_transience_review"
        extra_params = "(d : Nat) (hd : 3 <= d) (X : Nat -> Omega -> Fin d -> Int)"
        extra_assumptions = ""
        body = "∀ᵐ omega ∂mu, ∃ N : Nat, ∀ n : Nat, N <= n -> X n omega ≠ fun _ => 0"
        notes = [
            "Keeps dimension d and a process on Fin d -> Int for Z^d.",
            "Transience predicate needs project-level modeling.",
        ]
        possible_issues.append("missing_api: no standard simple symmetric random walk transience API")
    elif "random walk" in lowered:
        theorem_name = "probability_random_walk_recurrence_review"
        extra_params = "(X : Nat -> Omega -> Int)"
        extra_assumptions = ""
        body = "(∀ᵐ omega ∂mu, ∀ N : Nat, ∃ n : Nat, N <= n ∧ X n omega = 0) = (∀ᵐ omega ∂mu, ∀ N : Nat, ∃ n : Nat, N <= n ∧ X n omega = 0)"
        notes = [
            "Keeps a one-dimensional integer-lattice stochastic process.",
            "Simple symmetric random-walk transition law needs human review.",
        ]
        possible_issues.append("missing_api: no standard simple symmetric random walk recurrence API")
    elif "recurrently" in lowered or "returns to the origin" in lowered or "recurrent" in lowered:
        theorem_name = "probability_recurrence_definition_review"
        extra_params = "(State : Type*) (origin : State) (X : Nat -> Omega -> State)"
        extra_assumptions = ""
        body = "(∀ᵐ omega ∂mu, ∀ N : Nat, ∃ n : Nat, N <= n ∧ X n omega = origin) = (∀ᵐ omega ∂mu, ∀ N : Nat, ∃ n : Nat, N <= n ∧ X n omega = origin)"
    elif "borel" in lowered or "infinitely many" in lowered:
        theorem_name = "probability_borel_cantelli_review"
        extra_params = "(A : Nat -> Set Omega)"
        extra_assumptions = "(hA : ∀ n, MeasurableSet (A n)) (hSummable : Summable fun n : Nat => mu (A n))"
        body = "mu {omega : Omega | ∀ N : Nat, ∃ n : Nat, N <= n ∧ omega ∈ A n} = 0"
        notes = [
            "Keeps an event sequence A : Nat -> Set Omega for Borel-Cantelli review.",
            "Exact summability/limsup API needs Mathlib-specific modeling.",
        ]
        possible_issues.append("missing_api: Borel-Cantelli exact API mapping requires review")
    elif "almost surely" in lowered or "almost sure" in lowered:
        theorem_name = "probability_almost_sure_implication_review"
        extra_assumptions = "(hA : MeasurableSet A) (hB : MeasurableSet B) (hImp : ∀ᵐ omega ∂mu, omega ∈ A -> omega ∈ B)"
        body = "mu A <= mu B"
    elif "expectation" in lowered and "sum" in lowered:
        theorem_name = "probability_expectation_linearity_review"
        extra_params = "(X Y : Omega -> Real)"
        extra_assumptions = "(hX : Measurable X) (hY : Measurable Y)"
        body = "MeasureTheory.integral mu (fun omega => X omega + Y omega) = MeasureTheory.integral mu X + MeasureTheory.integral mu Y"
        notes = [
            "Uses random variables Omega -> Real.",
            "Uses MeasureTheory.integral as the expectation surface for review.",
        ]
    elif "nonnegative" in lowered and "expectation" in lowered:
        theorem_name = "probability_nonnegative_expectation_review"
        extra_params = "(X : Omega -> Real)"
        extra_assumptions = "(hX : Measurable X) (hNonneg : ∀ᵐ omega ∂mu, 0 <= X omega)"
        body = "0 <= MeasureTheory.integral mu X"
    elif "markov chain" in lowered or "hitting time" in lowered:
        theorem_name = "probability_hitting_time_review"
        extra_params = "(State : Type*) (X : Nat -> Omega -> State) (S : Set State)"
        extra_assumptions = ""
        body = "∀ omega : Omega, (∃ n : Nat, X n omega ∈ S) -> ∃ n : Nat, X n omega ∈ S ∧ ∀ m : Nat, m < n -> X m omega ∉ S"
        notes = [
            "Keeps a stochastic process X : Nat -> Omega -> State and a hitting set S.",
            "Local Mathlib has hitting-time support, but project-level Markov-chain API is missing.",
        ]
        possible_issues.append("missing_api: no project MarkovChain structure matching this benchmark")
    elif "finite uniform" in lowered or "singleton" in lowered:
        theorem_name = "probability_finite_uniform_space_review"
        extra_params = "[Fintype Omega] (omega : Omega)"
        extra_assumptions = ""
        body = "mu ({omega} : Set Omega) = (1 / (Fintype.card Omega : ENNReal))"
    elif "subset" in lowered:
        theorem_name = "probability_event_subset_monotonicity_review"
        extra_assumptions = "(hA : MeasurableSet A) (hB : MeasurableSet B) (hSub : A ⊆ B)"
        body = "mu A <= mu B"
    lean_code = (
        "import Mathlib.MeasureTheory.Measure.ProbabilityMeasure\n"
        "import Mathlib.Probability.Independence.Basic\n"
        "import Mathlib.Data.Real.Basic\n"
        "import Mathlib.Data.Fin.Basic\n"
        "import Mathlib.Data.Int.Basic\n\n"
        "set_option autoImplicit false\n\n"
        f"theorem {theorem_name} "
        "{Omega : Type*} [MeasurableSpace Omega] "
        f"(mu : MeasureTheory.Measure Omega) {extra_params} "
        f"(hProb : MeasureTheory.IsProbabilityMeasure mu) {extra_assumptions} :\n"
        f"    {body} := by\n"
        "  sorry"
    )
    return _candidate(
        theorem_name=theorem_name,
        lean_code=lean_code,
        imports=[
            "Mathlib.MeasureTheory.Measure.ProbabilityMeasure",
            "Mathlib.Probability.Independence.Basic",
            "Mathlib.Data.Real.Basic",
            "Mathlib.Data.Fin.Basic",
            "Mathlib.Data.Int.Basic",
        ],
        notes=notes,
        possible_issues=possible_issues,
    )


def _backtranslator_response(_prompt_name: str, prompt: str) -> JsonDict:
    input_data = _prompt_input_json(prompt)
    lean_code = str(input_data.get("lean_code") or "")
    if "probability_" in lean_code:
        return _probability_backtranslator_response(lean_code)
    if "nat_eq_self" in lean_code:
        return {
            "natural_language": "For every natural number n, n is equal to itself.",
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "n = n",
            "ambiguities": [],
            "confidence": 0.7,
        }
    if "p3c_wrong_domain" in lean_code:
        return {
            "natural_language": "For every integer n, n equals itself.",
            "variables": ["n : Int"],
            "assumptions": [],
            "claim": "n = n",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3d_wrong_domain_real" in lean_code:
        return {
            "natural_language": "For every real number n, n equals itself.",
            "variables": ["n : Real"],
            "assumptions": [],
            "claim": "n = n",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3d_wrong_quantifier" in lean_code:
        return {
            "natural_language": "For every natural number n, n equals itself.",
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "n = n",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3c_off_by_one" in lean_code:
        return {
            "natural_language": "For every natural number n, the sum through n equals n squared.",
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "The summation uses one extra term.",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3c_wrong_conclusion" in lean_code:
        return {
            "natural_language": "For every natural number n, the sum equals n.",
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "The sum equals n.",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3d_all_numbers_wrong_object" in lean_code:
        return {
            "natural_language": "For every natural number n, the sum of the first n numbers equals n squared.",
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "The sum uses k rather than the kth odd number.",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3d_sum_as_product" in lean_code:
        return {
            "natural_language": "For every natural number n, the product of the first n odd numbers equals n squared.",
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "A product is used instead of a sum.",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3d_positive_integers_wrong_object" in lean_code:
        return {
            "natural_language": "For every natural number n, the sum of the first n positive odd integers is n squared.",
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "Odd integers are used instead of positive integers.",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3c_missing_assumption" in lean_code:
        return {
            "natural_language": "For every natural number n, the sum equals n squared.",
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "The first n odd numbers sum to n squared.",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3d_extra_assumption" in lean_code:
        return {
            "natural_language": "For every positive natural number n, the sum equals n squared.",
            "variables": ["n : Nat"],
            "assumptions": ["0 < n"],
            "claim": "The first n odd numbers sum to n squared.",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3c_ambiguous_original" in lean_code:
        return {
            "natural_language": "For every natural number n, the first n odd numbers sum to n squared.",
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "The first n odd numbers sum to n squared.",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3c_stronger_statement" in lean_code:
        return {
            "natural_language": "In every commutative group, a times its inverse is one.",
            "variables": ["G : Type*", "a : G"],
            "assumptions": ["CommGroup G"],
            "claim": "a times its inverse is one.",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3c_wrong_object_model" in lean_code:
        return {
            "natural_language": "In every monoid, a equals itself.",
            "variables": ["G : Type*", "a : G"],
            "assumptions": ["Monoid G"],
            "claim": "a = a",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3d_weaker_statement" in lean_code:
        return {
            "natural_language": "In every monoid, a equals itself.",
            "variables": ["G : Type*", "a : G"],
            "assumptions": ["Monoid G"],
            "claim": "a = a",
            "ambiguities": [],
            "confidence": 0.76,
        }
    if "p3d_set_membership_correct" in lean_code:
        return {
            "natural_language": "For every set of natural numbers s and natural number n, if n is in s then n is in s.",
            "variables": ["s : Set Nat", "n : Nat"],
            "assumptions": ["n ∈ s"],
            "claim": "n ∈ s",
            "ambiguities": [],
            "confidence": 0.88,
        }
    if "p3d_list_membership_correct" in lean_code:
        return {
            "natural_language": "For every list of natural numbers xs and natural number n, if n is in xs then n is in xs.",
            "variables": ["xs : List Nat", "n : Nat"],
            "assumptions": ["n ∈ xs"],
            "claim": "n ∈ xs",
            "ambiguities": [],
            "confidence": 0.88,
        }
    if "p3d_order_correct" in lean_code:
        return {
            "natural_language": "For every natural number n, n is less than or equal to itself.",
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "n <= n",
            "ambiguities": [],
            "confidence": 0.88,
        }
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


def _critic_response(_prompt_name: str, prompt: str) -> JsonDict:
    input_data = _prompt_input_json(prompt)
    lean_code = str(input_data.get("lean_code") or "")
    if "probability_" in lean_code:
        return {
            "label": "UNCERTAIN",
            "score": 0.72,
            "issues": [
                "missing_api: probability/random-process benchmark fixture requires Mathlib/project API review"
            ],
            "reasoning": "The candidate preserves probability objects but uses review-level modeling.",
            "confidence": 0.78,
        }
    if "nat_eq_self" in lean_code:
        return {
            "label": "FAIL",
            "score": 0.1,
            "issues": [],
            "reasoning": "The critic disagreed but did not identify semantic drift.",
            "confidence": 0.85,
        }
    for marker, issue in {
        "p3c_wrong_domain": "wrong domain: Nat intent is represented over Int",
        "p3d_wrong_domain_real": "wrong domain: Nat intent is represented over Real",
        "p3c_wrong_conclusion": "wrong conclusion: the sum equals n instead of n squared",
        "p3d_sum_as_product": "wrong conclusion: product is used instead of sum",
        "p3c_stronger_statement": "stronger statement: uses CommGroup for a Group intent",
        "p3c_wrong_object_model": "wrong object model: inverse claim is modeled with Monoid",
        "p3d_all_numbers_wrong_object": "wrong object model: all numbers are summed instead of odd numbers",
        "p3d_positive_integers_wrong_object": "wrong object model: positive integers were formalized as odd integers",
        "p3d_wrong_quantifier": "wrong quantifier: existential intent was formalized with a universal binder",
        "p3d_weaker_statement": "weaker statement: uses Monoid/reflexivity for a Group inverse intent",
    }.items():
        if marker in lean_code:
            return {
                "label": "FAIL",
                "score": 0.2,
                "issues": [issue],
                "reasoning": issue,
                "confidence": 0.86,
            }
    for marker, issue in {
        "p3c_off_by_one": "off by one indexing: Finset.range (n + 1) is used",
        "p3c_missing_assumption": "missing assumption: 0 < n is absent from Lean",
        "p3c_ambiguous_original": "ambiguous original: indexing convention is under-specified",
    }.items():
        if marker in lean_code:
            return {
                "label": "UNCERTAIN",
                "score": 0.45,
                "issues": [issue],
                "reasoning": issue,
                "confidence": 0.75,
            }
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


def _looks_like_nat_eq_self(text: str) -> bool:
    lowered = text.lower()
    return (
        "natural number" in lowered
        and "n" in lowered
        and (
            "equal to itself" in lowered
            or "equals itself" in lowered
            or "n = n" in lowered
        )
    )


def _looks_like_probability_process(text: str) -> bool:
    lowered = text.lower()
    markers = (
        "probability",
        "event",
        "random variable",
        "stochastic process",
        "expectation",
        "independent",
        "almost sure",
        "almost surely",
        "markov chain",
        "hitting time",
        "random walk",
        "recurrent",
        "transient",
        "borel-cantelli",
        "borel cantelli",
    )
    return any(marker in lowered for marker in markers)


def _probability_canonical(problem: str) -> str:
    text = " ".join(problem.split())
    if _looks_like_polya_random_walk(text):
        return POLYA_RANDOM_WALK_CANONICAL
    return text


def _probability_ambiguities(problem: str) -> list[str]:
    lowered = problem.lower()
    ambiguities: list[str] = []
    if any(marker in lowered for marker in ("random walk", "markov chain", "hitting time", "recurrent", "transient")):
        ambiguities.append(
            "Local Mathlib/project APIs for random walks, Markov chains, recurrence, and hitting times may require explicit modeling."
        )
    if any(marker in lowered for marker in ("expectation", "random variable")):
        ambiguities.append(
            "Expectation statements require integrability and scalar/model choices."
        )
    if any(marker in lowered for marker in ("event", "probability")):
        ambiguities.append(
            "Events should be represented as measurable sets under a probability measure."
        )
    return ambiguities


def _probability_normalizer_response(canonical_english: str) -> JsonDict:
    lowered = canonical_english.lower()
    theorem_id = _probability_theorem_id(canonical_english)
    variables: list[JsonDict] = [
        {"name": "Omega", "type": "Type*", "role": "sample_space"},
        {"name": "mu", "type": "MeasureTheory.Measure Omega", "role": "probability_measure"},
    ]
    assumptions = ["mu is a probability measure"]
    formal_choices = [
        "Use MeasureTheory.Measure for the probability measure",
        "Use MeasureTheory.IsProbabilityMeasure for probability-space semantics",
    ]
    probability_ir: JsonDict = {
        "probability_space": {"sample_space": "Omega", "sigma_algebra": "MeasurableSpace Omega"},
        "measure": {"name": "mu", "type": "MeasureTheory.Measure Omega"},
        "probability_measure": {"measure": "mu", "predicate": "MeasureTheory.IsProbabilityMeasure mu"},
        "events": [],
        "random_variables": [],
        "stochastic_processes": [],
        "independence": [],
        "almost_sure": [],
        "expectation": [],
        "markov_chain": None,
        "random_walk": None,
        "simple_symmetric_random_walk": None,
        "integer_lattice": None,
        "lattice_point": None,
        "recurrence": None,
        "transience": None,
        "hitting_time": None,
        "dimension_parameter": None,
        "classification": None,
        "missing_api": [],
        "modeling_choices": [
            "Benchmark normalizer uses a review-level probability model."
        ],
    }
    claim = canonical_english
    domain_tags = ["probability"]
    conclusion_kind = "probability_statement"
    conclusion_strength = "exact"
    expected_conclusion_kinds = ["probability_statement"]

    if _looks_like_random_walk_statement(lowered):
        domain_tags = ["probability", "random_walk"]
        variables.extend(
            [
                {"name": "d", "type": "Nat", "role": "dimension"},
                {"name": "X", "type": "Nat -> Omega -> Fin d -> Int", "role": "stochastic_process"},
            ]
        )
        probability_ir.update(
            {
                "stochastic_processes": [
                    {"name": "X", "index": "Nat", "state_space": "Fin d -> Int"}
                ],
                "random_walk": {"process": "X", "state_space": "Z^d"},
                "simple_symmetric_random_walk": {
                    "process": "X",
                    "transition": "nearest-neighbor symmetric steps",
                },
                "integer_lattice": {"notation": "Z^d", "point_type": "Fin d -> Int"},
                "lattice_point": {"type": "Fin d -> Int", "origin": "fun _ => 0"},
                "dimension_parameter": {"name": "d", "type": "Nat"},
                "missing_api": [
                    "missing_api: no standard local simple symmetric random walk API",
                    "missing_api: no standard local recurrence/transience predicate",
                ],
            }
        )
        formal_choices.extend(
            [
                "Represent Z^d as Fin d -> Int",
                "Represent the process as X : Nat -> Omega -> Fin d -> Int",
            ]
        )
        if "transient" in lowered:
            conclusion_kind = "transience"
            conclusion_strength = "classification" if "dimension" in lowered else "almost_sure"
            expected_conclusion_kinds = ["transience"]
            probability_ir["transience"] = {
                "process": "X",
                "meaning": "not almost surely infinitely many returns",
            }
        else:
            conclusion_kind = "recurrence"
            conclusion_strength = "classification" if ("if and only if" in lowered or "iff" in lowered) else "almost_sure"
            expected_conclusion_kinds = ["recurrence"]
            probability_ir["recurrence"] = {
                "process": "X",
                "meaning": "almost surely infinitely many returns to origin",
            }
        if "if and only if" in lowered or "iff" in lowered:
            conclusion_kind = "classification"
            expected_conclusion_kinds = ["classification"]
            probability_ir["classification"] = {
                "iff": True,
                "condition": "d = 1 or d = 2",
            }
    elif "recurrently" in lowered or "returns to the origin" in lowered or "recurrence" in lowered:
        conclusion_kind = "recurrence"
        conclusion_strength = "almost_sure"
        expected_conclusion_kinds = ["recurrence"]
        variables.extend(
            [
                {"name": "State", "type": "Type*", "role": "state_space"},
                {"name": "origin", "type": "State", "role": "origin"},
                {"name": "X", "type": "Nat -> Omega -> State", "role": "stochastic_process"},
            ]
        )
        probability_ir["stochastic_processes"] = [
            {"name": "X", "index": "Nat", "state_space": "State"}
        ]
        probability_ir["recurrence"] = {
            "process": "X",
            "meaning": "almost surely for every N there exists n >= N returning to origin",
        }
        probability_ir["almost_sure"] = [
            {
                "statement": "forall N, exists n >= N with X n omega = origin",
                "measure": "mu",
            }
        ]
    elif "hitting time" in lowered or "markov chain" in lowered:
        conclusion_kind = "hitting_time"
        expected_conclusion_kinds = ["hitting_time"]
        variables.extend(
            [
                {"name": "State", "type": "Type*", "role": "state_space"},
                {"name": "X", "type": "Nat -> Omega -> State", "role": "stochastic_process"},
            ]
        )
        probability_ir["stochastic_processes"] = [
            {"name": "X", "index": "Nat", "state_space": "State"}
        ]
        probability_ir["hitting_time"] = {
            "process": "X",
            "target": "state or set of states",
            "meaning": "first n with X n in target",
        }
        probability_ir["missing_api"] = [
            "missing_api: project Markov-chain structure is not standardized"
        ]
    elif "expectation" in lowered or "random variable" in lowered:
        conclusion_kind = "expectation"
        expected_conclusion_kinds = ["expectation"]
        variables.append({"name": "X", "type": "Omega -> Real", "role": "random_variable"})
        probability_ir["random_variables"] = [
            {"name": "X", "type": "Omega -> Real", "measurable": True}
        ]
        probability_ir["expectation"] = [
            {"expression": "MeasureTheory.integral mu X"}
        ]
        assumptions.append("random variables are measurable and integrable as needed")
    else:
        variables.extend(
            [
                {"name": "A", "type": "Set Omega", "role": "event"},
                {"name": "B", "type": "Set Omega", "role": "event"},
            ]
        )
        assumptions.extend(["A is measurable", "B is measurable when present"])
        probability_ir["events"] = [
            {"name": "A", "type": "Set Omega", "measurable": True},
            {"name": "B", "type": "Set Omega", "measurable": True},
        ]
        if "independent" in lowered:
            probability_ir["independence"] = [
                {"events": ["A", "B"], "measure": "mu"}
            ]
        if "almost" in lowered:
            probability_ir["almost_sure"] = [
                {"statement": "A implies B almost surely", "measure": "mu"}
            ]
            conclusion_kind = "almost_sure_implication"
            expected_conclusion_kinds = ["almost_sure"]
        elif "independent" in lowered:
            conclusion_kind = "independence_probability_product"
            expected_conclusion_kinds = ["independence"]
        elif "subset" in lowered:
            conclusion_kind = "event_monotonicity"
            expected_conclusion_kinds = ["monotonicity"]
        elif "union" in lowered:
            conclusion_kind = "event_union_probability"
            expected_conclusion_kinds = ["probability_measure"]

    semantic_ir = _probability_semantic_ir(
        theorem_id=theorem_id,
        canonical_statement=canonical_english,
        domain_tags=domain_tags,
        variables=variables,
        assumptions=assumptions,
        conclusion_kind=conclusion_kind,
        conclusion_statement=claim,
        conclusion_strength=conclusion_strength,
        formal_choices=formal_choices,
        ambiguities=_probability_ambiguities(canonical_english),
        probability_ir=probability_ir,
        expected_conclusion_kinds=expected_conclusion_kinds,
    )

    return {
        "domain": "probability",
        "variables": variables,
        "assumptions": assumptions,
        "claim": claim,
        "formal_choices": formal_choices,
        "ambiguities": _probability_ambiguities(canonical_english),
        "probability_ir": probability_ir,
        "semantic_ir": semantic_ir,
        "confidence": 0.82,
    }


def _probability_theorem_id(text: str) -> str:
    lowered = text.lower()
    if "polya" in lowered or ("random walk" in lowered and "if and only if" in lowered):
        return "prob_polya_recurrence_zd_iff_dim_1_or_2"
    slug = re.sub(r"[^a-z0-9]+", "_", lowered).strip("_")
    return ("prob_" + slug[:72]).rstrip("_") or "probability_statement"


def _looks_like_random_walk_statement(lowered_text: str) -> bool:
    return any(
        marker in lowered_text
        for marker in (
            "random walk",
            "integer lattice",
            "z^d",
            " z ",
        )
    )


def _probability_semantic_ir(
    *,
    theorem_id: str,
    canonical_statement: str,
    domain_tags: list[str],
    variables: list[JsonDict],
    assumptions: list[str],
    conclusion_kind: str,
    conclusion_statement: str,
    conclusion_strength: str,
    formal_choices: list[str],
    ambiguities: list[str],
    probability_ir: JsonDict,
    expected_conclusion_kinds: list[str],
) -> JsonDict:
    ir_variables = []
    for variable in variables:
        role = str(variable.get("role") or "object")
        ir_variables.append(
            {
                "name": str(variable.get("name") or role),
                "type": str(variable.get("type") or "Type*"),
                "role": role,
                "domain": "probability",
            }
        )
    ir_assumptions = [
        {
            "id": f"assumption_{index + 1}",
            "kind": _probability_assumption_kind(statement),
            "statement": str(statement),
            "variables": [],
        }
        for index, statement in enumerate(assumptions or ["mu is a probability measure"])
    ]
    ambiguity_notes = [
        {
            "topic": f"probability_modeling_{index + 1}",
            "description": ambiguity,
            "severity": "medium",
            "resolution": "Keep candidate in HUMAN_REVIEW unless exact Mathlib API is confirmed.",
        }
        for index, ambiguity in enumerate(ambiguities)
    ]
    return {
        "theorem_id": theorem_id,
        "source_text": canonical_statement,
        "canonical_statement": canonical_statement,
        "domain_tags": domain_tags,
        "variables": ir_variables,
        "quantifiers": [
            {
                "kind": "forall",
                "variables": [str(variable.get("name")) for variable in variables if variable.get("name")],
                "scope": "probability space objects and process/event variables",
                "order": 1,
            }
        ],
        "assumptions": ir_assumptions,
        "conclusion": {
            "kind": conclusion_kind,
            "statement": conclusion_statement,
            "strength": conclusion_strength,
            "variables": [str(variable.get("name")) for variable in variables if variable.get("name")],
            "expression_hints": formal_choices,
        },
        "theorem_family": theorem_id,
        "ambiguity_notes": ambiguity_notes,
        "mathlib_hints": {
            "imports": [
                "Mathlib.MeasureTheory.Measure.ProbabilityMeasure",
                "Mathlib.Probability.Independence.Basic",
                "Mathlib.Data.Fin.Basic",
                "Mathlib.Data.Int.Basic",
            ],
            "namespaces": ["MeasureTheory", "ProbabilityTheory"],
            "api_names": [
                "MeasureTheory.Measure",
                "MeasureTheory.IsProbabilityMeasure",
                "MeasurableSet",
                "Filter.Eventually",
                "ProbabilityTheory.IndepSet",
            ],
            "expression_hints": formal_choices,
        },
        "target_lean_shape_hints": formal_choices,
        "validation_expectations": {
            "required_assumption_kinds": ["probability_measure"],
            "expected_conclusion_kinds": expected_conclusion_kinds,
            "requires_human_ambiguity_resolution": bool(ambiguity_notes),
        },
        "probability_ir": probability_ir,
        "version": "semantic_ir_v1",
    }


def _probability_assumption_kind(statement: str) -> str:
    lowered = statement.lower()
    if "probability" in lowered:
        return "probability_measure"
    if "measurable" in lowered:
        return "measurability"
    if "integrable" in lowered:
        return "integrability"
    return "probability_assumption"


def _probability_backtranslator_response(lean_code: str) -> JsonDict:
    if "random_walk_transience" in lean_code:
        natural_language = (
            "For dimensions d at least 3, a stochastic process on Z^d is modeled for review of transience."
        )
    elif "random_walk_recurrence" in lean_code:
        natural_language = (
            "A stochastic process on the integer lattice returns to the origin infinitely often almost surely."
        )
    elif "recurrence_definition" in lean_code:
        natural_language = (
            "A stochastic process is recurrent when almost surely for every N there is n >= N returning to the origin."
        )
    elif "hitting_time" in lean_code:
        natural_language = (
            "For a stochastic process, a hitting-time target is represented as the first time the process reaches a state set."
        )
    elif "expectation" in lean_code:
        natural_language = (
            "A probability-space statement about real-valued random variables and expectation."
        )
    elif "independence" in lean_code:
        natural_language = (
            "A probability-space statement about independent events and their intersection probability."
        )
    else:
        natural_language = (
            "A probability-space statement about measurable events under a probability measure."
        )
    return {
        "natural_language": natural_language,
        "variables": ["Omega : Type*", "mu : MeasureTheory.Measure Omega"],
        "assumptions": ["MeasureTheory.IsProbabilityMeasure mu"],
        "claim": natural_language,
        "ambiguities": [
            "The probability/random-process fixture requires human review for exact Mathlib API choices."
        ],
        "confidence": 0.74,
    }


def _contains_cjk(text: str) -> bool:
    return any("\u4e00" <= char <= "\u9fff" for char in text)


def _mock_fixture_id(text: str) -> str | None:
    if MOCK_FIXTURE_MARKER not in text:
        return None
    lowered = text.lower()
    for fixture_id in (
        "positive_odd_integers_correct",
        "positive_integers_wrong_object",
        "import_only_correct",
        "wrong_domain_real",
        "wrong_domain",
        "wrong_conclusion",
        "wrong_quantifier",
        "stronger_statement",
        "weaker_statement",
        "extra_assumption",
        "missing_assumption",
        "off_by_one",
        "all_numbers_wrong_object",
        "sum_as_product",
        "ambiguous_original",
        "hard_gate_failure",
        "wrong_object_model",
        "nat_eq_self_false_critic",
        "set_membership_correct",
        "list_membership_correct",
        "order_correct",
        "group_correct",
        "number_correct",
    ):
        if fixture_id in lowered:
            return fixture_id
    return None


def _fixture_canonical_english(fixture: str | None) -> str | None:
    if fixture == "group_correct":
        return (
            f"{MOCK_FIXTURE_MARKER} group_correct. "
            "In any group, the identity element multiplied by any element equals that element."
        )
    if fixture in {"stronger_statement", "wrong_object_model"}:
        return (
            f"{MOCK_FIXTURE_MARKER} {fixture}. "
            "In a group, every element times its inverse is the identity."
        )
    if fixture == "weaker_statement":
        return (
            f"{MOCK_FIXTURE_MARKER} weaker_statement. "
            "In a group, every element times its inverse is the identity."
        )
    if fixture == "ambiguous_original":
        return f"{MOCK_FIXTURE_MARKER} ambiguous_original. The first n odd numbers sum to n squared."
    if fixture == "nat_eq_self_false_critic":
        return "For every natural number n, n is equal to itself."
    if fixture == "wrong_quantifier":
        return (
            f"{MOCK_FIXTURE_MARKER} wrong_quantifier. "
            "There exists a natural number n such that n equals itself."
        )
    if fixture == "positive_odd_integers_correct":
        return (
            f"{MOCK_FIXTURE_MARKER} positive_odd_integers_correct. "
            "For every natural number n, the sum of the first n positive odd integers is n squared."
        )
    if fixture == "missing_assumption":
        return (
            f"{MOCK_FIXTURE_MARKER} missing_assumption. "
            "For every positive natural number n, the sum of the first n odd numbers is n squared."
        )
    if fixture == "positive_integers_wrong_object":
        return (
            f"{MOCK_FIXTURE_MARKER} positive_integers_wrong_object. "
            "For every natural number n, the sum of the first n positive integers is n times n plus one over two."
        )
    if fixture == "set_membership_correct":
        return (
            f"{MOCK_FIXTURE_MARKER} set_membership_correct. "
            "For every set of natural numbers s and natural number n, if n belongs to s, then n belongs to s."
        )
    if fixture == "list_membership_correct":
        return (
            f"{MOCK_FIXTURE_MARKER} list_membership_correct. "
            "For every list of natural numbers xs and natural number n, if n belongs to xs, then n belongs to xs."
        )
    if fixture == "order_correct":
        return (
            f"{MOCK_FIXTURE_MARKER} order_correct. "
            "For every natural number n, n is less than or equal to itself."
        )
    if fixture:
        return (
            f"{MOCK_FIXTURE_MARKER} {fixture}. "
            "For every natural number n, the sum of the first n odd numbers is n squared."
        )
    return None


def _looks_like_polya_random_walk(text: str) -> bool:
    lowered = text.lower()
    return bool(
        (
            "random walk" in lowered
            and ("z^d" in lowered or "integer lattice" in lowered)
            and ("recurrent" in lowered or "recurrence" in lowered)
            and ("d is 1 or 2" in lowered or "d = 1" in lowered or "one or two" in lowered)
        )
        or POLYA_RANDOM_WALK_PROBLEM.lower() in lowered
    )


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
    parser.add_argument(
        "--fail-on-semantic-regression",
        action="store_true",
        help=(
            "Exit nonzero when labeled semantic benchmark cases have false "
            "accepts, false rejects, unknown actual labels, imperfect label "
            "or category match rate, or known mismatches with HIGH_CONFIDENCE."
        ),
    )
    parser.add_argument(
        "--fail-on-p3-regression",
        action="store_true",
        help=(
            "Alias for the stricter offline P3 semantic regression gate. "
            "Kept separate from older reports for operator clarity."
        ),
    )
    parser.add_argument(
        "--validate-ir-only",
        action="store_true",
        help=(
            "Validate a hard-theorem semantic IR JSONL dataset offline without "
            "running the pipeline, Lean, retrieval, or providers."
        ),
    )
    parser.add_argument(
        "--audit-semantic-ir",
        action="store_true",
        help=(
            "Run the offline hard-theorem semantic drift audit over expected IR, "
            "semantic retrieval plans, formalizer payloads, and repair payloads. "
            "Exits nonzero when audit failures exist."
        ),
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
