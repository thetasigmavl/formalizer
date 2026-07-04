# VPS Deployment Runbook

This runbook documents AI4Math for a single Ubuntu VPS deployment using Docker
Compose. It deploys the current single-host product shape: FastAPI backend, static
frontend container, SQLite persistence, a mounted Lean/Lake/Mathlib project
and cache, server-side LLM provider credentials, public rate limiting, and
optional AI4Math product API key auth for controlled/internal deployments.

Do not paste real secrets into this file, commit secret files, read SSH private
keys in automation, or run additional live OpenAI or Loogle smoke tests unless
an operator deliberately chooses to do so.

## Verified Public HTTPS Domain Smoke

The public website deployment has been live-smoked at:

```text
public site:  https://leanformalizer.com
API base URL: https://leanformalizer.com
```

Verified DNS shape:

```text
leanformalizer.com     A      209.97.170.158
www.leanformalizer.com CNAME  leanformalizer.com
```

HTTPS is terminated by host Nginx using Let's Encrypt / certbot, and
`certbot renew --dry-run` succeeded.

P1A public ingress abuse/cost protection is installed and verified on the VPS.
Nginx config was backed up before the change, `nginx -t` passed, and Nginx
reload succeeded.

Public mode worked as intended: users enter only a math problem and do not
enter product keys or provider keys. The browser frontend showed Backend
Online and API base URL `https://leanformalizer.com`.

Verified non-live HTTPS checks:

- `https://leanformalizer.com/health` returned `200 {"status":"ok"}`.
- `https://leanformalizer.com/` returned the frontend HTML.
- A fake `/candidates/<id>` reached FastAPI and returned JSON `404`.
- `/review/...` returned Nginx `404`, as intended for public mode.

No live `/formalize` smoke was run during the P1A ingress guard install.

The full live smoke
`public website -> OpenAI-compatible provider -> Lean -> validation` returned
`HUMAN_REVIEW`, `HIGH_CONFIDENCE`, score about `0.992`, Lean
`PASS_WITH_SORRY`, and no pipeline errors.

P2D.1/P2D.2 live verification is also complete on this public VPS. The async
formalize queue is deployed, and the frontend polling fix is
deployed and passed browser live smoke. After a user submitted public
`/formalize`, the frontend first showed an in-progress task and continued
polling `GET /formalize/{task_id}` until the same task automatically updated
to `status=HUMAN_REVIEW`, `validation=HIGH_CONFIDENCE`, `score=0.992`,
`lean=PASS_WITH_SORRY`, and `errors=No pipeline errors`.

Recorded timing diagnostics:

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

This confirms the async queue and polling fix the long-request browser UX and
504 risk. It does not solve Lean latency: the remaining bottleneck is still
per-request Lean/Mathlib runtime, specifically Lean check taking about 490
seconds. P2C.5 has now verified a direct checker-only narrow-import result for
`case=init_true`: `generated_with_mathlib_fallback` returned
`PASS_WITH_SORRY` in `9.966s`, while `mathlib` returned `PASS_WITH_SORRY` in
`440.143s`, with `fallback_runs=0`. This shows narrow imports are promising,
but it is not a public `/formalize` latency result. A later operator benchmark
also measured a complex generated-import `Finset` example at about 25 seconds
versus about 526 seconds with full `Mathlib`, so production now recommends
`AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback`. This still
runs Lean, accepts only `PASS_WITH_SORRY`, tries conservative narrow-import
inference when a candidate still starts with `import Mathlib`, and falls back to
full Mathlib on any generated-import failure. Roll back with
`AI4MATH_LEAN_IMPORT_STRATEGY=mathlib`. Native warm Lean worker/server work
remains later if imports are not enough.

This does not expand scope. The system generates theorem statements with
`by sorry`; it does not generate proofs. Lean `TIMEOUT`, `SYNTAX_ERROR`, and
other checker failures remain failed hard gates, and only human review can
write trusted formalizations.

Operational note: an earlier HTTPS live attempt reached the deployment but
failed with provider quota errors such as `429 DAILY_LIMIT_EXCEEDED` /
`USAGE_LIMIT_EXCEEDED`. Treat provider quota exhaustion as an operational
provider-budget failure, not as a DNS, HTTPS, Nginx, backend, or Lean
deployment failure.

## Scope

Included:

- one Ubuntu VPS
- Docker Compose backend and frontend containers
- SQLite persistence on the VPS filesystem
- Lean project/cache on the VPS Linux filesystem
- static frontend serving through the frontend nginx container
- public website mode where users do not enter product API keys
- controlled/internal mode with product API key authentication
- host Nginx reverse proxy for public HTTP/HTTPS
- installed local operations baseline on the public VPS: SQLite backup
  cron with 14-day local retention, non-mutating `/health` monitor cron,
  Docker `json-file` log limits, and Nginx logrotate dry-run/debug check
- installed P1A host Nginx ingress abuse/cost guard for public `/formalize`
- P4B database-backed async formalize queue v0 with max concurrency 2,
  bounded overflow rejection, queued-job recovery, and expired-lease reclaim
- P4C optional Redis-backed request rate limiting in the application code,
  with memory backend still the default for the current VPS runbook
- P4D structured application logging, request correlation, error taxonomy
  fields, and redaction helpers in the application code
- P4E offline deployment-readiness preflight and operational closeout helpers
  for checking repository wiring before a future VPS update
- P4F formalize queue lease heartbeat, owner-guarded queue lifecycle updates,
  and an internal dry-run-first stale recovery helper
- P4G operator-only diagnostics and explicit SQLite backup restore-readiness
  verification helper

Deferred:

- switching the public VPS from SQLite to PostgreSQL
- production Redis deployment and provider key rotation/load balancing
- pgvector and embedding retrieval
- proof generation
- live Loogle enablement
- offsite backups, alerts, metrics dashboards, tracing backends, and
  production log aggregation rollout
- protected admin/operator review UI before exposing review actions publicly
- Redis-backed formalize queues, Celery/RQ-style distributed workers, and
  multi-machine queue coordination

P4B note: the repository now has an Alembic/PostgreSQL-ready migration
foundation plus a durable DB-backed `/formalize` queue table. This runbook
still describes the current SQLite VPS deployment; P4B does not require a real
VPS switch to PostgreSQL. PostgreSQL deployments must run Alembic before
application traffic.

P4E note: the repository now includes an offline deployment-readiness
preflight at `deploy/p4_preflight.example.sh`. P4E is repository closeout only:
it does not read `.env.local`, does not read or create `.env.production`, does
not contact live providers, does not call Loogle or public `/formalize`, and
does not run Lean/Lake/Mathlib. It does not mean the VPS has already been
updated, migrated, restarted, or live-smoked.

P4F note: the DB-backed formalize queue now refreshes running leases with
`AI4MATH_FORMALIZE_QUEUE_LEASE_HEARTBEAT_SECONDS`, defaulting to the smaller of
60 seconds and one third of `AI4MATH_FORMALIZE_QUEUE_LEASE_SECONDS`. Completion,
failure, and heartbeat refresh are owner-guarded by `locked_by`. The internal
operator helper is available as:

```bash
python -m app.core.formalize_queue_admin summary
python -m app.core.formalize_queue_admin recover-stale
python -m app.core.formalize_queue_admin recover-stale --apply
python -m app.core.formalize_queue_admin recover-running --task-id <task-id>
python -m app.core.formalize_queue_admin recover-running --task-id <task-id> --apply
```

`recover-stale` and `recover-running` are dry-run unless `--apply` is passed.
This helper is not a public HTTP endpoint and does not implement Redis
formalize queues, Celery/RQ-style workers, proof generation, repair loops, or
trusted writes.

P4G note: the repository now includes operator-only diagnostics:

```bash
bash deploy/operator_diagnostics.example.sh
bash deploy/operator_diagnostics.example.sh --database-url sqlite:////path/to/ai4math.db
bash deploy/operator_diagnostics.example.sh --sqlite-backup /path/to/backup.sqlite3
bash deploy/operator_diagnostics.example.sh --fail-on-stale
```

The default wrapper path uses a temporary Alembic SQLite database when no
database target is explicitly supplied, so the helper can be smoke-tested
without mutating the current local/VPS database. With `--database-url` or an
operator-provided `AI4MATH_DATABASE_URL`, diagnostics connect read-only to the
configured database and report safe JSON summaries: database kind, Alembic
heads/current, DB schema/connectivity, queue summary and stale count,
rate-limit configuration state, observability configuration state, and
redaction sanity. Full DB URLs, API keys, product keys, Redis URLs, provider
responses, prompts, and problem text are not printed.

Optional SQLite restore-readiness verification only runs for an explicit
`--sqlite-backup` path. It copies that file to a temporary directory, runs
SQLite integrity and schema/Alembic checks on the copy, and does not restore or
overwrite the active database. The VPS backup baseline remains responsible for
creating backups; P4G only verifies that a chosen backup is readable and fit
for a future restore rehearsal. P4G does not mean the VPS has already been
updated, migrated, restarted, or live-smoked, and it is not a public metrics,
admin, or debug endpoint.

## Future PostgreSQL Migration Path

Before any future PostgreSQL deployment, an operator should provision a
PostgreSQL database outside git-managed secret files, set
`AI4MATH_DATABASE_URL` to a `postgresql+psycopg://...` URL in the deployment
environment, and run:

```bash
AI4MATH_DATABASE_URL=postgresql+psycopg://user:password@host:5432/dbname \
  .venv/bin/alembic -c alembic.ini upgrade head
```

Then verify:

```bash
AI4MATH_DATABASE_URL=postgresql+psycopg://user:password@host:5432/dbname \
  .venv/bin/alembic -c alembic.ini current
```

The URL above is a placeholder shape only. Do not paste real credentials into
this file, terminal transcripts, issues, or chat. Application startup no
longer relies on runtime `create_all()` for PostgreSQL-like databases; the
schema must exist through Alembic before production traffic starts. The
existing SQLite compatibility migration remains only for local/VPS SQLite
files.

## P4E Offline Preflight And Update Order

Before updating the VPS with a newer repository revision, run the local
preflight from a clean checkout or from the deployment checkout after pulling:

```bash
bash deploy/p4_preflight.example.sh
```

Optional targeted migration smoke:

```bash
bash deploy/p4_preflight.example.sh --run-targeted-unittest
```

The preflight is intentionally offline. It checks Python availability, imports
for FastAPI/config/DB session/Alembic/queue/rate-limit/observability, a
temporary SQLite Alembic `upgrade head` smoke, and Alembic current/head
resolution. It does not read `.env.local`, does not read or create
`.env.production`, does not print secret values, does not call OpenAI or other
live providers, does not call Loogle, does not call live `/formalize`, and
does not run Lean/Lake/Mathlib. It is not part of application startup and must
not become a production boot dependency.

Recommended order for a real future VPS code update:

1. Confirm an existing VPS backup is available before changing code or schema.
2. Pull the target git revision on the VPS.
3. Install Python/frontend/container dependencies for that revision.
4. If the deployment uses PostgreSQL, run Alembic `upgrade head` before
   serving production traffic.
5. Restart the backend/frontend services.
6. Run `/health` and non-live smoke checks such as `deploy/smoke_vps.example.sh`;
   do not use live `/formalize` as an uptime or routine deployment check.
7. Inspect structured logs for request ids, startup errors, queue events, and
   redacted rate-limit/provider diagnostics.

Rollback for a bad code update:

1. Return the working tree or deployment checkout to the previous git commit.
2. Restart services from that previous commit.
3. If a schema/data problem requires it, restore from the previously confirmed
   DB backup according to the operator's existing backup procedure.

## Prerequisites

- Ubuntu VPS with SSH access managed by the operator.
- Docker Engine and the Docker Compose plugin installed.
- Git installed.
- Optional domain pointed at the VPS.
- Firewall configured before public exposure.

Recommended firewall posture:

```bash
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
```

Keep backend and frontend container ports bound to `127.0.0.1` by default.
Do not expose ports `8000` or `8080` publicly unless this is a deliberate
temporary staging choice with product API auth and firewall rules in place.

## Directory Layout

Use `/opt/ai4math` for application code and runtime state:

```text
/opt/ai4math/app/             parent directory for application checkouts
/opt/ai4math/app/ai4math/     checked-out repository and Compose project root
/opt/ai4math/data/            SQLite database bind mount
/opt/ai4math/lean-project/    Lean/Lake/Mathlib project and .lake cache
/opt/ai4math/secrets/         operator-managed secret material, not git
/opt/ai4math/backups/         SQLite backups
```

Create directories:

```bash
sudo mkdir -p /opt/ai4math/app \
  /opt/ai4math/data \
  /opt/ai4math/lean-project \
  /opt/ai4math/secrets \
  /opt/ai4math/backups
sudo chown -R "$USER:$USER" /opt/ai4math
chmod 700 /opt/ai4math/secrets
```

## Clone Or Update

First install:

```bash
git clone <repo-url> /opt/ai4math/app/ai4math
cd /opt/ai4math/app/ai4math
```

Update an existing checkout:

```bash
cd /opt/ai4math/app/ai4math
git pull --ff-only
```

`/opt/ai4math/app` is only the parent directory. Run repository commands and
Docker Compose from `/opt/ai4math/app/ai4math`, where
`docker-compose.example.yml` lives.

Keep runtime state outside git. The directories under `/opt/ai4math/data`,
`/opt/ai4math/lean-project`, `/opt/ai4math/secrets`, and
`/opt/ai4math/backups` are operator-managed.

## Production Env File

Create the deployment env file from the checked-in placeholder template:

```bash
cd /opt/ai4math/app/ai4math
cp .env.production.example .env.production
chmod 600 .env.production
```

Edit `.env.production` on the VPS only. Do not commit it, print it, paste it
into chat, or copy it into frontend assets.

Required current values:

```dotenv
AI4MATH_LLM_PROVIDER=openai
OPENAI_API_KEY=replace-with-server-side-provider-key
AI4MATH_OPENAI_BASE_URL=https://provider.example/v1
AI4MATH_OPENAI_MODEL=gpt-5.5
AI4MATH_FORMALIZER_MODEL=
AI4MATH_FORMALIZER_FALLBACK_MODELS=
AI4MATH_FORMALIZER_MAX_TOKENS=1024
AI4MATH_LLM_BAD_RESPONSE_RETRIES=1

AI4MATH_REQUIRE_API_KEY=false
AI4MATH_API_KEYS=
AI4MATH_RATE_LIMIT_ENABLED=true
AI4MATH_RATE_LIMIT_BACKEND=memory
AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE=30
AI4MATH_RATE_LIMIT_BURST=30
AI4MATH_ASYNC_FORMALIZE_ENABLED=true
AI4MATH_FORMALIZE_MAX_CONCURRENT=2
AI4MATH_FORMALIZE_QUEUE_MAX_SIZE=2
AI4MATH_FORMALIZE_QUEUE_LEASE_SECONDS=1200
AI4MATH_FORMALIZE_QUEUE_POLL_SECONDS=1.0

AI4MATH_LOG_LEVEL=INFO
AI4MATH_STRUCTURED_LOGS=true
AI4MATH_LOG_INCLUDE_INPUT_PREVIEW=false

AI4MATH_DATABASE_URL=sqlite:////data/ai4math.db
AI4MATH_LEAN_PROJECT_DIR=/lean-project
AI4MATH_LEAN_TIMEOUT_SECONDS=600
AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback
AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false

VITE_AI4MATH_PUBLIC_MODE=true
VITE_AI4MATH_API_BASE_URL=
```

`OPENAI_API_KEY` is the backend/server-side LLM provider key. It belongs only
in the backend container environment. Browsers and API users never receive it.

`AI4MATH_FORMALIZER_MODEL` and
`AI4MATH_FORMALIZER_FALLBACK_MODELS` are formalizer-only. Populate them only
with models verified on the same provider/base URL. They do not increase
global timeouts or retries and do not affect canonicalizer, repair, critic,
Lean checking, semantic validation, or human review gates.

Public website mode uses `AI4MATH_REQUIRE_API_KEY=false` plus rate limiting.
Users only enter math problems; the frontend does not read, store, or send
`X-AI4Math-API-Key`.

Future multi-worker deployments may switch request rate limiting to Redis:

```dotenv
AI4MATH_RATE_LIMIT_ENABLED=true
AI4MATH_RATE_LIMIT_BACKEND=redis
AI4MATH_REDIS_URL=redis://redis:6379/0
AI4MATH_RATE_LIMIT_KEY_PREFIX=ai4math:rate-limit
```

The Redis URL is a placeholder shape only. Put real credentials only in
deployment-managed secrets. This repository change does not update the current
VPS, provision Redis, move `/formalize` jobs to Redis, or add distributed
workers. If Redis rate limiting is enabled and Redis is unavailable, protected
API endpoints fail closed with `503` instead of falling back to memory.

For controlled/internal mode, set `AI4MATH_REQUIRE_API_KEY=true`, provide
`AI4MATH_API_KEYS`, and build with `VITE_AI4MATH_PUBLIC_MODE=false`.
`AI4MATH_API_KEYS` are product keys, not OpenAI keys.

`AI4MATH_OPENAI_BASE_URL` is required for OpenAI-compatible gateways. Leave it
empty only when intentionally using the official default OpenAI endpoint.

The SQLite and Lean paths above are container paths. The host paths are passed
to Compose through `AI4MATH_DATA_DIR` and `AI4MATH_LEAN_PROJECT_HOST_DIR` in
the startup command. The `VITE_*` values are public frontend build options,
never provider keys.

Pass these runtime values explicitly when using Compose on the VPS:

```bash
AI4MATH_DATA_DIR=/opt/ai4math/data
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project
AI4MATH_API_HOST_BIND=127.0.0.1
AI4MATH_API_HOST_PORT=8000
AI4MATH_FRONTEND_HOST_BIND=127.0.0.1
AI4MATH_FRONTEND_HOST_PORT=8080
```

`AI4MATH_LEAN_TIMEOUT_SECONDS=600` is the current VPS baseline. On the
verified 2 vCPU / 4 GB / 80 GB SSD VPS, direct `import Mathlib` smoke runs
took about 488, 448, and 422 seconds even with the Mathlib cache present.

## Lean Project And Cache

Prepare the Lean project on the VPS Linux filesystem. The backend image
contains an elan-managed Lean/Lake launcher, so the preparation can run through
the API container instead of installing Lean on the host.

Copy the checked-in Lake project template:

```bash
cd /opt/ai4math/app/ai4math
cp -a app/lean/project/. /opt/ai4math/lean-project/
```

Fetch dependencies and Mathlib cache artifacts:

```bash
cd /opt/ai4math/app/ai4math
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose --env-file .env.production -f docker-compose.example.yml \
  run --rm ai4math-api sh -c 'cd /lean-project && lake update && lake exe cache get'
```

If cache artifacts are unavailable for the pinned revision, use `lake build`
and expect it to take longer:

```bash
cd /opt/ai4math/app/ai4math
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose --env-file .env.production -f docker-compose.example.yml \
  run --rm ai4math-api sh -c 'cd /lean-project && lake build'
```

Use `sh -c` or `bash -c` for container diagnostics. Do not use `bash -lc`;
a login shell can reset `PATH` and hide the elan-managed Lake launcher.

Direct Lean smoke, run only after the project/cache is prepared:

```bash
cd /opt/ai4math/app/ai4math
cat > /opt/ai4math/lean-project/Candidate.lean <<'LEAN'
import Mathlib

set_option autoImplicit false

theorem ai4math_lean_smoke (n : Nat) : n = n := by
  rfl
LEAN

AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose --env-file .env.production -f docker-compose.example.yml \
  run --rm ai4math-api sh -c 'cd /lean-project && lake env lean Candidate.lean'

rm /opt/ai4math/lean-project/Candidate.lean
```

If this direct smoke times out or fails, fix the Lean project/cache first.
`TIMEOUT`, `SYNTAX_ERROR`, and other Lean failures remain failed hard gates.

Lean runtime and mount diagnostics:

```bash
cd /opt/ai4math/app/ai4math
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose --env-file .env.production -f docker-compose.example.yml \
  run --rm ai4math-api sh -c 'command -v lake'
```

Expected:

```text
/opt/elan/bin/lake
```

The `/lean-project` mount should point at `/opt/ai4math/lean-project` and
contain `lean-toolchain`, `lakefile.toml` or `lakefile.lean`,
`lake-manifest.json`, and a prepared `.lake` directory.

P2B runtime profiling found that the prepared cache was present:
`/lean-project/.lake` was about 7.0G,
`/lean-project/.lake/packages/mathlib/.lake/build` was about 6.1G, and the
`.olean` count was about 8240. Direct Lean smoke checks with no LLM and no
`/formalize` still took about 488, 448, and 422 seconds. Docker stats showed
active CPU and memory around 1.5G-2.6G out of 3.824GiB during Lean work.

Conclusion: public Lean-backed `/formalize` requests can still take about
8-9 minutes end to end on the verified small VPS, dominated by Lean/Mathlib
runtime cost, specifically per-request Lean process startup plus
`import Mathlib` loading/checking. It is not primarily DNS, HTTPS, Nginx,
frontend, LLM provider, product key, or missing Mathlib cache. Keep-warm or
preheat alone is unlikely to reduce latency to seconds. Preserve
`AI4MATH_LEAN_TIMEOUT_SECONDS=600` for the current small VPS baseline until a
faster checker/import mode is explicitly approved and rollback-tested.

P2C design now recommends a staged checker backend abstraction and future
optional checker worker/service. Production remains on the subprocess checker
until parity, timeout, memory, isolation, and rollback tests pass. If a future
`ai4math-lean-checker` service is added, bind it only to localhost or the
private Compose network, keep default concurrency at 1 on this small VPS until
profiling supports more, and preserve the current fallback to subprocess mode.

P2C.5 through P2C.9 provide an operator-run direct checker benchmark and
offline decision flow for the experimental generated-import strategy. The
benchmark compares
`AI4MATH_LEAN_IMPORT_STRATEGY=mathlib` with
`generated_with_mathlib_fallback` through controlled theorem-statement
snippets only. It does not call `/formalize`, LLM providers, Loogle, review
endpoints, or trusted-data write paths.

The Lean checker latency fast path is a separate command-path optimization.
For candidates that are conservatively Init-safe, such as a simple Nat
equality theorem, the subprocess checker can run direct `lean` with checked
`import Init` instead of `lake env lean`. This still runs Lean and still
requires `PASS_WITH_SORRY`; it does not bypass the sanitizer, semantic
validation, human review, or trusted writes. Mathlib/Std-specific or uncertain
statements stay on the normal Lake/Mathlib path. The default flags are:

```dotenv
AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED=true
AI4MATH_LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED=true
```

Disable the fast path for rollback with:

```dotenv
AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED=false
```

Run the small command-path benchmark inside the backend container only when an
operator explicitly wants Lean checker timing data. The default command is a
dry run and does not execute Lean/Lake:

```bash
cd /opt/ai4math/app/ai4math
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose --env-file .env.production -f docker-compose.example.yml \
  run --rm ai4math-api python -m app.lean.checker_path_benchmark
```

Run the real small benchmark with explicit opt-in:

```bash
cd /opt/ai4math/app/ai4math
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose --env-file .env.production -f docker-compose.example.yml \
  run --rm ai4math-api python -m app.lean.checker_path_benchmark \
    --run-real \
    --project-dir /lean-project \
    --timeout 120 \
    --output /data/lean-checker-path-small.json \
    --markdown-output /data/lean-checker-path-small.md
```

The default real small cases are:

```text
direct lean + import Init + Nat equality
lake env lean + import Init + Nat equality
lake env lean + import Std + Nat equality
```

Do not run the heavy Mathlib timing case as a routine check. It is excluded by
default and requires explicit opt-in:

```bash
python -m app.lean.checker_path_benchmark --run-real --include-mathlib-heavy
```

The checker-path report records command kind, imports, duration, exit status,
stdout/stderr previews, and classifications such as `PASS_WITH_SORRY`,
`TIMEOUT`, `SYNTAX_ERROR`, `NONZERO_EXIT`, `SKIPPED`, or `DRY_RUN`.

`deploy/benchmark_lean_import_strategy.example.sh` is a host-side wrapper that
must be run from the VPS repository root. It is not copied into the API Docker
image; the wrapper starts the API container and runs
`python -m app.lean.direct_benchmark` inside that container.

Run it only for an operator-approved latency investigation:

```bash
cd /opt/ai4math/app/ai4math
bash deploy/benchmark_lean_import_strategy.example.sh
```

Optional overrides:

```bash
AI4MATH_P2C5_REPEATS=3 \
AI4MATH_P2C_CASE_GROUP=representative \
AI4MATH_P2C5_OUTPUT_PATH=/data/p2c8-lean-import-strategy.json \
bash deploy/benchmark_lean_import_strategy.example.sh
```

List available cases without running Lean:

```bash
bash deploy/benchmark_lean_import_strategy.example.sh --list-cases
# or:
AI4MATH_P2C5_LIST_CASES=1 \
bash deploy/benchmark_lean_import_strategy.example.sh
```

The P2C.7 corpus is closer to real generated theorem statements: Nat
arithmetic, `Finset.range` finite sums, Int arithmetic, List/function
statements, a likely fallback probe, and a safe-looking invalid generated
Mathlib module probe. The report records Lean classifications, elapsed
seconds, import attempts, fallback frequency, and case decisions:

```text
candidate_for_opt_in
fallback_required
not_ready
```

P2C.8 case groups:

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

Operator benchmark guidance: default group is `light`. Start there, and do not
run `heavy` or `all` as a routine check. Heavy Mathlib/fallback cases can take
many minutes per strategy. The P2C.8 helper prints planned run count, current
case, group, strategy, repeat index, start time, finish status, elapsed
seconds, and fallback use. Partial reports include completed runs plus
`completed`, `aborted`, `error_count`, `started_at`, `finished_at`,
`planned_runs`, and `completed_runs`.

The first verified VPS result used
`AI4MATH_P2C5_CASES=init_true`, `AI4MATH_P2C5_REPEATS=1`, and
`AI4MATH_P2C5_LEAN_TIMEOUT_SECONDS=900`; output was written to
`/data/p2c5-lean-import-strategy-20260607T052535Z.json`. It recorded
`total_runs=2`, `passed_runs=2`, `fallback_runs=0`, with
`generated_with_mathlib_fallback` averaging `9.966s` and `mathlib` averaging
`440.143s`; both returned `PASS_WITH_SORRY`.

This result is direct checker-only. Real generated candidates may still contain
`import Mathlib`; the checker can now attempt safe narrow-import inference for
those candidates, but only a real Lean `PASS_WITH_SORRY` from that attempt is
accepted. Only stable `PASS_WITH_SORRY`, low fallback frequency, and a
significant direct-checker speedup on realistic cases should justify a default
change for that case family. If a benchmark times out, fails, falls back
frequently, or
does not show a clear direct-checker latency benefit while preserving failure
semantics, use the rollback override:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
```

Partial P2C.7 representative VPS result:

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

This shows simple Nat/Init theorem statements can drop from roughly 400-436
seconds to roughly 4-10 seconds in the direct checker benchmark under safe
generated imports. It is not public `/formalize` end-to-end evidence.
`finset_odd_sum`, `generated_import_fallback_probe`, and other heavier or
closer-to-real cases did not complete in this result, so do not claim all
common formalize requests speed up. Later operator benchmarking of a complex
generated-import `Finset` example supported the current production
recommendation:
`AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback`, with
`mathlib` as the rollback override.

P2C.9 is now implemented as the offline decision gate over representative
direct-checker benchmark JSON reports. It can identify limited opt-in
candidates for human/operator approval, but it remains direct-checker
evidence, not a public `/formalize` latency benchmark or semantic correctness
proof. P2C.10 closes this runtime/import-strategy phase; the recommended next
phase is P3A Mathlib-grounded semantic validation.

P4B makes exact `POST /formalize` create a persisted task and insert a durable
queue job quickly, while clients poll `GET /formalize/{task_id}`. This does
not reduce Lean runtime cost by itself, but it stops a single long
formalization request from tying up the public HTTP request path and affecting
`/health`. The database is now the source of truth for queued/running jobs:
restart recovery handles `QUEUED` jobs immediately and `RUNNING` jobs after
their lease expires. P4C adds an optional Redis request-rate-limit backend, but
Redis-backed queues, distributed workers, and robust multi-machine queue
coordination are still deferred.

## Start Containers

Start or rebuild the containers:

```bash
cd /opt/ai4math/app/ai4math
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
AI4MATH_API_HOST_BIND=127.0.0.1 \
AI4MATH_API_HOST_PORT=8000 \
AI4MATH_FRONTEND_HOST_BIND=127.0.0.1 \
AI4MATH_FRONTEND_HOST_PORT=8080 \
docker compose --env-file .env.production -f docker-compose.example.yml \
  up -d --build
```

The `--env-file .env.production` option feeds Compose variable substitution.
The `AI4MATH_ENV_FILE=.env.production` prefix tells the service `env_file`
which file to inject into the backend container. Keep both for real starts.
Keep the explicit `127.0.0.1` binds so public traffic reaches the app through
the host reverse proxy, not directly through ports `8000` or `8080`.

If `Dockerfile.backend`, `frontend/Dockerfile`, dependency files, or frontend
build args change, rebuild the image with `--build` or `docker compose build`.
`--force-recreate` alone recreates containers from the existing image and does
not rebuild Docker images.

## Health Checks

Backend health:

```bash
curl -s http://127.0.0.1:8000/health
```

Expected:

```json
{"status":"ok"}
```

Frontend root:

```bash
curl -I http://127.0.0.1:8080/
```

Expected: HTTP `200`.

## Public Or Controlled Auth Check

Use a non-mutating endpoint so this check does not start a formalization, spend
LLM budget, or run Lean.

Public website mode should not require a key. The candidate id is
intentionally fake, so `404` means auth did not block the request:

```bash
curl -s -o /dev/null -w "%{http_code}\n" \
  http://127.0.0.1:8000/candidates/00000000-0000-0000-0000-000000000000
```

Expected in public mode: `404` or another non-`401` application response.

Controlled/internal mode should reject missing keys:

```bash
curl -s -o /dev/null -w "%{http_code}\n" \
  http://127.0.0.1:8000/candidates/00000000-0000-0000-0000-000000000000
```

Expected in controlled mode: `401`.

With a controlled-mode product key, auth should pass:

```bash
export AI4MATH_PRODUCT_KEY_FOR_SMOKE="replace-with-product-api-key"
curl -s -o /dev/null -w "%{http_code}\n" \
  -H "X-AI4Math-API-Key: ${AI4MATH_PRODUCT_KEY_FOR_SMOKE}" \
  http://127.0.0.1:8000/candidates/00000000-0000-0000-0000-000000000000
unset AI4MATH_PRODUCT_KEY_FOR_SMOKE
```

Expected: `404` or another non-`401` application response. `401` means the
product key was not accepted.

Do not run a live `/formalize` smoke unless the operator intentionally wants
to spend provider budget and run the live Lean checker.

## Logs

```bash
cd /opt/ai4math/app/ai4math
docker compose --env-file .env.production -f docker-compose.example.yml logs -f ai4math-api
docker compose --env-file .env.production -f docker-compose.example.yml logs -f ai4math-frontend
```

Logs must not contain full provider keys or product keys. If a key leaks,
rotate it immediately.

P4D backend logs are structured by default. Each application log entry is one
JSON object suitable for Docker stdout/container log collection. Request logs
include `X-Request-ID`, method, path without query string, status code, and
duration. Queue, rate-limit, and pipeline logs include task/candidate ids and
error taxonomy fields where available.

Keep `AI4MATH_LOG_INCLUDE_INPUT_PREVIEW=false` for normal product traffic. If
it is enabled for controlled troubleshooting, only a short redacted preview is
logged. Full submitted problems, canonical English, prompts, provider
responses, and Lean code should not be logged.

## Restart Or Update

```bash
cd /opt/ai4math/app/ai4math
git pull --ff-only
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
AI4MATH_API_HOST_BIND=127.0.0.1 \
AI4MATH_API_HOST_PORT=8000 \
AI4MATH_FRONTEND_HOST_BIND=127.0.0.1 \
AI4MATH_FRONTEND_HOST_PORT=8080 \
docker compose --env-file .env.production -f docker-compose.example.yml \
  up -d --build
```

Restart after changing `.env.production`; running containers do not reload
environment values automatically.

## Shutdown

```bash
cd /opt/ai4math/app/ai4math
docker compose --env-file .env.production -f docker-compose.example.yml down
```

This stops containers but leaves SQLite data and the Lean project/cache in
`/opt/ai4math`.

## SQLite Backup And Restore

Default VPS SQLite file:

```text
/opt/ai4math/data/ai4math.db
```

The public VPS baseline has `sqlite3` installed and a daily backup cron at
03:17 with 14-day local retention. Manual backup through
`deploy/backup_sqlite.example.sh` succeeded, created a backup under
`/opt/ai4math/backups`, and `PRAGMA integrity_check` returned `ok`.

Use the checked-in helper template for routine manual backups:

```bash
cd /opt/ai4math/app/ai4math
bash deploy/backup_sqlite.example.sh
```

The helper defaults to `/opt/ai4math/data/ai4math.db` and
`/opt/ai4math/backups`, creates timestamped backup files, sets restrictive
permissions, prefers `sqlite3 ".backup"` when `sqlite3` exists, falls back to
`cp` with a warning when it does not, and runs `PRAGMA integrity_check` on the
backup when possible.

Install `sqlite3` on the VPS so online backup and integrity checks are
available:

```bash
sudo apt-get update
sudo apt-get install sqlite3
```

Daily cron example:

```cron
17 3 * * * cd /opt/ai4math/app/ai4math && /usr/bin/env bash deploy/backup_sqlite.example.sh >> /opt/ai4math/backups/backup.log 2>&1
```

Restore outline while containers are stopped:

```bash
cd /opt/ai4math/app/ai4math
docker compose --env-file .env.production -f docker-compose.example.yml down
cp /opt/ai4math/backups/ai4math-YYYYMMDD-HHMMSS.db \
  /opt/ai4math/data/ai4math.db
chmod 600 /opt/ai4math/data/ai4math.db
```

Then restart with the normal Compose start command from this runbook.

Backups can contain submitted problems, generated Lean, validation reports,
review notes, and trusted formalizations. Store them as sensitive data.

More operational detail is in `docs/ops-runbook.md`.

## Routine Health Monitoring

The public VPS baseline has the non-mutating health monitor installed in
cron every five minutes. It checks `/health` only.

Use only `/health` for routine uptime checks. Do not run `/formalize` from
cron or uptime monitoring, because it can spend provider budget and run the
live Lean checker.

Manual health check:

```bash
cd /opt/ai4math/app/ai4math
bash deploy/healthcheck.example.sh
```

Cron example:

```cron
*/5 * * * * cd /opt/ai4math/app/ai4math && /usr/bin/env bash deploy/healthcheck.example.sh >> /opt/ai4math/backups/healthcheck.log 2>&1
```

The helper defaults to `https://leanformalizer.com/health`, allows
`AI4MATH_HEALTH_URL` overrides, uses a curl timeout, and requires HTTP `200`
plus a body containing `status: ok`.

## Log Safety

The public VPS baseline has Docker `json-file` log limits installed with
`max-size=10m` and `max-file=5`; Docker was restarted, AI4Math containers were
force-recreated, and backend/frontend log configs were verified. Host Nginx
logrotate was checked with a dry-run/debug pass.

Set Docker log size limits on the VPS host rather than from this repo. Example
`/etc/docker/daemon.json`:

```json
{
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "5"
  }
}
```

Check host Nginx logrotate coverage without modifying system files:

```bash
ls /etc/logrotate.d/nginx
sudo logrotate -d /etc/logrotate.d/nginx
```

Application logs redact provider keys, product keys, authorization headers,
cookies, Redis URL passwords, and obvious token/key/password/secret fields.
Logs must not contain full provider keys or product keys. If a key leaks,
rotate it immediately. Docker log limits are only retention controls; they are
not a substitute for secret rotation, offsite backup, alerting, metrics
dashboards, or a tracing backend. See `docs/ops-runbook.md` for the longer
operational checklist.

## HTTPS And Reverse Proxy

For public use, put a host reverse proxy such as Nginx, Caddy, or Traefik in
front of the localhost-bound containers. Terminate HTTPS at the host proxy.

Recommended route shape until production CORS is explicitly implemented:

- serve the frontend at `https://your-domain.example/`
- proxy public backend routes such as `/health`, `/formalize`, and
  `/candidates/` on the same origin to `http://127.0.0.1:8000`
- do not expose `/review/` publicly in public website mode unless a future
  protected admin/operator entry point is added
- keep the frontend container reachable only from the host at
  `http://127.0.0.1:8080`

This avoids wildcard production CORS and keeps the current backend CORS policy
unchanged.

## Public Ingress Abuse Guard

The public VPS has P1A Nginx ingress protection installed for
`https://leanformalizer.com`. This is a host-level abuse and cost guard around
the expensive formalization start path; it does not replace backend validation,
Lean checking, or human review.

Installed baseline:

- exact `/formalize` is the route that starts expensive LLM and Lean work
- exact `/formalize` uses `limit_req zone=ai4math_formalize burst=2 nodelay`
  with `limit_req_zone` rate `3r/m` per remote address
- per-IP connection limiting uses `limit_conn ai4math_conn 10`
- request bodies are capped with `client_max_body_size 128k`
- Nginx limit responses use `limit_req_status 429` and
  `limit_conn_status 429`
- exact `/formalize` preserves long
  `proxy_read_timeout` / `proxy_send_timeout` / `send_timeout` values of `900s`
  for legitimate long-running requests
- `/formalize/` is the task read/polling path and is not used to start new
  LLM or Lean work; keep it on a lower read-timeout path
- `/review/` returns Nginx `404` in public mode
- HTTP redirects to HTTPS
- security headers include `X-Content-Type-Options: nosniff` and
  `Referrer-Policy: same-origin`
- routine checks must use `/health` only; do not use `/formalize` for uptime,
  cron, or routine deployment checks

Lean-backed formalization can take several minutes on a cold small VPS. Keep a
long reverse-proxy timeout on exact `/formalize`, for example `900s` with
Nginx, while leaving `/formalize/` as a polling/read route:

```nginx
limit_req_zone $binary_remote_addr zone=ai4math_formalize:10m rate=3r/m;
limit_conn_zone $binary_remote_addr zone=ai4math_conn:10m;
limit_req_status 429;
limit_conn_status 429;

location = /formalize {
    limit_req zone=ai4math_formalize burst=2 nodelay;
    limit_conn ai4math_conn 10;
    client_max_body_size 128k;
    proxy_pass http://127.0.0.1:8000;
    proxy_read_timeout 900s;
    proxy_send_timeout 900s;
    send_timeout 900s;
    proxy_connect_timeout 30s;
}

location /formalize/ {
    proxy_pass http://127.0.0.1:8000;
    proxy_read_timeout 60s;
    proxy_send_timeout 60s;
    proxy_connect_timeout 30s;
}

location /review/ {
    return 404;
}
```

P4B async queue behavior:

- exact `/formalize` remains the expensive start-work route, but returns
  quickly after enqueueing a task
- keep rate limiting, request-body size limits, and queue-overflow handling on
  exact `/formalize`
- application rate limiting defaults to `AI4MATH_RATE_LIMIT_BACKEND=memory`;
  optional Redis request limiting is available for future deployments and
  fails closed with `503` if Redis cannot make a decision
- queue overflow returns a clear `503` before any LLM or Lean work starts
- `/formalize/` remains the task polling/read path
- `/health` must stay independent from queue depth and Lean runtime
- queued work is stored in `formalize_queue_jobs`; restart recovery processes
  leftover `QUEUED` jobs and reclaims `RUNNING` jobs only after
  `AI4MATH_FORMALIZE_QUEUE_LEASE_SECONDS`
- P4F refreshes running leases using
  `AI4MATH_FORMALIZE_QUEUE_LEASE_HEARTBEAT_SECONDS`; owner-guarded complete,
  fail, and refresh calls prevent stale workers from marking jobs terminal
  after another worker has reclaimed them
- internal queue inspection/recovery uses
  `python -m app.core.formalize_queue_admin`; `recover-stale` and
  `recover-running --task-id ...` are dry-run by default and only mutate queue
  rows with `--apply`
- operators should run Alembic migrations before PostgreSQL traffic; SQLite
  local/VPS files still use the compatibility initialization path
- Lean `TIMEOUT`, `SYNTAX_ERROR`, and other checker failures remain failed
  hard gates, and human review remains the only trusted write path
- P4D structured logs add request ids and redacted queue/rate-limit/pipeline
  lifecycle events; they do not add public admin/debug endpoints, alerts,
  metrics dashboards, tracing backends, or a new VPS deployment step

## Security Checklist

- No real secrets are committed to git.
- `.env.production` exists only on the VPS and is `chmod 600`.
- `.env.local` is not used for production.
- `OPENAI_API_KEY` is only in the backend/server-side environment.
- Public frontend users enter only math problems, never OpenAI keys.
- Keep `AI4MATH_RATE_LIMIT_ENABLED=true` before public exposure.
- In public mode, do not proxy `/review/` to the public internet unless a
  protected admin/operator layer exists.
- For controlled/internal mode, frontend users enter AI4Math product API keys,
  not OpenAI keys.
- Rotate `AI4MATH_API_KEYS` if a controlled-mode product key is shared too
  broadly.
- Keep `AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false` unless deliberately testing Loogle.
- Bind Compose ports to `127.0.0.1` when using a reverse proxy.
- Use both `AI4MATH_ENV_FILE=.env.production` and
  `docker compose --env-file .env.production -f docker-compose.example.yml ...`
  for VPS Compose commands.
- Open only SSH, HTTP, and HTTPS in the firewall for public use.
- Use HTTPS before sending product keys from a browser.
- Before updates, confirm an existing backup of
  `/opt/ai4math/data/ai4math.db` or the production PostgreSQL database is
  available according to the operator's backup procedure.
- Keep `/opt/ai4math/lean-project` on the Linux filesystem with writable
  `.ai4math_tmp` space for checker candidates.
- In the backend container, `command -v lake` should return
  `/opt/elan/bin/lake`.
- Lean `TIMEOUT`, `SYNTAX_ERROR`, and other checker failures remain failures.
- Human accept remains the only trusted DB write path.
- Proof generation remains out of scope.

## Helper Templates

Optional operator helper templates live under `deploy/`:

```text
deploy/check_env.example.sh    validates required env presence without printing secrets
deploy/backup_sqlite.example.sh timestamped SQLite backups with optional integrity_check
deploy/healthcheck.example.sh   non-mutating /health monitor check
deploy/smoke_vps.example.sh    localhost health/auth smoke without formalization
deploy/p4_preflight.example.sh offline repository preflight before future VPS updates
```

They are examples. Review them before use. The env checker is the only helper
above that accepts an env file; pass only deployment-managed env files to it
and do not run it against `.env.local`. The P4E preflight does not accept or
read env files.
