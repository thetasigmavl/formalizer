# Validation

## Purpose

Validation checks whether a generated Lean theorem statement is both:

1. Lean-valid
2. faithful to the original mathematical intent

Lean type-checking alone is not enough. A theorem can compile while formalizing
a different statement.

## Validation Overview

```mermaid
flowchart TB
    C["Lean Candidate"] --> GATE["Hard Gates"]

    GATE --> H1["Lean type-check passes"]
    GATE --> H2["Main declaration is theorem"]
    GATE --> H3["No axiom / constant / unsafe"]
    GATE --> H4["No extra custom definitions"]
    GATE --> H5["autoImplicit false"]
    GATE --> H6["No hidden assumptions"]
    GATE --> H7["No stronger typeclass assumptions"]

    H1 --> SOFT["Soft Validation"]
    H2 --> SOFT
    H3 --> SOFT
    H4 --> SOFT
    H5 --> SOFT
    H6 --> SOFT
    H7 --> SOFT

    SOFT --> S1["Round-trip equivalence<br/>0-30"]
    SOFT --> S2["LLM critic judgment<br/>0-25"]
    SOFT --> S3["Retrieval consistency<br/>0-20"]
    SOFT --> S4["Small-instance tests<br/>0-15"]
    SOFT --> S5["Style/import quality<br/>0-10"]

    S1 --> TOTAL["Total Score"]
    S2 --> TOTAL
    S3 --> TOTAL
    S4 --> TOTAL
    S5 --> TOTAL

    TOTAL --> R1["score < 0.55<br/>REJECTED"]
    TOTAL --> R2["0.55 - 0.75<br/>NEEDS_REPAIR"]
    TOTAL --> R3["0.75 - 0.88<br/>HUMAN_REVIEW"]
    TOTAL --> R4[">= 0.88<br/>HIGH_CONFIDENCE + HUMAN_REVIEW"]
```

## Hard Gates

Reject candidates that violate any hard gate.

### Lean Check

The candidate must pass:

```text
lake env lean Candidate.lean
```

The only acceptable warning in the MVP is a `sorry` warning.

### Declaration Shape

Accept:

```lean
import Mathlib

set_option autoImplicit false

theorem some_name (...) : SomeProp := by
  sorry
```

Reject:

```lean
example ...
axiom ...
constant ...
unsafe ...
opaque ...
```

### Hidden Assumptions

Bad if the original says "for every natural number n":

```lean
theorem foo (n : Nat) (h : 0 < n) : ...
```

The assumption `h : 0 < n` was added and may weaken the theorem.

### Typeclass Strength

Bad if the original says "for every group G":

```lean
theorem foo {G : Type*} [CommGroup G] : ...
```

`CommGroup` is stronger than `Group` unless commutativity is explicit in the
problem.

Accept if the typeclass represents the original object:

```lean
theorem foo {G : Type*} [Group G] : ...
```

## Soft Checks

### Round-Trip Backtranslation

Backtranslate Lean to natural language and compare with canonical English.

Store:

```json
{
  "backtranslation": "For every natural number n, ...",
  "verdict": "PASS",
  "differences": [],
  "confidence": 0.9
}
```

### LLM Critic

The critic must compare:

- variables
- domains
- quantifiers
- assumptions
- conclusion
- indexing
- finite vs infinite object choices
- typeclass strength
- Nat vs Int vs Rat vs Real

Allowed verdicts:

```text
PASS
FAIL
UNCERTAIN
```

Use `UNCERTAIN` when a human choice is needed.

### Retrieval Consistency

Compare generated statements against retrieved trusted examples and Mathlib
declarations. Mark warnings when:

- retrieved examples use `Finset.range n` but generated code uses
  `Finset.range (n + 1)`
- retrieved examples use `Nat` but generated code switches to `Int`
- retrieved theorem has assumptions missing from the generated statement

### Small-Instance Testing

Use only where feasible. It can catch off-by-one errors but does not prove
semantic correctness.

## Drift Categories

Use these categories in validation reports:

```text
extra_assumption
missing_assumption
wrong_domain
wrong_quantifier
off_by_one
stronger_statement
weaker_statement
wrong_object_model
wrong_conclusion
ambiguous_original
```

## Validation Output

```json
{
  "candidate_id": "uuid",
  "hard_gates_passed": true,
  "score": 0.91,
  "verdict": "HIGH_CONFIDENCE",
  "report": {
    "roundtrip": {
      "verdict": "PASS",
      "backtranslation": "..."
    },
    "critic": {
      "verdict": "PASS",
      "reasons": []
    },
    "warnings": []
  }
}
```

## Phase 5 Normalized Scoring

Phase 5 implements round-trip backtranslation, LLM critic judgment, and
style/import quality. Retrieval consistency and small-instance tests are marked
`not_run` until their phases are implemented and do not reduce the denominator.

Implemented maximum points in Phase 5:

```text
round_trip:           30
critic:               25
style_import_quality: 10
implemented_max:      65
```

Use:

```text
normalized_score = earned_points / implemented_max
```

Thresholds:

```text
normalized_score < 0.55       -> REJECTED
0.55 - 0.75                   -> NEEDS_REPAIR
0.75 - 0.88                   -> HUMAN_REVIEW
>= 0.88                       -> HIGH_CONFIDENCE
```

If hard gates fail, the verdict is `REJECTED`. If the critic returns `FAIL`,
the final verdict must not be `HIGH_CONFIDENCE`.

## P3A Mathlib-Grounded Semantic Validation

P3A should add a lightweight ARIA-style semantic scorer after P2C Lean runtime
work. The goal is not to prove the theorem. The goal is to make the semantic
critic less dependent on surface text by grounding generated Lean terms in
actual Mathlib context.

Planned flow:

1. Extract Lean/Mathlib terms, typeclass names, functions, namespaces, and
   notation-sensitive constructs from the generated theorem statement.
2. Retrieve their actual Mathlib definitions, types, and relevant docs or
   local declaration metadata.
3. Compress that grounded context into a reviewer-readable validation payload.
4. Feed the grounded context, canonical English, normalized intent, and Lean
   statement into the semantic critic.
5. Flag hidden assumptions, type/term mismatches, parameter mistakes,
   indexing/model drift, stronger typeclass assumptions, and statements that
   compile with `by sorry` while saying the wrong thing.

This reinforces the existing rule: Lean type-checking and `PASS_WITH_SORRY`
are necessary but not sufficient. `TIMEOUT`, `SYNTAX_ERROR`, and other Lean
failures still reject candidates. A high semantic score still cannot write to
the trusted layer without human review.

## Human Review Rule

No validation verdict promotes a candidate to trusted status automatically.
A validation verdict of `HIGH_CONFIDENCE` only means the candidate should be
easy for a human to review.
