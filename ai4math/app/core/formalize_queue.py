"""DB-backed queue worker lifecycle for formalization API requests."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
import time
import uuid
from typing import Any

from app.core.observability import (
    digest_identity,
    log_event,
    reset_request_id,
    set_request_id,
)
from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.core.status import TaskStatus


class FormalizeQueueFullError(RuntimeError):
    """Raised when no queued formalization slot is available."""


@dataclass(frozen=True)
class FormalizeQueueConfig:
    max_concurrent: int = 1
    queue_max_size: int = 2
    lease_seconds: float = 1200.0
    lease_heartbeat_seconds: float | None = None
    poll_seconds: float = 1.0

    def __post_init__(self) -> None:
        if self.max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        if self.queue_max_size < 1:
            raise ValueError("queue_max_size must be at least 1")
        if self.lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        heartbeat = self.lease_heartbeat_seconds
        if heartbeat is None:
            heartbeat = min(60.0, self.lease_seconds / 3.0)
            object.__setattr__(self, "lease_heartbeat_seconds", heartbeat)
        if heartbeat <= 0:
            raise ValueError("lease_heartbeat_seconds must be positive")
        if heartbeat >= self.lease_seconds:
            raise ValueError("lease_heartbeat_seconds must be less than lease_seconds")
        if self.poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")


@dataclass(frozen=True)
class FormalizeQueueJob:
    task_id: str


class FormalizeQueueService:
    """Run formalization tasks outside the request/response path.

    The database queue table is the source of truth for queued and running
    jobs. This v0 worker lifecycle is still single-application-process and
    does not implement Redis, distributed rate limits, or multi-machine
    coordination.
    """

    def __init__(
        self,
        pipeline: FormalizationPipeline,
        *,
        config: FormalizeQueueConfig | None = None,
    ) -> None:
        self.pipeline = pipeline
        self.config = config or FormalizeQueueConfig()
        self._lock = asyncio.Lock()
        self._submit_lock = asyncio.Lock()
        self._running_jobs = 0
        self._worker_tasks: set[asyncio.Task[None]] = set()
        self._worker_sequence = 0
        self._persistent_workers = False
        self._stopping = False
        self._wake_event = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._service_id = f"formalize-{uuid.uuid4().hex}"
        self._executor = ThreadPoolExecutor(
            max_workers=self.config.max_concurrent,
            thread_name_prefix="ai4math-formalize",
        )
        self._lifecycle_executor = ThreadPoolExecutor(
            max_workers=max(1, self.config.max_concurrent),
            thread_name_prefix="ai4math-formalize-lifecycle",
        )

    @property
    def open_job_capacity(self) -> int:
        return self.config.max_concurrent + self.config.queue_max_size

    async def start(self) -> None:
        open_jobs = self.pipeline.store.count_open_formalize_queue_jobs()
        async with self._lock:
            self._persistent_workers = True
            self._ensure_workers_locked()
            if open_jobs > 0:
                self._idle.clear()
                self._wake_event.set()

    async def submit(self, request: FormalizationInput) -> dict[str, Any]:
        async with self._submit_lock:
            open_jobs = self.pipeline.store.count_open_formalize_queue_jobs()
            if open_jobs >= self.open_job_capacity:
                raise FormalizeQueueFullError("Formalization queue is full")
            task = self.pipeline.create_task(request, status=TaskStatus.PENDING)
            self.pipeline.store.enqueue_formalize_task(task.task_id)
        async with self._lock:
            self._idle.clear()
            self._ensure_workers_locked()
            self._wake_event.set()
        return task.to_dict()

    async def wait_until_idle(self) -> None:
        while True:
            open_jobs = self.pipeline.store.count_open_formalize_queue_jobs()
            async with self._lock:
                if open_jobs == 0 and self._running_jobs == 0:
                    self._idle.set()
                    return
                self._idle.clear()
                self._ensure_workers_locked()
                if open_jobs > self._running_jobs:
                    self._wake_event.set()
            try:
                await asyncio.wait_for(
                    self._idle.wait(),
                    timeout=self.config.poll_seconds,
                )
            except asyncio.TimeoutError:
                pass

    async def shutdown(self) -> None:
        log_event(
            "formalize_queue_shutdown_started",
            component="core.formalize_queue",
            details={
                "worker_task_count": len(self._worker_tasks),
                "running_jobs": self._running_jobs,
            },
        )
        async with self._lock:
            self._stopping = True
            self._wake_event.set()
        tasks = set(self._worker_tasks)
        while tasks:
            done, tasks = await asyncio.wait(
                tasks,
                timeout=self.config.poll_seconds,
            )
            for task in done:
                try:
                    task.result()
                except (asyncio.CancelledError, Exception):
                    pass
        self._worker_tasks.clear()
        self._running_jobs = 0
        self._idle.set()
        self._executor.shutdown(wait=True)
        self._lifecycle_executor.shutdown(wait=True)
        log_event(
            "formalize_queue_shutdown_drained",
            component="core.formalize_queue",
        )

    def _ensure_workers_locked(self) -> None:
        if self._stopping:
            return
        self._worker_tasks = {
            task for task in self._worker_tasks if not task.done()
        }
        while len(self._worker_tasks) < self.config.max_concurrent:
            worker_index = self._worker_sequence
            self._worker_sequence += 1
            task = asyncio.create_task(self._worker_loop(worker_index))
            self._worker_tasks.add(task)
            task.add_done_callback(self._worker_tasks.discard)

    async def _worker_loop(self, worker_index: int) -> None:
        worker_id = f"{self._service_id}-{worker_index}"
        request_token = set_request_id(None)
        try:
            while True:
                async with self._lock:
                    if self._stopping:
                        return

                job = await self._run_lifecycle_in_executor(
                    self.pipeline.store.claim_next_formalize_queue_job,
                    worker_id,
                    self.config.lease_seconds,
                )
                if job is None:
                    await self._mark_idle_if_drained()
                    if await self._should_exit_when_idle():
                        return
                    await self._wait_for_work()
                    continue

                async with self._lock:
                    self._running_jobs += 1
                    self._idle.clear()
                log_event(
                    "formalize_queue_claimed",
                    component="core.formalize_queue",
                    task_id=str(job["task_id"]),
                    status=str(job.get("state") or "RUNNING"),
                    details={
                        "attempt_count": job.get("attempt_count"),
                        "lease_expires_at": job.get("lease_expires_at"),
                        "worker_id_digest": digest_identity(worker_id),
                    },
                )
                try:
                    await self._run_job(
                        FormalizeQueueJob(task_id=str(job["task_id"])),
                        worker_id=worker_id,
                    )
                finally:
                    async with self._lock:
                        self._running_jobs = max(0, self._running_jobs - 1)
                    await self._mark_idle_if_drained()
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._mark_idle_if_drained()
            raise
        finally:
            reset_request_id(request_token)

    async def _run_job(self, job: FormalizeQueueJob, *, worker_id: str) -> None:
        started_at = time.monotonic()
        heartbeat_stop = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            self._heartbeat_job(job, worker_id, heartbeat_stop)
        )
        heartbeat_stopped = False

        async def stop_heartbeat() -> None:
            nonlocal heartbeat_stopped
            if heartbeat_stopped:
                return
            heartbeat_stop.set()
            with suppress(asyncio.CancelledError, Exception):
                await heartbeat_task
            heartbeat_stopped = True

        try:
            task = await self._run_in_executor(self.pipeline.get_task, job.task_id)
            if task is None:
                raise RuntimeError(f"Formalization task {job.task_id!r} not found")

            await self._run_in_executor(self.pipeline.run_existing_task, task)
            await stop_heartbeat()
            completed = await self._run_lifecycle_in_executor(
                self.pipeline.store.complete_formalize_queue_job_if_locked,
                job.task_id,
                worker_id,
            )
            if completed is None:
                log_event(
                    "formalize_queue_complete_skipped",
                    component="core.formalize_queue",
                    level="WARNING",
                    task_id=job.task_id,
                    status="SKIPPED",
                    details={
                        "reason": "owner_mismatch_or_not_running",
                        "worker_id_digest": digest_identity(worker_id),
                    },
                )
                return
            log_event(
                "formalize_queue_completed",
                component="core.formalize_queue",
                task_id=job.task_id,
                status="SUCCEEDED",
                duration_ms=int((time.monotonic() - started_at) * 1000),
                details={"worker_id_digest": digest_identity(worker_id)},
            )
        except Exception as exc:
            await stop_heartbeat()
            await self._mark_worker_failed(job, worker_id, exc)
        finally:
            await stop_heartbeat()

    async def _heartbeat_job(
        self,
        job: FormalizeQueueJob,
        worker_id: str,
        stop_event: asyncio.Event,
    ) -> None:
        worker_id_digest = digest_identity(worker_id)
        heartbeat_seconds = float(self.config.lease_heartbeat_seconds or 0.0)
        while True:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=heartbeat_seconds)
                return
            except asyncio.TimeoutError:
                pass

            try:
                refreshed = await self._run_lifecycle_in_executor(
                    self.pipeline.store.refresh_formalize_queue_job_lease,
                    job.task_id,
                    worker_id,
                    self.config.lease_seconds,
                )
            except Exception as exc:
                log_event(
                    "formalize_queue_heartbeat_failed",
                    component="core.formalize_queue",
                    level="ERROR",
                    task_id=job.task_id,
                    status="RUNNING",
                    details={
                        "error_class": type(exc).__name__,
                        "worker_id_digest": worker_id_digest,
                    },
                )
                continue

            if refreshed is None:
                log_event(
                    "formalize_queue_lease_lost",
                    component="core.formalize_queue",
                    level="WARNING",
                    task_id=job.task_id,
                    status="RUNNING",
                    details={
                        "reason": "owner_mismatch_or_not_running",
                        "worker_id_digest": worker_id_digest,
                    },
                )
                return

            log_event(
                "formalize_queue_heartbeat",
                component="core.formalize_queue",
                task_id=job.task_id,
                status="RUNNING",
                details={
                    "lease_expires_at": refreshed.get("lease_expires_at"),
                    "heartbeat_seconds": heartbeat_seconds,
                    "worker_id_digest": worker_id_digest,
                },
            )

    async def _mark_worker_failed(
        self,
        job: FormalizeQueueJob,
        worker_id: str,
        exc: Exception,
    ) -> None:
        error_record = {
            "stage": "worker",
            "message": "Formalization worker failed unexpectedly",
            "details": {"error": str(exc), "error_class": type(exc).__name__},
            "retryable": True,
            "error_type": "worker_error",
        }
        failed = await self._run_lifecycle_in_executor(
            self.pipeline.store.fail_formalize_queue_job_if_locked,
            job.task_id,
            worker_id,
            error_record,
        )
        if failed is None:
            log_event(
                "formalize_queue_fail_skipped",
                component="core.formalize_queue",
                level="WARNING",
                task_id=job.task_id,
                stage=str(error_record["stage"]),
                status="SKIPPED",
                error_type=str(error_record["error_type"]),
                retryable=bool(error_record["retryable"]),
                details={
                    "error_class": type(exc).__name__,
                    "reason": "owner_mismatch_or_not_running",
                    "worker_id_digest": digest_identity(worker_id),
                },
            )
            return
        log_event(
            "formalize_queue_failed",
            component="core.formalize_queue",
            level="ERROR",
            task_id=job.task_id,
            stage=str(error_record["stage"]),
            status="FAILED",
            error_type=str(error_record["error_type"]),
            retryable=bool(error_record["retryable"]),
            details={
                "error_class": type(exc).__name__,
                "worker_id_digest": digest_identity(worker_id),
            },
        )
        try:
            await self._run_in_executor(
                self.pipeline.mark_task_failed,
                job.task_id,
                stage=str(error_record["stage"]),
                message=str(error_record["message"]),
                details=error_record["details"],
                retryable=bool(error_record["retryable"]),
                error_type=str(error_record["error_type"]),
            )
        except Exception:
            pass

    async def _mark_idle_if_drained(self) -> None:
        open_jobs = self.pipeline.store.count_open_formalize_queue_jobs()
        async with self._lock:
            if open_jobs == 0 and self._running_jobs == 0:
                self._idle.set()
            else:
                self._idle.clear()

    async def _should_exit_when_idle(self) -> bool:
        open_jobs = self.pipeline.store.count_open_formalize_queue_jobs()
        async with self._lock:
            if self._persistent_workers:
                return False
            return (
                open_jobs == 0
                and self._running_jobs == 0
            )

    async def _wait_for_work(self) -> None:
        try:
            await asyncio.wait_for(
                self._wake_event.wait(),
                timeout=self.config.poll_seconds,
            )
        except asyncio.TimeoutError:
            pass
        self._wake_event.clear()

    async def _run_in_executor(self, func, *args, **kwargs):  # type: ignore[no-untyped-def]
        loop = asyncio.get_running_loop()
        if kwargs:
            return await loop.run_in_executor(
                self._executor,
                lambda: func(*args, **kwargs),
            )
        return await loop.run_in_executor(self._executor, func, *args)

    async def _run_lifecycle_in_executor(self, func, *args, **kwargs):  # type: ignore[no-untyped-def]
        loop = asyncio.get_running_loop()
        if kwargs:
            return await loop.run_in_executor(
                self._lifecycle_executor,
                lambda: func(*args, **kwargs),
            )
        return await loop.run_in_executor(self._lifecycle_executor, func, *args)
