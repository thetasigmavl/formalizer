# Pipeline

## Stage Order

Pipeline stage/status values are:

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

P2D.1/P4B use explicit queue lifecycle statuses before the existing stage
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

Direct `FormalizationPipeline.run(...)` remains synchronous for internal
callers. Public `POST /formalize` now uses the DB-backed queue described
below, so HTTP callers receive a persisted task quickly and poll the result
endpoint.
The sequence below describes the pipeline stage execution once a task is
running; for public HTTP requests these steps run in the background worker, not
inside the POST request.

For the public frontend, a successful `POST /formalize` response is an
intermediate task state, not a completed formalization. The UI should render
that task immediately and keep polling `GET /formalize/{task_id}` while the
status is `PENDING`, `RUNNING`, or any active pipeline stage. Polling stops
only when the same task reaches `HUMAN_REVIEW`, `HUMAN_ACCEPTED`, or
`REJECTED`.

```mermaid
sequenceDiagram
    participant User as User
    participant API as Backend API / Worker
    participant Pipe as Pipeline
    participant LLM as LLM Client
    participant Ret as Retriever
    participant Lean as Lean Checker
    participant Val as Validator
    participant Human as Human Reviewer
    participant DB as Database

    User->>API: POST /formalize
    API->>DB: create formalization_task
    API->>DB: enqueue formalize_queue_job
    API-->>User: task_id + PENDING/RUNNING response
    API->>Pipe: worker starts pipeline for task

    Pipe->>LLM: canonicalize input
    LLM-->>Pipe: canonical English + ambiguities
    Pipe->>DB: save canonicalization

    Pipe->>Pipe: deterministic normalize mathematical intent
    Pipe-->>Pipe: variables + assumptions + claim + compact Semantic IR
    Pipe->>Pipe: deterministic normalization policy
    Pipe->>DB: save normalized_intent

    Pipe->>Ret: retrieve related examples and configured external evidence
    Ret-->>Pipe: accepted formalizations + optional Loogle candidates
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

    opt bounded repair if useful
        Pipe->>LLM: repair failed or low-confidence candidate
        LLM-->>Pipe: at most configured repair candidates
        Pipe->>Lean: check repair candidates
        Pipe->>Val: validate repair candidates
        Pipe->>DB: save repair candidates + validation runs
    end

    Pipe->>DB: update task with best candidate
    API-->>User: task status through POST or polling GET

    Human->>API: accept or reject candidate
    API->>DB: save human_review
    API->>DB: trusted insert only on accept
```

## P4B Durable Async Queue v0

P4B keeps the P2D.1 public HTTP behavior but changes the queue source of truth
from a process-local `asyncio.Queue` to the database. This preserves the same
task response shape while allowing server restart recovery for unclaimed jobs
and lease-expired running jobs.

```mermaid
sequenceDiagram
    participant User as User
    participant API as Backend API
    participant Queue as formalize_queue_jobs
    participant Worker as Background Worker
    participant Pipe as Pipeline
    participant DB as Database

    User->>API: POST /formalize
    API->>DB: create formalization_task status=PENDING
    API->>Queue: insert job state=QUEUED
    API-->>User: task_id + PENDING/RUNNING task shape

    Worker->>Queue: claim QUEUED or expired RUNNING job
    Queue->>DB: state=RUNNING + lease + attempt_count
    Queue->>DB: task status=RUNNING
    Worker->>Pipe: run existing pipeline stages for task_id
    Pipe->>DB: persist stage outputs, errors, timings
    Worker->>Queue: state=SUCCEEDED or FAILED, clear lease

    User->>API: GET /formalize/{task_id}
    API->>DB: read persisted task result
    API-->>User: current or final task shape
```

Implementation constraints for P4B:

- the DB table `formalize_queue_jobs` is the source of truth for async
  formalize queue state
- `enqueue_formalize_task(task_id)` is idempotent and one job exists per task
- workers claim a `QUEUED` job or a `RUNNING` job with an expired lease, set
  `state=RUNNING`, increment `attempt_count`, set `locked_by`, set
  `lease_expires_at`, and update the task status to `RUNNING`
- keep successful `POST /formalize` responses shaped like a task response,
  with `task_id`, `status`, empty/partial result fields while queued, and the
  same final fields later through `GET /formalize/{task_id}`
- keep `GET /formalize/{task_id}` as the task result/polling endpoint; no new
  `/tasks/{id}` route is required
- reject queue overflow before starting LLM or Lean work with
  `503 Service Unavailable`, a clear `detail`, and `Retry-After: 30`
- keep `/health` fast and independent of the queue and Lean runtime
- keep `TIMEOUT`, `SYNTAX_ERROR`, nonzero Lean exits, and checker crashes as
  failed hard gates
- persist worker exceptions as structured task errors and mark the task
  `REJECTED`; do not create trusted records from worker failures
- shutdown must not mark running jobs terminal; if interrupted, a later worker
  recovers the job after its lease expires
- Redis-backed formalize queues, Celery/RQ/Dramatiq workers, and robust
  multi-node queue coordination remain future work. P4C adds Redis only for
  request rate limiting.

Recommended P4B/P4F configuration:

```text
AI4MATH_ASYNC_FORMALIZE_ENABLED=true
AI4MATH_FORMALIZE_MAX_CONCURRENT=2
AI4MATH_FORMALIZE_QUEUE_MAX_SIZE=2
AI4MATH_FORMALIZE_QUEUE_LEASE_SECONDS=1200
AI4MATH_FORMALIZE_QUEUE_POLL_SECONDS=1.0
```

The public deployment default uses two background formalize tasks on the
current VPS. Setting `AI4MATH_ASYNC_FORMALIZE_ENABLED=false` is an
operator rollback/local-test mode that restores the old synchronous POST route
without changing direct `FormalizationPipeline.run(...)`.

Queue capacity is checked against persisted open jobs (`QUEUED` plus
`RUNNING`) rather than local process memory. A `QUEUED` job left before a
restart is processed after startup. A `RUNNING` job is not double-claimed
while its lease is still valid, but it can be reclaimed after
`lease_expires_at`.

Public VPS live smoke has verified this behavior at
`https://leanformalizer.com`: after a public `/formalize` submission, the
frontend displayed an in-progress task and kept polling until the same task
updated to `HUMAN_REVIEW`, `HIGH_CONFIDENCE`, score `0.992`, Lean
`PASS_WITH_SORRY`, and no pipeline errors. The total run was about 521.8s, with
Lean check about 490.2s, so async queuing fixes request UX and 504 risk but
not Lean runtime latency.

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
  "confidence": 0.91,
  "semantic_ir": {
    "theorem_id": "number_theory_sum_first_n_odd_numbers",
    "source_text": "For every natural number n, the sum of the first n odd numbers is n squared.",
    "canonical_statement": "For every natural number n, the sum of the first n odd numbers is n squared.",
    "domain_tags": ["number_theory"],
    "variables": [{"name": "n", "type": "Nat", "role": "count", "domain": "number_theory"}],
    "quantifiers": [{"kind": "forall", "variables": ["n"], "scope": "natural numbers", "order": 1}],
    "assumptions": [],
    "conclusion": {
      "kind": "finite_sum_identity",
      "statement": "sum over k in Finset.range n of 2*k + 1 equals n^2",
      "strength": "exact",
      "variables": ["n"],
      "expression_hints": ["(Finset.range n).sum", "2 * k + 1", "n ^ 2"]
    },
    "theorem_family": "finite_sum_odd_numbers",
    "ambiguity_notes": [],
    "mathlib_hints": {
      "imports": ["Mathlib"],
      "namespaces": ["Finset", "Nat"],
      "api_names": ["Finset.range", "Finset.sum"]
    },
    "target_lean_shape_hints": ["Bind n : Nat", "Use parser-stable Finset.sum syntax"],
    "validation_expectations": {"expected_conclusion_kinds": ["finite_sum_identity"]},
    "version": "semantic_ir_v1"
  }
}
```

Live `/formalize` normalization is deterministic by default. It returns the
legacy fields above plus compact `semantic_ir` without calling the base
normalizer LLM on the blocking request path. The runtime LLM normalizer prompt
is kept for explicit/offline workflows, not for live default normalization.

`semantic_ir` is optional for backward compatibility. When present and valid,
it is stored in `normalized_intent`, used by semantic-IR-aware retrieval, and
passed to formalizer and repair prompts as the primary structured statement
contract. If it is missing or malformed, the pipeline keeps the old
`domain`/`variables`/`assumptions`/`claim`/`formal_choices` path and records at
most sanitized internal warnings; the task does not fail solely because
Semantic IR is absent.

After deterministic normalization, `app.core.normalization_policy` records
whether probability/random-walk enrichment would be useful. Ordinary number
theory, algebra, geometry, inequality, and basic-analysis statements stay
base-only. Probability, stochastic-process, random-walk, Polya, Markov,
recurrence, transience, and almost-sure signals do not trigger a synchronous
provider call by default.

The probability enrichment prompt still exists as an explicit/offline contract
for detailed recurrence/transience/classification, dimension and lattice
signals, and safe semantic prelude hints. It is not part of the live blocking
path until a bounded non-blocking enrichment worker is implemented.

Normalize task timing records `normalization_mode=deterministic`,
`llm_used=false`, `provider_call_skipped=true`, the policy decision, and
whether enrichment was skipped. Default live `llm_calls` do not contain
`prompt_name=normalizer`.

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
  "normalized_intent": {"semantic_ir": "... optional semantic_ir_v1 object ..."},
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

The `imports` list is a backward-compatible optional candidate import
suggestion, not trusted input. P2C.6 preserves it and may apply safe modules
under `Mathlib`, `Std`, or `Init` to the top import block before Lean checking.
The checker still sanitizes the candidate and owns import fallback behavior.
Production now recommends
`AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback`: the checker
tries safe generated imports first and accepts only `PASS_WITH_SORRY`, then
tries catalog-minimized imports and semantic-domain/retrieval imports when the
candidate still imports full `Mathlib`. Every non-passing narrow attempt is
speculative: the checker continues to a full `import Mathlib` authority check
regardless of whether the narrow failure was classified as an import error,
unknown identifier, instance synthesis failure, type mismatch, notation/syntax
failure, or another Lean error. The final status comes from the full check;
its timeout or crash remains a timeout or crash. Operators can roll back with
`AI4MATH_LEAN_IMPORT_STRATEGY=mathlib`.

`AI4MATH_LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS` controls only the
authoritative fallback duration. A positive value is an independent fallback
timeout; `0` inherits the normal positive `AI4MATH_LEAN_TIMEOUT_SECONDS`. Zero
does not disable fallback and is never passed to the Lean subprocess.

Lean check reports must expose `import_attempts`, attempted imports, status,
elapsed time, reason, stderr/stdout summaries, `import_fallback_used`, and
`full_mathlib_used`. Full `Mathlib` fallback is an explicitly measured authority
path rather than a silent default. Sanitizer/prohibited-code rejection still
occurs before any Lean backend invocation.

The formalizer treats `normalized_intent.semantic_ir` as the primary semantic
contract when it exists: objects/domains, quantifier order, assumptions,
conclusion, ambiguity notes, Mathlib hints, and target Lean shape hints take
precedence over shallow lexical fields. Retrieved candidates remain evidence
for Mathlib names and shapes, not proof of equivalence.

The formalizer prompt is a compact core contract. The pipeline builds a bounded
task-specific `formalization_context` from normalized intent, Semantic IR,
trusted retrieval context, and verified local hint tables instead of injecting
broad domain manuals into every request. Retrieved candidates, normalized
intent, and formalization context are size-limited before the provider call.

Formalizer diagnostics are available through the local developer CLI module
`app.core.formalizer_diagnostics`. The diagnostics path records sanitized
provider/model/base-url configuration, prompt version/hash, input and rendered
prompt sizes, `max_tokens`, response-format mode, retrieved/normalized/context
sizes, retry counts, elapsed time, and provider error type/code. It does not
print raw prompts, original problems, headers, API keys, or provider secrets,
and it is not exposed through the public API.

The live formalizer keeps the JSON response schema and local parser/schema
validation, but it does not force provider-side `json_object` response format.
This avoids provider-side stalls on Lean code embedded in JSON strings while
preserving the same theorem-statement quality gates.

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

P7D adds a bounded repair-and-rerank step after the first Lean check and
semantic validation pass. It reuses the existing `repair` prompt/schema and is
not a proof-generation loop.

Default policy:

- `enable_repair=true`
- `max_repair_rounds=1`
- `max_repair_candidates=2`
- `min_score_for_repair=0.45`
- `low_confidence_threshold=0.85`

Repair can trigger when no candidate passes Lean and the best failure is a
repairable syntax/type/unknown identifier/import/instance synthesis/other
non-timeout Lean error, or when the best Lean-passing candidate has
repairable validation issues such as wrong domain, missing assumption, wrong
quantifier/order, type/domain mismatch, or conclusion drift in the repairable
score range.

Repair does not trigger when a candidate is already acceptable
(`HIGH_CONFIDENCE`, or `HUMAN_REVIEW` at/above the low-confidence threshold),
when an upstream provider/worker failure occurred, when the original problem
has severe ambiguity requiring human resolution, when Lean timed out, or when
the semantic score is extremely low and likely indicates the wrong theorem
family.

The repair request is compact and sanitized. It includes the original problem,
canonical English, normalized intent including `semantic_ir` when present,
previous Lean code, compressed retrieved context, the Lean status/message/stderr
prefix when relevant, validation
verdict/score, compact issue categories, semantic diagnostics when already
available, and the deterministic reason repair was triggered. It excludes raw
provider payloads, provider URLs, environment values, API keys, and massive raw
retrieval results.

Repair candidates are saved as normal Lean candidates with `generated_by`
marked as repair provenance, then run through the same Lean checker and
semantic validator as first-pass candidates. LLM repair notes are never used as
the final judge.

Final reranking considers original and repair candidates together:

- Lean-passing candidates outrank Lean failures.
- `HIGH_CONFIDENCE` outranks `HUMAN_REVIEW`; higher validation score and
  generation confidence break ties.
- Only `HIGH_CONFIDENCE` and `HUMAN_REVIEW` are acceptable terminal review
  candidates.
- If all candidates fail, the task remains `REJECTED`; diagnostic fields use
  the highest-quality attempt, but the public `best_candidate` remains absent
  to preserve rejected-task API compatibility.

Repair must not add assumptions just to compile, strengthen structures such as
`Group` to `CommGroup` without evidence, weaken the theorem, silently change
indexing, or switch domains such as `Nat` to `Int` without normalized-intent
support. This is accuracy-oriented and bounded; no performance guarantee is
claimed.
