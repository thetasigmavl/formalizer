# Lean Runtime Architecture

## Purpose

This document describes the current Lean runtime boundary and the historical
P2C latency work behind it. The current checker backend remains `subprocess`.
`AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback` is the current
default/recommendation, and `AI4MATH_LEAN_IMPORT_STRATEGY=mathlib` is the
rollback override. The worker backend is still experimental; a warm
worker/service remains future work until it proves isolation, diagnostic
parity, timeout behavior, memory bounds, and rollback readiness. Only
`PASS_WITH_SORRY` passes the Lean hard gate.

## Historical P2C Background

P2C was the design and implementation phase for reducing Lean check latency
without weakening any AI4Math correctness boundary. P2B profiling showed that
the public VPS has a prepared Mathlib cache, but direct `lake env lean` checks
that import Mathlib still take about 422-488 seconds on the verified 2 vCPU /
4 GB RAM machine.

The bottleneck is per-request Lean process startup plus `import Mathlib`
loading/checking. It is not primarily DNS, HTTPS, Nginx, frontend, LLM
provider, product API key, or a missing Mathlib cache.

P2C.1 has implemented the backend abstraction described here while preserving
the current subprocess behavior. P2C.2 adds an experimental opt-in JSON-lines
worker backend framework. It is a supervisor/protocol path for a future warm
Lean/Mathlib checker, not a proven latency fix by itself. It does not
implement proof generation, trust promotion, or any relaxation of Lean hard
gates.

P2C.3 records the feasibility result: no real warm Lean worker is implemented
yet and no latency improvement is claimed. The repository has no proven native
Lean API, LSP/REPL adapter, or checker service that can reuse a loaded Mathlib
environment while also proving fresh per-candidate isolation, diagnostic
parity, timeout cancellation, restart behavior, and memory bounds. The
P2C.2 JSON-lines framework remains useful as the opt-in supervisor/protocol
path for future experiments, but the reference subprocess worker is not a
warm-runtime solution.

P2C.4 adds a separate experimental import strategy:
`generated_with_mathlib_fallback`. This is not a warm worker. It first tries
safe generated imports and accepts only `PASS_WITH_SORRY`; every other
generated-import result falls back to the full `import Mathlib` checker path.
The current production recommendation is to use
`generated_with_mathlib_fallback` by default, with
`AI4MATH_LEAN_IMPORT_STRATEGY=mathlib` as the rollback override.

P2C.7 has one partial VPS direct checker observation for simple Nat/Init cases:
`init_true` and `nat_arithmetic` both returned `PASS_WITH_SORRY` without
fallback under `generated_with_mathlib_fallback` and averaged about 4-10
seconds, while the full `mathlib` strategy averaged about 400-436 seconds.
This is a direct checker benchmark only, not a live `/formalize` end-to-end
latency proof. Mathlib-heavy cases such as `Finset.range` finite sums and
fallback probes still require fuller validation before any production opt-in.
Fallback and all hard gates remain required.

P2C.8 hardens the direct benchmark helper, not the production checker path.
The helper now defaults to the `light` case group, supports
`light|representative|heavy|all`, prints per-run progress, warns on heavy
cases, and writes partial reports on exceptions or interruption when possible.
This improves operator safety for measurement only. The current recommendation
is still controlled by `AI4MATH_LEAN_IMPORT_STRATEGY`; use
`generated_with_mathlib_fallback` by default and `mathlib` as rollback.

P2C.9 adds an offline decision gate over benchmark JSON reports. It does not
run Lean, call live providers, call Loogle, call `/formalize`, judge semantic
equivalence, or write trusted data. A later runtime optimization pass updated
the production recommendation to
`AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback` after
operator benchmark evidence, including a complex `Finset` case around 25s
versus about 526s with full `Mathlib`. The recommended next implementation
phase remains P3A Mathlib-grounded semantic validation.

P2D.1 adds an API-level in-process formalize queue so `POST /formalize`
returns quickly and a background worker runs the existing pipeline. This
changes request scheduling only: the default Lean checker backend is still
subprocess plus `lake env lean`, and `TIMEOUT`, `SYNTAX_ERROR`, nonzero exits,
and checker crashes remain failed hard gates.

The Lean checker latency fast path adds one production-safe subprocess command
optimization for simple Init-level theorem statements. When the sanitized
candidate surface is conservatively classified as Init-safe, the checker
rewrites the checked import block to `import Init` and invokes direct `lean`
instead of `lake env lean`. This is still real Lean checking and only
`PASS_WITH_SORRY` passes. It does not bypass the sanitizer, semantic
validation, human review, or any trusted-write boundary. Mathlib/Std-specific
or uncertain statements stay on the existing Lake/Mathlib path.

## Current Runtime Path

Current path for a normal `/formalize` task:

```text
LLM formalizer
  -> LeanCandidateDraft.lean_code
  -> CandidateResult.lean_code
  -> repository save_lean_candidate
  -> FormalizationPipeline.check_lean_candidates
  -> configured lean_checker callable
  -> app.lean.checker.check_lean_candidate
  -> LeanChecker.check
  -> sanitize_lean_candidate
  -> if Init-safe: .ai4math_tmp/candidate_*/Candidate.lean
  -> if Init-safe: lean .ai4math_tmp/candidate_*/Candidate.lean
  -> otherwise: .ai4math_tmp/candidate_*/Candidate.lean
  -> otherwise: lake env lean .ai4math_tmp/candidate_*/Candidate.lean
  -> LeanCheckResult
  -> SemanticValidator hard gates
  -> rank for HUMAN_REVIEW or REJECTED
```

## Local And WSL Lean Project Setup

Live Lean checks require a prepared Lake project and cache. The checked-in
template lives at `app/lean/project`, but on WSL a project under `/mnt/c` or
`/mnt/d` can be much slower for Mathlib because `lake env lean` touches many
small files. Prefer a Linux-filesystem path such as:

```bash
export AI4MATH_LEAN_PROJECT_DIR="$HOME/ai4math-lean-project"
export AI4MATH_LEAN_TIMEOUT_SECONDS=180
```

Prepare the project manually:

```bash
cd /mnt/d/ai4mathproject/ai4math
mkdir -p "$HOME/ai4math-lean-project"
cp -a app/lean/project/. "$HOME/ai4math-lean-project/"

cd "$HOME/ai4math-lean-project"
test -f lean-toolchain
test -f lakefile.toml
test -f lake-manifest.json
lake update
lake exe cache get
# If cache artifacts are unavailable for the pinned revision:
# lake build
```

Direct smoke before blaming `/formalize`:

```bash
cat > "$HOME/ai4math-lean-project/Candidate.lean" <<'LEAN'
import Mathlib

set_option autoImplicit false

theorem ai4math_lean_smoke (n : Nat) : n = n := by
  rfl
LEAN

cd "$HOME/ai4math-lean-project"
lake env lean Candidate.lean
```

If the direct command times out or fails, fix the Lean project/cache first.
Provider keys, base URLs, product auth, and Loogle are not the cause of a
direct Lean failure. `TIMEOUT`, `SYNTAX_ERROR`, import/type errors, and checker
crashes remain failed hard gates.

### Where Lean Code Is Created

`app/core/pipeline.py` calls `llm_client.formalize(...)` after
canonicalization, normalization, and retrieval. The formalizer returns
`LeanCandidateDraft` objects. Each draft contains:

- `theorem_name`
- `lean_code`
- `imports`
- `formalization_notes`
- `possible_issues`
- `confidence`

The pipeline converts drafts to `CandidateResult` objects and persists each
candidate through `save_lean_candidate`. At this point the Lean code is still
the generated candidate text, except that P2C.6 may apply safe suggested
imports from the draft `imports` list to the top import block before the
candidate is checked. Suggested imports are not trusted input: only module
names under `Mathlib`, `Std`, or `Init` are applied, unsafe suggestions are
ignored, and the checker later sanitizes and normalizes the final candidate
text.

### How Lean Is Invoked

`FormalizationPipeline.__init__` builds the default checker from
`AppSettings` when no test checker is injected. P2C adds an explicit backend
selector. The production default remains `subprocess`:

```text
check_lean_candidate(
  lean_code,
  project_dir=settings.lean_project_dir,
  timeout_seconds=settings.lean_timeout_seconds,
  backend_name=settings.lean_checker_backend,
)
```

`AI4MATH_LEAN_CHECKER_BACKEND` defaults to `subprocess`. `worker` is accepted
only when `AI4MATH_LEAN_WORKER_COMMAND` is configured. Unknown backend names
or missing worker command fail closed at settings load or checker construction
time; they do not fall back to an unimplemented or unsafe runtime.

`AI4MATH_LEAN_IMPORT_STRATEGY` defaults to
`generated_with_mathlib_fallback`. Unknown values fail closed at settings load
or checker construction time. Supported values are:

```text
generated_with_mathlib_fallback
mathlib
```

The Init-safe direct checker fast path is controlled separately:

```text
AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED=true
AI4MATH_LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED=true
```

Unknown boolean values fail closed during settings/checker construction. The
fast path is enabled by default only for the subprocess backend. The worker
backend remains experimental and does not use direct `lean` because its
protocol does not model command-kind selection.

`check_lean_candidate` constructs `LeanChecker`, which delegates to a
`LeanCheckerBackend`. The current `SubprocessLeanCheckerBackend` resolves the
project directory from the explicit argument, then
`AI4MATH_LEAN_PROJECT_DIR`, then `app/lean/project`. It validates that the
directory exists and contains:

- `lean-toolchain`
- `lake-manifest.json`
- `lakefile.toml` or `lakefile.lean`

`SubprocessLeanCheckerBackend.check` then:

1. runs `sanitize_lean_candidate`
2. creates `<project>/.ai4math_tmp/candidate_*/Candidate.lean`
3. writes the sanitized Lean code
4. invokes:

   ```text
   lake env lean .ai4math_tmp/candidate_*/Candidate.lean
   ```

5. captures stdout, stderr, return code, elapsed time, command, timeout, the
   project directory, candidate path, and sanitized code

The subprocess runner is `subprocess.run(..., capture_output=True, text=True,
check=False, timeout=timeout_seconds)`.

For Init-safe candidates, `LeanChecker.check` may instead call
`SubprocessLeanCheckerBackend.check_direct`, which writes the same temporary
candidate file and invokes:

```text
lean .ai4math_tmp/candidate_*/Candidate.lean
```

The direct command receives sanitized code with checked imports rewritten to
`import Init`. It captures the same stdout, stderr, return code, elapsed time,
timeout, project directory, candidate path, and sanitized code fields. The
result report also records:

```text
checker_backend
checker_command_kind        # direct_lean | lake_env_lean | worker
import_strategy
fast_path_attempted
fast_path_used
fast_path_fallback_reason
checked_imports
original_imports
import_minimized
```

The experimental worker backend path is:

```text
LeanChecker(worker)
  -> sanitize_lean_candidate
  -> JSON line request with sanitized lean_code only
  -> long-lived worker subprocess stdin/stdout
  -> strict response validation
  -> LeanCheckResult
```

The worker backend starts the command from `AI4MATH_LEAN_WORKER_COMMAND`,
performs a JSON-lines readiness ping, serializes checks with a lock, and
expects one JSON object response per check. The response must include a valid
`LeanCheckStatus`. `passed=true` is accepted only with
`PASS_WITH_SORRY`; `PASS_WITH_SORRY` with `passed=false`, nonzero return code
with pass, invalid JSON, invalid status, mismatched request id, and other
protocol violations all become `OTHER_ERROR` with `passed=false`. Per-check
timeout kills/restarts the worker and returns `TIMEOUT` with `passed=false`.
Worker crash, short-lived exit after a response, or process exit without a
response returns `OTHER_ERROR` with `passed=false`. The backend recycles the
worker after `AI4MATH_LEAN_WORKER_MAX_CHECKS` checks.

The bundled `app.lean.workers.subprocess_json_worker` is a reference protocol
worker only. It delegates each request to `SubprocessLeanCheckerBackend`, so it
still pays per-request `lake env lean` and is not expected to reduce Mathlib
latency. A real speedup requires a native warm Lean worker/server or equivalent
runtime proven against the pinned Lean/Mathlib version. P2C.3 adds the
report-only `app.lean.warm_worker_feasibility` harness to record this blocker
and future proof points without running Lean or Lake.

The experimental P2C.4 import path is:

```text
LeanChecker.check
  -> sanitize_lean_candidate
  -> inspect top generated import block
  -> if safe narrow imports, try generated imports
  -> if full Mathlib, infer safe narrow imports from surface syntax when possible
  -> accept only PASS_WITH_SORRY
  -> otherwise rewrite to import Mathlib and run fallback
  -> return generated pass or fallback result as LeanCheckResult
```

Safe generated import modules must be exactly module-style tokens under
`Mathlib`, `Std`, or `Init`, such as `Mathlib.Data.Nat.Basic` or `Std`.
Arbitrary paths, quotes, semicolons, whitespace injections, and non-module
tokens are skipped before the generated-import attempt; the checker then uses
the full Mathlib fallback. The backend still runs the sanitizer before every
actual check attempt. A top-level `import Mathlib` is not accepted as a
generated import by itself; it first goes through conservative surface-syntax
inference for common Init, Nat/Int/Rat/Real, Finset, List, Set, Function, and
basic algebraic-structure statements. If inference is uncertain, the generated
attempt is skipped and the full Mathlib fallback remains authoritative.

The Init-safe direct command path is more conservative than the generated
import strategy. It is allowed only for surface syntax using core objects such
as `Nat`, `Int`, `Bool`, `Prop`, equality, theorem parameters, and basic logic,
with the final theorem body still exactly `by sorry`. It can minimize an
explicit `import Std`, `import Mathlib`, or sanitizer-inserted import to checked
`import Init` only when the rest of the statement is clearly Init-safe, such as
a Nat equality statement.

It must not run for surface syntax involving `Finset`, `Fintype`, `Set`,
`Real`, `Rat`, algebraic structures such as `Group`, `CommGroup`, `Monoid`, or
`Semigroup`, `BigOperators`, sums/ranges, Mathlib namespaces/modules, unknown
qualified identifiers, or tactics such as `ring`, `linarith`, `norm_num`,
`omega`, `simp`, or `simp?`. Unknown or uncertain syntax stays on the
generated-import path with full Mathlib fallback, or directly on the normal
Lake/Mathlib path.

If a direct Init attempt returns `UNKNOWN_IDENTIFIER` or `IMPORT_ERROR` and the
original candidate was not explicitly Init-only, the checker may fall back to
the normal configured checker path. `TIMEOUT`, `SYNTAX_ERROR`, nonzero
unclassified failures, crashes, and explicit Init-only failures are not
swallowed by the fast path. They remain failed Lean hard gates unless the
normal fallback was explicitly allowed and independently returns
`PASS_WITH_SORRY`.

### Sanitizer Contract

The checker rejects forbidden candidates before Lean runs. The sanitizer:

- strips Markdown fences
- rejects `axiom`, `constant`, `constants`, `unsafe`, and `opaque`
- rejects `example`
- rejects custom declarations such as `def`, `abbrev`, `inductive`,
  `structure`, `class`, and `instance`
- requires exactly one `theorem`
- requires the theorem body to be exactly placeholder style:

  ```lean
  := by
    sorry
  ```

- inserts `import Mathlib` if there is no import
- inserts `set_option autoImplicit false` if missing

P2C must preserve this static gate or a stricter equivalent before any warm
checker path runs.

### Timeout And Classification

Timeout is configured by `AI4MATH_LEAN_TIMEOUT_SECONDS`, validated as a
positive number in `app/core/config.py`, and passed to the checker. The local
default is 30 seconds. The current small VPS baseline is 600 seconds.

Current normalized statuses are:

```text
PASS_WITH_SORRY
SYNTAX_ERROR
UNKNOWN_IDENTIFIER
TYPE_MISMATCH
INSTANCE_SYNTHESIS_FAILED
IMPORT_ERROR
TIMEOUT
OTHER_ERROR
```

Only `PASS_WITH_SORRY` sets `passed = true`. `TIMEOUT`, `SYNTAX_ERROR`, and
every other status set `passed = false`.

Subprocess timeout raises `subprocess.TimeoutExpired`; the checker converts it
to `LeanCheckStatus.TIMEOUT`, `passed = false`, `returncode = None`, and
message `Lean check timed out`.

## Checker Path Benchmark

`app.lean.checker_path_benchmark` is an offline operator helper for measuring
the command path itself. It does not call `/formalize`, LLM providers, Loogle,
review endpoints, or trusted writes. By default it is a dry run and does not
execute Lean or Lake:

```bash
python -m app.lean.checker_path_benchmark
```

Real small checks are explicit opt-in:

```bash
python -m app.lean.checker_path_benchmark --run-real --timeout 120
```

The default small cases are:

```text
direct lean + import Init + Nat equality
lake env lean + import Init + Nat equality
lake env lean + import Std + Nat equality
```

The heavy Mathlib case is disabled unless explicitly requested:

```bash
python -m app.lean.checker_path_benchmark --run-real --include-mathlib-heavy
```

Reports can be JSON and optionally Markdown. Each run records command kind,
imports, duration, exit status, stdout/stderr previews, and classifications
such as `PASS_WITH_SORRY`, `TIMEOUT`, `SYNTAX_ERROR`, `NONZERO_EXIT`,
`SKIPPED`, or `DRY_RUN`. Missing Lean/Lake executables or missing Lake project
files are reported as explainable skipped runs, not as validation passes.

### Pipeline Consumption

`FormalizationPipeline.check_lean_candidates` calls the checker for each
candidate and stores `candidate.lean_check_result`. Unexpected checker
exceptions are converted to `OTHER_ERROR` with `passed = false`.

`SemanticValidator` receives the `lean_check_result`. The deterministic hard
gate in `app/validation/hard_gates.py` passes Lean type-check only when:

```text
lean_check_result.passed is true
and classification is PASS_WITH_SORRY
```

If all generated candidates fail Lean, ranking records a `lean_check` error and
the task becomes `REJECTED`. A validation verdict of `HIGH_CONFIDENCE` still
does not write trusted data; only human review acceptance can write the
trusted layer.

## P2C Requirements

Any faster runtime must preserve:

- exact statement-level Lean checking semantics for accepted candidates
- theorem statements only, with `by sorry`; no proof generation
- `TIMEOUT`, `SYNTAX_ERROR`, import errors, unknown identifiers, type errors,
  and checker crashes as failed hard gates
- the existing `LeanCheckResult` shape or a backward-compatible superset
- deterministic error classification, elapsed time, timeout, command/backend
  metadata, stdout, stderr, and sanitized code in reports
- per-request isolation enough that declarations, options, namespaces, opened
  scopes, or errors from one candidate cannot affect the next candidate
- no trusted-boundary leaks: accepted formalizations still require human
  review, and checker state cannot promote data to trusted storage
- bounded queue length, memory use, worker lifetime, and process growth
- explicit timeout and cancellation semantics per candidate
- Docker/VPS deployability on the current public website architecture
- compatibility with public mode where users submit only math problems and do
  not provide product or provider keys
- simple rollback to the current subprocess checker

## Candidate Designs

### A. Keep Current Subprocess Checker

Description: keep spawning `lake env lean Candidate.lean` per candidate.

Expected latency impact: none. On the verified small VPS, direct
`import Mathlib` checks remain about 422-488 seconds.

Implementation complexity: none.

Correctness risk: lowest, because this is the current validated path.

Operational risk: low, but public requests remain slow and occupy the API
worker for several minutes.

Docker/VPS impact: no change. Keep `AI4MATH_LEAN_TIMEOUT_SECONDS=600` and the
long exact `/formalize` reverse-proxy timeout.

Testing requirements: existing mocked tests plus periodic operator-owned
direct Lean smoke checks.

Assessment: acceptable short-term fallback and rollback target, but not a
latency solution.

### B. Larger VPS Only

Description: move the current subprocess checker to a machine with more CPU,
RAM, faster storage, or all three.

Expected latency impact: possibly meaningful, but uncertain without direct
measurement. It may reduce minutes, but it still pays per-request Lean startup
and `import Mathlib`.

Implementation complexity: low in code, moderate in operations.

Correctness risk: low. The checker semantics stay the same.

Operational risk: medium. Cost increases, capacity planning changes, and the
slow architecture remains.

Docker/VPS impact: no app architecture change; may need revised Compose
resource limits, timeout baseline, and monitoring expectations.

Testing requirements: repeat direct Lean smoke, public non-live checks, and one
operator-approved live smoke if production behavior must be confirmed.

Assessment: useful capacity mitigation, not the preferred P2C architecture.

### C. Long-Lived Worker With Warm Lean Runtime

Description: introduce a worker that accepts sanitized Lean snippets and checks
them through a Lean runtime that has already loaded Mathlib. The worker may be
a Python supervisor around a local Lean adapter or a native Lean executable
using Lean APIs, but the exact local interface must be proven against the
pinned Lean/Mathlib version before production use.

Expected latency impact: potentially high if Mathlib can be loaded once and
each candidate can be checked in a fresh elaboration context. It must be
measured; a worker that merely calls `lake env lean` internally will mostly
reproduce the current latency.

Implementation complexity: high. It needs backend abstraction, worker
protocol, request isolation, timeout/cancellation, restart behavior, and
result normalization.

Correctness risk: medium to high until isolation is proven. The main risk is
stale Lean environment state: previous declarations, options, namespaces, open
scopes, or diagnostics affecting later checks.

Operational risk: medium. A warm worker may leak memory, wedge on a hard
candidate, or need periodic recycling.

Docker/VPS impact: can start as an experimental backend inside the API
container, but production should prefer a bounded worker process or sidecar so
the API can restart or fall back independently.

Testing requirements:

- parity tests against the subprocess checker on controlled snippets
- pass, syntax error, unknown identifier, type mismatch, import error, and
  timeout cases
- repeated checks proving no stale declaration leakage
- worker restart and timeout tests
- memory growth tests over repeated requests

Assessment: promising, but only if a true warm Lean interface is locally
validated.

### D. Separate Lean Checker Service Or Container

Description: run Lean checking behind a local service boundary with a bounded
queue. The service owns the warm worker pool and exposes a small internal API
or local IPC protocol to the FastAPI pipeline.

Expected latency impact: same potential as C if the service uses a real warm
Lean runtime; no benefit if it still shells out per request.

Implementation complexity: highest. It adds service lifecycle, health/readiness
checks, queue limits, deployment wiring, and rollback.

Correctness risk: medium. The service boundary can improve isolation if each
job gets a fresh Lean context or if workers are recycled aggressively.

Operational risk: medium to high, but more manageable than embedding all warm
state in the API process. Operators can restart the checker without restarting
the frontend or API, and can fall back to subprocess mode.

Docker/VPS impact: adds an optional `ai4math-lean-checker` service/container,
likely bound to localhost or a private Compose network. On the current 2 vCPU /
4 GB VPS, default concurrency should be 1 until profiling supports more.

Testing requirements:

- all C tests
- service health/readiness tests
- queue full behavior
- API fallback behavior when the checker service is unavailable
- Compose smoke with no live provider and no `/formalize`

Assessment: recommended production target, implemented only after a small
abstraction and local worker spike.

### E. Narrow Imports Or Import Minimization

Description: generate or infer smaller imports instead of always importing all
of Mathlib.

Expected latency impact: potentially large for statements whose dependencies
fit in small modules. Impact is statement-dependent.

Implementation complexity: medium to high. It requires reliable import
selection, fallback behavior, and validation that a narrower import does not
change accepted semantics or create false failures.

Correctness risk: medium. Missing imports can create false Lean failures.
Over-aggressive import changes can also obscure whether a term is available
from intended Mathlib context.

Operational risk: low to medium. It does not add a long-lived process, but it
can increase repair loops and Lean checks if guessed imports fail.

Docker/VPS impact: no new service. The checker still runs in the same project.

Testing requirements:

- import minimization tests per target domain
- fallback to `import Mathlib`
- validation that `IMPORT_ERROR` remains a failure
- timing comparisons for common number theory and group theory statements

Assessment: useful later and complementary to P3A Mathlib grounding, but not
the first P2C fix because bad guesses can multiply expensive checks.

### F. Lean Language-Server Or REPL-Style Adapter

Description: use a Lean language-server, REPL, or editor-style process that
can keep Mathlib warm and check changing snippets.

Expected latency impact: potentially high if it reuses imported modules and
supports fast document checks.

Implementation complexity: high and currently unverified in this repo. The
interface, lifecycle, diagnostics, and cancellation behavior must be proven
locally for Lean 4.29.1 and the pinned Mathlib revision.

Correctness risk: medium to high until proven. Editor-style diagnostics may
not map one-to-one to `lake env lean` output, and document state can persist
unless carefully reset.

Operational risk: medium. Long-lived editor-style processes can wedge or leak
memory, and tooling interfaces may change.

Docker/VPS impact: similar to D if wrapped as a checker service.

Testing requirements:

- local proof-of-concept only; do not rely on undocumented assumptions
- classification parity against subprocess results
- cancellation and timeout parity
- repeated isolation tests

Assessment: acceptable as an experimental implementation path for C/D, not as
a committed production design until locally proven.

## Recommendation

Use a staged D-over-C plan: keep the subprocess checker as the default and
rollback path, add an abstraction first, then experiment with a long-lived warm
checker worker, and only promote it through a separate checker service after
parity and operational tests pass.

The key design rule is that the public API should not know whether Lean was
checked by subprocess or worker. It should receive the same normalized
`LeanCheckResult`, and validation should continue to accept only
`PASS_WITH_SORRY`.

## Staged Implementation Plan

### P2C.1 Checker Backend Abstraction

Implemented as a behavior-preserving backend boundary. It does not add a
worker, service, async queue, proof generation, import optimization, or Lean
weakening.

Current shape:

```text
LeanCheckerBackend.check(lean_code: str) -> LeanCheckResult
SubprocessLeanCheckerBackend  # current behavior
```

Configuration should be explicit and default to subprocess:

```text
AI4MATH_LEAN_CHECKER_BACKEND=subprocess
```

Future values can include `worker` or `service`, but they must be disabled
unless implemented and tested. In P2C.1, unknown backend names fail closed
during settings load or checker construction.

Acceptance:

- existing API and tests keep using the subprocess backend by default
- `LeanCheckResult` remains backward compatible
- all hard-gate validation behavior is unchanged
- timing stage remains `lean_check`

### P2C.2 Experimental Worker Behind Env Flag

Implemented as an experimental JSON-lines worker backend framework. It remains
disabled by default and is enabled only with:

```text
AI4MATH_LEAN_CHECKER_BACKEND=worker
AI4MATH_LEAN_WORKER_COMMAND=<json-lines-worker-command>
AI4MATH_LEAN_WORKER_STARTUP_TIMEOUT_SECONDS=30
AI4MATH_LEAN_WORKER_MAX_CHECKS=100
```

Subprocess remains the default and rollback path:

```text
AI4MATH_LEAN_CHECKER_BACKEND=subprocess
```

Required worker behavior:

- run the same sanitizer before checking; sanitizer rejection must not call the
  worker
- send sanitized Lean code only over JSON Lines
- enforce per-job timeout
- return deterministic normalized classifications
- kill and restart the worker on timeout, crash, protocol error, or max-check
  recycle
- expose readiness through a startup ping
- serialize checks with a single-flight lock unless a later service layer
  proves safe concurrency
- for any native warm implementation, load or prepare Mathlib once at startup
  only if the local Lean interface supports it
- for any native warm implementation, check each candidate in a fresh Lean
  context or prove equivalent isolation

The current reference subprocess JSON worker is for protocol/parity tests only
and does not solve latency because it still shells out per request.

### P2C.3 Warm Worker Feasibility

Completed as a feasibility audit and non-live harness, not as a native warm
worker implementation. The conclusion is blocked for now: wrapping
`lake env lean` in a Python JSON-lines worker cannot reduce the measured
400-500 second Lean/Mathlib check cost because it still starts Lean and
imports Mathlib for each request. A safe latency claim requires a native warm
worker/server, Lean LSP/REPL adapter, or separate checker service that proves
import reuse and fresh candidate isolation.

Current non-live tests do not require live OpenAI, Loogle, public
`/formalize`, or real Mathlib startup. They cover:

- backend factory selects subprocess by default
- worker backend is selected only by explicit env flag
- mock worker pass, syntax error, type mismatch, unknown identifier, timeout,
  and crash responses map to current `LeanCheckResult` fields
- sanitizer rejection does not reach the worker
- repeated mocked isolation probes do not leak declarations or options across
  requests
- timeout remains failed and does not pass validation
- API tests with injected fake checker still behave as today

Optional controlled Lean tests can be marked slow/manual and run only against a
local prepared Lean project. Native/LSP/REPL worker or checker-service work
remains a later option if P2C.4 narrow imports do not reduce enough latency.

### P2C.4 Safe Narrow Imports With Mathlib Fallback

Implemented as a safe import strategy with full Mathlib fallback:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback
```

Current production recommendation and rollback:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback
# rollback:
# AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
```

Rules:

- sanitizer runs before any import strategy attempt
- generated imports are used only if every top import token is a safe module
  under `Mathlib`, `Std`, or `Init`
- top-level `import Mathlib` is minimized through conservative import inference
  when surface syntax is recognized; otherwise it skips directly to full Mathlib
- unsafe or empty generated imports skip directly to full Mathlib
- generated-import `PASS_WITH_SORRY` may be returned as the final result
- generated-import `TIMEOUT`, `SYNTAX_ERROR`, import error, type error,
  `OTHER_ERROR`, nonzero exit, or worker crash never pass by themselves
- fallback to full `import Mathlib` runs on any generated-import failure
- if fallback fails, the final result fails
- `LeanCheckResult` keeps backward-compatible fields and adds import attempt
  metadata for diagnostics, including original imports, checked imports,
  inferred imports, minimization reason, and fallback usage

This does not guarantee lower latency. It can only help when a candidate's
safe narrow imports avoid enough of full Mathlib startup/import work, and that
must be measured on the target VPS.

P2C.5 benchmark scope is only operator-approved, non-provider Lean checks:

1. deploy or run with `AI4MATH_LEAN_IMPORT_STRATEGY=mathlib` as baseline
2. run direct controlled checker snippets, not live provider calls and not
   public `/formalize`
3. repeat with `AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback`
4. compare pass/fail classifications, fallback frequency, timings, memory,
   CPU, timeout behavior, and rollback
5. decide whether prompt/import selection should be tuned

Rollback must be one environment change plus restart:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
```

Keep `AI4MATH_LEAN_CHECKER_BACKEND=subprocess`,
`AI4MATH_LEAN_TIMEOUT_SECONDS=600`, and the current public async queue behavior
until the import strategy is proven.

### P2C.5 Direct Checker Benchmark

Implemented as an operator-run benchmark helper, not an automatic deployment
or production-default change:

```bash
cd /opt/ai4math/app/ai4math
bash deploy/benchmark_lean_import_strategy.example.sh
```

The helper runs `python -m app.lean.direct_benchmark` inside the API container
against `/lean-project`. It compares:

```text
mathlib
generated_with_mathlib_fallback
```

P2C.7 extends the benchmark cases while preserving the same direct-checker
scope. The controlled theorem-statement snippets all use `by sorry` and now
cover:

- a minimal `Init` import case
- narrow Nat arithmetic statements
- a production-shaped `Finset.range` finite-sum statement
- Int arithmetic
- List and function statements
- a safe but intentionally too-narrow generated import probe that may require
  full Mathlib fallback
- a safe-looking invalid Mathlib module probe that must not become a
  generated-import pass

The JSON report records candidate name, import strategy, `LeanCheckResult`
classifications, elapsed seconds, commands, stderr/stdout tails, import
attempts, and whether full Mathlib fallback was used. P2C.7 also adds
`summary.per_case_strategy` with passed count, failed count, average seconds,
statuses, and fallback count, plus `summary.case_decisions` with these
classifications:

```text
candidate_for_opt_in
  generated_with_mathlib_fallback returned PASS_WITH_SORRY without fallback
  and was faster than the Mathlib baseline

fallback_required
  the generated strategy succeeded only after full Mathlib fallback

not_ready
  generated strategy failed, timed out, had a syntax/import/type/nonzero/crash
  style failure, lacks a reliable baseline, or was not faster
```

First verified VPS result:

```text
output_path: /data/p2c5-lean-import-strategy-20260607T052535Z.json
case: init_true
repeats: 1
timeout_seconds: 900
total_runs: 2
passed_runs: 2
fallback_runs: 0

generated_with_mathlib_fallback:
  runs: 1
  passed: 1
  fallback: 0
  avg_seconds: 9.966
  statuses: PASS_WITH_SORRY

mathlib:
  runs: 1
  passed: 1
  fallback: 0
  avg_seconds: 440.143
  statuses: PASS_WITH_SORRY
```

Conclusion: for an `Init`-level theorem statement that does not need Mathlib,
`generated_with_mathlib_fallback` can reduce direct Lean checker latency from
about 440 seconds to about 10 seconds while both strategies still return
`PASS_WITH_SORRY` and no fallback is used. It is a direct checker benchmark
only, not a public `/formalize`
latency result: real LLM-generated candidates may still include
`import Mathlib`, and semantic validation plus human review remain separate
pipeline stages.

Partial P2C.7 VPS representative result:

```text
output_path: /data/p2c7-lean-import-strategy-20260607T113105Z.json
scope: direct Lean checker only; not live /formalize
total_runs: 4
passed_runs: 4
fallback_runs: 0

case: init_true
generated_with_mathlib_fallback: PASS_WITH_SORRY, avg_seconds=10.449, fallback=0
mathlib: PASS_WITH_SORRY, avg_seconds=436.374, fallback=0
decision: candidate_for_opt_in

case: nat_arithmetic
generated_with_mathlib_fallback: PASS_WITH_SORRY, avg_seconds=4.284, fallback=0
mathlib: PASS_WITH_SORRY, avg_seconds=403.974, fallback=0
decision: candidate_for_opt_in
```

Conclusion: simple Nat/Init theorem statements can benefit dramatically from
safe generated imports in the direct checker benchmark. Later operator
benchmarking also measured a complex `Finset` generated-import path around
25 seconds versus about 526 seconds with full `Mathlib`, supporting the
current production recommendation to use generated imports with fallback. This
still does not prove every live public `/formalize` request is fast, because
the run did not include a live LLM, public `/formalize`, semantic validation
timing, or review flow.

The production recommendation and rollback are:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback
# rollback:
# AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
```

The helper must not be used as cron or routine uptime monitoring. It does not
call `/formalize`, LLM providers, Loogle, review endpoints, or trusted-data
write paths. It measures checker runtime only; it does not validate semantic
faithfulness and cannot promote a candidate to trusted data.

Useful overrides:

```bash
AI4MATH_P2C5_REPEATS=3 \
AI4MATH_P2C_CASE_GROUP=representative \
AI4MATH_P2C5_OUTPUT_PATH=/data/p2c8-lean-import-strategy.json \
bash deploy/benchmark_lean_import_strategy.example.sh
```

Case groups:

```text
light
  quick smoke cases: init_true, nat_identity, nat_arithmetic

representative
  light plus moderate Int/List/function cases; avoids known heavy fallback probes

heavy
  finset_odd_sum, generated_import_fallback_probe,
  invalid_import_module_fallback; can take many minutes per strategy

all
  every case; requires explicit operator choice
```

The helper prints planned run count, current case id, case group, strategy,
repeat index, started timestamp, finish status, elapsed seconds, and fallback
use. Reports include `completed`, `aborted`, `error_count`, `started_at`,
`finished_at`, `planned_runs`, and `completed_runs`. A partial report can be
used for long-task diagnosis after checker exceptions or Ctrl-C, but failed or
aborted runs are still failures and never pass.

To list available cases without running Lean:

```bash
bash deploy/benchmark_lean_import_strategy.example.sh --list-cases
# or:
AI4MATH_P2C5_LIST_CASES=1 \
bash deploy/benchmark_lean_import_strategy.example.sh
```

If the generated-import strategy fails, times out, falls back frequently, or
does not show a clear direct-checker latency benefit on realistic candidates,
roll back with:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
```

P2C.9 is implemented as an offline decision gate:

```bash
python -m app.lean.import_strategy_decision \
  /data/p2c8-lean-import-strategy.json \
  --output /data/p2c9-import-strategy-decision.json
```

It reads one or more direct-checker benchmark JSON reports and emits a
conservative operator-facing decision. It does not run Lean, call live
providers, call Loogle, call public `/formalize`, judge semantic equivalence,
or write trusted data. A case is eligible only when the report is completed,
both `mathlib` and `generated_with_mathlib_fallback` results are present,
both strategies reliably return `PASS_WITH_SORRY`, the generated strategy
does not use full Mathlib fallback, no `TIMEOUT`, `SYNTAX_ERROR`, nonzero exit,
`OTHER_ERROR`, or worker crash appears, and the direct-checker speedup clears
the configured threshold on an eligible case group. Heavy/fallback/not-ready
cases are not automatic opt-ins.

If a future decision report is unfavorable for a new case family, keep that
case family on the Mathlib rollback path:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
```

If the decision report is favorable, it is still only evidence for a
human/operator decision. A production experiment requires explicit approval,
a limited scope, and rollback readiness. It must not be described as proof
generation, a semantic correctness proof, or public `/formalize` latency
evidence.

### P2C.6 Prompt/Candidate Import Support

Implemented as safe wiring between candidate generation and the existing
checker import strategy. The formalizer
prompt now asks candidates to include top-level imports in `lean_code` and the
same module names in the `imports` list. It prefers safe narrower imports only
when known and otherwise uses `Mathlib`. The `imports` field is
backward-compatible as optional.

The pipeline preserves candidate imports and overlays only safe suggested
modules under `Mathlib`, `Std`, or `Init` onto the candidate top import block
before the checker runs. Unsafe, missing, or invalid suggestions are ignored by
that overlay. The checker still sanitizes every candidate, and production
currently recommends:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback
```

In `generated_with_mathlib_fallback` mode, full `import Mathlib` candidates may
first be rewritten to inferred narrow imports when surface syntax is recognized.
Generated-import `PASS_WITH_SORRY` may be returned as final. Generated-import
`TIMEOUT`, `SYNTAX_ERROR`, import/type errors, nonzero exits, `OTHER_ERROR`, and
worker crashes still do not pass by themselves; they trigger the full Mathlib
fallback and remain failures if fallback fails.

P2C.6/P2C.7/P2C.8/P2C.9 stay scoped to import strategy support, measurement,
and offline decision support. They do not add proof generation, automatic new
definitions, or broad multi-round repair loops, and they do not weaken the
human-review trusted write boundary. P2C.10 closes out this phase with
production still defaulting to `mathlib`.

### Production Enablement After P2C.9

Enable any faster checker/import mode in production only after:

- parity tests pass
- VPS direct benchmark results show stable `PASS_WITH_SORRY`, low fallback
  frequency, and a significant direct-checker latency improvement on realistic
  candidates
- memory growth is bounded or workers recycle predictably
- timeout and crash handling are deterministic
- rollback has been tested
- public website mode still works without exposing product or provider keys

Even after enablement:

- `TIMEOUT`, `SYNTAX_ERROR`, and other Lean failures remain failed hard gates
- `PASS_WITH_SORRY` is still necessary but not sufficient
- semantic validation still runs
- human review remains the only trusted write boundary
- proof generation remains out of scope

## Open Design Questions

- Which local Lean interface can safely check snippets against a preloaded
  Mathlib environment on Lean 4.29.1?
- Can the worker create a fresh environment per candidate without re-importing
  Mathlib?
- What is the reliable cancellation primitive when a candidate hangs?
- What worker restart frequency bounds memory growth on the 2 vCPU / 4 GB VPS?
- Should production use a sidecar container from the first worker release, or
  start with an API-owned child process for simpler rollout?
- Should import minimization wait for P3A Mathlib grounding, or can a safe
  fallback-to-Mathlib experiment run earlier?
