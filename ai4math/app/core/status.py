"""Formalization task status values."""

from __future__ import annotations

from enum import Enum


class TaskStatus(str, Enum):
    CREATED = "CREATED"
    CANONICALIZED = "CANONICALIZED"
    NORMALIZED = "NORMALIZED"
    GENERATED = "GENERATED"
    LEAN_CHECKED = "LEAN_CHECKED"
    VALIDATED = "VALIDATED"
    HUMAN_REVIEW = "HUMAN_REVIEW"
    REJECTED = "REJECTED"
