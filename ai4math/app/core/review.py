"""Human review service for accepting or rejecting Lean candidates."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from app.core.status import TaskStatus
from app.db.repositories import DuplicateAcceptedFormalizationError, RepositoryError


JsonDict = dict[str, Any]
ACCEPTABLE_VALIDATION_VERDICTS = {"HUMAN_REVIEW", "HIGH_CONFIDENCE"}


class ReviewRepository(Protocol):
    def get_candidate(self, candidate_id: str) -> Mapping[str, Any] | None: ...

    def get_task(self, task_id: str) -> Mapping[str, Any] | None: ...

    def get_accepted_formalization_by_candidate_id(
        self,
        candidate_id: str,
    ) -> Mapping[str, Any] | None: ...

    def accept_candidate(
        self,
        *,
        task_id: str,
        candidate_id: str,
        accepted_by: str,
        notes: str | None = None,
        task_status: str | None = None,
    ) -> Mapping[str, Any]: ...

    def reject_candidate(
        self,
        *,
        task_id: str,
        candidate_id: str,
        rejected_by: str,
        reason: str,
        task_status: str | None = None,
    ) -> Mapping[str, Any]: ...


class ReviewError(RuntimeError):
    """Base class for review transition errors."""

    status_code = 400


class ReviewNotFoundError(ReviewError):
    """Raised when the candidate or owning task cannot be found."""

    status_code = 404


class InvalidReviewTransitionError(ReviewError):
    """Raised when a review decision violates the candidate lifecycle."""

    status_code = 409


@dataclass(frozen=True)
class ReviewDecision:
    candidate_id: str
    task_id: str
    decision: str
    task_status: str
    review_id: str
    accepted_formalization_id: str | None = None
    notes: str | None = None
    reason: str | None = None
    validation_verdict: str | None = None
    validation_score: float | None = None

    def to_dict(self) -> JsonDict:
        return asdict(self)


class HumanReviewService:
    """Apply human review transitions without exposing database details to routes."""

    def __init__(self, repository: ReviewRepository) -> None:
        self.repository = repository

    def accept(
        self,
        *,
        candidate_id: str,
        accepted_by: str,
        notes: str | None = None,
    ) -> ReviewDecision:
        candidate = self._get_candidate_or_404(candidate_id)
        task_id = self._task_id(candidate)
        self._require_task_exists(task_id)
        validation = self._latest_validation_or_conflict(candidate)
        verdict = _validation_verdict(validation)
        if verdict not in ACCEPTABLE_VALIDATION_VERDICTS:
            raise InvalidReviewTransitionError(
                "Cannot accept a candidate unless the latest validation verdict is "
                "HUMAN_REVIEW or HIGH_CONFIDENCE"
            )
        if self.repository.get_accepted_formalization_by_candidate_id(candidate_id) is not None:
            raise InvalidReviewTransitionError("Candidate has already been accepted")

        try:
            result = self.repository.accept_candidate(
                task_id=task_id,
                candidate_id=candidate_id,
                accepted_by=accepted_by,
                notes=notes,
                task_status=TaskStatus.HUMAN_ACCEPTED.value,
            )
        except DuplicateAcceptedFormalizationError as exc:
            raise InvalidReviewTransitionError("Candidate has already been accepted") from exc
        except RepositoryError as exc:
            raise ReviewNotFoundError("Candidate or task not found") from exc

        return ReviewDecision(
            candidate_id=candidate_id,
            task_id=task_id,
            decision="ACCEPTED",
            task_status=TaskStatus.HUMAN_ACCEPTED.value,
            accepted_formalization_id=str(result["accepted_formalization_id"]),
            review_id=str(result["review_id"]),
            notes=notes,
            validation_verdict=verdict,
            validation_score=_validation_score(validation),
        )

    def reject(
        self,
        *,
        candidate_id: str,
        rejected_by: str,
        reason: str,
    ) -> ReviewDecision:
        candidate = self._get_candidate_or_404(candidate_id)
        task_id = self._task_id(candidate)
        self._require_task_exists(task_id)
        validation = _latest_validation(candidate)
        if self.repository.get_accepted_formalization_by_candidate_id(candidate_id) is not None:
            raise InvalidReviewTransitionError("Cannot reject a candidate that has already been accepted")

        try:
            result = self.repository.reject_candidate(
                task_id=task_id,
                candidate_id=candidate_id,
                rejected_by=rejected_by,
                reason=reason,
                task_status=TaskStatus.REJECTED.value,
            )
        except RepositoryError as exc:
            raise ReviewNotFoundError("Candidate or task not found") from exc

        return ReviewDecision(
            candidate_id=candidate_id,
            task_id=task_id,
            decision="REJECTED",
            task_status=TaskStatus.REJECTED.value,
            review_id=str(result["review_id"]),
            reason=reason,
            validation_verdict=_validation_verdict(validation),
            validation_score=_validation_score(validation),
        )

    def _get_candidate_or_404(self, candidate_id: str) -> Mapping[str, Any]:
        candidate = self.repository.get_candidate(candidate_id)
        if candidate is None:
            raise ReviewNotFoundError("Candidate not found")
        return candidate

    def _require_task_exists(self, task_id: str) -> None:
        if self.repository.get_task(task_id) is None:
            raise ReviewNotFoundError("Candidate task not found")

    @staticmethod
    def _task_id(candidate: Mapping[str, Any]) -> str:
        task_id = candidate.get("task_id")
        if task_id is None:
            raise ReviewNotFoundError("Candidate task not found")
        return str(task_id)

    @staticmethod
    def _latest_validation_or_conflict(candidate: Mapping[str, Any]) -> Mapping[str, Any]:
        validation = _latest_validation(candidate)
        if validation is None:
            raise InvalidReviewTransitionError("Cannot accept a candidate without validation")
        return validation


def _latest_validation(candidate: Mapping[str, Any]) -> Mapping[str, Any] | None:
    runs = candidate.get("validation_runs") or []
    if not runs:
        return None
    latest = runs[-1]
    return latest if isinstance(latest, Mapping) else None


def _validation_verdict(validation: Mapping[str, Any] | None) -> str | None:
    if validation is None:
        return None
    verdict = (
        validation.get("verdict")
        if validation.get("verdict") is not None
        else validation.get("validation_verdict")
    )
    return str(verdict) if verdict is not None else None


def _validation_score(validation: Mapping[str, Any] | None) -> float | None:
    if validation is None:
        return None
    score = validation.get("normalized_score")
    if score is None:
        score = validation.get("score")
    return float(score) if score is not None else None
