# Implementation Plan

## MVP Strategy

Build the smallest complete system that can:

1. accept a Chinese or English theorem statement
2. produce Lean theorem candidates
3. type-check them with Lean 4 and Mathlib
4. validate semantic faithfulness
5. present candidates for human review
6. store accepted candidates as trusted examples

Do not start with proof generation or fine-tuning.

## Development Order

```mermaid
flowchart LR
    A["1. Lean Checker"] --> B["2. LLM Client + Prompts"]
    B --> C["3. FastAPI /formalize"]
    C --> D["4. SQLite/SQLAlchemy Persistence MVP"]
    D --> E["5. Validator<br/>round-trip + critic"]
    E --> F["6. Human Review API"]
    F --> G["7. Trusted DB Retrieval"]
    G --> H["8. Optional Loogle Retrieval"]
    H --> I["9. Benchmark Runner"]
    I --> J["10. Backtranslation Data Engine"]
```

## Live-Validated Backend MVP Milestone

The backend MVP has reached a manual live smoke milestone for the intended
main path:

```text
POST /formalize
  -> OpenAI-compatible LLM generation
  -> Lean PASS_WITH_SORRY
  -> semantic validation HIGH_CONFIDENCE
  -> human accept
  -> accepted_formalizations
  -> trusted retrieval on a later similar task
```

The validated smoke used `provider=openai`, `model=gpt-5.5`, an
OpenAI-compatible base URL configured in the backend environment, product API
key auth through `X-AI4Math-API-Key`, and a Linux-filesystem Lean project via
`AI4MATH_LEAN_PROJECT_DIR`. It generated a parser-stable odd-sum theorem using
`(Finset.range n).sum (fun k => 2 * k + 1)` with `Nat`.

This milestone does not expand scope. Lean checking remains mandatory and only
`PASS_WITH_SORRY` passes. Human acceptance remains the only path into trusted
data. Frontend, proof generation, PostgreSQL/Alembic, pgvector/embeddings,
larger benchmark datasets, and deployment hardening remain deferred.

## P2B Runtime Conclusion And P2C/P3 Roadmap

P2B Lean runtime profiling on the public VPS recorded that the deployment is a
2 vCPU / 4 GB RAM / 80 GB SSD machine with a present Lean/Mathlib cache:
`/lean-project/.lake` is about 7.0G,
`/lean-project/.lake/packages/mathlib/.lake/build` is about 6.1G, and the
`.olean` count is about 8240. P2A timing diagnostics are deployed and
production SQLite has the `timings` column. Direct Lean smoke checks with no
LLM and no `/formalize` used `import Mathlib`, a simple theorem statement with
`by sorry`, and `lake env lean /tmp/...`; observed elapsed times were about
488 seconds first, then about 448 and 422 seconds on later warm runs. Docker
stats showed active CPU and memory around 1.5G-2.6G out of 3.824GiB during
Lean work.

Conclusion: public Lean-backed `/formalize` requests can still take about
8-9 minutes end to end on the verified small VPS, and the dominant cost is
Lean/Mathlib runtime: per-request Lean process startup plus `import Mathlib`
loading/checking. It is not primarily DNS, HTTPS, Nginx, frontend, LLM
provider, product key, or a missing Mathlib cache. Keep-warm or preheat alone
is unlikely to make requests finish in seconds because repeated warm direct
runs still took several minutes. P2D async queue/polling fixed long HTTP
request and browser UX risk, but did not reduce the 400-500s Lean check cost.

The ARIA paper, arXiv 2510.04520, "ARIA: An Agent for Retrieval and Iterative
Auto-Formalization via Dependency Graph", supports the current AI4Math
direction. It targets theorem statement auto-formalization rather than proof
generation, and combines dependency/concept graph decomposition, Lean/Mathlib
retrieval, iterative compiler feedback, and a semantic scorer. The main lesson
for this project is that compile/pass-with-sorry is necessary but not
sufficient: final semantic correctness needs Mathlib-grounded validation.

Roadmap order after P2B:

1. P2C Lean runtime/import-strategy architecture first. Status: closed out
   through P2C.10 with conservative defaults unchanged.
2. P3A Mathlib-grounded semantic validation / lightweight AriaScorer: extract
   Lean/Mathlib terms from generated theorem statements, retrieve their actual
   Mathlib definitions/types/docs, feed that grounded context into the
   semantic critic, and detect hidden assumptions, type/term mismatches,
   parameter mistakes, or misleading compile-pass statements.
3. P3B concept/dependency graph diagnostics.
4. P3C benchmark final semantic accuracy labels.

Do not implement proof generation, automatic new-definition synthesis, or
multi-round reflection/repair loops now. Multi-round approaches would multiply
Lean checks while current Lean runtime is too slow for that cost profile.

## P2C Lean Checker Runtime Architecture

P2C design is documented in `docs/lean-runtime-architecture.md`. The current
runtime path is:

```text
CandidateResult.lean_code
  -> sanitize_lean_candidate
  -> .ai4math_tmp/candidate_*/Candidate.lean
  -> lake env lean .ai4math_tmp/candidate_*/Candidate.lean
  -> LeanCheckResult
  -> validation hard gates
```

The recommended implementation is conservative:

1. P2C.1 add an explicit checker backend abstraction while keeping the current
   subprocess checker as the default and rollback path.
2. P2C.2 implement an experimental long-lived worker behind an environment
   flag only after the abstraction exists. Status: implemented as an opt-in
   JSON-lines worker supervisor/protocol framework. It starts one long-lived
   subprocess, sends sanitized Lean code only, validates responses strictly,
   fails closed on invalid JSON/protocol violations/crashes, restarts on
   timeout, and keeps `subprocess` as the default and rollback path.
3. P2C.3 prove warm-worker feasibility. Status: completed as a non-live
   feasibility audit and report-only harness. No real warm Lean worker was
   implemented and no latency improvement is claimed, because the repo does
   not yet have a proven native Lean API, LSP/REPL adapter, or checker service
   that can reuse Mathlib imports while proving isolation, timeout
   cancellation, diagnostic parity, restart, and memory bounds. Mocked
   isolation/fail-closed tests are in place and do not run real Mathlib.
4. P2C.4 implement a safe narrow-import fast path with full Mathlib fallback.
   Status: implemented behind `AI4MATH_LEAN_IMPORT_STRATEGY`. The
   `generated_with_mathlib_fallback` strategy accepts only whitelisted generated
   module names, skips unsafe import strings, minimizes full `import Mathlib`
   candidates through conservative surface-syntax import inference when safe,
   and records each attempt with explicit fallback diagnostics. Full Mathlib
   fallback is still available, but only after import/unknown-identifier-style
   failures that justify it; syntax, type, and timeout failures no longer burn
   a silent full-Mathlib retry.
5. P2C.5 run an operator-approved VPS/direct checker benchmark, not live
   provider or public `/formalize`, before any production-default change.
   Status: completed/verified with the first VPS result. For
   `case=init_true`, `repeats=1`, `timeout_seconds=900`, output
   `/data/p2c5-lean-import-strategy-20260607T052535Z.json`, the run recorded
   `total_runs=2`, `passed_runs=2`, `fallback_runs=0`. The
   `generated_with_mathlib_fallback` strategy returned `PASS_WITH_SORRY` in
   `9.966s`; the `mathlib` strategy returned `PASS_WITH_SORRY` in `440.143s`.
   This proves narrow imports are promising for direct Lean checker latency on
   simple theorem statements that do not need Mathlib. It does not prove public
   `/formalize` latency is now about 10s. Real generated candidates may still
   contain `import Mathlib`, which requires safe minimization or fallback.
6. P2C.6 connect formalizer/prompt and candidate-path import support while
   keeping full Mathlib fallback and all hard gates unchanged. Status:
   implemented. The formalizer prompt now asks for top-level imports and an
   `imports` list, preferring safe narrower imports only when known and
   otherwise using `Mathlib`. The `imports` schema is backward-compatible as
   optional. The pipeline preserves candidate imports and applies only safe
   suggested modules under `Mathlib`, `Std`, or `Init` to the Lean code sent to
   the checker. Suggestions remain untrusted; the checker still sanitizes.
   Current production recommendation uses
   `AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback`, with
   `AI4MATH_LEAN_IMPORT_STRATEGY=mathlib` available as an explicit rollback
   override. Do not expand this phase into proof generation, automatic new
   definitions, or broad multi-round repair loops.
7. P2C.7 extend the operator direct checker benchmark with a more realistic
   theorem-statement corpus and a decision summary. Status: implemented, with
   a partial representative VPS direct-checker result recorded. The corpus
   includes Nat arithmetic, `Finset.range` finite sums, Int arithmetic,
   List/function statements, an intentionally too-narrow generated import
   probe, and a safe-looking invalid Mathlib module probe. Reports include
   per-case/per-strategy pass/fail counts, average seconds, statuses,
   fallback counts, and case decisions: `candidate_for_opt_in`,
   `fallback_required`, or `not_ready`. The recorded VPS report
   `/data/p2c7-lean-import-strategy-20260607T113105Z.json` covered
   `init_true` and `nat_arithmetic` only: `total_runs=4`, `passed_runs=4`,
   `fallback_runs=0`. `init_true` averaged `10.449s` with
   `generated_with_mathlib_fallback` versus `436.374s` with `mathlib`.
   `nat_arithmetic` averaged `4.284s` with
   `generated_with_mathlib_fallback` versus `403.974s` with `mathlib`.
   Both cases were `candidate_for_opt_in`. This shows simple Nat/Init theorem
   statements can be much faster under safe generated imports in the direct
   checker benchmark, but `finset_odd_sum`, fallback probes, and other heavier
   cases did not complete in this result. This remains direct checker only; it
   does not call live providers, Loogle, review endpoints, trusted writes, or
   public `/formalize`, and it is not a live `/formalize` latency result.
8. P2C.8 harden benchmark helper operator UX and safety. Status:
   implemented. The direct checker helper supports
   `--case-group light|representative|heavy|all`, defaults to `light`, keeps
   exact `--case`/`--cases` selection with comma-separated or
   whitespace-separated ids, prints per-run progress, warns on heavy cases,
   and writes partial reports on checker exceptions or `KeyboardInterrupt`
   when possible. Reports include `completed`, `aborted`, `error_count`,
   `started_at`, `finished_at`, `planned_runs`, and `completed_runs`.
   Current production recommendation is
   `AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback`; `mathlib`
   remains the explicit rollback strategy.
9. P2C.9 use representative direct checker results to decide whether any
   low-risk domains or case shapes may opt in to narrow imports in production.
   Status: implemented as an offline decision gate in
   `app.lean.import_strategy_decision`. It reads P2C benchmark JSON reports,
   requires completed reports, paired `mathlib` and
   `generated_with_mathlib_fallback` results, stable `PASS_WITH_SORRY`, no
   generated fallback, no Lean failure, and significant direct-checker speedup
   before it marks a case as a limited opt-in candidate. It does not run Lean,
   call live providers, call Loogle, call public `/formalize`, judge semantic
   equivalence, or write trusted data. This is a decision gate, not a default
   switch. Do not treat direct checker results as public `/formalize` latency
   results.
10. P2C.10 close out the Lean runtime/import-strategy phase and hand off to
    P3A. Status: documented. A later queue/runtime optimization pass changed
    the product recommendation to
    `AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback` after
    representative direct-checker evidence showed large safe-import speedups,
    including a complex `Finset` example around 25s versus about 526s with
    full `Mathlib`. The strategy still accepts only real Lean
    `PASS_WITH_SORRY` results, now tries safe narrow-import inference for
    production-shaped candidates that still output `import Mathlib`, and falls
    back to full `Mathlib` on any generated-import failure.

The preferred production target is a separate Lean checker service/container
with a bounded queue and a long-lived warm Lean runtime inside it, if a local
Lean interface can be proven for the pinned Lean/Mathlib version. A worker
that still shells out to `lake env lean` per request is not expected to solve
the P2B bottleneck. Narrow imports and language-server/REPL-style approaches
are possible later experiments, but must not be assumed correct without local
parity tests against the subprocess checker.

The P2C.2 reference `app.lean.workers.subprocess_json_worker` is for protocol
and parity experiments only. It still shells out through the existing
subprocess checker and should not be used to claim Lean latency improvement.
Real latency improvement still requires a native warm Lean worker/server or
equivalent runtime proven later, with unchanged Lean hard gates and fail-closed
behavior.

The P2C.3 report-only harness `app.lean.warm_worker_feasibility` records the
current blocker: a Python JSON-lines wrapper around `lake env lean` cannot
reuse Lean/Mathlib startup/import work.

P2C.4 is a separate conservative import strategy, not a warm worker. It may
reduce latency for candidates whose generated imports are much narrower than
`Mathlib`, but it is not a guaranteed latency fix. It does not weaken the Lean
gate because all accepted results still come from a real checker
`PASS_WITH_SORRY`, and only import/unknown-identifier failures are eligible to
fall back to the full Mathlib check. Rollback is:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
```

P2C.9 now provides the offline decision gate for representative direct checker
evidence. Only completed reports with stable `PASS_WITH_SORRY`, no generated
fallback, no Lean failures, and a significant speedup on realistic candidates
should justify default changes. The benchmark must still not be confused with
live public `/formalize` latency. Current production recommendation is
`AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback`, with
`AI4MATH_LEAN_IMPORT_STRATEGY=mathlib` as the rollback override. Native warm
Lean worker, Lean LSP/REPL adapter, or separate checker service work remains
available later if imports are not enough.

After P2C closeout, the recommended next implementation phase is P3A:
Mathlib-grounded semantic validation / lightweight AriaScorer. P3A should use
Mathlib-grounded context to improve semantic validation and reviewer evidence
for theorem statements that already pass Lean with `by sorry`. It must not add
proof generation, broad multi-round repair loops, automatic trusted writes, or
any weakening of Lean hard gates.

## P2D Async Formalize Queue

P2D design review found that the current API and persistence are already close
to an async task model:

- `POST /formalize` already returns a task-shaped JSON object with `task_id`
- `GET /formalize/{task_id}` already returns the full persisted task/result
- SQLite persistence already stores task status, errors, timings, retrieved
  candidates, Lean candidates, validation runs, and best-candidate linkage
- the frontend already has `getTask(...)` and a manual refresh button
- `/health` is a lightweight public handler returning `{"status":"ok"}`
- access control and rate limiting already wrap exact `POST /formalize` and
  `GET /formalize/{task_id}` consistently

P2D.1 implementation status: the in-process async queue MVP is implemented.
`POST /formalize` creates a persisted `PENDING` task and returns quickly;
background work runs the existing pipeline and `GET /formalize/{task_id}`
serves polling/result reads.

P2D.1/P2D.2 verification status: verified on the public VPS at
`https://leanformalizer.com`. The P2D.1 async formalize queue MVP is deployed,
and the P2D.2 frontend polling fix is deployed and passed browser live smoke.
After a public `/formalize` submission, the frontend first showed an
in-progress task and continued polling `GET /formalize/{task_id}` until the
same task automatically updated to `status=HUMAN_REVIEW`,
`validation=HIGH_CONFIDENCE`, `score=0.992`, `lean=PASS_WITH_SORRY`, and
`errors=No pipeline errors`.

Recorded timings for that live smoke were:

```text
total ~= 521.8s
canonicalize ~= 5.45s
normalize ~= 7.48s
retrieval ~= 6ms
formalize ~= 7.29s
lean_check ~= 490.2s
validation ~= 11.2s
persistence ~= 0ms
```

This verifies that the async queue and frontend polling fixed the long-request
UX and public 504 risk. It does not reduce Lean/Mathlib runtime cost. P2C.5
has now verified a narrow-import direct checker improvement for the trivial
`init_true` case only. P2C.6 connects safe import suggestions to candidate
generation and the existing checker path, but still does not claim public
`/formalize` latency improvement. P2C.7 adds the closer-to-real direct
checker benchmark corpus and decision summary. P2C.8 hardens benchmark helper
UX and safety with light/representative/heavy/all case groups, progress
output, and partial reports. P2C.9 adds the offline decision gate over
representative direct-checker benchmark JSON reports, not live provider or
public `/formalize` results. P2C.10 closes the runtime/import-strategy phase;
the recommended next phase is P3A Mathlib-grounded semantic validation.

### P2D.1 Implementation Surface

Implemented smallest in-process async queue:

1. Add `PENDING` and `RUNNING` task statuses.
2. Add a queue manager owned by FastAPI app state.
3. Change `POST /formalize` to validate/auth/rate-limit as today, create a
   persisted task with `PENDING`, enqueue the request, and return immediately
   with the same task response shape.
4. Reuse `GET /formalize/{task_id}` as the polling/result endpoint; do not add
   `/tasks/{id}` for the MVP.
5. Run the existing pipeline stages in a background worker, updating the same
   status/errors/timings/candidate records currently used by synchronous
   execution.
6. Keep public deployment defaults conservative:

   ```text
   AI4MATH_ASYNC_FORMALIZE_ENABLED=true
   AI4MATH_FORMALIZE_MAX_CONCURRENT=2
   AI4MATH_FORMALIZE_QUEUE_MAX_SIZE=2
   ```

7. On queue overflow, return `503 Service Unavailable` before any LLM or Lean
   work starts, with a clear `detail` and `Retry-After: 30`.
8. Keep `/health` independent from the queue and Lean runtime.

Schema changes are not required for P2D.1. Existing `created_at`,
`updated_at`, `status`, `errors`, and `timings` are enough for the MVP. If
operator UX later needs precise queue latency, add persisted
`queued_at`/`started_at`/`completed_at` through a migration in a later phase.

### P2D.1 Compatibility Rules

- Keep `POST /formalize` response JSON backward-compatible as a task object;
  early async responses simply have partial result fields.
- Existing clients that read only `task_id` and `status` should continue to
  work.
- Existing clients that expect `best_candidate` immediately must switch to
  polling `GET /formalize/{task_id}` until a terminal/review status appears.
- The frontend should auto-poll while status is `PENDING`, `RUNNING`,
  `CREATED`, `CANONICALIZED`, `NORMALIZED`, `RETRIEVED`, `GENERATED`,
  `LEAN_CHECKED`, or `VALIDATED`, then stop at `HUMAN_REVIEW`,
  `HUMAN_ACCEPTED`, or `REJECTED`.
- Candidate detail and human review controls should remain disabled until a
  candidate exists.
- Client disconnect must not cancel or corrupt a queued/running task.
- Historical P2D.1 note: the original in-memory queue could lose queued or
  running work on restart. P4B supersedes this with `formalize_queue_jobs`,
  queued-job recovery, and expired-lease reclaim while keeping the same public
  API behavior.

### P2D.1 Test Plan

Use mocked/offline components only:

- `POST /formalize` returns quickly with `task_id` and `PENDING` or `RUNNING`
  while a mock slow pipeline is blocked
- `GET /formalize/{task_id}` returns the final result after the worker
  completes
- `/health` responds while a mock formalization is running
- queue full returns the expected `429` or `503` and does not start LLM/Lean
- worker exception persists a structured task error and marks the task
  `REJECTED`
- missing or wrong product key is still rejected in controlled mode before
  enqueue
- public mode still needs no product key, and rate limiting still applies
- task not found still returns `404`
- `TIMEOUT`, `SYNTAX_ERROR`, nonzero Lean exits, and checker exceptions remain
  failed hard gates through the existing validation path

P2D.1 must not call live OpenAI, Loogle, public `/formalize`, or real Lean in
unit tests. It must not implement proof generation or weaken the human-review
trusted write boundary.

## Frontend Phase 1: Local Workbench

Implemented after the live-validated backend MVP. The frontend is a
production-shaped local UI skeleton under `frontend/` using Vite, React, and
TypeScript. It provides:

- natural-language theorem submission to `POST /formalize`
- task summary with canonical English, normalized intent, retrieval evidence,
  Lean candidate, Lean check result, validation score/verdict, and errors
- candidate detail loading through `GET /candidates/{candidate_id}`
- human accept/reject controls through the review API
- local API base URL and product API key settings

The frontend does not know server-side `OPENAI_API_KEY`, does not generate
proofs, and does not weaken the backend rule that only human acceptance writes
trusted formalizations. Production frontend deployment, authentication UX, task
history, and a trusted DB browser remain deferred.

Frontend Phase 1.5 passed local live UI smoke against the live-validated
backend path: backend online status, `HUMAN_REVIEW`, `HIGH_CONFIDENCE`, Lean
`PASS_WITH_SORRY`, parser-stable `.sum` + `Nat` Lean code, trusted DB
retrieval evidence, candidate detail, validation summary, and human review
controls were visible in the UI.

Frontend Phase 1.6 is limited to UI polish and status documentation. It keeps
the existing API contracts and backend safety boundaries while improving domain
field layout, labeling normalized intent/formal choices as interpretation
notes rather than checked Lean code, adding copy controls for displayed Lean
snippets, and clarifying human review request/result state.

## Phase 1: Lean Checker

Implement:

- local Lean project under `app/lean/project`
- temporary candidate file writing
- `lake env lean Candidate.lean`
- timeout handling
- Lean output classification
- code sanitizer

Acceptance:

- a valid theorem with `by sorry` passes
- syntax errors fail
- unknown identifiers fail
- `axiom`, `constant`, `unsafe`, and `example` are rejected

## Phase 2: LLM Client and Prompts

Implement:

- provider abstraction
- mock provider for tests
- JSON schema validation
- prompt files:
  - `canonicalizer.md`
  - `normalizer.md`
  - `formalizer.md`
  - `backtranslator.md`
  - `critic.md`
  - `repair.md`

Acceptance:

- each prompt returns parseable JSON
- malformed JSON is handled explicitly
- prompt hash or version is recorded

## Phase 3: API and Pipeline

Implement:

- `POST /formalize`
- `GET /formalize/{task_id}`
- core orchestrator
- task statuses
- background execution option

Acceptance:

- one end-to-end task can run locally
- task state is inspectable
- failures include stage-specific reports

## Phase 4: Database

Implemented as SQLite/SQLAlchemy persistence for the local MVP. PostgreSQL and
Alembic hardening remain deferred. Repository helpers cover:

- formalization tasks
- normalized intents
- retrieved candidates
- Lean candidates
- validation runs
- human reviews
- accepted formalizations

Acceptance:

- no trusted record can be created without a human accept operation
- validation runs are stored separately from candidates
- prompt and model provenance are stored

## Phase 5: Validation

Implement:

- hard gate aggregator
- hidden assumption check
- round-trip backtranslation
- critic check
- scoring

Acceptance:

- compiling but semantically suspicious statements are not automatically trusted
- added assumptions are flagged
- stronger typeclass assumptions are flagged

## Phase 6: Review

Implement:

- accept endpoint
- reject endpoint
- review queue endpoint if useful
- frontend or minimal review view remains deferred for the backend MVP; review
  data is exposed through API responses

Acceptance:

- accept promotes to trusted examples
- reject stores reviewer reason
- validation report is visible to reviewer

## Phase 7: Retrieval

Implemented trusted local retrieval over human accepted formalizations. Deferred
retrieval work remains listed below:

- vector search with pgvector
- LeanSearch beyond optional Loogle
- local Mathlib search if useful

Acceptance:

- retrieved context appears in formalizer input
- trusted and external raw retrieval payloads are stored
- external search failure does not crash the whole pipeline

## Phase 8: Optional Loogle Retrieval

Implemented optional Loogle external retrieval after trusted DB retrieval.
External retrieval is disabled by default and failures are recorded as warnings
without stopping the pipeline. Live Loogle smoke testing remains deferred.

## Phase 9: Benchmark Runner

Implemented the benchmark runner MVP with local JSONL smoke datasets and
offline defaults: mock LLM, fake Lean checker, in-memory persistence, and
external retrieval disabled.

Future benchmark expansion target:

Build first benchmark set:

```text
number_theory: 40
group_theory: 20
```

Metrics:

- Lean type-check success rate
- high-confidence rate
- human acceptance among high-confidence
- hidden-assumption failure rate
- average repair attempts

MVP targets:

```text
Lean type-check success rate >= 80%
Automatic high-confidence rate >= 50%
Human acceptance among high-confidence >= 85%
Average repair attempts <= 2
No hidden-assumption acceptance in reviewed samples
```

## Phase 10: Backtranslation Data Engine

After the trusted path is stable, add:

```text
Mathlib theorem statement
  -> informal natural-language paraphrase
  -> automatic filters
  -> optional human spot-check
  -> retrieval or training data
```

Backtranslated data must not enter trusted examples without review.

## First Demo Scenario

Input:

```text
前 n 个奇数之和等于 n 的平方。
```

Expected candidate:

```lean
import Mathlib

set_option autoImplicit false

theorem number_theory_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
```

Expected report:

```text
Lean check: pass with sorry
Hidden assumptions: pass
Round-trip: pass
Critic: pass
Verdict: HIGH_CONFIDENCE, pending human review
```
