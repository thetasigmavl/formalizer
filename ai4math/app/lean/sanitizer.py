"""Static hard gates for Lean theorem candidates."""

from __future__ import annotations

import re
from dataclasses import dataclass


class SanitizationError(ValueError):
    """Raised when a candidate violates a deterministic Lean hard gate."""

    def __init__(self, message: str, *, reason: str = "SANITIZATION_ERROR") -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class SanitizedCandidate:
    code: str
    import_inserted: bool
    auto_implicit_inserted: bool
    theorem_count: int


_FORBIDDEN_KEYWORDS = (
    "axiom",
    "constant",
    "constants",
    "unsafe",
    "opaque",
)

_CUSTOM_DECLARATION_KEYWORDS = (
    "def",
    "abbrev",
    "inductive",
    "structure",
    "class",
    "instance",
)

_THEOREM_BODY_PATTERN = re.compile(r":=\s*by\s+sorry\s*\Z", re.DOTALL)


def sanitize_lean_candidate(code: str) -> SanitizedCandidate:
    """Normalize a Lean candidate and reject MVP-forbidden constructs.

    This is intentionally conservative. The MVP accepts a single theorem whose
    proof is only the placeholder `by sorry`.
    """

    normalized = _strip_markdown_fence(code).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise SanitizationError("Lean candidate is empty", reason="EMPTY_CANDIDATE")

    scrubbed = strip_comments_and_strings(normalized)

    if re.search(r"\bset_option\s+autoImplicit\s+(?:=|:=)?\s*true\b", scrubbed):
        raise SanitizationError(
            "set_option autoImplicit true is forbidden",
            reason="AUTO_IMPLICIT_TRUE",
        )

    for keyword in _FORBIDDEN_KEYWORDS:
        if _contains_keyword(scrubbed, keyword):
            raise SanitizationError(
                f"Forbidden Lean declaration or modifier: {keyword}",
                reason="FORBIDDEN_DECLARATION",
            )

    if _contains_keyword(scrubbed, "example"):
        raise SanitizationError(
            "Candidates must be theorem declarations, not example declarations",
            reason="EXAMPLE_DECLARATION",
        )

    for keyword in _CUSTOM_DECLARATION_KEYWORDS:
        if _contains_keyword(scrubbed, keyword):
            raise SanitizationError(
                f"Custom declaration is outside the Phase 1 checker scope: {keyword}",
                reason="CUSTOM_DECLARATION",
            )

    theorem_count = _count_keyword(scrubbed, "theorem")
    if theorem_count == 0:
        raise SanitizationError(
            "Candidate must contain exactly one theorem declaration",
            reason="MISSING_THEOREM",
        )
    if theorem_count > 1:
        raise SanitizationError(
            "Candidate must contain exactly one theorem declaration",
            reason="MULTIPLE_THEOREMS",
        )

    if not _THEOREM_BODY_PATTERN.search(scrubbed.strip()):
        raise SanitizationError(
            "Theorem body must be exactly proof-placeholder style: := by sorry",
            reason="NON_PLACEHOLDER_PROOF",
        )

    import_inserted = False
    if not re.search(r"(?m)^\s*import\s+", scrubbed):
        normalized = f"import Mathlib\n\n{normalized}"
        import_inserted = True
        scrubbed = strip_comments_and_strings(normalized)

    auto_implicit_inserted = False
    if not re.search(r"\bset_option\s+autoImplicit\s+(?:=|:=)?\s*false\b", scrubbed):
        normalized = _insert_auto_implicit_false(normalized)
        auto_implicit_inserted = True
        scrubbed = strip_comments_and_strings(normalized)

    missing_universes = _missing_universe_variables(scrubbed)
    if missing_universes:
        normalized = _insert_universe_declaration(normalized, missing_universes)

    if not normalized.endswith("\n"):
        normalized += "\n"

    return SanitizedCandidate(
        code=normalized,
        import_inserted=import_inserted,
        auto_implicit_inserted=auto_implicit_inserted,
        theorem_count=theorem_count,
    )


def strip_comments_and_strings(source: str) -> str:
    """Replace Lean comments and string contents with spaces.

    The checker only needs keyword-level static gates, so preserving offsets and
    newlines is enough. Nested block comments are handled.
    """

    result: list[str] = []
    i = 0
    block_depth = 0
    in_line_comment = False
    in_string = False

    while i < len(source):
        ch = source[i]
        nxt = source[i : i + 2]

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                result.append("\n")
            else:
                result.append(" ")
            i += 1
            continue

        if block_depth:
            if nxt == "/-":
                block_depth += 1
                result.extend("  ")
                i += 2
                continue
            if nxt == "-/":
                block_depth -= 1
                result.extend("  ")
                i += 2
                continue
            result.append("\n" if ch == "\n" else " ")
            i += 1
            continue

        if in_string:
            if ch == "\\" and i + 1 < len(source):
                result.extend("\n" if source[i + 1] == "\n" else "  ")
                i += 2
                continue
            if ch == '"':
                in_string = False
            result.append("\n" if ch == "\n" else " ")
            i += 1
            continue

        if nxt == "--":
            in_line_comment = True
            result.extend("  ")
            i += 2
            continue

        if nxt == "/-":
            block_depth = 1
            result.extend("  ")
            i += 2
            continue

        if ch == '"':
            in_string = True
            result.append(" ")
            i += 1
            continue

        result.append(ch)
        i += 1

    return "".join(result)


def _strip_markdown_fence(code: str) -> str:
    stripped = code.strip()
    match = re.fullmatch(r"```(?:lean|lean4)?\s*\n(?P<body>[\s\S]*?)\n```", stripped, re.IGNORECASE)
    if match:
        return match.group("body")

    match = re.search(r"```(?:lean|lean4)?\s*\n(?P<body>[\s\S]*?)\n```", stripped, re.IGNORECASE)
    if match:
        return match.group("body")

    return code


def _contains_keyword(source: str, keyword: str) -> bool:
    return bool(re.search(_keyword_pattern(keyword), source))


def _count_keyword(source: str, keyword: str) -> int:
    return len(re.findall(_keyword_pattern(keyword), source))


def _keyword_pattern(keyword: str) -> str:
    return rf"(?<![A-Za-z0-9_']){re.escape(keyword)}(?![A-Za-z0-9_'])"


def _insert_auto_implicit_false(code: str) -> str:
    lines = code.splitlines(keepends=True)
    insert_at = 0
    seen_import = False

    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("import "):
            seen_import = True
            insert_at = index + 1
            continue
        if seen_import and (stripped == "" or stripped.startswith("--")):
            insert_at = index + 1
            continue
        if seen_import:
            break

    lines.insert(insert_at, "set_option autoImplicit false\n\n")
    return "".join(lines)


def _missing_universe_variables(source: str) -> tuple[str, ...]:
    declared = _declared_universe_variables(source)
    used = _used_universe_variables(source)
    return tuple(name for name in used if name not in declared)


def _declared_universe_variables(source: str) -> set[str]:
    variables: set[str] = set()
    for command in re.findall(r"(?m)^\s*universe\s+(.+)$", source):
        variables.update(re.findall(r"\b[A-Za-z][A-Za-z0-9_']*\b", command))
    return variables


def _used_universe_variables(source: str) -> tuple[str, ...]:
    variables: list[str] = []
    for match in re.finditer(
        r"\b(?:Type|Sort)\s+(?:\((?P<expr>[^)\n]+)\)|(?P<name>[A-Za-z][A-Za-z0-9_']*))",
        source,
    ):
        expression = match.group("expr") or match.group("name") or ""
        if expression in {"_", "*"}:
            continue
        for token in re.findall(r"\b[A-Za-z][A-Za-z0-9_']*\b", expression):
            if token in {"max", "imax", "succ"}:
                continue
            if token not in variables:
                variables.append(token)
    return tuple(variables)


def _insert_universe_declaration(code: str, variables: tuple[str, ...]) -> str:
    declaration = f"universe {' '.join(variables)}\n\n"
    lines = code.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if re.match(r"\s*theorem\b", line):
            lines.insert(index, declaration)
            return "".join(lines)
    return declaration + code
