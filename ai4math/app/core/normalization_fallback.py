"""Deterministic fallback normalized intent for base normalizer failures."""

from __future__ import annotations

import re
from typing import Any, Mapping

from app.llm.schemas import NormalizerResponse
from app.validation.semantic_ir import SEMANTIC_IR_VERSION


JsonDict = dict[str, Any]
NORMALIZER_BASE_FALLBACK_CODE = "normalizer_base_fallback"
NORMALIZER_BASE_FAILED_CODE = "normalizer_base_failed"


def build_fallback_normalized_intent(
    *,
    original_problem: str,
    canonical_english: str,
    domain_hint: str | None,
    provider_error_details: Mapping[str, Any] | None = None,
) -> JsonDict:
    """Return a schema-safe low-confidence normalized intent.

    This function is intentionally deterministic and never calls an LLM. It
    records that structured normalization failed and preserves the canonical
    statement as the only claim-level contract.
    """

    details = dict(provider_error_details or {})
    error_type = str(
        details.get("error_type")
        or details.get("provider_error_type")
        or "normalizer_base_failed"
    )
    domain = _infer_domain(
        canonical_english=canonical_english,
        original_problem=original_problem,
        domain_hint=domain_hint,
    )
    canonical = str(canonical_english or original_problem or "").strip()
    original = str(original_problem or canonical_english or "").strip()
    semantic_ir = _fallback_semantic_ir(
        canonical_statement=canonical,
        source_text=original,
        domain=domain,
        error_type=error_type,
    )
    response = NormalizerResponse.from_dict(
        {
            "domain": domain,
            "variables": [],
            "assumptions": [],
            "claim": canonical,
            "formal_choices": [
                "Deterministic fallback normalized intent; base LLM normalizer failed.",
                "No variables, assumptions, or modeling choices were inferred.",
                "Use canonical English as the claim and require conservative human review.",
            ],
            "ambiguities": [
                "Base normalizer failed; structured mathematical intent is unavailable.",
                "Variables, assumptions, quantifiers, and Lean modeling choices require human review.",
            ],
            "confidence": 0.0,
            "semantic_ir": semantic_ir,
            "semantic_ir_warnings": [
                f"{NORMALIZER_BASE_FALLBACK_CODE}: base normalizer failed; using deterministic low-confidence fallback.",
                f"{NORMALIZER_BASE_FAILED_CODE}: {error_type}",
            ],
        }
    )
    data = response.to_dict()
    data["normalizer_fallback"] = {
        "used": True,
        "reason": NORMALIZER_BASE_FALLBACK_CODE,
        "error_type": error_type,
    }
    return data


def _fallback_semantic_ir(
    *,
    canonical_statement: str,
    source_text: str,
    domain: str,
    error_type: str,
) -> JsonDict:
    statement = canonical_statement or source_text or "Unknown theorem statement"
    return {
        "theorem_id": "normalizer_base_fallback",
        "source_text": source_text or statement,
        "canonical_statement": statement,
        "domain_tags": _semantic_ir_domain_tags(domain),
        "variables": [],
        "quantifiers": [
            {
                "kind": "unspecified",
                "variables": ["statement"],
                "scope": "entire canonical statement",
                "order": 1,
                "condition": "base normalizer failed; quantifier structure requires human review",
            }
        ],
        "assumptions": [],
        "conclusion": {
            "kind": "unknown_statement",
            "statement": statement,
            "strength": "exact",
            "variables": [],
        },
        "theorem_family": "unknown",
        "ambiguity_notes": [
            {
                "topic": "normalizer_base_fallback",
                "description": (
                    "Base normalizer failed; semantic structure is incomplete "
                    "and must be reviewed by a human."
                ),
                "severity": "high",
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
            "Require human review because base normalization failed.",
        ],
        "validation_expectations": {
            "required_assumption_kinds": [],
            "expected_conclusion_kinds": ["unknown_statement"],
            "forbidden_strengthenings": ["adding assumptions not in the original statement"],
            "forbidden_weakenings": ["dropping part of the canonical statement"],
            "small_model_expectations": [],
            "requires_human_ambiguity_resolution": True,
        },
        "version": SEMANTIC_IR_VERSION,
        "metadata": {
            "origin": NORMALIZER_BASE_FALLBACK_CODE,
            "error_type": error_type,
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

    text = f"{canonical_english} {original_problem}".lower()
    keyword_domains = (
        ("number_theory", ("integer", "natural number", "divisible", "prime", "odd", "even")),
        ("group_theory", ("group", "subgroup", "homomorphism", "identity", "inverse")),
        ("topology", ("topological", "compact", "continuous", "hausdorff", "open set")),
        ("probability", ("probability", "random walk", "stochastic", "markov", "almost surely")),
        ("analysis", ("real-valued", "sequence", "limit", "continuous function", "derivative")),
        ("geometry", ("triangle", "circle", "angle", "parallel", "perpendicular")),
    )
    for domain, keywords in keyword_domains:
        if any(keyword in text for keyword in keywords):
            return domain
    return "unknown"


def _normalize_domain(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = re.sub(r"[^a-z0-9_]+", "_", str(value).strip().lower()).strip("_")
    return normalized or None


def _semantic_ir_domain_tags(domain: str) -> list[str]:
    return ["logic"] if domain in {"unknown", "general"} else [domain]


__all__ = [
    "NORMALIZER_BASE_FAILED_CODE",
    "NORMALIZER_BASE_FALLBACK_CODE",
    "build_fallback_normalized_intent",
]
