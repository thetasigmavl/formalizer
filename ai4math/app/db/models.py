"""SQLAlchemy ORM models for persisted formalization data."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy import JSON as SAJSON
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _new_uuid() -> str:
    return str(uuid.uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class FormalizationTaskModel(Base):
    __tablename__ = "formalization_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    original_problem: Mapped[str] = mapped_column(Text, nullable=False)
    original_language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    language_hint: Mapped[str | None] = mapped_column(String(32), nullable=True)
    domain_hint: Mapped[str | None] = mapped_column(String(128), nullable=True)
    max_candidates: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    canonical_english: Mapped[str | None] = mapped_column(Text, nullable=True)
    domain: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(64), nullable=False)
    best_candidate_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("lean_candidates.id"),
        nullable=True,
    )
    errors: Mapped[list[dict[str, Any]]] = mapped_column(
        SAJSON,
        nullable=False,
        default=list,
    )
    llm_calls: Mapped[list[dict[str, Any]]] = mapped_column(
        SAJSON,
        nullable=False,
        default=list,
    )
    timings: Mapped[dict[str, Any]] = mapped_column(
        SAJSON,
        nullable=False,
        default=dict,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    normalized_intent: Mapped["NormalizedIntentModel | None"] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        uselist=False,
        foreign_keys="NormalizedIntentModel.task_id",
    )
    candidates: Mapped[list["LeanCandidateModel"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        foreign_keys="LeanCandidateModel.task_id",
        order_by="LeanCandidateModel.created_at",
    )
    best_candidate: Mapped["LeanCandidateModel | None"] = relationship(
        foreign_keys=[best_candidate_id],
        post_update=True,
    )
    human_reviews: Mapped[list["HumanReviewModel"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        foreign_keys="HumanReviewModel.task_id",
    )
    retrieved_candidates: Mapped[list["RetrievedCandidateModel"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        foreign_keys="RetrievedCandidateModel.task_id",
        order_by="RetrievedCandidateModel.created_at",
    )
    queue_job: Mapped["FormalizeQueueJobModel | None"] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        uselist=False,
        foreign_keys="FormalizeQueueJobModel.task_id",
    )


class FormalizeQueueJobModel(Base):
    __tablename__ = "formalize_queue_jobs"
    __table_args__ = (
        Index("ix_formalize_queue_jobs_state_lease", "state", "lease_expires_at"),
        Index("ix_formalize_queue_jobs_locked_by_task", "locked_by", "task_id"),
    )

    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("formalization_tasks.id"),
        primary_key=True,
    )
    state: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_by: Mapped[str | None] = mapped_column(String(256), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
    )
    last_error: Mapped[dict[str, Any]] = mapped_column(
        SAJSON,
        nullable=False,
        default=dict,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    task: Mapped[FormalizationTaskModel] = relationship(
        back_populates="queue_job",
        foreign_keys=[task_id],
    )


class NormalizedIntentModel(Base):
    __tablename__ = "normalized_intents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("formalization_tasks.id"),
        nullable=False,
        unique=True,
        index=True,
    )
    domain: Mapped[str | None] = mapped_column(String(128), nullable=True)
    variables: Mapped[list[dict[str, Any]]] = mapped_column(SAJSON, nullable=False, default=list)
    assumptions: Mapped[list[Any]] = mapped_column(SAJSON, nullable=False, default=list)
    claim: Mapped[str] = mapped_column(Text, nullable=False)
    formal_choices: Mapped[list[Any]] = mapped_column(SAJSON, nullable=False, default=list)
    ambiguities: Mapped[list[Any]] = mapped_column(SAJSON, nullable=False, default=list)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    raw_intent: Mapped[dict[str, Any]] = mapped_column(SAJSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    task: Mapped[FormalizationTaskModel] = relationship(
        back_populates="normalized_intent",
        foreign_keys=[task_id],
    )


class RetrievedCandidateModel(Base):
    __tablename__ = "retrieved_candidates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("formalization_tasks.id"),
        nullable=False,
        index=True,
    )
    source: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    lean_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    import_module: Mapped[str | None] = mapped_column(String(512), nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    why_relevant: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_result: Mapped[dict[str, Any]] = mapped_column(SAJSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    task: Mapped[FormalizationTaskModel] = relationship(
        back_populates="retrieved_candidates",
        foreign_keys=[task_id],
    )


class LeanCandidateModel(Base):
    __tablename__ = "lean_candidates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("formalization_tasks.id"),
        nullable=False,
        index=True,
    )
    theorem_name: Mapped[str] = mapped_column(String(512), nullable=False)
    lean_code: Mapped[str] = mapped_column(Text, nullable=False)
    imports: Mapped[list[Any]] = mapped_column(SAJSON, nullable=False, default=list)
    formalization_notes: Mapped[list[Any]] = mapped_column(SAJSON, nullable=False, default=list)
    possible_issues: Mapped[list[Any]] = mapped_column(SAJSON, nullable=False, default=list)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    generated_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    generation_model: Mapped[str | None] = mapped_column(String(256), nullable=True)
    generation_prompt_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    generation_prompt_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    task: Mapped[FormalizationTaskModel] = relationship(
        back_populates="candidates",
        foreign_keys=[task_id],
    )
    validation_runs: Mapped[list["ValidationRunModel"]] = relationship(
        back_populates="candidate",
        cascade="all, delete-orphan",
        foreign_keys="ValidationRunModel.candidate_id",
        order_by="ValidationRunModel.created_at",
    )


class ValidationRunModel(Base):
    __tablename__ = "validation_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    candidate_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("lean_candidates.id"),
        nullable=False,
        index=True,
    )
    lean_typecheck_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    hard_gates_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    hidden_assumption_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    roundtrip_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    critic_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    small_test_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    retrieval_consistency_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    normalized_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    verdict: Mapped[str | None] = mapped_column(String(128), nullable=True)
    report: Mapped[dict[str, Any]] = mapped_column(SAJSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    candidate: Mapped[LeanCandidateModel] = relationship(
        back_populates="validation_runs",
        foreign_keys=[candidate_id],
    )


class HumanReviewModel(Base):
    __tablename__ = "human_reviews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("formalization_tasks.id"),
        nullable=False,
        index=True,
    )
    candidate_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("lean_candidates.id"),
        nullable=True,
        index=True,
    )
    reviewer: Mapped[str | None] = mapped_column(String(256), nullable=True)
    decision: Mapped[str] = mapped_column(String(64), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    task: Mapped[FormalizationTaskModel] = relationship(
        back_populates="human_reviews",
        foreign_keys=[task_id],
    )
    candidate: Mapped[LeanCandidateModel | None] = relationship(foreign_keys=[candidate_id])


class AcceptedFormalizationModel(Base):
    __tablename__ = "accepted_formalizations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("formalization_tasks.id"),
        nullable=False,
        index=True,
    )
    candidate_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("lean_candidates.id"),
        nullable=False,
        unique=True,
        index=True,
    )
    accepted_by: Mapped[str] = mapped_column(String(256), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    task: Mapped[FormalizationTaskModel] = relationship(foreign_keys=[task_id])
    candidate: Mapped[LeanCandidateModel] = relationship(foreign_keys=[candidate_id])
