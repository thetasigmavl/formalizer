"""DB-backed queue worker lifecycle for formalization API requests."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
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
    poll_seconds: float = 1.0

    def __post_init__(self) -> None:
        if self.max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        if self.queue_max_size < 1:
            raise ValueError("queue_max_size must be at least 1")
        if self.lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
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

    @property
    def open_job_capacity(self) -> int:
        return self.config.max_concurrent + self.config.queue_max_size

    async def start(self) -> None:
        async with self._lock:
            self._persistent_workers = True
            self._ensure_workers_locked()
            if self.pipeline.store.count_open_formalize_queue_jobs() > 0:
                self._idle.clear()
                self._wake_event.set()

    async def submit(self, request: FormalizationInput) -> dict[str, Any]:
        async with self._lock:
            if (
                self.pipeline.store.count_open_formalize_queue_jobs()
                >= self.open_job_capacity
            ):
                raise FormalizeQueueFullError("Formalization queue is full")
            task = self.pipeline.create_task(request, status=TaskStatus.PENDING)
            self.pipeline.store.enqueue_formalize_task(task.task_id)
            self._idle.clear()
            self._ensure_workers_locked()
            self._wake_event.set()
        return task.to_dict()

    async def wait_until_idle(self) -> None:
        while True:
            async with self._lock:
                open_jobs = self.pipeline.store.count_open_formalize_queue_jobs()
                if open_jobs == 0 and self._running_jobs == 0:
                    self._idle.set()
                    return
                self._idle.clear()
                self._ensure_workers_locked()
                self._wake_event.set()
            try:
                await asyncio.wait_for(
                    self._idle.wait(),
                    timeout=self.config.poll_seconds,
                )
            except asyncio.TimeoutError:
                pass

    async def shutdown(self) -> None:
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

                job = self.pipeline.store.claim_next_formalize_queue_job(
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
                    await self._run_job(FormalizeQueueJob(task_id=str(job["task_id"])))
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

    async def _run_job(self, job: FormalizeQueueJob) -> None:
        started_at = time.monotonic()
        try:
            task = await self._run_in_executor(self.pipeline.get_task, job.task_id)
            if task is None:
                raise RuntimeError(f"Formalization task {job.task_id!r} not found")

            await self._run_in_executor(self.pipeline.run_existing_task, task)
            await self._run_in_executor(
                self.pipeline.store.complete_formalize_queue_job,
                job.task_id,
            )
            log_event(
                "formalize_queue_completed",
                component="core.formalize_queue",
                task_id=job.task_id,
                status="SUCCEEDED",
                duration_ms=int((time.monotonic() - started_at) * 1000),
            )
        except Exception as exc:
            await self._mark_worker_failed(job, exc)

    async def _mark_worker_failed(
        self,
        job: FormalizeQueueJob,
        exc: Exception,
    ) -> None:
        error_record = {
            "stage": "worker",
            "message": "Formalization worker failed unexpectedly",
            "details": {"error": str(exc), "error_class": type(exc).__name__},
            "retryable": True,
            "error_type": "worker_error",
        }
        log_event(
            "formalize_queue_failed",
            component="core.formalize_queue",
            level="ERROR",
            task_id=job.task_id,
            stage=str(error_record["stage"]),
            status="FAILED",
            error_type=str(error_record["error_type"]),
            retryable=bool(error_record["retryable"]),
            details={"error_class": type(exc).__name__},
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
        try:
            await self._run_in_executor(
                self.pipeline.store.fail_formalize_queue_job,
                job.task_id,
                error_record,
            )
        except Exception:
            pass

    async def _mark_idle_if_drained(self) -> None:
        async with self._lock:
            open_jobs = self.pipeline.store.count_open_formalize_queue_jobs()
            if open_jobs == 0 and self._running_jobs == 0:
                self._idle.set()
            else:
                self._idle.clear()
                self._wake_event.set()

    async def _should_exit_when_idle(self) -> bool:
        async with self._lock:
            if self._persistent_workers:
                return False
            return (
                self.pipeline.store.count_open_formalize_queue_jobs() == 0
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
