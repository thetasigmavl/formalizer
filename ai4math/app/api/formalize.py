"""Formalization API routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.core.pipeline import FormalizationInput, FormalizationPipeline


router = APIRouter()


class FormalizeRequest(BaseModel):
    problem: str = Field(..., min_length=1)
    language_hint: str | None = None
    domain_hint: str | None = None
    max_candidates: int = Field(default=5, ge=1, le=10)


def get_pipeline(request: Request) -> FormalizationPipeline:
    return request.app.state.pipeline


@router.post("/formalize")
async def formalize(request_body: FormalizeRequest, request: Request) -> dict[str, Any]:
    pipeline = get_pipeline(request)
    task = pipeline.run(
        FormalizationInput(
            problem=request_body.problem,
            language_hint=request_body.language_hint,
            domain_hint=request_body.domain_hint,
            max_candidates=request_body.max_candidates,
        )
    )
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
