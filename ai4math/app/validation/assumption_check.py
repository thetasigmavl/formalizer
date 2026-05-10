"""MVP hidden-assumption checks over Lean theorem binders."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

from app.lean.sanitizer import strip_comments_and_strings


JsonDict = dict[str, Any]
DRIFT_CATEGORIES = {
    "extra_assumption",
    "missing_assumption",
    "wrong_domain",
    "wrong_quantifier",
    "off_by_one",
    "stronger_statement",
    "weaker_statement",
    "wrong_object_model",
    "wrong_conclusion",
    "ambiguous_original",
}
TYPECLASS_STRENGTH = {
    "Semigroup": 1,
    "Monoid": 2,
    "Group": 3,
    "CommGroup": 4,
}


@dataclass(frozen=True)
class Drift:
    category: str
    message: str
    evidence: str | None = None
    severity: str = "fail"

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class Binder:
    raw: str
    names: list[str]
    type_expr: str | None
    bracket: str

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class AssumptionCheckResult:
    passed: bool
    hidden_assumption_passed: bool
    detected_drifts: list[Drift] = field(default_factory=list)
    binders: list[Binder] = field(default_factory=list)

    def to_dict(self) -> JsonDict:
        return {
            "passed": self.passed,
            "hidden_assumption_passed": self.hidden_assumption_passed,
            "detected_drifts": [drift.to_dict() for drift in self.detected_drifts],
            "binders": [binder.to_dict() for binder in self.binders],
        }


def check_hidden_assumptions(
    *,
    normalized_intent: Mapping[str, Any],
    lean_code: str,
) -> AssumptionCheckResult:
    binders = extract_theorem_binders(lean_code)
    drifts: list[Drift] = []
    normalized_assumptions = _normalized_assumptions(normalized_intent)

    if not normalized_assumptions:
        for binder in binders:
            if _is_extra_prop_assumption(binder):
                drifts.append(
                    Drift(
                        category="extra_assumption",
                        message="Lean theorem includes an extra proposition-valued assumption.",
                        evidence=binder.raw,
                    )
                )

    expected_typeclasses = _expected_typeclasses(normalized_intent)
    for binder in binders:
        actual_class = _typeclass_name(binder.type_expr or "")
        if actual_class is None:
            continue
        expected_class = _matching_expected_typeclass(actual_class, expected_typeclasses)
        if expected_class is None:
            if actual_class in {"CommGroup", "Group"} and not expected_typeclasses:
                drifts.append(
                    Drift(
                        category="extra_assumption",
                        message="Lean theorem adds a group typeclass not found in normalized intent.",
                        evidence=binder.raw,
                    )
                )
            continue
        if _is_stronger_typeclass(actual_class, expected_class):
            drifts.append(
                Drift(
                    category="stronger_statement",
                    message=(
                        f"Lean theorem uses stronger typeclass {actual_class} where "
                        f"normalized intent only supports {expected_class}."
                    ),
                    evidence=binder.raw,
                )
            )

    passed = not any(drift.severity == "fail" for drift in drifts)
    return AssumptionCheckResult(
        passed=passed,
        hidden_assumption_passed=passed,
        detected_drifts=drifts,
        binders=binders,
    )


def extract_theorem_binders(lean_code: str) -> list[Binder]:
    theorem_header = _theorem_header(lean_code)
    binders: list[Binder] = []
    for bracket, raw_inner in _iter_binder_groups(theorem_header):
        inner = raw_inner.strip()
        if not inner:
            continue
        names, type_expr = _split_binder(inner, bracket)
        binders.append(
            Binder(
                raw=f"{bracket[0]}{inner}{bracket[1]}",
                names=names,
                type_expr=type_expr,
                bracket=bracket,
            )
        )
    return binders


def _theorem_header(lean_code: str) -> str:
    scrubbed = strip_comments_and_strings(lean_code).replace("\r\n", "\n").replace("\r", "\n")
    marker = re.search(r"(?<![A-Za-z0-9_'])theorem(?![A-Za-z0-9_'])", scrubbed)
    if not marker:
        return ""
    start = marker.end()
    body_marker = scrubbed.find(":=", start)
    header = scrubbed[start:] if body_marker == -1 else scrubbed[start:body_marker]
    return _binder_prefix(header)


def _binder_prefix(header: str) -> str:
    stack: list[str] = []
    for index, char in enumerate(header):
        if char in "({[":
            stack.append(char)
            continue
        if char in ")}]" and stack:
            stack.pop()
            continue
        if char == ":" and not stack:
            return header[:index]
    return header


def _iter_binder_groups(header: str) -> list[tuple[str, str]]:
    groups: list[tuple[str, str]] = []
    open_to_close = {"(": ")", "{": "}", "[": "]"}
    close_to_open = {value: key for key, value in open_to_close.items()}
    stack: list[str] = []
    start_index: int | None = None
    start_char: str | None = None

    for index, char in enumerate(header):
        if char in open_to_close:
            if not stack:
                start_index = index + 1
                start_char = char
            stack.append(char)
            continue
        if char in close_to_open and stack:
            open_char = stack.pop()
            if open_char != close_to_open[char]:
                continue
            if not stack and start_index is not None and start_char is not None:
                groups.append((start_char + char, header[start_index:index]))
                start_index = None
                start_char = None
    return groups


def _split_binder(inner: str, bracket: str) -> tuple[list[str], str | None]:
    if bracket == "[]":
        parts = inner.split(":", 1)
        if len(parts) == 1:
            return [], parts[0].strip()
        return [parts[0].strip()] if parts[0].strip() else [], parts[1].strip()

    parts = inner.split(":", 1)
    if len(parts) == 1:
        return [item for item in parts[0].split() if item], None
    names_part, type_expr = parts
    names = [item for item in names_part.replace(",", " ").split() if item]
    return names, type_expr.strip()


def _is_extra_prop_assumption(binder: Binder) -> bool:
    if binder.bracket != "()":
        return False
    if not binder.type_expr:
        return False
    if len(binder.names) != 1:
        return False
    name = binder.names[0]
    if not re.fullmatch(r"h[\w']*|hyp[\w']*", name):
        return False
    return _looks_like_prop(binder.type_expr)


def _looks_like_prop(type_expr: str) -> bool:
    expr = type_expr.strip()
    if expr == "Prop":
        return True
    prop_markers = ["<", ">", "≤", "≥", "=", "∈", "∣", "∧", "∨", "¬"]
    return any(marker in expr for marker in prop_markers)


def _normalized_assumptions(normalized_intent: Mapping[str, Any]) -> list[Any]:
    assumptions = normalized_intent.get("assumptions")
    return list(assumptions) if isinstance(assumptions, list) else []


def _expected_typeclasses(normalized_intent: Mapping[str, Any]) -> set[str]:
    text_parts: list[str] = []
    for key in ("domain", "claim"):
        value = normalized_intent.get(key)
        if isinstance(value, str):
            text_parts.append(value)
    for key in ("variables", "assumptions", "formal_choices"):
        value = normalized_intent.get(key)
        if isinstance(value, list):
            text_parts.extend(str(item) for item in value)
    text = " ".join(text_parts)
    expected: set[str] = set()
    if re.search(r"\bCommGroup\b|\bcommutative group\b", text, re.IGNORECASE):
        expected.add("CommGroup")
    if re.search(r"\bGroup\b|\bgroup\b|\bgroup_theory\b", text, re.IGNORECASE):
        expected.add("Group")
    return expected


def _typeclass_name(type_expr: str) -> str | None:
    match = re.search(r"\b(CommGroup|Group|Monoid|Semigroup)\b", type_expr)
    return match.group(1) if match else None


def _matching_expected_typeclass(actual: str, expected: set[str]) -> str | None:
    if actual in expected:
        return actual
    if actual == "CommGroup" and "Group" in expected:
        return "Group"
    return None


def _is_stronger_typeclass(actual: str, expected: str) -> bool:
    return TYPECLASS_STRENGTH.get(actual, 0) > TYPECLASS_STRENGTH.get(expected, 0)
