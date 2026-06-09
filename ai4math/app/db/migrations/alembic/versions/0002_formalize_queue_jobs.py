"""Add durable formalize queue jobs.

Revision ID: 0002_formalize_queue_jobs
Revises: 0001_initial_schema
Create Date: 2026-06-09
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0002_formalize_queue_jobs"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "formalize_queue_jobs",
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("locked_by", sa.String(length=256), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["task_id"], ["formalization_tasks.id"]),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.create_index(
        "ix_formalize_queue_jobs_state",
        "formalize_queue_jobs",
        ["state"],
        unique=False,
    )
    op.create_index(
        "ix_formalize_queue_jobs_lease_expires_at",
        "formalize_queue_jobs",
        ["lease_expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_formalize_queue_jobs_state_lease",
        "formalize_queue_jobs",
        ["state", "lease_expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_formalize_queue_jobs_locked_by_task",
        "formalize_queue_jobs",
        ["locked_by", "task_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_formalize_queue_jobs_locked_by_task",
        table_name="formalize_queue_jobs",
    )
    op.drop_index(
        "ix_formalize_queue_jobs_state_lease",
        table_name="formalize_queue_jobs",
    )
    op.drop_index(
        "ix_formalize_queue_jobs_lease_expires_at",
        table_name="formalize_queue_jobs",
    )
    op.drop_index(
        "ix_formalize_queue_jobs_state",
        table_name="formalize_queue_jobs",
    )
    op.drop_table("formalize_queue_jobs")
