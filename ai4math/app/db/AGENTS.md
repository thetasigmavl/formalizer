# Database Agent Guide

`app/db` owns persistence models, sessions, migrations, and repository helpers.
Do not put business logic here.

## Database

Use PostgreSQL for the main implementation. Use SQLite only for local throwaway
experiments if needed. Use pgvector for trusted-example similarity search.

## Required Tables

Implement these conceptual tables:

```text
formalization_tasks
normalized_intents
retrieved_candidates
lean_candidates
validation_runs
human_reviews
accepted_formalizations
```

## Trust Separation

Keep trust levels explicit. Suggested values:

```text
trusted
verified_synthetic
raw_synthetic
rejected
```

Only human acceptance can create or update `trusted` records.

## Data to Store

For every task:

- original problem
- language
- canonical English
- domain
- status
- timestamps

For every candidate:

- theorem name
- full Lean code
- imports
- generation model
- prompt hash
- generation timestamp

For validation:

- Lean checker result
- hard gate results
- round-trip result
- critic result
- score
- verdict
- report JSON

## Migration Rules

Use migrations for every schema change. Do not modify the production schema
with ad hoc SQL in application code.

## Repository Rules

Repository functions should be narrow:

- create task
- update status
- save normalized intent
- save retrieved candidates
- save Lean candidate
- save validation run
- accept candidate
- reject candidate

Do not embed LLM, Lean, or validation logic in repository methods.

