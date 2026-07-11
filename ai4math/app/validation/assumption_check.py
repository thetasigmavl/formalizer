"""Hidden-assumption checks over Lean theorem binders."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

from app.lean.sanitizer import strip_comments_and_strings
from app.validation.taxonomy import DRIFT_CATEGORIES


JsonDict = dict[str, Any]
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
    evidence: Any | None = None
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
    assumptions_complete = _normalized_assumptions_are_complete(normalized_intent)

    for binder in binders:
        if not _is_extra_prop_assumption(binder):
            continue
        if _is_allowed_positive_integer_assumption(
            binder=binder,
            normalized_intent=normalized_intent,
        ):
            continue
        explicitly_excluded = _explicitly_excluded_positive_assumption(
            binder,
            normalized_intent,
        )
        match_status = _explicit_assumption_match_status(
            binder,
            normalized_assumptions,
            assumptions_complete=assumptions_complete,
        )
        if match_status == "matched":
            continue
        uncertain = match_status == "uncertain" and not explicitly_excluded
        drifts.append(
            Drift(
                category="extra_assumption",
                message=(
                    "Lean proposition-valued binder may be an equivalent source "
                    "assumption, but equivalence could not be established."
                    if uncertain
                    else "Lean theorem includes an extra proposition-valued assumption."
                ),
                evidence=(
                    {
                        "code": "uncertain_assumption_equivalence",
                        "binder": binder.raw,
                        "normalized_assumptions_complete": assumptions_complete,
                    }
                    if uncertain
                    else binder.raw
                ),
                severity="warning" if uncertain else "fail",
            )
        )

    expected_typeclasses = _expected_typeclasses(normalized_intent)
    for binder in binders:
        if _is_finiteness_typeclass(binder.type_expr or ""):
            if not _normalized_requires_finiteness(normalized_intent):
                uncertain = not assumptions_complete
                drifts.append(
                    Drift(
                        category="extra_assumption",
                        message=(
                            "Lean theorem adds a finiteness typeclass not found "
                            "in normalized intent."
                        ),
                        evidence=(
                            {
                                "code": "uncertain_finiteness_assumption",
                                "binder": binder.raw,
                                "normalized_assumptions_complete": False,
                            }
                            if uncertain
                            else binder.raw
                        ),
                        severity="warning" if uncertain else "fail",
                    )
                )
            continue
        actual_class = _typeclass_name(binder.type_expr or "")
        if actual_class is None:
            continue
        expected_class = _matching_expected_typeclass(actual_class, expected_typeclasses)
        if expected_class is None:
            if actual_class in {"CommGroup", "Group"} and not expected_typeclasses:
                uncertain = not assumptions_complete
                drifts.append(
                    Drift(
                        category="extra_assumption",
                        message="Lean theorem adds a group typeclass not found in normalized intent.",
                        evidence=(
                            {
                                "code": "uncertain_typeclass_assumption",
                                "binder": binder.raw,
                                "normalized_assumptions_complete": False,
                            }
                            if uncertain
                            else binder.raw
                        ),
                        severity="warning" if uncertain else "fail",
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


def _is_allowed_positive_integer_assumption(
    *,
    binder: Binder,
    normalized_intent: Mapping[str, Any],
) -> bool:
    if not binder.type_expr:
        return False
    variable_name = _positive_assumption_variable(binder.type_expr)
    if variable_name is None:
        return False
    return variable_name in _normalized_positive_integer_variables(normalized_intent)


def _positive_assumption_variable(type_expr: str) -> str | None:
    match = re.search(r"\b0\s*<\s*([A-Za-z_][A-Za-z0-9_']*)\b", type_expr)
    if match:
        return match.group(1)
    match = re.search(r"\b([A-Za-z_][A-Za-z0-9_']*)\s*>\s*0\b", type_expr)
    if match:
        return match.group(1)
    return None


def _explicitly_excluded_positive_assumption(
    binder: Binder,
    normalized_intent: Mapping[str, Any],
) -> bool:
    variable_name = _positive_assumption_variable(binder.type_expr or "")
    if variable_name is None:
        return False
    claim_parts = [str(normalized_intent.get("claim") or "")]
    semantic_ir = normalized_intent.get("semantic_ir") or normalized_intent.get(
        "expected_ir"
    )
    if isinstance(semantic_ir, Mapping):
        conclusion = semantic_ir.get("conclusion")
        if isinstance(conclusion, Mapping):
            claim_parts.append(str(conclusion.get("statement") or ""))
        elif isinstance(conclusion, str):
            claim_parts.append(conclusion)
    claim = " ".join(claim_parts)
    name = re.escape(variable_name)
    explicitly_unrestricted = bool(
        re.search(
            rf"\b(?:every|all)\s+natural\s+numbers?\s+{name}\b",
            claim,
            re.IGNORECASE,
        )
    )
    if not explicitly_unrestricted:
        return False
    return not bool(
        re.search(
            rf"\bpositive\b[^.;,\n]{{0,40}}\b{name}\b|"
            rf"\b{name}\b[^.;,\n]{{0,40}}\bpositive\b",
            claim,
            re.IGNORECASE,
        )
    )


def _normalized_positive_integer_variables(
    normalized_intent: Mapping[str, Any],
) -> set[str]:
    variables = normalized_intent.get("variables")
    if not isinstance(variables, list):
        return set()
    explicit_text = _normalized_positive_integer_evidence_text(normalized_intent)
    names: set[str] = set()
    for variable in variables:
        if not isinstance(variable, Mapping):
            continue
        name = str(variable.get("name") or "")
        if not name:
            continue
        type_expr = str(variable.get("type") or "")
        role = str(variable.get("role") or "")
        if _mentions_positive_integer_type(type_expr) or _mentions_positive_integer_type(role):
            names.add(name)
            continue
        variable_text = " ".join([role, explicit_text])
        if _mentions_positive_integer_variable(variable_text, name):
            names.add(name)
    return names


def _normalized_positive_integer_evidence_text(
    normalized_intent: Mapping[str, Any],
) -> str:
    parts: list[str] = []
    for key in ("assumptions", "formal_choices"):
        value = normalized_intent.get(key)
        if isinstance(value, list):
            parts.extend(str(item) for item in value)
    return " ".join(parts)


def _mentions_positive_integer_variable(text: str, variable_name: str) -> bool:
    lowered = text.lower()
    name = re.escape(variable_name.lower())
    if "positive modifies" in lowered and "not the count" in lowered:
        return False
    if _mentions_integer_type(lowered) and (
        re.search(rf"\b0\s*<\s*{name}\b", lowered)
        or re.search(rf"\b{name}\s*>\s*0\b", lowered)
        or re.search(rf"\b{name}\b[^.;,\n]{{0,40}}\bpositive\b", lowered)
        or re.search(rf"\bpositive\b[^.;,\n]{{0,40}}\b{name}\b", lowered)
    ):
        return True
    return bool(
        re.search(rf"\b{name}\b[^.;,\n]{{0,40}}\bpositive\s+(?:integer|int)\b", lowered)
        or re.search(rf"\bpositive\s+(?:integer|int)\b[^.;,\n]{{0,40}}\b{name}\b", lowered)
        or re.search(rf"\b0\s*<\s*{name}\b", lowered)
        or re.search(rf"\b{name}\s*>\s*0\b", lowered)
    )


def _mentions_positive_integer_type(text: str) -> bool:
    lowered = text.lower()
    return bool(
        re.search(r"\bpositive\s+(?:integer|integers|int)\b", lowered)
        or re.search(r"\b(?:integer|int)\b[^.;,\n]{0,40}\bpositive\b", lowered)
    )


def _mentions_integer_type(text: str) -> bool:
    return bool(re.search(r"\b(?:int|integer|integers)\b", text, re.IGNORECASE))


def _looks_like_prop(type_expr: str) -> bool:
    expr = type_expr.strip()
    if expr == "Prop":
        return True
    prop_markers = ["<", ">", "≤", "≥", "=", "∈", "∣", "∧", "∨", "¬"]
    return any(marker in expr for marker in prop_markers)


def _normalized_assumptions(normalized_intent: Mapping[str, Any]) -> list[Any]:
    assumptions = normalized_intent.get("assumptions")
    return list(assumptions) if isinstance(assumptions, list) else []


def _normalized_assumptions_are_complete(
    normalized_intent: Mapping[str, Any],
) -> bool:
    if not isinstance(normalized_intent.get("assumptions"), list):
        return False
    normalization = normalized_intent.get("normalization")
    if isinstance(normalization, Mapping):
        if str(normalization.get("mode") or "").lower() == "deterministic":
            return False
    warnings = normalized_intent.get("semantic_ir_warnings")
    if isinstance(warnings, str):
        warning_text = warnings.lower()
    elif isinstance(warnings, list):
        warning_text = " ".join(str(item) for item in warnings).lower()
    else:
        warning_text = ""
    return not any(
        marker in warning_text
        for marker in (
            "deterministic_normalizer",
            "assumption incomplete",
            "assumptions incomplete",
            "missing assumptions",
            "malformed semantic",
            "invalid semantic",
        )
    )


def _explicit_assumption_match_status(
    binder: Binder,
    normalized_assumptions: list[Any],
    *,
    assumptions_complete: bool,
) -> str:
    if not binder.type_expr:
        return "unmatched" if assumptions_complete else "uncertain"
    if not normalized_assumptions:
        return "unmatched" if assumptions_complete else "uncertain"
    binder_tokens = _assumption_tokens(binder.type_expr)
    if not binder_tokens:
        return "uncertain"
    proposition_candidates = 0
    for assumption in normalized_assumptions:
        assumption_text = _assumption_text(assumption)
        if not assumption_text:
            continue
        if _assumption_looks_propositional(assumption_text):
            proposition_candidates += 1
        assumption_tokens = _assumption_tokens(assumption_text)
        if not assumption_tokens:
            continue
        if _positive_assumption_matches(binder.type_expr, assumption_text):
            return "matched"
        if _numeric_bound_assumption_matches(
            binder.type_expr,
            assumption_text,
            binder_tokens=binder_tokens,
            assumption_tokens=assumption_tokens,
        ):
            return "matched"
        if _normalized_assumption_surface(binder.type_expr) == _normalized_assumption_surface(
            assumption_text
        ):
            return "matched"
    if proposition_candidates:
        return "uncertain"
    return "unmatched" if assumptions_complete else "uncertain"


def _assumption_text(value: Any) -> str:
    if isinstance(value, Mapping):
        for key in ("statement", "claim", "description", "natural_language"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return item
        return " ".join(str(item) for item in value.values() if isinstance(item, str))
    return str(value or "")


def _assumption_tokens(value: str) -> set[str]:
    text = value.casefold()
    replacements = {
        "∀": " forall ",
        "∃": " exists ",
        "≤": " le ",
        "≥": " ge ",
        "<=": " le ",
        ">=": " ge ",
        "<": " lt ",
        ">": " gt ",
        "≠": " ne ",
        "∧": " and ",
        "∨": " or ",
        "->": " implies ",
        "→": " implies ",
    }
    for needle, replacement in replacements.items():
        text = text.replace(needle, replacement)
    token_aliases = {
        "vertices": "vertex",
        "graphs": "graph",
        "degrees": "degree",
        "neighbors": "neighbor",
        "adjacent": "adj",
        "adjacency": "adj",
        "adj": "adj",
    }
    ignored = {
        "a",
        "an",
        "and",
        "are",
        "at",
        "by",
        "every",
        "for",
        "forall",
        "has",
        "have",
        "if",
        "in",
        "is",
        "of",
        "or",
        "the",
        "then",
        "to",
        "with",
    }
    tokens: set[str] = set()
    for token in re.findall(r"[A-Za-z0-9_']+", text):
        if len(token) == 1 and not token.isdigit():
            continue
        normalized = token_aliases.get(token, token)
        if normalized in ignored:
            continue
        tokens.add(normalized)
    return tokens


def _positive_assumption_matches(binder_expr: str, assumption_text: str) -> bool:
    binder_variable = _positive_assumption_variable(binder_expr)
    if binder_variable is None:
        return False
    assumption_variable = _positive_assumption_variable(assumption_text)
    if assumption_variable is not None:
        return binder_variable == assumption_variable
    return bool(
        re.search(
            rf"\b{re.escape(binder_variable)}\b[^.;,\n]{{0,40}}\bpositive\b",
            assumption_text,
            re.IGNORECASE,
        )
        or re.search(
            rf"\bpositive\b[^.;,\n]{{0,40}}\b{re.escape(binder_variable)}\b",
            assumption_text,
            re.IGNORECASE,
        )
    )


def _normalized_assumption_surface(value: str) -> str:
    text = value.casefold()
    for old, new in {
        "≤": "<=",
        "≥": ">=",
        "→": "->",
        "∀": "forall",
        "∃": "exists",
    }.items():
        text = text.replace(old, new)
    return re.sub(r"\s+", "", text)


def _assumption_looks_propositional(value: str) -> bool:
    lowered = value.casefold()
    return bool(
        any(marker in value for marker in ("<", ">", "≤", "≥", "=", "∈", "∣", "∧", "∨", "¬"))
        or re.search(
            r"\b(?:positive|negative|at least|at most|every|forall|exists|"
            r"degree|adjacent|distinct|finite|nonempty|non-empty)\b",
            lowered,
        )
    )


def _numeric_bound_assumption_matches(
    binder_expr: str,
    assumption_text: str,
    *,
    binder_tokens: set[str],
    assumption_tokens: set[str],
) -> bool:
    binder_numbers = set(re.findall(r"\b\d+\b", binder_expr))
    assumption_numbers = set(re.findall(r"\b\d+\b", assumption_text))
    if not binder_numbers or not assumption_numbers or not (binder_numbers & assumption_numbers):
        return False
    bound_markers = {"le", "ge", "lt", "gt", "least", "greater", "less", "degree"}
    if not (binder_tokens & bound_markers) or not (assumption_tokens & bound_markers):
        return False
    return bool(binder_tokens & assumption_tokens)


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


def _is_finiteness_typeclass(type_expr: str) -> bool:
    return bool(re.search(r"\b(?:Fintype|Finite)\b", type_expr))


def _normalized_requires_finiteness(normalized_intent: Mapping[str, Any]) -> bool:
    text_parts: list[str] = []
    for key in ("domain", "claim"):
        value = normalized_intent.get(key)
        if isinstance(value, str):
            text_parts.append(value)
    for key in ("variables", "assumptions", "formal_choices", "ambiguities"):
        value = normalized_intent.get(key)
        if isinstance(value, list):
            text_parts.extend(str(item) for item in value)
    semantic_ir = normalized_intent.get("semantic_ir")
    if isinstance(semantic_ir, Mapping):
        for key in ("assumptions", "conclusion", "validation_expectations"):
            value = semantic_ir.get(key)
            if isinstance(value, str):
                text_parts.append(value)
            elif isinstance(value, list):
                text_parts.extend(str(item) for item in value)
            elif isinstance(value, Mapping):
                text_parts.extend(str(item) for item in value.values())
    text = " ".join(text_parts)
    return _mentions_finiteness(text)


def _mentions_finiteness(text: str) -> bool:
    return bool(
        re.search(r"\bfinite(?:ness)?\b", text, re.IGNORECASE)
        or re.search(r"\bFintype\b|\bFinite\b", text)
    )


def _matching_expected_typeclass(actual: str, expected: set[str]) -> str | None:
    if actual in expected:
        return actual
    if actual == "CommGroup" and "Group" in expected:
        return "Group"
    return None


def _is_stronger_typeclass(actual: str, expected: str) -> bool:
    return TYPECLASS_STRENGTH.get(actual, 0) > TYPECLASS_STRENGTH.get(expected, 0)
