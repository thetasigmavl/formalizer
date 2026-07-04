# Migrations

P4A introduces Alembic migrations as the reviewable schema source for the
SQLAlchemy persistence layer.

Alembic migrations live under:

```text
alembic/
```

The initial revision `0001_initial_schema` creates the current seven core
tables used by the formalization pipeline, review API, and trusted retrieval:

```text
formalization_tasks
normalized_intents
retrieved_candidates
lean_candidates
validation_runs
human_reviews
accepted_formalizations
```

The `sqlite/` directory contains small local SQLite compatibility migrations for
existing SQLite files, such as adding `formalization_tasks.timings` to an old
database. They are applied by `init_db()` only for SQLite local/dev files.
They are not a substitute for Alembic migrations and must not be used for
PostgreSQL schema management.

Local SQLite remains the throwaway/default development path. PostgreSQL and
other non-SQLite databases must be migrated with Alembic before application
startup; `init_db()` deliberately does not run `Base.metadata.create_all()` for
those dialects.

Local migration smoke:

```bash
AI4MATH_DATABASE_URL=sqlite:////tmp/ai4math-p4a-migration-smoke.sqlite3 \
  .venv/bin/alembic -c alembic.ini upgrade head

AI4MATH_DATABASE_URL=sqlite:////tmp/ai4math-p4a-migration-smoke.sqlite3 \
  .venv/bin/alembic -c alembic.ini current
```
