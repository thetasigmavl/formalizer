# Application Layer Agent Guide

This directory contains the backend application. Keep it as a modular monolith
for the current theorem-statement formalizer. Do not split into microservices
before the full pipeline and operator boundaries justify that complexity.

## Responsibility

The application layer connects:

- HTTP API
- pipeline orchestration
- LLM calls
- retrieval
- Lean checking
- validation
- persistence
- background work

## Architecture

Expected structure:

```text
app/
  main.py
  api/
  core/
  llm/
  lean/
  retrieval/
  validation/
  db/
  workers/
```

`app/main.py` should create the FastAPI app, install middleware, attach routers,
and configure startup/shutdown hooks. It should not contain pipeline logic.

## Dependency Direction

Allowed direction:

```text
api -> core -> llm / lean / retrieval / validation / db
workers -> core
```

Avoid reverse imports. For example, `llm` must not import `api`, and `lean` must
not import `workers`.

## Shared Models

Use typed models for all module boundaries. Pydantic models are preferred for
API and pipeline DTOs. SQLAlchemy or SQLModel models belong in `app/db`.

## Error Handling

Errors should include:

- stage name
- user-facing message
- internal diagnostic details
- retryable or not
- related task id or candidate id

Do not return raw Lean or LLM errors directly to the frontend without a concise
summary.

## Observability

Every formalization task should record:

- original problem
- canonical English
- normalized intent
- retrieval results
- generated candidates
- Lean check output
- validation report
- final human decision

The user should be able to inspect why a candidate was accepted, rejected, or
sent to review.
