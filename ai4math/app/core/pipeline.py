"""Synchronous formalization pipeline with pluggable persistence."""

from __future__ import annotations

import time
import uuid
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime
from threading import Lock
from typing import Any, Callable, Mapping, Protocol

from app.core.config import AppSettings, load_settings
from app.core.llm_factory import create_llm_client
from app.core.observability import log_event
from app.core.status import TaskStatus
from app.db.repositories import (
    InMemoryFormalizationRepository,
    create_default_repository,
)
from app.lean.checker import LeanCheckResult, LeanChecker, check_lean_candidate
from app.lean.imports import apply_suggested_imports
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient, LLMProviderCallError, LLMResponseError
from app.llm.errors import ProviderErrorInfo
from app.llm.schemas import (
    CanonicalizerRequest,
    FormalizerRequest,
    LLMCallRecord,
    LeanCandidateDraft,
    NormalizerRequest,
)
from app.retrieval import RetrievalRequest, RetrievalService, RetrievalServiceSettings
from app.validation import SemanticValidationInput, SemanticValidator


JsonDict = dict[str, Any]
LeanCheckerCallable = Callable[[str], LeanCheckResult | Mapping[str, Any]]
TIMING_STAGE_NAMES = (
    "canonicalize",
    "normalize",
    "retrieval",
    "formalize",
    "lean_check",
    "validation",
    "persistence",
)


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

    def list_accepted_formalizations(self) -> list[Mapping[str, Any]]: ...

    def get_candidate(self, candidate_id: str) -> Mapping[str, Any] | None: ...

    def get_accepted_formalization_by_candidate_id(
        self,
        candidate_id: str,
    ) -> Mapping[str, Any] | None: ...

    def accept_candidate(
        self,
        *,
        task_id: str,
        candidate_id: str,
        accepted_by: str,
        notes: str | None = None,
        task_status: str | None = None,
    ) -> Mapping[str, Any]: ...

    def reject_candidate(
        self,
        *,
        task_id: str,
        candidate_id: str,
        rejected_by: str,
        reason: str,
        task_status: str | None = None,
    ) -> Mapping[str, Any]: ...

    def get_task(self, task_id: str) -> Mapping[str, Any] | None: ...

    def enqueue_formalize_task(self, task_id: str) -> Mapping[str, Any]: ...

    def count_open_formalize_queue_jobs(self) -> int: ...

    def claim_next_formalize_queue_job(
        self,
        worker_id: str,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> Mapping[str, Any] | None: ...

    def complete_formalize_queue_job(
        self,
        task_id: str,
    ) -> Mapping[str, Any] | None: ...

    def refresh_formalize_queue_job_lease(
        self,
        task_id: str,
        worker_id: str,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> Mapping[str, Any] | None: ...

    def complete_formalize_queue_job_if_locked(
        self,
        task_id: str,
        worker_id: str,
    ) -> Mapping[str, Any] | None: ...

    def fail_formalize_queue_job(
        self,
        task_id: str,
        error: Mapping[str, Any],
    ) -> Mapping[str, Any] | None: ...

    def fail_formalize_queue_job_if_locked(
        self,
        task_id: str,
        worker_id: str,
        error: Mapping[str, Any],
    ) -> Mapping[str, Any] | None: ...

    def summarize_formalize_queue_jobs(
        self,
        now: datetime | None = None,
    ) -> Mapping[str, Any]: ...

    def requeue_stale_formalize_queue_jobs(
        self,
        *,
        now: datetime | None = None,
        apply: bool = False,
    ) -> Mapping[str, Any]: ...

    def requeue_formalize_queue_job(
        self,
        task_id: str,
        *,
        now: datetime | None = None,
        apply: bool = False,
    ) -> Mapping[str, Any]: ...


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
    validation_report: JsonDict | None = None
    validation_score: float | None = None
    validation_verdict: str | None = None

    @classmethod
    def from_draft(
        cls,
        draft: LeanCandidateDraft,
        *,
        provenance: Mapping[str, Any] | None = None,
    ) -> "CandidateResult":
        resolved_provenance = dict(provenance or {})
        imports = list(draft.imports)
        return cls(
            candidate_id=str(uuid.uuid4()),
            theorem_name=draft.theorem_name,
            lean_code=apply_suggested_imports(draft.lean_code, imports),
            imports=imports,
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
            validation_report=(
                dict(data["validation_report"])
                if data.get("validation_report") is not None
                else _latest_validation_report(data.get("validation_runs") or [])
            ),
            validation_score=_optional_float(
                data.get("validation_score")
                if data.get("validation_score") is not None
                else _latest_validation_value(data.get("validation_runs") or [], "normalized_score")
            ),
            validation_verdict=(
                data.get("validation_verdict")
                or _latest_validation_value(data.get("validation_runs") or [], "verdict")
            ),
        )

    @property
    def passed_lean(self) -> bool:
        return bool(self.lean_check_result and self.lean_check_result.get("passed"))

    @property
    def passed_validation(self) -> bool:
        return self.validation_verdict in {"NEEDS_REPAIR", "HUMAN_REVIEW", "HIGH_CONFIDENCE"}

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
    retrieved_candidates: list[JsonDict] = field(default_factory=list)
    best_candidate: CandidateResult | None = None
    lean_check_result: JsonDict | None = None
    validation_report: JsonDict | None = None
    validation_score: float | None = None
    validation_verdict: str | None = None
    llm_calls: list[JsonDict] = field(default_factory=list)
    errors: list[JsonDict] = field(default_factory=list)
    timings: JsonDict = field(default_factory=lambda: _empty_timings())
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
        diagnostic_candidate = best_candidate or (candidates[0] if candidates else None)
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
            retrieved_candidates=[
                dict(item) for item in data.get("retrieved_candidates") or []
            ],
            candidates=candidates,
            best_candidate=best_candidate,
            lean_check_result=(
                dict(data["lean_check_result"])
                if data.get("lean_check_result") is not None
                else (
                    dict(diagnostic_candidate.lean_check_result)
                    if diagnostic_candidate is not None
                    and diagnostic_candidate.lean_check_result is not None
                    else None
                )
            ),
            validation_report=(
                dict(data["validation_report"])
                if data.get("validation_report") is not None
                else (
                    best_candidate.validation_report
                    if best_candidate is not None
                    else (
                        diagnostic_candidate.validation_report
                        if diagnostic_candidate is not None
                        else None
                    )
                )
            ),
            validation_score=_optional_float(
                data.get("validation_score")
                if data.get("validation_score") is not None
                else (
                    best_candidate.validation_score
                    if best_candidate is not None
                    else (
                        diagnostic_candidate.validation_score
                        if diagnostic_candidate is not None
                        else None
                    )
                )
            ),
            validation_verdict=(
                data.get("validation_verdict")
                or (
                    best_candidate.validation_verdict
                    if best_candidate is not None
                    else (
                        diagnostic_candidate.validation_verdict
                        if diagnostic_candidate is not None
                        else None
                    )
                )
            ),
            llm_calls=[dict(item) for item in data.get("llm_calls") or []],
            errors=[dict(item) for item in data.get("errors") or []],
            timings=_coerce_timings(data.get("timings")),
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
        error_type: str | None = None,
    ) -> None:
        error_record = {
            "stage": stage,
            "message": message,
            "details": dict(details or {}),
            "retryable": retryable,
            "task_id": self.task_id,
        }
        if error_type:
            error_record["error_type"] = error_type
        self.errors.append(error_record)
        self.updated_at = time.time()

    def add_missing_timing_stages(self) -> None:
        completed_stage_names = {
            stage.get("name")
            for stage in self.timings.get("stages", [])
            if isinstance(stage, Mapping)
        }
        for name in _skipped_timing_stage_names(completed_stage_names):
            self.timings.setdefault("stages", []).append(
                {
                    "name": name,
                    "duration_ms": 0.0,
                    "skipped": True,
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
            "retrieved_candidates": self.retrieved_candidates,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "best_candidate": (
                self.best_candidate.to_dict() if self.best_candidate is not None else None
            ),
            "lean_check_result": self.lean_check_result,
            "validation_report": self.validation_report,
            "validation_score": self.validation_score,
            "validation_verdict": self.validation_verdict,
            "language_hint": self.language_hint,
            "domain_hint": self.domain_hint,
            "max_candidates": self.max_candidates,
            "llm_calls": self.llm_calls,
            "errors": self.errors,
            "timings": self.timings,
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
            "retrieved_candidates": self.retrieved_candidates,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "best_candidate_id": (
                self.best_candidate.candidate_id if self.best_candidate is not None else None
            ),
            "lean_check_result": self.lean_check_result,
            "validation_report": self.validation_report,
            "validation_score": self.validation_score,
            "validation_verdict": self.validation_verdict,
            "errors": self.errors,
            "llm_calls": self.llm_calls,
            "timings": self.timings,
        }


class TimingTrace:
    """Record pipeline stage durations using a monotonic clock."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._started_at = self._clock()
        self._finished_at: float | None = None
        self._open_stage: TimingStage | None = None
        self._stages: list[JsonDict] = []

    def stage(self, name: str) -> "TimingStage":
        return TimingStage(self, name)

    def finish(self) -> None:
        if self._open_stage is not None:
            self._open_stage.stop()
        if self._finished_at is None:
            self._finished_at = self._clock()

    def snapshot(self) -> JsonDict:
        if self._open_stage is not None:
            self._open_stage.stop()
        end = self._finished_at if self._finished_at is not None else self._clock()
        return {
            "total_ms": _duration_ms(self._started_at, end),
            "stages": [dict(stage) for stage in self._stages],
        }

    def _append_stage(self, name: str, started_at: float, ended_at: float) -> None:
        self._stages.append(
            {
                "name": name,
                "duration_ms": _duration_ms(started_at, ended_at),
            }
        )


class TimingStage(AbstractContextManager["TimingStage"]):
    def __init__(self, trace: TimingTrace, name: str) -> None:
        self._trace = trace
        self._name = name
        self._started_at: float | None = None
        self._stopped = False

    def __enter__(self) -> "TimingStage":
        if self._trace._open_stage is not None:
            raise RuntimeError("A timing stage is already active")
        self._started_at = self._trace._clock()
        self._trace._open_stage = self
        return self

    def stop(self) -> None:
        if self._stopped:
            return
        if self._started_at is None:
            raise RuntimeError("Timing stage was stopped before it started")
        ended_at = self._trace._clock()
        self._trace._append_stage(self._name, self._started_at, ended_at)
        self._stopped = True
        if self._trace._open_stage is self:
            self._trace._open_stage = None

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.stop()
        return None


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

    def list_accepted_formalizations(self) -> list[Mapping[str, Any]]:
        return self.repository.list_accepted_formalizations()

    def get_candidate(self, candidate_id: str) -> Mapping[str, Any] | None:
        return self.repository.get_candidate(candidate_id)

    def get_accepted_formalization_by_candidate_id(
        self,
        candidate_id: str,
    ) -> Mapping[str, Any] | None:
        return self.repository.get_accepted_formalization_by_candidate_id(candidate_id)

    def accept_candidate(
        self,
        *,
        task_id: str,
        candidate_id: str,
        accepted_by: str,
        notes: str | None = None,
        task_status: str | None = None,
    ) -> Mapping[str, Any]:
        return self.repository.accept_candidate(
            task_id=task_id,
            candidate_id=candidate_id,
            accepted_by=accepted_by,
            notes=notes,
            task_status=task_status,
        )

    def reject_candidate(
        self,
        *,
        task_id: str,
        candidate_id: str,
        rejected_by: str,
        reason: str,
        task_status: str | None = None,
    ) -> Mapping[str, Any]:
        return self.repository.reject_candidate(
            task_id=task_id,
            candidate_id=candidate_id,
            rejected_by=rejected_by,
            reason=reason,
            task_status=task_status,
        )

    def enqueue_formalize_task(self, task_id: str) -> Mapping[str, Any]:
        return self.repository.enqueue_formalize_task(task_id)

    def count_open_formalize_queue_jobs(self) -> int:
        return self.repository.count_open_formalize_queue_jobs()

    def claim_next_formalize_queue_job(
        self,
        worker_id: str,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> Mapping[str, Any] | None:
        return self.repository.claim_next_formalize_queue_job(
            worker_id,
            lease_seconds,
            now,
        )

    def complete_formalize_queue_job(
        self,
        task_id: str,
    ) -> Mapping[str, Any] | None:
        return self.repository.complete_formalize_queue_job(task_id)

    def refresh_formalize_queue_job_lease(
        self,
        task_id: str,
        worker_id: str,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> Mapping[str, Any] | None:
        return self.repository.refresh_formalize_queue_job_lease(
            task_id,
            worker_id,
            lease_seconds,
            now,
        )

    def complete_formalize_queue_job_if_locked(
        self,
        task_id: str,
        worker_id: str,
    ) -> Mapping[str, Any] | None:
        return self.repository.complete_formalize_queue_job_if_locked(
            task_id,
            worker_id,
        )

    def fail_formalize_queue_job(
        self,
        task_id: str,
        error: Mapping[str, Any],
    ) -> Mapping[str, Any] | None:
        return self.repository.fail_formalize_queue_job(task_id, error)

    def fail_formalize_queue_job_if_locked(
        self,
        task_id: str,
        worker_id: str,
        error: Mapping[str, Any],
    ) -> Mapping[str, Any] | None:
        return self.repository.fail_formalize_queue_job_if_locked(
            task_id,
            worker_id,
            error,
        )

    def summarize_formalize_queue_jobs(
        self,
        now: datetime | None = None,
    ) -> Mapping[str, Any]:
        return self.repository.summarize_formalize_queue_jobs(now)

    def requeue_stale_formalize_queue_jobs(
        self,
        *,
        now: datetime | None = None,
        apply: bool = False,
    ) -> Mapping[str, Any]:
        return self.repository.requeue_stale_formalize_queue_jobs(
            now=now,
            apply=apply,
        )

    def requeue_formalize_queue_job(
        self,
        task_id: str,
        *,
        now: datetime | None = None,
        apply: bool = False,
    ) -> Mapping[str, Any]:
        return self.repository.requeue_formalize_queue_job(
            task_id,
            now=now,
            apply=apply,
        )


class FormalizationPipeline:
    """Run canonicalize -> normalize -> formalize -> Lean check synchronously."""

    def __init__(
        self,
        *,
        store: FormalizationRepository | None = None,
        repository: FormalizationRepository | None = None,
        llm_client: LLMClient | None = None,
        lean_checker: LeanCheckerCallable | None = None,
        validator: SemanticValidator | None = None,
        retrieval_service: RetrievalService | None = None,
        settings: AppSettings | None = None,
    ) -> None:
        resolved_settings: AppSettings | None = settings
        self._close_callbacks: list[Callable[[], None]] = []
        self._store: FormalizationRepository | None = repository or store
        if llm_client is None:
            if resolved_settings is None:
                resolved_settings = load_settings()
            self.llm_client = create_llm_client(resolved_settings)
        else:
            self.llm_client = llm_client
        if lean_checker is None:
            if resolved_settings is None:
                resolved_settings = load_settings()
            lean_timeout_seconds = resolved_settings.lean_timeout_seconds
            lean_project_dir = resolved_settings.lean_project_dir
            lean_checker_backend = resolved_settings.lean_checker_backend
            if lean_checker_backend == "worker":
                checker = LeanChecker(
                    project_dir=lean_project_dir,
                    timeout_seconds=lean_timeout_seconds,
                    backend_name=lean_checker_backend,
                    worker_command=resolved_settings.lean_worker_command,
                    worker_startup_timeout_seconds=(
                        resolved_settings.lean_worker_startup_timeout_seconds
                    ),
                    worker_max_checks=resolved_settings.lean_worker_max_checks,
                    import_strategy=resolved_settings.lean_import_strategy,
                    fast_path_enabled=(
                        resolved_settings.lean_checker_fast_path_enabled
                    ),
                    fast_path_fallback_enabled=(
                        resolved_settings.lean_checker_fast_path_fallback_enabled
                    ),
                )
                self.lean_checker = checker.check
                self._close_callbacks.append(checker.close)
            else:
                self.lean_checker = lambda lean_code: check_lean_candidate(
                    lean_code,
                    project_dir=lean_project_dir,
                    timeout_seconds=lean_timeout_seconds,
                    backend_name=lean_checker_backend,
                    worker_command=resolved_settings.lean_worker_command,
                    worker_startup_timeout_seconds=(
                        resolved_settings.lean_worker_startup_timeout_seconds
                    ),
                    worker_max_checks=resolved_settings.lean_worker_max_checks,
                    import_strategy=resolved_settings.lean_import_strategy,
                    fast_path_enabled=(
                        resolved_settings.lean_checker_fast_path_enabled
                    ),
                    fast_path_fallback_enabled=(
                        resolved_settings.lean_checker_fast_path_fallback_enabled
                    ),
                )
        else:
            self.lean_checker = lean_checker
        self.settings = resolved_settings or AppSettings()
        self.validator = validator or SemanticValidator(self.llm_client)
        self._retrieval_service = retrieval_service

    @property
    def store(self) -> FormalizationRepository:
        if self._store is None:
            self._store = create_default_repository()
        return self._store

    @property
    def retrieval_service(self) -> RetrievalService:
        if self._retrieval_service is None:
            self._retrieval_service = RetrievalService(
                self.store,
                settings=_retrieval_service_settings(self.settings),
            )
        return self._retrieval_service

    def create_task(
        self,
        request: FormalizationInput,
        *,
        status: TaskStatus = TaskStatus.CREATED,
    ) -> FormalizationTask:
        task = FormalizationTask(
            task_id=str(uuid.uuid4()),
            status=status,
            original_problem=request.problem,
            language_hint=request.language_hint,
            domain_hint=request.domain_hint,
            max_candidates=request.max_candidates,
        )
        self.store.create_task(task.to_repository_record())
        return task

    def run(self, request: FormalizationInput) -> FormalizationTask:
        task = self.create_task(request, status=TaskStatus.CREATED)
        return self.run_existing_task(task)

    def run_existing_task(self, task: FormalizationTask) -> FormalizationTask:
        request = FormalizationInput(
            problem=task.original_problem,
            language_hint=task.language_hint,
            domain_hint=task.domain_hint,
            max_candidates=task.max_candidates,
        )
        timing = TimingTrace()
        task.timings = timing.snapshot()

        try:
            with timing.stage("canonicalize"):
                canonicalized = self.llm_client.canonicalize(
                    CanonicalizerRequest(
                        problem=request.problem,
                        language_hint=request.language_hint,
                    )
                )
            task.canonical_english = canonicalized.data.canonical_english
            task.llm_calls.append(_record_to_dict(canonicalized.record))
            task.set_status(TaskStatus.CANONICALIZED)
            task.timings = timing.snapshot()
            self._persist_task(task)
            _log_pipeline_stage(task, "canonicalize", task.timings)

            with timing.stage("normalize"):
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
            task.timings = timing.snapshot()
            self._persist_task(task)
            _log_pipeline_stage(task, "normalize", task.timings)

            with timing.stage("retrieval"):
                self.retrieve_context(task, persist=False)
            task.timings = timing.snapshot()
            self._persist_task(task)
            _log_pipeline_stage(task, "retrieval", task.timings)

            with timing.stage("formalize"):
                formalized = self.llm_client.formalize(
                    FormalizerRequest(
                        original_problem=request.problem,
                        canonical_english=task.canonical_english,
                        normalized_intent=normalized.data,
                        retrieved_candidates=_compress_retrieved_candidates(
                            task.retrieved_candidates
                        ),
                    ),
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
            task.timings = timing.snapshot()
            self._persist_task(task)
            _log_pipeline_stage(task, "formalize", task.timings)
        except LLMProviderCallError as exc:
            error_info = getattr(exc, "error_info", None)
            provider_error_info = (
                error_info if isinstance(error_info, ProviderErrorInfo) else None
            )
            task.add_error(
                stage="llm",
                message=_provider_failure_message(provider_error_info),
                details=_provider_error_details(exc, provider_error_info),
                retryable=(
                    provider_error_info.retryable
                    if provider_error_info is not None
                    else True
                ),
                error_type=(
                    provider_error_info.error_type
                    if provider_error_info is not None
                    else None
                ),
            )
            task.set_status(TaskStatus.REJECTED)
            timing.finish()
            task.timings = timing.snapshot()
            task.add_missing_timing_stages()
            self._persist_task(task)
            _log_pipeline_error(
                task,
                stage="llm",
                error_type=(
                    provider_error_info.error_type
                    if provider_error_info is not None
                    else "provider_unknown_error"
                ),
                retryable=(
                    provider_error_info.retryable
                    if provider_error_info is not None
                    else True
                ),
                details=_provider_error_details(exc, provider_error_info),
            )
            return task
        except LLMResponseError as exc:
            error_info = getattr(exc, "error_info", None)
            provider_error_info = (
                error_info if isinstance(error_info, ProviderErrorInfo) else None
            )
            task.add_error(
                stage="llm",
                message="LLM response could not be parsed",
                details=_provider_error_details(exc, provider_error_info),
                retryable=(
                    provider_error_info.retryable
                    if provider_error_info is not None
                    else False
                ),
                error_type=(
                    provider_error_info.error_type
                    if provider_error_info is not None
                    else None
                ),
            )
            task.set_status(TaskStatus.REJECTED)
            timing.finish()
            task.timings = timing.snapshot()
            task.add_missing_timing_stages()
            self._persist_task(task)
            _log_pipeline_error(
                task,
                stage="llm",
                error_type=(
                    provider_error_info.error_type
                    if provider_error_info is not None
                    else "provider_bad_response"
                ),
                retryable=(
                    provider_error_info.retryable
                    if provider_error_info is not None
                    else False
                ),
                details=_provider_error_details(exc, provider_error_info),
            )
            return task

        with timing.stage("lean_check"):
            self.check_lean_candidates(task, persist=False)
        task.timings = timing.snapshot()
        self._persist_task(task)
        _log_pipeline_stage(
            task,
            "lean_check",
            task.timings,
            status="failed" if _any_lean_failed(task.candidates) else task.status.value,
        )

        with timing.stage("validation"):
            self.validate_candidates(task, persist=False)
        task.timings = timing.snapshot()
        self._persist_task(task)
        _log_pipeline_stage(task, "validation", task.timings)

        with timing.stage("persistence") as final_stage:
            self.rank_candidates(task, persist=False)
            final_stage.stop()
            timing.finish()
            task.timings = timing.snapshot()
            self._persist_task(task)
        _log_pipeline_stage(task, "persistence", task.timings)
        return task

    def get_task(self, task_id: str) -> FormalizationTask | None:
        record = self.store.get_task(task_id)
        return FormalizationTask.from_dict(record) if record is not None else None

    def persist_task(self, task: FormalizationTask) -> None:
        self._persist_task(task)

    def close(self) -> None:
        callbacks = list(self._close_callbacks)
        self._close_callbacks.clear()
        for callback in callbacks:
            callback()

    def mark_task_failed(
        self,
        task_id: str,
        *,
        stage: str,
        message: str,
        details: Mapping[str, Any] | None = None,
        retryable: bool = False,
        error_type: str | None = None,
    ) -> FormalizationTask | None:
        task = self.get_task(task_id)
        if task is None:
            return None
        task.add_error(
            stage=stage,
            message=message,
            details=details,
            retryable=retryable,
            error_type=error_type,
        )
        task.set_status(TaskStatus.REJECTED)
        task.add_missing_timing_stages()
        self._persist_task(task)
        return task

    def retrieve_context(self, task: FormalizationTask, *, persist: bool = True) -> None:
        try:
            result = self.retrieval_service.retrieve(
                RetrievalRequest(
                    canonical_english=task.canonical_english or "",
                    domain=(
                        str(task.normalized_intent.get("domain"))
                        if isinstance(task.normalized_intent, Mapping)
                        and task.normalized_intent.get("domain") is not None
                        else task.domain_hint
                    ),
                    normalized_intent=task.normalized_intent or {},
                    top_k=5,
                )
            )
            task.retrieved_candidates = [
                candidate.to_dict() for candidate in result.candidates
            ]
            for candidate in task.retrieved_candidates:
                candidate["retrieved_candidate_id"] = self.store.save_retrieved_candidate(
                    task.task_id,
                    candidate,
                )
            for warning in result.warnings:
                task.add_error(
                    stage="retrieval",
                    message=warning.message,
                    details={
                        "source": warning.source,
                        "category": warning.category,
                        **dict(warning.details),
                    },
                    retryable=warning.retryable,
                )
        except Exception as exc:
            task.retrieved_candidates = []
            task.add_error(
                stage="retrieval",
                message="Retrieval failed; continuing without retrieved context",
                details={"error": str(exc)},
                retryable=True,
            )

        task.set_status(TaskStatus.RETRIEVED)
        if persist:
            self._persist_task(task)

    def check_lean_candidates(self, task: FormalizationTask, *, persist: bool = True) -> None:
        for candidate in task.candidates:
            try:
                result = self.lean_checker(candidate.lean_code)
                candidate.lean_check_result = _lean_result_to_dict(result)
            except Exception as exc:
                candidate.lean_check_result = _exception_lean_result(exc)
                _log_pipeline_error(
                    task,
                    stage="lean_check",
                    error_type="lean_checker_exception",
                    retryable=False,
                    details={
                        "candidate_id": candidate.candidate_id,
                        "error_class": type(exc).__name__,
                    },
                )
            if candidate.lean_check_result and not candidate.lean_check_result.get("passed"):
                _log_pipeline_error(
                    task,
                    stage="lean_check",
                    error_type=str(candidate.lean_check_result.get("status") or "lean_failed"),
                    retryable=(
                        candidate.lean_check_result.get("status")
                        == LeanCheckStatus.TIMEOUT.value
                    ),
                    details={
                        "candidate_id": candidate.candidate_id,
                        "passed": candidate.lean_check_result.get("passed"),
                        "returncode": candidate.lean_check_result.get("returncode"),
                    },
                )

        task.set_status(TaskStatus.LEAN_CHECKED)
        if persist:
            self._persist_task(task)

    def validate_candidates(self, task: FormalizationTask, *, persist: bool = True) -> None:
        for candidate in task.candidates:
            try:
                validation = self.validator.validate(
                    SemanticValidationInput(
                        candidate_id=candidate.candidate_id,
                        original_problem=task.original_problem,
                        canonical_english=task.canonical_english or "",
                        normalized_intent=task.normalized_intent or {},
                        lean_code=candidate.lean_code,
                        lean_check_result=candidate.lean_check_result,
                        candidate_possible_issues=candidate.possible_issues,
                    )
                )
                validation_run = validation.to_validation_run()
            except Exception as exc:
                validation_run = _exception_validation_run(candidate, exc)
                validation_error_info = _validation_provider_error_info(exc)
                validation_error_type = (
                    "provider_validation_error"
                    if validation_error_info is not None
                    else "validation_exception"
                )
                task.add_error(
                    stage="validation",
                    message=(
                        "Semantic validation provider failed"
                        if validation_error_info is not None
                        else "Semantic validation failed unexpectedly"
                    ),
                    details={
                        "candidate_id": candidate.candidate_id,
                        "error": str(exc),
                        **(
                            {"provider_error": validation_error_info.to_dict()}
                            if validation_error_info is not None
                            else {}
                        ),
                    },
                    retryable=(
                        validation_error_info.retryable
                        if validation_error_info is not None
                        else False
                    ),
                    error_type=validation_error_type,
                )
                _log_pipeline_error(
                    task,
                    stage="validation",
                    error_type=validation_error_type,
                    retryable=(
                        validation_error_info.retryable
                        if validation_error_info is not None
                        else False
                    ),
                    details={
                        "candidate_id": candidate.candidate_id,
                        "error_class": type(exc).__name__,
                    },
                )

            validation_run["validation_run_id"] = self.store.save_validation_run(
                candidate.candidate_id,
                validation_run,
            )
            candidate.validation_runs.append(validation_run)
            candidate.validation_report = dict(validation_run.get("report") or {})
            candidate.validation_score = _optional_float(validation_run.get("normalized_score"))
            candidate.validation_verdict = validation_run.get("verdict")

        task.set_status(TaskStatus.VALIDATED)
        if persist:
            self._persist_task(task)

    def rank_candidates(self, task: FormalizationTask, *, persist: bool = True) -> None:
        reviewable = [
            candidate for candidate in task.candidates if candidate.passed_validation
        ]
        if reviewable:
            task.best_candidate = max(
                reviewable,
                key=lambda candidate: (
                    candidate.validation_score if candidate.validation_score is not None else 0.0,
                    candidate.confidence,
                ),
            )
            task.lean_check_result = task.best_candidate.lean_check_result
            task.validation_report = task.best_candidate.validation_report
            task.validation_score = task.best_candidate.validation_score
            task.validation_verdict = task.best_candidate.validation_verdict
            task.set_status(TaskStatus.HUMAN_REVIEW)
            if persist:
                self._persist_task(task)
            return

        task.best_candidate = None
        task.lean_check_result = (
            task.candidates[0].lean_check_result if task.candidates else None
        )
        task.validation_report = (
            task.candidates[0].validation_report if task.candidates else None
        )
        task.validation_score = (
            task.candidates[0].validation_score if task.candidates else None
        )
        task.validation_verdict = (
            task.candidates[0].validation_verdict if task.candidates else None
        )
        error_stage = "lean_check" if _any_lean_failed(task.candidates) else "validation"
        error_message = (
            "No generated Lean candidate passed the checker"
            if error_stage == "lean_check"
            else "No generated Lean candidate passed semantic validation"
        )
        task.add_error(
            stage=error_stage,
            message=error_message,
            details={"candidate_count": len(task.candidates)},
        )
        task.set_status(TaskStatus.REJECTED)
        if persist:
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
                "timings": task.timings,
            },
        )


def _log_pipeline_stage(
    task: FormalizationTask,
    stage: str,
    timings: Mapping[str, Any] | None,
    *,
    status: str | None = None,
) -> None:
    log_event(
        "pipeline_stage_completed",
        component="core.pipeline",
        task_id=task.task_id,
        stage=stage,
        status=status or task.status.value,
        duration_ms=_stage_duration_ms(timings, stage),
    )


def _log_pipeline_error(
    task: FormalizationTask,
    *,
    stage: str,
    error_type: str,
    retryable: bool,
    details: Mapping[str, Any] | None = None,
) -> None:
    log_event(
        "pipeline_stage_failed",
        component="core.pipeline",
        level="ERROR",
        task_id=task.task_id,
        stage=stage,
        status=task.status.value,
        error_type=error_type,
        retryable=retryable,
        duration_ms=_stage_duration_ms(task.timings, stage),
        details=details,
    )


def _stage_duration_ms(
    timings: Mapping[str, Any] | None,
    stage: str,
) -> float | int | None:
    if not isinstance(timings, Mapping):
        return None
    stages = timings.get("stages")
    if not isinstance(stages, list):
        return None
    for item in reversed(stages):
        if isinstance(item, Mapping) and item.get("name") == stage:
            duration_ms = item.get("duration_ms")
            if isinstance(duration_ms, (int, float)):
                return duration_ms
    return None


def create_default_pipeline(settings: AppSettings | None = None) -> FormalizationPipeline:
    settings = settings or load_settings()
    return FormalizationPipeline(settings=settings)


def _retrieval_service_settings(settings: AppSettings | None = None) -> RetrievalServiceSettings:
    settings = settings or load_settings()
    return RetrievalServiceSettings(
        enable_external_retrieval=settings.enable_external_retrieval,
        retrieval_timeout_seconds=settings.retrieval_timeout_seconds,
        external_retrieval_top_k=settings.external_retrieval_top_k,
        external_retrieval_max_top_k=settings.external_retrieval_max_top_k,
        loogle_base_url=settings.loogle_base_url,
    )


def _record_to_dict(record: LLMCallRecord) -> JsonDict:
    return record.to_dict()


def _duration_ms(started_at: float, ended_at: float) -> float:
    return round(max(0.0, ended_at - started_at) * 1000, 3)


def _empty_timings() -> JsonDict:
    return {
        "total_ms": 0.0,
        "stages": [],
    }


def _coerce_timings(value: Any) -> JsonDict:
    if not isinstance(value, Mapping):
        return _empty_timings()
    stages: list[JsonDict] = []
    for stage in value.get("stages") or []:
        if not isinstance(stage, Mapping):
            continue
        name = stage.get("name")
        if not isinstance(name, str) or not name:
            continue
        duration = _optional_float(stage.get("duration_ms"))
        stage_record = {
            "name": name,
            "duration_ms": round(max(0.0, duration or 0.0), 3),
        }
        if stage.get("skipped") is True:
            stage_record["skipped"] = True
        stages.append(stage_record)
    total = _optional_float(value.get("total_ms"))
    if total is None:
        total = sum(stage["duration_ms"] for stage in stages)
    return {
        "total_ms": round(max(0.0, total), 3),
        "stages": stages,
    }


def _skipped_timing_stage_names(completed_stage_names: set[Any]) -> list[str]:
    for index, stage_name in enumerate(TIMING_STAGE_NAMES):
        if stage_name not in completed_stage_names:
            return list(TIMING_STAGE_NAMES[index:])
    return []


def _compress_retrieved_candidates(candidates: list[Mapping[str, Any]]) -> list[JsonDict]:
    compressed: list[JsonDict] = []
    for candidate in candidates:
        compressed.append(
            {
                "source": candidate.get("source"),
                "name": candidate.get("name"),
                "lean_type": candidate.get("lean_type"),
                "import_module": candidate.get("import_module"),
                "score": candidate.get("score"),
                "why_relevant": candidate.get("why_relevant"),
            }
        )
    return compressed


def _candidate_provenance(record: LLMCallRecord) -> JsonDict:
    return {
        "generated_by": record.provider,
        "generation_model": record.model,
        "generation_prompt_hash": record.prompt_hash,
        "generation_prompt_version": record.prompt_version,
    }


def _provider_failure_message(error_info: ProviderErrorInfo | None) -> str:
    if error_info is None:
        return "LLM provider request failed"
    if error_info.error_type == "provider_quota_exceeded":
        return "LLM provider quota or budget was exceeded"
    if error_info.error_type == "provider_rate_limited":
        return "LLM provider rate limit was reached"
    if error_info.error_type == "provider_auth_error":
        return "LLM provider credential or configuration is invalid"
    if error_info.error_type == "provider_timeout":
        return "LLM provider request timed out"
    if error_info.error_type == "provider_network_error":
        return "LLM provider network request failed"
    if error_info.error_type == "provider_bad_response":
        return "LLM provider returned an invalid response"
    return "LLM provider request failed"


def _provider_error_details(
    exc: Exception,
    error_info: ProviderErrorInfo | None,
) -> JsonDict:
    if error_info is not None:
        return error_info.to_dict()
    return {"error": str(exc)}


def _exception_validation_run(candidate: CandidateResult, exc: Exception) -> JsonDict:
    validation_error_info = _validation_provider_error_info(exc)
    error_type = (
        "provider_validation_error"
        if validation_error_info is not None
        else "validation_exception"
    )
    provider_details = (
        validation_error_info.to_dict() if validation_error_info is not None else None
    )
    return {
        "lean_typecheck_passed": bool(
            candidate.lean_check_result and candidate.lean_check_result.get("passed")
        ),
        "hard_gates_passed": False,
        "hidden_assumption_passed": False,
        "roundtrip_passed": None,
        "critic_passed": None,
        "small_test_passed": None,
        "retrieval_consistency_passed": None,
        "score": 0.0,
        "normalized_score": 0.0,
        "verdict": "REJECTED",
        "report": {
            "phase": "semantic_validation",
            "error_type": error_type,
            "error": str(exc),
            "lean_check_result": dict(candidate.lean_check_result or {}),
            **(
                {"provider_error": provider_details}
                if provider_details is not None
                else {}
            ),
        },
    }


def _validation_provider_error_info(exc: Exception) -> ProviderErrorInfo | None:
    if isinstance(exc, (LLMProviderCallError, LLMResponseError)):
        error_info = getattr(exc, "error_info", None)
        if isinstance(error_info, ProviderErrorInfo):
            return ProviderErrorInfo(
                error_type="provider_validation_error",
                message=error_info.message,
                status_code=error_info.status_code,
                provider_code=error_info.provider_code,
                retryable=error_info.retryable,
                details={
                    "provider_error_type": error_info.error_type,
                    **dict(error_info.details),
                },
            )
        return ProviderErrorInfo(
            error_type="provider_validation_error",
            message=str(exc),
            retryable=isinstance(exc, LLMProviderCallError),
        )
    return None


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
        "import_strategy": None,
        "import_attempts": [],
        "import_fallback_used": False,
        "checker_backend": None,
        "checker_command_kind": None,
        "fast_path_attempted": False,
        "fast_path_used": False,
        "fast_path_fallback_reason": None,
        "checked_imports": [],
        "original_imports": [],
        "import_minimized": False,
        "inferred_imports": [],
        "import_inference_reason": None,
    }


def _latest_validation_value(validation_runs: list[Any], key: str) -> Any:
    if not validation_runs:
        return None
    latest = validation_runs[-1]
    if isinstance(latest, Mapping):
        return latest.get(key)
    return None


def _latest_validation_report(validation_runs: list[Any]) -> JsonDict | None:
    report = _latest_validation_value(validation_runs, "report")
    return dict(report) if isinstance(report, Mapping) else None


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


def _any_lean_failed(candidates: list[CandidateResult]) -> bool:
    return any(not candidate.passed_lean for candidate in candidates)
