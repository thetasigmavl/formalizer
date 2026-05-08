# API Agent Guide

The API exposes the formalization workflow and human review actions. Keep route
handlers thin. They should validate requests, call services in `app/core`, and
return typed responses.

## Required Routes

Implement these first:

```text
POST /formalize
GET  /formalize/{task_id}
GET  /candidates/{candidate_id}
POST /review/{candidate_id}/accept
POST /review/{candidate_id}/reject
```

Optional later routes:

```text
GET  /review/queue
GET  /tasks
POST /benchmarks/run
GET  /metrics
```

## POST /formalize

Request shape:

```json
{
  "problem": "The sum of the first n odd numbers is n squared.",
  "domain_hint": "number_theory",
  "language_hint": "en",
  "max_candidates": 5
}
```

Response shape:

```json
{
  "task_id": "uuid",
  "status": "CREATED"
}
```

The route may run synchronously only in a small local prototype. Prefer creating
a task and running the pipeline in the background.

## GET /formalize/{task_id}

Return the full task status, best candidate, and validation summary. Include
enough data for the review UI:

- original problem
- canonical English
- normalized intent
- best Lean code
- validation score
- validation warnings
- all candidate ids

## Review Routes

Human acceptance is the only operation that promotes a candidate into the
trusted database.

Accept request:

```json
{
  "accepted_by": "reviewer-id",
  "notes": "Matches the intended zero-based interpretation."
}
```

Reject request:

```json
{
  "rejected_by": "reviewer-id",
  "reason": "Uses range (n+1), changing the statement."
}
```

## API Rules

- Do not expose provider secrets or raw environment details.
- Do not let clients directly mark data as trusted without a review route.
- Do not accept arbitrary Lean code into the trusted DB without validation and
  human review.
- Always return stable ids for tasks, candidates, and validation runs.

