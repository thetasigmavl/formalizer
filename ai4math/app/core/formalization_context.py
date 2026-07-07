"""Compact formalizer input construction.

The live formalizer should receive a small, task-specific context. Domain
knowledge here is selected as data from normalized intent, retrieval output, and
locally maintained Mathlib hint tables; the pipeline still follows one shared
formalization path for every domain.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from app.lean.imports import plan_generated_imports
from app.retrieval.semantic_ir import DOMAIN_RETRIEVAL_HINTS


JsonDict = dict[str, Any]

SEMANTIC_IR_FORMALIZER_KEYS = {
    "domain_tags",
    "variables",
    "quantifiers",
    "assumptions",
    "conclusion",
    "mathlib_hints",
    "target_lean_shape_hints",
    "validation_expectations",
}
MAX_RETRIEVED_CANDIDATES = 5
MAX_RETRIEVED_CONTEXT_CHARS = 1800
MAX_RETRIEVED_FIELD_CHARS = 260
MAX_LIST_ITEMS = 8
MAX_TEXT_CHARS = 600


def build_formalization_context(
    *,
    original_problem: str,
    canonical_english: str,
    normalized_intent: Mapping[str, Any] | None,
    retrieved_candidates: Iterable[Mapping[str, Any]] | None,
    domain_hint: str | None = None,
) -> JsonDict:
    """Build compact, verified context for the formalizer prompt."""

    normalized = normalized_intent if isinstance(normalized_intent, Mapping) else {}
    semantic_ir = _semantic_ir(normalized)
    domain_tags = _domain_tags(normalized, semantic_ir, domain_hint)
    retrieval_context = compress_retrieved_candidates_for_formalizer(
        list(retrieved_candidates or [])
    )

    constraints = _bounded_unique(
        [
            *_semantic_list(semantic_ir.get("quantifiers")),
            *_semantic_list(semantic_ir.get("assumptions")),
            *_semantic_conclusion_items(semantic_ir.get("conclusion")),
            *_string_list(normalized.get("assumptions")),
        ],
        limit=MAX_LIST_ITEMS,
    )
    ambiguity_notes = _bounded_unique(
        [
            *_semantic_list(semantic_ir.get("ambiguity_notes")),
            *_string_list(normalized.get("ambiguities")),
            *_domain_ambiguity_notes(
                domain_tags,
                canonical_english,
                normalized,
                semantic_ir,
            ),
        ],
        limit=MAX_LIST_ITEMS,
    )
    mathlib_hints = _mathlib_hints(semantic_ir)
    verified_import_hints = _bounded_unique(
        [
            *mathlib_hints.get("imports", []),
            *_domain_hint_values(domain_tags, "imports"),
            *_retrieved_values(retrieval_context, "import_module"),
        ],
        limit=MAX_LIST_ITEMS,
    )
    verified_api_hints = _bounded_unique(
        [
            *mathlib_hints.get("api_names", []),
            *mathlib_hints.get("theorem_names", []),
            *mathlib_hints.get("structures", []),
            *_retrieved_values(retrieval_context, "name"),
        ],
        limit=MAX_LIST_ITEMS,
    )
    candidate_api_hints = _bounded_unique(
        [
            *_domain_hint_values(domain_tags, "api_names"),
        ],
        limit=MAX_LIST_ITEMS,
    )
    target_shape_hints = _bounded_unique(
        [
            *_semantic_list(semantic_ir.get("target_lean_shape_hints")),
            *_string_list(normalized.get("formal_choices")),
        ],
        limit=MAX_LIST_ITEMS,
    )
    context_warnings = _context_warnings(
        domain_tags,
        semantic_ir,
        canonical_english=canonical_english,
        normalized_intent=normalized,
    )

    return _drop_empty(
        {
            "domain_tags": domain_tags,
            "required_semantic_constraints": constraints,
            "forbidden_patterns": _forbidden_patterns(domain_tags),
            "verified_import_hints": verified_import_hints,
            "verified_api_hints": verified_api_hints,
            "candidate_api_hints": candidate_api_hints,
            "preferred_statement_shapes": _preferred_statement_shapes(
                domain_tags,
                canonical_english,
                normalized,
                semantic_ir,
            ),
            "validation_friendly_shapes": _validation_friendly_shapes(
                domain_tags,
                canonical_english,
                normalized,
                semantic_ir,
            ),
            "target_shape_hints": target_shape_hints,
            "ambiguity_notes": ambiguity_notes,
            "context_warnings": context_warnings,
        }
    )


def compact_normalized_intent_for_formalizer(
    normalized_intent: Mapping[str, Any] | None,
) -> JsonDict:
    """Keep only formalizer-relevant normalized intent fields."""

    if not isinstance(normalized_intent, Mapping):
        return {}
    compact: JsonDict = {}
    for key in (
        "domain",
        "variables",
        "assumptions",
        "claim",
        "formal_choices",
        "ambiguities",
        "confidence",
        "semantic_ir_warnings",
    ):
        if key not in normalized_intent:
            continue
        value = normalized_intent.get(key)
        if key == "variables" and isinstance(value, list):
            compact[key] = [_compact_variable(item) for item in value[:12]]
        elif key in {"assumptions", "formal_choices", "ambiguities", "semantic_ir_warnings"}:
            compact[key] = _bounded_unique(_string_list(value), limit=MAX_LIST_ITEMS)
        elif key == "claim" and isinstance(value, str):
            compact[key] = _truncate(value, MAX_TEXT_CHARS)
        else:
            compact[key] = value

    semantic_ir = _semantic_ir(normalized_intent)
    if semantic_ir:
        compact["semantic_ir"] = _drop_empty(
            {
                key: _compact_semantic_value(key, semantic_ir.get(key))
                for key in SEMANTIC_IR_FORMALIZER_KEYS
                if key in semantic_ir
            }
        )
    return _drop_empty(compact)


def compress_retrieved_candidates_for_formalizer(
    candidates: Iterable[Mapping[str, Any]],
    *,
    max_items: int = MAX_RETRIEVED_CANDIDATES,
    max_chars: int = MAX_RETRIEVED_CONTEXT_CHARS,
) -> list[JsonDict]:
    compressed: list[JsonDict] = []
    for candidate in candidates:
        item = _drop_empty(
            {
                "source": _truncate(candidate.get("source"), 80),
                "name": _truncate(candidate.get("name"), 160),
                "lean_type": _truncate(candidate.get("lean_type"), MAX_RETRIEVED_FIELD_CHARS),
                "import_module": _truncate(candidate.get("import_module"), 180),
                "score": candidate.get("score"),
                "why_relevant": _truncate(candidate.get("why_relevant"), 220),
            }
        )
        if not item:
            continue
        trial = [*compressed, item]
        if len(trial) > max_items:
            break
        if _json_chars(trial) > max_chars and compressed:
            break
        compressed.append(item)
    return compressed


def formalizer_payload_size_metadata(
    *,
    request_dict: Mapping[str, Any],
    normalized_intent: Mapping[str, Any],
    retrieved_candidates: list[Mapping[str, Any]],
    formalization_context: Mapping[str, Any],
    requested_candidate_count: int,
) -> JsonDict:
    domain_tags = formalization_context.get("domain_tags")
    return {
        "formalizer_input_chars": _json_chars(request_dict),
        "retrieved_context_chars": _json_chars(retrieved_candidates),
        "normalized_intent_chars": _json_chars(normalized_intent),
        "formalization_context_chars": _json_chars(formalization_context),
        "candidate_count_requested": requested_candidate_count,
        "formalization_context_domain_tags": (
            list(domain_tags) if isinstance(domain_tags, list) else []
        ),
    }


def _semantic_ir(normalized_intent: Mapping[str, Any]) -> JsonDict:
    for key in ("semantic_ir", "expected_ir", "semantic_ir_v1"):
        value = normalized_intent.get(key)
        if isinstance(value, Mapping):
            return dict(value)
    raw_intent = normalized_intent.get("raw_intent")
    if isinstance(raw_intent, Mapping):
        return _semantic_ir(raw_intent)
    return {}


def _domain_tags(
    normalized_intent: Mapping[str, Any],
    semantic_ir: Mapping[str, Any],
    domain_hint: str | None,
) -> list[str]:
    raw_tags: list[Any] = []
    if domain_hint:
        raw_tags.append(domain_hint)
    domain = normalized_intent.get("domain")
    if isinstance(domain, str) and domain:
        raw_tags.append(domain)
    ir_tags = semantic_ir.get("domain_tags")
    if isinstance(ir_tags, list):
        raw_tags.extend(ir_tags)
    return _bounded_unique((str(item) for item in raw_tags if str(item).strip()), limit=8)


def _domain_hint_values(domain_tags: list[str], field_name: str) -> list[str]:
    values: list[str] = []
    for tag in domain_tags:
        hints = DOMAIN_RETRIEVAL_HINTS.get(tag)
        if hints is None:
            continue
        raw = getattr(hints, field_name, ())
        values.extend(str(item) for item in raw if str(item).strip())
    return _bounded_unique(values, limit=MAX_LIST_ITEMS)


def _mathlib_hints(semantic_ir: Mapping[str, Any]) -> dict[str, list[str]]:
    raw = semantic_ir.get("mathlib_hints")
    if not isinstance(raw, Mapping):
        return {}
    hints: dict[str, list[str]] = {}
    for key in ("imports", "namespaces", "structures", "theorem_names", "api_names", "expression_hints"):
        value = raw.get(key)
        if isinstance(value, list):
            hints[key] = _bounded_unique((str(item) for item in value), limit=MAX_LIST_ITEMS)
    return hints


def _context_warnings(
    domain_tags: list[str],
    semantic_ir: Mapping[str, Any],
    *,
    canonical_english: str = "",
    normalized_intent: Mapping[str, Any] | None = None,
) -> list[str]:
    warnings: list[str] = []
    for tag in domain_tags:
        hints = DOMAIN_RETRIEVAL_HINTS.get(tag)
        if hints is not None:
            warnings.extend(hints.missing_api)
    validation = semantic_ir.get("validation_expectations")
    if isinstance(validation, Mapping):
        if validation.get("requires_human_ambiguity_resolution") is True:
            warnings.append("Human ambiguity resolution is required before trust.")
    if _graph_cycle_missing_finiteness_signal(
        domain_tags,
        _context_text(canonical_english, normalized_intent or {}, semantic_ir),
    ):
        warnings.append(
            "Graph cycle/min-degree source lacks finite graph signal; do not add Fintype automatically."
        )
    warnings.append("Candidate API hints are not verified APIs.")
    warnings.append("Avoid APIs needing source-absent typeclass/instance assumptions.")
    return _bounded_unique(warnings, limit=MAX_LIST_ITEMS)


def _domain_ambiguity_notes(
    domain_tags: list[str],
    canonical_english: str,
    normalized_intent: Mapping[str, Any],
    semantic_ir: Mapping[str, Any],
) -> list[str]:
    text = _context_text(canonical_english, normalized_intent, semantic_ir)
    if not _graph_cycle_missing_finiteness_signal(domain_tags, text):
        return []
    return [
        (
            "Original graph-cycle statement appears underspecified: finite graph "
            "or an equivalent condition is not explicit."
        )
    ]


def _forbidden_patterns(domain_tags: list[str]) -> list[str]:
    patterns = [
        "no True/False/vacuous conclusion",
        "no fresh Is*/Has* predicate erasure",
        "no source-absent assumptions",
        "no stronger typeclasses/structures",
    ]
    tag_set = set(domain_tags)
    if tag_set & {"probability", "random_walk", "measure_theory"}:
        patterns.append(
            "preserve probability law/measure/almost-sure content"
        )
    if "graph_theory" in tag_set:
        patterns.append(
            "preserve graph objects, degree/edge hypotheses, cycles/cliques"
        )
    if "topology" in tag_set:
        patterns.append(
            "preserve topology, continuity, compactness, sets/functions"
        )
    if tag_set & {"group_theory", "abstract_algebra", "ring_theory"}:
        patterns.append("do not strengthen Group to CommGroup")
    return patterns


def _preferred_statement_shapes(
    domain_tags: list[str],
    canonical_english: str,
    normalized_intent: Mapping[str, Any],
    semantic_ir: Mapping[str, Any],
) -> list[str]:
    text = _context_text(canonical_english, normalized_intent, semantic_ir)
    shapes = [
        "keep main conclusion visible",
        "use direct Mathlib structures, not auxiliary predicates",
    ]
    if _mentions_graph_cycle(domain_tags, text):
        shapes.append(
            "graph cycle: prefer verified SimpleGraph walk/cycle surface"
        )
        shapes.append(
            "graph degree: avoid source-absent finite/decidable instances"
        )
    if "topology" in set(domain_tags) and _contains_any(text, ("compact", "continuous", "image")):
        shapes.append(
            "compact image: keep Continuous/IsCompact/Set.image visible"
        )
    if set(domain_tags) & {"group_theory", "abstract_algebra"} and _contains_any(
        text,
        ("inverse", "identity", "group"),
    ):
        shapes.append("group: keep Group, multiplication, inverse, identity visible")
    return _bounded_unique(shapes, limit=MAX_LIST_ITEMS)


def _validation_friendly_shapes(
    domain_tags: list[str],
    canonical_english: str,
    normalized_intent: Mapping[str, Any],
    semantic_ir: Mapping[str, Any],
) -> list[str]:
    text = _context_text(canonical_english, normalized_intent, semantic_ir)
    shapes = [
        "prefer direct validated surface over indirect helper witnesses",
        "indirect encoding: explain modeling and lower confidence",
    ]
    if _mentions_graph_cycle(domain_tags, text):
        graph_cycle_shape = (
            "graph cycle surface: ∃ v : V, ∃ p : G.Walk v v, p.IsCycle"
        )
        if _verified_by_import_catalog(graph_cycle_shape):
            shapes.append(graph_cycle_shape)
        shapes.append(
            "degree>=2 may use two distinct adjacent neighbors to avoid extra instances"
        )
    if set(domain_tags) & {"probability", "random_walk"}:
        shapes.append(
            "preserve law, recurrence/transience, dimension, almost-sure content"
        )
    return _bounded_unique(shapes, limit=MAX_LIST_ITEMS)


def _compact_variable(value: Any) -> JsonDict:
    if not isinstance(value, Mapping):
        return {"raw": _truncate(str(value), 120)}
    result: JsonDict = {}
    for key in ("name", "type", "role"):
        if key in value:
            result[key] = _truncate(value.get(key), 120)
    return _drop_empty(result)


def _context_text(
    canonical_english: str,
    normalized_intent: Mapping[str, Any],
    semantic_ir: Mapping[str, Any],
) -> str:
    parts: list[str] = [canonical_english]
    for key in ("claim", "assumptions", "formal_choices", "ambiguities"):
        value = normalized_intent.get(key)
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, list):
            parts.extend(str(item) for item in value)
    conclusion = semantic_ir.get("conclusion")
    if isinstance(conclusion, Mapping):
        parts.extend(str(value) for value in conclusion.values())
    elif isinstance(conclusion, str):
        parts.append(conclusion)
    return " ".join(parts).lower()


def _mentions_graph_cycle(domain_tags: list[str], text: str) -> bool:
    return "graph_theory" in set(domain_tags) and _contains_any(
        text,
        ("cycle", "circuit", "walk"),
    )


def _graph_cycle_missing_finiteness_signal(domain_tags: list[str], text: str) -> bool:
    if not _mentions_graph_cycle(domain_tags, text):
        return False
    if re.search(r"\bfinite(?:ness)?\b|\bfintype\b", text, re.IGNORECASE):
        return False
    return bool(
        "degree" in text
        and (
            "at least 2" in text
            or "at least two" in text
            or "degree ≥ 2" in text
            or "degree >= 2" in text
        )
    )


def _contains_any(text: str, needles: tuple[str, ...]) -> bool:
    return any(needle.lower() in text for needle in needles)


def _verified_by_import_catalog(lean_surface: str) -> bool:
    probe = (
        "set_option autoImplicit false\n\n"
        "theorem formalizer_context_import_probe "
        "{V : Type*} (G : SimpleGraph V) : "
        f"{lean_surface} := by\n  sorry"
    )
    result = plan_generated_imports(probe)
    return (
        "Mathlib.Combinatorics.SimpleGraph.Walks.Basic" in result.modules
        and "Mathlib.Combinatorics.SimpleGraph.Paths" in result.modules
    )


def _compact_semantic_value(key: str, value: Any) -> Any:
    if key == "variables" and isinstance(value, list):
        return [_compact_variable(item) for item in value[:12]]
    if key in {"quantifiers", "assumptions", "target_lean_shape_hints"}:
        return _bounded_unique(_semantic_list(value), limit=MAX_LIST_ITEMS)
    if key == "mathlib_hints":
        return _mathlib_hints({"mathlib_hints": value})
    if key == "validation_expectations" and isinstance(value, Mapping):
        return {
            str(k): _truncate(v, 160) if isinstance(v, str) else v
            for k, v in list(value.items())[:8]
        }
    if key == "conclusion":
        return _compact_conclusion(value)
    return value


def _compact_conclusion(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _drop_empty(
            {
                str(key): _truncate(item, MAX_TEXT_CHARS)
                if isinstance(item, str)
                else item
                for key, item in list(value.items())[:8]
            }
        )
    if isinstance(value, str):
        return _truncate(value, MAX_TEXT_CHARS)
    return value


def _semantic_conclusion_items(value: Any) -> list[str]:
    if isinstance(value, Mapping):
        return [_truncate(str(item), 220) for item in value.values() if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [_truncate(value, 220)]
    return []


def _semantic_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [_truncate(str(item), 220) for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [_truncate(value, 220)]
    return []


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [_truncate(str(item), 220) for item in value if str(item).strip()]
    return []


def _retrieved_values(candidates: list[Mapping[str, Any]], key: str) -> list[str]:
    return _bounded_unique(
        (str(candidate.get(key)) for candidate in candidates if candidate.get(key)),
        limit=MAX_LIST_ITEMS,
    )


def _bounded_unique(values: Iterable[str], *, limit: int) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        item = str(value).strip()
        if not item or item in seen:
            continue
        seen.add(item)
        result.append(item)
        if len(result) >= limit:
            break
    return result


def _drop_empty(data: Mapping[str, Any]) -> JsonDict:
    return {
        str(key): value
        for key, value in data.items()
        if value not in (None, "", [], {})
    }


def _truncate(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "..."


def _json_chars(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str))
