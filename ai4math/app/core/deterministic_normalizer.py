"""Deterministic normalized intent for the live formalization path."""

from __future__ import annotations

import re
from typing import Any

from app.llm.schemas import NormalizerResponse
from app.validation.semantic_ir import SEMANTIC_IR_VERSION


JsonDict = dict[str, Any]
DETERMINISTIC_NORMALIZER_CODE = "deterministic_normalizer"
LLM_NORMALIZER_NOT_BLOCKING_CODE = "llm_normalizer_not_blocking"


def build_deterministic_normalized_intent(
    *,
    original_problem: str,
    canonical_english: str,
    domain_hint: str | None = None,
) -> JsonDict:
    """Build a conservative schema-safe normalized intent without an LLM call."""

    canonical = str(canonical_english or original_problem or "").strip()
    original = str(original_problem or canonical_english or "").strip()
    domain = _infer_domain(
        canonical_english=canonical,
        original_problem=original,
        domain_hint=domain_hint,
    )
    variables = _extract_variables(f"{canonical} {original}", domain=domain)
    assumptions = _extract_assumptions(
        f"{canonical} {original}",
        variables,
        domain=domain,
    )
    semantic_ir = _semantic_ir(
        canonical_statement=canonical,
        source_text=original,
        domain=domain,
        variables=variables,
        assumptions=assumptions,
    )
    response = NormalizerResponse.from_dict(
        {
            "domain": domain,
            "variables": variables,
            "assumptions": assumptions,
            "claim": canonical,
            "formal_choices": [
                "Deterministic local normalization used for live formalize.",
                "The base LLM normalizer is not called on the blocking request path.",
                "No mathematical assumptions are inferred unless they match simple explicit surface patterns.",
            ],
            "ambiguities": [],
            "confidence": 0.25,
            "semantic_ir": semantic_ir,
            "semantic_ir_warnings": [
                f"{DETERMINISTIC_NORMALIZER_CODE}: live normalize used deterministic local structure.",
                f"{LLM_NORMALIZER_NOT_BLOCKING_CODE}: base LLM normalizer was skipped on the blocking request path.",
            ],
        }
    )
    data = response.to_dict()
    data["normalization"] = {
        "mode": "deterministic",
        "llm_used": False,
        "provider_call_skipped": True,
    }
    return data


def _semantic_ir(
    *,
    canonical_statement: str,
    source_text: str,
    domain: str,
    variables: list[JsonDict],
    assumptions: list[str],
) -> JsonDict:
    statement = canonical_statement or source_text or "Unknown theorem statement"
    variable_names = [str(variable["name"]) for variable in variables]
    return {
        "theorem_id": "deterministic_normalized_statement",
        "source_text": source_text or statement,
        "canonical_statement": statement,
        "domain_tags": _semantic_ir_domain_tags(domain),
        "variables": [
            {
                "name": str(variable["name"]),
                "type": str(variable["type"]),
                "role": str(variable["role"]),
                "domain": domain,
                "description": "surface-level deterministic extraction",
            }
            for variable in variables
        ],
        "quantifiers": [
            {
                "kind": "forall" if variable_names else "unspecified",
                "variables": variable_names or ["statement"],
                "scope": "surface variables in the canonical statement",
                "order": 1,
                "condition": None if variable_names else "variable structure not deterministically extracted",
            }
        ],
        "assumptions": [
            {
                "id": f"assumption_{index + 1}",
                "kind": _assumption_kind(assumption),
                "statement": assumption,
                "variables": _assumption_variables(assumption, variable_names),
                "required": True,
                "mathlib_hints": [],
            }
            for index, assumption in enumerate(assumptions)
        ],
        "conclusion": {
            "kind": "canonical_statement",
            "statement": statement,
            "strength": "exact",
            "variables": variable_names,
        },
        "theorem_family": _theorem_family(domain, statement),
        "ambiguity_notes": [
            {
                "topic": DETERMINISTIC_NORMALIZER_CODE,
                "description": (
                    "Live normalize used deterministic structure only; detailed "
                    "semantic modeling may require human review."
                ),
                "severity": "medium",
            }
        ],
        "mathlib_hints": {
            "imports": [],
            "namespaces": [],
            "structures": [],
            "theorem_names": [],
            "api_names": [],
            "expression_hints": [],
        },
        "target_lean_shape_hints": [
            "Use theorem statement with by sorry body.",
            "Do not add assumptions not present in the original statement.",
            "Preserve the canonical statement as the conclusion contract.",
        ],
        "validation_expectations": {
            "required_assumption_kinds": [],
            "expected_conclusion_kinds": ["canonical_statement"],
            "forbidden_strengthenings": ["adding assumptions not present in the original statement"],
            "forbidden_weakenings": ["dropping part of the canonical statement"],
            "small_model_expectations": [],
            "requires_human_ambiguity_resolution": True,
        },
        "version": SEMANTIC_IR_VERSION,
        "metadata": {
            "origin": DETERMINISTIC_NORMALIZER_CODE,
            "llm_used": False,
        },
    }


def _infer_domain(
    *,
    canonical_english: str,
    original_problem: str,
    domain_hint: str | None,
) -> str:
    hint = _normalize_domain(domain_hint)
    if hint:
        return hint

    text = f"{canonical_english} {original_problem}".casefold()
    keyword_domains = (
        (
            "number_theory",
            (
                "natural number",
                "integer",
                "prime",
                "divisible",
                "divides",
                "exponent",
                "odd",
                "even",
                "fermat",
            ),
        ),
        ("graph_theory", ("graph", "vertex", "edge", "clique", "cycle")),
        ("topology", ("compact", "continuous", "topological", "open set", "closed set")),
        (
            "probability",
            (
                "probability",
                "random walk",
                "stochastic",
                "almost surely",
                "with probability one",
                "markov",
                "recurrence",
                "transience",
            ),
        ),
    )
    for domain, keywords in keyword_domains:
        if any(keyword in text for keyword in keywords):
            return domain
    return "unknown"


def _extract_variables(text: str, *, domain: str) -> list[JsonDict]:
    variables: list[JsonDict] = []
    seen: set[str] = set()
    type_for_domain = "Nat" if domain == "number_theory" else "unknown"

    for pattern in (
        r"\bnatural numbers?\s+([a-z](?:\s*,\s*(?!and\b)[a-z])*(?:\s*,?\s*and\s+[a-z])?)",
        r"\bpositive integers?\s+([a-z](?:\s*,\s*(?!and\b)[a-z])*(?:\s*,?\s*and\s+[a-z])?)",
        r"\bintegers\s+([a-z](?:\s*,\s*(?!and\b)[a-z])*(?:\s*,?\s*and\s+[a-z])?)",
    ):
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            for name in _split_variable_names(match.group(1)):
                if name not in seen:
                    seen.add(name)
                    variables.append(
                        {
                            "name": name,
                            "type": "Int" if "integer" in match.group(0).casefold() else type_for_domain,
                            "role": "quantity",
                        }
                    )

    if not variables and domain == "number_theory":
        for name in ("x", "y", "z", "n"):
            if re.search(rf"\b{name}\b", text):
                variables.append({"name": name, "type": "Nat", "role": "quantity"})
                seen.add(name)

    return variables


def _extract_assumptions(
    text: str,
    variables: list[JsonDict],
    *,
    domain: str,
) -> list[str]:
    variable_names = {str(variable["name"]) for variable in variables}
    assumptions: list[str] = []
    for match in re.finditer(
        r"\b([A-Za-z][A-Za-z0-9_']*)\s*(>=|≥|>|<=|≤|<)\s*(\d+)\b",
        text,
    ):
        name, op, value = match.groups()
        if name not in variable_names:
            continue
        normalized_op = {">=": ">=", "≥": ">=", "<=": "<=", "≤": "<="}.get(op, op)
        assumptions.append(f"{name} {normalized_op} {value}")
    for match in re.finditer(
        r"\b([A-Za-z](?:\s*,\s*(?!and\b)[A-Za-z])*(?:\s*,?\s*and\s+[A-Za-z])?)\s+"
        r"(?:are|is)\s+at\s+least\s+(\d+)\b",
        text,
        flags=re.IGNORECASE,
    ):
        names, value = match.groups()
        for name in _split_variable_names(names):
            if name in variable_names:
                assumptions.append(f"{name} >= {value}")
    for match in re.finditer(
        r"\b([A-Za-z][A-Za-z0-9_']*)\s+is\s+at\s+least\s+(\d+)\b",
        text,
        flags=re.IGNORECASE,
    ):
        name, value = match.groups()
        if name in variable_names:
            assumptions.append(f"{name} >= {value}")
    lowered = text.casefold()
    if domain == "topology":
        if "compact" in lowered:
            assumptions.append("compact topological space")
        if "hausdorff" in lowered or "t2" in lowered:
            assumptions.append("Hausdorff topological space")
        if "continuous" in lowered:
            assumptions.append("Continuous f")
    if domain == "probability":
        if "probability" in lowered:
            assumptions.append("probability measure")
        if "random walk" in lowered:
            assumptions.append("simple symmetric random walk")
        if "integer lattice" in lowered or "z^d" in lowered:
            assumptions.append("integer lattice Z^d")
    assumptions.extend(_extract_conditional_antecedents(text))
    return _unique(assumptions)


def _extract_conditional_antecedents(text: str) -> list[str]:
    """Extract explicit if/then hypotheses without rewriting the theorem."""

    antecedents: list[str] = []
    normalized = " ".join(str(text or "").replace("\r\n", "\n").split())
    patterns = (
        r"\bif\s+(.{4,260}?)\s*,?\s+then\b",
        r"\bsuppose\s+(.{4,260}?)\s*,?\s+then\b",
        r"\bassume\s+(.{4,260}?)\s*,?\s+then\b",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, normalized, flags=re.IGNORECASE):
            antecedent = _clean_conditional_antecedent(match.group(1))
            if antecedent:
                antecedents.append(antecedent)
    return antecedents


def _clean_conditional_antecedent(value: str) -> str:
    text = str(value or "").strip(" ,.;:")
    text = re.sub(r"^(that|in)\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text)
    if not text:
        return ""
    if len(text) > 220:
        text = text[:219].rstrip() + "..."
    return text


def _split_variable_names(value: str) -> list[str]:
    cleaned = re.sub(r"\band\b", ",", value, flags=re.IGNORECASE)
    return [
        item
        for item in (part.strip() for part in cleaned.split(","))
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_']*", item)
    ]


def _normalize_domain(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = re.sub(r"[^a-z0-9_]+", "_", str(value).strip().lower()).strip("_")
    return normalized or None


def _semantic_ir_domain_tags(domain: str) -> list[str]:
    return ["logic"] if domain in {"unknown", "general"} else [domain]


def _assumption_kind(assumption: str) -> str:
    if re.search(r"(>=|>|≥)\s*[1-9]", assumption):
        return "lower_bound"
    if re.search(r"(<=|<|≤)\s*\d+", assumption):
        return "upper_bound"
    return "surface_assumption"


def _assumption_variables(assumption: str, variables: list[str]) -> list[str]:
    return [name for name in variables if re.search(rf"\b{re.escape(name)}\b", assumption)]


def _theorem_family(domain: str, statement: str) -> str:
    text = statement.casefold()
    if domain == "number_theory" and "odd" in text and "sum" in text:
        return "finite_sum_odd_numbers"
    if domain == "number_theory" and "fermat" in text:
        return "fermat_equation"
    if domain == "probability" and "random walk" in text:
        return "random_walk"
    return "unknown"


def _unique(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


__all__ = [
    "DETERMINISTIC_NORMALIZER_CODE",
    "LLM_NORMALIZER_NOT_BLOCKING_CODE",
    "build_deterministic_normalized_intent",
]
