# Workers Agent Guide

`app/workers` owns background execution for long-running tasks such as LLM calls,
Lean checking, validation, benchmark runs, and backtranslation data generation.

## MVP

For the first prototype, FastAPI background tasks are acceptable. Once the
pipeline is stable, move to a durable queue such as Celery, RQ, or Dramatiq.

## Worker Responsibilities

- Run formalization pipelines asynchronously.
- Retry transient LLM or retrieval failures.
- Run benchmark batches.
- Run backtranslation jobs after the trusted database exists.

## Retry Rules

Retry only transient failures:

- network timeout
- external search timeout
- provider rate limit
- temporary database connection failure

Do not blindly retry deterministic failures:

- Lean syntax error
- semantic drift
- hidden assumption failure
- malformed user theorem that needs clarification

## Idempotency

Workers must be idempotent by task id and stage. If a task already has a saved
output for a completed stage, do not duplicate rows unless this is an explicit
rerun with a new attempt id.

## Logging

Each worker run should record:

- task id
- stage
- attempt number
- started at
- finished at
- failure category if any

