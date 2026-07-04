# Architecture

## System Goal

Translate Chinese or English natural-language mathematical theorem statements
into Lean 4 theorem statements using Mathlib. AI4Math validates theorem
statements but does not generate proofs.

The target workflow is:

```text
natural-language theorem
  -> canonical English
  -> structured mathematical intent
  -> retrieved mathematical context
  -> Lean theorem candidates
  -> Lean type-checking
  -> semantic validation
  -> human review
  -> trusted reusable database
```

## Overall Architecture

```mermaid
flowchart TB
    U["User input<br/>Chinese or English theorem"] --> FE["Review UI / Web App"]

    FE --> API["Backend API<br/>FastAPI"]
    API --> Q["Formalize Queue<br/>P4B DB-backed v0"]
    Q --> ORCH["Pipeline Orchestrator"]

    ORCH --> LANG["Language Detector"]
    LANG --> CANON["Canonicalizer<br/>standard English theorem"]
    CANON --> NORM["Base Normalizer<br/>legacy intent + compact Semantic IR"]
    NORM --> POLICY["Normalization Policy<br/>deterministic enrichment routing"]
    POLICY --> PROB["Probability Enrichment<br/>random-walk / Polya only"]

    POLICY --> RET["Retriever"]
    PROB --> RET
    RET --> LDB["Human-Accepted Local DB<br/>accepted_formalizations"]
    RET --> LOOGLE["Optional Loogle<br/>when configured"]
    RET -. future .-> VDB["Vector Index<br/>pgvector / embeddings"]
    RET -. future .-> LS["LeanSearch"]
    RET -. future .-> MATHLIB["Local Mathlib Search"]

    RET --> FORM["LLM Formalizer<br/>GPT-5.5 via client abstraction"]
    FORM --> CANDS["Lean theorem candidates"]

    CANDS --> LEAN["Lean Checker<br/>Lean 4 + Mathlib"]
    LEAN --> VAL["Semantic Validator"]

    VAL --> ROUND["Round-trip Backtranslation"]
    VAL --> CRITIC["LLM Critic"]
    VAL --> ASSUMP["Hidden Assumption Check"]
    VAL --> TEST["Small-instance Testing"]
    VAL --> SCORE["Scoring / Ranking"]

    SCORE --> REVIEW["Human Review Queue"]
    REVIEW --> ACCEPT["Human Accepted"]
    REVIEW --> REJECT["Rejected / Needs Repair"]

    ACCEPT --> LDB
    REJECT --> FORM

    ORCH --> LOG["Logs / Metrics / Reports"]
    LEAN --> LOG
    VAL --> LOG
```

## Module Map

| Module | Directory | Main Responsibility |
|---|---|---|
| API | `app/api` | HTTP routes for formalization, candidates, review |
| Core | `app/core` | Pipeline orchestration and task state |
| Normalization Policy | `app/core/normalization_policy.py` | Deterministic base/enrichment routing |
| LLM | `app/llm` | Provider abstraction, prompt execution, JSON parsing |
| Prompts | `app/llm/prompts` | Versioned prompt templates |
| Lean | `app/lean` | Candidate sanitization, Lean execution, error parsing |
| Retrieval | `app/retrieval` | Human-accepted local DB, optional Loogle, future vector/search integrations |
| Validation | `app/validation` | Hard gates, semantic checks, scoring |
| DB | `app/db` | Models, sessions, migrations, repository helpers |
| Workers | `app/workers` | Background pipeline and batch jobs |
| Frontend | `frontend` | Submission and human review UI |
| Benchmarks | `benchmarks` | Statement formalization benchmark data and metrics |
| Docs | `docs` | Architecture and implementation documentation |

## Lean Runtime Boundary

The current Lean checker uses an explicit backend interface. The default
backend is `subprocess`: each candidate is sanitized, written to
`.ai4math_tmp/candidate_*/Candidate.lean`, and checked with real Lean inside
the configured Lake project. Simple Init-safe statements may use direct
`lean`; other statements use `lake env lean ...`. Only `PASS_WITH_SORRY`
passes the Lean hard gate.

P2C keeps the same architecture boundary but designs a faster backend:

```mermaid
flowchart LR
    PIPE["Pipeline<br/>check_lean_candidates"] --> APIB["Lean checker backend interface"]
    APIB --> SUB["Subprocess backend<br/>direct lean or lake env lean"]
    APIB -. experimental .-> WKR["JSON-lines worker backend<br/>protocol/isolation only"]
    APIB -. future .-> SVC["Lean checker service<br/>bounded queue"]
    SVC -. future .-> WARM["Long-lived warm Lean runtime<br/>Mathlib loaded once if proven"]
    SUB --> RESULT["LeanCheckResult"]
    WARM --> RESULT
    RESULT --> VAL["Validation hard gates<br/>PASS_WITH_SORRY only"]
```

The backend choice must not change validation semantics. `TIMEOUT`,
`SYNTAX_ERROR`, import errors, unknown identifiers, type errors, and checker
crashes remain failures. `AI4MATH_LEAN_CHECKER_BACKEND` defaults to
`subprocess`; unknown backend values fail closed. The current `worker` backend
is an opt-in protocol/isolation experiment, not a proven warm Mathlib latency
fix. Any future long-lived worker
must isolate candidates so that declarations, options, namespaces, or
diagnostics from one request cannot affect another. See
`docs/lean-runtime-architecture.md` for the P2C design.

The production latency optimization path is import minimization inside the
subprocess checker: generated imports, curated catalog imports,
Semantic-IR/retrieval domain imports, then an explicitly reported full
`Mathlib` fallback only when policy allows it.

## Normalization Boundary

Every task first calls the compact base normalizer. It preserves legacy
normalized intent fields and produces compact `semantic_ir`. It must not carry
domain-specific expanded schemas for every request.

`app.core.normalization_policy` then performs a non-LLM routing decision. It
keeps ordinary algebra, number theory, geometry, inequalities, and basic
analysis on the base path. It calls `normalizer_probability` only for clear
probability, stochastic-process, random-walk, Polya, Markov, recurrence,
transience, or almost-sure signals from the domain hint, base normalized
intent, Semantic IR domain tags, canonical English, or original problem text.

Base normalize provider/response failure uses a deterministic low-confidence
fallback normalized intent: the original normalize error is recorded, fallback
metadata is persisted, and retrieval/formalization/Lean/validation continue
without any extra LLM call. Validation remains conservative so the task cannot
silently become high confidence or trusted. Probability enrichment failure is
also non-terminal for the pipeline: the base intent is retained, a
warning/error is recorded, and validation remains conservative.

Normalizer retry budgets are prompt-specific. The current defaults are zero
provider retries for both `normalizer` and `normalizer_probability`; the base
normalizer keeps one lightweight bad-response retry for schema/JSON recovery.

## Formalize Queue Boundary

`POST /formalize` now uses the P4B durable database-backed queue without
changing the mathematical pipeline semantics. The route creates and persists a
task, inserts an idempotent queue job, and returns the normal task-shaped
payload quickly. `GET /formalize/{task_id}` returns the latest persisted
result and is the frontend polling endpoint. Direct
`FormalizationPipeline.run(...)` remains synchronous for internal callers.

```mermaid
flowchart LR
    POST["POST /formalize"] --> AUTH["Access control<br/>product key + memory/Redis rate limit"]
    AUTH --> CREATE["Create task<br/>status=PENDING"]
    CREATE --> ENQ["formalize_queue_jobs<br/>state=QUEUED"]
    ENQ --> FAST["Return task_id quickly"]
    ENQ --> WORKER["Background worker<br/>claim DB job + lease"]
    WORKER --> PIPE["Existing pipeline stages"]
    PIPE --> DB["Persisted task state<br/>queue state/errors/timings/candidates"]
    GET["GET /formalize/{task_id}"] --> DB
    HEALTH["GET /health"] -. fast, independent .-> API["FastAPI"]
```

The queue layer does not generate proofs, skip Lean checking, treat `TIMEOUT`
or `SYNTAX_ERROR` as passes, or write trusted examples. Human review
acceptance remains the only trusted write path. The public deployment default
uses `AI4MATH_FORMALIZE_MAX_CONCURRENT=2` and
`AI4MATH_FORMALIZE_QUEUE_MAX_SIZE=2`. Queue overflow returns `503` before any
LLM or Lean work starts.

The source of truth for queued/running async work is now the database table
`formalize_queue_jobs`. Startup workers can recover `QUEUED` jobs and reclaim
`RUNNING` jobs only after their lease expires. Shutdown does not mark running
jobs terminal; the lease is allowed to expire for recovery. Redis-backed queue
workers, Celery/RQ-style distributed workers, and robust multi-machine queue
coordination remain future work.

P4F adds lease heartbeats to the same DB-backed queue boundary. While a worker
owns a `RUNNING` job, it periodically refreshes `lease_expires_at` using an
owner-guarded repository call. Completion, failure, and heartbeat refreshes
all require the current `locked_by` owner to match, so a stale worker cannot
finish or fail a job after another worker has reclaimed it. P4F also adds an
internal, non-HTTP queue helper for read-only summary and stale recovery; stale
recovery is dry-run by default and only requeues expired `RUNNING` jobs when
the operator passes `--apply`. This does not add public admin/debug endpoints
and does not change API response shapes, Lean hard gates, verdict thresholds,
or trusted-write boundaries.

## Rate Limit Boundary

P4C keeps the existing access-control semantics and adds an optional
Redis-backed request rate limiter. `AI4MATH_RATE_LIMIT_BACKEND=memory` remains
the default local behavior. `AI4MATH_RATE_LIMIT_BACKEND=redis` shares token
buckets across app processes through Redis for protected API requests only; it
does not move the formalize queue to Redis and does not coordinate background
workers.

Protected endpoint order is:

```text
protected route check -> product API key auth -> rate limit -> route handler
```

Auth failures return `401` before consuming a rate-limit token. Over-limit
requests return `429` with `Retry-After` when available. Redis backend errors
fail closed with `503` and do not call the route handler. `/health` is not
rate limited and should stay independent of Lean, queue, and Redis request
state.

Limiter identity remains digest-only:

- controlled mode uses `api-key:<sha256(product key)>`
- public mode uses `client:<sha256(request.client.host)>`

The Redis key stores a digest of that identity under
`AI4MATH_RATE_LIMIT_KEY_PREFIX`; Redis values are numeric token-bucket fields.
Raw product keys, raw client hosts, and request bodies must not be written to
Redis. `X-Forwarded-For` is not trusted by default; any reverse-proxy client IP
semantics must be explicitly configured by the operator outside this layer.

## Observability Boundary

P4D adds structured application logs without changing API response schemas,
task state transitions, Lean gates, verdict thresholds, or trusted-write
rules. Logs are emitted through the standard Python logging package under the
`ai4math` logger. By default `AI4MATH_STRUCTURED_LOGS=true` writes one JSON
object per line to stdout/stderr-friendly handlers; `AI4MATH_LOG_LEVEL`
defaults to `INFO`.

Each request receives an `X-Request-ID`. A safe caller-supplied value is
preserved; missing, overlong, or unsafe values are replaced. The same id is
returned in the response header and attached to request, enqueue, queue,
rate-limit, and pipeline events when available. Request logs record method,
path without query string, status code, and duration.

Structured event fields are intentionally narrow:

- request lifecycle: `request_started`, `request_completed`, `request_failed`
- `/formalize` queue entry and overflow: task id, queue mode, capacity/open job
  counts when already available
- durable queue worker lifecycle: claim, complete, fail, attempt count, lease
  expiry, and a digest of the worker id
- rate-limit decisions: blocked `429` and Redis/backend-unavailable `503`,
  backend name, and digest-only limiter identity
- pipeline stages: canonicalize, normalize, retrieval, formalize, lean check,
  validation, and persistence completion; provider, Lean, and validation
  failures include `stage`, `error_type`, and `retryable`

The logging redaction boundary is shared. Raw `OPENAI_API_KEY`,
`AI4MATH_API_KEYS`, `X-AI4Math-API-Key`, `Authorization`, cookies, Redis
passwords, and obvious token/key/password/secret fields are redacted before
they enter structured details. Full user problems, canonical English, prompts,
provider responses, and Lean code are not logged by default. If
`AI4MATH_LOG_INCLUDE_INPUT_PREVIEW=true`, only a short redacted preview is
allowed. P4D does not add public admin/debug endpoints, alerts, a metrics
dashboard, a tracing backend, offsite backups, PostgreSQL VPS migration, Redis
VPS deployment, or distributed formalize workers.

## Boundary Rules

The dependency direction should be:

```text
api -> core -> llm / retrieval / lean / validation / db
workers -> core
frontend -> api
```

Keep these boundaries:

- `api` should not contain pipeline logic.
- `core` should not contain provider-specific LLM SDK calls.
- `llm` should not know database table details.
- `lean` should not decide semantic equivalence.
- `validation` should not promote records to trusted status.
- `db` should not call LLMs, Lean, or external search.

## Data Trust Model

```mermaid
flowchart LR
    RAW["raw_synthetic_examples<br/>generated or backtranslated"] --> WEAK["verified_synthetic_examples<br/>auto-checked only"]
    WEAK --> REVIEW["human review"]
    REVIEW --> TRUSTED["trusted_examples<br/>human accepted"]

    RAW -. weak experimental use only .-> EXP["experiments"]
    WEAK -. weak retrieval only .-> RET["retrieval context"]
    TRUSTED --> FEW["few-shot prompts"]
    TRUSTED -. future .-> VEC["vector search"]
    TRUSTED --> BENCH["benchmarks when curated"]
```

Only human acceptance can create trusted examples.

## System Guarantees

The system should guarantee:

- Each generated candidate has a reproducible Lean check result.
- Each candidate has a validation report.
- Human reviewers see the original problem, canonical English, normalized
  intent, Lean theorem, retrieved context, and validation warnings.
- Accepted candidates are stored separately from unreviewed candidates.

The system does not guarantee:

- A full proof.
- Complete semantic certainty.
- Coverage of all mathematical domains.
- Full support for highly ambiguous graph theory or combinatorics statements.
