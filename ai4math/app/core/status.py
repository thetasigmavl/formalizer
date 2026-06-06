"""Formalization task status values."""

from __future__ import annotations

from enum import Enum


class TaskStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    CREATED = "CREATED"
    CANONICALIZED = "CANONICALIZED"
    NORMALIZED = "NORMALIZED"
    RETRIEVED = "RETRIEVED"
    GENERATED = "GENERATED"
    LEAN_CHECKED = "LEAN_CHECKED"
    VALIDATED = "VALIDATED"
    HUMAN_REVIEW = "HUMAN_REVIEW"
    HUMAN_ACCEPTED = "HUMAN_ACCEPTED"
    REJECTED = "REJECTED"
