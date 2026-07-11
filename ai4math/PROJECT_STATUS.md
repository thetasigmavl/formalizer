# Project Status

## Completed

- Phase 1: Lean checker adapter.
- Phase 2: LLM abstraction with mock provider.
- Phase 3: FastAPI `/formalize` endpoint with in-memory pipeline skeleton.
- Phase 3.5: OpenAI/OpenAI-compatible provider abstraction and error
  handling implemented through the `app/llm` provider interface.
- Phase 4: database persistence.
- Phase 5: semantic validation infrastructure with hard gates, hidden-assumption
  checks, round-trip backtranslation, critic validation, and normalized scoring.
- Phase 6: human review accept/reject API. Human accept is the only path that
  writes `accepted_formalizations`, the trusted layer.
- Phase 7: trusted-example retrieval MVP. The pipeline retrieves only from
  human accepted formalizations, stores `retrieved_candidates`, and passes
  compressed `trusted_db` context to the formalizer.
- Phase 8: optional Loogle external retrieval integration. External retrieval
  is disabled by default, runs after trusted DB retrieval when enabled,
  normalizes results into `retrieved_candidates`, persists raw payloads, and
  passes only compressed context to the formalizer. Timeout/error failures are
  recorded as retrieval warnings and do not stop the pipeline.
- Phase 9: benchmark runner MVP. Local JSONL datasets can be run through the
  formalization pipeline with mock LLM, fake Lean checker, in-memory
  persistence, and disabled external retrieval by default. Reports include
  reproducible runner config, aggregate metrics, and per-case results.
- P7A/P7B hard-theorem benchmark and semantic IR foundation is implemented as
  offline/test-facing infrastructure. Modified files:
  `app/validation/semantic_ir.py`,
  `benchmarks/datasets/hard_theorem_formalization.jsonl`,
  `benchmarks/runner.py`, `benchmarks/README.md`, `docs/semantic-ir.md`,
  `tests/test_semantic_ir.py`, `tests/test_benchmark_runner.py`, and
  `PROJECT_STATUS.md`. The new semantic IR schema captures theorem id/source
  text, canonical statement, domain tags, variables/objects, quantifier order,
  assumptions, conclusion kind/strength, theorem family, ambiguity notes,
  Mathlib hints, Lean shape hints, and validation expectations. Utilities
  load/validate hard-theorem JSONL rows, produce deterministic compact IR
  summaries, compare expected vs actual IR structurally, and emit diagnostics
  for missing domains, quantifiers, assumptions, positivity/finiteness/
  measurability assumptions, conclusion strengthening/weakening, ambiguity,
  and unknown domain tags. The hard benchmark has 26 cases across number
  theory, combinatorics, graph theory, real analysis, topology, probability
  and random walks, measure theory, linear algebra, abstract algebra, and
  order/lattice theory, including Polya recurrence metadata and three
  difficult random-walk/probability cases. `benchmarks.runner` now supports
  `--validate-ir-only`, which validates the JSONL/IR dataset without creating
  a pipeline or calling Lean, retrieval, Loogle, or providers. Tests run with
  `.venv/bin/python3`: `-m unittest tests.test_semantic_ir` passed 15 tests;
  `-m unittest tests.test_benchmark_runner` passed 36 tests;
  `-m unittest tests.test_benchmark_runner tests.test_semantic_validation
  tests.test_semantic_diagnostics` passed 86 tests; `-m unittest discover -s
  tests` passed 442 tests; `-m benchmarks.runner --dataset
  benchmarks/datasets/hard_theorem_formalization.jsonl --validate-ir-only
  --output /tmp/hard_theorem_ir_validation.json` produced `valid=true`,
  `total_rows=26`, `failure_count=0`, `warning_count=34`; `git diff --check`
  passed. The plain `python` executable is not installed in this environment,
  so the project virtualenv Python was used. No live provider call, live Lean
  run, frontend change, performance optimization, proof generation, commit, or
  push was performed. Safe to commit after review: yes.
- P7C semantic-IR-aware retrieval is implemented on top of the existing
  retrieval stack. New code in `app/retrieval/semantic_ir.py` builds bounded,
  deterministic semantic retrieval plans from Semantic IR domain tags,
  theorem families, variables/objects, quantifiers, assumptions, conclusions,
  ambiguity notes, Mathlib hints, namespace/import/API hints, and target Lean
  shape hints. `RetrievalService.retrieve_for_semantic_ir(...)` reuses the
  existing trusted DB retriever and optional external retriever, deduplicates
  by source/name/type/import, reranks with transparent semantic signals, and
  stores compact JSON metadata under `raw_result.semantic_retrieval`.
  `RetrievalService.retrieve(...)` remains backward-compatible. Pipeline
  integration is conservative: tasks only use semantic retrieval when
  normalized intent carries valid `semantic_ir`/`expected_ir` metadata; missing
  or invalid IR falls back to the old retrieval path with a warning. External
  retrieval remains disabled unless explicitly configured. Documentation was
  updated in `docs/semantic-ir.md` and `docs/retrieval.md`. Offline tests run
  with `.venv/bin/python3`: `-m unittest tests.test_semantic_ir_retrieval`
  passed 12 tests; `-m unittest tests.test_trusted_retrieval
  tests.test_loogle_client` passed 13 tests; `-m unittest
  tests.test_external_retrieval` passed 7 tests; `-m unittest
  tests.test_benchmark_runner tests.test_semantic_ir` passed 51 tests; the
  hard theorem `--validate-ir-only` runner wrote
  `/tmp/hard_theorem_ir_validation.json`. No live provider call, live Lean
  run, frontend work, performance optimization, proof generation, commit, or
  push was performed.
- P7D bounded repair-and-rerank is implemented after first-pass formalization,
  Lean checking, and semantic validation. New `app/core/repair.py` defines the
  typed repair policy, deterministic trigger decision, compact sanitized
  repair error report, reviewable-candidate helper, and final-attempt ranking.
  `FormalizationPipeline` now optionally runs one repair round by default with
  at most two repair candidates, using the existing `RepairRequest`,
  `LLMClient.repair(...)`, and repair prompt/schema. Repair triggers only for
  useful syntax/type/unknown identifier/import/instance synthesis/other
  non-timeout Lean failures or repairable validation issues in the configured
  score range. It does not trigger for already acceptable candidates, upstream
  provider/worker failures, severe ambiguity, Lean timeout, or extremely low
  semantic scores. Repair candidates are persisted, Lean-checked, semantically
  validated, and reranked against originals; `HIGH_CONFIDENCE` and
  `HUMAN_REVIEW` are the only reviewable terminal verdicts. Rejected tasks keep
  public `best_candidate` absent for API compatibility while diagnostic fields
  use the best attempt. Benchmark mock pipelines explicitly disable repair so
  semantic reliability calibration remains stable. Documentation was updated
  in `docs/pipeline.md`. No live provider call, live Lean run, frontend work,
  performance optimization, proof generation, commit, or push was performed.
- P7E semantic IR prompt/schema wiring is implemented. `NormalizerResponse`
  now accepts optional `semantic_ir` plus sanitized `semantic_ir_warnings`,
  validates valid IR through `app.validation.semantic_ir`, normalizes it to
  stable JSON, and remains compatible with older normalizer responses that omit
  the field. Malformed or semantically incomplete IR does not fail an otherwise
  valid normalizer response; it is ignored for IR-aware stages with a sanitized
  warning so retrieval falls back safely. The normalizer prompt was bumped to
  v4 and now asks for Semantic IR with objects/domains, quantifier order,
  assumptions, conclusion, ambiguity notes, Mathlib hints, theorem family, and
  Lean shape hints. The formalizer prompt was bumped to v7 and treats
  `normalized_intent.semantic_ir` as the primary statement contract while
  preserving old normalized-intent fallback behavior and existing theorem-only
  safety rules. The mock provider emits a small valid odd-sum Semantic IR by
  default. Persisted normalized intent exposes `semantic_ir` compactly while
  retaining raw normalized intent for compatibility; retrieval, formalization,
  and P7D repair all receive the same `normalized_intent.semantic_ir`. Tests
  cover old responses without Semantic IR, valid/invalid IR roundtrips,
  benchmark expected IR compatibility, prompt contract text, pipeline
  persistence, semantic retrieval dispatch, formalizer prompt input, and repair
  prompt input. No live provider call, live Lean run, frontend work,
  performance optimization, proof generation, commit, or push was performed.
- P7F hard-theorem offline audit and semantic drift regression gate is
  implemented. New `app/validation/hard_theorem_audit.py` audits the
  hard-theorem benchmark expected IR, P7C semantic retrieval plans,
  formalizer request payloads, and P7D repair request payloads without calling
  providers, Lean, Loogle, Mathlib search, network services, or the production
  pipeline. The audit emits JSON-serializable per-case results with case id,
  domain, difficulty, pass/fail status, issue/warning counts, diagnostics, and
  checked signals. It catches missing quantifiers or changed order, missing
  object domains/types, missing validation-required assumptions, missing
  measurability/probability-space/topology/graph/algebra/order/lattice
  signals, missing theorem family/ambiguity/Mathlib/Lean-shape hints,
  wrong or weakened/strengthened conclusion structure, unbounded or irrelevant
  semantic retrieval plans, dropped `normalized_intent.semantic_ir` in
  formalizer/repair payloads, oversized or unsanitized repair error reports,
  and Polya/random-walk dimension plus recurrence/transience drift. The
  benchmark runner now supports `--audit-semantic-ir`, returning nonzero when
  audit failures exist while keeping `--validate-ir-only` behavior unchanged.
  Documentation was updated in `docs/semantic-ir.md` and
  `benchmarks/README.md`. No live provider call, live Lean run, frontend work,
  performance optimization, proof generation, commit, or push was performed.
- P8A hard-domain Semantic IR normalization and fake predicate guard is
  implemented. `app/validation/semantic_ir.py` now normalizes natural domain
  phrases before validation, including `probability theory / random walks on
  lattices` -> `probability`, `random_walk`, and `lattice_theory`; it supports
  `/`, `,`, `;`, `and`, and `&` delimiters. Unknown residual domain tags are
  retained as sanitized warnings instead of nulling a structurally valid
  `semantic_ir`; genuinely malformed structure is still dropped with sanitized
  warnings. `app/retrieval/semantic_ir.py` adds stronger probability/random
  walk/lattice query signals such as simple symmetric random walk, recurrence,
  transience, integer lattice, `Z^d`, dimension, `ProbabilityTheory`,
  `MeasureTheory`, `Measure`, `Kernel`, `Markov`, `ENNReal`, `Fin`, `Int`, and
  `Pi`; `RetrievalResult` can now carry compact
  `metadata.semantic_retrieval_plan` so an empty trusted-candidate result still
  records non-empty planning metadata. The formalizer prompt was bumped to v8
  and explicitly forbids fresh `Is...`/`Has... : ... -> Prop` predicate
  parameters such as `IsSimpleSymmetricRandomWalk...` or `IsRecurrent` unless
  the original theorem is about abstract predicates. Deterministic diagnostics
  now reject hard-domain candidates that erase core content behind arbitrary
  predicate parameters, reporting `fake_uninterpreted_predicate`,
  `erased_core_mathematical_content`, and
  `schematic_hard_domain_formalization`. The P7F audit now checks richer
  Polya/random-walk retrieval signals. Documentation was updated in
  `docs/semantic-ir.md` and `docs/validation.md`. Offline verification with
  `.venv/bin/python3` passed: `-m unittest tests.test_semantic_ir`;
  `-m unittest tests.test_semantic_ir_retrieval`;
  `-m unittest tests.test_hard_theorem_audit`; `-m unittest
  tests.test_semantic_validation tests.test_semantic_diagnostics`;
  `-m unittest tests.test_llm_client`; `-m unittest tests.test_formalize_api
  tests.test_repair_rerank`; `-m benchmarks.runner --dataset
  benchmarks/datasets/hard_theorem_formalization.jsonl --validate-ir-only
  --output /tmp/hard_theorem_ir_validation.json`; `-m benchmarks.runner
  --dataset benchmarks/datasets/hard_theorem_formalization.jsonl
  --audit-semantic-ir --output /tmp/hard_theorem_audit.json`; and `-m
  unittest discover -s tests` passed 491 tests. The IR validation and audit
  reports both covered 26 rows with 0 failures and 34 ambiguity warnings.
  `git diff --check` passed. No live provider call, live Lean run, frontend
  work, performance optimization, proof generation, commit, or push was
  performed. Safe to commit after review: yes.
- Production server-side LLM provider configuration hardening: backend OpenAI
  provider config supports optional OpenAI-compatible `base_url`, organization,
  and project settings without requiring end-user keys.
- Live OpenAI-compatible provider smoke reached the backend successfully in a
  user-controlled run: the server-side key, compatible `base_url`, model,
  canonicalizer, normalizer, and formalizer all returned JSON. The remaining
  smoke blocker observed in that run was local Lean checker timeout on
  `import Mathlib`, not provider configuration.
- Lean checker timeout is configurable with `AI4MATH_LEAN_TIMEOUT_SECONDS`.
  The default remains 30 seconds; live Mathlib smoke checks should use 120 or
  180 seconds on slower WSL or cold-cache setups.
- Lean checker project location is configurable with
  `AI4MATH_LEAN_PROJECT_DIR`. The default remains the checked-in
  `app/lean/project`, but WSL live smoke should use a prepared Linux-filesystem
  project/cache such as `$HOME/ai4math-lean-project` rather than a `/mnt/d`
  Windows filesystem path. The checker validates that the configured path
  exists and looks like a Lake project before running `lake env lean`.
- Productization Phase A: API access control, rate limiting, and deployment
  safety. The backend can require product API keys through
  `X-AI4Math-API-Key`, protects formalization/candidate/review endpoints, keeps
  `/health` public, and includes optional single-process in-memory rate
  limiting. End users still do not provide OpenAI keys.
- Live formalizer parser-stability hardening: the formalizer prompt, mock
  baseline, tests, and examples now prefer `(Finset.range n).sum (fun k => ...)`
  with `Nat` for the odd-sum MVP target, and avoid `∑ k in Finset.range n, ...`
  as the primary generated form.
- Backend MVP live smoke has been manually validated end to end:
  `POST /formalize` with a server-side OpenAI-compatible provider
  (`provider=openai`, `model=gpt-5.5`, base URL configured) and product API key
  auth produced a Lean theorem candidate, the live Lean checker returned
  `PASS_WITH_SORRY`, semantic validation returned `HIGH_CONFIDENCE`, human
  accept wrote `accepted_formalizations`, and a later similar odd-sum request
  retrieved the accepted theorem through `retrieved_candidates` with source
  `trusted_db`.
- Frontend Phase 1: production-shaped local UI skeleton. A Vite + React +
  TypeScript workbench under `frontend/` can submit formalization requests,
  inspect canonical/intent/retrieval/candidate/Lean/validation outputs, fetch
  candidate details, and call human accept/reject review endpoints without
  exposing server-side OpenAI keys.
- Frontend Phase 1.5: local live UI smoke passed against the live-validated
  backend path. The workbench showed backend online status, `HUMAN_REVIEW`,
  `HIGH_CONFIDENCE`, Lean `PASS_WITH_SORRY`, parser-stable `.sum` + `Nat`
  Lean code, trusted DB retrieval evidence, candidate detail, validation
  summary, and human review controls.
- Frontend Phase 1.6: small UI polish completed for the local workbench. Domain
  selection layout is less cramped, normalized intent/formal choices are
  labeled as interpretation notes rather than checked Lean code, Lean snippets
  have copy controls, and human review request/result states are clearer.
- Deployment Prep Phase 1: single-machine production runbook and configuration
  template hardening. `docs/single-machine-deployment.md` documents the
  one-host MVP deployment shape for backend, frontend build, SQLite, Lean
  project/cache, secrets, product API key auth, health checks, smoke sequence,
  restarts, backups, and security checks without changing the core runtime
  architecture.
- Deployment Prep Phase 2: Docker Compose deployment skeleton and production
  environment template. The repo now includes backend and frontend Dockerfiles,
  `docker-compose.example.yml`, `.env.production.example`, Docker ignore rules,
  and runbook updates for single-machine container startup, mounted SQLite data,
  writable Lean project/cache, static frontend serving, logs, restarts, and
  backups. No real deployment, live provider call, live Loogle call, database
  migration, or proof generation is included.
- VPS Deployment Phase 1: server deployment preparation. The repo now includes
  a single-Ubuntu-VPS Docker Compose runbook plus safe helper script templates
  for placeholder env checks and localhost health/auth smoke checks. This
  prepares backend + frontend + SQLite MVP + mounted Lean project/cache
  deployment without connecting to a VPS, touching real keys, running live
  OpenAI/Loogle calls, or changing runtime trust boundaries.
- Public Website Mode Phase 1: frontend public mode and deployment guidance.
  `VITE_AI4MATH_PUBLIC_MODE=true` builds a public workbench where users submit
  only a math problem and no product API key is read, stored, or sent. Backend
  public mode uses `AI4MATH_REQUIRE_API_KEY=false` with rate limiting by client
  host/IP; controlled/internal mode with product API keys remains available.
- Public HTTPS VPS deployment live smoke passed at
  `https://leanformalizer.com`. DNS resolves `leanformalizer.com` to
  `209.97.170.158` and `www.leanformalizer.com` as a CNAME to
  `leanformalizer.com`; HTTPS is served through Nginx with Let's Encrypt /
  certbot, and `certbot renew --dry-run` succeeded. Public mode worked as
  intended: users enter only a math problem and do not enter product or
  provider keys. Non-live HTTPS checks passed for `/health`, frontend root,
  fake `/candidates/<id>` FastAPI JSON `404`, and public `/review/...` Nginx
  `404`. The full live path
  `public website -> OpenAI-compatible provider -> Lean -> validation`
  returned `HUMAN_REVIEW`, `HIGH_CONFIDENCE`, score about `0.992`, Lean
  `PASS_WITH_SORRY`, and no pipeline errors. The system still generates only
  theorem statements with `by sorry`, not proofs.
- P0 Backup & Log Safety Phase 1 is installed and verified on the public VPS
  for the MVP baseline. `sqlite3` is installed; manual backup through
  `deploy/backup_sqlite.example.sh` succeeded; a backup file was created under
  `/opt/ai4math/backups`; `PRAGMA integrity_check` returned `ok`; cron runs a
  daily SQLite backup at 03:17 with 14-day local retention and a non-mutating
  `/health` check every five minutes; Docker `json-file` log limits are set to
  `max-size=10m` and `max-file=5`; Docker was restarted and AI4Math containers
  were force-recreated; backend and frontend container log configs were
  verified; local/public `/health` checks and frontend HTML returned `200`;
  Nginx logrotate was checked with a dry-run/debug pass; no live `/formalize`
  smoke was run during ops installation. Backups are local to the VPS and can
  contain sensitive submitted problems, generated Lean, validation reports,
  review notes, and trusted formalizations.
- P1A Nginx abuse/cost guard is installed and verified on the public VPS for
  `https://leanformalizer.com`. The host Nginx ingress now rate-limits the
  expensive exact `POST /formalize` path at `3r/m` per remote address with
  `burst=2 nodelay`, caps per-IP concurrent connections at `10`, limits request
  bodies to `128k`, and returns `429` for Nginx limit responses. The exact
  `/formalize` route keeps long `900s` proxy/read/send timeouts so legitimate
  Lean-backed requests can finish, while `/formalize/` remains the task
  read/polling path and does not start new LLM or Lean work. Public `/review/`
  returns Nginx `404`, HTTP redirects to HTTPS, and public non-live checks
  passed for `/health`, frontend root, fake `/candidates/<id>` JSON `404`, and
  `/review/...` Nginx `404`. No live `/formalize` smoke was run during this
  install.
- P1B provider error classification and user-facing quota/error UX is
  implemented for mocked/offline coverage. OpenAI/OpenAI-compatible failures
  are classified into structured categories including
  `provider_quota_exceeded`, `provider_rate_limited`, `provider_auth_error`,
  `provider_timeout`, `provider_network_error`, `provider_bad_response`, and
  `provider_unknown_error`. A provider quota exhaustion such as
  `429 DAILY_LIMIT_EXCEEDED` / `USAGE_LIMIT_EXCEEDED` is now recorded and shown
  as an upstream provider budget/quota issue, not a DNS, HTTPS, Nginx, backend,
  Lean, or theorem validation failure. Failed provider calls still reject the
  task, produce no Lean candidate, and do not bypass Lean checking or human
  review trust boundaries.
- OpenAI-compatible provider transport compatibility fix is implemented for
  configured `AI4MATH_OPENAI_BASE_URL` endpoints. `OpenAIProvider` now uses a
  direct `httpx` `/chat/completions` request for that transport and accepts
  normal `application/json` chat completion bodies, providers that incorrectly
  label a plain JSON `chat.completion` response as `text/event-stream`, and
  simple SSE `data: {...}` / `data: [DONE]` chat completion responses. This is
  a provider transport compatibility fix only: it does not change semantic
  validation, Lean checking, pipeline stage order, proof-generation scope, or
  human-review trusted-write boundaries. No live provider test was run for this
  fix.
- P2A formalization timing trace is implemented for latency diagnosis. Each
  task response and persisted task record now includes numeric stage timings
  for canonicalization, normalization, retrieval, formalization, Lean check,
  validation, and final persistence. The frontend shows a compact Task Result
  diagnostics section with total latency and the slowest stage. This is
  observability only: it does not optimize, skip, or weaken LLM generation,
  Lean checking, semantic validation, or human-review trusted writes.
- P2B Lean runtime profiling is recorded. On the verified public VPS
  baseline, the machine is 2 vCPU / 4 GB RAM / 80 GB SSD, P2A timing
  diagnostics are deployed, and production SQLite has been patched with the
  `timings` column. The Lean/Mathlib cache is present:
  `/lean-project/.lake` is about 7.0G,
  `/lean-project/.lake/packages/mathlib/.lake/build` is about 6.1G, and the
  `.olean` count is about 8240. Direct Lean smoke checks, with no LLM and no
  `/formalize`, used `import Mathlib`, a simple theorem statement with
  `by sorry`, and `lake env lean /tmp/...`. Observed direct/warm Lean elapsed
  times were about 488 seconds for the first direct run, then about 448 and
  422 seconds on later warm runs. Docker stats during profiling showed memory
  around 1.5G-2.6G out of 3.824GiB and active CPU during Lean work. Conclusion:
  public Lean-backed `/formalize` requests can still take about 8-9 minutes
  end to end, dominated by Lean/Mathlib runtime cost, specifically
  per-request Lean process startup plus `import Mathlib` loading/checking. It
  is not primarily DNS, HTTPS, Nginx, frontend, LLM provider, product key, or
  missing Mathlib cache. Keep-warm or preheat alone is unlikely to reduce
  latency to seconds because repeated warm runs still took several minutes.
- P2C Lean checker runtime architecture is documented in
  `docs/lean-runtime-architecture.md`. The current checker path is traced from
  `CandidateResult.lean_code` through sanitizer, temporary candidate file,
  `lake env lean`, `LeanCheckResult`, semantic hard gates, and ranking. The
  staged plan remains: backend abstraction first, then an experimental worker
  protocol behind an environment flag, non-live parity and isolation tests,
  VPS direct checker smoke with rollback, and only then any production
  enablement of a proven warm runtime. No proof generation, Lean weakening, or
  trusted-review boundary change has been implemented.
- P2C.1 Lean checker backend abstraction is implemented as a
  behavior-preserving refactor. `LeanChecker` now delegates to a
  `LeanCheckerBackend`; `SubprocessLeanCheckerBackend` contains the existing
  sanitizer, temp-file, `lake env lean`, timeout, stdout/stderr capture, and
  result classification behavior. `AI4MATH_LEAN_CHECKER_BACKEND` defaults to
  `subprocess`, and unknown backend names fail closed. No long-lived worker,
  checker service, async queue, proof generation, Lean weakening, public API
  response change, or trusted-review boundary change is included.
- P2C.2 experimental JSON-lines Lean worker backend framework is implemented
  behind an explicit environment flag. `AI4MATH_LEAN_CHECKER_BACKEND=worker`
  is accepted only when `AI4MATH_LEAN_WORKER_COMMAND` is configured; missing
  command or unknown backend values fail closed. The worker backend supervises
  one long-lived subprocess, sends sanitized Lean code only, serializes checks
  with a single-flight lock, validates response status/passed/returncode
  strictly, maps invalid JSON/protocol violations/crashes to `OTHER_ERROR`,
  maps per-check timeout to `TIMEOUT`, kills/restarts on timeout or protocol
  failure, and supports max-check recycling. App shutdown closes any worker
  through the pipeline close hook. A reference
  `app.lean.workers.subprocess_json_worker` exists for protocol/parity
  experiments only; because it still delegates to `lake env lean` per request,
  it is not expected to reduce Mathlib latency. Subprocess remains the
  production default and rollback path. No real warm Lean worker, VPS smoke,
  proof generation, Lean weakening, or trusted-review boundary change is
  included.
- P2C.3 warm Lean worker feasibility is recorded without a latency claim. The
  P2C.2 JSON-lines backend framework remains available, but a real warm
  Lean/Mathlib worker was not implemented because this repo does not yet have
  a proven native Lean API, LSP/REPL adapter, or checker service that can reuse
  a loaded Mathlib environment while proving fresh per-candidate isolation,
  timeout cancellation, crash restart, diagnostic parity, and memory bounds.
  The reference subprocess JSON worker still delegates to `lake env lean` per
  request and therefore still pays startup/import cost. A report-only
  feasibility harness now lives in `app/lean/warm_worker_feasibility.py`, with
  mocked isolation/fail-closed tests that do not run real Lean/Mathlib. The
  production default remains `AI4MATH_LEAN_CHECKER_BACKEND=subprocess`.
- P2C.4 safe narrow-import Lean check fast path with full Mathlib fallback is
  implemented behind `AI4MATH_LEAN_IMPORT_STRATEGY`. The
  `generated_with_mathlib_fallback` strategy first inspects sanitized top-level
  generated import lines, allows only strict module names under `Mathlib`,
  `Std`, or `Init`, and skips the generated attempt if imports are missing or
  unsafe. If the candidate imports full `Mathlib`, the checker now first tries
  conservative narrow-import inference from surface syntax; an inferred attempt
  is accepted only if it independently returns `PASS_WITH_SORRY`. Otherwise the
  checker runs the full `import Mathlib` fallback and returns that authoritative
  result for every narrow non-pass classification, including instance, type,
  notation/syntax, and other errors. Sanitizer checks still run before any
  attempt and again inside the backend. A full-check `TIMEOUT`, nonzero exit, or
  worker crash remains the corresponding failure.
  `AI4MATH_LEAN_FULL_MATHLIB_FALLBACK_TIMEOUT_SECONDS=0` inherits the normal
  positive Lean backend timeout; it neither disables the authority check nor
  passes an immediate-zero timeout to the subprocess. Positive values remain
  independent fallback overrides. This is not a guaranteed
  latency fix until an
  operator-approved VPS/direct-check benchmark proves it for real candidates.
- P2C.5 operator-run direct checker benchmark is completed/verified with the
  first VPS result for the experimental generated-import strategy. The run was
  direct Lean checker only: no `/formalize`, LLM provider, Loogle, review
  endpoint, or trusted-data write path was called. Config:
  `case=init_true`, `repeats=1`, `timeout_seconds=900`, output
  `/data/p2c5-lean-import-strategy-20260607T052535Z.json`. Metrics:
  `total_runs=2`, `passed_runs=2`, `fallback_runs=0`. The
  `generated_with_mathlib_fallback` run returned `PASS_WITH_SORRY` in
  `9.966s` with `fallback=0`; the `mathlib` run returned `PASS_WITH_SORRY` in
  `440.143s` with `fallback=0`. Conclusion: for an `Init`-level theorem that
  does not need Mathlib, the narrow generated-import fast path can reduce
  direct Lean check latency from about 440s to about 10s. This proves narrow
  imports are a promising Lean latency optimization direction, but it does not
  prove public `/formalize` is faster because real LLM candidates may still
  contain `import Mathlib`, which requires safe minimization or fallback.
- P2C.6 safe narrow-import support is connected to the real candidate
  generation path. The formalizer prompt
  now asks for top-level imports plus an `imports` list, preferring safe
  narrower imports only when known and otherwise using `Mathlib`. The
  formalizer schema keeps `imports` backward-compatible as optional. The
  pipeline preserves candidate imports and applies only safe suggested modules
  under `Mathlib`, `Std`, or `Init` to the Lean code sent to the checker;
  unsafe or missing suggestions remain untrusted and are ignored by that
  overlay. The checker still sanitizes every candidate and
  `AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback` is the
  current recommendation, with `AI4MATH_LEAN_IMPORT_STRATEGY=mathlib` as the
  rollback value. The generated fallback strategy still
  accepts only generated-import `PASS_WITH_SORRY`; generated-import
  `TIMEOUT`, `SYNTAX_ERROR`, import/type errors, nonzero exits, `OTHER_ERROR`,
  and worker crashes fall back to full Mathlib and remain failures if fallback
  fails. No proof generation, automatic new definitions, multi-round repair
  loop, public `/formalize` latency claim, or trusted-review boundary change is
  included.
- P2C.7 realistic direct checker import-strategy benchmark corpus and decision
  summary are implemented without changing production defaults. The operator
  benchmark now includes theorem-statement cases for `Init`, Nat arithmetic,
  finite sums over `Finset.range`, Int arithmetic, List statements, function
  statements, a safe but intentionally too-narrow generated import probe, and a
  safe-looking invalid Mathlib module probe. The JSON report keeps the previous
  run metrics and adds `summary.per_case_strategy` plus
  `summary.case_decisions`, classifying each case as
  `candidate_for_opt_in`, `fallback_required`, or `not_ready`. This is direct
  Lean checker only: it does not call live `/formalize`, LLM providers, Loogle,
  review endpoints, or trusted write paths, and it does not prove public
  `/formalize` latency. At the time of this phase,
  `AI4MATH_LEAN_IMPORT_STRATEGY=mathlib` was still the production default and
  rollback value, and `generated_with_mathlib_fallback` remained opt-in. The
  current recommendation is in the Current section. `TIMEOUT`, `SYNTAX_ERROR`,
  nonzero Lean exits, import/type errors, `OTHER_ERROR`, and worker crashes
  remain failed hard gates.
- P2C.7 representative VPS direct checker benchmark has a partial operator-run
  result recorded. Report:
  `/data/p2c7-lean-import-strategy-20260607T113105Z.json`. Scope: direct Lean
  checker only, not live `/formalize`, not live LLM/provider/Loogle, and not a
  trusted-data write path. Metrics: `total_runs=4`, `passed_runs=4`,
  `fallback_runs=0`. For `case=init_true`,
  `generated_with_mathlib_fallback` returned `PASS_WITH_SORRY` with
  `avg_seconds=10.449` and `fallback=0`; `mathlib` returned
  `PASS_WITH_SORRY` with `avg_seconds=436.374` and `fallback=0`; decision
  `candidate_for_opt_in`. For `case=nat_arithmetic`,
  `generated_with_mathlib_fallback` returned `PASS_WITH_SORRY` with
  `avg_seconds=4.284` and `fallback=0`; `mathlib` returned
  `PASS_WITH_SORRY` with `avg_seconds=403.974` and `fallback=0`; decision
  `candidate_for_opt_in`. Conclusion: simple Nat/Init theorem statements can
  drop from roughly 400-436 seconds to roughly 4-10 seconds in the direct
  checker benchmark under safe generated imports, but this is not a public
  `/formalize` end-to-end latency proof. `finset_odd_sum`,
  `generated_import_fallback_probe`, and other heavier or closer-to-real cases
  did not complete in this result, so do not claim all common formalize
  requests speed up. At the time of this benchmark, production remained on
  `AI4MATH_LEAN_IMPORT_STRATEGY=mathlib` and
  `generated_with_mathlib_fallback` remained opt-in/experimental. Later
  evidence changed the recommendation; see the Current section for the active
  default and rollback value.
- P2C.8 direct Lean import benchmark UX and safety hardening is implemented
  without changing production defaults. The direct checker benchmark now
  supports `--case-group light|representative|heavy|all`, defaults to
  `light`, and keeps explicit `--case`/`--cases` selection with comma-separated
  or whitespace-separated ids. `light` includes quick smoke cases
  `init_true`, `nat_identity`, and `nat_arithmetic`; `representative` includes
  `light` plus moderate Int/List/function cases; `heavy` contains
  `finset_odd_sum`, `generated_import_fallback_probe`, and
  `invalid_import_module_fallback`; `all` runs every case. `--list-cases`
  prints each case id, group, expectation, operator notes, and description.
  Runtime progress now prints planned run count, current case, group, strategy,
  repeat index, start timestamp, finish status, elapsed seconds, and fallback
  use, with explicit heavy-case warnings. Reports include `completed`,
  `aborted`, `error_count`, `started_at`, `finished_at`, `planned_runs`, and
  `completed_runs`; checker exceptions and `KeyboardInterrupt` produce partial
  reports with completed runs plus a failed/aborted current run when possible.
  This remains direct checker only: no live provider, Loogle, public
  `/formalize`, review endpoint, or trusted write path is called. At that
  time the production default remained `AI4MATH_LEAN_IMPORT_STRATEGY=mathlib`;
  the current default recommendation is documented in the Current section.
  `TIMEOUT`, `SYNTAX_ERROR`, nonzero exits, `OTHER_ERROR`, and worker crashes
  remain failures.
- P2C.9 offline narrow-import decision gate is implemented without changing
  production defaults. `app.lean.import_strategy_decision` reads one or more
  P2C direct-checker benchmark JSON reports and emits a conservative
  operator-facing decision report. It does not run Lean, call live
  `/formalize`, call OpenAI/Loogle/provider paths, write trusted data, or
  judge semantic equivalence. It requires completed reports, both `mathlib`
  and `generated_with_mathlib_fallback` results for a case, stable
  `PASS_WITH_SORRY`, no generated-strategy fallback, no Lean failures, a
  significant direct-checker speedup, and an eligible case group before it can
  mark a case as a limited opt-in candidate. Incomplete/partial/aborted
  reports, missing strategy pairs, generated fallback, `TIMEOUT`,
  `SYNTAX_ERROR`, nonzero exits, `OTHER_ERROR`, worker crashes, baseline
  failures, insufficient speedup, and heavy/fallback/not-ready cases remain
  not eligible. The decision report is evidence for a human/operator decision,
  not by itself a production default switch. The active default and rollback
  value are documented in the Current section.
- P2C.10 Lean runtime/import-strategy phase closeout is documented. Final P2C
  status: backend abstraction, experimental worker supervisor framework, warm
  worker feasibility audit, safe generated-import strategy with full Mathlib
  fallback, direct benchmark helper, benchmark UX hardening, and offline
  decision gate are complete. P2C did not implement proof generation, did not
  weaken Lean checking, did not make public `/formalize` latency a solved
  problem, and did not change the human-review trusted write boundary.
- Lean checker latency fast path is implemented for conservative Init-safe
  theorem statements. The subprocess checker now can route surface-checked
  `Nat`/`Int`/`Bool`/`Prop` equality and basic-logic statements through direct
  `lean` with checked `import Init` instead of `lake env lean`, including a
  conservative minimization of explicit `import Std` only when the theorem
  surface is Init-safe. Explicit `Mathlib` imports, `Finset`, `Fintype`, `Set`,
  `Real`, `Rat`, algebraic structures such as `Group`/`CommGroup`/`Monoid`,
  `BigOperators`, sums/ranges, tactics such as `ring`/`linarith`/`simp?`, and
  unknown identifiers stay on the normal Lake/Mathlib checker path. The
  default flags are
  `AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED=true` and
  `AI4MATH_LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED=true`; invalid boolean
  values fail closed. Direct fast-path results still come from real Lean and
  only `PASS_WITH_SORRY` passes. `TIMEOUT`, `SYNTAX_ERROR`, nonzero exits,
  crashes, unknown identifiers, import errors, and sanitizer rejections remain
  failed hard gates. `LeanCheckResult` now records `checker_backend`,
  `checker_command_kind`, `fast_path_attempted`, `fast_path_used`,
  `fast_path_fallback_reason`, `checked_imports`, `original_imports`, and
  `import_minimized`. This did not change production verdict thresholds,
  semantic validation scoring, proof-generation scope, human review, or
  trusted writes.
- A new checker-path benchmark helper is available as
  `python -m app.lean.checker_path_benchmark`. It defaults to dry-run and does
  not execute Lean/Lake unless `--run-real` is passed. The default small cases
  cover direct `lean` + `import Init` + Nat equality, `lake env lean` +
  `import Init` + Nat equality, and `lake env lean` + `import Std` + Nat
  equality. The heavy `import Mathlib` benchmark is excluded unless
  `--include-mathlib-heavy` is explicitly passed. Reports include command
  kind, imports, duration, exit status, stdout/stderr previews, and
  timeout/syntax/nonzero/skip classifications.
- P2D.1 async formalize queue MVP was implemented and is now superseded by
  P4B. It changed public `POST /formalize` to return a persisted in-progress
  task quickly while background work runs the existing pipeline and
  `GET /formalize/{task_id}` remains the polling/result endpoint. P4B keeps
  that API behavior but replaces the process-local queue source of truth with
  the database.
- P2D.2 frontend async polling reliability is implemented. The workbench now
  keeps polling `GET /formalize/{task_id}` while a task is `PENDING`,
  `RUNNING`, or in an active pipeline stage, updates the displayed task when a
  terminal `HUMAN_REVIEW`, `HUMAN_ACCEPTED`, or `REJECTED` payload arrives, and
  stops polling only after terminal status. Transient polling failures show a
  lightweight manual-refresh notice without erasing the current task result or
  permanently stopping recovery. Manual refresh still forces a fresh task GET.
  Lean failures such as `TIMEOUT` and `SYNTAX_ERROR` remain visible failures;
  no backend API contract, Lean checker semantics, proof generation, provider
  behavior, or human-review trusted write boundary changed.
- P2D.1/P2D.2 public VPS live verification passed at
  `https://leanformalizer.com`. The P2D.1 async formalize queue MVP is
  deployed, and the P2D.2 frontend polling fix is deployed and verified by
  browser live smoke. After a public `/formalize` submission, the frontend
  first showed an in-progress task and kept polling the same task until it
  automatically updated to `status=HUMAN_REVIEW`,
  `validation=HIGH_CONFIDENCE`, `score=0.992`,
  `lean=PASS_WITH_SORRY`, and `errors=No pipeline errors`. Timing diagnostics
  were `total ~= 521.8s`, `canonicalize ~= 5.45s`, `normalize ~= 7.48s`,
  `retrieval ~= 6ms`, `formalize ~= 7.29s`, `lean_check ~= 490.2s`,
  `validation ~= 11.2s`, and `persistence ~= 0ms`. This confirms the async
  queue and polling solved the long-request UX and 504 risk, but did not solve
  Lean latency. The remaining bottleneck is still per-request Lean/Mathlib
  runtime, specifically the Lean check stage at about 490 seconds.
- P4A PostgreSQL/Alembic migration foundation is complete. The repository now
  includes Alembic configuration at `alembic.ini` with script location
  `app/db/migrations/alembic`, an initial `0001_initial_schema` migration for
  the current SQLAlchemy persistence schema, and Python dependencies for
  Alembic plus the PostgreSQL sync driver `psycopg[binary]`. The migration
  creates the seven core tables, key foreign keys/indexes, JSON report/import
  columns, `formalization_tasks.timings`, and the unique trusted
  `accepted_formalizations.candidate_id` path while keeping UUIDs as
  `String(36)`. `init_db(engine)` now auto-creates schema only for SQLite
  local/dev files and keeps the existing SQLite compatibility migration;
  PostgreSQL-like databases must be prepared with Alembic instead of runtime
  `create_all()`. P4A did not update the VPS, did not run live `/formalize`,
  did not call live providers, did not call Loogle, did not run real
  Lean/Lake/Mathlib, did not switch production to PostgreSQL, did not add
  Redis or distributed workers, did not implement proof generation, and did
  not implement an automatic repair loop.
- P4B durable DB-backed formalize queue/lifecycle v0 is complete. Alembic
  revision `0002_formalize_queue_jobs` creates `formalize_queue_jobs` with
  one idempotent job per task, states `QUEUED`, `RUNNING`, `SUCCEEDED`, and
  `FAILED`, attempt count, worker lock id, lease expiry, structured
  `last_error`, and lifecycle timestamps. `POST /formalize` still creates a
  `PENDING` task and returns the same task-shaped payload, but queue capacity
  now counts persisted open jobs. Workers claim DB jobs transactionally,
  recover leftover `QUEUED` work on startup, reclaim only lease-expired
  `RUNNING` jobs, complete successful jobs as `SUCCEEDED`, and mark worker
  exceptions as task `REJECTED` plus queue `FAILED`. Shutdown leaves in-flight
  jobs non-terminal so lease expiry can recover them. SQLite compatibility is
  covered by tests; PostgreSQL remains Alembic-ready but was not connected in
  this phase. Redis-backed formalize queues, Celery/RQ-style distributed
  workers, and robust multi-machine queue coordination are still not
  implemented.
- P4C Redis-backed distributed request rate limiting v0 is complete. The
  default `AI4MATH_RATE_LIMIT_BACKEND=memory` behavior remains compatible with
  the existing single-process limiter. `AI4MATH_RATE_LIMIT_BACKEND=redis`
  requires `AI4MATH_REDIS_URL` and uses an atomic Redis Lua token bucket keyed
  by `AI4MATH_RATE_LIMIT_KEY_PREFIX` plus a digest of the existing limiter
  identity. Auth failures return `401` before token consumption; over-limit
  requests return `429` with `Retry-After`; Redis backend failures fail closed
  with `503` and do not call the downstream handler. Raw product keys, raw
  client hosts, and request bodies are not stored in Redis. `/health` remains
  outside the limiter. Tests use a fake Redis client; no real Redis service,
  live `/formalize`, live provider, Loogle, Lean/Lake/Mathlib, commit, or push
  was used. Redis-backed formalize queues, Celery/RQ-style distributed
  workers, robust multi-machine worker coordination, and VPS Redis deployment
  remain future work.
- P4D structured logging / observability v0 is complete. The backend now has
  JSON-line structured logs through the standard `ai4math` Python logger,
  configurable `AI4MATH_LOG_LEVEL`, `AI4MATH_STRUCTURED_LOGS`, and
  `AI4MATH_LOG_INCLUDE_INPUT_PREVIEW`, request correlation through
  `X-Request-ID`, and redacted request, enqueue, durable queue, rate-limit,
  and pipeline lifecycle events. Redaction covers provider keys, product API
  keys, authorization headers, cookies, Redis URL passwords, and obvious
  token/key/password/secret fields; full user problems, canonical English,
  prompts, provider responses, and Lean code are not logged by default. P4D
  did not add public admin/debug endpoints, alerts, offsite backups, metrics
  dashboards, tracing backends, PostgreSQL/Redis production migration, Redis
  formalize queues, distributed workers, proof generation, or any change to
  Lean hard gates, verdict thresholds, score validation, or trusted-write
  semantics.
- P4E deployment-readiness preflight and operational closeout is complete in
  the repository. `deploy/p4_preflight.example.sh` wraps
  `deploy/p4_preflight.py` to run offline checks for Python availability,
  FastAPI/config/DB session/Alembic/queue/rate-limit/observability imports,
  memory rate-limit wiring, structured-log redaction, and a temporary SQLite
  Alembic `upgrade head` plus current/head smoke. Tests cover empty explicit
  env operation, temporary SQLite Alembic smoke, secret/redaction output, and
  refusal to read production/local env file arguments. P4E did not update the
  VPS, did not read `.env.local`, did not read/create `.env.production`, did
  not print real secret values, did not call live providers, did not call
  Loogle, did not call live `/formalize`, did not run Lean/Lake/Mathlib, did
  not change API response shapes, queue lifecycle, rate-limit defaults,
  logging defaults, Lean gates, validation thresholds, or trusted-write
  boundaries, and did not commit or push.
- P4F formalize queue heartbeat and stale-recovery hardening is complete in
  the repository. The DB-backed queue now has
  `AI4MATH_FORMALIZE_QUEUE_LEASE_HEARTBEAT_SECONDS`, defaulting to the smaller
  of 60 seconds and one third of the configured lease, and the FastAPI app
  factory passes that setting into `FormalizeQueueConfig`. Running workers
  refresh leases on a heartbeat cadence, while refresh, complete, and fail are
  owner-guarded in both the in-memory and SQLAlchemy repositories so stale
  workers cannot finish or fail jobs they no longer own. An internal helper
  `app.core.formalize_queue_admin` provides queue summary and stale recovery;
  recovery is dry-run by default and only requeues expired `RUNNING` jobs when
  `--apply` is passed. Tests cover heartbeat refresh, owner mismatch,
  stale summary, dry-run, apply, and invalid heartbeat configuration. P4F did
  not add public API endpoints, did not read `.env.local`, did not read or
  create `.env.production`, did not call live providers, Loogle, live
  `/formalize`, Lean, Lake, or Mathlib, did not change API response shapes,
  Lean gates, production verdict thresholds, or trusted-write boundaries, did
  not implement Redis formalize queues, Celery/RQ, proof generation, or repair
  loops, and did not commit or push.
- P4G operator diagnostics and restore-readiness closeout is complete in the
  repository. `app.core.operator_diagnostics` provides an operator-only local
  JSON diagnostics helper and `deploy/operator_diagnostics.example.sh` wraps
  it without sourcing `.env.local` or reading/creating `.env.production`.
  Diagnostics report only safe summaries: database kind, queue/rate-limit
  settings, DB connectivity/schema smoke, Alembic heads/current, queue summary
  including stale count, observability settings, and redaction sanity. Stale
  queue jobs are warnings by default and become nonzero only with
  `--fail-on-stale`. Optional SQLite restore-readiness verification accepts
  only an explicit backup path, copies it to a temporary directory, runs
  SQLite integrity and schema/Alembic checks there, and never overwrites the
  current DB. P4G does not add a public admin/debug/metrics endpoint, does not
  duplicate backup cron, does not call live providers, Loogle, live
  `/formalize`, Lean, Lake, or Mathlib, does not change `/health`, API
  response shapes, Lean gates, verdict thresholds, or trusted-write
  boundaries, and does not implement Redis formalize queues, Celery/RQ, proof
  generation, or repair loops.
- P5A frontend experience is complete in the repository. The public/workbench
  UI now includes a compact Unicode/text mathematical symbol palette for the
  problem textarea and browser-local recent task history under
  `ai4math.task_history`, storing only task id, problem preview, status,
  Lean status, validation verdict/score, and timestamps. Public mode still
  hides API base URL, product API key, language, domain, and human review
  accept/reject controls, while sending `language_hint: null`,
  `domain_hint: null`, and `max_candidates: 1`. P5A did not implement result
  explanation, examples/sample-problem shortcuts, accounts, cloud history,
  billing/quota dashboards, proof generation, or any backend validation,
  Lean checker, pipeline, LLM, or provider logic changes.

## Current

- Use the mock LLM provider by default for Phase 9 benchmark tests.
- AI4Math is a theorem-statement formalization system, not a proof generator.
  It generates Lean theorem statements with `by sorry`, then requires Lean
  checking, semantic validation, and human review before trust.
- Current core path: live-validated for
  `formalize -> LLM generation -> Lean check -> semantic validation -> human
  review -> trusted retrieval`.
- Live provider/key setup is not the current blocker. Lean setup remains an
  independent local requirement: use a prepared Linux-filesystem Lake project
  and a timeout sized for the deployment machine. On the verified 2 vCPU /
  4 GB VPS, direct `import Mathlib` smoke runs took about 488, 448, and
  422 seconds, so `AI4MATH_LEAN_TIMEOUT_SECONDS=600` is the current VPS
  baseline.
- Lean hard gates remain strict. Only `PASS_WITH_SORRY` passes; `TIMEOUT`,
  `SYNTAX_ERROR`, and other Lean failures still reject the candidate.
- Simple Init/Nat-level statements can now use the direct `lean` checker path
  when `AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED=true`. This is a command-path
  optimization only: Lean is still run, sanitizer gates still apply, and
  semantic validation plus human review remain unchanged. Use
  `python -m app.lean.checker_path_benchmark --run-real` for the small
  direct-vs-Lake benchmark; add `--include-mathlib-heavy` only for an
  operator-approved heavy Mathlib timing run.
- Lean checker backend selection is currently conservative:
  `AI4MATH_LEAN_CHECKER_BACKEND=subprocess` is the default and production
  rollback value. `worker` is experimental and opt-in through
  `AI4MATH_LEAN_WORKER_COMMAND`; it is a supervisor/protocol framework, not a
  proven warm Mathlib latency fix. P2C.3 did not implement a real warm worker
  and makes no Lean latency improvement claim.
- Lean import strategy selection now recommends
  `AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback` by default,
  with `AI4MATH_LEAN_IMPORT_STRATEGY=mathlib` as the rollback value. The
  generated strategy still runs real Lean, accepts only `PASS_WITH_SORRY`, and
  first tries safe narrow-import inference when a production-shaped candidate
  still imports full `Mathlib`; it falls back to full Mathlib on any
  generated-import failure. Operator
  benchmark evidence includes a complex `Finset` generated-import example
  around 25s versus about 526s with full `Mathlib`; this is still direct
  checker evidence, not a claim that every live `/formalize` request is fast.
- Live `/formalize` normalize is now deterministic by default. After
  canonicalization, `app.core.deterministic_normalizer` creates conservative
  normalized intent plus compact Semantic IR without synchronously calling the
  base LLM normalizer, so normalize no longer waits for provider timeout on
  the blocking request path.
- `app.core.normalization_policy` still records whether probability,
  stochastic-process, random-walk, Polya, Markov, recurrence, transience, or
  almost-sure enrichment would be useful. The `normalizer_probability` prompt
  remains available for explicit/offline workflows, but live default
  processing skips synchronous enrichment until a bounded non-blocking worker
  exists.
- Normalize timing records `normalization_mode=deterministic`,
  `llm_used=false`, `provider_call_skipped=true`, policy decision, and
  enrichment skip status. Default live `llm_calls` do not contain
  `prompt_name=normalizer`. Deterministic normalized intent forces
  conservative validation: clean candidates can reach human review, but not
  `HIGH_CONFIDENCE` or trusted write without human accept.
- Formalize requests now use a compact global prompt plus bounded
  task-specific `formalization_context`; broad domain manuals are not injected
  into every request. The live formalizer keeps strict JSON parsing and schema
  validation but does not force provider-side `json_object` response format,
  reducing provider-side stalls on Lean code embedded in JSON strings.
  `app.core.formalizer_diagnostics` provides a local developer JSONL
  diagnostics entry that records sanitized provider/model/base-url setup,
  prompt version/hash, input/rendered/context sizes, response-format mode,
  retry counts, elapsed time, and provider error type/code without printing
  prompts, original problems, headers, API keys, or provider secrets.
- Public async queue defaults now use
  `AI4MATH_FORMALIZE_MAX_CONCURRENT=2` and
  `AI4MATH_FORMALIZE_QUEUE_MAX_SIZE=2`. Queue worker heartbeat, complete, and
  fail paths remain owner-guarded so a stale worker cannot mark a reclaimed job
  terminal.
- LLM bad/malformed response handling now retries once by default through
  `AI4MATH_LLM_BAD_RESPONSE_RETRIES=1`, records retry count/reason/timing
  metadata, and still rejects persistent `provider_bad_response` failures
  clearly. Network/quota/auth failures are not retried indefinitely.
- API `/formalize` execution is now async by default through the P4B
  DB-backed queue. Direct `FormalizationPipeline.run(...)` remains
  synchronous for internal callers and tests that use the pipeline directly.
- Frontend task result polling is expected to use `GET /formalize/{task_id}`
  until `HUMAN_REVIEW`, `HUMAN_ACCEPTED`, or `REJECTED`, then show the final
  status, errors, timings, Lean result, and validation report without showing
  the task as still polling.
- Current local/single-host database target: SQLite via `AI4MATH_DATABASE_URL`, defaulting to
  `sqlite:///./ai4math.db`. SQLite local/dev files still use `init_db()` for
  `create_all()` plus compatibility migrations.
- PostgreSQL migration foundation is available through Alembic. Future
  PostgreSQL deployments must run `.venv/bin/alembic -c alembic.ini upgrade
  head` against an explicit `AI4MATH_DATABASE_URL` before starting traffic;
  application startup must not silently `create_all()` PostgreSQL schemas.
- P4E preflight is available for offline repository checks before a future VPS
  update: `bash deploy/p4_preflight.example.sh`. It is not a production
  startup dependency and does not mean the VPS has already been updated.
- Unit tests use fake external retrieval clients only and do not access the
  real Loogle service.
- Benchmark smoke datasets are checked in under `benchmarks/datasets/`.
  Generated benchmark reports belong under `benchmarks/reports/` and are
  ignored by git.
- Offline mock demo instructions live in `docs/offline-demo-runbook.md`.
- Server-side OpenAI key setup is documented in
  `docs/server-side-openai-key.md`; `.env.local.example` is a non-secret
  template only.
- Lean checker setup, import strategy, WSL/Linux filesystem guidance, and
  direct checker smoke details are documented in
  `docs/lean-runtime-architecture.md` and `docs/vps-deployment.md`. This is
  separate from provider/key setup; `TIMEOUT` remains a failed Lean hard gate.
- Product deployment safety is documented in
  `docs/product-deployment-safety.md`. Deployment-managed secret provisioning
  and production hardening remain deferred. P4D adds structured logs and
  request ids in application code; production log aggregation, alerts,
  metrics dashboards, and tracing backends remain future operations work.
- Frontend local development uses the backend API directly at
  `http://127.0.0.1:8000` by default. Public mode hides product API key input;
  controlled/internal mode uses user-entered AI4Math product keys, never
  server-side OpenAI keys.
- Frontend live local smoke for Phase 1/1.5 has passed, and the public HTTPS
  VPS frontend at `https://leanformalizer.com` has passed full live smoke in
  public mode. Phase 1.6 is limited to UI polish and status documentation; no
  proof generation, provider change, Lean checker change, or schema change is
  included.
- The backend exposes minimal local-dev CORS only for localhost/127.0.0.1 Vite
  origins; production origin policy remains future deployment work.
- Local single-host deployment preparation remains documented for operators
  who need the non-VPS/manual runbook.
- VPS public HTTPS website deployment has been live-smoked at
  `https://leanformalizer.com`. Docker Compose must use both
  `AI4MATH_ENV_FILE=.env.production` and
  `docker compose --env-file .env.production -f docker-compose.example.yml ...`
  so service env injection and Compose variable substitution both use the
  production env file. Real secret env files remain uncommitted.
- Public website deployment should keep `OPENAI_API_KEY` only in the
  server-side environment, build the frontend with
  `VITE_AI4MATH_PUBLIC_MODE=true`, set `AI4MATH_REQUIRE_API_KEY=false`, and
  keep `AI4MATH_RATE_LIMIT_ENABLED=true`. Controlled/internal deployments can
  still set `AI4MATH_REQUIRE_API_KEY=true` and provide `AI4MATH_API_KEYS`.
- Current VPS exposure should keep backend `8000` and frontend `8080`
  localhost-only, with public traffic going through the host Nginx reverse
  proxy on ports `80` and `443`. Public mode should not expose `/review/`
  unless a future protected admin/operator entry point is added.
- Operational note: an earlier HTTPS live attempt reached the deployment but
  failed with provider quota errors such as `429 DAILY_LIMIT_EXCEEDED` /
  `USAGE_LIMIT_EXCEEDED`. That is an operational provider-budget failure, not
  a DNS, HTTPS, Nginx, backend, or Lean deployment failure.
- Current P0 ops helper templates live under `deploy/`:
  `backup_sqlite.example.sh` for SQLite backups and
  `healthcheck.example.sh` for non-mutating health monitoring. P4E adds
  `p4_preflight.example.sh` for offline repository checks before a future VPS
  update. The live VPS has the local backup, health-monitor, Docker
  log-limit, and Nginx logrotate check baseline installed. Routine health
  checks should use `/health` only and must not run live `/formalize`.
- Current public ingress posture includes the P1A Nginx abuse/cost guard for
  `/formalize`. It protects the provider/Lean-costly start-work endpoint from
  burst abuse. P2D.1 makes exact `POST /formalize` a fast enqueue route while
  keeping rate limiting and queue capacity guards; `GET /formalize/{task_id}`
  remains the read/polling route.
- Current latency conclusion: public Lean-backed requests can take about 8-9
  minutes end to end on the verified small VPS because Lean/Mathlib runtime
  dominates. Current acceptable behavior is that the public site works
  but Mathlib-backed request latency can still be several minutes. The new
  direct `lean` Init-safe fast path is intended to remove the Lake/Mathlib
  cost for trivial core statements such as Nat equality; it does not claim
  speedups for `Finset`, group theory, real analysis, or other Mathlib-heavy
  statements. P2D async queue and frontend polling do not make Lean faster;
  they are verified API/UX availability fixes so long formalization work does
  not block public health and polling routes. P2C.5 verified that narrow
  imports can make a trivial direct checker case much faster, but it was not a
  production `/formalize` latency fix by itself. P2C.6 connected safe import
  suggestions to the candidate path. P2C.7 has a partial VPS direct checker
  result showing large speedups for `init_true` and `nat_arithmetic`, but
  heavier `Finset`/fallback probe cases did not complete in that result.
  P2C.8/P2C.9 remain the historical import-strategy benchmark and decision
  gate, while `app.lean.checker_path_benchmark` measures the new
  direct-lean-vs-Lake command path. Native warm Lean worker/service work
  remains a later option for Mathlib-heavy latency.
- P3A semantic reliability offline toolchain is complete. It includes the
  normalized issue taxonomy, offline semantic audit harness, deterministic
  `aria_scorer_v0` diagnostics, benchmark semantic labels, curated number
  theory/group theory audit fixtures, offline Mathlib context fixture
  metadata, context-aware diagnostics, and an offline CLI/runbook for JSON and
  Markdown audit reports. This remains metadata/report tooling only: it does
  not change production verdict thresholds, Lean hard gates, human-review
  trusted writes, proof generation scope, or Lean runtime latency.
- P3B concept/dependency diagnostics offline stage is complete. Validation
  reports now include `concept_diagnostics`, built from a fixture concept
  graph, normalized intent extraction, Lean/mathlib-context concept extraction,
  and dependency/model mismatch diagnostics for number-theory and
  group-theory cases. Audit Markdown and the offline CLI can opt in to compact
  concept summaries with `--include-concept-summary`. P3B remains
  metadata/report-only: it does not change production verdict thresholds, Lean
  hard gates, issue-taxonomy priority, human-review trusted writes, proof
  generation scope, automatic repair, real Mathlib graph retrieval, or Lean
  runtime latency.
- P3C semantic reliability benchmark/regression gate is complete. The
  benchmark runner now derives benchmark-only `actual_semantic_label` values
  from existing validation artifacts, reports semantic label match/false
  accept/false reject/unknown counts plus expected/actual label counts and a
  confusion matrix, and supports an explicit offline
  `--fail-on-semantic-regression` gate. The calibrated
  `benchmarks/datasets/semantic_reliability_smoke.jsonl` dataset covers
  correct, wrong-domain, wrong-conclusion, stronger-statement,
  missing-assumption, off-by-one, ambiguous-original, hard-gate-failure, and
  group/monoid wrong-object-model cases. This did not update the VPS, did not
  run live `/formalize`, did not call live providers or Loogle, did not run
  real Lean/Lake/Mathlib, did not change production verdict thresholds,
  `score_validation`, Lean hard gates, human-review trusted writes, concept
  diagnostics defaults, proof generation scope, or repair-loop behavior.
- P3D/P3E/P3F/P3G semantic reliability follow-up is complete as an offline
  statement-validation hardening pass. The repo now includes
  `benchmarks/datasets/semantic_reliability_extended.jsonl`, covering
  semantically correct, ambiguous/underspecified, wrong-domain,
  wrong-conclusion, wrong-quantifier, off-by-one, missing-assumption,
  extra-assumption, stronger/weaker statement, wrong-object-model, and
  hard-gate-failure cases across number theory, finite sums/ranges,
  sets/lists, order/equality, and semigroup/monoid/group/commutative-group
  fixtures. The online regression around "The sum of the first n odd numbers
  is n squared" is covered, including "first n positive odd integers" where
  positive modifies the odd integers rather than `n`, and rejected candidates
  with extra `(hn : 0 < n)`, Nat-to-Int/Real drift, `Finset.range (n + 1)`,
  all-numbers instead of odd numbers, and product instead of sum. Taxonomy and
  diagnostics now treat import/style-only differences as non-blocking
  warning/info categories, classify provider validation failures separately,
  reject deterministic semantic drift categories, and keep
  `ambiguous_original` warning-only unless paired with real mismatch evidence.
  Warning-severity issues, critic-only FAIL results, round-trip disagreement,
  and lexical/marker evidence now require human review rather than entering
  blocking categories. Hidden-assumption checks hard-fail only reliably
  established strengthening; unproven surface equivalence stays review-only.
  Reliable structured outer-quantifier contradictions remain blocking, while
  deterministic/incomplete or regex-only quantifier evidence remains warning
  level; universal statements with existential conclusions are compared by
  their outer contract rather than rejected for containing `∃`.
  Concept diagnostics now cover Nat/Int/Rat/Real, Finset range/sum,
  zero-based indexing, List/Set membership, equality/order/inequality,
  odd/even/square/power, and algebraic structure concepts including identity,
  inverse, associativity, and commutativity. The benchmark runner reports
  false accepts/rejects, unknown labels, known-mismatch `HIGH_CONFIDENCE`,
  confusion matrix, expected category match rate, and per-category summaries;
  `--fail-on-semantic-regression` and `--fail-on-p3-regression` fail on any
  P3 semantic regression. Audit CLI/Markdown reports now separate blocking
  issues from warning/info categories and can show expected-vs-actual semantic
  labels and concept summaries. This is still statement semantic reliability,
  not proof generation. It did not run or require live providers, live
  `/formalize`, Loogle, real Lean/Mathlib heavy benchmarks, env/key files, or
  trusted writes, and it did not weaken Lean hard gates, production thresholds,
  auth/rate-limit boundaries, or human-review trusted writes.
- P3 semantic false-reject calibration for positive-integer count variables is
  committed and VPS-smoked. Commit `01e4231` allows the narrow case where
  normalized intent explicitly treats `n` as a positive integer count/index for
  a first-`n` finite sum and Lean represents it as `(n : Nat) (hn : 0 < n)`
  over `(Finset.range n).sum ...`; this no longer creates a blocking
  `wrong_domain` reject. The VPS deploy returned public and localhost
  `/health` 200, and the public frontend smoke for "The sum of the first n odd
  numbers is n squared." returned `PASS_WITH_SORRY`, `HUMAN_REVIEW`, score
  about `0.808`, and no pipeline errors. This calibration still rejects true
  `Int`/`Real`/`Rat` to `Nat` mismatches, off-by-one ranges, wrong
  conclusions/quantifiers, hidden assumptions on unrelated variables, and the
  separate "positive odd integers" modifier-attachment case.
- ARIA paper note for roadmap planning: arXiv 2510.04520, "ARIA: An Agent for
  Retrieval and Iterative Auto-Formalization via Dependency Graph", targets
  theorem statement auto-formalization rather than proof generation. Its useful
  ideas for AI4Math are dependency/concept graph decomposition, retrieval from
  Lean/Mathlib, iterative compiler feedback, and a semantic scorer grounded in
  Mathlib definitions. The main lesson is aligned with the current design:
  compile/pass-with-sorry is necessary but not sufficient; final semantic
  correctness needs Mathlib-grounded validation plus human review.

## Deferred

- Further domain-specific import-strategy tuning remains deferred. Any future
  case-family change still needs direct-checker evidence, fallback analysis,
  rollback readiness, and the unchanged rule that Lean checking plus semantic
  validation and human review are required.
- Native warm Lean worker/service work after P2C closeout if narrow
  imports are not enough: prove a real warm Lean/Mathlib runtime behind the
  existing worker/backend flag, with parity, isolation, timeout, memory-bound,
  non-live direct checker smoke/benchmark, and rollback tests before any
  production enablement.
- Distributed async formalize coordination beyond P4B: Redis/Celery/RQ-style
  workers if needed, cross-machine locking semantics, and richer operator
  observability.
- Future P3 extensions remain deferred: an opt-in real local Mathlib metadata
  resolver, deeper context retrieval, complex theorem decomposition, any
  concept-guided repair loop, and proof generation/research-style theorem
  proving need separate design, safety gates, offline tests, and rollback.
  Current P3 closeout uses checked-in fixtures, deterministic diagnostics, and
  benchmark gates only.
- Production PostgreSQL switch, pgvector setup, and live VPS DB migration
  remain deferred until an operator explicitly chooses that deployment path.
- Provider key rotation/load balancing and richer provider-side resilience.
- Offsite backups and restore drills beyond local 14-day VPS retention.
- Alerts, metrics dashboards, tracing backends, and production log aggregation
  beyond P4D structured application logs.
- Protected admin/operator access for `/review/` before exposing review
  actions in public website mode.
- Authentication UX, task list, and trusted DB browser beyond the Phase 1
  workbench.
- Systemd service implementation.
- Proof generation.
- Backtranslation data engine: Mathlib theorem statement -> informal
  paraphrase -> filters -> optional human spot-check -> retrieval/training
  data. It must not write directly to trusted examples.
- pgvector and embedding retrieval.
- LeanSearch.
- Live Loogle external search smoke test.
- Local Mathlib search.
- Larger benchmark dataset beyond the checked-in smoke JSONL files.
- Production observability beyond P4D structured application logs, including
  alert routing, dashboarding, tracing backend integration, and operational
  log shipping/retention rollout.
- Frontend production hosting automation.
- Official OpenAI endpoint smoke test.
- OAuth/full user accounts, billing, and gateway-level rate limiting.
