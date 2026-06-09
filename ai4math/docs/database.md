# Database Design

## Purpose

The database stores tasks, normalized intent, retrieval evidence, Lean
candidates, validation reports, human decisions, and trusted formalizations.

The schema must make failures reproducible and keep trusted data separate from
unreviewed generated data.

## Entity Relationship Diagram

```mermaid
erDiagram
    FORMALIZATION_TASKS ||--|| NORMALIZED_INTENTS : has
    FORMALIZATION_TASKS ||--o{ RETRIEVED_CANDIDATES : retrieves
    FORMALIZATION_TASKS ||--o{ LEAN_CANDIDATES : generates
    LEAN_CANDIDATES ||--o{ VALIDATION_RUNS : validates
    LEAN_CANDIDATES ||--o| ACCEPTED_FORMALIZATIONS : accepted_as
    FORMALIZATION_TASKS ||--o{ HUMAN_REVIEWS : reviewed_by

    FORMALIZATION_TASKS {
        uuid id
        text original_problem
        text original_language
        text canonical_english
        text domain
        text status
        timestamp created_at
        timestamp updated_at
    }

    NORMALIZED_INTENTS {
        uuid id
        uuid task_id
        jsonb variables
        jsonb assumptions
        text claim
        jsonb formal_choices
        jsonb ambiguities
        float confidence
    }

    RETRIEVED_CANDIDATES {
        uuid id
        uuid task_id
        text source
        text name
        text lean_type
        text import_module
        float score
        text why_relevant
        jsonb raw_result
    }

    LEAN_CANDIDATES {
        uuid id
        uuid task_id
        text theorem_name
        text lean_code
        jsonb imports
        text generated_by
        text generation_prompt_hash
        timestamp created_at
    }

    VALIDATION_RUNS {
        uuid id
        uuid candidate_id
        boolean lean_typecheck_passed
        boolean hidden_assumption_passed
        boolean roundtrip_passed
        boolean critic_passed
        boolean small_test_passed
        boolean retrieval_consistency_passed
        float score
        text verdict
        jsonb report
        timestamp created_at
    }

    HUMAN_REVIEWS {
        uuid id
        uuid task_id
        uuid candidate_id
        text reviewer
        text decision
        text notes
        timestamp reviewed_at
    }

    ACCEPTED_FORMALIZATIONS {
        uuid id
        uuid task_id
        uuid candidate_id
        text accepted_by
        timestamp accepted_at
        text notes
    }
```

## Table Contracts

### formalization_tasks

One row per user request.

Required fields:

- `id`
- `original_problem`
- `original_language`
- `canonical_english`
- `domain`
- `status`
- timestamps

### normalized_intents

One structured representation of the mathematical intent.

Store JSON for:

- variables
- assumptions
- formal choices
- ambiguities

### retrieved_candidates

Evidence from local or external retrieval.

Possible sources:

```text
trusted_db
verified_synthetic
leansearch
loogle
mathlib_local
```

### lean_candidates

Generated theorem candidates. Store full Lean code and generation provenance.

Required provenance:

- model name
- provider
- prompt hash
- creation time

### validation_runs

Each candidate can have multiple validation runs. This allows prompt and
validator revisions without losing history.

### human_reviews

Store accept or reject decisions and reviewer notes.

### accepted_formalizations

This is the trusted layer. Only human acceptance may insert here.

## Trust Levels

If a generic trust field is used, valid values are:

```text
trusted
verified_synthetic
raw_synthetic
rejected
```

Do not use `verified_synthetic` as if it were trusted.

## Migration Rules

- Use migrations for all schema changes.
- Keep schema changes reviewable.
- Do not create tables implicitly at runtime in production code.
- Store JSON reports, but keep ids, statuses, scores, and timestamps as
  queryable columns.

## P4A Alembic Foundation

P4A adds an Alembic migration foundation for the existing SQLAlchemy models
without switching the live deployment database. The migration script location
is:

```text
app/db/migrations/alembic
```

The initial revision is:

```text
0001_initial_schema
```

It creates the current persistence schema:

- `formalization_tasks`, including `errors`, `llm_calls`, and `timings`
- `normalized_intents`
- `retrieved_candidates`
- `lean_candidates`, including generated `imports`
- `validation_runs`, including `report`
- `human_reviews`
- `accepted_formalizations`, with a unique `candidate_id` index

The schema remains intentionally compatible with the existing ORM shape:
identifiers are still `String(36)` UUID strings, and JSON columns use
SQLAlchemy `JSON` so SQLite migration smoke tests and future PostgreSQL
migrations share one base. PostgreSQL-specific JSONB/pgvector optimization is
future work.

Application startup must not silently mutate a PostgreSQL schema with
`Base.metadata.create_all()`. The `init_db(engine)` helper is reserved for
SQLite local/dev files: it creates missing tables and applies the small
SQLite compatibility migration for older MVP files. PostgreSQL operators must
run Alembic before starting application traffic.

Local migration smoke can run without a PostgreSQL service:

```bash
AI4MATH_DATABASE_URL=sqlite:////tmp/ai4math-p4a-migration-smoke.sqlite3 \
  .venv/bin/alembic -c alembic.ini upgrade head

AI4MATH_DATABASE_URL=sqlite:////tmp/ai4math-p4a-migration-smoke.sqlite3 \
  .venv/bin/alembic -c alembic.ini current
```

For PostgreSQL, use an operator-provided non-secret
`AI4MATH_DATABASE_URL=postgresql+psycopg://...` and run the same Alembic
`upgrade head` command before application startup. Do not use ad hoc schema
changes.

## Vector Search

Use pgvector over trusted examples first.

Suggested embedding inputs:

```text
canonical English
normalized claim
domain
formal choices
```

Do not embed raw Lean code alone for natural-language retrieval.
