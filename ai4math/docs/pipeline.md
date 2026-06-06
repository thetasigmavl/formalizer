# Pipeline

## Stage Order

Current synchronous stage statuses are:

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

P2D.1 should add explicit queue lifecycle statuses before the existing stage
statuses:

```text
PENDING
RUNNING
```

`PENDING` means the request has been accepted, persisted, and queued, but the
pipeline worker has not started it. `RUNNING` means a worker has started the
task and it has not yet reached a more specific stage such as
`CANONICALIZED`. Once the current pipeline stage transitions begin, the
existing stage statuses continue to make failures reproducible.

## Sequence

The current implementation is synchronous from the HTTP caller's perspective:
`POST /formalize` calls the pipeline directly and returns only after LLM
generation, Lean checking, semantic validation, and ranking finish.

```mermaid
sequenceDiagram
    participant User as User
    participant API as Backend API
    participant Pipe as Pipeline
    participant LLM as LLM Client
    participant Ret as Retriever
    participant Lean as Lean Checker
    participant Val as Validator
    participant Human as Human Reviewer
    participant DB as Database

    User->>API: POST /formalize
    API->>DB: create formalization_task
    API->>Pipe: start pipeline

    Pipe->>LLM: canonicalize input
    LLM-->>Pipe: canonical English + ambiguities
    Pipe->>DB: save canonicalization

    Pipe->>LLM: normalize mathematical intent
    LLM-->>Pipe: variables + assumptions + claim + formal choices
    Pipe->>DB: save normalized_intent

    Pipe->>Ret: retrieve related examples and declarations
    Ret-->>Pipe: trusted examples + LeanSearch + Mathlib candidates
    Pipe->>DB: save retrieved_candidates

    Pipe->>LLM: generate Lean theorem candidates
    LLM-->>Pipe: N candidate theorem statements
    Pipe->>DB: save lean_candidates

    loop each candidate
        Pipe->>Lean: run Lean type-check
        Lean-->>Pipe: LeanCheckResult
        Pipe->>Val: run semantic validation
        Val-->>Pipe: ValidationRun
        Pipe->>DB: save validation_run
    end

    Pipe->>DB: update task with best candidate
    API-->>User: task_id and status

    Human->>API: accept or reject candidate
    API->>DB: save human_review
    API->>DB: trusted insert only on accept
```

## P2D Async Queue Plan

P2D.1 should change the public HTTP behavior without changing the mathematical
pipeline semantics:

```mermaid
sequenceDiagram
    participant User as User
    participant API as Backend API
    participant Queue as In-process Queue
    participant Worker as Background Worker
    participant Pipe as Pipeline
    participant DB as Database

    User->>API: POST /formalize
    API->>DB: create formalization_task status=PENDING
    API->>Queue: enqueue task_id + request
    API-->>User: task_id + PENDING/RUNNING task shape

    Worker->>Queue: dequeue
    Worker->>DB: update status=RUNNING
    Worker->>Pipe: run existing pipeline stages for task_id
    Pipe->>DB: persist stage outputs, errors, timings

    User->>API: GET /formalize/{task_id}
    API->>DB: read persisted task result
    API-->>User: current or final task shape
```

Implementation constraints for P2D.1:

- use an in-process queue only; do not add Redis, Celery, RQ, Dramatiq,
  PostgreSQL, or Alembic work yet
- keep successful `POST /formalize` responses shaped like a task response,
  with `task_id`, `status`, empty/partial result fields while queued, and the
  same final fields later through `GET /formalize/{task_id}`
- keep `GET /formalize/{task_id}` as the task result/polling endpoint; no new
  `/tasks/{id}` route is required for the MVP
- reject queue overflow before starting LLM or Lean work, preferably with
  `503 Service Unavailable`, a clear `detail`, and `Retry-After`
- keep `/health` fast and independent of the queue and Lean runtime
- keep `TIMEOUT`, `SYNTAX_ERROR`, nonzero Lean exits, and checker crashes as
  failed hard gates
- persist worker exceptions as structured task errors and mark the task
  `REJECTED`; do not create trusted records from worker failures
- document that queued/running in-memory work can be lost on server restart in
  the MVP

Recommended P2D.1 configuration:

```text
AI4MATH_FORMALIZE_EXECUTION_MODE=async
AI4MATH_FORMALIZE_MAX_CONCURRENT=1
AI4MATH_FORMALIZE_QUEUE_SIZE=3
```

The public deployment default should use one worker on the current small VPS.
A sync execution mode can remain as an operator rollback/local-test mode if it
does not complicate the implementation.

## Stage Contracts

### 1. Canonicalization

Input:

```json
{
  "problem": "前 n 个奇数之和等于 n 的平方。",
  "language_hint": "zh"
}
```

Output:

```json
{
  "language": "zh",
  "canonical_english": "For every natural number n, the sum of the first n odd numbers is n squared.",
  "ambiguities": [],
  "confidence": 0.93
}
```

### 2. Intent Normalization

Input:

```json
{
  "canonical_english": "For every natural number n, the sum of the first n odd numbers is n squared.",
  "domain_hint": "number_theory"
}
```

Output:

```json
{
  "domain": "number_theory",
  "variables": [
    {"name": "n", "type": "Nat", "role": "quantity"}
  ],
  "assumptions": [],
  "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
  "formal_choices": [
    "Use Nat for n",
    "Use zero-based indexing",
    "Use Finset.range n",
    "Use parser-stable (Finset.range n).sum (fun k => ...) syntax",
    "The kth odd number is 2*k + 1"
  ],
  "ambiguities": [],
  "confidence": 0.91
}
```

### 3. Retrieval

Input:

```json
{
  "canonical_english": "For every natural number n, ...",
  "domain": "number_theory",
  "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
  "top_k": 10
}
```

Output:

```json
{
  "candidates": [
    {
      "source": "trusted_db",
      "name": "number_theory_sum_first_n_odd_numbers",
      "lean_type": "theorem ...",
      "import_module": "Mathlib",
      "score": 0.91,
      "why_relevant": "same finite sum statement"
    }
  ]
}
```

### 4. Candidate Generation

Input:

```json
{
  "original_problem": "前 n 个奇数之和等于 n 的平方。",
  "canonical_english": "For every natural number n, ...",
  "normalized_intent": {},
  "retrieved_candidates": []
}
```

Output:

```json
{
  "candidates": [
    {
      "theorem_name": "number_theory_sum_first_n_odd_numbers",
      "lean_code": "import Mathlib\n\nset_option autoImplicit false\n\ntheorem ... := by\n  sorry",
      "imports": ["Mathlib"],
      "formalization_notes": [
        "Finset.range n represents k = 0,...,n-1.",
        "Use parser-stable method syntax: (Finset.range n).sum (fun k => ...)."
      ],
      "possible_issues": [],
      "confidence": 0.86
    }
  ]
}
```

### 5. Lean Check

Input:

```json
{
  "candidate_id": "uuid",
  "lean_code": "import Mathlib\n..."
}
```

Output:

```json
{
  "status": "PASS_WITH_SORRY",
  "passed": true,
  "stdout": "",
  "stderr": "warning: declaration uses 'sorry'",
  "classification": "PASS_WITH_SORRY"
}
```

### 6. Semantic Validation

Input:

```json
{
  "canonical_english": "...",
  "normalized_intent": {},
  "lean_code": "..."
}
```

Output:

```json
{
  "hard_gates_passed": true,
  "score": 0.91,
  "verdict": "HIGH_CONFIDENCE",
  "report": {
    "roundtrip": "...",
    "critic": {},
    "warnings": []
  }
}
```

## Candidate Lifecycle

```mermaid
stateDiagram-v2
    [*] --> Generated
    Generated --> LeanFailed: syntax/type/import error
    Generated --> LeanPassed: type-check passes with sorry

    LeanFailed --> NeedsRepair
    NeedsRepair --> Generated: repair prompt

    LeanPassed --> SemanticValidation
    SemanticValidation --> Rejected: semantic drift or hard gate failure
    SemanticValidation --> NeedsRepair: fixable issue
    SemanticValidation --> HumanReview: medium or high confidence

    HumanReview --> HumanAccepted
    HumanReview --> HumanRejected

    HumanAccepted --> TrustedDB
    HumanRejected --> Rejected
    TrustedDB --> [*]
    Rejected --> [*]
```

## Repair Rules

Repair prompts must include:

- original problem
- canonical English
- normalized intent
- retrieved candidates
- previous Lean code
- Lean error or validation report

Repair must not:

- add assumptions just to make a statement compile
- strengthen structures, such as `Group` to `CommGroup`, without evidence
- change indexing silently
- switch domains, such as `Nat` to `Int`, without explanation
