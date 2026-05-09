"""Synchronous in-memory formalization pipeline skeleton."""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field, is_dataclass
from threading import Lock
from typing import Any, Callable, Mapping

from app.core.llm_factory import create_llm_client
from app.core.status import TaskStatus
from app.lean.checker import LeanCheckResult, check_lean_candidate
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient, LLMProviderCallError, LLMResponseError
from app.llm.schemas import (
    CanonicalizerRequest,
    FormalizerRequest,
    LLMCallRecord,
    LeanCandidateDraft,
    NormalizerRequest,
    to_jsonable,
)


JsonDict = dict[str, Any]
LeanCheckerCallable = Callable[[str], LeanCheckResult | Mapping[str, Any]]


@dataclass(frozen=True)
class FormalizationInput:
    problem: str
    language_hint: str | None = None
    domain_hint: str | None = None
    max_candidates: int = 5


@dataclass
class CandidateResult:
    candidate_id: str
    theorem_name: str
    lean_code: str
    imports: list[str]
    formalization_notes: list[str]
    possible_issues: list[str]
    confidence: float
    lean_check_result: JsonDict | None = None

    @classmethod
    def from_draft(cls, draft: LeanCandidateDraft) -> "CandidateResult":
        return cls(
            candidate_id=str(uuid.uuid4()),
            theorem_name=draft.theorem_name,
            lean_code=draft.lean_code,
            imports=list(draft.imports),
            formalization_notes=list(draft.formalization_notes),
            possible_issues=list(draft.possible_issues),
            confidence=draft.confidence,
        )

    @property
    def passed_lean(self) -> bool:
        return bool(self.lean_check_result and self.lean_check_result.get("passed"))

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass
class FormalizationTask:
    task_id: str
    status: TaskStatus
    original_problem: str
    language_hint: str | None = None
    domain_hint: str | None = None
    max_candidates: int = 5
    canonical_english: str | None = None
    normalized_intent: JsonDict | None = None
    candidates: list[CandidateResult] = field(default_factory=list)
    best_candidate: CandidateResult | None = None
    lean_check_result: JsonDict | None = None
    llm_calls: list[JsonDict] = field(default_factory=list)
    errors: list[JsonDict] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def set_status(self, status: TaskStatus) -> None:
        self.status = status
        self.updated_at = time.time()

    def add_error(
        self,
        *,
        stage: str,
        message: str,
        details: Mapping[str, Any] | None = None,
        retryable: bool = False,
    ) -> None:
        self.errors.append(
            {
                "stage": stage,
                "message": message,
                "details": dict(details or {}),
                "retryable": retryable,
                "task_id": self.task_id,
            }
        )
        self.updated_at = time.time()

    def to_dict(self) -> JsonDict:
        return {
            "task_id": self.task_id,
            "status": self.status.value,
            "original_problem": self.original_problem,
            "canonical_english": self.canonical_english,
            "normalized_intent": self.normalized_intent,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "best_candidate": (
                self.best_candidate.to_dict() if self.best_candidate is not None else None
            ),
            "lean_check_result": self.lean_check_result,
            "language_hint": self.language_hint,
            "domain_hint": self.domain_hint,
            "max_candidates": self.max_candidates,
            "llm_calls": self.llm_calls,
            "errors": self.errors,
        }


class InMemoryTaskStore:
    """Thread-safe process-local task storage for the Phase 3 prototype."""

    def __init__(self) -> None:
        self._tasks: dict[str, FormalizationTask] = {}
        self._lock = Lock()

    def create(self, request: FormalizationInput) -> FormalizationTask:
        task = FormalizationTask(
            task_id=str(uuid.uuid4()),
            status=TaskStatus.CREATED,
            original_problem=request.problem,
            language_hint=request.language_hint,
            domain_hint=request.domain_hint,
            max_candidates=request.max_candidates,
        )
        with self._lock:
            self._tasks[task.task_id] = task
        return task

    def get(self, task_id: str) -> FormalizationTask | None:
        with self._lock:
            return self._tasks.get(task_id)


class FormalizationPipeline:
    """Run canonicalize -> normalize -> formalize -> Lean check synchronously."""

    def __init__(
        self,
        *,
        store: InMemoryTaskStore | None = None,
        llm_client: LLMClient | None = None,
        lean_checker: LeanCheckerCallable = check_lean_candidate,
    ) -> None:
        self.store = store or InMemoryTaskStore()
        self.llm_client = llm_client or create_llm_client()
        self.lean_checker = lean_checker

    def run(self, request: FormalizationInput) -> FormalizationTask:
        task = self.store.create(request)

        try:
            canonicalized = self.llm_client.canonicalize(
                CanonicalizerRequest(
                    problem=request.problem,
                    language_hint=request.language_hint,
                )
            )
            task.canonical_english = canonicalized.data.canonical_english
            task.llm_calls.append(_record_to_dict(canonicalized.record))
            task.set_status(TaskStatus.CANONICALIZED)

            normalized = self.llm_client.normalize(
                NormalizerRequest(
                    canonical_english=task.canonical_english,
                    domain_hint=request.domain_hint,
                )
            )
            task.normalized_intent = normalized.data.to_dict()
            task.llm_calls.append(_record_to_dict(normalized.record))
            task.set_status(TaskStatus.NORMALIZED)

            formalized = self.llm_client.formalize(
                FormalizerRequest(
                    original_problem=request.problem,
                    canonical_english=task.canonical_english,
                    normalized_intent=normalized.data,
                    retrieved_candidates=[],
                )
            )
            task.llm_calls.append(_record_to_dict(formalized.record))
            task.candidates = [
                CandidateResult.from_draft(candidate)
                for candidate in formalized.data.candidates[: request.max_candidates]
            ]
            task.set_status(TaskStatus.GENERATED)
        except LLMProviderCallError as exc:
            task.add_error(
                stage="llm",
                message="LLM provider request failed",
                details={"error": str(exc)},
                retryable=True,
            )
            task.set_status(TaskStatus.REJECTED)
            return task
        except LLMResponseError as exc:
            task.add_error(
                stage="llm",
                message="LLM response could not be parsed",
                details={"error": str(exc)},
            )
            task.set_status(TaskStatus.REJECTED)
            return task

        self.check_lean_candidates(task)
        self.rank_candidates(task)
        return task

    def get_task(self, task_id: str) -> FormalizationTask | None:
        return self.store.get(task_id)

    def check_lean_candidates(self, task: FormalizationTask) -> None:
        for candidate in task.candidates:
            try:
                result = self.lean_checker(candidate.lean_code)
                candidate.lean_check_result = _lean_result_to_dict(result)
            except Exception as exc:
                candidate.lean_check_result = _exception_lean_result(exc)

        task.set_status(TaskStatus.LEAN_CHECKED)

    def rank_candidates(self, task: FormalizationTask) -> None:
        passed = [candidate for candidate in task.candidates if candidate.passed_lean]
        if passed:
            task.best_candidate = max(passed, key=lambda candidate: candidate.confidence)
            task.lean_check_result = task.best_candidate.lean_check_result
            task.set_status(TaskStatus.HUMAN_REVIEW)
            return

        task.best_candidate = None
        task.lean_check_result = (
            task.candidates[0].lean_check_result if task.candidates else None
        )
        task.add_error(
            stage="lean_check",
            message="No generated Lean candidate passed the checker",
            details={"candidate_count": len(task.candidates)},
        )
        task.set_status(TaskStatus.REJECTED)


def create_default_pipeline() -> FormalizationPipeline:
    return FormalizationPipeline()


def _record_to_dict(record: LLMCallRecord) -> JsonDict:
    return record.to_dict()


def _lean_result_to_dict(result: LeanCheckResult | Mapping[str, Any]) -> JsonDict:
    if isinstance(result, Mapping):
        return dict(result)
    if hasattr(result, "to_dict") and callable(result.to_dict):
        return result.to_dict()
    if is_dataclass(result):
        return asdict(result)
    raise TypeError(f"Unsupported Lean check result type: {type(result).__name__}")


def _exception_lean_result(exc: Exception) -> JsonDict:
    return {
        "status": LeanCheckStatus.OTHER_ERROR.value,
        "classification": LeanCheckStatus.OTHER_ERROR.value,
        "passed": False,
        "stdout": "",
        "stderr": str(exc),
        "command": [],
        "timeout_seconds": None,
        "returncode": None,
        "elapsed_seconds": 0.0,
        "project_dir": None,
        "candidate_path": None,
        "sanitized_code": None,
        "message": "Lean checker raised an exception",
        "rejected_by_sanitizer": False,
        "sanitizer_reason": None,
    }
