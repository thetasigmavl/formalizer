"""Deterministic routing policy for normalization enrichment prompts."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Sequence


BASE_ONLY = "base_only"
PROBABILITY_ENRICHMENT = "probability_enrichment"

PROBABILITY_DOMAIN_TOKENS = frozenset(
    {
        "measure_theory",
        "probability",
        "random_walk",
        "stochastic_process",
    }
)
PROBABILITY_KEYWORDS = (
    "probability",
    "random walk",
    "stochastic",
    "markov",
    "p\u00f3lya",
    "polya",
    "recurrence",
    "transience",
    "almost surely",
    "with probability one",
)


@dataclass(frozen=True)
class NormalizationPolicyDecision:
    decision: str
    enrichment_prompt: str | None = None
    enrichment_domain: str | None = None
    enrichment_required: bool = False
    matched_signals: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def decide_normalization_policy(
    *,
    canonical_english: str,
    domain_hint: str | None = None,
    problem_text: str | None = None,
    base_normalized_intent: Mapping[str, Any] | None = None,
) -> NormalizationPolicyDecision:
    signals: list[str] = []
    domain_tokens = _collect_domain_tokens(domain_hint, base_normalized_intent)
    matched_domain_tokens = sorted(domain_tokens & PROBABILITY_DOMAIN_TOKENS)
    signals.extend(f"domain:{token}" for token in matched_domain_tokens)

    search_text = unicodedata.normalize(
        "NFC",
        " ".join(
            text for text in (canonical_english, problem_text) if isinstance(text, str)
        ),
    ).casefold()
    matched_keywords = [
        keyword for keyword in PROBABILITY_KEYWORDS if keyword.casefold() in search_text
    ]
    signals.extend(f"keyword:{keyword}" for keyword in matched_keywords)

    if signals:
        return NormalizationPolicyDecision(
            decision=PROBABILITY_ENRICHMENT,
            enrichment_prompt="normalizer_probability",
            enrichment_domain="probability",
            enrichment_required=True,
            matched_signals=signals,
        )
    return NormalizationPolicyDecision(decision=BASE_ONLY)


def _collect_domain_tokens(
    domain_hint: str | None,
    base_normalized_intent: Mapping[str, Any] | None,
) -> set[str]:
    tokens = _domain_tokens(domain_hint)
    if not isinstance(base_normalized_intent, Mapping):
        return tokens
    tokens.update(_domain_tokens(base_normalized_intent.get("domain")))
    semantic_ir = base_normalized_intent.get("semantic_ir")
    if isinstance(semantic_ir, Mapping):
        domain_tags = semantic_ir.get("domain_tags")
        if isinstance(domain_tags, Sequence) and not isinstance(
            domain_tags,
            (str, bytes, bytearray),
        ):
            for tag in domain_tags:
                tokens.update(_domain_tokens(tag))
    return tokens


def _domain_tokens(value: Any) -> set[str]:
    if value is None:
        return set()
    parts = re.split(r"[^A-Za-z0-9]+", str(value).casefold())
    tokens = {part for part in parts if part}
    joined = "_".join(parts)
    if joined:
        tokens.add(joined)
    if {"random", "walk"} <= tokens:
        tokens.add("random_walk")
    if {"stochastic", "process"} <= tokens:
        tokens.add("stochastic_process")
    if {"measure", "theory"} <= tokens:
        tokens.add("measure_theory")
    return tokens
