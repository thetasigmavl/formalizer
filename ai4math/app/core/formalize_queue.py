"""Bounded in-process queue for formalization API requests."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.core.status import TaskStatus


class FormalizeQueueFullError(RuntimeError):
    """Raised when no queued formalization slot is available."""


@dataclass(frozen=True)
class FormalizeQueueConfig:
    max_concurrent: int = 1
    queue_max_size: int = 2

    def __post_init__(self) -> None:
        if self.max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        if self.queue_max_size < 1:
            raise ValueError("queue_max_size must be at least 1")


@dataclass(frozen=True)
class FormalizeQueueJob:
    task_id: str


class FormalizeQueueService:
    """Run formalization tasks outside the request/response path.

    This is intentionally single-process only. It does not provide restart
    recovery or cross-worker coordination.
    """

    def __init__(
        self,
        pipeline: FormalizationPipeline,
        *,
        config: FormalizeQueueConfig | None = None,
    ) -> None:
        self.pipeline = pipeline
        self.config = config or FormalizeQueueConfig()
        self._queue: asyncio.Queue[FormalizeQueueJob] = asyncio.Queue(
            maxsize=self.config.queue_max_size
        )
        self._lock = asyncio.Lock()
        self._active_workers = 0
        self._worker_tasks: set[asyncio.Task[None]] = set()
        self._idle = asyncio.Event()
        self._idle.set()
        self._executor = ThreadPoolExecutor(
            max_workers=self.config.max_concurrent,
            thread_name_prefix="ai4math-formalize",
        )

    async def submit(self, request: FormalizationInput) -> dict[str, Any]:
        async with self._lock:
            if self._queue.full():
                raise FormalizeQueueFullError("Formalization queue is full")
            task = self.pipeline.create_task(request, status=TaskStatus.PENDING)
            self._queue.put_nowait(FormalizeQueueJob(task_id=task.task_id))
            self._idle.clear()
            self._ensure_worker_locked()
        return task.to_dict()

    async def wait_until_idle(self) -> None:
        await self._idle.wait()

    async def shutdown(self) -> None:
        tasks = list(self._worker_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._worker_tasks.clear()
        self._active_workers = 0
        self._idle.set()
        self._executor.shutdown(wait=True)

    def _ensure_worker_locked(self) -> None:
        while self._active_workers < self.config.max_concurrent and not self._queue.empty():
            self._active_workers += 1
            task = asyncio.create_task(self._worker_loop())
            self._worker_tasks.add(task)
            task.add_done_callback(self._worker_tasks.discard)

    async def _worker_loop(self) -> None:
        try:
            while True:
                try:
                    job = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    async with self._lock:
                        if self._queue.empty():
                            self._active_workers -= 1
                            if self._active_workers == 0:
                                self._idle.set()
                            return
                        continue

                try:
                    await self._run_job(job)
                finally:
                    self._queue.task_done()
        except asyncio.CancelledError:
            raise
        except Exception:
            async with self._lock:
                self._active_workers = max(0, self._active_workers - 1)
                if self._active_workers == 0:
                    self._idle.set()
            raise

    async def _run_job(self, job: FormalizeQueueJob) -> None:
        try:
            task = await self._run_in_executor(self.pipeline.get_task, job.task_id)
            if task is None:
                return

            task.set_status(TaskStatus.RUNNING)
            await self._run_in_executor(self.pipeline.persist_task, task)
            await self._run_in_executor(self.pipeline.run_existing_task, task)
        except Exception as exc:
            await self._mark_worker_failed(job, exc)

    async def _mark_worker_failed(
        self,
        job: FormalizeQueueJob,
        exc: Exception,
    ) -> None:
        try:
            await self._run_in_executor(
                self.pipeline.mark_task_failed,
                job.task_id,
                stage="worker",
                message="Formalization worker failed unexpectedly",
                details={"error": str(exc), "error_class": type(exc).__name__},
                retryable=True,
                error_type="worker_error",
            )
        except Exception:
            return

    async def _run_in_executor(self, func, *args, **kwargs):  # type: ignore[no-untyped-def]
        loop = asyncio.get_running_loop()
        if kwargs:
            return await loop.run_in_executor(
                self._executor,
                lambda: func(*args, **kwargs),
            )
        return await loop.run_in_executor(self._executor, func, *args)
