"""Synchronous formalization pipeline with pluggable persistence."""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field, is_dataclass
from threading import Lock
from typing import Any, Callable, Mapping, Protocol

from app.core.config import AppSettings, load_settings
from app.core.llm_factory import create_llm_client
from app.core.status import TaskStatus
from app.db.repositories import (
    InMemoryFormalizationRepository,
    create_default_repository,
)
from app.lean.checker import LeanCheckResult, check_lean_candidate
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
            retrieved_candidates=[
                dict(item) for item in data.get("retrieved_candidates") or []
            ],
            candidates=candidates,
            best_candidate=best_candidate,
            lean_check_result=(
                dict(data["lean_check_result"])
                if data.get("lean_check_result") is not None
                else None
            ),
            validation_report=(
                dict(data["validation_report"])
                if data.get("validation_report") is not None
                else (
                    best_candidate.validation_report
                    if best_candidate is not None
                    else None
                )
            ),
            validation_score=_optional_float(
                data.get("validation_score")
                if data.get("validation_score") is not None
                else (
                    best_candidate.validation_score
                    if best_candidate is not None
                    else None
                )
            ),
            validation_verdict=(
                data.get("validation_verdict")
                or (
                    best_candidate.validation_verdict
                    if best_candidate is not None
                    else None
                )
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
            self.lean_checker = lambda lean_code: check_lean_candidate(
                lean_code,
                project_dir=lean_project_dir,
                timeout_seconds=lean_timeout_seconds,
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

            self.retrieve_context(task)

            formalized = self.llm_client.formalize(
                FormalizerRequest(
                    original_problem=request.problem,
                    canonical_english=task.canonical_english,
                    normalized_intent=normalized.data,
                    retrieved_candidates=_compress_retrieved_candidates(
                        task.retrieved_candidates
                    ),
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
            self._persist_task(task)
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
            self._persist_task(task)
            return task

        self.check_lean_candidates(task)
        self.validate_candidates(task)
        self.rank_candidates(task)
        return task

    def get_task(self, task_id: str) -> FormalizationTask | None:
        record = self.store.get_task(task_id)
        return FormalizationTask.from_dict(record) if record is not None else None

    def retrieve_context(self, task: FormalizationTask) -> None:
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
        self._persist_task(task)

    def check_lean_candidates(self, task: FormalizationTask) -> None:
        for candidate in task.candidates:
            try:
                result = self.lean_checker(candidate.lean_code)
                candidate.lean_check_result = _lean_result_to_dict(result)
            except Exception as exc:
                candidate.lean_check_result = _exception_lean_result(exc)

        task.set_status(TaskStatus.LEAN_CHECKED)
        self._persist_task(task)

    def validate_candidates(self, task: FormalizationTask) -> None:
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
                    )
                )
                validation_run = validation.to_validation_run()
            except Exception as exc:
                validation_run = _exception_validation_run(candidate, exc)
                task.add_error(
                    stage="validation",
                    message="Semantic validation failed unexpectedly",
                    details={
                        "candidate_id": candidate.candidate_id,
                        "error": str(exc),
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
        self._persist_task(task)

    def rank_candidates(self, task: FormalizationTask) -> None:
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
            "error": str(exc),
            "lean_check_result": dict(candidate.lean_check_result or {}),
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
