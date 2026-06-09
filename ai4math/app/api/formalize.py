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
            return payload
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
    return task.to_dict()


@router.get("/formalize/{task_id}")
async def get_formalization(task_id: str, request: Request) -> dict[str, Any]:
    pipeline = get_pipeline(request)
    task = pipeline.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Formalization task not found")
    return task.to_dict()


@router.get("/candidates/{candidate_id}")
async def get_candidate(candidate_id: str, request: Request) -> dict[str, Any]:
    pipeline = get_pipeline(request)
    candidate = pipeline.store.get_candidate(candidate_id)
    if candidate is None:
        raise HTTPException(status_code=404, detail="Lean candidate not found")
    return dict(candidate)
