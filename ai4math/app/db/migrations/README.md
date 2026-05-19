# Migrations

Phase 4 uses SQLAlchemy `Base.metadata.create_all()` for the local SQLite MVP.
Before production PostgreSQL deployment, replace runtime schema creation with
Alembic migrations and keep each schema change reviewable.

The `sqlite/` directory contains small local-MVP compatibility migrations for
existing SQLite files. They are applied by `init_db()` only for SQLite and are
not a substitute for future Alembic/PostgreSQL migrations.
