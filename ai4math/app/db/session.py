"""SQLAlchemy engine and session helpers."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import load_settings
from app.db.models import Base


SQLITE_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations" / "sqlite"


def create_database_engine(database_url: str | None = None) -> Engine:
    resolved_url = database_url or load_settings().database_url
    connect_args = {"check_same_thread": False} if resolved_url.startswith("sqlite") else {}
    return create_engine(resolved_url, connect_args=connect_args, future=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )


def init_db(engine: Engine) -> None:
    """Initialize local SQLite schema.

    SQLite remains the local throwaway/MVP path and keeps compatibility
    migrations for existing files. Non-SQLite databases must be prepared with
    Alembic migrations instead of application startup schema mutation.
    """

    if not should_use_sqlite_auto_create(engine):
        return

    Base.metadata.create_all(engine)
    _apply_sqlite_migrations(engine)


def should_use_sqlite_auto_create(engine: Engine) -> bool:
    """Return whether init_db may create/update schema for this engine."""

    return engine.dialect.name == "sqlite"


def session_scope(session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    session = session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _apply_sqlite_migrations(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        return

    with engine.begin() as connection:
        columns = {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(formalization_tasks)"
            ).fetchall()
        }
        if "timings" in columns:
            return
        migration_path = SQLITE_MIGRATIONS_DIR / "0001_add_task_timings.sql"
        connection.exec_driver_sql(migration_path.read_text(encoding="utf-8"))
