"""Formalization API routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.core.formalize_queue import FormalizeQueueFullError, FormalizeQueueService
from app.core.observability import input_preview, log_event
from app.core.pipeline import FormalizationInput, FormalizationPipeline


router = APIRouter()


class FormalizeRequest(BaseModel):
    problem: str = Field(..., min_length=1)
    language_hint: str | None = None
    domain_hint: str | None = None
    max_candidates: int = Field(default=5, ge=1, le=10)


def get_pipeline(request: Request) -> FormalizationPipeline:
    return request.app.state.pipeline


def get_formalize_queue(request: Request) -> FormalizeQueueService | None:
    return request.app.state.formalize_queue


@router.post("/formalize")
async def formalize(request_body: FormalizeRequest, request: Request) -> dict[str, Any]:
    formalization_input = FormalizationInput(
        problem=request_body.problem,
        language_hint=request_body.language_hint,
        domain_hint=request_body.domain_hint,
        max_candidates=request_body.max_candidates,
    )
    queue = get_formalize_queue(request)
    if queue is not None:
        try:
            payload = await queue.submit(formalization_input)
            details: dict[str, Any] = {
                "queue_mode": "db",
                "max_candidates": request_body.max_candidates,
            }
            preview = input_preview(request_body.problem)
            if preview is not None:
                details["problem_preview"] = preview
            log_event(
                "formalize_enqueued",
                component="api.formalize",
                task_id=str(payload.get("task_id")),
                status=str(payload.get("status")),
                details=details,
            )
            return _augment_task_response(payload, request, queue)
        except FormalizeQueueFullError as exc:
            open_jobs = queue.pipeline.store.count_open_formalize_queue_jobs()
            log_event(
                "formalize_queue_full",
                component="api.formalize",
                status="503",
                details={
                    "queue_mode": "db",
                    "open_jobs": open_jobs,
                    "capacity": queue.open_job_capacity,
                },
            )
            raise HTTPException(
                status_code=503,
                detail="The formalization queue is full. Please try again later.",
                headers={"Retry-After": "30"},
            ) from exc

    pipeline = get_pipeline(request)
    task = pipeline.run(formalization_input)
    return _augment_task_response(task.to_dict(), request, None)


@router.get("/formalize/{task_id}")
async def get_formalization(task_id: str, request: Request) -> dict[str, Any]:
    pipeline = get_pipeline(request)
    task = pipeline.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Formalization task not found")
    return _augment_task_response(task.to_dict(), request, get_formalize_queue(request))


@router.get("/candidates/{candidate_id}")
async def get_candidate(candidate_id: str, request: Request) -> dict[str, Any]:
    pipeline = get_pipeline(request)
    candidate = pipeline.store.get_candidate(candidate_id)
    if candidate is None:
        raise HTTPException(status_code=404, detail="Lean candidate not found")
    return dict(candidate)


def _augment_task_response(
    payload: dict[str, Any],
    request: Request,
    queue: FormalizeQueueService | None,
) -> dict[str, Any]:
    augmented = dict(payload)
    settings = getattr(request.app.state, "settings", None)
    runtime_config = _runtime_config(settings, queue)
    if runtime_config:
        augmented["runtime_config"] = runtime_config

    if queue is None:
        return augmented

    summary = dict(queue.pipeline.store.summarize_formalize_queue_jobs())
    queue_summary = _public_queue_summary(summary, queue)
    augmented["queue_summary"] = queue_summary
    task_queue_info = _queue_info_for_task(
        task_id=str(augmented.get("task_id") or ""),
        summary=summary,
    )
    if task_queue_info is not None:
        augmented["queue_state"] = task_queue_info.get("state")
        augmented["queue_position"] = task_queue_info.get("queue_position")
        augmented["queue_job"] = task_queue_info
    return augmented


def _runtime_config(settings: Any, queue: FormalizeQueueService | None) -> dict[str, Any]:
    if settings is None and queue is None:
        return {}
    return {
        "lean_import_strategy": getattr(settings, "lean_import_strategy", None),
        "lean_fast_path_enabled": getattr(
            settings,
            "lean_checker_fast_path_enabled",
            None,
        ),
        "lean_fast_path_fallback_enabled": getattr(
            settings,
            "lean_checker_fast_path_fallback_enabled",
            None,
        ),
        "lean_full_mathlib_fallback_timeout_seconds": getattr(
            settings,
            "lean_full_mathlib_fallback_timeout_seconds",
            None,
        ),
        "formalize_max_concurrent": (
            queue.config.max_concurrent
            if queue is not None
            else getattr(settings, "formalize_max_concurrent", None)
        ),
        "formalize_queue_max_size": (
            queue.config.queue_max_size
            if queue is not None
            else getattr(settings, "formalize_queue_max_size", None)
        ),
        "llm_bad_response_retries": getattr(
            settings,
            "llm_bad_response_retries",
            None,
        ),
        "llm_provider_retries": getattr(
            settings,
            "llm_provider_retries",
            None,
        ),
        "normalizer_provider_retries": getattr(
            settings,
            "normalizer_provider_retries",
            None,
        ),
        "normalizer_bad_response_retries": getattr(
            settings,
            "normalizer_bad_response_retries",
            None,
        ),
        "normalizer_probability_provider_retries": getattr(
            settings,
            "normalizer_probability_provider_retries",
            None,
        ),
        "normalizer_probability_bad_response_retries": getattr(
            settings,
            "normalizer_probability_bad_response_retries",
            None,
        ),
        "llm_retry_backoff_seconds": getattr(
            settings,
            "llm_retry_backoff_seconds",
            None,
        ),
    }


def _public_queue_summary(
    summary: dict[str, Any],
    queue: FormalizeQueueService,
) -> dict[str, Any]:
    return {
        "queued": summary.get("queued", summary.get("queued_count", 0)),
        "running": summary.get("running", summary.get("running_count", 0)),
        "stale": summary.get("stale", summary.get("stale_running_count", 0)),
        "succeeded": summary.get("succeeded", summary.get("succeeded_count", 0)),
        "failed": summary.get("failed", summary.get("failed_count", 0)),
        "queued_count": summary.get("queued_count", 0),
        "running_count": summary.get("running_count", 0),
        "stale_running_count": summary.get("stale_running_count", 0),
        "succeeded_count": summary.get("succeeded_count", 0),
        "failed_count": summary.get("failed_count", 0),
        "oldest_queued_age_seconds": summary.get("oldest_queued_age_seconds"),
        "formalize_max_concurrent": queue.config.max_concurrent,
        "formalize_queue_max_size": queue.config.queue_max_size,
        "open_job_capacity": queue.open_job_capacity,
        "active_jobs": list(summary.get("active_jobs") or []),
    }


def _queue_info_for_task(
    *,
    task_id: str,
    summary: dict[str, Any],
) -> dict[str, Any] | None:
    if not task_id:
        return None
    for job in summary.get("active_jobs") or []:
        if isinstance(job, dict) and str(job.get("task_id")) == task_id:
            return dict(job)
    return None
