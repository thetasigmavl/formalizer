# Workers Agent Guide

`app/workers` owns background execution for long-running tasks such as LLM calls,
Lean checking, validation, benchmark runs, and backtranslation data generation.

## Current Queue Model

The current system uses a durable database-backed formalize queue for
asynchronous `/formalize` work. Redis/Celery/RQ-style distributed workers
remain future work for multi-machine deployments.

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
