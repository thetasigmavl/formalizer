# AI4Math Autoformalizer Agent Guide

## Project Goal

Build a system that translates Chinese or English natural-language mathematics
problems into Lean 4 theorem statements using Mathlib. The system does not
generate proofs in the MVP. It generates theorem statements with a `by sorry`
body, validates them automatically, and sends high-confidence candidates to a
human review queue before they enter the trusted database.

The core contract is:

```text
natural-language theorem
  -> canonical English
  -> structured mathematical intent
  -> retrieved context
  -> Lean 4 theorem statement
  -> Lean type-check
  -> semantic validation
  -> human review
  -> trusted reusable database
```

## Startup Reading Order

Before implementing or modifying code, agents must read these files in order:

1. `AGENTS.md`
2. `docs/architecture.md`
3. `docs/pipeline.md`
4. `docs/validation.md`
5. `docs/database.md`
6. `docs/retrieval.md`
7. `docs/implementation-plan.md`
8. The nearest module-level `AGENTS.md` for the files being edited

The `docs/*.md` files contain Mermaid diagrams plus explicit contracts. Treat
the diagrams as source documentation, not as decorative images.

## Non-Negotiable Scope

- Generate `theorem`, not `example`.
- Generate statement-level Lean only; proof generation is out of scope for the
  MVP.
- The theorem body must be exactly proof-placeholder style, normally:

  ```lean
  := by
    sorry
  ```

- Lean type-checking is necessary but not sufficient.
- A statement that compiles but changes the original mathematical intent is a
  failure.
- Automatically validated candidates must still be human-confirmed before they
  enter the trusted database.
- Support both Chinese and English user inputs.
- Internally prefer canonical English plus structured JSON intent.

## First Target Domains

Prioritize these domains for MVP development:

1. Number theory
2. Group theory

Defer broad combinatorics and graph theory support until the core pipeline is
stable. Those domains have more hidden choices, such as graph model, finiteness,
coloring representation, and indexing conventions.

## Preferred Technology Stack

- Backend: Python + FastAPI
- Queue: simple background task first; Celery, RQ, or Dramatiq later
- Database: PostgreSQL
- Vector index: pgvector
- Lean layer: local Lean 4 + Mathlib project, checked with `lake env lean`
- LLM: use an abstraction layer; expected production model is GPT-5.5
- Frontend: React or Next.js review UI

Do not hard-code one provider deeply into application logic. All LLM calls must
go through the `app/llm` client interface.

## Pipeline Stages

Use these task statuses consistently:

```text
CREATED
CANONICALIZED
NORMALIZED
RETRIEVED
GENERATED
LEAN_CHECKED
VALIDATED
HUMAN_REVIEW
HUMAN_ACCEPTED
REJECTED
```

If a stage fails, record the failure category and a reproducible report. Avoid
silent fallback behavior that hides which stage failed.

## Validation Philosophy

Hard gates:

- Lean type-check passes.
- Output uses `theorem`, not `example`.
- No `axiom`, `constant`, `unsafe`, or custom loopholes.
- `set_option autoImplicit false` is present or enforced.
- No extra assumptions are introduced unless the normalizer found them in the
  original problem.
- No stronger typeclass assumptions are introduced. For example, replacing
  `Group G` with `CommGroup G` is a semantic drift unless commutativity is in
  the problem.

Soft validation:

- Round-trip backtranslation from Lean statement to natural language.
- LLM critic comparison between canonical English and Lean statement.
- Retrieval consistency against trusted examples and Mathlib search results.
- Small-instance testing where feasible.
- Style and import quality.

Suggested status thresholds:

```text
score < 0.55       -> REJECTED
0.55 - 0.75        -> NEEDS_REPAIR
0.75 - 0.88        -> HUMAN_REVIEW
>= 0.88            -> HIGH_CONFIDENCE, still requiring human review
```

## Data Trust Levels

Maintain strict separation:

```text
trusted_examples
  Human-confirmed formalizations. Safe for retrieval, few-shot prompts, and
  evaluation.

verified_synthetic_examples
  Automatically high-scored but not human-confirmed. Use only as weak context.

raw_synthetic_examples
  Backtranslated or generated examples. Use for experiments only, never as
  trusted ground truth.
```

## Database Entities

The implementation should support these conceptual tables:

- `formalization_tasks`
- `normalized_intents`
- `retrieved_candidates`
- `lean_candidates`
- `validation_runs`
- `human_reviews`
- `accepted_formalizations`

Use migrations for schema changes. Do not make ad hoc schema changes without a
migration.

## Main API Contract

Minimum endpoints:

```text
POST /formalize
GET  /formalize/{task_id}
GET  /candidates/{candidate_id}
POST /review/{candidate_id}/accept
POST /review/{candidate_id}/reject
```

The API must expose validation reports clearly enough that a human reviewer can
understand why a candidate is trusted or suspicious.

## Engineering Rules

- Keep modules decoupled. The pipeline orchestrator coordinates; individual
  modules do one job.
- Use typed request/response models for all pipeline boundaries.
- Prefer deterministic parsing and static checks before asking the LLM.
- Store prompts by version or hash so outputs are reproducible.
- Log Lean errors, retrieved candidates, prompt versions, model name, and final
  verdict.
- Never silently insert assumptions to make a statement compile.
- Never treat a compiled statement as automatically correct.

## Development Order

Implement in this order unless there is a strong reason to change it:

1. Lean checker
2. LLM client and formalizer prompt
3. FastAPI `/formalize`
4. PostgreSQL models and migrations
5. Round-trip and critic validators
6. Human review endpoints
7. Trusted-example retrieval
8. LeanSearch or Loogle integration
9. Benchmark runner
10. Backtranslation data engine

## Example Target Output

```lean
import Mathlib

set_option autoImplicit false

theorem number_theory_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
```

This output is acceptable only after Lean type-checking and semantic validation.
