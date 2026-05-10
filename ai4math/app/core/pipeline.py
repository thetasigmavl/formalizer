"""Synchronous formalization pipeline with pluggable persistence."""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field, is_dataclass
from threading import Lock
from typing import Any, Callable, Mapping, Protocol

from app.core.llm_factory import create_llm_client
from app.core.status import TaskStatus
from app.db.repositories import (
    InMemoryFormalizationRepository,
    create_default_repository,
)
from app.lean.checker import LeanCheckResult, check_lean_candidate
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient, LLMProviderCallError, LLMResponseError
from app.llm.schemas import (
    CanonicalizerRequest,
    FormalizerRequest,
    LLMCallRecord,
    LeanCandidateDraft,
    NormalizerRequest,
)


JsonDict = dict[str, Any]
LeanCheckerCallable = Callable[[str], LeanCheckResult | Mapping[str, Any]]


class FormalizationRepository(Protocol):
    def create_task(self, task: Mapping[str, Any]) -> None: ...

    def update_task(self, task_id: str, updates: Mapping[str, Any]) -> None: ...

    def save_normalized_intent(self, task_id: str, intent: Mapping[str, Any]) -> None: ...

    def save_retrieved_candidate(
        self,
        task_id: str,
        candidate: Mapping[str, Any],
    ) -> str: ...

    def save_lean_candidate(
        self,
        task_id: str,
        candidate: Mapping[str, Any],
        provenance: Mapping[str, Any] | None = None,
    ) -> str: ...

    def save_validation_run(
        self,
        candidate_id: str,
        validation: Mapping[str, Any],
    ) -> str: ...

    def get_task(self, task_id: str) -> Mapping[str, Any] | None: ...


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
    validation_runs: list[JsonDict] = field(default_factory=list)
    generated_by: str | None = None
    generation_model: str | None = None
    generation_prompt_hash: str | None = None
    generation_prompt_version: str | None = None

    @classmethod
    def from_draft(
        cls,
        draft: LeanCandidateDraft,
        *,
        provenance: Mapping[str, Any] | None = None,
    ) -> "CandidateResult":
        resolved_provenance = dict(provenance or {})
        return cls(
            candidate_id=str(uuid.uuid4()),
            theorem_name=draft.theorem_name,
            lean_code=draft.lean_code,
            imports=list(draft.imports),
            formalization_notes=list(draft.formalization_notes),
            possible_issues=list(draft.possible_issues),
            confidence=draft.confidence,
            generated_by=resolved_provenance.get("generated_by"),
            generation_model=resolved_provenance.get("generation_model"),
            generation_prompt_hash=resolved_provenance.get("generation_prompt_hash"),
            generation_prompt_version=resolved_provenance.get("generation_prompt_version"),
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CandidateResult":
        return cls(
            candidate_id=str(data["candidate_id"]),
            theorem_name=str(data["theorem_name"]),
            lean_code=str(data["lean_code"]),
            imports=list(data.get("imports") or []),
            formalization_notes=list(data.get("formalization_notes") or []),
            possible_issues=list(data.get("possible_issues") or []),
            confidence=float(data.get("confidence") or 0.0),
            lean_check_result=(
                dict(data["lean_check_result"])
                if data.get("lean_check_result") is not None
                else None
            ),
            validation_runs=[dict(item) for item in data.get("validation_runs") or []],
            generated_by=data.get("generated_by"),
            generation_model=data.get("generation_model"),
            generation_prompt_hash=data.get("generation_prompt_hash"),
            generation_prompt_version=data.get("generation_prompt_version"),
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

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "FormalizationTask":
        candidates = [
            CandidateResult.from_dict(candidate)
            for candidate in data.get("candidates") or []
        ]
        best_candidate_id = data.get("best_candidate_id")
        best_candidate = next(
            (candidate for candidate in candidates if candidate.candidate_id == best_candidate_id),
            None,
        )
        if best_candidate is None and data.get("best_candidate") is not None:
            best_candidate = CandidateResult.from_dict(data["best_candidate"])
        return cls(
            task_id=str(data["task_id"]),
            status=TaskStatus(str(data["status"])),
            original_problem=str(data["original_problem"]),
            language_hint=data.get("language_hint"),
            domain_hint=data.get("domain_hint"),
            max_candidates=int(data.get("max_candidates", 5)),
            canonical_english=data.get("canonical_english"),
            normalized_intent=(
                dict(data["normalized_intent"])
                if data.get("normalized_intent") is not None
                else None
            ),
            candidates=candidates,
            best_candidate=best_candidate,
            lean_check_result=(
                dict(data["lean_check_result"])
                if data.get("lean_check_result") is not None
                else None
            ),
            llm_calls=[dict(item) for item in data.get("llm_calls") or []],
            errors=[dict(item) for item in data.get("errors") or []],
            created_at=float(data.get("created_at") or time.time()),
            updated_at=float(data.get("updated_at") or time.time()),
        )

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

    def to_repository_record(self) -> JsonDict:
        return {
            "task_id": self.task_id,
            "status": self.status.value,
            "original_problem": self.original_problem,
            "original_language": None,
            "language_hint": self.language_hint,
            "domain_hint": self.domain_hint,
            "max_candidates": self.max_candidates,
            "canonical_english": self.canonical_english,
            "domain": (
                self.normalized_intent.get("domain")
                if isinstance(self.normalized_intent, Mapping)
                else self.domain_hint
            ),
            "normalized_intent": self.normalized_intent,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "best_candidate_id": (
                self.best_candidate.candidate_id if self.best_candidate is not None else None
            ),
            "lean_check_result": self.lean_check_result,
            "errors": self.errors,
            "llm_calls": self.llm_calls,
        }


class InMemoryTaskStore:
    """Compatibility wrapper around the in-memory repository."""

    def __init__(self) -> None:
        self.repository = InMemoryFormalizationRepository()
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
        self.repository.create_task(task.to_repository_record())
        return task

    def get(self, task_id: str) -> FormalizationTask | None:
        record = self.repository.get_task(task_id)
        if record is not None:
            return FormalizationTask.from_dict(record)
        with self._lock:
            return self._tasks.get(task_id)

    def get_task(self, task_id: str) -> Mapping[str, Any] | None:
        return self.repository.get_task(task_id)

    def create_task(self, task: Mapping[str, Any]) -> None:
        self.repository.create_task(task)

    def update_task(self, task_id: str, updates: Mapping[str, Any]) -> None:
        self.repository.update_task(task_id, updates)

    def save_normalized_intent(self, task_id: str, intent: Mapping[str, Any]) -> None:
        self.repository.save_normalized_intent(task_id, intent)

    def save_retrieved_candidate(
        self,
        task_id: str,
        candidate: Mapping[str, Any],
    ) -> str:
        return self.repository.save_retrieved_candidate(task_id, candidate)

    def save_lean_candidate(
        self,
        task_id: str,
        candidate: Mapping[str, Any],
        provenance: Mapping[str, Any] | None = None,
    ) -> str:
        return self.repository.save_lean_candidate(task_id, candidate, provenance)

    def save_validation_run(
        self,
        candidate_id: str,
        validation: Mapping[str, Any],
    ) -> str:
        return self.repository.save_validation_run(candidate_id, validation)


class FormalizationPipeline:
    """Run canonicalize -> normalize -> formalize -> Lean check synchronously."""

    def __init__(
        self,
        *,
        store: FormalizationRepository | None = None,
        repository: FormalizationRepository | None = None,
        llm_client: LLMClient | None = None,
        lean_checker: LeanCheckerCallable = check_lean_candidate,
    ) -> None:
        self._store: FormalizationRepository | None = repository or store
        self.llm_client = llm_client or create_llm_client()
        self.lean_checker = lean_checker

    @property
    def store(self) -> FormalizationRepository:
        if self._store is None:
            self._store = create_default_repository()
        return self._store

    def run(self, request: FormalizationInput) -> FormalizationTask:
        task = FormalizationTask(
            task_id=str(uuid.uuid4()),
            status=TaskStatus.CREATED,
            original_problem=request.problem,
            language_hint=request.language_hint,
            domain_hint=request.domain_hint,
            max_candidates=request.max_candidates,
        )
        self.store.create_task(task.to_repository_record())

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
            self._persist_task(task)

            normalized = self.llm_client.normalize(
                NormalizerRequest(
                    canonical_english=task.canonical_english,
                    domain_hint=request.domain_hint,
                )
            )
            task.normalized_intent = normalized.data.to_dict()
            task.llm_calls.append(_record_to_dict(normalized.record))
            task.set_status(TaskStatus.NORMALIZED)
            self.store.save_normalized_intent(task.task_id, task.normalized_intent)
            self._persist_task(task)

            formalized = self.llm_client.formalize(
                FormalizerRequest(
                    original_problem=request.problem,
                    canonical_english=task.canonical_english,
                    normalized_intent=normalized.data,
                    retrieved_candidates=[],
                )
            )
            task.llm_calls.append(_record_to_dict(formalized.record))
            formalizer_provenance = _candidate_provenance(formalized.record)
            task.candidates = [
                CandidateResult.from_draft(
                    candidate,
                    provenance=formalizer_provenance,
                )
                for candidate in formalized.data.candidates[: request.max_candidates]
            ]
            for candidate in task.candidates:
                self.store.save_lean_candidate(
                    task.task_id,
                    candidate.to_dict(),
                    formalizer_provenance,
                )
            task.set_status(TaskStatus.GENERATED)
            self._persist_task(task)
        except LLMProviderCallError as exc:
            task.add_error(
                stage="llm",
                message="LLM provider request failed",
                details={"error": str(exc)},
                retryable=True,
            )
            task.set_status(TaskStatus.REJECTED)
            self._persist_task(task)
            return task
        except LLMResponseError as exc:
            task.add_error(
                stage="llm",
                message="LLM response could not be parsed",
                details={"error": str(exc)},
            )
            task.set_status(TaskStatus.REJECTED)
            self._persist_task(task)
            return task

        self.check_lean_candidates(task)
        self.rank_candidates(task)
        return task

    def get_task(self, task_id: str) -> FormalizationTask | None:
        record = self.store.get_task(task_id)
        return FormalizationTask.from_dict(record) if record is not None else None

    def check_lean_candidates(self, task: FormalizationTask) -> None:
        for candidate in task.candidates:
            try:
                result = self.lean_checker(candidate.lean_code)
                candidate.lean_check_result = _lean_result_to_dict(result)
            except Exception as exc:
                candidate.lean_check_result = _exception_lean_result(exc)
            validation_run = _lean_check_validation_run(candidate)
            validation_run["validation_run_id"] = self.store.save_validation_run(
                candidate.candidate_id,
                validation_run,
            )
            candidate.validation_runs.append(validation_run)

        task.set_status(TaskStatus.LEAN_CHECKED)
        self._persist_task(task)

    def rank_candidates(self, task: FormalizationTask) -> None:
        passed = [candidate for candidate in task.candidates if candidate.passed_lean]
        if passed:
            task.best_candidate = max(passed, key=lambda candidate: candidate.confidence)
            task.lean_check_result = task.best_candidate.lean_check_result
            task.set_status(TaskStatus.HUMAN_REVIEW)
            self._persist_task(task)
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
        self._persist_task(task)

    def _persist_task(self, task: FormalizationTask) -> None:
        self.store.update_task(
            task.task_id,
            {
                "status": task.status.value,
                "canonical_english": task.canonical_english,
                "domain": (
                    task.normalized_intent.get("domain")
                    if isinstance(task.normalized_intent, Mapping)
                    else task.domain_hint
                ),
                "best_candidate_id": (
                    task.best_candidate.candidate_id
                    if task.best_candidate is not None
                    else None
                ),
                "errors": task.errors,
                "llm_calls": task.llm_calls,
            },
        )


def create_default_pipeline() -> FormalizationPipeline:
    return FormalizationPipeline()


def _record_to_dict(record: LLMCallRecord) -> JsonDict:
    return record.to_dict()


def _candidate_provenance(record: LLMCallRecord) -> JsonDict:
    return {
        "generated_by": record.provider,
        "generation_model": record.model,
        "generation_prompt_hash": record.prompt_hash,
        "generation_prompt_version": record.prompt_version,
    }


def _lean_check_validation_run(candidate: CandidateResult) -> JsonDict:
    result = dict(candidate.lean_check_result or {})
    return {
        "lean_typecheck_passed": bool(result.get("passed")),
        "hidden_assumption_passed": None,
        "roundtrip_passed": None,
        "critic_passed": None,
        "small_test_passed": None,
        "retrieval_consistency_passed": None,
        "score": 1.0 if result.get("passed") else 0.0,
        "verdict": "LEAN_CHECK_PASSED" if result.get("passed") else "LEAN_CHECK_FAILED",
        "report": {
            "phase": "lean_check",
            "lean_check_result": result,
        },
    }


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
