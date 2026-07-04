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
    FORMALIZATION_TASKS ||--o| FORMALIZE_QUEUE_JOBS : queued_as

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

    FORMALIZE_QUEUE_JOBS {
        uuid task_id
        text state
        int attempt_count
        text locked_by
        timestamp lease_expires_at
        jsonb last_error
        timestamp created_at
        timestamp updated_at
        timestamp started_at
        timestamp finished_at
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

### formalize_queue_jobs

One durable async `/formalize` queue job per task. `task_id` is both the
primary key and a foreign key to `formalization_tasks.id`, so enqueue is
idempotent and duplicate jobs cannot be created for the same task.

Valid lifecycle states:

```text
QUEUED
RUNNING
SUCCEEDED
FAILED
```

Workers claim the oldest `QUEUED` job or a `RUNNING` job whose
`lease_expires_at` has passed. Claiming sets `state=RUNNING`, increments
`attempt_count`, writes `locked_by`, refreshes `lease_expires_at`, sets
`started_at` if needed, and updates the task status to `RUNNING`. Successful
pipeline completion sets `state=SUCCEEDED`, clears the lease, and sets
`finished_at`. Worker exceptions use the existing task failure semantics
(`REJECTED` with a structured worker error) and set the queue job to `FAILED`
with `last_error`.

P4F keeps this schema and tightens the lifecycle contract. Running workers
refresh `lease_expires_at` on a heartbeat interval configured by
`AI4MATH_FORMALIZE_QUEUE_LEASE_HEARTBEAT_SECONDS`, which defaults to the
smaller of 60 seconds and one third of the lease. Heartbeat refresh, successful
completion, and failure are owner-guarded: the repository updates the row only
when `state=RUNNING` and `locked_by` matches the current worker id. A worker
that lost ownership gets no-op `None` results and must not mark another
worker's reclaimed job terminal.

The internal queue admin helper uses repository methods only; it does not add
runtime schema mutation or public API routes. It can summarize counts and
identify active jobs with non-sensitive fields: `task_id`, `state`,
`age_seconds`, `lease_expires_at`, and `attempt_count`. Stale recovery is
dry-run unless explicitly applied, and applied recovery only changes expired
`RUNNING` jobs back to `QUEUED` while clearing `locked_by` and
`lease_expires_at`. Operators can also dry-run or apply recovery for one
specified `RUNNING` job with `recover-running --task-id ...`; this is still an
internal CLI helper, not a public route.

Shutdown does not mark a `RUNNING` job terminal. If a process exits while work
is in flight, a later worker may reclaim it after the lease expires.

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

## P4B Durable Formalize Queue

P4B adds the Alembic revision:

```text
0002_formalize_queue_jobs
```

It creates `formalize_queue_jobs` with `task_id` as the primary key and foreign
key to `formalization_tasks.id`, plus indexes for `state`,
`lease_expires_at`, `(state, lease_expires_at)`, and `(locked_by, task_id)`.
The table is SQLite-compatible for local tests and PostgreSQL-ready for future
deployment. Redis is now available only for P4C request rate limiting; Redis
formalize queues and multi-machine queue coordination are still deferred.

Application startup must not silently mutate a PostgreSQL schema with
`Base.metadata.create_all()`. The `init_db(engine)` helper is reserved for
SQLite local/dev files: it creates missing tables and applies the small
SQLite compatibility migration for older local files. PostgreSQL operators must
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

## P4E Deployment Preflight Smoke

P4E adds an offline preflight helper:

```bash
bash deploy/p4_preflight.example.sh
```

The database part of the preflight creates a temporary SQLite database, runs
Alembic `upgrade head`, verifies the core tables including
`formalize_queue_jobs`, imports the internal queue admin helper, checks queue
configuration including heartbeat wiring, and checks that current/head
revisions resolve. It does not touch the configured production database, does
not read `.env.local`, does not read or create `.env.production`, and does not
replace the real PostgreSQL rule above: PostgreSQL deployments must still run
Alembic `upgrade head` against the operator-provided production database
before traffic.

## P4G Operator Diagnostics And Restore Readiness

P4G adds an operator-only local diagnostics helper:

```bash
python -m app.core.operator_diagnostics
```

and the wrapper:

```bash
bash deploy/operator_diagnostics.example.sh
```

This is not a database migration, not application startup behavior, and not a
public HTTP endpoint. The helper reads schema and queue state only. It reports
safe JSON summaries for database kind, DB connectivity/schema smoke, Alembic
heads/current, queue counts including stale `RUNNING` jobs, rate-limit config
state, observability config state, and redaction sanity. It must not print full
database URLs, provider keys, product API keys, Redis URLs, prompts, provider
responses, or user problem text.

The optional SQLite restore-readiness check accepts only an explicit backup
file path. It copies that file into a temporary directory, runs SQLite
`integrity_check` through the `sqlite3` CLI or Python fallback, and validates
Alembic current or the core table schema on the copy. It does not restore into
the active database and does not overwrite production data. Existing
operator/VPS backup jobs remain responsible for creating backups; P4G only
checks that a selected backup is readable and suitable for a future restore
rehearsal.

## Future Vector Search

pgvector and embedding-based retrieval are deferred. If implemented later,
they should rank only human-accepted examples from `accepted_formalizations`;
raw synthetic or merely auto-validated data must not become trusted vector
ground truth.

Suggested embedding inputs:

```text
canonical English
normalized claim
domain
formal choices
```

Do not embed raw Lean code alone for natural-language retrieval.
