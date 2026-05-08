"""Lean output classification for the MVP checker."""

from __future__ import annotations

import re
from enum import Enum


class LeanCheckStatus(str, Enum):
    PASS_WITH_SORRY = "PASS_WITH_SORRY"
    SYNTAX_ERROR = "SYNTAX_ERROR"
    UNKNOWN_IDENTIFIER = "UNKNOWN_IDENTIFIER"
    TYPE_MISMATCH = "TYPE_MISMATCH"
    INSTANCE_SYNTHESIS_FAILED = "INSTANCE_SYNTHESIS_FAILED"
    IMPORT_ERROR = "IMPORT_ERROR"
    TIMEOUT = "TIMEOUT"
    OTHER_ERROR = "OTHER_ERROR"


_IMPORT_ERROR_PATTERNS = (
    r"unknown module prefix",
    r"no such module",
    r"cannot find module",
    r"failed to load module",
    r"object file .* does not exist",
    r"invalid import",
    r"unknown package",
    r"package .* not found",
)

_UNKNOWN_IDENTIFIER_PATTERNS = (
    r"unknown identifier",
    r"unknown constant",
    r"unknown declaration",
    r"unknown namespace",
)

_INSTANCE_SYNTHESIS_PATTERNS = (
    r"failed to synthesize",
    r"failed to infer instance",
    r"cannot synthesize",
    r"typeclass instance problem is stuck",
)

_TYPE_MISMATCH_PATTERNS = (
    r"type mismatch",
    r"application type mismatch",
    r"has type[\s\S]*but is expected to have type",
)

_SYNTAX_ERROR_PATTERNS = (
    r"syntax error",
    r"unexpected token",
    r"unexpected identifier",
    r"unexpected end of input",
    r"expected command",
    r"expected term",
    r"expected identifier",
)


def classify_lean_output(
    stdout: str = "",
    stderr: str = "",
    returncode: int | None = None,
    *,
    timed_out: bool = False,
) -> LeanCheckStatus:
    """Map Lean process output to the normalized MVP classification."""

    if timed_out:
        return LeanCheckStatus.TIMEOUT

    output = f"{stdout}\n{stderr}"
    normalized = output.lower()

    if returncode == 0 and "error:" not in normalized:
        return LeanCheckStatus.PASS_WITH_SORRY

    if _matches_any(normalized, _IMPORT_ERROR_PATTERNS):
        return LeanCheckStatus.IMPORT_ERROR
    if _matches_any(normalized, _UNKNOWN_IDENTIFIER_PATTERNS):
        return LeanCheckStatus.UNKNOWN_IDENTIFIER
    if _matches_any(normalized, _INSTANCE_SYNTHESIS_PATTERNS):
        return LeanCheckStatus.INSTANCE_SYNTHESIS_FAILED
    if _matches_any(normalized, _TYPE_MISMATCH_PATTERNS):
        return LeanCheckStatus.TYPE_MISMATCH
    if _matches_any(normalized, _SYNTAX_ERROR_PATTERNS):
        return LeanCheckStatus.SYNTAX_ERROR

    return LeanCheckStatus.OTHER_ERROR


def _matches_any(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)
