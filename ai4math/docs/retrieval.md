# Retrieval

## Purpose

Retrieval gives the formalizer mathematical memory. It should reduce hallucinated
Lean names, improve statement shape, and provide examples of similar
formalizations.

Retrieval is evidence, not proof of semantic correctness.

The current main retrieval path is the human-accepted local database
(`accepted_formalizations`, surfaced as `trusted_db` retrieval context).
Optional external Loogle can be enabled by configuration. pgvector, embedding
retrieval, vector similarity, LeanSearch, and live/local Mathlib declaration
search are future or offline-facing capabilities unless a deployment explicitly
adds them later.

## Retrieval Priority

```mermaid
flowchart TB
    Q["Canonical English + Normalized Intent"] --> T1["1. Trusted local examples"]
    Q --> T2["2. Optional Loogle<br/>when configured"]
    Q --> T3["3. Verified synthetic examples<br/>weak context only"]
    Q -. future .-> T4["Future pgvector / embedding similarity<br/>over accepted formalizations"]
    Q -. future .-> T5["Future LeanSearch / local Mathlib search"]

    T1 --> NORM["Normalize to common result schema"]
    T2 --> NORM
    T3 --> NORM
    T4 -. future .-> NORM
    T5 -. future .-> NORM

    NORM --> COMPRESS["Compress context"]
    COMPRESS --> FORM["Formalizer input"]
```

## Input Schema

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

## Output Schema

```json
{
  "candidates": [
    {
      "source": "trusted_db",
      "name": "number_theory_sum_first_n_odd_numbers",
      "lean_type": "theorem ...",
      "import_module": "Mathlib",
      "score": 0.87,
      "why_relevant": "same finite sum shape",
      "raw_result": {}
    }
  ]
}
```

## Context Compression

Do not pass large raw search results into prompts. Compress each result to:

- source
- theorem or declaration name
- Lean type
- import module if known
- relevance reason
- score

## Semantic IR Planning

P7C keeps the same retrieval sources and adds a semantic-IR-aware planning and
reranking layer. If normalized intent carries a valid Semantic IR object, the
retriever builds up to four deterministic subqueries from the IR's canonical
statement, Lean-shape hints, Mathlib/import/namespace/API hints, theorem
family, domains, variables, quantifiers, assumptions, conclusion, and ambiguity
notes.

Each subquery is executed through the existing trusted DB retriever and, only
when enabled by configuration, the existing external retriever. Results are
deduplicated by source/name/type/import and reranked with transparent semantic
signals such as domain match, theorem-family match, object/type overlap,
assumption and conclusion overlap, import/namespace compatibility, Mathlib API
name matches, and source priority. Trusted accepted examples remain stronger
evidence than external hints.

If Semantic IR is missing or invalid, retrieval falls back to the old
`RetrievalRequest` path and records at most a warning. Semantic retrieval
does not certify theorem equivalence and does not weaken Lean checking,
semantic validation, or human review.

## Optional Loogle And Future External Search

Optional Loogle retrieval can be enabled by configuration and should normalize
results into the same candidate schema as local retrieval. LeanSearch and
other external theorem search integrations remain deferred unless explicitly
implemented later.

External search clients should:

- use timeouts
- retry only transient failures
- cache responses when useful
- store raw payloads for reproducibility
- normalize into the common candidate schema

If optional external search fails, the pipeline should continue using local retrieval when
possible.

## Local Mathlib Search

Local search may include:

- grep or ripgrep over Mathlib source
- declaration index
- docstring index
- type-shape search if available

Local search should not block the pipeline indefinitely.

## Mathlib Grounding Roadmap

After P2C Lean runtime work, retrieval should also support validation, not only
candidate generation. The P3A target is a lightweight ARIA-style scorer:

- extract Lean/Mathlib terms from generated theorem statements
- retrieve each term's actual Mathlib definition, type, namespace, and useful
  documentation or declaration metadata
- compress the result into grounded context for the semantic critic
- surface warnings for hidden assumptions, type/term mismatches, parameter
  mistakes, model drift, and misleading compile-pass statements

This should be Mathlib-grounded evidence for validation, not automatic trust.
The final trusted write boundary remains human review. Concept/dependency
graph diagnostics are useful later as P3B, but broad multi-round repair loops
should wait until Lean runtime is faster because each loop can multiply Lean
checks.

P3A.4 implements only the offline skeleton of this roadmap. Validation reports
now include `mathlib_context` built by a fixture resolver over statically
extracted Lean symbols. The fixture resolver is deterministic and does not call
Loogle, Lean, Lake, local Mathlib search, network services, or providers. Its
output is reviewer/debug metadata only: unresolved symbols do not fail
validation, and resolved context does not change scores, verdict thresholds,
Lean gates, or trusted writes. A real local Mathlib metadata resolver remains
future opt-in work.

P3A.5 uses that offline `mathlib_context` inside deterministic semantic
diagnostics for explanation only. The diagnostics report can cite resolved
canonical names, semantic tags, descriptions, and unresolved-symbol summaries
when explaining issues such as Group versus CommGroup strengthening,
Group-inverse claims modeled as Monoid, `Finset.range` off-by-one indexing,
and Nat/Int/Real/Rat domain mismatches. This does not add live retrieval and
does not change validation thresholds, Lean gates, or trusted writes. Later
P3D calibration allows explicit deterministic semantic-drift evidence from
diagnostics to be blocking, but context lookup itself remains offline
metadata.

The offline audit CLI can reproduce curated semantic reliability reports
without live retrieval:

```bash
.venv/bin/python -m app.validation.audit_cli \
  --json-output benchmarks/reports/semantic-audit.json \
  --markdown-output benchmarks/reports/semantic-audit.md \
  --include-context-summary \
  --include-concept-summary
```

Generated reports belong under `benchmarks/reports/` and are ignored by git.

P3B adds concept/dependency diagnostics using a fixture concept graph. This is
still offline validation metadata, not retrieval from a real Mathlib dependency
graph. It maps normalized intent, Lean surface syntax, and the P3A offline
`mathlib_context` tags into concepts such as finite sums, Nat/Int/Real/Rat
domains, finite index ranges, zero-based indexing, List/Set membership,
equality/order/inequality, odd/even/square/power, semigroup/monoid/group/
commutative-group structure, identity, inverse, associativity, and
commutativity. Expected concepts come from `normalized_intent`; actual
concepts come from Lean surface syntax plus `mathlib_context`. The result
appears in validation reports as `concept_diagnostics` and can be shown in
audit Markdown with `--include-concept-summary`. It does not call Loogle,
Lean, Lake, local Mathlib search, providers, network services, or env/key
files, and it does not change validation thresholds, final verdicts, Lean
gates, or trusted writes unless separate explicit semantic-drift evidence is
present in the issue taxonomy.

## Matching and Warnings

The retriever can flag possible mismatches, but validation owns final judgment.

Useful warnings:

- retrieved examples use `Finset.range n`; candidate uses `Finset.range (n+1)`
- retrieved examples use `Nat`; candidate uses `Int`
- retrieved theorem requires an assumption missing from the candidate
- generated theorem uses a stronger typeclass than retrieved examples

## Synthetic Data Policy

Backtranslated or synthetic examples may help retrieval experiments, but only
human-accepted examples are trusted. Synthetic examples should be visibly marked
and lower priority.
