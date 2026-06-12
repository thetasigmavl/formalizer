"""Internal operator helpers for the DB-backed formalize queue.

This module is intentionally not wired into FastAPI routes. It can be imported
by tests/operator scripts or run with ``python -m app.core.formalize_queue_admin``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Protocol

from app.core.config import load_settings
from app.db.repositories import create_default_repository


JsonDict = dict[str, Any]


class QueueAdminRepository(Protocol):
    def summarize_formalize_queue_jobs(
        self,
        now: datetime | None = None,
    ) -> Mapping[str, Any]: ...

    def requeue_stale_formalize_queue_jobs(
        self,
        *,
        now: datetime | None = None,
        apply: bool = False,
    ) -> Mapping[str, Any]: ...

    def requeue_formalize_queue_job(
        self,
        task_id: str,
        *,
        now: datetime | None = None,
        apply: bool = False,
    ) -> Mapping[str, Any]: ...


def summarize_queue(
    repository: QueueAdminRepository,
    *,
    now: datetime | None = None,
) -> JsonDict:
    """Return a read-only summary of durable formalize queue state."""

    resolved_now = _resolve_now(now)
    return {
        "operation": "summary",
        "now": resolved_now,
        "summary": dict(repository.summarize_formalize_queue_jobs(resolved_now)),
    }


def recover_stale_queue_jobs(
    repository: QueueAdminRepository,
    *,
    now: datetime | None = None,
    apply: bool = False,
) -> JsonDict:
    """Find expired RUNNING jobs and optionally requeue them.

    The default is dry-run. Passing ``apply=True`` is the only path that changes
    queue rows.
    """

    resolved_now = _resolve_now(now)
    summary_before = dict(repository.summarize_formalize_queue_jobs(resolved_now))
    recovery = dict(
        repository.requeue_stale_formalize_queue_jobs(
            now=resolved_now,
            apply=apply,
        )
    )
    summary_after = dict(repository.summarize_formalize_queue_jobs(resolved_now))
    return {
        "operation": "stale_recovery",
        "now": resolved_now,
        "dry_run": not apply,
        "summary_before": summary_before,
        "recovery": recovery,
        "summary_after": summary_after,
    }


def recover_running_queue_job(
    repository: QueueAdminRepository,
    *,
    task_id: str,
    now: datetime | None = None,
    apply: bool = False,
) -> JsonDict:
    """Find one RUNNING job by task id and optionally requeue it.

    This operator-only helper is dry-run by default. Passing ``apply=True`` is
    the only path that changes queue rows.
    """

    resolved_now = _resolve_now(now)
    summary_before = dict(repository.summarize_formalize_queue_jobs(resolved_now))
    recovery = dict(
        repository.requeue_formalize_queue_job(
            task_id,
            now=resolved_now,
            apply=apply,
        )
    )
    summary_after = dict(repository.summarize_formalize_queue_jobs(resolved_now))
    return {
        "operation": "running_recovery",
        "now": resolved_now,
        "dry_run": not apply,
        "task_id": task_id,
        "summary_before": summary_before,
        "recovery": recovery,
        "summary_after": summary_after,
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    settings = load_settings()
    repository = create_default_repository(args.database_url or settings.database_url)

    if args.command == "summary":
        result = summarize_queue(repository)
    elif args.command == "recover-stale":
        result = recover_stale_queue_jobs(repository, apply=args.apply)
    else:
        result = recover_running_queue_job(
            repository,
            task_id=args.task_id,
            apply=args.apply,
        )

    print(json.dumps(result, default=_json_default, indent=2, sort_keys=True))
    return 0


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Internal formalize queue helper. This is not a public HTTP API."
        )
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help=(
            "Database URL. Defaults to AI4MATH_DATABASE_URL from process env or "
            "the app default."
        ),
    )
    subparsers = parser.add_subparsers(dest="command")
    subparsers.required = True
    subparsers.add_parser("summary", help="Print a read-only queue summary.")

    recover = subparsers.add_parser(
        "recover-stale",
        help="Report or requeue RUNNING jobs whose lease has expired.",
    )
    recover.add_argument(
        "--apply",
        action="store_true",
        help="Actually requeue stale jobs. Without this flag the command is dry-run.",
    )
    recover_running = subparsers.add_parser(
        "recover-running",
        help="Report or requeue one RUNNING job by task id.",
    )
    recover_running.add_argument(
        "--task-id",
        required=True,
        help="Formalization task id whose RUNNING queue job should be inspected.",
    )
    recover_running.add_argument(
        "--apply",
        action="store_true",
        help=(
            "Actually requeue the RUNNING job. Without this flag the command is "
            "dry-run."
        ),
    )
    return parser


def _resolve_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
