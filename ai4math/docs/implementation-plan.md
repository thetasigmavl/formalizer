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

Conclusion: the 5-7 minute public `/formalize` latency is dominated by
Lean/Mathlib runtime cost, especially per-request Lean process startup plus
`import Mathlib` loading/checking. It is not primarily DNS, HTTPS, Nginx,
frontend, LLM provider, product key, or a missing Mathlib cache. Keep-warm or
preheat alone is unlikely to make requests finish in seconds because repeated
warm direct runs still took several minutes. Short-term MVP behavior is
acceptable if the public site works and Lean-backed requests take several
minutes. The next technical phase is P2C Lean checker runtime architecture:
investigate a long-lived Lean checker worker/server or other runtime design
while preserving the hard requirement that Lean failures reject candidates.

The ARIA paper, arXiv 2510.04520, "ARIA: An Agent for Retrieval and Iterative
Auto-Formalization via Dependency Graph", supports the current AI4Math
direction. It targets theorem statement auto-formalization rather than proof
generation, and combines dependency/concept graph decomposition, Lean/Mathlib
retrieval, iterative compiler feedback, and a semantic scorer. The main lesson
for this project is that compile/pass-with-sorry is necessary but not
sufficient: final semantic correctness needs Mathlib-grounded validation.

Roadmap order after P2B:

1. P2C Lean runtime architecture first.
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
   flag only after the abstraction exists.
3. P2C.3 add non-live tests for backend selection, worker result mapping,
   timeout/crash handling, sanitizer bypass prevention, and no stale state
   leakage.
4. P2C.4 run operator-approved VPS direct checker smoke, not live provider or
   public `/formalize`, and verify rollback to subprocess mode.
5. P2C.5 enable in production only after parity, bounded memory, deterministic
   timeout handling, and real latency improvement are proven.

The preferred production target is a separate Lean checker service/container
with a bounded queue and a long-lived warm Lean runtime inside it, if a local
Lean interface can be proven for the pinned Lean/Mathlib version. A worker
that still shells out to `lake env lean` per request is not expected to solve
the P2B bottleneck. Narrow imports and language-server/REPL-style approaches
are possible later experiments, but must not be assumed correct without local
parity tests against the subprocess checker.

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
