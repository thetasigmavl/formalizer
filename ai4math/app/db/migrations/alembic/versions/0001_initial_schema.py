"""Initial AI4Math schema.

Revision ID: 0001_initial_schema
Revises: None
Create Date: 2026-06-09
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    dialect_name = op.get_context().dialect.name
    task_constraints = []
    if dialect_name == "sqlite":
        task_constraints.append(
            sa.ForeignKeyConstraint(
                ["best_candidate_id"],
                ["lean_candidates.id"],
                name="fk_formalization_tasks_best_candidate_id_lean_candidates",
            )
        )

    op.create_table(
        "formalization_tasks",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("original_problem", sa.Text(), nullable=False),
        sa.Column("original_language", sa.String(length=32), nullable=True),
        sa.Column("language_hint", sa.String(length=32), nullable=True),
        sa.Column("domain_hint", sa.String(length=128), nullable=True),
        sa.Column("max_candidates", sa.Integer(), nullable=False),
        sa.Column("canonical_english", sa.Text(), nullable=True),
        sa.Column("domain", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=64), nullable=False),
        sa.Column("best_candidate_id", sa.String(length=36), nullable=True),
        sa.Column("errors", sa.JSON(), nullable=False),
        sa.Column("llm_calls", sa.JSON(), nullable=False),
        sa.Column("timings", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        *task_constraints,
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "lean_candidates",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("theorem_name", sa.String(length=512), nullable=False),
        sa.Column("lean_code", sa.Text(), nullable=False),
        sa.Column("imports", sa.JSON(), nullable=False),
        sa.Column("formalization_notes", sa.JSON(), nullable=False),
        sa.Column("possible_issues", sa.JSON(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("generated_by", sa.String(length=128), nullable=True),
        sa.Column("generation_model", sa.String(length=256), nullable=True),
        sa.Column("generation_prompt_hash", sa.String(length=128), nullable=True),
        sa.Column("generation_prompt_version", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["formalization_tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_lean_candidates_task_id",
        "lean_candidates",
        ["task_id"],
        unique=False,
    )

    if dialect_name != "sqlite":
        op.create_foreign_key(
            "fk_formalization_tasks_best_candidate_id_lean_candidates",
            "formalization_tasks",
            "lean_candidates",
            ["best_candidate_id"],
            ["id"],
        )

    op.create_table(
        "normalized_intents",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("domain", sa.String(length=128), nullable=True),
        sa.Column("variables", sa.JSON(), nullable=False),
        sa.Column("assumptions", sa.JSON(), nullable=False),
        sa.Column("claim", sa.Text(), nullable=False),
        sa.Column("formal_choices", sa.JSON(), nullable=False),
        sa.Column("ambiguities", sa.JSON(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("raw_intent", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["formalization_tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_normalized_intents_task_id",
        "normalized_intents",
        ["task_id"],
        unique=True,
    )

    op.create_table(
        "retrieved_candidates",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("source", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=512), nullable=True),
        sa.Column("lean_type", sa.Text(), nullable=True),
        sa.Column("import_module", sa.String(length=512), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("why_relevant", sa.Text(), nullable=True),
        sa.Column("raw_result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["formalization_tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_retrieved_candidates_task_id",
        "retrieved_candidates",
        ["task_id"],
        unique=False,
    )

    op.create_table(
        "validation_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("candidate_id", sa.String(length=36), nullable=False),
        sa.Column("lean_typecheck_passed", sa.Boolean(), nullable=True),
        sa.Column("hard_gates_passed", sa.Boolean(), nullable=True),
        sa.Column("hidden_assumption_passed", sa.Boolean(), nullable=True),
        sa.Column("roundtrip_passed", sa.Boolean(), nullable=True),
        sa.Column("critic_passed", sa.Boolean(), nullable=True),
        sa.Column("small_test_passed", sa.Boolean(), nullable=True),
        sa.Column("retrieval_consistency_passed", sa.Boolean(), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("normalized_score", sa.Float(), nullable=True),
        sa.Column("verdict", sa.String(length=128), nullable=True),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["candidate_id"], ["lean_candidates.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_validation_runs_candidate_id",
        "validation_runs",
        ["candidate_id"],
        unique=False,
    )

    op.create_table(
        "human_reviews",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("candidate_id", sa.String(length=36), nullable=True),
        sa.Column("reviewer", sa.String(length=256), nullable=True),
        sa.Column("decision", sa.String(length=64), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["candidate_id"], ["lean_candidates.id"]),
        sa.ForeignKeyConstraint(["task_id"], ["formalization_tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_human_reviews_candidate_id",
        "human_reviews",
        ["candidate_id"],
        unique=False,
    )
    op.create_index(
        "ix_human_reviews_task_id",
        "human_reviews",
        ["task_id"],
        unique=False,
    )

    op.create_table(
        "accepted_formalizations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("candidate_id", sa.String(length=36), nullable=False),
        sa.Column("accepted_by", sa.String(length=256), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["candidate_id"], ["lean_candidates.id"]),
        sa.ForeignKeyConstraint(["task_id"], ["formalization_tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_accepted_formalizations_candidate_id",
        "accepted_formalizations",
        ["candidate_id"],
        unique=True,
    )
    op.create_index(
        "ix_accepted_formalizations_task_id",
        "accepted_formalizations",
        ["task_id"],
        unique=False,
    )


def downgrade() -> None:
    dialect_name = op.get_context().dialect.name

    op.drop_index(
        "ix_accepted_formalizations_task_id",
        table_name="accepted_formalizations",
    )
    op.drop_index(
        "ix_accepted_formalizations_candidate_id",
        table_name="accepted_formalizations",
    )
    op.drop_table("accepted_formalizations")

    op.drop_index("ix_human_reviews_task_id", table_name="human_reviews")
    op.drop_index("ix_human_reviews_candidate_id", table_name="human_reviews")
    op.drop_table("human_reviews")

    op.drop_index("ix_validation_runs_candidate_id", table_name="validation_runs")
    op.drop_table("validation_runs")

    op.drop_index("ix_retrieved_candidates_task_id", table_name="retrieved_candidates")
    op.drop_table("retrieved_candidates")

    op.drop_index("ix_normalized_intents_task_id", table_name="normalized_intents")
    op.drop_table("normalized_intents")

    if dialect_name != "sqlite":
        op.drop_constraint(
            "fk_formalization_tasks_best_candidate_id_lean_candidates",
            "formalization_tasks",
            type_="foreignkey",
        )

    op.drop_index("ix_lean_candidates_task_id", table_name="lean_candidates")
    op.drop_table("lean_candidates")
    op.drop_table("formalization_tasks")
