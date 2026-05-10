# Migrations

Phase 4 uses SQLAlchemy `Base.metadata.create_all()` for the local SQLite MVP.
Before production PostgreSQL deployment, replace runtime schema creation with
Alembic migrations and keep each schema change reviewable.

