# Retrieval Agent Guide

`app/retrieval` provides mathematical memory. It supplies trusted examples,
related Lean declarations, theorem names, and candidate context to the
formalizer.

## Retrieval Priority

Use this priority order:

1. Human-accepted local database
2. Optional external Loogle retrieval when configured
3. Automatically validated but unconfirmed examples as weak context only
4. Future pgvector/embedding similarity over human-accepted examples
5. Future LeanSearch or local Mathlib declaration search

Never promote unreviewed synthetic examples to trusted context.

## Retriever Input

```json
{
  "canonical_english": "For every natural number n, ...",
  "domain": "number_theory",
  "normalized_intent": {
    "variables": [],
    "assumptions": [],
    "claim": "..."
  },
  "top_k": 10
}
```

## Retriever Output

```json
{
  "candidates": [
    {
      "source": "trusted_db",
      "name": "number_theory_sum_first_n_odd_numbers",
      "lean_type": "theorem ...",
      "import_module": "Mathlib",
      "score": 0.87,
      "why_relevant": "same finite sum shape"
    }
  ]
}
```

## External Search

When integrating LeanSearch, Loogle, or similar tools:

- isolate HTTP clients
- add timeouts
- cache responses when possible
- store raw result payloads
- normalize results into the common candidate schema

If an external service fails, record the failure and continue with local
retrieval if possible.

## Context Compression

Do not dump large search results into the formalizer. Compress retrieved items
to:

- theorem or declaration name
- Lean type
- source
- relevance reason
- import module if known

## Matching Responsibilities

Retrieval does not certify equivalence. It supplies evidence. Semantic
validation must still compare the final generated statement against the original
intent.
