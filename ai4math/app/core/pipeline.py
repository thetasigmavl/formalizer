"""Synchronous formalization pipeline with pluggable persistence."""

from __future__ import annotations

import time
import uuid
import copy
import re
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime
from hashlib import sha256
from threading import Lock
from typing import Any, Callable, Mapping, Protocol, Sequence

from app.core.config import AppSettings, load_settings
from app.core.deterministic_normalizer import (
    build_deterministic_normalized_intent,
)
from app.core.formalization_context import (
    build_formalization_context,
    compact_normalized_intent_for_formalizer,
    compress_retrieved_candidates_for_formalizer,
    formalizer_payload_size_metadata,
)
from app.core.formalizer_routes import FormalizerRoute, build_formalizer_routes
from app.core.llm_factory import create_llm_client
from app.core.normalization_policy import (
    decide_normalization_policy,
)
from app.core.observability import log_event
from app.core.repair import (
    RepairPolicy,
    build_repair_decision,
    build_repair_error_report,
    repair_source_fingerprint,
    sanitize_repair_error_details,
)
from app.core.status import TaskStatus
from app.db.repositories import (
    InMemoryFormalizationRepository,
    create_default_repository,
)
from app.lean.checker import LeanCheckResult, LeanChecker
from app.lean.imports import apply_suggested_imports
from app.lean.parser import LeanCheckStatus
from app.llm.client import (
    LLMCallResult,
    LLMClient,
    LLMProviderCallError,
    LLMResponseError,
    LLMResponseSchemaError,
    MalformedLLMResponseError,
)
from app.llm.errors import ProviderErrorInfo
from app.llm.schemas import (
    CanonicalizerRequest,
    FormalizerRequest,
    LLMCallRecord,
    LeanCandidateDraft,
    RepairRequest,
    to_jsonable,
)
from app.retrieval import (
    RetrievalRequest,
    RetrievalService,
    RetrievalServiceSettings,
)
from app.retrieval.models import TRUSTED_DB_SOURCE
from app.validation import SemanticValidationInput, SemanticValidator
from app.validation.scoring import (
    blocking_rejection_reasons,
    candidate_is_reviewable,
    candidate_selection_key,
    normalize_validation_record,
)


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
        validation_runs = [
            _normalize_validation_run_consistency(item)
            for item in data.get("validation_runs") or []
            if isinstance(item, Mapping)
        ]
        latest_validation_report = _latest_validation_report(validation_runs)
        latest_validation_score = (
            _latest_validation_value(validation_runs, "validation_score")
            if validation_runs
            else None
        )
        if latest_validation_score is None:
            latest_validation_score = _latest_validation_value(validation_runs, "normalized_score")
        latest_validation_verdict = (
            _latest_validation_value(validation_runs, "validation_verdict")
            if validation_runs
            else None
        )
        if latest_validation_verdict is None:
            latest_validation_verdict = _latest_validation_value(validation_runs, "verdict")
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
            validation_runs=validation_runs,
            generated_by=data.get("generated_by"),
            generation_model=data.get("generation_model"),
            generation_prompt_hash=data.get("generation_prompt_hash"),
            generation_prompt_version=data.get("generation_prompt_version"),
            validation_report=(
                latest_validation_report
                if latest_validation_report is not None
                else dict(data["validation_report"])
                if data.get("validation_report") is not None
                else None
            ),
            validation_score=_optional_float(
                latest_validation_score
                if latest_validation_score is not None
                else data.get("validation_score")
                if data.get("validation_score") is not None
                else None
            ),
            validation_verdict=(
                latest_validation_verdict
                or (
                    str(data["validation_verdict"])
                    if data.get("validation_verdict") is not None
                    else None
                )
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
        stored_best_candidate = next(
            (candidate for candidate in candidates if candidate.candidate_id == best_candidate_id),
            None,
        )
        if (
            stored_best_candidate is None
            and data.get("best_candidate") is not None
        ):
            stored_best_candidate = CandidateResult.from_dict(data["best_candidate"])
        normalized_best_candidate = _best_ranked_candidate(candidates)
        best_candidate = (
            stored_best_candidate
            if stored_best_candidate is not None
            and candidate_is_reviewable(stored_best_candidate)
            else normalized_best_candidate
        )
        selected_candidate = best_candidate or normalized_best_candidate
        resolved_status = str(data["status"])
        resolved_errors = [dict(item) for item in data.get("errors") or []]
        if (
            best_candidate is not None
            and candidate_is_reviewable(best_candidate)
            and resolved_status in {TaskStatus.VALIDATED.value, TaskStatus.REJECTED.value}
            and not _has_terminal_human_review(data.get("human_reviews") or [])
        ):
            resolved_status = TaskStatus.HUMAN_REVIEW.value
            resolved_errors = _clear_candidate_selection_errors(resolved_errors)
        return cls(
            task_id=str(data["task_id"]),
            status=TaskStatus(resolved_status),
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
                dict(selected_candidate.lean_check_result)
                if selected_candidate is not None
                and selected_candidate.lean_check_result is not None
                else dict(data["lean_check_result"])
                if data.get("lean_check_result") is not None
                else None
            ),
            validation_report=(
                selected_candidate.validation_report
                if selected_candidate is not None
                else (
                    dict(data["validation_report"])
                    if data.get("validation_report") is not None
                    else None
                )
            ),
            validation_score=_optional_float(
                selected_candidate.validation_score
                if selected_candidate is not None
                else data.get("validation_score")
                if data.get("validation_score") is not None
                else None
            ),
            validation_verdict=(
                selected_candidate.validation_verdict
                if selected_candidate is not None
                else data.get("validation_verdict")
            ),
            llm_calls=[dict(item) for item in data.get("llm_calls") or []],
            errors=resolved_errors,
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
        data = {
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
        data["best_candidate_id"] = (
            self.best_candidate.candidate_id if self.best_candidate is not None else None
        )
        return data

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

    def stage(self, name: str, metadata: Mapping[str, Any] | None = None) -> "TimingStage":
        return TimingStage(self, name, metadata=metadata)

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

    def _append_stage(
        self,
        name: str,
        started_at: float,
        ended_at: float,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        stage = {
            "name": name,
            "duration_ms": _duration_ms(started_at, ended_at),
        }
        safe_metadata = _safe_timing_metadata(metadata)
        if safe_metadata:
            stage.update(safe_metadata)
        self._stages.append(stage)


class TimingStage(AbstractContextManager["TimingStage"]):
    def __init__(
        self,
        trace: TimingTrace,
        name: str,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        self._trace = trace
        self._name = name
        self.metadata: JsonDict = dict(metadata or {})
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
        self._trace._append_stage(
            self._name,
            self._started_at,
            ended_at,
            metadata=self.metadata,
        )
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
        repair_policy: RepairPolicy | None = None,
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
                full_mathlib_fallback_timeout_seconds=(
                    resolved_settings.lean_full_mathlib_fallback_timeout_seconds
                ),
            )
            self.lean_checker = checker.check
            self._close_callbacks.append(checker.close)
        else:
            self.lean_checker = lean_checker
        self.settings = resolved_settings or AppSettings()
        self.formalizer_routes = build_formalizer_routes(
            settings=self.settings,
            primary_llm_client=self.llm_client,
        )
        self.validator = validator or SemanticValidator(self.llm_client)
        self._retrieval_service = retrieval_service
        self.repair_policy = repair_policy or RepairPolicy()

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
        run_cache: JsonDict = {
            "llm": {},
            "lean": {},
            "validation": {},
        }
        current_llm_stage: str | None = None
        current_llm_diagnostics: JsonDict | None = None

        try:
            current_llm_stage = "canonicalize"
            with timing.stage("canonicalize") as stage:
                canonicalizer_request = CanonicalizerRequest(
                    problem=request.problem,
                    language_hint=request.language_hint,
                )
                canonicalized, cache_hit = self._cached_llm_call(
                    run_cache,
                    "canonicalizer",
                    lambda: self.llm_client.canonicalize(canonicalizer_request),
                    canonicalizer_request,
                )
                stage.metadata.update(_llm_stage_metadata(canonicalized.record, cache_hit))
            task.canonical_english = canonicalized.data.canonical_english
            task.llm_calls.append(_record_to_dict(canonicalized.record))
            task.set_status(TaskStatus.CANONICALIZED)
            task.timings = timing.snapshot()
            self._persist_task(task)
            _log_pipeline_stage(task, "canonicalize", task.timings)

            normalization_policy = None
            with timing.stage("normalize") as stage:
                task.normalized_intent = build_deterministic_normalized_intent(
                    original_problem=request.problem,
                    canonical_english=task.canonical_english or "",
                    domain_hint=request.domain_hint,
                )
                normalization_policy = decide_normalization_policy(
                    canonical_english=task.canonical_english or "",
                    domain_hint=request.domain_hint,
                    problem_text=request.problem,
                    base_normalized_intent=task.normalized_intent or {},
                )
                stage.metadata.update(
                    {
                        "normalization_mode": "deterministic",
                        "llm_used": False,
                        "provider_call_skipped": True,
                        "prompt_name": None,
                    }
                )
                stage.metadata["normalization_policy"] = normalization_policy.to_dict()
                stage.metadata["whether_enrichment_required"] = (
                    normalization_policy.enrichment_required
                )
                stage.metadata["llm_enrichment_enabled"] = (
                    self.settings.enable_normalizer_llm_enrichment
                )
                if normalization_policy.enrichment_required:
                    stage.metadata["enrichment_skipped"] = True
                    stage.metadata["enrichment_skip_reason"] = (
                        "live_normalizer_llm_enrichment_disabled"
                        if not self.settings.enable_normalizer_llm_enrichment
                        else "safe_background_enrichment_not_configured"
                    )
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

            current_llm_stage = "formalize"
            with timing.stage("formalize") as stage:
                compact_normalized_intent = compact_normalized_intent_for_formalizer(
                    task.normalized_intent or {}
                )
                compressed_retrieved_candidates = (
                    compress_retrieved_candidates_for_formalizer(
                        task.retrieved_candidates
                    )
                )
                formalization_context = build_formalization_context(
                    original_problem=request.problem,
                    canonical_english=task.canonical_english or request.problem,
                    normalized_intent=task.normalized_intent or {},
                    retrieved_candidates=task.retrieved_candidates,
                    domain_hint=request.domain_hint,
                )
                formalizer_request = FormalizerRequest(
                    original_problem=request.problem,
                    canonical_english=task.canonical_english,
                    normalized_intent=compact_normalized_intent,
                    retrieved_candidates=compressed_retrieved_candidates,
                    formalization_context=formalization_context,
                    max_candidates=request.max_candidates,
                )
                formalizer_size_metadata = formalizer_payload_size_metadata(
                    request_dict=formalizer_request.to_dict(),
                    normalized_intent=compact_normalized_intent,
                    retrieved_candidates=compressed_retrieved_candidates,
                    formalization_context=formalization_context,
                    requested_candidate_count=request.max_candidates,
                )
                primary_route = self.formalizer_routes[0]
                formalizer_max_tokens = _formalizer_max_tokens(
                    self.settings,
                    request.max_candidates,
                )
                formalizer_diagnostics = _formalizer_diagnostics_metadata(
                    primary_route.llm_client.request_diagnostics(
                        "formalizer",
                        formalizer_request,
                        max_tokens=formalizer_max_tokens,
                    ),
                    formalizer_size_metadata,
                )
                current_llm_diagnostics = formalizer_diagnostics
                stage.metadata.update(formalizer_diagnostics)
                stage.metadata["formalizer_route_count"] = len(self.formalizer_routes)
                stage.metadata["formalizer_route_models"] = [
                    route.model for route in self.formalizer_routes
                ]
                stage.metadata["formalizer_max_tokens"] = formalizer_max_tokens
                try:
                    formalized, cache_hit, formalizer_route, route_failures = (
                        self._formalize_with_routes(
                            run_cache,
                            formalizer_request,
                            formalizer_size_metadata,
                            formalizer_max_tokens=formalizer_max_tokens,
                        )
                    )
                except LLMProviderCallError as exc:
                    provider_error_info = _provider_error_info_from_exception(exc)
                    error_details = _provider_error_details(
                        exc,
                        provider_error_info,
                        diagnostics=current_llm_diagnostics,
                    )
                    route_failures = _route_failures_from_exception(exc)
                    if route_failures:
                        error_details["formalizer_route_failures"] = route_failures
                    task.add_error(
                        stage="formalize",
                        message=_provider_failure_message(provider_error_info),
                        details=error_details,
                        retryable=(
                            provider_error_info.retryable
                            if provider_error_info is not None
                            else True
                        ),
                        error_type=(
                            provider_error_info.error_type
                            if provider_error_info is not None
                            else "provider_unknown_error"
                        ),
                    )
                    stage.metadata.update(
                        _provider_error_stage_metadata(
                            provider_error_info,
                            diagnostics=current_llm_diagnostics,
                        )
                    )
                    if route_failures:
                        stage.metadata["formalizer_route_failures"] = route_failures
                    continuation_metadata = self._continue_after_formalizer_failure(
                        task,
                        request_max_candidates=request.max_candidates,
                        error_type=(
                            provider_error_info.error_type
                            if provider_error_info is not None
                            else "provider_unknown_error"
                        ),
                    )
                    stage.metadata.update(continuation_metadata)
                    _log_pipeline_error(
                        task,
                        stage="formalize",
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
                        details=error_details,
                    )
                    current_llm_stage = None
                    current_llm_diagnostics = None
                except LLMResponseError as exc:
                    provider_error_info = _provider_error_info_from_exception(exc)
                    response_error_type = _llm_response_error_type(
                        exc,
                        provider_error_info,
                    )
                    error_details = _provider_error_details(
                        exc,
                        provider_error_info,
                        diagnostics=current_llm_diagnostics,
                    )
                    route_failures = _route_failures_from_exception(exc)
                    if route_failures:
                        error_details["formalizer_route_failures"] = route_failures
                    task.add_error(
                        stage="formalize",
                        message="LLM response could not be parsed",
                        details=error_details,
                        retryable=(
                            provider_error_info.retryable
                            if provider_error_info is not None
                            else False
                        ),
                        error_type=response_error_type,
                    )
                    stage.metadata.update(
                        _provider_error_stage_metadata(
                            provider_error_info,
                            error_type=response_error_type,
                            diagnostics=current_llm_diagnostics,
                        )
                    )
                    if route_failures:
                        stage.metadata["formalizer_route_failures"] = route_failures
                    continuation_metadata = self._continue_after_formalizer_failure(
                        task,
                        request_max_candidates=request.max_candidates,
                        error_type=response_error_type,
                    )
                    stage.metadata.update(continuation_metadata)
                    _log_pipeline_error(
                        task,
                        stage="formalize",
                        error_type=response_error_type,
                        retryable=(
                            provider_error_info.retryable
                            if provider_error_info is not None
                            else False
                        ),
                        details=error_details,
                    )
                    current_llm_stage = None
                    current_llm_diagnostics = None
                else:
                    stage.metadata.update(
                        _llm_stage_metadata(formalized.record, cache_hit)
                    )
                    stage.metadata["formalizer_route"] = formalizer_route.name
                    stage.metadata["formalizer_route_model"] = formalizer_route.model
                    stage.metadata["formalizer_route_failures"] = route_failures
                    if "rendered_prompt_chars" in stage.metadata:
                        stage.metadata["formalizer_prompt_chars"] = stage.metadata[
                            "rendered_prompt_chars"
                        ]
                    formalizer_call_record = _record_to_dict(formalized.record)
                    formalizer_call_record.update(
                        _safe_timing_metadata(formalizer_size_metadata)
                    )
                    formalizer_call_record["formalizer_route"] = formalizer_route.name
                    formalizer_call_record["formalizer_route_failures"] = route_failures
                    task.llm_calls.append(formalizer_call_record)
                    formalizer_provenance = _candidate_provenance(formalized.record)
                    task.candidates = [
                        CandidateResult.from_draft(
                            candidate,
                            provenance=formalizer_provenance,
                        )
                        for candidate in formalized.data.candidates[
                            : request.max_candidates
                        ]
                    ]
                    for candidate in task.candidates:
                        self.store.save_lean_candidate(
                            task.task_id,
                            candidate.to_dict(),
                            formalizer_provenance,
                        )
                    current_llm_stage = None
                    current_llm_diagnostics = None
            task.set_status(TaskStatus.GENERATED)
            task.timings = timing.snapshot()
            self._persist_task(task)
            _log_pipeline_stage(task, "formalize", task.timings)
        except LLMProviderCallError as exc:
            error_info = getattr(exc, "error_info", None)
            provider_error_info = (
                error_info if isinstance(error_info, ProviderErrorInfo) else None
            )
            failure_stage = _llm_failure_stage(current_llm_stage)
            provider_error_details = _provider_error_details(
                exc,
                provider_error_info,
                diagnostics=current_llm_diagnostics
                if current_llm_stage == "formalize"
                else None,
            )
            task.add_error(
                stage=failure_stage,
                message=_provider_failure_message(provider_error_info),
                details=provider_error_details,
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
            _annotate_timing_stage(
                task.timings,
                current_llm_stage,
                _provider_error_stage_metadata(
                    provider_error_info,
                    diagnostics=current_llm_diagnostics
                    if current_llm_stage == "formalize"
                    else None,
                ),
            )
            task.add_missing_timing_stages()
            self._persist_task(task)
            _log_pipeline_error(
                task,
                stage=failure_stage,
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
                details=provider_error_details,
            )
            return task
        except LLMResponseError as exc:
            error_info = getattr(exc, "error_info", None)
            provider_error_info = (
                error_info if isinstance(error_info, ProviderErrorInfo) else None
            )
            failure_stage = _llm_failure_stage(current_llm_stage)
            response_error_type = _llm_response_error_type(exc, provider_error_info)
            provider_error_details = _provider_error_details(
                exc,
                provider_error_info,
                diagnostics=current_llm_diagnostics
                if current_llm_stage == "formalize"
                else None,
            )
            task.add_error(
                stage=failure_stage,
                message="LLM response could not be parsed",
                details=provider_error_details,
                retryable=(
                    provider_error_info.retryable
                    if provider_error_info is not None
                    else False
                ),
                error_type=response_error_type,
            )
            task.set_status(TaskStatus.REJECTED)
            timing.finish()
            task.timings = timing.snapshot()
            _annotate_timing_stage(
                task.timings,
                current_llm_stage,
                _provider_error_stage_metadata(
                    provider_error_info,
                    error_type=response_error_type,
                    diagnostics=current_llm_diagnostics
                    if current_llm_stage == "formalize"
                    else None,
                ),
            )
            task.add_missing_timing_stages()
            self._persist_task(task)
            _log_pipeline_error(
                task,
                stage=failure_stage,
                error_type=response_error_type,
                retryable=(
                    provider_error_info.retryable
                    if provider_error_info is not None
                    else False
                ),
                details=provider_error_details,
            )
            return task

        with timing.stage("lean_check") as stage:
            stage.metadata.update(
                self.check_lean_candidates(
                    task,
                    persist=False,
                    run_cache=run_cache,
                )
            )
        task.timings = timing.snapshot()
        self._persist_task(task)
        _log_pipeline_stage(
            task,
            "lean_check",
            task.timings,
            status="failed" if _any_lean_failed(task.candidates) else task.status.value,
        )

        with timing.stage("validation") as stage:
            stage.metadata.update(
                self.validate_candidates(
                    task,
                    persist=False,
                    run_cache=run_cache,
                )
            )
        task.timings = timing.snapshot()
        self._persist_task(task)
        _log_pipeline_stage(task, "validation", task.timings)

        with timing.stage("persistence") as final_stage:
            repair_metadata = self.repair_candidates(
                task,
                persist=False,
                run_cache=run_cache,
            )
            final_stage.metadata.update(_repair_timing_metadata(repair_metadata))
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
            retrieval_request = RetrievalRequest(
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
            semantic_ir = _semantic_ir_payload(task.normalized_intent)
            semantic_retrieve = getattr(
                self.retrieval_service,
                "retrieve_for_semantic_ir",
                None,
            )
            if semantic_ir is not None and callable(semantic_retrieve):
                result = semantic_retrieve(
                    semantic_ir=semantic_ir,
                    canonical_english=task.canonical_english or "",
                    normalized_intent=task.normalized_intent or {},
                    domain=retrieval_request.domain,
                    top_k=retrieval_request.top_k,
                )
            else:
                result = self.retrieval_service.retrieve(retrieval_request)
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

    def check_lean_candidates(
        self,
        task: FormalizationTask,
        *,
        persist: bool = True,
        run_cache: JsonDict | None = None,
        target_candidates: Sequence[CandidateResult] | None = None,
    ) -> JsonDict:
        cache: JsonDict = (
            run_cache.setdefault("lean", {}) if run_cache is not None else {}
        )
        candidates = list(target_candidates) if target_candidates is not None else task.candidates
        attempt_count = 0
        cache_hit_count = 0
        for candidate in candidates:
            try:
                cache_key = _content_cache_key("lean", candidate.lean_code)
                cached_result = cache.get(cache_key)
                if isinstance(cached_result, Mapping):
                    cache_hit_count += 1
                    candidate.lean_check_result = dict(cached_result)
                else:
                    attempt_count += 1
                    result = _call_lean_checker(
                        self.lean_checker,
                        candidate.lean_code,
                        normalized_intent=task.normalized_intent or {},
                        retrieved_candidates=task.retrieved_candidates,
                    )
                    candidate.lean_check_result = _lean_result_to_dict(result)
                    cache[cache_key] = dict(candidate.lean_check_result)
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
        return {
            "attempt_count": attempt_count,
            "cache_hit_count": cache_hit_count,
            "candidate_count": len(candidates),
            "failed_count": sum(
                1 for candidate in candidates if not candidate.passed_lean
            ),
        }

    def validate_candidates(
        self,
        task: FormalizationTask,
        *,
        persist: bool = True,
        run_cache: JsonDict | None = None,
        target_candidates: Sequence[CandidateResult] | None = None,
    ) -> JsonDict:
        cache: JsonDict = (
            run_cache.setdefault("validation", {}) if run_cache is not None else {}
        )
        llm_cache: JsonDict | None = (
            run_cache.setdefault("llm", {}) if run_cache is not None else None
        )
        attempt_count = 0
        cache_hit_count = 0
        provider_error_count = 0
        candidates = list(target_candidates) if target_candidates is not None else task.candidates
        for candidate in candidates:
            try:
                validation_input = SemanticValidationInput(
                    candidate_id=candidate.candidate_id,
                    original_problem=task.original_problem,
                    canonical_english=task.canonical_english or "",
                    normalized_intent=task.normalized_intent or {},
                    lean_code=candidate.lean_code,
                    lean_check_result=candidate.lean_check_result,
                    candidate_confidence=candidate.confidence,
                    candidate_possible_issues=candidate.possible_issues,
                )
                cache_key = _validation_cache_key(validation_input)
                cached_validation = cache.get(cache_key)
                if isinstance(cached_validation, Mapping):
                    cache_hit_count += 1
                    validation_run = _validation_run_for_candidate(
                        cached_validation,
                        candidate.candidate_id,
                    )
                else:
                    attempt_count += 1
                    validation = self.validator.validate(
                        validation_input,
                        llm_cache=llm_cache,
                    )
                    validation_run = validation.to_validation_run()
                    cache[cache_key] = _validation_run_for_cache(validation_run)
            except Exception as exc:
                validation_run = _exception_validation_run(candidate, exc)
                validation_error_info = _validation_provider_error_info(exc)
                if validation_error_info is not None:
                    provider_error_count += 1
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
                        "error_class": type(exc).__name__,
                        **(
                            {"provider_error": validation_error_info.to_dict()}
                            if validation_error_info is not None
                            else {"error": str(exc)}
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

            validation_run = _normalize_validation_run_consistency(validation_run)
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
        return {
            "attempt_count": attempt_count,
            "cache_hit_count": cache_hit_count,
            "candidate_count": len(candidates),
            "provider_error_count": provider_error_count,
        }

    def repair_candidates(
        self,
        task: FormalizationTask,
        *,
        persist: bool = True,
        run_cache: JsonDict | None = None,
    ) -> JsonDict:
        policy = self.repair_policy
        cache = run_cache if run_cache is not None else {"llm": {}, "lean": {}, "validation": {}}
        rounds: list[JsonDict] = []
        repaired_candidate_count = 0

        for repair_round in range(1, policy.max_repair_rounds + 1):
            decision = build_repair_decision(
                candidates=task.candidates,
                task_errors=task.errors,
                normalized_intent=task.normalized_intent or {},
                policy=policy,
            )
            if not decision.should_repair:
                metadata = {
                    "attempted": bool(rounds),
                    "round_count": len(rounds),
                    "candidate_count": repaired_candidate_count,
                    "decision": decision.to_dict(),
                }
                if persist:
                    self._persist_task(task)
                return metadata

            source_candidate = _candidate_by_id(task.candidates, decision.candidate_id)
            if source_candidate is None:
                source_candidate = _best_ranked_candidate(task.candidates)
            if source_candidate is None:
                metadata = {
                    "attempted": bool(rounds),
                    "round_count": len(rounds),
                    "candidate_count": repaired_candidate_count,
                    "decision": decision.to_dict(),
                }
                if persist:
                    self._persist_task(task)
                return metadata

            repair_request = RepairRequest(
                original_problem=task.original_problem,
                canonical_english=task.canonical_english or "",
                normalized_intent=task.normalized_intent or {},
                previous_lean_code=source_candidate.lean_code,
                error_report=build_repair_error_report(
                    candidate=source_candidate,
                    decision=decision,
                    policy=policy,
                ),
                retrieved_candidates=_compress_retrieved_candidates(
                    task.retrieved_candidates
                ),
            )

            try:
                repaired, cache_hit = self._cached_llm_call(
                    cache,
                    "repair",
                    lambda: self.llm_client.repair(repair_request),
                    repair_request,
                )
            except LLMProviderCallError as exc:
                metadata = self._record_repair_llm_error(
                    task,
                    exc,
                    message="Repair LLM call failed; continuing with existing candidates",
                    fallback_error_type="repair_provider_error",
                )
                metadata.update(
                    {
                        "attempted": True,
                        "round_count": len(rounds),
                        "candidate_count": repaired_candidate_count,
                        "decision": decision.to_dict(),
                    }
                )
                if persist:
                    self._persist_task(task)
                return metadata
            except LLMResponseError as exc:
                metadata = self._record_repair_llm_error(
                    task,
                    exc,
                    message=(
                        "Repair LLM response could not be parsed; continuing with "
                        "existing candidates"
                    ),
                    fallback_error_type="repair_response_error",
                )
                metadata.update(
                    {
                        "attempted": True,
                        "round_count": len(rounds),
                        "candidate_count": repaired_candidate_count,
                        "decision": decision.to_dict(),
                    }
                )
                if persist:
                    self._persist_task(task)
                return metadata

            task.llm_calls.append(_record_to_dict(repaired.record))
            provenance = _repair_candidate_provenance(
                repaired.record,
                repair_round=repair_round,
                repaired_from_candidate_id=source_candidate.candidate_id,
            )
            repair_drafts = list(repaired.data.candidates[: policy.max_repair_candidates])
            source_fingerprint = repair_source_fingerprint(source_candidate.lean_code)
            seen_fingerprints = {
                repair_source_fingerprint(candidate.lean_code) for candidate in task.candidates
            }
            new_candidates: list[CandidateResult] = []
            changed_features_by_candidate: dict[str, list[str]] = {}
            for draft in repair_drafts:
                candidate = CandidateResult.from_draft(draft, provenance=provenance)
                fingerprint = repair_source_fingerprint(candidate.lean_code)
                if fingerprint == source_fingerprint or fingerprint in seen_fingerprints:
                    continue
                seen_fingerprints.add(fingerprint)
                changed_features = _repair_changed_features(source_candidate, candidate)
                changed_features_by_candidate[candidate.candidate_id] = changed_features
                candidate.formalization_notes = [
                    (
                        f"Repair round {repair_round}; repaired from candidate "
                        f"{source_candidate.candidate_id}."
                    ),
                    (
                        "Changed features: "
                        + (", ".join(changed_features) if changed_features else "none")
                    ),
                    *candidate.formalization_notes,
                ]
                new_candidates.append(candidate)

            if not new_candidates:
                rounds.append(
                    {
                        "round": repair_round,
                        "cache_hit": cache_hit,
                        "repaired_from_candidate_id": source_candidate.candidate_id,
                        "candidate_count": 0,
                        "no_op": True,
                        "source_fingerprint": source_fingerprint,
                        "decision": decision.to_dict(),
                    }
                )
                break

            for candidate in new_candidates:
                self.store.save_lean_candidate(
                    task.task_id,
                    candidate.to_dict(),
                    provenance,
                )
            task.candidates.extend(new_candidates)
            repaired_candidate_count += len(new_candidates)

            lean_metadata = self.check_lean_candidates(
                task,
                persist=False,
                run_cache=cache,
                target_candidates=new_candidates,
            )
            validation_metadata = self.validate_candidates(
                task,
                persist=False,
                run_cache=cache,
                target_candidates=new_candidates,
            )
            rounds.append(
                {
                    "round": repair_round,
                    "cache_hit": cache_hit,
                    "repaired_from_candidate_id": source_candidate.candidate_id,
                    "candidate_count": len(new_candidates),
                    "changed_features": [
                        feature
                        for candidate in new_candidates
                        for feature in changed_features_by_candidate.get(candidate.candidate_id, [])
                    ],
                    "lean_check": lean_metadata,
                    "validation": validation_metadata,
                    "decision": decision.to_dict(),
                }
            )

        final_decision = build_repair_decision(
            candidates=task.candidates,
            task_errors=task.errors,
            normalized_intent=task.normalized_intent or {},
            policy=policy,
        )
        metadata = {
            "attempted": bool(rounds),
            "round_count": len(rounds),
            "candidate_count": repaired_candidate_count,
            "decision": final_decision.to_dict(),
            "rounds": rounds,
        }
        if persist:
            self._persist_task(task)
        return metadata

    def _record_repair_llm_error(
        self,
        task: FormalizationTask,
        exc: LLMProviderCallError | LLMResponseError,
        *,
        message: str,
        fallback_error_type: str,
    ) -> JsonDict:
        error_info = getattr(exc, "error_info", None)
        provider_error_info = (
            error_info if isinstance(error_info, ProviderErrorInfo) else None
        )
        details = sanitize_repair_error_details(
            _provider_error_details(exc, provider_error_info)
        )
        retryable = (
            provider_error_info.retryable
            if provider_error_info is not None
            else isinstance(exc, LLMProviderCallError)
        )
        error_type = (
            provider_error_info.error_type
            if provider_error_info is not None
            else fallback_error_type
        )
        task.add_error(
            stage="repair",
            message=message,
            details=details,
            retryable=retryable,
            error_type=error_type,
        )
        _log_pipeline_error(
            task,
            stage="repair",
            error_type=error_type,
            retryable=retryable,
            details=details,
        )
        return {
            "repair_error": True,
            "error_type": error_type,
            "retryable": retryable,
        }

    def rank_candidates(self, task: FormalizationTask, *, persist: bool = True) -> None:
        selected_candidate = _best_ranked_candidate(task.candidates)
        if selected_candidate is not None:
            task.best_candidate = selected_candidate
            _sync_task_from_candidate(task, selected_candidate)
            task.errors = _clear_candidate_selection_errors(task.errors)
            task.set_status(TaskStatus.HUMAN_REVIEW)
        else:
            task.best_candidate = None
            if task.candidates:
                diagnostic_candidate = max(task.candidates, key=candidate_selection_key)
                _sync_task_from_candidate(task, diagnostic_candidate)
            else:
                task.lean_check_result = None
                task.validation_report = None
                task.validation_score = None
                task.validation_verdict = None
                diagnostic_candidate = None
            rejection_reasons = _task_blocking_rejection_reasons(task)
            error_stage = (
                "lean_check"
                if not any(candidate.passed_lean for candidate in task.candidates)
                else "validation"
            )
            error_message = (
                "No generated Lean candidate passed the checker"
                if error_stage == "lean_check"
                else "No generated Lean candidate passed semantic validation"
            )
            task.add_error(
                stage=error_stage,
                message=error_message,
                details={
                    "candidate_count": len(task.candidates),
                    "blocking_rejection_reasons": rejection_reasons,
                    **(
                        {
                            "best_attempt_candidate_id": diagnostic_candidate.candidate_id,
                            "best_attempt_validation_score": diagnostic_candidate.validation_score,
                            "best_attempt_validation_verdict": diagnostic_candidate.validation_verdict,
                        }
                        if diagnostic_candidate is not None
                        else {}
                    ),
                },
            )
            task.set_status(TaskStatus.REJECTED)
        if persist:
            self._persist_task(task)

    def _continue_after_formalizer_failure(
        self,
        task: FormalizationTask,
        *,
        request_max_candidates: int,
        error_type: str,
    ) -> JsonDict:
        provenance = {
            "generated_by": "trusted_db:formalizer_failure_continuation",
            "generation_model": None,
            "generation_prompt_hash": None,
            "generation_prompt_version": None,
        }
        continuation_candidates = (
            self._trusted_retrieval_candidates_for_formalizer_failure(
                task,
                max_candidates=request_max_candidates,
                error_type=error_type,
                provenance=provenance,
            )
        )
        task.candidates = continuation_candidates
        for candidate in task.candidates:
            self.store.save_lean_candidate(
                task.task_id,
                candidate.to_dict(),
                provenance,
            )
        return {
            "formalizer_continuation_used": True,
            "formalizer_continuation_reason": error_type,
            "formalizer_continuation_strategy": (
                "trusted_db_candidate"
                if continuation_candidates
                else "no_candidate_source"
            ),
            "formalizer_continuation_candidate_count": len(continuation_candidates),
            "formalizer_continuation_candidate_sources": (
                ["trusted_db"] if continuation_candidates else []
            ),
            "formalizer_continuation_llm_used": False,
        }

    def _formalize_with_routes(
        self,
        run_cache: JsonDict,
        request: FormalizerRequest,
        size_metadata: Mapping[str, Any],
        *,
        formalizer_max_tokens: int | None,
    ) -> tuple[
        LLMCallResult[Any],
        bool,
        FormalizerRoute,
        list[JsonDict],
    ]:
        route_failures: list[JsonDict] = []
        last_exc: LLMProviderCallError | LLMResponseError | None = None
        for route in self.formalizer_routes:
            route_diagnostics = _formalizer_diagnostics_metadata(
                route.llm_client.request_diagnostics(
                    "formalizer",
                    request,
                    max_tokens=formalizer_max_tokens,
                ),
                size_metadata,
            )
            try:
                result, cache_hit = self._cached_llm_call(
                    run_cache,
                    _formalizer_route_cache_name(route),
                    lambda route=route: route.llm_client.formalize(
                        request,
                        max_tokens=formalizer_max_tokens,
                    ),
                    request,
                )
            except (LLMProviderCallError, LLMResponseError) as exc:
                last_exc = exc
                route_failures.append(
                    _formalizer_route_failure_metadata(
                        route=route,
                        exc=exc,
                        diagnostics=route_diagnostics,
                    )
                )
                continue
            return result, cache_hit, route, route_failures

        if last_exc is None:
            raise RuntimeError("formalizer route list must contain at least one route")
        _attach_formalizer_route_failures(last_exc, route_failures)
        raise last_exc

    def _trusted_retrieval_candidates_for_formalizer_failure(
        self,
        task: FormalizationTask,
        *,
        max_candidates: int,
        error_type: str,
        provenance: Mapping[str, Any],
    ) -> list[CandidateResult]:
        if max_candidates <= 0:
            return []
        candidates: list[CandidateResult] = []
        seen_candidate_ids: set[str] = set()
        ordered_retrieved = sorted(
            task.retrieved_candidates,
            key=lambda item: _optional_float(item.get("score")) or 0.0,
            reverse=True,
        )
        for retrieved in ordered_retrieved:
            if len(candidates) >= max_candidates:
                break
            if str(retrieved.get("source") or "") != TRUSTED_DB_SOURCE:
                continue
            accepted_candidate_id = _retrieved_accepted_candidate_id(retrieved)
            if accepted_candidate_id is None or accepted_candidate_id in seen_candidate_ids:
                continue
            seen_candidate_ids.add(accepted_candidate_id)
            stored_candidate = self.store.get_candidate(accepted_candidate_id)
            draft = _trusted_retrieval_draft_for_formalizer_failure(
                stored_candidate,
                retrieved_candidate=retrieved,
                error_type=error_type,
            )
            if draft is None:
                continue
            candidates.append(
                CandidateResult.from_draft(
                    draft,
                    provenance=provenance,
                )
            )
        return candidates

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
                "lean_check_result": task.lean_check_result,
                "validation_report": task.validation_report,
                "validation_score": task.validation_score,
                "validation_verdict": task.validation_verdict,
                "errors": task.errors,
                "llm_calls": task.llm_calls,
                "timings": task.timings,
            },
        )

    def _cached_llm_call(
        self,
        run_cache: JsonDict,
        prompt_name: str,
        call: Callable[[], LLMCallResult[Any]],
        request: Any,
    ) -> tuple[LLMCallResult[Any], bool]:
        cache = run_cache.setdefault("llm", {})
        cache_key = _llm_cache_key(prompt_name, request)
        cached = cache.get(cache_key)
        if cached is not None:
            return cached, True
        result = call()
        cache[cache_key] = result
        return result, False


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
    return _safe_llm_record(record)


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
        extra_metadata = {
            key: value
            for key, value in stage.items()
            if key not in {"name", "duration_ms", "skipped"}
        }
        stage_record.update(_safe_timing_metadata(extra_metadata))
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


def _semantic_ir_payload(normalized_intent: Mapping[str, Any] | None) -> Any | None:
    if not isinstance(normalized_intent, Mapping):
        return None
    payload = dict(normalized_intent)
    for key in ("semantic_ir", "expected_ir", "semantic_ir_v1"):
        value = normalized_intent.get(key)
        if isinstance(value, Mapping):
            payload = {**payload, **dict(value)}
            break
        if value:
            payload[key] = value
            break
    raw_intent = normalized_intent.get("raw_intent")
    if isinstance(raw_intent, Mapping):
        for key in ("semantic_ir", "expected_ir", "semantic_ir_v1"):
            value = raw_intent.get(key)
            if isinstance(value, Mapping):
                payload = {**payload, **dict(value)}
                break
            if value:
                payload[key] = value
                break
    return payload


def _llm_cache_key(prompt_name: str, request: Any) -> str:
    return _json_cache_key(
        "llm",
        {
            "prompt_name": prompt_name,
            "request": to_jsonable(request),
        },
    )


def _validation_cache_key(request: SemanticValidationInput) -> str:
    return _json_cache_key(
        "validation",
        {
            "original_problem": request.original_problem,
            "canonical_english": request.canonical_english,
            "normalized_intent": to_jsonable(request.normalized_intent),
            "lean_code": request.lean_code,
            "lean_check_result": dict(request.lean_check_result or {}),
            "candidate_possible_issues": list(request.candidate_possible_issues),
        },
    )


def _content_cache_key(namespace: str, content: str) -> str:
    return _json_cache_key(namespace, {"content": content})


def _json_cache_key(namespace: str, payload: Mapping[str, Any]) -> str:
    encoded = json_dumps_for_hash(payload).encode("utf-8")
    return f"{namespace}:{sha256(encoded).hexdigest()}"


def json_dumps_for_hash(value: Any) -> str:
    import json

    return json.dumps(
        to_jsonable(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _validation_run_for_cache(validation_run: Mapping[str, Any]) -> JsonDict:
    cached = dict(validation_run)
    cached.pop("candidate_id", None)
    cached.pop("validation_run_id", None)
    cached["cache_hit"] = False
    return cached


def _validation_run_for_candidate(
    cached_validation: Mapping[str, Any],
    candidate_id: str,
) -> JsonDict:
    validation_run = copy.deepcopy(dict(cached_validation))
    validation_run["candidate_id"] = candidate_id
    validation_run["cache_hit"] = True
    report = validation_run.get("report")
    if isinstance(report, dict):
        for section_name in ("roundtrip", "critic"):
            section = report.get(section_name)
            if not isinstance(section, dict):
                continue
            llm_call = section.get("llm_call")
            if not isinstance(llm_call, dict):
                continue
            llm_call["cache_hit"] = True
            llm_call["attempt_count"] = 0
            llm_call["retry_count"] = 0
            llm_call["duration_ms"] = 0.0
    return validation_run


def _normalize_validation_run_consistency(
    validation_run: Mapping[str, Any],
) -> JsonDict:
    return normalize_validation_record(validation_run)


def _best_ranked_candidate(candidates: Sequence[CandidateResult]) -> CandidateResult | None:
    if not candidates:
        return None
    reviewable = [candidate for candidate in candidates if candidate_is_reviewable(candidate)]
    if reviewable:
        return max(reviewable, key=candidate_selection_key)
    return None


def _task_blocking_rejection_reasons(task: FormalizationTask) -> list[str]:
    reasons: list[str] = []
    for candidate in task.candidates:
        for reason in blocking_rejection_reasons(candidate):
            if reason not in reasons:
                reasons.append(reason)
    if not reasons and task.candidates:
        reasons.append("missing_reviewable_candidate")
    return reasons


def _repair_changed_features(
    source_candidate: CandidateResult,
    repaired_candidate: CandidateResult,
) -> list[str]:
    changed: list[str] = []
    if _normalized_imports(source_candidate.imports) != _normalized_imports(repaired_candidate.imports):
        changed.append("changed_imports")
    if source_candidate.theorem_name != repaired_candidate.theorem_name:
        changed.append("changed_theorem_name")
    if _normalized_lean_source(source_candidate.lean_code) != _normalized_lean_source(
        repaired_candidate.lean_code
    ):
        changed.append("changed_statement_shape")
    if source_candidate.confidence != repaired_candidate.confidence:
        changed.append("changed_candidate_confidence")
    return changed


def _normalized_imports(imports: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted(str(module).strip() for module in imports if str(module).strip()))


def _normalized_lean_source(lean_code: str) -> str:
    lines: list[str] = []
    for line in lean_code.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        lines.append(re.sub(r"\s+", " ", stripped))
    return "\n".join(lines)


def _clear_candidate_selection_errors(
    errors: Sequence[Mapping[str, Any]],
) -> list[JsonDict]:
    cleared: list[JsonDict] = []
    for error in errors:
        if not isinstance(error, Mapping):
            continue
        if _is_candidate_selection_failure_error(error):
            continue
        cleared.append(dict(error))
    return cleared


def _is_candidate_selection_failure_error(error: Mapping[str, Any]) -> bool:
    message = str(error.get("message") or "")
    if "No generated Lean candidate passed" not in message:
        return False
    return str(error.get("stage") or "") in {"lean_check", "validation"}


def _sync_task_from_candidate(
    task: FormalizationTask,
    candidate: CandidateResult,
) -> None:
    if candidate.validation_runs:
        latest = _normalize_validation_run_consistency(candidate.validation_runs[-1])
        candidate.validation_runs[-1] = latest
        candidate.validation_report = dict(latest.get("report") or {})
        candidate.validation_score = _optional_float(latest.get("validation_score"))
        if candidate.validation_score is None:
            candidate.validation_score = _optional_float(latest.get("normalized_score"))
        candidate.validation_verdict = (
            latest.get("validation_verdict") or latest.get("verdict")
        )
        lean_from_report = latest.get("report", {}).get("lean_check_result")
        if isinstance(lean_from_report, Mapping):
            candidate.lean_check_result = dict(lean_from_report)
    task.lean_check_result = candidate.lean_check_result
    task.validation_report = candidate.validation_report
    task.validation_score = candidate.validation_score
    task.validation_verdict = candidate.validation_verdict


def _has_terminal_human_review(reviews: Any) -> bool:
    if not isinstance(reviews, Sequence):
        return False
    return any(
        isinstance(review, Mapping)
        and str(review.get("decision")) in {"REJECTED", "ACCEPTED"}
        for review in reviews
    )


def _safe_llm_record(
    record: LLMCallRecord,
    *,
    cache_hit: bool = False,
) -> JsonDict:
    return {
        "provider": record.provider,
        "model": record.model,
        "prompt_name": record.prompt_name,
        "prompt_version": record.prompt_version,
        "prompt_hash": record.prompt_hash,
        "temperature": record.temperature,
        "max_tokens": record.max_tokens,
        "attempt_count": 0 if cache_hit else record.attempt_count,
        "provider_attempt_count": record.attempt_count,
        "retry_count": 0 if cache_hit else record.retry_count,
        "provider_retry_count": _provider_retry_count(record.retry_events),
        "bad_response_retry_count": _bad_response_retry_count(record.retry_events),
        "retry_after_seconds": _retry_after_seconds(record.retry_events),
        "retry_events": [_safe_retry_event(event) for event in record.retry_events],
        "duration_ms": 0.0 if cache_hit else record.duration_ms,
        "provider_duration_ms": record.duration_ms,
        "cache_hit": cache_hit,
        **_safe_llm_response_metadata(record.response_metadata),
    }


def _llm_stage_metadata(record: LLMCallRecord, cache_hit: bool) -> JsonDict:
    safe_record = _safe_llm_record(record, cache_hit=cache_hit)
    metadata = {
        "provider": safe_record["provider"],
        "model": safe_record["model"],
        "prompt_name": safe_record["prompt_name"],
        "prompt_version": safe_record["prompt_version"],
        "prompt_hash": safe_record["prompt_hash"],
        "attempt_count": safe_record["attempt_count"],
        "retry_count": safe_record["retry_count"],
        "provider_retry_count": safe_record["provider_retry_count"],
        "bad_response_retry_count": safe_record["bad_response_retry_count"],
        "provider_retries_used": safe_record["provider_retry_count"],
        "bad_response_retries_used": safe_record["bad_response_retry_count"],
        "retry_after_seconds": safe_record["retry_after_seconds"],
        "cache_hit": cache_hit,
    }
    if "request_input_chars" in safe_record:
        metadata["input_chars"] = safe_record["request_input_chars"]
        metadata["request_input_chars"] = safe_record["request_input_chars"]
    if "request_rendered_prompt_chars" in safe_record:
        metadata["rendered_prompt_chars"] = safe_record[
            "request_rendered_prompt_chars"
        ]
        metadata["request_rendered_prompt_chars"] = safe_record[
            "request_rendered_prompt_chars"
        ]
    if "request_max_tokens" in safe_record:
        metadata["request_max_tokens"] = safe_record["request_max_tokens"]
    return metadata


def _provider_error_stage_metadata(
    error_info: ProviderErrorInfo | None,
    *,
    error_type: str | None = None,
    diagnostics: Mapping[str, Any] | None = None,
) -> JsonDict:
    diagnostic_metadata = _safe_timing_metadata(diagnostics)
    if error_info is None:
        return {
            "provider_error": True,
            "error_type": error_type or "provider_unknown_error",
            "attempt_count": None,
            "retry_count": None,
            **diagnostic_metadata,
        }
    details = dict(error_info.details)
    return {
        "provider_error": True,
        "error_type": error_type or error_info.error_type,
        "retryable": error_info.retryable,
        "provider_status_code": error_info.status_code,
        "attempt_count": details.get("llm_attempt_count"),
        "retry_count": (
            int(details.get("llm_bad_response_retry_count") or 0)
            + int(details.get("llm_provider_retry_count") or 0)
        ),
        "provider_retry_count": details.get("llm_provider_retry_count"),
        "bad_response_retry_count": details.get("llm_bad_response_retry_count"),
        "retry_after_seconds": _retry_after_seconds(
            details.get("llm_retry_events") or []
        ),
        "elapsed_ms": details.get("llm_total_duration_ms"),
        "provider_code": error_info.provider_code,
        **diagnostic_metadata,
    }


def _formalizer_diagnostics_metadata(
    request_diagnostics: Mapping[str, Any],
    size_metadata: Mapping[str, Any],
) -> JsonDict:
    metadata = _safe_timing_metadata(request_diagnostics)
    metadata.update(_safe_timing_metadata(size_metadata))
    if "rendered_prompt_chars" in metadata:
        metadata["formalizer_prompt_chars"] = metadata["rendered_prompt_chars"]
    if "input_chars" in metadata:
        metadata["formalizer_request_input_chars"] = metadata["input_chars"]
    return metadata


def _formalizer_max_tokens(
    settings: AppSettings,
    requested_candidate_count: int,
) -> int | None:
    if settings.formalizer_max_tokens is not None:
        return settings.formalizer_max_tokens
    if requested_candidate_count <= 1:
        return 1024
    if requested_candidate_count <= 2:
        return 1536
    return None


def _formalizer_route_cache_name(route: FormalizerRoute) -> str:
    if route.is_primary:
        return "formalizer"
    safe_model = re.sub(r"[^A-Za-z0-9_.-]+", "_", route.model).strip("_")
    return f"formalizer:{route.name}:{safe_model or 'model'}"


def _formalizer_route_failure_metadata(
    *,
    route: FormalizerRoute,
    exc: LLMProviderCallError | LLMResponseError,
    diagnostics: Mapping[str, Any],
) -> JsonDict:
    error_info = _provider_error_info_from_exception(exc)
    error_type = (
        _llm_response_error_type(exc, error_info)
        if isinstance(exc, LLMResponseError)
        else error_info.error_type
        if error_info is not None
        else exc.__class__.__name__
    )
    metadata = {
        "route": route.name,
        "model": route.model,
        "is_primary": route.is_primary,
        "error_type": error_type,
        **_safe_timing_metadata(diagnostics),
    }
    if error_info is not None:
        details = dict(error_info.details)
        metadata.update(
            {
                "provider_status_code": error_info.status_code,
                "provider_code": error_info.provider_code,
                "attempt_count": details.get("llm_attempt_count"),
                "provider_retry_count": details.get("llm_provider_retry_count"),
                "bad_response_retry_count": details.get(
                    "llm_bad_response_retry_count"
                ),
                "elapsed_ms": details.get("llm_total_duration_ms"),
            }
        )
    return _safe_timing_metadata(metadata)


def _attach_formalizer_route_failures(
    exc: LLMProviderCallError | LLMResponseError,
    route_failures: list[JsonDict],
) -> None:
    setattr(exc, "formalizer_route_failures", list(route_failures))


def _route_failures_from_exception(
    exc: LLMProviderCallError | LLMResponseError,
) -> list[JsonDict]:
    value = getattr(exc, "formalizer_route_failures", None)
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def _llm_failure_stage(current_llm_stage: str | None) -> str:
    return current_llm_stage or "llm"


def _llm_response_error_type(
    exc: LLMResponseError,
    error_info: ProviderErrorInfo | None,
) -> str:
    if isinstance(exc, LLMResponseSchemaError):
        return "schema_error"
    if isinstance(exc, MalformedLLMResponseError):
        return "response_parse_error"
    if error_info is not None and error_info.error_type:
        return error_info.error_type
    return "response_parse_error"


def _annotate_timing_stage(
    timings: JsonDict,
    stage_name: str | None,
    metadata: Mapping[str, Any],
) -> None:
    if not stage_name:
        return
    stages = timings.get("stages")
    if not isinstance(stages, list):
        return
    for stage in reversed(stages):
        if isinstance(stage, dict) and stage.get("name") == stage_name:
            stage.update(_safe_timing_metadata(metadata))
            return


def _safe_retry_event(event: Mapping[str, Any]) -> JsonDict:
    safe = {
        "attempt": event.get("attempt"),
        "error_type": event.get("error_type"),
        "retry_after_seconds": event.get("retry_after_seconds"),
        "duration_ms": event.get("duration_ms"),
    }
    for key in (
        "retry_mode",
        "http_status",
        "content_type",
        "json_parse_error",
        "raw_response_prefix",
        "content_prefix",
        "request_model",
        "request_provider",
        "request_prompt_name",
        "request_prompt_version",
        "request_max_tokens",
        "request_temperature",
        "request_input_chars",
        "request_rendered_prompt_chars",
        "request_response_format_enabled",
        "request_response_format",
    ):
        if key in event:
            safe[key] = event[key]
    return safe


def _safe_llm_response_metadata(metadata: Mapping[str, Any] | None) -> JsonDict:
    if not isinstance(metadata, Mapping):
        return {}
    safe: JsonDict = {}
    for key in (
        "http_status",
        "content_type",
        "json_parse_error",
        "raw_response_prefix",
        "content_prefix",
        "request_model",
        "request_provider",
        "request_prompt_name",
        "request_prompt_version",
        "request_max_tokens",
        "request_temperature",
        "request_input_chars",
        "request_rendered_prompt_chars",
        "request_response_format_enabled",
        "request_response_format",
        "parse_mode",
    ):
        if key in metadata and metadata[key] is not None:
            safe[key] = metadata[key]
    return safe


def _provider_retry_count(events: Sequence[Mapping[str, Any]]) -> int:
    return sum(
        1
        for event in events
        if event.get("error_type") not in {"provider_bad_response", "content_parse_error"}
    )


def _bad_response_retry_count(events: Sequence[Mapping[str, Any]]) -> int:
    return sum(
        1
        for event in events
        if event.get("error_type") in {"provider_bad_response", "content_parse_error"}
    )


def _retry_after_seconds(events: Sequence[Mapping[str, Any]]) -> list[float]:
    values: list[float] = []
    for event in events:
        value = event.get("retry_after_seconds")
        if isinstance(value, (int, float)):
            values.append(round(float(value), 3))
    return values


def _safe_timing_metadata(metadata: Mapping[str, Any] | None) -> JsonDict:
    if not isinstance(metadata, Mapping):
        return {}
    safe: JsonDict = {}
    for key, value in metadata.items():
        key_text = str(key)
        if _metadata_key_is_sensitive(key_text):
            continue
        coerced = _coerce_safe_metadata_value(value)
        if coerced is not None:
            safe[key_text] = coerced
    return safe


def _coerce_safe_metadata_value(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return round(float(value), 3) if isinstance(value, float) else value
    if isinstance(value, str):
        if len(value) > 160:
            return None
        return value
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        result: list[Any] = []
        for item in list(value)[:8]:
            coerced = _coerce_safe_metadata_value(item)
            if coerced is not None:
                result.append(coerced)
        return result
    if isinstance(value, Mapping):
        result: JsonDict = {}
        for key, item in list(value.items())[:16]:
            key_text = str(key)
            if _metadata_key_is_sensitive(key_text):
                continue
            coerced = _coerce_safe_metadata_value(item)
            if coerced is not None:
                result[key_text] = coerced
        return result
    return None


def _metadata_key_is_sensitive(key: str) -> bool:
    lowered = key.lower()
    if lowered in {
        "prompt_name",
        "prompt_version",
        "prompt_hash",
        "provider",
        "model",
        "max_tokens",
        "request_max_tokens",
    }:
        return False
    if lowered in {"prompt", "prompt_text", "problem", "original_problem"}:
        return True
    return any(
        token in lowered
        for token in (
            "api_key",
            "authorization",
            "cookie",
            "lean_code",
            "parsed_response",
            "raw",
            "secret",
            "token",
        )
    )


def _candidate_provenance(record: LLMCallRecord) -> JsonDict:
    return {
        "generated_by": record.provider,
        "generation_model": record.model,
        "generation_prompt_hash": record.prompt_hash,
        "generation_prompt_version": record.prompt_version,
    }


def _repair_candidate_provenance(
    record: LLMCallRecord,
    *,
    repair_round: int,
    repaired_from_candidate_id: str,
) -> JsonDict:
    provenance = _candidate_provenance(record)
    provenance["generated_by"] = f"{record.provider}:repair"
    provenance["repair_round"] = repair_round
    provenance["repaired_from_candidate_id"] = repaired_from_candidate_id
    return provenance


def _repair_timing_metadata(metadata: Mapping[str, Any]) -> JsonDict:
    decision = metadata.get("decision")
    decision_trigger = None
    decision_reason = None
    if isinstance(decision, Mapping):
        decision_trigger = decision.get("trigger")
        decision_reason = decision.get("reason")
    return {
        "repair_attempted": bool(metadata.get("attempted")),
        "repair_round_count": int(metadata.get("round_count") or 0),
        "repair_candidate_count": int(metadata.get("candidate_count") or 0),
        "repair_error": bool(metadata.get("repair_error", False)),
        **({"repair_decision_trigger": decision_trigger} if decision_trigger else {}),
        **({"repair_decision_reason": decision_reason} if decision_reason else {}),
    }


def _provider_error_info_from_exception(
    exc: LLMProviderCallError | LLMResponseError,
) -> ProviderErrorInfo | None:
    error_info = getattr(exc, "error_info", None)
    return error_info if isinstance(error_info, ProviderErrorInfo) else None


def _retrieved_accepted_candidate_id(candidate: Mapping[str, Any]) -> str | None:
    raw_result = candidate.get("raw_result")
    if not isinstance(raw_result, Mapping):
        return None
    candidate_id = raw_result.get("accepted_candidate_id")
    if candidate_id is None:
        return None
    candidate_id_text = str(candidate_id).strip()
    return candidate_id_text or None


def _trusted_retrieval_draft_for_formalizer_failure(
    stored_candidate: Mapping[str, Any] | None,
    *,
    retrieved_candidate: Mapping[str, Any],
    error_type: str,
) -> LeanCandidateDraft | None:
    if not isinstance(stored_candidate, Mapping):
        return None
    lean_code = str(stored_candidate.get("lean_code") or "").strip()
    if not _looks_like_theorem_statement_with_sorry(lean_code):
        return None
    retrieved_score = _optional_float(retrieved_candidate.get("score"))
    confidence = min(0.35, max(0.0, retrieved_score or 0.0))
    theorem_name = str(
        stored_candidate.get("theorem_name")
        or retrieved_candidate.get("name")
        or "trusted_retrieval_candidate"
    )
    return LeanCandidateDraft(
        theorem_name=theorem_name,
        lean_code=lean_code,
        imports=[str(item) for item in stored_candidate.get("imports") or []],
        formalization_notes=[
            (
                "Formalizer provider failed; reusing a human-accepted retrieved "
                "candidate only so Lean and semantic validation can continue."
            ),
            "This candidate is not trusted for the new task without human review.",
        ],
        possible_issues=[
            "formalizer_provider_failure",
            "trusted_retrieval_continuation_requires_human_review",
            f"formalizer_error_type:{error_type}",
        ],
        confidence=confidence,
    )


def _looks_like_theorem_statement_with_sorry(lean_code: str) -> bool:
    return (
        "theorem " in lean_code
        and ":=" in lean_code
        and re.search(r"\bsorry\b", lean_code) is not None
    )


def _candidate_by_id(
    candidates: Sequence[CandidateResult],
    candidate_id: str | None,
) -> CandidateResult | None:
    if candidate_id is None:
        return None
    return next(
        (candidate for candidate in candidates if candidate.candidate_id == candidate_id),
        None,
    )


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
    if error_info.error_type == "provider_retryable_status_error":
        return "LLM provider returned a retryable upstream error"
    return "LLM provider request failed"


def _provider_error_details(
    exc: Exception,
    error_info: ProviderErrorInfo | None,
    *,
    diagnostics: Mapping[str, Any] | None = None,
) -> JsonDict:
    safe_diagnostics = _safe_timing_metadata(diagnostics)
    if error_info is not None:
        details = error_info.to_dict()
        if safe_diagnostics:
            error_stage_metadata = _provider_error_stage_metadata(
                error_info,
                error_type=error_info.error_type,
            )
            safe_diagnostics.update(error_stage_metadata)
            for key, value in error_stage_metadata.items():
                details.setdefault(key, value)
            details["formalizer_diagnostics"] = safe_diagnostics
        return details
    details = {"error": str(exc)}
    if safe_diagnostics:
        details["formalizer_diagnostics"] = safe_diagnostics
    return details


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
            "error": (
                "Semantic validation provider failed"
                if validation_error_info is not None
                else str(exc)
            ),
            "error_class": type(exc).__name__,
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


def _call_lean_checker(
    lean_checker: LeanCheckerCallable,
    lean_code: str,
    *,
    normalized_intent: Mapping[str, Any],
    retrieved_candidates: Sequence[Mapping[str, Any]],
) -> LeanCheckResult | Mapping[str, Any]:
    semantic_ir = _semantic_ir_payload(normalized_intent)
    try:
        return lean_checker(
            lean_code,
            semantic_ir=semantic_ir,
            retrieval_metadata=retrieved_candidates,
        )
    except TypeError as exc:
        message = str(exc)
        if "semantic_ir" not in message and "retrieval_metadata" not in message:
            raise
        return lean_checker(lean_code)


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
        "full_mathlib_used": False,
        "fallback_warning": None,
        "full_mathlib_fallback_timeout_seconds": None,
        "fallback_skipped_due_budget": False,
        "fallback_timeout": False,
        "fallback_reason": None,
        "cache_hit": False,
    }


def _latest_validation_value(validation_runs: list[Any], key: str) -> Any:
    ordered_runs = sorted(
        [run for run in validation_runs if isinstance(run, Mapping)],
        key=lambda run: (
            str(run.get("created_at") or ""),
            str(run.get("validation_run_id") or ""),
        ),
    )
    if not ordered_runs:
        return None
    latest = ordered_runs[-1]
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
