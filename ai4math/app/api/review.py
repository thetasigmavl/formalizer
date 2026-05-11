"""Human review API routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from app.core.pipeline import FormalizationPipeline
from app.core.review import HumanReviewService, ReviewError


router = APIRouter()


class AcceptReviewRequest(BaseModel):
    accepted_by: str = Field(..., min_length=1)
    notes: str | None = None

    @field_validator("accepted_by")
    @classmethod
    def accepted_by_must_not_be_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("accepted_by must not be blank")
        return stripped


class RejectReviewRequest(BaseModel):
    rejected_by: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1)

    @field_validator("rejected_by", "reason")
    @classmethod
    def field_must_not_be_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("field must not be blank")
        return stripped


def get_pipeline(request: Request) -> FormalizationPipeline:
    return request.app.state.pipeline


@router.post("/review/{candidate_id}/accept")
async def accept_review(
    candidate_id: str,
    request_body: AcceptReviewRequest,
    request: Request,
) -> dict[str, Any]:
    service = HumanReviewService(get_pipeline(request).store)
    try:
        decision = service.accept(
            candidate_id=candidate_id,
            accepted_by=request_body.accepted_by,
            notes=request_body.notes,
        )
    except ReviewError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return decision.to_dict()


@router.post("/review/{candidate_id}/reject")
async def reject_review(
    candidate_id: str,
    request_body: RejectReviewRequest,
    request: Request,
) -> dict[str, Any]:
    service = HumanReviewService(get_pipeline(request).store)
    try:
        decision = service.reject(
            candidate_id=candidate_id,
            rejected_by=request_body.rejected_by,
            reason=request_body.reason,
        )
    except ReviewError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return decision.to_dict()
