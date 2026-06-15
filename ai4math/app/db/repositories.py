"""Repository helpers for formalization persistence."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any, Sequence

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.db.models import (
    AcceptedFormalizationModel,
    FormalizeQueueJobModel,
    FormalizationTaskModel,
    HumanReviewModel,
    LeanCandidateModel,
    NormalizedIntentModel,
    RetrievedCandidateModel,
    ValidationRunModel,
    utc_now,
)
from app.db.session import create_database_engine, create_session_factory, init_db


JsonDict = dict[str, Any]
FORMALIZE_QUEUE_OPEN_STATES = {"QUEUED", "RUNNING"}
FORMALIZE_QUEUE_TERMINAL_STATES = {"SUCCEEDED", "FAILED"}


class RepositoryError(RuntimeError):
    """Raised when persisted formalization data is missing or inconsistent."""


class DuplicateAcceptedFormalizationError(RepositoryError):
    """Raised when a candidate already has a trusted accepted record."""


class InMemoryFormalizationRepository:
    """Thread-safe fake repository for tests and local unit isolation."""

    def __init__(self) -> None:
        self._tasks: dict[str, JsonDict] = {}
        self._formalize_queue_jobs: dict[str, JsonDict] = {}
        self._lock = Lock()

    def create_task(self, task: Mapping[str, Any]) -> None:
        task_id = str(task["task_id"])
        record = _base_task_record(task)
        with self._lock:
            self._tasks[task_id] = record

    def update_task(self, task_id: str, updates: Mapping[str, Any]) -> None:
        with self._lock:
            task = self._require_task(task_id)
            for key, value in updates.items():
                task[key] = copy.deepcopy(value)

    def save_normalized_intent(self, task_id: str, intent: Mapping[str, Any]) -> None:
        with self._lock:
            task = self._require_task(task_id)
            task["normalized_intent"] = _intent_record(intent)
            task["domain"] = intent.get("domain") or task.get("domain")

    def save_retrieved_candidate(
        self,
        task_id: str,
        candidate: Mapping[str, Any],
    ) -> str:
        with self._lock:
            task = self._require_task(task_id)
            record = dict(candidate)
            record.setdefault("candidate_id", record.get("id"))
            record.setdefault("id", record.get("candidate_id") or _new_uuid())
            task.setdefault("retrieved_candidates", []).append(copy.deepcopy(record))
            return str(record["id"])

    def save_lean_candidate(
        self,
        task_id: str,
        candidate: Mapping[str, Any],
        provenance: Mapping[str, Any] | None = None,
    ) -> str:
        with self._lock:
            task = self._require_task(task_id)
            record = _candidate_record(candidate, provenance)
            candidates = task.setdefault("candidates", [])
            for index, existing in enumerate(candidates):
                if existing["candidate_id"] == record["candidate_id"]:
                    candidates[index] = record
                    break
            else:
                candidates.append(record)
            return str(record["candidate_id"])

    def save_validation_run(
        self,
        candidate_id: str,
        validation: Mapping[str, Any],
    ) -> str:
        with self._lock:
            task, candidate = self._find_candidate(candidate_id)
            record = _validation_record(validation)
            record["candidate_id"] = candidate_id
            candidate.setdefault("validation_runs", []).append(record)
            lean_check = record.get("report", {}).get("lean_check_result")
            if lean_check is not None:
                candidate["lean_check_result"] = copy.deepcopy(lean_check)
            candidate["validation_report"] = copy.deepcopy(record.get("report"))
            candidate["validation_score"] = record.get("normalized_score")
            candidate["validation_verdict"] = record.get("verdict")
            if task.get("best_candidate_id") == candidate_id:
                task["lean_check_result"] = copy.deepcopy(candidate.get("lean_check_result"))
                task["validation_report"] = copy.deepcopy(candidate.get("validation_report"))
                task["validation_score"] = candidate.get("validation_score")
                task["validation_verdict"] = candidate.get("validation_verdict")
            return str(record["validation_run_id"])

    def get_candidate(self, candidate_id: str) -> JsonDict | None:
        with self._lock:
            try:
                task, candidate = self._find_candidate(candidate_id)
            except RepositoryError:
                return None
            record = _candidate_record_for_summary(candidate)
            record["task_id"] = task["task_id"]
            record["task_status"] = task["status"]
            return record

    def get_accepted_formalization_by_candidate_id(
        self,
        candidate_id: str,
    ) -> JsonDict | None:
        with self._lock:
            for task in self._tasks.values():
                for accepted in task.get("accepted_formalizations", []):
                    if accepted.get("candidate_id") == candidate_id:
                        return copy.deepcopy(accepted)
            return None

    def list_accepted_formalizations(self) -> list[JsonDict]:
        with self._lock:
            accepted_records: list[JsonDict] = []
            for task in self._tasks.values():
                normalized_intent = copy.deepcopy(task.get("normalized_intent") or {})
                for accepted in task.get("accepted_formalizations", []):
                    candidate = next(
                        (
                            item
                            for item in task.get("candidates", [])
                            if item.get("candidate_id") == accepted.get("candidate_id")
                        ),
                        None,
                    )
                    if candidate is None:
                        continue
                    accepted_record = copy.deepcopy(accepted)
                    accepted_record["task"] = _trusted_task_record(task)
                    accepted_record["candidate"] = copy.deepcopy(candidate)
                    accepted_record["normalized_intent"] = normalized_intent
                    accepted_records.append(accepted_record)
            return accepted_records

    def save_human_review(
        self,
        *,
        task_id: str,
        candidate_id: str | None,
        reviewer: str | None,
        decision: str,
        notes: str | None = None,
    ) -> str:
        with self._lock:
            task = self._require_task(task_id)
            review_id = str(_new_uuid())
            task.setdefault("human_reviews", []).append(
                {
                    "review_id": review_id,
                    "task_id": task_id,
                    "candidate_id": candidate_id,
                    "reviewer": reviewer,
                    "decision": decision,
                    "notes": notes,
                }
            )
            return review_id

    def accept_candidate(
        self,
        *,
        task_id: str,
        candidate_id: str,
        accepted_by: str,
        notes: str | None = None,
        task_status: str | None = None,
    ) -> JsonDict:
        with self._lock:
            task, _candidate = self._find_candidate(candidate_id)
            if task["task_id"] != task_id:
                raise RepositoryError(f"Candidate {candidate_id!r} does not belong to task {task_id!r}")
            if self._accepted_formalization_exists_locked(candidate_id):
                raise DuplicateAcceptedFormalizationError(
                    f"Candidate {candidate_id!r} has already been accepted"
                )
            review_id = str(_new_uuid())
            accepted_id = str(_new_uuid())
            task.setdefault("human_reviews", []).append(
                {
                    "review_id": review_id,
                    "task_id": task_id,
                    "candidate_id": candidate_id,
                    "reviewer": accepted_by,
                    "decision": "ACCEPTED",
                    "notes": notes,
                }
            )
            task.setdefault("accepted_formalizations", []).append(
                {
                    "accepted_formalization_id": accepted_id,
                    "task_id": task_id,
                    "candidate_id": candidate_id,
                    "accepted_by": accepted_by,
                    "notes": notes,
                }
            )
            if task_status is not None:
                task["status"] = task_status
            return {
                "review_id": review_id,
                "accepted_formalization_id": accepted_id,
                "task_id": task_id,
                "candidate_id": candidate_id,
            }

    def reject_candidate(
        self,
        *,
        task_id: str,
        candidate_id: str,
        rejected_by: str,
        reason: str,
        task_status: str | None = None,
    ) -> JsonDict:
        with self._lock:
            task, _candidate = self._find_candidate(candidate_id)
            if task["task_id"] != task_id:
                raise RepositoryError(f"Candidate {candidate_id!r} does not belong to task {task_id!r}")
            review_id = str(_new_uuid())
            task.setdefault("human_reviews", []).append(
                {
                    "review_id": review_id,
                    "task_id": task_id,
                    "candidate_id": candidate_id,
                    "reviewer": rejected_by,
                    "decision": "REJECTED",
                    "notes": reason,
                }
            )
            if task_status is not None:
                task["status"] = task_status
            return {
                "review_id": review_id,
                "task_id": task_id,
                "candidate_id": candidate_id,
            }

    def get_task(self, task_id: str) -> JsonDict | None:
        with self._lock:
            task = self._tasks.get(task_id)
            return _task_record_for_summary(task) if task is not None else None

    def enqueue_formalize_task(self, task_id: str) -> JsonDict:
        with self._lock:
            self._require_task(task_id)
            existing = self._formalize_queue_jobs.get(task_id)
            if existing is not None:
                return copy.deepcopy(existing)
            now = _utc_now()
            record = {
                "task_id": task_id,
                "state": "QUEUED",
                "attempt_count": 0,
                "locked_by": None,
                "lease_expires_at": None,
                "last_error": {},
                "created_at": now,
                "updated_at": now,
                "started_at": None,
                "finished_at": None,
            }
            self._formalize_queue_jobs[task_id] = record
            return copy.deepcopy(record)

    def count_open_formalize_queue_jobs(self) -> int:
        with self._lock:
            return sum(
                1
                for job in self._formalize_queue_jobs.values()
                if job.get("state") in FORMALIZE_QUEUE_OPEN_STATES
            )

    def claim_next_formalize_queue_job(
        self,
        worker_id: str,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> JsonDict | None:
        resolved_now = _normalize_datetime(now)
        lease_expires_at = resolved_now + timedelta(seconds=lease_seconds)
        with self._lock:
            claimable = [
                job
                for job in self._formalize_queue_jobs.values()
                if _is_claimable_queue_job(job, resolved_now)
            ]
            if not claimable:
                return None
            job = min(claimable, key=lambda item: item["created_at"])
            task = self._require_task(str(job["task_id"]))
            job["state"] = "RUNNING"
            job["attempt_count"] = int(job.get("attempt_count") or 0) + 1
            job["locked_by"] = worker_id
            job["lease_expires_at"] = lease_expires_at
            job["started_at"] = job.get("started_at") or resolved_now
            job["updated_at"] = resolved_now
            job["finished_at"] = None
            task["status"] = "RUNNING"
            return copy.deepcopy(job)

    def complete_formalize_queue_job(self, task_id: str) -> JsonDict | None:
        with self._lock:
            job = self._formalize_queue_jobs.get(task_id)
            if job is None:
                return None
            now = _utc_now()
            job["state"] = "SUCCEEDED"
            job["locked_by"] = None
            job["lease_expires_at"] = None
            job["last_error"] = {}
            job["updated_at"] = now
            job["finished_at"] = now
            return copy.deepcopy(job)

    def refresh_formalize_queue_job_lease(
        self,
        task_id: str,
        worker_id: str,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> JsonDict | None:
        resolved_now = _normalize_datetime(now)
        with self._lock:
            job = self._formalize_queue_jobs.get(task_id)
            if not _is_locked_running_queue_job(job, worker_id):
                return None
            job["lease_expires_at"] = resolved_now + timedelta(seconds=lease_seconds)
            job["updated_at"] = resolved_now
            return copy.deepcopy(job)

    def complete_formalize_queue_job_if_locked(
        self,
        task_id: str,
        worker_id: str,
    ) -> JsonDict | None:
        with self._lock:
            job = self._formalize_queue_jobs.get(task_id)
            if not _is_locked_running_queue_job(job, worker_id):
                return None
            now = _utc_now()
            job["state"] = "SUCCEEDED"
            job["locked_by"] = None
            job["lease_expires_at"] = None
            job["last_error"] = {}
            job["updated_at"] = now
            job["finished_at"] = now
            return copy.deepcopy(job)

    def fail_formalize_queue_job(
        self,
        task_id: str,
        error: Mapping[str, Any],
    ) -> JsonDict | None:
        with self._lock:
            job = self._formalize_queue_jobs.get(task_id)
            if job is None:
                return None
            now = _utc_now()
            job["state"] = "FAILED"
            job["locked_by"] = None
            job["lease_expires_at"] = None
            job["last_error"] = copy.deepcopy(dict(error))
            job["updated_at"] = now
            job["finished_at"] = now
            return copy.deepcopy(job)

    def fail_formalize_queue_job_if_locked(
        self,
        task_id: str,
        worker_id: str,
        error: Mapping[str, Any],
    ) -> JsonDict | None:
        with self._lock:
            job = self._formalize_queue_jobs.get(task_id)
            if not _is_locked_running_queue_job(job, worker_id):
                return None
            now = _utc_now()
            job["state"] = "FAILED"
            job["locked_by"] = None
            job["lease_expires_at"] = None
            job["last_error"] = copy.deepcopy(dict(error))
            job["updated_at"] = now
            job["finished_at"] = now
            return copy.deepcopy(job)

    def summarize_formalize_queue_jobs(
        self,
        now: datetime | None = None,
    ) -> JsonDict:
        resolved_now = _normalize_datetime(now)
        with self._lock:
            return _summarize_queue_job_records(
                self._formalize_queue_jobs.values(),
                resolved_now,
            )

    def requeue_stale_formalize_queue_jobs(
        self,
        *,
        now: datetime | None = None,
        apply: bool = False,
    ) -> JsonDict:
        resolved_now = _normalize_datetime(now)
        with self._lock:
            stale_jobs = [
                job
                for job in self._formalize_queue_jobs.values()
                if _is_stale_running_queue_job(job, resolved_now)
            ]
            stale_task_ids = sorted(str(job["task_id"]) for job in stale_jobs)
            if apply:
                for job in stale_jobs:
                    job["state"] = "QUEUED"
                    job["locked_by"] = None
                    job["lease_expires_at"] = None
                    job["finished_at"] = None
                    job["updated_at"] = resolved_now
                    task = self._tasks.get(str(job["task_id"]))
                    if task is not None and task.get("status") == "RUNNING":
                        task["status"] = "PENDING"
            return {
                "dry_run": not apply,
                "stale_running_count": len(stale_jobs),
                "requeued_count": len(stale_jobs) if apply else 0,
                "stale_task_ids": stale_task_ids,
            }

    def requeue_formalize_queue_job(
        self,
        task_id: str,
        *,
        now: datetime | None = None,
        apply: bool = False,
    ) -> JsonDict:
        resolved_now = _normalize_datetime(now)
        with self._lock:
            job = self._formalize_queue_jobs.get(task_id)
            previous_state = str(job.get("state")) if job is not None else None
            matched = job is not None
            was_running = bool(job is not None and job.get("state") == "RUNNING")
            if apply and was_running:
                job["state"] = "QUEUED"
                job["locked_by"] = None
                job["lease_expires_at"] = None
                job["finished_at"] = None
                job["updated_at"] = resolved_now
                task = self._tasks.get(task_id)
                if task is not None and task.get("status") == "RUNNING":
                    task["status"] = "PENDING"
            return {
                "dry_run": not apply,
                "task_id": task_id,
                "matched": matched,
                "previous_state": previous_state,
                "was_running": was_running,
                "requeued_count": 1 if apply and was_running else 0,
            }

    def _require_task(self, task_id: str) -> JsonDict:
        try:
            return self._tasks[task_id]
        except KeyError as exc:
            raise RepositoryError(f"Formalization task {task_id!r} not found") from exc

    def _find_candidate(self, candidate_id: str) -> tuple[JsonDict, JsonDict]:
        for task in self._tasks.values():
            for candidate in task.get("candidates", []):
                if candidate.get("candidate_id") == candidate_id:
                    return task, candidate
        raise RepositoryError(f"Lean candidate {candidate_id!r} not found")

    def _accepted_formalization_exists_locked(self, candidate_id: str) -> bool:
        for task in self._tasks.values():
            for accepted in task.get("accepted_formalizations", []):
                if accepted.get("candidate_id") == candidate_id:
                    return True
        return False


class SqlAlchemyFormalizationRepository:
    """SQLAlchemy-backed repository for persisted formalization records."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory
        self._queue_claim_lock = Lock()

    def create_task(self, task: Mapping[str, Any]) -> None:
        with self.session_factory() as session:
            model = FormalizationTaskModel(
                id=str(task["task_id"]),
                original_problem=str(task["original_problem"]),
                original_language=task.get("original_language"),
                language_hint=task.get("language_hint"),
                domain_hint=task.get("domain_hint"),
                max_candidates=int(task.get("max_candidates", 5)),
                canonical_english=task.get("canonical_english"),
                domain=task.get("domain"),
                status=str(task["status"]),
                best_candidate_id=task.get("best_candidate_id"),
                errors=list(task.get("errors") or []),
                llm_calls=list(task.get("llm_calls") or []),
                timings=dict(task.get("timings") or {}),
            )
            session.add(model)
            session.commit()

    def update_task(self, task_id: str, updates: Mapping[str, Any]) -> None:
        with self.session_factory() as session:
            task = _require_task_model(session, task_id)
            _apply_task_updates(task, updates)
            session.commit()

    def save_normalized_intent(self, task_id: str, intent: Mapping[str, Any]) -> None:
        record = _intent_record(intent)
        with self.session_factory() as session:
            task = _require_task_model(session, task_id)
            model = session.scalar(
                select(NormalizedIntentModel).where(NormalizedIntentModel.task_id == task_id)
            )
            if model is None:
                model = NormalizedIntentModel(task_id=task_id, claim=str(record["claim"]))
                session.add(model)
            model.domain = record.get("domain")
            model.variables = list(record.get("variables") or [])
            model.assumptions = list(record.get("assumptions") or [])
            model.claim = str(record.get("claim") or "")
            model.formal_choices = list(record.get("formal_choices") or [])
            model.ambiguities = list(record.get("ambiguities") or [])
            model.confidence = record.get("confidence")
            model.raw_intent = dict(record.get("raw_intent") or {})
            model.updated_at = utc_now()
            task.domain = model.domain or task.domain
            task.updated_at = utc_now()
            session.commit()

    def save_retrieved_candidate(
        self,
        task_id: str,
        candidate: Mapping[str, Any],
    ) -> str:
        with self.session_factory() as session:
            _require_task_model(session, task_id)
            model = RetrievedCandidateModel(
                id=str(candidate.get("id") or candidate.get("candidate_id") or _new_uuid()),
                task_id=task_id,
                source=str(candidate["source"]),
                name=candidate.get("name"),
                lean_type=candidate.get("lean_type"),
                import_module=candidate.get("import_module"),
                score=candidate.get("score"),
                why_relevant=candidate.get("why_relevant"),
                raw_result=dict(candidate.get("raw_result") or {}),
            )
            session.add(model)
            session.commit()
            return model.id

    def save_lean_candidate(
        self,
        task_id: str,
        candidate: Mapping[str, Any],
        provenance: Mapping[str, Any] | None = None,
    ) -> str:
        record = _candidate_record(candidate, provenance)
        candidate_id = str(record["candidate_id"])
        with self.session_factory() as session:
            _require_task_model(session, task_id)
            model = session.get(LeanCandidateModel, candidate_id)
            if model is None:
                model = LeanCandidateModel(id=candidate_id, task_id=task_id)
                session.add(model)
            model.theorem_name = str(record["theorem_name"])
            model.lean_code = str(record["lean_code"])
            model.imports = list(record.get("imports") or [])
            model.formalization_notes = list(record.get("formalization_notes") or [])
            model.possible_issues = list(record.get("possible_issues") or [])
            model.confidence = record.get("confidence")
            model.generated_by = record.get("generated_by")
            model.generation_model = record.get("generation_model")
            model.generation_prompt_hash = record.get("generation_prompt_hash")
            model.generation_prompt_version = record.get("generation_prompt_version")
            session.commit()
            return candidate_id

    def save_validation_run(
        self,
        candidate_id: str,
        validation: Mapping[str, Any],
    ) -> str:
        record = _validation_record(validation)
        with self.session_factory() as session:
            candidate = session.get(LeanCandidateModel, candidate_id)
            if candidate is None:
                raise RepositoryError(f"Lean candidate {candidate_id!r} not found")
            model = ValidationRunModel(
                id=str(record["validation_run_id"]),
                candidate_id=candidate_id,
                lean_typecheck_passed=record.get("lean_typecheck_passed"),
                hard_gates_passed=record.get("hard_gates_passed"),
                hidden_assumption_passed=record.get("hidden_assumption_passed"),
                roundtrip_passed=record.get("roundtrip_passed"),
                critic_passed=record.get("critic_passed"),
                small_test_passed=record.get("small_test_passed"),
                retrieval_consistency_passed=record.get("retrieval_consistency_passed"),
                score=record.get("score"),
                normalized_score=record.get("normalized_score"),
                verdict=record.get("verdict"),
                report=dict(record.get("report") or {}),
            )
            session.add(model)
            session.commit()
            return model.id

    def get_candidate(self, candidate_id: str) -> JsonDict | None:
        with self.session_factory() as session:
            candidate = session.scalar(
                select(LeanCandidateModel)
                .where(LeanCandidateModel.id == candidate_id)
                .options(
                    selectinload(LeanCandidateModel.validation_runs),
                    selectinload(LeanCandidateModel.task),
                )
            )
            if candidate is None:
                return None
            record = _candidate_model_to_record(candidate)
            record["task_id"] = candidate.task_id
            record["task_status"] = candidate.task.status if candidate.task is not None else None
            return record

    def get_accepted_formalization_by_candidate_id(
        self,
        candidate_id: str,
    ) -> JsonDict | None:
        with self.session_factory() as session:
            accepted = session.scalar(
                select(AcceptedFormalizationModel).where(
                    AcceptedFormalizationModel.candidate_id == candidate_id
                )
            )
            return (
                _accepted_formalization_model_to_record(accepted)
                if accepted is not None
                else None
            )

    def list_accepted_formalizations(self) -> list[JsonDict]:
        with self.session_factory() as session:
            accepted_rows = session.scalars(
                select(AcceptedFormalizationModel)
                .options(
                    selectinload(AcceptedFormalizationModel.task).selectinload(
                        FormalizationTaskModel.normalized_intent
                    ),
                    selectinload(AcceptedFormalizationModel.candidate),
                )
                .order_by(AcceptedFormalizationModel.accepted_at)
            ).all()
            return [
                _accepted_formalization_model_to_record_with_context(accepted)
                for accepted in accepted_rows
                if accepted.candidate is not None and accepted.task is not None
            ]

    def save_human_review(
        self,
        *,
        task_id: str,
        candidate_id: str | None,
        reviewer: str | None,
        decision: str,
        notes: str | None = None,
    ) -> str:
        with self.session_factory() as session:
            _require_task_model(session, task_id)
            if candidate_id is not None and session.get(LeanCandidateModel, candidate_id) is None:
                raise RepositoryError(f"Lean candidate {candidate_id!r} not found")
            model = HumanReviewModel(
                task_id=task_id,
                candidate_id=candidate_id,
                reviewer=reviewer,
                decision=decision,
                notes=notes,
            )
            session.add(model)
            session.commit()
            return model.id

    def accept_candidate(
        self,
        *,
        task_id: str,
        candidate_id: str,
        accepted_by: str,
        notes: str | None = None,
        task_status: str | None = None,
    ) -> JsonDict:
        with self.session_factory() as session:
            task = _require_task_model(session, task_id)
            candidate = session.get(LeanCandidateModel, candidate_id)
            if candidate is None:
                raise RepositoryError(f"Lean candidate {candidate_id!r} not found")
            if candidate.task_id != task_id:
                raise RepositoryError(f"Candidate {candidate_id!r} does not belong to task {task_id!r}")
            existing = session.scalar(
                select(AcceptedFormalizationModel).where(
                    AcceptedFormalizationModel.candidate_id == candidate_id
                )
            )
            if existing is not None:
                raise DuplicateAcceptedFormalizationError(
                    f"Candidate {candidate_id!r} has already been accepted"
                )
            review = HumanReviewModel(
                task_id=task_id,
                candidate_id=candidate_id,
                reviewer=accepted_by,
                decision="ACCEPTED",
                notes=notes,
            )
            accepted = AcceptedFormalizationModel(
                task_id=task_id,
                candidate_id=candidate_id,
                accepted_by=accepted_by,
                notes=notes,
            )
            session.add(review)
            session.add(accepted)
            if task_status is not None:
                task.status = task_status
                task.updated_at = utc_now()
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise DuplicateAcceptedFormalizationError(
                    f"Candidate {candidate_id!r} has already been accepted"
                ) from exc
            return {
                "review_id": review.id,
                "accepted_formalization_id": accepted.id,
                "task_id": task_id,
                "candidate_id": candidate_id,
            }

    def reject_candidate(
        self,
        *,
        task_id: str,
        candidate_id: str,
        rejected_by: str,
        reason: str,
        task_status: str | None = None,
    ) -> JsonDict:
        with self.session_factory() as session:
            task = _require_task_model(session, task_id)
            candidate = session.get(LeanCandidateModel, candidate_id)
            if candidate is None:
                raise RepositoryError(f"Lean candidate {candidate_id!r} not found")
            if candidate.task_id != task_id:
                raise RepositoryError(f"Candidate {candidate_id!r} does not belong to task {task_id!r}")
            review = HumanReviewModel(
                task_id=task_id,
                candidate_id=candidate_id,
                reviewer=rejected_by,
                decision="REJECTED",
                notes=reason,
            )
            session.add(review)
            if task_status is not None:
                task.status = task_status
                task.updated_at = utc_now()
            session.commit()
            return {
                "review_id": review.id,
                "task_id": task_id,
                "candidate_id": candidate_id,
            }

    def get_task(self, task_id: str) -> JsonDict | None:
        with self.session_factory() as session:
            task = session.scalar(
                select(FormalizationTaskModel)
                .where(FormalizationTaskModel.id == task_id)
                .options(
                    selectinload(FormalizationTaskModel.normalized_intent),
                    selectinload(FormalizationTaskModel.retrieved_candidates),
                    selectinload(FormalizationTaskModel.human_reviews),
                    selectinload(FormalizationTaskModel.candidates).selectinload(
                        LeanCandidateModel.validation_runs
                    ),
                )
            )
            return _task_model_to_record(task) if task is not None else None

    def enqueue_formalize_task(self, task_id: str) -> JsonDict:
        with self.session_factory() as session:
            _require_task_model(session, task_id)
            job = session.get(FormalizeQueueJobModel, task_id)
            if job is None:
                job = FormalizeQueueJobModel(
                    task_id=task_id,
                    state="QUEUED",
                    attempt_count=0,
                    last_error={},
                )
                session.add(job)
                session.commit()
            return _queue_job_model_to_record(job)

    def count_open_formalize_queue_jobs(self) -> int:
        with self.session_factory() as session:
            return len(
                session.scalars(
                    select(FormalizeQueueJobModel.task_id).where(
                        FormalizeQueueJobModel.state.in_(FORMALIZE_QUEUE_OPEN_STATES)
                    )
                ).all()
            )

    def claim_next_formalize_queue_job(
        self,
        worker_id: str,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> JsonDict | None:
        resolved_now = _normalize_datetime(now)
        lease_expires_at = resolved_now + timedelta(seconds=lease_seconds)
        with self._queue_claim_lock:
            with self.session_factory() as session:
                statement = (
                    select(FormalizeQueueJobModel)
                    .where(
                        or_(
                            FormalizeQueueJobModel.state == "QUEUED",
                            and_(
                                FormalizeQueueJobModel.state == "RUNNING",
                                FormalizeQueueJobModel.lease_expires_at.is_not(None),
                                FormalizeQueueJobModel.lease_expires_at <= resolved_now,
                            ),
                        )
                    )
                    .order_by(FormalizeQueueJobModel.created_at)
                    .limit(1)
                )
                bind = session.get_bind()
                if bind is not None and bind.dialect.name == "postgresql":
                    statement = statement.with_for_update(skip_locked=True)
                job = session.scalar(statement)
                if job is None:
                    session.rollback()
                    return None

                task = _require_task_model(session, job.task_id)
                job.state = "RUNNING"
                job.attempt_count = int(job.attempt_count or 0) + 1
                job.locked_by = worker_id
                job.lease_expires_at = lease_expires_at
                job.started_at = job.started_at or resolved_now
                job.finished_at = None
                job.updated_at = resolved_now
                task.status = "RUNNING"
                task.updated_at = resolved_now
                session.commit()
                return _queue_job_model_to_record(job)

    def complete_formalize_queue_job(self, task_id: str) -> JsonDict | None:
        with self.session_factory() as session:
            job = session.get(FormalizeQueueJobModel, task_id)
            if job is None:
                return None
            now = utc_now()
            job.state = "SUCCEEDED"
            job.locked_by = None
            job.lease_expires_at = None
            job.last_error = {}
            job.finished_at = now
            job.updated_at = now
            session.commit()
            return _queue_job_model_to_record(job)

    def refresh_formalize_queue_job_lease(
        self,
        task_id: str,
        worker_id: str,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> JsonDict | None:
        resolved_now = _normalize_datetime(now)
        with self.session_factory() as session:
            job = session.scalar(
                select(FormalizeQueueJobModel).where(
                    FormalizeQueueJobModel.task_id == task_id,
                    FormalizeQueueJobModel.state == "RUNNING",
                    FormalizeQueueJobModel.locked_by == worker_id,
                )
            )
            if job is None:
                session.rollback()
                return None
            job.lease_expires_at = resolved_now + timedelta(seconds=lease_seconds)
            job.updated_at = resolved_now
            session.commit()
            return _queue_job_model_to_record(job)

    def complete_formalize_queue_job_if_locked(
        self,
        task_id: str,
        worker_id: str,
    ) -> JsonDict | None:
        with self.session_factory() as session:
            job = session.scalar(
                select(FormalizeQueueJobModel).where(
                    FormalizeQueueJobModel.task_id == task_id,
                    FormalizeQueueJobModel.state == "RUNNING",
                    FormalizeQueueJobModel.locked_by == worker_id,
                )
            )
            if job is None:
                session.rollback()
                return None
            now = utc_now()
            job.state = "SUCCEEDED"
            job.locked_by = None
            job.lease_expires_at = None
            job.last_error = {}
            job.finished_at = now
            job.updated_at = now
            session.commit()
            return _queue_job_model_to_record(job)

    def fail_formalize_queue_job(
        self,
        task_id: str,
        error: Mapping[str, Any],
    ) -> JsonDict | None:
        with self.session_factory() as session:
            job = session.get(FormalizeQueueJobModel, task_id)
            if job is None:
                return None
            now = utc_now()
            job.state = "FAILED"
            job.locked_by = None
            job.lease_expires_at = None
            job.last_error = copy.deepcopy(dict(error))
            job.finished_at = now
            job.updated_at = now
            session.commit()
            return _queue_job_model_to_record(job)

    def fail_formalize_queue_job_if_locked(
        self,
        task_id: str,
        worker_id: str,
        error: Mapping[str, Any],
    ) -> JsonDict | None:
        with self.session_factory() as session:
            job = session.scalar(
                select(FormalizeQueueJobModel).where(
                    FormalizeQueueJobModel.task_id == task_id,
                    FormalizeQueueJobModel.state == "RUNNING",
                    FormalizeQueueJobModel.locked_by == worker_id,
                )
            )
            if job is None:
                session.rollback()
                return None
            now = utc_now()
            job.state = "FAILED"
            job.locked_by = None
            job.lease_expires_at = None
            job.last_error = copy.deepcopy(dict(error))
            job.finished_at = now
            job.updated_at = now
            session.commit()
            return _queue_job_model_to_record(job)

    def summarize_formalize_queue_jobs(
        self,
        now: datetime | None = None,
    ) -> JsonDict:
        resolved_now = _normalize_datetime(now)
        with self.session_factory() as session:
            jobs = session.scalars(select(FormalizeQueueJobModel)).all()
            return _summarize_queue_job_records(
                (_queue_job_model_to_record(job) for job in jobs),
                resolved_now,
            )

    def requeue_stale_formalize_queue_jobs(
        self,
        *,
        now: datetime | None = None,
        apply: bool = False,
    ) -> JsonDict:
        resolved_now = _normalize_datetime(now)
        with self.session_factory() as session:
            stale_jobs = session.scalars(
                select(FormalizeQueueJobModel)
                .where(
                    FormalizeQueueJobModel.state == "RUNNING",
                    FormalizeQueueJobModel.lease_expires_at.is_not(None),
                    FormalizeQueueJobModel.lease_expires_at <= resolved_now,
                )
                .order_by(FormalizeQueueJobModel.created_at)
            ).all()
            stale_task_ids = sorted(job.task_id for job in stale_jobs)
            if apply:
                for job in stale_jobs:
                    job.state = "QUEUED"
                    job.locked_by = None
                    job.lease_expires_at = None
                    job.finished_at = None
                    job.updated_at = resolved_now
                    task = session.get(FormalizationTaskModel, job.task_id)
                    if task is not None and task.status == "RUNNING":
                        task.status = "PENDING"
                        task.updated_at = resolved_now
                session.commit()
            else:
                session.rollback()
            return {
                "dry_run": not apply,
                "stale_running_count": len(stale_jobs),
                "requeued_count": len(stale_jobs) if apply else 0,
                "stale_task_ids": stale_task_ids,
            }

    def requeue_formalize_queue_job(
        self,
        task_id: str,
        *,
        now: datetime | None = None,
        apply: bool = False,
    ) -> JsonDict:
        resolved_now = _normalize_datetime(now)
        with self.session_factory() as session:
            job = session.get(FormalizeQueueJobModel, task_id)
            previous_state = job.state if job is not None else None
            matched = job is not None
            was_running = bool(job is not None and job.state == "RUNNING")
            if apply and was_running:
                job.state = "QUEUED"
                job.locked_by = None
                job.lease_expires_at = None
                job.finished_at = None
                job.updated_at = resolved_now
                task = session.get(FormalizationTaskModel, task_id)
                if task is not None and task.status == "RUNNING":
                    task.status = "PENDING"
                    task.updated_at = resolved_now
                session.commit()
            else:
                session.rollback()
            return {
                "dry_run": not apply,
                "task_id": task_id,
                "matched": matched,
                "previous_state": previous_state,
                "was_running": was_running,
                "requeued_count": 1 if apply and was_running else 0,
            }


def create_default_repository(database_url: str | None = None) -> SqlAlchemyFormalizationRepository:
    engine = create_database_engine(database_url)
    init_db(engine)
    return SqlAlchemyFormalizationRepository(create_session_factory(engine))


def _require_task_model(session: Session, task_id: str) -> FormalizationTaskModel:
    task = session.get(FormalizationTaskModel, task_id)
    if task is None:
        raise RepositoryError(f"Formalization task {task_id!r} not found")
    return task


def _apply_task_updates(task: FormalizationTaskModel, updates: Mapping[str, Any]) -> None:
    field_names = {
        "original_language",
        "language_hint",
        "domain_hint",
        "max_candidates",
        "canonical_english",
        "domain",
        "status",
        "best_candidate_id",
        "errors",
        "llm_calls",
        "timings",
    }
    for key in field_names:
        if key in updates:
            setattr(task, key, copy.deepcopy(updates[key]))
    task.updated_at = utc_now()


def _base_task_record(task: Mapping[str, Any]) -> JsonDict:
    return {
        "task_id": str(task["task_id"]),
        "status": str(task["status"]),
        "original_problem": str(task["original_problem"]),
        "original_language": task.get("original_language"),
        "language_hint": task.get("language_hint"),
        "domain_hint": task.get("domain_hint"),
        "max_candidates": int(task.get("max_candidates", 5)),
        "canonical_english": task.get("canonical_english"),
        "domain": task.get("domain"),
        "normalized_intent": copy.deepcopy(task.get("normalized_intent")),
        "candidates": copy.deepcopy(list(task.get("candidates") or [])),
        "retrieved_candidates": copy.deepcopy(list(task.get("retrieved_candidates") or [])),
        "best_candidate_id": task.get("best_candidate_id"),
        "lean_check_result": copy.deepcopy(task.get("lean_check_result")),
        "validation_report": copy.deepcopy(task.get("validation_report")),
        "validation_score": task.get("validation_score"),
        "validation_verdict": task.get("validation_verdict"),
        "errors": copy.deepcopy(list(task.get("errors") or [])),
        "llm_calls": copy.deepcopy(list(task.get("llm_calls") or [])),
        "timings": copy.deepcopy(dict(task.get("timings") or {})),
    }


def _intent_record(intent: Mapping[str, Any]) -> JsonDict:
    record = {
        "domain": intent.get("domain"),
        "variables": copy.deepcopy(list(intent.get("variables") or [])),
        "assumptions": copy.deepcopy(list(intent.get("assumptions") or [])),
        "claim": str(intent.get("claim") or ""),
        "formal_choices": copy.deepcopy(list(intent.get("formal_choices") or [])),
        "ambiguities": copy.deepcopy(list(intent.get("ambiguities") or [])),
        "confidence": intent.get("confidence"),
        "raw_intent": copy.deepcopy(dict(intent)),
    }
    for key in ("semantic_ir", "semantic_ir_warnings"):
        if key in intent:
            record[key] = copy.deepcopy(intent[key])
    return record


def _candidate_record(
    candidate: Mapping[str, Any],
    provenance: Mapping[str, Any] | None = None,
) -> JsonDict:
    resolved_provenance = dict(provenance or {})
    return {
        "candidate_id": str(candidate["candidate_id"]),
        "theorem_name": str(candidate["theorem_name"]),
        "lean_code": str(candidate["lean_code"]),
        "imports": copy.deepcopy(list(candidate.get("imports") or [])),
        "formalization_notes": copy.deepcopy(list(candidate.get("formalization_notes") or [])),
        "possible_issues": copy.deepcopy(list(candidate.get("possible_issues") or [])),
        "confidence": candidate.get("confidence"),
        "lean_check_result": copy.deepcopy(candidate.get("lean_check_result")),
        "validation_runs": copy.deepcopy(list(candidate.get("validation_runs") or [])),
        "generated_by": resolved_provenance.get("generated_by"),
        "generation_model": resolved_provenance.get("generation_model"),
        "generation_prompt_hash": resolved_provenance.get("generation_prompt_hash"),
        "generation_prompt_version": resolved_provenance.get("generation_prompt_version"),
        "validation_report": copy.deepcopy(candidate.get("validation_report")),
        "validation_score": candidate.get("validation_score"),
        "validation_verdict": candidate.get("validation_verdict"),
    }


def _validation_record(validation: Mapping[str, Any]) -> JsonDict:
    report = copy.deepcopy(dict(validation.get("report") or {}))
    normalized_score = validation.get("normalized_score")
    if normalized_score is None:
        scoring = report.get("scoring")
        if isinstance(scoring, Mapping):
            normalized_score = scoring.get("normalized_score") or scoring.get("score")
    verdict = _consistent_validation_verdict(validation.get("verdict"), report)
    score = validation.get("score")
    if score is None:
        score = normalized_score
    if _validation_has_failed_hard_gate(validation, report):
        score = 0.0
        normalized_score = 0.0
        verdict = "REJECTED"
    report = _sync_validation_report_scoring(
        report,
        score=score,
        normalized_score=normalized_score,
        verdict=verdict,
    )
    return {
        "validation_run_id": str(validation.get("validation_run_id") or _new_uuid()),
        "candidate_id": validation.get("candidate_id"),
        "lean_typecheck_passed": validation.get("lean_typecheck_passed"),
        "hard_gates_passed": validation.get("hard_gates_passed"),
        "hidden_assumption_passed": validation.get("hidden_assumption_passed"),
        "roundtrip_passed": validation.get("roundtrip_passed"),
        "critic_passed": validation.get("critic_passed"),
        "small_test_passed": validation.get("small_test_passed"),
        "retrieval_consistency_passed": validation.get("retrieval_consistency_passed"),
        "score": score,
        "normalized_score": normalized_score,
        "verdict": verdict,
        "report": report,
    }


def _validation_has_failed_hard_gate(
    validation: Mapping[str, Any],
    report: Mapping[str, Any],
) -> bool:
    if validation.get("lean_typecheck_passed") is False:
        return True
    if validation.get("hard_gates_passed") is False:
        return True
    if validation.get("hidden_assumption_passed") is False:
        return True
    hard_gates = report.get("hard_gates")
    if isinstance(hard_gates, Mapping):
        if hard_gates.get("lean_typecheck_passed") is False:
            return True
        if hard_gates.get("passed") is False:
            return True
    hidden = report.get("hidden_assumption_check")
    if isinstance(hidden, Mapping) and hidden.get("passed") is False:
        return True
    lean_check = report.get("lean_check_result")
    if isinstance(lean_check, Mapping) and lean_check.get("passed") is False:
        return True
    return False


def _consistent_validation_verdict(
    verdict: Any,
    report: Mapping[str, Any],
) -> Any:
    scoring = report.get("scoring")
    if not isinstance(scoring, Mapping):
        return verdict
    scoring_verdict = scoring.get("verdict")
    normalized_score = scoring.get("normalized_score")
    if normalized_score is None:
        normalized_score = scoring.get("score")
    inferred_verdict = _validation_verdict_for_score(normalized_score)
    if (
        verdict == "REJECTED"
        and scoring_verdict in {"HIGH_CONFIDENCE", "HUMAN_REVIEW", "NEEDS_REPAIR"}
        and _report_has_no_blocking_validation_issue(report)
    ):
        return scoring_verdict
    if (
        (verdict == "REJECTED" or (verdict is None and scoring_verdict == "REJECTED"))
        and inferred_verdict in {"HIGH_CONFIDENCE", "HUMAN_REVIEW", "NEEDS_REPAIR"}
        and _report_has_no_blocking_validation_issue(report)
    ):
        return inferred_verdict
    return verdict or scoring_verdict or inferred_verdict


def _report_has_no_blocking_validation_issue(report: Mapping[str, Any]) -> bool:
    policy = report.get("policy_calibration")
    if isinstance(policy, Mapping):
        if policy.get("hard_reject") is True:
            return False
        if policy.get("blocking_semantic_drift") is True:
            return False
    hard_gates = report.get("hard_gates")
    if isinstance(hard_gates, Mapping) and hard_gates.get("passed") is False:
        return False
    hidden = report.get("hidden_assumption_check")
    if isinstance(hidden, Mapping) and hidden.get("passed") is False:
        return False
    primary = report.get("primary_rejection_reason")
    if isinstance(primary, Mapping) and primary.get("severity") == "fail":
        return False
    issues = report.get("issue_taxonomy")
    if isinstance(issues, list):
        for issue in issues:
            if isinstance(issue, Mapping) and issue.get("severity") == "fail":
                return False
    return True


def _task_model_to_record(task: FormalizationTaskModel) -> JsonDict:
    candidates = [_candidate_model_to_record(candidate) for candidate in task.candidates]
    stored_best_candidate = next(
        (candidate for candidate in candidates if candidate["candidate_id"] == task.best_candidate_id),
        None,
    )
    reviewable_candidate = _best_reviewable_candidate_record(candidates)
    best_candidate = (
        stored_best_candidate
        if stored_best_candidate is not None and _candidate_record_is_reviewable(stored_best_candidate)
        else reviewable_candidate
        if reviewable_candidate is not None
        and _candidate_record_is_reviewable(reviewable_candidate)
        else None
    )
    diagnostic_candidate = best_candidate or _best_candidate_record_for_status(candidates)
    if best_candidate is not None:
        best_candidate_id = best_candidate.get("candidate_id")
        lean_check_result = best_candidate.get("lean_check_result")
        validation_report = best_candidate.get("validation_report")
        validation_score = best_candidate.get("validation_score")
        validation_verdict = best_candidate.get("validation_verdict")
    elif diagnostic_candidate is not None:
        best_candidate_id = None
        lean_check_result = diagnostic_candidate.get("lean_check_result")
        validation_report = diagnostic_candidate.get("validation_report")
        validation_score = diagnostic_candidate.get("validation_score")
        validation_verdict = diagnostic_candidate.get("validation_verdict")
    else:
        best_candidate_id = None
        lean_check_result = None
        validation_report = None
        validation_score = None
        validation_verdict = None
    human_reviews = [
        _human_review_model_to_record(review) for review in task.human_reviews
    ]
    status = _summary_status(
        task.status,
        best_candidate=best_candidate,
        human_reviews=human_reviews,
    )
    errors = _summary_errors(task.errors or [], best_candidate=best_candidate)
    return {
        "task_id": task.id,
        "status": status,
        "original_problem": task.original_problem,
        "original_language": task.original_language,
        "language_hint": task.language_hint,
        "domain_hint": task.domain_hint,
        "max_candidates": task.max_candidates,
        "canonical_english": task.canonical_english,
        "domain": task.domain,
        "normalized_intent": (
            _normalized_intent_model_to_record(task.normalized_intent)
            if task.normalized_intent is not None
            else None
        ),
        "retrieved_candidates": [
            _retrieved_candidate_model_to_record(candidate)
            for candidate in task.retrieved_candidates
        ],
        "candidates": candidates,
        "best_candidate_id": best_candidate_id,
        "lean_check_result": lean_check_result,
        "validation_report": validation_report,
        "validation_score": validation_score,
        "validation_verdict": validation_verdict,
        "human_reviews": human_reviews,
        "errors": errors,
        "llm_calls": copy.deepcopy(task.llm_calls or []),
        "timings": copy.deepcopy(task.timings or {}),
        "created_at": _datetime_to_timestamp(task.created_at),
        "updated_at": _datetime_to_timestamp(task.updated_at),
    }


def _task_record_for_summary(task: Mapping[str, Any]) -> JsonDict:
    record = copy.deepcopy(dict(task))
    candidates = [
        _candidate_record_for_summary(candidate)
        for candidate in record.get("candidates") or []
        if isinstance(candidate, Mapping)
    ]
    record["candidates"] = candidates
    stored_best_candidate = next(
        (
            candidate
            for candidate in candidates
            if candidate.get("candidate_id") == record.get("best_candidate_id")
        ),
        None,
    )
    reviewable_candidate = _best_reviewable_candidate_record(candidates)
    best_candidate = (
        stored_best_candidate
        if stored_best_candidate is not None
        and _candidate_record_is_reviewable(stored_best_candidate)
        else reviewable_candidate
        if reviewable_candidate is not None
        and _candidate_record_is_reviewable(reviewable_candidate)
        else None
    )
    diagnostic_candidate = best_candidate or _best_candidate_record_for_status(candidates)
    if best_candidate is not None:
        record["best_candidate_id"] = best_candidate.get("candidate_id")
        record["lean_check_result"] = copy.deepcopy(best_candidate.get("lean_check_result"))
        record["validation_report"] = copy.deepcopy(best_candidate.get("validation_report"))
        record["validation_score"] = best_candidate.get("validation_score")
        record["validation_verdict"] = best_candidate.get("validation_verdict")
    elif diagnostic_candidate is not None:
        record["best_candidate_id"] = None
        record["lean_check_result"] = copy.deepcopy(diagnostic_candidate.get("lean_check_result"))
        record["validation_report"] = copy.deepcopy(diagnostic_candidate.get("validation_report"))
        record["validation_score"] = diagnostic_candidate.get("validation_score")
        record["validation_verdict"] = diagnostic_candidate.get("validation_verdict")
    else:
        record["best_candidate_id"] = None
        record["lean_check_result"] = None
        record["validation_report"] = None
        record["validation_score"] = None
        record["validation_verdict"] = None
    record["status"] = _summary_status(
        record.get("status"),
        best_candidate=best_candidate,
        human_reviews=record.get("human_reviews") or [],
    )
    record["errors"] = _summary_errors(
        record.get("errors") or [],
        best_candidate=best_candidate,
    )
    return record


def _candidate_record_for_summary(candidate: Mapping[str, Any]) -> JsonDict:
    record = copy.deepcopy(dict(candidate))
    runs = [
        _normalize_validation_record_for_summary(run)
        for run in record.get("validation_runs") or []
        if isinstance(run, Mapping)
    ]
    record["validation_runs"] = runs
    latest_run = runs[-1] if runs else None
    if latest_run is not None:
        lean_check_result = latest_run.get("report", {}).get("lean_check_result")
        if lean_check_result is not None:
            record["lean_check_result"] = copy.deepcopy(lean_check_result)
        record["validation_report"] = copy.deepcopy(latest_run.get("report"))
        record["validation_score"] = latest_run.get("normalized_score")
        record["validation_verdict"] = latest_run.get("verdict")
    return record


def _normalized_intent_model_to_record(intent: NormalizedIntentModel) -> JsonDict:
    raw = dict(intent.raw_intent or {})
    if raw:
        record = {
            "domain": intent.domain,
            "variables": copy.deepcopy(intent.variables or []),
            "assumptions": copy.deepcopy(intent.assumptions or []),
            "claim": intent.claim,
            "formal_choices": copy.deepcopy(intent.formal_choices or []),
            "ambiguities": copy.deepcopy(intent.ambiguities or []),
            "confidence": intent.confidence,
            "raw_intent": copy.deepcopy(raw),
        }
        for key in ("semantic_ir", "semantic_ir_warnings"):
            if key in raw:
                record[key] = copy.deepcopy(raw[key])
        return record
    return {
        "domain": intent.domain,
        "variables": copy.deepcopy(intent.variables or []),
        "assumptions": copy.deepcopy(intent.assumptions or []),
        "claim": intent.claim,
        "formal_choices": copy.deepcopy(intent.formal_choices or []),
        "ambiguities": copy.deepcopy(intent.ambiguities or []),
        "confidence": intent.confidence,
    }


def _candidate_model_to_record(candidate: LeanCandidateModel) -> JsonDict:
    ordered_runs = sorted(
        candidate.validation_runs,
        key=lambda run: (run.created_at, run.id),
    )
    validation_runs = [_validation_model_to_record(run) for run in ordered_runs]
    latest_run = validation_runs[-1] if validation_runs else None
    lean_check_result = (
        latest_run.get("report", {}).get("lean_check_result")
        if latest_run is not None
        else None
    )
    validation_report = latest_run.get("report") if latest_run is not None else None
    validation_score = latest_run.get("normalized_score") if latest_run is not None else None
    validation_verdict = latest_run.get("verdict") if latest_run is not None else None
    return {
        "candidate_id": candidate.id,
        "theorem_name": candidate.theorem_name,
        "lean_code": candidate.lean_code,
        "imports": copy.deepcopy(candidate.imports or []),
        "formalization_notes": copy.deepcopy(candidate.formalization_notes or []),
        "possible_issues": copy.deepcopy(candidate.possible_issues or []),
        "confidence": candidate.confidence,
        "lean_check_result": lean_check_result,
        "validation_runs": validation_runs,
        "generated_by": candidate.generated_by,
        "generation_model": candidate.generation_model,
        "generation_prompt_hash": candidate.generation_prompt_hash,
        "generation_prompt_version": candidate.generation_prompt_version,
        "validation_report": validation_report,
        "validation_score": validation_score,
        "validation_verdict": validation_verdict,
    }


def _best_candidate_record_for_status(candidates: Sequence[Mapping[str, Any]]) -> JsonDict | None:
    if not candidates:
        return None
    return dict(max(candidates, key=_candidate_record_quality_key))


def _best_reviewable_candidate_record(
    candidates: Sequence[Mapping[str, Any]],
) -> JsonDict | None:
    reviewable = [candidate for candidate in candidates if _candidate_record_is_reviewable(candidate)]
    if reviewable:
        return dict(max(reviewable, key=_candidate_record_quality_key))
    return None


def _candidate_record_quality_key(candidate: Mapping[str, Any]) -> tuple[float, float, float, float, float]:
    verdict = candidate.get("validation_verdict")
    lean = candidate.get("lean_check_result")
    passed_lean = bool(isinstance(lean, Mapping) and lean.get("passed"))
    reviewable = passed_lean and verdict in {"HUMAN_REVIEW", "HIGH_CONFIDENCE"}
    verdict_rank = {
        "HIGH_CONFIDENCE": 3.0,
        "HUMAN_REVIEW": 2.0,
        "NEEDS_REPAIR": 1.0,
        "REJECTED": 0.0,
    }.get(str(verdict), 0.0)
    try:
        score = float(candidate.get("validation_score") or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    try:
        confidence = float(candidate.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return (
        1.0 if reviewable else 0.0,
        1.0 if passed_lean else 0.0,
        verdict_rank,
        score,
        confidence,
    )


def _candidate_record_is_reviewable(candidate: Mapping[str, Any]) -> bool:
    lean = candidate.get("lean_check_result")
    passed_lean = bool(isinstance(lean, Mapping) and lean.get("passed"))
    return passed_lean and candidate.get("validation_verdict") in {"HUMAN_REVIEW", "HIGH_CONFIDENCE"}


def _retrieved_candidate_model_to_record(candidate: RetrievedCandidateModel) -> JsonDict:
    return {
        "id": candidate.id,
        "retrieved_candidate_id": candidate.id,
        "task_id": candidate.task_id,
        "source": candidate.source,
        "name": candidate.name,
        "lean_type": candidate.lean_type,
        "import_module": candidate.import_module,
        "score": candidate.score,
        "why_relevant": candidate.why_relevant,
        "raw_result": copy.deepcopy(candidate.raw_result or {}),
        "created_at": _datetime_to_timestamp(candidate.created_at),
    }


def _validation_model_to_record(run: ValidationRunModel) -> JsonDict:
    return _normalize_validation_record_for_summary({
        "validation_run_id": run.id,
        "candidate_id": run.candidate_id,
        "lean_typecheck_passed": run.lean_typecheck_passed,
        "hard_gates_passed": run.hard_gates_passed,
        "hidden_assumption_passed": run.hidden_assumption_passed,
        "roundtrip_passed": run.roundtrip_passed,
        "critic_passed": run.critic_passed,
        "small_test_passed": run.small_test_passed,
        "retrieval_consistency_passed": run.retrieval_consistency_passed,
        "score": run.score,
        "normalized_score": run.normalized_score,
        "verdict": run.verdict,
        "report": copy.deepcopy(run.report or {}),
        "created_at": _datetime_to_timestamp(run.created_at),
    })


def _human_review_model_to_record(review: HumanReviewModel) -> JsonDict:
    return {
        "review_id": review.id,
        "task_id": review.task_id,
        "candidate_id": review.candidate_id,
        "reviewer": review.reviewer,
        "decision": review.decision,
        "notes": review.notes,
        "reviewed_at": _datetime_to_timestamp(review.reviewed_at),
    }


def _summary_status(
    status: Any,
    *,
    best_candidate: Mapping[str, Any] | None,
    human_reviews: Sequence[Mapping[str, Any]],
) -> str:
    current = str(status)
    if current in {"HUMAN_ACCEPTED", "PENDING", "RUNNING"}:
        return current
    if any(
        isinstance(review, Mapping)
        and str(review.get("decision")) in {"REJECTED", "ACCEPTED"}
        for review in human_reviews
    ):
        return current
    if (
        best_candidate is not None
        and _candidate_record_is_reviewable(best_candidate)
        and current in {"VALIDATED", "REJECTED"}
    ):
        return "HUMAN_REVIEW"
    return current


def _normalize_validation_record_for_summary(record: Mapping[str, Any]) -> JsonDict:
    normalized = copy.deepcopy(dict(record))
    report = normalized.get("report")
    if not isinstance(report, Mapping):
        return normalized
    if _validation_has_failed_hard_gate(normalized, report):
        normalized["score"] = 0.0
        normalized["normalized_score"] = 0.0
        normalized["verdict"] = "REJECTED"
    else:
        normalized["verdict"] = _consistent_validation_verdict(
            normalized.get("verdict"),
            report,
        )
        if normalized.get("normalized_score") is None:
            scoring = report.get("scoring")
            if isinstance(scoring, Mapping):
                normalized["normalized_score"] = (
                    scoring.get("normalized_score") or scoring.get("score")
                )
        if normalized.get("score") is None:
            normalized["score"] = normalized.get("normalized_score")
    normalized["report"] = _sync_validation_report_scoring(
        report,
        score=normalized.get("score"),
        normalized_score=normalized.get("normalized_score"),
        verdict=normalized.get("verdict"),
    )
    return normalized


def _validation_verdict_for_score(value: Any) -> str | None:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return None
    if score < 0.55:
        return "REJECTED"
    if score < 0.75:
        return "NEEDS_REPAIR"
    if score < 0.88:
        return "HUMAN_REVIEW"
    return "HIGH_CONFIDENCE"


def _summary_errors(
    errors: Sequence[Mapping[str, Any]],
    *,
    best_candidate: Mapping[str, Any] | None,
) -> list[JsonDict]:
    if best_candidate is None or not _candidate_record_is_reviewable(best_candidate):
        return copy.deepcopy(list(errors or []))
    return [
        copy.deepcopy(dict(error))
        for error in errors
        if isinstance(error, Mapping)
        and not _is_candidate_selection_failure_error(error)
    ]


def _is_candidate_selection_failure_error(error: Mapping[str, Any]) -> bool:
    message = str(error.get("message") or "")
    if "No generated Lean candidate passed" not in message:
        return False
    return str(error.get("stage") or "") in {"lean_check", "validation"}


def _sync_validation_report_scoring(
    report: Mapping[str, Any],
    *,
    score: Any,
    normalized_score: Any,
    verdict: Any,
) -> JsonDict:
    synced = copy.deepcopy(dict(report))
    scoring = synced.get("scoring")
    if not isinstance(scoring, Mapping):
        return synced
    scoring_record = dict(scoring)
    if score is not None:
        scoring_record["score"] = score
    if normalized_score is not None:
        scoring_record["normalized_score"] = normalized_score
        breakdown = scoring_record.get("breakdown")
        if isinstance(breakdown, Mapping):
            scoring_record["breakdown"] = {
                **dict(breakdown),
                "normalized_score": normalized_score,
            }
    if verdict is not None:
        scoring_record["verdict"] = verdict
    synced["scoring"] = scoring_record
    return synced


def _accepted_formalization_model_to_record(
    accepted: AcceptedFormalizationModel,
) -> JsonDict:
    return {
        "accepted_formalization_id": accepted.id,
        "task_id": accepted.task_id,
        "candidate_id": accepted.candidate_id,
        "accepted_by": accepted.accepted_by,
        "notes": accepted.notes,
        "accepted_at": _datetime_to_timestamp(accepted.accepted_at),
    }


def _accepted_formalization_model_to_record_with_context(
    accepted: AcceptedFormalizationModel,
) -> JsonDict:
    record = _accepted_formalization_model_to_record(accepted)
    record["task"] = _trusted_task_model_to_record(accepted.task)
    record["candidate"] = _candidate_model_to_record(accepted.candidate)
    record["normalized_intent"] = (
        _normalized_intent_model_to_record(accepted.task.normalized_intent)
        if accepted.task.normalized_intent is not None
        else {}
    )
    return record


def _trusted_task_model_to_record(task: FormalizationTaskModel) -> JsonDict:
    return {
        "task_id": task.id,
        "original_problem": task.original_problem,
        "original_language": task.original_language,
        "language_hint": task.language_hint,
        "domain_hint": task.domain_hint,
        "canonical_english": task.canonical_english,
        "domain": task.domain,
        "status": task.status,
    }


def _trusted_task_record(task: Mapping[str, Any]) -> JsonDict:
    return {
        "task_id": task.get("task_id"),
        "original_problem": task.get("original_problem"),
        "original_language": task.get("original_language"),
        "language_hint": task.get("language_hint"),
        "domain_hint": task.get("domain_hint"),
        "canonical_english": task.get("canonical_english"),
        "domain": task.get("domain"),
        "status": task.get("status"),
    }


def _queue_job_model_to_record(job: FormalizeQueueJobModel) -> JsonDict:
    return {
        "task_id": job.task_id,
        "state": job.state,
        "attempt_count": job.attempt_count,
        "locked_by": job.locked_by,
        "lease_expires_at": job.lease_expires_at,
        "last_error": copy.deepcopy(job.last_error or {}),
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
    }


def _is_claimable_queue_job(job: Mapping[str, Any], now: datetime) -> bool:
    state = job.get("state")
    if state == "QUEUED":
        return True
    if state != "RUNNING":
        return False
    if job.get("lease_expires_at") is None:
        return False
    lease_expires_at = _normalize_datetime(job.get("lease_expires_at"))
    return lease_expires_at <= now


def _is_locked_running_queue_job(
    job: Mapping[str, Any] | None,
    worker_id: str,
) -> bool:
    return bool(
        job is not None
        and job.get("state") == "RUNNING"
        and job.get("locked_by") == worker_id
    )


def _is_stale_running_queue_job(job: Mapping[str, Any], now: datetime) -> bool:
    if job.get("state") != "RUNNING":
        return False
    lease_expires_at = job.get("lease_expires_at")
    if lease_expires_at is None:
        return False
    return _normalize_datetime(lease_expires_at) <= now


def _summarize_queue_job_records(
    jobs: Any,
    now: datetime,
) -> JsonDict:
    job_records = list(jobs)
    counts = {
        "queued_count": 0,
        "running_count": 0,
        "stale_running_count": 0,
        "succeeded_count": 0,
        "failed_count": 0,
    }
    active_jobs: list[JsonDict] = []
    oldest_queued_age_seconds: float | None = None
    queued_position = 0
    for job in sorted(
        job_records,
        key=lambda item: _normalize_datetime(item.get("created_at")),
    ):
        state = str(job.get("state") or "")
        created_at = _normalize_datetime(job.get("created_at"))
        age_seconds = round(max(0.0, (now - created_at).total_seconds()), 3)
        if state == "QUEUED":
            counts["queued_count"] += 1
            queued_position += 1
            if (
                oldest_queued_age_seconds is None
                or age_seconds > oldest_queued_age_seconds
            ):
                oldest_queued_age_seconds = age_seconds
            active_jobs.append(
                _queue_active_job_summary(
                    job,
                    state=state,
                    age_seconds=age_seconds,
                    queue_position=queued_position,
                    stale=False,
                )
            )
        elif state == "RUNNING":
            counts["running_count"] += 1
            is_stale = _is_stale_running_queue_job(job, now)
            if is_stale:
                counts["stale_running_count"] += 1
            active_jobs.append(
                _queue_active_job_summary(
                    job,
                    state=state,
                    age_seconds=age_seconds,
                    queue_position=None,
                    stale=is_stale,
                )
            )
        elif state == "SUCCEEDED":
            counts["succeeded_count"] += 1
        elif state == "FAILED":
            counts["failed_count"] += 1
    return {
        **counts,
        "queued": counts["queued_count"],
        "running": counts["running_count"],
        "stale": counts["stale_running_count"],
        "succeeded": counts["succeeded_count"],
        "failed": counts["failed_count"],
        "active_jobs": active_jobs,
        "oldest_queued_age_seconds": oldest_queued_age_seconds,
    }


def _queue_active_job_summary(
    job: Mapping[str, Any],
    *,
    state: str,
    age_seconds: float,
    queue_position: int | None,
    stale: bool,
) -> JsonDict:
    summary = {
        "task_id": str(job.get("task_id")),
        "state": state,
        "age_seconds": age_seconds,
        "lease_expires_at": job.get("lease_expires_at"),
        "attempt_count": int(job.get("attempt_count") or 0),
        "stale": stale,
    }
    if queue_position is not None:
        summary["queue_position"] = queue_position
    return summary


def _normalize_datetime(value: Any) -> datetime:
    if value is None:
        return _utc_now()
    if not isinstance(value, datetime):
        raise TypeError(f"Expected datetime, got {type(value).__name__}")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _datetime_to_timestamp(value: Any) -> float | None:
    if value is None:
        return None
    return value.timestamp()


def _new_uuid() -> str:
    import uuid

    return str(uuid.uuid4())
