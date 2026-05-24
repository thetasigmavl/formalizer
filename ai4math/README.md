# AI4Math Backend Prototype

## MVP Live Status

The backend MVP has passed a manual live smoke test for the core path:
`POST /formalize` -> server-side OpenAI-compatible LLM generation -> Lean
`PASS_WITH_SORRY` -> semantic validation `HIGH_CONFIDENCE` -> human accept ->
`accepted_formalizations` -> trusted retrieval on a later similar request.

The public VPS website has also passed HTTPS domain smoke at
`https://leanformalizer.com`: public website -> OpenAI-compatible provider ->
Lean -> validation returned `HUMAN_REVIEW`, `HIGH_CONFIDENCE`, score about
`0.992`, Lean `PASS_WITH_SORRY`, and no pipeline errors. See
`docs/vps-deployment.md` for domain, DNS, HTTPS, smoke-check details, and
remaining hardening work.

P2B Lean runtime profiling shows that public Lean-backed requests on the
verified 2 vCPU / 4 GB VPS can take 5-7 minutes because per-request Lean
startup plus `import Mathlib` dominates runtime, even with the Mathlib cache
present. Short-term this is accepted MVP behavior; the next technical focus is
P2C Lean checker runtime architecture while keeping Lean hard gates intact.

The live-validated setup used backend-owned provider credentials
(`AI4MATH_LLM_PROVIDER=openai`, `AI4MATH_OPENAI_MODEL=gpt-5.5`, and an
OpenAI-compatible `AI4MATH_OPENAI_BASE_URL`), product API key auth through
`X-AI4Math-API-Key`, and a Linux-filesystem Lean project selected with
`AI4MATH_LEAN_PROJECT_DIR`. No end user provides an OpenAI key. Lean checking
is still a required hard gate: `TIMEOUT`, `SYNTAX_ERROR`, and other Lean
failures do not pass.

Frontend Phase 1/1.5 is available and has passed a local live UI smoke against
the live-validated backend path. Phase 1.6 adds only small workbench polish and
status documentation. Still deferred: proof generation, PostgreSQL/Alembic,
pgvector/embedding retrieval, larger benchmark datasets, monitoring, log
rotation, backup automation, stronger persistent rate limiting/Redis, and
protected public review access.

## Install

```bash
python3 -m pip install -r requirements.txt
```

## Run The API

The API uses the mock LLM provider by default. If you do not set
`AI4MATH_LLM_PROVIDER=openai`, it will not call the OpenAI API and does not
need `OPENAI_API_KEY`. Lean checking runs only when `/formalize` is called.
Tasks and generated candidates are persisted in SQLite by default at
`./ai4math.db`. Lean checking defaults to a 30 second timeout to keep local
tests responsive; live Mathlib smoke checks can raise this with
`AI4MATH_LEAN_TIMEOUT_SECONDS`.

```bash
python3 -m uvicorn app.main:app --reload
```

To use a different local database file or a future PostgreSQL database, set
`AI4MATH_DATABASE_URL`:

```bash
export AI4MATH_DATABASE_URL="sqlite:///./ai4math.db"
# future production shape:
# export AI4MATH_DATABASE_URL="postgresql+psycopg://user:password@localhost/ai4math"
```

Phase 4 initializes the local SQLite schema with SQLAlchemy `create_all`.
Production PostgreSQL deployment should replace this with Alembic migrations.

Live `/formalize` runs need three independent pieces configured before
starting Uvicorn:

- server-side OpenAI or OpenAI-compatible provider environment, documented in
  `docs/server-side-openai-key.md`
- product API key authorization headers when `AI4MATH_REQUIRE_API_KEY=true`
- a prepared Linux-filesystem Lean project via `AI4MATH_LEAN_PROJECT_DIR`,
  documented in `docs/lean-live-checker-setup.md`

## Run The Frontend

The local UI lives under `frontend/` and is a review workbench, not a landing
page. It calls the existing backend endpoints and does not know or send
`OPENAI_API_KEY`.

Start the backend first:

```bash
python3 -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Then start the frontend:

```bash
cd frontend
npm install
npm run dev
```

Open the Vite URL, normally `http://127.0.0.1:5173`. The frontend defaults to
`http://127.0.0.1:8000` as the API base URL. If
`AI4MATH_REQUIRE_API_KEY=true`, enter a product API key in the UI; this is an
AI4Math backend access key, not an OpenAI key, and no real key should be
committed. The backend allows CORS only for local Vite/preview origins:
`localhost` and `127.0.0.1` on ports `5173` and `4173`.

The workbench supports local smoke review of backend status, formalization
result summaries, normalized intent interpretation notes, retrieval evidence,
Lean candidate detail, validation reports, and human accept/reject controls in
controlled mode. It does not call OpenAI directly and accepts trusted DB writes
only through the backend review accept endpoint.

For public website builds where users should only enter a math problem and
click Formalize, build the frontend with:

```bash
cd frontend
VITE_AI4MATH_PUBLIC_MODE=true npm run build
```

Public frontend mode hides the product API key field, does not read or store a
saved product API key, and does not send `X-AI4Math-API-Key`. The backend must
then be configured with `AI4MATH_REQUIRE_API_KEY=false` and rate limiting
enabled. `OPENAI_API_KEY` remains server-side only and must never be passed to
the frontend.

Frontend build check:

```bash
cd frontend
npm run build
```

## Validation Behavior

After Lean type-checking, the pipeline runs semantic validation: deterministic
hard gates, hidden-assumption checks, mock/provider-backed backtranslation,
mock/provider-backed critic review, and normalized scoring. Retrieval
consistency and small-instance tests are recorded as `not_run` in Phase 5 and
do not lower the score denominator.

API responses include `validation_report`, `validation_score`, and
`validation_verdict`. A validation verdict of `HIGH_CONFIDENCE` still means
pending human review; it does not create trusted database records.

## Human Review API

Human review is the only path that writes the trusted
`accepted_formalizations` layer. The pipeline can generate, Lean-check, and
validate candidates, but it never promotes them to trusted records by itself.

Accept a validated candidate:

```bash
curl -s http://127.0.0.1:8000/review/<candidate_id>/accept \
  -H 'Content-Type: application/json' \
  -d '{
    "accepted_by": "reviewer-id",
    "notes": "Matches the intended zero-based interpretation."
  }'
```

Reject an existing candidate:

```bash
curl -s http://127.0.0.1:8000/review/<candidate_id>/reject \
  -H 'Content-Type: application/json' \
  -d '{
    "rejected_by": "reviewer-id",
    "reason": "Uses the wrong indexing convention."
  }'
```

Review responses include `candidate_id`, `task_id`, `decision`,
`task_status`, `review_id`, `accepted_formalization_id` for accepted
candidates, notes or rejection reason, and the latest validation verdict and
score when available. Accepting requires an existing validation run and refuses
the latest validation verdict `REJECTED`. Duplicate accept attempts return a
transition error and do not create duplicate trusted records.

## Trusted Retrieval

After normalization, the pipeline retrieves context only from human accepted
`accepted_formalizations` by default. It does not use unaccepted
`lean_candidates`, rejected candidates, synthetic examples, pgvector, or local
Mathlib search.

The retriever uses deterministic lexical scoring over domain, canonical
English, normalized claim, theorem name, formalization notes, and Lean theorem
text. Results are stored in `retrieved_candidates` with source `trusted_db`,
score, relevance reason, and raw match metadata. The compressed retrieval
context is passed to the formalizer through `retrieved_candidates`; if no
trusted example matches, formalization continues with an empty context.

Phase 8 adds optional Loogle external theorem search as supplementary
retrieval evidence after trusted DB results. It is disabled by default, so the
normal development and test path remains trusted DB only and performs no
external search network calls. Enable it explicitly:

```bash
export AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=true
export AI4MATH_RETRIEVAL_TIMEOUT_SECONDS=5
export AI4MATH_EXTERNAL_RETRIEVAL_TOP_K=5
export AI4MATH_EXTERNAL_RETRIEVAL_MAX_TOP_K=20
# optional override for smoke tests or staging:
export AI4MATH_LOOGLE_BASE_URL="https://loogle.lean-lang.org/json"
```

External results are normalized into the common `retrieved_candidates` schema
with source `loogle`, name, Lean type, import module when known, score,
relevance reason, and raw payload. Raw payloads are persisted for
reproducibility but are not passed to the formalizer prompt. External timeout
or service errors are recorded as retrieval warnings on the task and the
pipeline continues with local trusted context. The live Loogle smoke test is
deferred; unit tests use fake clients only.

## Benchmark Runner

Phase 9 adds an offline benchmark runner for local JSONL datasets. It calls
the existing `FormalizationPipeline` per case and writes reproducible metrics
reports. By default it uses the mock LLM provider, a fake Lean checker,
in-memory persistence, and disabled external retrieval, so it does not need an
OpenAI key, Loogle/network access, or a real Lean cache.

```bash
.venv/bin/python -m benchmarks.runner \
  --dataset benchmarks/datasets/number_theory_smoke.jsonl
```

Optional filters:

```bash
.venv/bin/python -m benchmarks.runner \
  --dataset benchmarks/datasets/group_theory_smoke.jsonl \
  --domain group_theory \
  --limit 1 \
  --output benchmarks/reports/group_theory_smoke.json
```

Checked-in smoke datasets live in `benchmarks/datasets/`. Generated reports
default to `benchmarks/reports/<dataset-stem>.json`, and that reports
directory is ignored by git. Reports contain the timestamp, dataset path,
runner config, aggregate metrics, and per-case results. See
`benchmarks/README.md` for the JSONL input schema and metric list.

## Offline Demo Runbook

For a reproducible MVP demo that does not use real OpenAI, real Loogle, a
frontend, proof generation, or a real Lean cache, follow
`docs/offline-demo-runbook.md`.

## Single-Machine Deployment Prep

For the current single-host MVP deployment shape, use
`docs/single-machine-deployment.md`. It covers backend/frontend startup,
SQLite paths and backups, Lean project/cache placement, server-side provider
secrets, public/controlled access modes, health checks, and smoke-test order.
Deployment Prep Phase 2 also includes Docker Compose templates:
`Dockerfile.backend`, `frontend/Dockerfile`, `docker-compose.example.yml`, and
`.env.production.example`. They are deployment skeletons only; real secrets,
production service supervision, Nginx/HTTPS hardening, PostgreSQL/Alembic,
persistent rate limiting, and hosting automation remain deferred.

## VPS Deployment

For a single Ubuntu VPS using Docker Compose, use `docs/vps-deployment.md`.
It records the verified public website smoke and covers host directory layout,
`.env.production` handling, mounted SQLite and Lean project/cache paths,
Compose startup, localhost health/auth checks, logs, restart/update,
backup/restore, and reverse-proxy guidance. It complements
`docs/single-machine-deployment.md`,
`docs/server-side-openai-key.md`, and `docs/lean-live-checker-setup.md`.

## Server-Side OpenAI Key

AI4Math uses a backend/server-side OpenAI project key model. End users call the
AI4Math API without providing their own OpenAI key. For local setup and live
smoke-test guidance, use `.env.local.example` and
`docs/server-side-openai-key.md`. Do not commit `.env.local` or real keys.

## Public And Controlled Access Modes

For a public website, users do not enter a product API key. Keep the provider
key server-side and enable rate limiting:

```bash
export AI4MATH_REQUIRE_API_KEY=false
export AI4MATH_RATE_LIMIT_ENABLED=true
export AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE=30
export AI4MATH_RATE_LIMIT_BURST=30
```

In this mode the in-memory limiter uses the client host/IP as the bucket
identity. Multi-instance deployments still need a gateway, reverse proxy, or
Redis-backed limiter.

For controlled/internal deployments, require AI4Math product API keys so
callers still do not need an OpenAI key but must be authorized to spend your
backend's server-side LLM budget:

```bash
export AI4MATH_REQUIRE_API_KEY=true
export AI4MATH_API_KEYS="replace-with-product-api-key"
export AI4MATH_RATE_LIMIT_ENABLED=true
export AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE=30
export AI4MATH_RATE_LIMIT_BURST=30
```

When `AI4MATH_REQUIRE_API_KEY=true`, `AI4MATH_API_KEYS` must contain at least
one comma-separated product API key or startup configuration fails. These keys
are for end users calling the AI4Math backend; they are separate from
`OPENAI_API_KEY`, which remains only in the backend environment.

Controlled-mode protected API calls must include:

```bash
curl -s http://127.0.0.1:8000/formalize \
  -H 'Content-Type: application/json' \
  -H 'X-AI4Math-API-Key: replace-with-product-api-key' \
  -d '{
    "problem": "The sum of the first n odd numbers is n squared.",
    "language_hint": "en",
    "domain_hint": "number_theory",
    "max_candidates": 1
  }'
```

The MVP rate limiter is in-memory and single-process. It limits by product API
key when auth is enabled, otherwise by client host/IP. Multi-process or
multi-instance production deployments should enforce limits at a gateway,
reverse proxy, or Redis-backed service. `GET /health` is public and returns
only `{"status":"ok"}`.

See `docs/product-deployment-safety.md` for the protected endpoint list and
deployment safety notes.

## Use The Real OpenAI Provider

Install dependencies, then opt in explicitly with environment variables:

```bash
python3 -m pip install -r requirements.txt

export AI4MATH_LLM_PROVIDER=openai
export OPENAI_API_KEY="<your-openai-api-key>"
export AI4MATH_OPENAI_MODEL="gpt-5.5"
# Required when the server-side key belongs to an OpenAI-compatible gateway:
# export AI4MATH_OPENAI_BASE_URL="https://gateway.example/v1"
# Optional official OpenAI scoping:
# export AI4MATH_OPENAI_ORG_ID="org_..."
# export AI4MATH_OPENAI_PROJECT_ID="proj_..."
export AI4MATH_LLM_TEMPERATURE="0"
export AI4MATH_LLM_TIMEOUT_SECONDS="60"
export AI4MATH_LEAN_TIMEOUT_SECONDS="120"

python3 -m uvicorn app.main:app --reload
```

`AI4MATH_OPENAI_MODEL`, `AI4MATH_OPENAI_BASE_URL`,
`AI4MATH_OPENAI_ORG_ID`, `AI4MATH_OPENAI_PROJECT_ID`,
`AI4MATH_LLM_TEMPERATURE`, and `AI4MATH_LLM_TIMEOUT_SECONDS` are optional for
the official OpenAI endpoint. The model defaults to `gpt-5.5`, temperature
defaults to `0`, and timeout defaults to `60` seconds. If the key comes from an
OpenAI-compatible gateway or hosted provider, set both `OPENAI_API_KEY` and
`AI4MATH_OPENAI_BASE_URL` to the gateway's OpenAI-compatible endpoint. End
users do not provide OpenAI keys; the hosted backend reads the server-side
environment.

To return to the deterministic mock provider:

```bash
unset AI4MATH_LLM_PROVIDER
unset OPENAI_API_KEY
python3 -m uvicorn app.main:app --reload
```

For real Lean checking, point the checker at a prepared Lake project:

```bash
export AI4MATH_LEAN_PROJECT_DIR="$HOME/ai4math-lean-project"
export AI4MATH_LEAN_TIMEOUT_SECONDS="180"
python3 -m uvicorn app.main:app --reload
```

`AI4MATH_LEAN_TIMEOUT_SECONDS` must be a positive number and defaults to `30`.
For live provider smoke tests that import Mathlib, use a timeout sized for the
machine. The current verified public VPS baseline is `600` seconds: direct
`import Mathlib` smoke runs took about 488, 448, and 422 seconds even with the
cache present. On WSL, projects under `/mnt/d` can be noticeably slower than
the Linux filesystem; if checks remain slow, keep the Lean project/cache under
a Linux path such as `$HOME/ai4math-lean-project`.
`AI4MATH_LEAN_PROJECT_DIR` must point to an existing Lake project directory
with `lean-toolchain`, `lake-manifest.json`, and either `lakefile.toml` or
`lakefile.lean`. This only changes the checker project location and does not
change the MVP proof scope.

Manual WSL setup, run by the developer:

```bash
cd /mnt/d/ai4mathproject/ai4math
mkdir -p "$HOME/ai4math-lean-project"
cp -a app/lean/project/. "$HOME/ai4math-lean-project/"

cd "$HOME/ai4math-lean-project"
lake update
lake exe cache get
# If cache artifacts are unavailable for the pinned revision, use:
# lake build

cat > Candidate.lean <<'LEAN'
import Mathlib

set_option autoImplicit false

theorem ai4math_lean_smoke (n : Nat) : n = n := by
  rfl
LEAN
lake env lean Candidate.lean
```

If canonicalizer, normalizer, and formalizer succeed but Lean returns
`TIMEOUT`, the live provider path is already connected. Fix or warm the local
Lean project/cache first; this is not an API key, base URL, model, product auth,
or Loogle problem. `TIMEOUT` remains a failed Lean hard gate and is never
treated as pass. Full details are in `docs/lean-live-checker-setup.md`.

## Call `/formalize`

```bash
curl -s http://127.0.0.1:8000/formalize \
  -H 'Content-Type: application/json' \
  -d '{
    "problem": "前 n 个奇数之和等于 n 的平方。",
    "language_hint": "zh",
    "domain_hint": "number_theory",
    "max_candidates": 1
  }'
```

Inspect the stored task:

```bash
curl -s http://127.0.0.1:8000/formalize/<task_id>
```

For the odd-sum smoke request, the expected MVP Lean candidate shape is:

```lean
import Mathlib

set_option autoImplicit false

theorem sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
```

The formalizer prompt prefers this parser-stable `.sum` method syntax with
`Nat`; `∑ k in Finset.range n, ...` is not the preferred MVP baseline.

The `GET /formalize/<task_id>` endpoint reads from the configured database, so
tasks survive API object or pipeline re-creation when the same database URL is
used.
