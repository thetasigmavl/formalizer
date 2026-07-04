# Product Deployment Safety

AI4Math protects server-side provider credentials with backend-owned keys,
public/controlled access modes, request rate limiting, queue capacity guards,
and redacted logs. It does not add accounts, billing, OAuth, Redis-backed
formalize queues, or distributed formalize workers.

## Key Model

- End users do not provide `OPENAI_API_KEY`.
- The deployed backend owns `OPENAI_API_KEY` as a server-side secret.
- Public website users can submit problems without a product API key when
  `AI4MATH_REQUIRE_API_KEY=false`.
- Controlled/internal users call the AI4Math backend with a product API key in:

```text
X-AI4Math-API-Key: replace-with-product-api-key
```

Product API keys are configured with `AI4MATH_API_KEYS` only for controlled
mode. They are separate from the OpenAI key and must not be logged, stored in
database rows, written to reports, returned in responses, or committed to git.

## Public Website Mode

Use this mode when the frontend is a public website and users should only enter
a math problem:

```bash
export AI4MATH_REQUIRE_API_KEY=false
export AI4MATH_API_KEYS=""
export AI4MATH_RATE_LIMIT_ENABLED=true
export AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE=30
export AI4MATH_RATE_LIMIT_BURST=30
```

The frontend should be built with:

```bash
VITE_AI4MATH_PUBLIC_MODE=true npm run build
```

In public frontend mode, the product API key input is hidden and the browser
does not read, store, or send `X-AI4Math-API-Key`. `OPENAI_API_KEY` remains
only in the backend/server-side environment. Do not put `OPENAI_API_KEY`,
`AI4MATH_API_KEYS`, or any provider key in frontend env variables.

Public mode must be paired with rate limiting, HTTPS, a reverse proxy or
gateway, backups, and monitoring before real user exposure.

The verified VPS public website smoke used this model at
`https://leanformalizer.com`: the browser only accepted a math problem, no
product key field was shown, no `X-AI4Math-API-Key` header was sent, and the
backend kept the provider key in the server-side environment. The full path
reached `HUMAN_REVIEW` with `HIGH_CONFIDENCE`, score about `0.992`, Lean
`PASS_WITH_SORRY`, and no pipeline errors. This does not change the trust
boundary: the candidate still requires human review before it can enter trusted
storage.

Provider quota errors such as `429 DAILY_LIMIT_EXCEEDED` or
`USAGE_LIMIT_EXCEEDED` are operational/provider failures. They should be
reported separately from Lean validation and must not be classified as Lean
pass/fail results.

## Controlled/Internal Mode

Use this mode when every caller should provide an AI4Math product API key:

```bash
export AI4MATH_REQUIRE_API_KEY=true
export AI4MATH_API_KEYS="replace-with-product-api-key,replace-with-second-product-api-key"
export AI4MATH_RATE_LIMIT_ENABLED=true
export AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE=30
export AI4MATH_RATE_LIMIT_BURST=30
```

Defaults keep local development behavior unchanged:

- `AI4MATH_REQUIRE_API_KEY=false`
- `AI4MATH_API_KEYS` empty
- `AI4MATH_RATE_LIMIT_ENABLED=false`
- `AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE=30`
- `AI4MATH_RATE_LIMIT_BURST=30`

If `AI4MATH_REQUIRE_API_KEY=true` and `AI4MATH_API_KEYS` is empty, startup
configuration raises `ConfigurationError`.

## Protected Endpoints

When product API key enforcement is enabled, these endpoints require
`X-AI4Math-API-Key`:

```text
POST /formalize
GET  /formalize/{task_id}
GET  /candidates/{candidate_id}
POST /review/{candidate_id}/accept
POST /review/{candidate_id}/reject
```

Missing or invalid product API keys return `401` with a generic error. The
response does not say which key failed and does not echo submitted keys.

When `AI4MATH_REQUIRE_API_KEY=false`, these endpoints do not require a product
API key. Public frontend mode hides human review controls, but the backend API
authorization setting applies to all protected endpoints. Use deployment
routing or a controlled operator deployment if public review access should be
separated.

For public website deployments, do not proxy `/review/` to the public internet
unless a future protected admin/operator entry point is added. Hiding controls
in the frontend is not an authorization boundary.

`GET /health` remains public and returns:

```json
{"status":"ok"}
```

It does not return `OPENAI_API_KEY`, `AI4MATH_API_KEYS`, or provider endpoint
values.

## Rate Limiting

`AI4MATH_RATE_LIMIT_ENABLED=true` enables a single-process in-memory token
bucket limiter by default:

- If product API auth is enabled, the bucket identity is a SHA-256 digest of
  the product API key.
- If product API auth is disabled, the bucket identity is a SHA-256 digest of
  the client host/IP.
- Over-limit requests return `429` and include `Retry-After` when available.

The backend is selected by:

```bash
export AI4MATH_RATE_LIMIT_BACKEND=memory
```

`memory` is the default and preserves local behavior. It is not shared across
Uvicorn workers, containers, or hosts.

P4C adds an optional Redis request-rate-limit backend for future multi-process
deployments:

```bash
export AI4MATH_RATE_LIMIT_BACKEND=redis
export AI4MATH_REDIS_URL=redis://redis:6379/0
export AI4MATH_RATE_LIMIT_KEY_PREFIX=ai4math:rate-limit
```

The Redis URL above is a placeholder shape only. Store real Redis credentials
only in deployment-managed secrets. If `AI4MATH_RATE_LIMIT_BACKEND=redis` is
set, `AI4MATH_REDIS_URL` is required at startup. Redis backend failures fail
closed: protected endpoints return `503` and the downstream handler is not
called. The backend does not silently fall back to memory because that would
weaken distributed production rate limiting.

Redis keys are built from `AI4MATH_RATE_LIMIT_KEY_PREFIX` plus a digest of the
already-digested limiter identity. Redis values are numeric token-bucket
fields. Raw product API keys, raw client host/IP values, and request bodies
must not be stored in Redis, logs, responses, validation reports, or database
rows.

Authentication failures return `401` before rate limiting and do not consume a
token. `/health` is public and is not rate limited. The limiter does not trust
`X-Forwarded-For` by default; if a deployment needs proxy-aware client
addresses, configure the reverse proxy and ASGI server explicitly instead of
letting arbitrary request headers select limiter identity.

Public mode must keep rate limiting enabled. It should also have a reverse
proxy or gateway level request-size and concurrency policy before broad
exposure, because each allowed `/formalize` request can spend LLM budget and
run a long Lean check.

`POST /formalize` is async by default and enqueues durable DB-backed work.
Queue overflow returns `503` before LLM or Lean work starts. This protects the
backend from unbounded concurrent formalization but does not replace rate
limiting or reverse-proxy ingress controls.

## Logging And Redaction

P4D adds request correlation and structured application logs for backend
observability. Each request gets an `X-Request-ID` response header. Safe
caller-supplied request ids are preserved; missing, overlong, or unsafe values
are replaced. Request lifecycle logs include method, path without query
string, status code, duration, and request id.

Default deployment logging is JSON-line structured output suitable for
stdout/container log collection:

```bash
export AI4MATH_LOG_LEVEL=INFO
export AI4MATH_STRUCTURED_LOGS=true
export AI4MATH_LOG_INCLUDE_INPUT_PREVIEW=false
```

The shared redaction helper removes or masks provider keys,
`AI4MATH_API_KEYS`, `X-AI4Math-API-Key`, `Authorization`, cookies, Redis URL
passwords, and obvious token/key/password/secret fields before structured
details are emitted. Raw product keys must not appear in Redis keys or values,
logs, responses, validation reports, or database rows.

Full user problems, canonical English, prompts, provider responses, and Lean
code are not logged by default. If an operator explicitly sets
`AI4MATH_LOG_INCLUDE_INPUT_PREVIEW=true`, only a short redacted preview is
allowed. This option is for controlled troubleshooting; it should stay off for
normal product traffic.

P4D does not add a public admin/debug endpoint, alerts, offsite backups,
metrics dashboards, tracing backends, PostgreSQL production migration, Redis
VPS deployment, Redis formalize queues, or distributed workers.

## P4E Deployment Preflight

P4E adds an offline repository preflight for deployment readiness:

```bash
bash deploy/p4_preflight.example.sh
```

The preflight checks local Python/import wiring, memory rate-limit wiring,
structured-log redaction, and a temporary SQLite Alembic `upgrade head` smoke.
It does not read `.env.local`, does not read or create `.env.production`, does
not print secret values, does not call live providers or Loogle, does not call
live `/formalize`, and does not run Lean/Lake/Mathlib. It is an operator-run
check only and must not become a production startup dependency.

Recommended future VPS update order is: confirm an existing VPS backup is
available, pull code, install dependencies, run Alembic `upgrade head` first
when using PostgreSQL, restart services, run `/health` plus non-live smoke,
and inspect structured logs/request ids. Rollback is to return to the previous
git commit, restart services, and restore the previously confirmed DB backup
only if needed. P4E does not mean the VPS has already been updated.

## P4G Operator Diagnostics

P4G adds a local, operator-only diagnostics helper:

```bash
bash deploy/operator_diagnostics.example.sh
```

It is not a public admin, debug, or metrics endpoint, and it must not be
proxied to users. It prints a redacted JSON summary for DB/Alembic status,
DB connectivity/schema smoke, formalize queue summary and stale jobs,
rate-limit configuration state, observability configuration state, and
redaction sanity. Stale queue jobs are warnings by default; operators can pass
`--fail-on-stale` when they want that condition to fail a scripted check.

The helper does not read `.env.local`, does not read or create
`.env.production`, does not print raw secrets or full DB URLs, does not call
live providers, Loogle, public `/formalize`, Lean, Lake, or Mathlib, and does
not change `/health` semantics. `/health` remains the lightweight public
`{"status":"ok"}` route and should not become a diagnostics endpoint.

Optional SQLite backup restore-readiness verification runs only when an
operator passes `--sqlite-backup /explicit/path.sqlite3`. It copies that file
to a temporary directory, checks SQLite integrity and schema/Alembic state on
the copy, and never overwrites the active database. This does not replace the
existing VPS backup baseline or backup cron; it only verifies that a selected
backup file is readable enough for a future restore rehearsal. P4G does not
mean the VPS has already been updated.

## Reverse Proxy And HTTPS

For a public VPS, bind the Compose backend and frontend ports to localhost:

```bash
AI4MATH_API_HOST_BIND=127.0.0.1
AI4MATH_API_HOST_PORT=8000
AI4MATH_FRONTEND_HOST_BIND=127.0.0.1
AI4MATH_FRONTEND_HOST_PORT=8080
```

Expose only the host reverse proxy publicly on ports `80` and `443`. The
public proxy should serve the frontend and proxy only the intended public API
routes, such as `/health`, `/formalize`, and `/candidates/`, to
`http://127.0.0.1:8000`.

P2D.1 replaces the long blocking `POST /formalize` pattern with a fast enqueue
response and frontend polling through `GET /formalize/{task_id}`. Exact
`POST /formalize` still has request-size, rate-limit, and queue-capacity
guards, but it no longer needs to hold the public HTTP request open while Lean
runs. Queue overflow returns `503` with `Retry-After: 30` before any LLM or
Lean work starts. `/health` remains fast and independent of the queue and Lean
runtime. Do not treat proxy timeout, Lean `TIMEOUT`, or Lean `SYNTAX_ERROR` as
a successful check.

Use HTTPS before transmitting controlled-mode product API keys from a browser.
For pure public mode, HTTPS is still required before real public exposure to
protect user-submitted problem text and reduce downgrade or injection risk.

## Deployment Notes

- Store both `OPENAI_API_KEY` and `AI4MATH_API_KEYS` in deployment-managed
  secrets, not in the repository, when controlled mode uses product keys.
- In public mode, `AI4MATH_API_KEYS` may be empty, but `OPENAI_API_KEY` still
  must be a backend-only secret.
- Public mode users submit only math problems. They must not be asked for an
  OpenAI key, OpenAI-compatible provider key, or AI4Math product key.
- Keep backend port `8000` and frontend port `8080` bound to `127.0.0.1`; send
  public traffic through the reverse proxy.
- Do not expose `/review/` publicly without an admin/operator protection layer.
- P2D.1 exact `POST /formalize` is a fast enqueue route, while
  `GET /formalize/{task_id}` is the polling/result route. Long reverse-proxy
  timeouts are no longer the primary availability protection for public POST
  requests, though downstream worker runtime still depends on Lean/Mathlib.
- Do not use `.env.local` for production. `.env.local` is a local developer
  convenience and must not be read, printed, summarized, or committed by
  automation.
- Keep `AI4MATH_LLM_PROVIDER=mock` for offline demos and tests.
- Keep external retrieval disabled unless deliberately testing it.
- Productization does not implement proof generation, OAuth, billing,
  Redis formalize queues, Celery/RQ-style distributed workers, or live
  provider smoke tests.
