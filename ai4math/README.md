# AI4Math Theorem Statement Formalizer

AI4Math translates Chinese or English mathematical statements into Lean 4 /
Mathlib theorem statements. It generates theorem statements with a `by sorry`
body; it does not generate proofs.

The trusted path is:

```text
natural-language statement
  -> canonical English
  -> normalized mathematical intent + Semantic IR
  -> retrieval context
  -> Lean theorem candidate
  -> Lean PASS_WITH_SORRY
  -> semantic validation
  -> human review
  -> accepted_formalizations / trusted retrieval
```

`HIGH_CONFIDENCE` still means "ready for human review"; it never writes to the
trusted database by itself. Only review acceptance creates trusted
formalizations.

## Current Status

- Public and controlled deployments use backend-owned provider credentials.
  End users never provide `OPENAI_API_KEY`.
- `/formalize` is async by default through a durable DB-backed queue; clients
  submit once and poll `GET /formalize/{task_id}`.
- Lean hard gates remain strict. Only `PASS_WITH_SORRY` passes; `TIMEOUT`,
  `SYNTAX_ERROR`, import/type errors, and checker crashes fail.
- The recommended Lean import strategy is
  `AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback`, with
  `AI4MATH_LEAN_IMPORT_STRATEGY=mathlib` as rollback.
- The checker backend still defaults to `subprocess`. Warm worker/service work
  remains future work.
- Normalize is split into a lightweight base normalizer plus deterministic
  policy-driven probability/random-walk/Polya enrichment through
  `normalizer_probability`. Ordinary algebra, number theory, geometry,
  inequalities, and basic analysis stay on the base normalizer.
- SQLite remains the current local/single-host database. Alembic migrations are
  present for future PostgreSQL deployment; PostgreSQL/Redis multi-machine
  production migration remains deferred.

For the document inventory and current/historical split, see
`docs/README.md`. For the authoritative project state, see
`PROJECT_STATUS.md`.

## Install

```bash
python3 -m pip install -r requirements.txt
```

## Run The API

The mock LLM provider is the default. If `AI4MATH_LLM_PROVIDER=openai` is not
set, the backend does not call OpenAI and does not need `OPENAI_API_KEY`.

```bash
python3 -m uvicorn app.main:app --reload
```

Common local settings:

```bash
export AI4MATH_DATABASE_URL="sqlite:///./ai4math.db"
export AI4MATH_LEAN_PROJECT_DIR="$HOME/ai4math-lean-project"
export AI4MATH_LEAN_TIMEOUT_SECONDS="180"
```

Real Lean checks need a prepared Lake project with `lean-toolchain`,
`lake-manifest.json`, and `lakefile.toml` or `lakefile.lean`. On WSL, keep the
Lean project and `.lake` cache on the Linux filesystem, not under `/mnt/c` or
`/mnt/d`. VPS/container Lean setup and import-strategy details live in
`docs/lean-runtime-architecture.md` and `docs/vps-deployment.md`.

## Run The Frontend

Start the backend first, then:

```bash
cd frontend
npm install
npm run dev
```

Open the Vite URL, normally `http://127.0.0.1:5173`. The local workbench calls
the backend API and never receives provider keys.

For a public website build where users only enter a math problem:

```bash
cd frontend
VITE_AI4MATH_PUBLIC_MODE=true npm run build
```

Public mode hides product API key controls. The backend must keep
`OPENAI_API_KEY` server-side, use `AI4MATH_REQUIRE_API_KEY=false`, and enable
rate limiting.

## API Flow

Submit:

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

Poll:

```bash
curl -s http://127.0.0.1:8000/formalize/<task_id>
```

Async task polling should continue while status is `PENDING`, `RUNNING`, or an
active pipeline stage, and stop at `HUMAN_REVIEW`, `HUMAN_ACCEPTED`, or
`REJECTED`.

Review acceptance is the only trusted write:

```bash
curl -s http://127.0.0.1:8000/review/<candidate_id>/accept \
  -H 'Content-Type: application/json' \
  -d '{"accepted_by": "reviewer-id", "notes": "Matches the intended statement."}'
```

For controlled deployments, include `X-AI4Math-API-Key`; these product keys are
AI4Math access keys, not OpenAI keys.

## Real Provider Setup

Use the mock provider for tests and offline development. To opt in to a
server-side OpenAI or OpenAI-compatible provider:

```bash
export AI4MATH_LLM_PROVIDER=openai
export OPENAI_API_KEY="<server-side-provider-key>"
export AI4MATH_OPENAI_MODEL="gpt-5.5"
# Required for OpenAI-compatible gateways:
# export AI4MATH_OPENAI_BASE_URL="https://gateway.example/v1"
export AI4MATH_LLM_TEMPERATURE="0"
export AI4MATH_LLM_TIMEOUT_SECONDS="60"
```

Provider-key details and smoke guidance are in
`docs/server-side-openai-key.md`. Do not commit `.env.local`, `.env.production`,
or any real key.

## Normalize Behavior

The base normalizer is intentionally compact and produces legacy normalized
intent plus `semantic_ir`. Domain-specific expanded IR is not global. The
normalization policy calls `normalizer_probability` only for clear probability,
stochastic process, random-walk, Polya, Markov, recurrence, transience, or
almost-sure signals.

Relevant retry controls:

```bash
AI4MATH_NORMALIZER_PROVIDER_RETRIES=0
AI4MATH_NORMALIZER_BAD_RESPONSE_RETRIES=1
AI4MATH_NORMALIZER_PROBABILITY_PROVIDER_RETRIES=0
AI4MATH_NORMALIZER_PROBABILITY_BAD_RESPONSE_RETRIES=0
```

Normalize timing and `llm_calls` metadata record prompt name/version, provider,
model, input/rendered prompt sizes, retry counts, policy decision, enrichment
status, and precise timeout/schema/parse error types.

## Validation And Retrieval

Validation includes deterministic Lean hard gates, hidden-assumption checks,
semantic diagnostics, backtranslation/critic scoring, issue taxonomy, and
reviewer-facing reports. Lean type-checking is necessary but not sufficient.

Retrieval prioritizes human-accepted `accepted_formalizations`. Optional Loogle
retrieval is disabled by default and is evidence only; it does not create trust
and it does not replace semantic validation or human review.

## Benchmarks And Offline Demo

Offline benchmark runs use mock/fake dependencies by default:

```bash
.venv/bin/python -m benchmarks.runner \
  --dataset benchmarks/datasets/number_theory_smoke.jsonl
```

Generated reports go under `benchmarks/reports/` and are ignored by git. See
`benchmarks/README.md` and `docs/offline-demo-runbook.md`.

## Deployment Docs

- `docs/vps-deployment.md`: primary Docker Compose runbook for the verified
  single-Ubuntu-VPS deployment.
- `docs/ops-runbook.md`: routine health, backup, logs, restore outline, and
  non-live ingress checks.
- `docs/product-deployment-safety.md`: public/controlled access modes, product
  keys, rate limiting, logging, and redaction.
- `docs/single-machine-deployment.md`: local single-host/manual runbook when
  not using the VPS Compose path.
- `.env.production.example`: safe placeholder template; never print or commit
  the real `.env.production`.

## Example Lean Shape

For the odd-sum smoke case, the preferred parser-stable candidate shape is:

```lean
import Mathlib

set_option autoImplicit false

theorem sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
```

The statement must still pass Lean and semantic validation, and it must be
accepted by a human before becoming trusted retrieval context.
