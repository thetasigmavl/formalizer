# Core Pipeline Agent Guide

`app/core` owns the orchestration logic. It decides which stage runs next, how
state is updated, and how module outputs are assembled. It must not contain
provider-specific LLM code, SQL details, or Lean subprocess parsing.

## Main Pipeline

Implement the pipeline as explicit stages:

```text
create_task
canonicalize
normalize_intent
retrieve_context
generate_candidates
check_lean_candidates
validate_candidates
rank_candidates
enqueue_human_review
```

Each stage should persist its output before the next stage starts. This makes
failures reproducible.

## Orchestrator Input

```json
{
  "problem": "original user problem",
  "language_hint": "zh | en | null",
  "domain_hint": "number_theory | group_theory | null",
  "max_candidates": 5
}
```

## Orchestrator Output

```json
{
  "task_id": "uuid",
  "status": "HUMAN_REVIEW",
  "best_candidate_id": "uuid",
  "best_score": 0.91
}
```

## Stage Rules

- If canonicalization finds severe ambiguity, still store the task and mark it
  for human clarification rather than fabricating a precise theorem.
- Retrieval should include trusted local examples before external theorem
  search.
- Generate multiple candidates when possible. Diversity helps catch indexing
  and type-domain errors.
- Rank only candidates that pass hard gates.
- If every candidate fails Lean checking, route to `NEEDS_REPAIR` or
  `REJECTED` with Lean diagnostics.

## Status Rules

Use uppercase status strings consistently. Do not create new statuses casually.
If a new status is needed, update root documentation and database enums together.

## Retry and Repair

Repair is allowed after Lean errors or validator warnings, but repair prompts
must include:

- original canonical English
- normalized intent
- previous Lean code
- Lean error or validation report

Do not repair by weakening the theorem or adding assumptions unless the original
intent requires them.

