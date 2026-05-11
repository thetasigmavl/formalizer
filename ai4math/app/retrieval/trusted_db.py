"""Trusted database retrieval with deterministic lexical scoring."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from app.retrieval.models import RetrievedCandidate, RetrievalRequest, TRUSTED_DB_SOURCE


JsonDict = dict[str, Any]
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_]+")
MAX_TOP_K = 20


class TrustedExampleRepository(Protocol):
    def list_accepted_formalizations(self) -> list[Mapping[str, Any]]: ...


class TrustedDBRetriever:
    """Retrieve only human-accepted formalizations from the local database."""

    def __init__(self, repository: TrustedExampleRepository) -> None:
        self.repository = repository

    def retrieve(self, request: RetrievalRequest) -> list[RetrievedCandidate]:
        top_k = _bounded_top_k(request.top_k)
        scored = [
            candidate
            for candidate in (
                self._score_example(request, example)
                for example in self.repository.list_accepted_formalizations()
            )
            if candidate.score > 0.0
        ]
        scored.sort(key=lambda item: (-item.score, item.name or ""))
        return scored[:top_k]

    def _score_example(
        self,
        request: RetrievalRequest,
        example: Mapping[str, Any],
    ) -> RetrievedCandidate:
        candidate = dict(example.get("candidate") or {})
        task = dict(example.get("task") or {})
        normalized = dict(example.get("normalized_intent") or {})
        query_text = _query_text(request)
        example_text = _example_text(candidate, task, normalized)
        query_tokens = _tokens(query_text)
        example_tokens = _tokens(example_text)
        lexical = _jaccard(query_tokens, example_tokens)

        reasons: list[str] = []
        domain_bonus = 0.0
        request_domain = (request.domain or "").strip().lower()
        example_domain = str(
            normalized.get("domain") or task.get("domain") or task.get("domain_hint") or ""
        ).strip().lower()
        if request_domain and example_domain and request_domain == example_domain:
            domain_bonus = 0.25
            reasons.append(f"same domain {request.domain}")

        claim_bonus = 0.0
        request_claim = str(request.normalized_intent.get("claim") or "")
        example_claim = str(normalized.get("claim") or "")
        claim_overlap = _jaccard(_tokens(request_claim), _tokens(example_claim))
        if claim_overlap >= 0.2:
            claim_bonus = min(0.25, claim_overlap * 0.5)
            reasons.append("overlapping normalized claim")

        theorem_name = candidate.get("theorem_name")
        name_overlap = _jaccard(_tokens(request.canonical_english), _tokens(str(theorem_name or "")))
        name_bonus = min(0.15, name_overlap * 0.3)
        if name_bonus > 0.0:
            reasons.append("theorem name shares query terms")

        score = min(1.0, lexical * 0.6 + domain_bonus + claim_bonus + name_bonus)
        if lexical > 0.0:
            reasons.append("lexical overlap with trusted theorem text")
        if not reasons:
            reasons.append("no deterministic lexical overlap")

        lean_code = str(candidate.get("lean_code") or "")
        return RetrievedCandidate(
            source=TRUSTED_DB_SOURCE,
            name=str(theorem_name) if theorem_name is not None else None,
            lean_type=_lean_summary(lean_code),
            import_module=_import_module(candidate),
            score=round(score, 4),
            why_relevant="; ".join(reasons),
            raw_result={
                "accepted_formalization_id": example.get("accepted_formalization_id"),
                "accepted_task_id": example.get("task_id"),
                "accepted_candidate_id": example.get("candidate_id"),
                "matched_tokens": sorted(query_tokens & example_tokens)[:50],
                "domain_bonus": domain_bonus,
                "claim_overlap": round(claim_overlap, 4),
                "lexical_overlap": round(lexical, 4),
            },
        )


def _bounded_top_k(top_k: int) -> int:
    return min(max(int(top_k), 0), MAX_TOP_K)


def _query_text(request: RetrievalRequest) -> str:
    normalized = request.normalized_intent
    parts: list[str] = [
        request.canonical_english,
        request.domain or "",
        str(normalized.get("claim") or ""),
    ]
    parts.extend(str(item) for item in normalized.get("formal_choices") or [])
    parts.extend(str(item) for item in normalized.get("assumptions") or [])
    for variable in normalized.get("variables") or []:
        if isinstance(variable, Mapping):
            parts.extend(str(value) for value in variable.values())
        else:
            parts.append(str(variable))
    return " ".join(parts)


def _example_text(
    candidate: Mapping[str, Any],
    task: Mapping[str, Any],
    normalized: Mapping[str, Any],
) -> str:
    parts: list[str] = [
        str(candidate.get("theorem_name") or ""),
        str(candidate.get("lean_code") or ""),
        str(task.get("canonical_english") or ""),
        str(normalized.get("domain") or task.get("domain") or task.get("domain_hint") or ""),
        str(normalized.get("claim") or ""),
    ]
    parts.extend(str(item) for item in candidate.get("formalization_notes") or [])
    parts.extend(str(item) for item in normalized.get("formal_choices") or [])
    parts.extend(str(item) for item in normalized.get("assumptions") or [])
    return " ".join(parts)


def _tokens(text: str) -> set[str]:
    return {
        token.lower()
        for token in TOKEN_PATTERN.findall(text)
        if len(token) > 1 and token.lower() not in _STOPWORDS
    }


def _jaccard(left: Iterable[str], right: Iterable[str]) -> float:
    left_set = set(left)
    right_set = set(right)
    if not left_set or not right_set:
        return 0.0
    return len(left_set & right_set) / len(left_set | right_set)


def _lean_summary(lean_code: str) -> str | None:
    stripped = lean_code.strip()
    if not stripped:
        return None
    lines = [line.rstrip() for line in stripped.splitlines()]
    theorem_index = next(
        (index for index, line in enumerate(lines) if line.lstrip().startswith("theorem ")),
        0,
    )
    summary = "\n".join(lines[theorem_index : theorem_index + 4]).strip()
    return summary[:1000] if summary else None


def _import_module(candidate: Mapping[str, Any]) -> str | None:
    imports = candidate.get("imports") or []
    if imports:
        return str(imports[0])
    lean_code = str(candidate.get("lean_code") or "")
    for line in lean_code.splitlines():
        stripped = line.strip()
        if stripped.startswith("import "):
            return stripped.removeprefix("import ").strip() or None
    return None


_STOPWORDS = {
    "and",
    "are",
    "for",
    "from",
    "the",
    "that",
    "this",
    "with",
    "every",
    "equals",
    "number",
    "natural",
}
