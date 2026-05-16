# Single-Machine Deployment Runbook

This runbook prepares the current full-stack MVP for one-machine operation. It
is not a high-availability, clustered, containerized, or managed production
architecture. It keeps the existing FastAPI backend, Vite-built frontend,
SQLite persistence, server-side OpenAI/OpenAI-compatible provider key, public
rate limiting or controlled product API key access, and local Lean/Lake/Mathlib
checker.

Do not paste real secrets into this file, commit secret files, or use this
runbook to run automated live OpenAI or Loogle smoke tests.

## Scope

Included:

- one backend process on one host
- one SQLite database file
- one prepared Lean/Lake/Mathlib project and cache
- one built frontend bundle
- public website mode without user-entered product API keys
- controlled/internal product API key enforcement when enabled
- Docker Compose skeleton for backend and frontend containers
- optional reverse proxy or static frontend hosting

Deferred:

- systemd service files
- Nginx/HTTPS production configuration
- PostgreSQL, Alembic migrations, pgvector, and embeddings
- distributed or persistent rate limiting
- structured logging, metrics, alerting, and tracing
- frontend production hosting automation
- proof generation

## Prerequisites

- Python 3 with a virtual environment.
- Node.js and npm for the frontend build.
- Lean/Lake installed and available on `PATH`.
- A prepared Linux-filesystem Lean project with Mathlib dependencies and cache.
  On WSL, prefer a path such as `/srv/ai4math/lean-project` or
  `$HOME/ai4math-lean-project` instead of `/mnt/c` or `/mnt/d`.
- A backend-owned OpenAI or OpenAI-compatible provider key.
- One or more AI4Math product API keys for controlled/internal mode.
- Optional: a reverse proxy or static host for the built frontend.

## Directory Layout

Use paths outside the repository for runtime state and secrets:

```text
/opt/ai4math/app/                 checked-out application code
/etc/ai4math/ai4math.env          secret environment file, chmod 600, ignored by git
/opt/ai4math/app/.env.production  compose secret env file, chmod 600, ignored by git
/var/lib/ai4math/ai4math.db       SQLite database file
/var/lib/ai4math/lean-project/    Lean/Lake/Mathlib project and .lake cache
/opt/ai4math/app/frontend/dist/   frontend build output
/var/log/ai4math/                 backend/reverse-proxy logs
```

For a local staging box, equivalent home-directory paths are fine. Keep the
same separation: code in one directory, secrets outside git, SQLite data in a
backed-up data directory, Lean cache on a fast local filesystem, and logs in a
runtime/log directory.

## Environment File

Create the deployment environment file manually. Do not commit it.

```bash
sudo install -d -m 750 /etc/ai4math
sudo install -d -m 750 /var/lib/ai4math /var/log/ai4math
sudo install -m 600 /dev/null /etc/ai4math/ai4math.env
```

Example shape, with placeholders only:

```dotenv
AI4MATH_LLM_PROVIDER=openai
OPENAI_API_KEY=replace-with-server-side-provider-key
AI4MATH_OPENAI_BASE_URL=https://provider.example/v1
AI4MATH_OPENAI_MODEL=gpt-5.5
AI4MATH_OPENAI_ORG_ID=
AI4MATH_OPENAI_PROJECT_ID=
AI4MATH_LLM_TEMPERATURE=0
AI4MATH_LLM_TIMEOUT_SECONDS=60

AI4MATH_DATABASE_URL=sqlite:////var/lib/ai4math/ai4math.db

AI4MATH_LEAN_PROJECT_DIR=/var/lib/ai4math/lean-project
AI4MATH_LEAN_TIMEOUT_SECONDS=180

AI4MATH_REQUIRE_API_KEY=false
AI4MATH_API_KEYS=
AI4MATH_RATE_LIMIT_ENABLED=true
AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE=30
AI4MATH_RATE_LIMIT_BURST=30

AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false
AI4MATH_RETRIEVAL_TIMEOUT_SECONDS=5
AI4MATH_EXTERNAL_RETRIEVAL_TOP_K=5
AI4MATH_EXTERNAL_RETRIEVAL_MAX_TOP_K=20
AI4MATH_LOOGLE_BASE_URL=https://loogle.lean-lang.org/json
```

Key separation:

- `OPENAI_API_KEY` is the backend/server-side provider key. It never goes to
  browsers or API clients.
- Public website mode uses `AI4MATH_REQUIRE_API_KEY=false` and rate limiting by
  client host/IP. The frontend does not need or send a product API key.
- Controlled/internal mode uses `AI4MATH_REQUIRE_API_KEY=true` and non-empty
  `AI4MATH_API_KEYS`; otherwise startup configuration fails. Product keys are
  not OpenAI keys.
- Keep `AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false` unless deliberately testing
  Loogle. The trusted DB retriever still works while this is disabled.

For Docker Compose, copy `.env.production.example` to `.env.production` on the
deployment host and fill the same placeholders there. The real
`.env.production` file is ignored by git and must not be committed or printed.

## Backend Install

From the application code directory:

```bash
cd /opt/ai4math/app
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Load the deployment environment into the shell that starts the backend:

```bash
set -a
source /etc/ai4math/ai4math.env
set +a
```

Start the backend manually for a single-machine smoke:

```bash
cd /opt/ai4math/app
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Bind to `127.0.0.1` when a reverse proxy is in front. Bind to a private
interface only if the host firewall and the chosen public/controlled access
mode are configured. This runbook does not add systemd or process supervision;
restart manually or add supervised service files in a later deployment phase.

## Frontend Build

Build the static frontend:

```bash
cd /opt/ai4math/app/frontend
npm install
npm run build
```

The build output is `frontend/dist/` and is ignored by git. The frontend does
not contain server-side OpenAI secrets. It can be pointed at the backend by
building with a public API base URL when needed:

```bash
VITE_AI4MATH_API_BASE_URL=https://your-ai4math-host.example npm run build
```

Use only a public backend URL here, never a key.

## Static Frontend Serving

Simple local preview, for operator smoke only:

```bash
cd /opt/ai4math/app/frontend
npm run preview -- --host 127.0.0.1 --port 4173
```

For a real single-machine install, serve `frontend/dist/` through a reverse
proxy or static host. A later deployment phase should add concrete Nginx/HTTPS
or equivalent configuration. The backend already allows local Vite/preview
origins for development; production CORS/origin policy remains deployment work.

## Docker Compose Skeleton

Deployment Prep Phase 2 adds these container files:

```text
Dockerfile.backend              backend Python + Uvicorn image
frontend/Dockerfile             frontend build + nginx static image
frontend/nginx.conf             static workbench server
docker-compose.example.yml      single-machine compose skeleton
.env.production.example         production environment template
```

The backend image installs Python dependencies and an elan-managed Lean/Lake
toolchain launcher. It does not download or bake Mathlib cache artifacts. The
prepared Lean project and cache are mounted into the container and selected
with `AI4MATH_LEAN_PROJECT_DIR`.

Prepare local runtime directories:

```bash
cd /opt/ai4math/app
mkdir -p var/data var/lean-project
```

Prepare `var/lean-project` as a real Lake project with Mathlib dependencies and
cache before running live `/formalize` smoke. The checker writes temporary
candidate files under `.ai4math_tmp` inside that project, so the mount must be
writable by the API container.

Create the compose env file from the checked-in template:

```bash
cp .env.production.example .env.production
chmod 600 .env.production
```

Edit `.env.production` on the deployment host only. Fill the server-side
provider key and any controlled-mode product API keys there. Do not commit or
print the real file.

The compose file defaults to `.env.production.example` so operators can render
safe placeholder config without a secret file. For any real container start,
set `AI4MATH_ENV_FILE=.env.production` explicitly.

Build images:

```bash
AI4MATH_ENV_FILE=.env.production \
docker compose --env-file .env.production \
  -f docker-compose.example.yml build
```

Start containers:

```bash
AI4MATH_ENV_FILE=.env.production \
docker compose --env-file .env.production \
  -f docker-compose.example.yml up -d
```

Default published ports:

```text
API:      http://127.0.0.1:8000
Frontend: http://127.0.0.1:8080
```

Override host paths or ports without editing the compose file:

```bash
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/var/lib/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/var/lib/ai4math/lean-project \
AI4MATH_API_HOST_BIND=127.0.0.1 \
AI4MATH_API_HOST_PORT=8000 \
AI4MATH_FRONTEND_HOST_BIND=127.0.0.1 \
AI4MATH_FRONTEND_HOST_PORT=8080 \
docker compose --env-file .env.production \
  -f docker-compose.example.yml up -d
```

The frontend image serves the existing workbench. It does not contain provider
or product keys. Build with `VITE_AI4MATH_PUBLIC_MODE=true` for public website
mode where users only enter math problems. Build with
`VITE_AI4MATH_PUBLIC_MODE=false` for controlled/internal mode where the product
API key field remains available. A public API URL may be built into the
frontend with `VITE_AI4MATH_API_BASE_URL`, but it must never include a key.

Safe config rendering with the example env file:

```bash
AI4MATH_ENV_FILE=.env.production.example \
docker compose --env-file .env.production.example \
  -f docker-compose.example.yml config
```

Do not run `docker compose config` against a real secret env file in logs or
chat, because Compose may render environment values.

Useful container commands:

```bash
docker compose -f docker-compose.example.yml ps
docker compose -f docker-compose.example.yml logs ai4math-api
docker compose -f docker-compose.example.yml logs ai4math-frontend
docker compose -f docker-compose.example.yml restart ai4math-api
docker compose -f docker-compose.example.yml down
```

## Health Check

With the backend running:

```bash
curl -s http://127.0.0.1:8000/health
```

Expected:

```json
{"status":"ok"}
```

With the compose frontend running:

```bash
curl -s http://127.0.0.1:8080/health
```

Expected:

```text
ok
```

`/health` is public and must not reveal provider keys, product API keys, base
URLs, database paths, or Lean paths.

## Smoke Test Sequence

Use placeholders only. Do not paste real keys into terminal history in shared
environments.

For controlled/internal mode only, set a shell variable for the product API key
in your private operator shell:

```bash
export AI4MATH_PRODUCT_KEY_FOR_SMOKE="replace-with-product-api-key"
```

1. Health:

```bash
curl -s http://127.0.0.1:8000/health
```

2. Formalize.

Public mode omits the product API key header:

```bash
curl -s http://127.0.0.1:8000/formalize \
  -H 'Content-Type: application/json' \
  -d '{
    "problem": "The sum of the first n odd numbers is n squared.",
    "language_hint": "en",
    "domain_hint": "number_theory",
    "max_candidates": 1
  }'
```

Controlled/internal mode includes the product API key header:

```bash
curl -s http://127.0.0.1:8000/formalize \
  -H 'Content-Type: application/json' \
  -H "X-AI4Math-API-Key: ${AI4MATH_PRODUCT_KEY_FOR_SMOKE}" \
  -d '{
    "problem": "The sum of the first n odd numbers is n squared.",
    "language_hint": "en",
    "domain_hint": "number_theory",
    "max_candidates": 1
  }'
```

Expected successful shape:

```text
status: HUMAN_REVIEW
lean_check_result.classification: PASS_WITH_SORRY
validation_verdict: HIGH_CONFIDENCE
best_candidate.candidate_id: <candidate_id>
```

If Lean returns `TIMEOUT`, `SYNTAX_ERROR`, or another failed classification,
the smoke failed. Fix the Lean project/cache or theorem generation issue; do
not treat it as pass.

3. Human accept, controlled/operator smoke only:

```bash
curl -s http://127.0.0.1:8000/review/<candidate_id>/accept \
  -H 'Content-Type: application/json' \
  -H "X-AI4Math-API-Key: ${AI4MATH_PRODUCT_KEY_FOR_SMOKE}" \
  -d '{
    "accepted_by": "deployment-smoke-reviewer",
    "notes": "Single-machine smoke accept."
  }'
```

Expected shape:

```text
decision: ACCEPTED
task_status: HUMAN_ACCEPTED
accepted_formalization_id: <accepted_formalization_id>
```

Only this review accept path writes `accepted_formalizations`.

4. Trusted retrieval:

Run a similar formalization request again with external retrieval still
disabled. In public mode, omit the product API key header; in controlled mode,
include it as shown:

```bash
curl -s http://127.0.0.1:8000/formalize \
  -H 'Content-Type: application/json' \
  -H "X-AI4Math-API-Key: ${AI4MATH_PRODUCT_KEY_FOR_SMOKE}" \
  -d '{
    "problem": "For every natural number n, the sum of the first n odd numbers is n squared.",
    "language_hint": "en",
    "domain_hint": "number_theory",
    "max_candidates": 1
  }'
```

Expected retrieval evidence includes a `retrieved_candidates` item with
`source: trusted_db` when the accepted theorem has enough lexical overlap.

After smoke testing:

```bash
unset AI4MATH_PRODUCT_KEY_FOR_SMOKE
```

## Shutdown And Restart

- Stop a foreground Uvicorn process with `Ctrl+C`.
- Restart the backend after changing `/etc/ai4math/ai4math.env`; running
  processes do not automatically reload environment variables.
- For Compose, restart after changing `.env.production` using the same
  `AI4MATH_ENV_FILE=.env.production` prefix as startup.
- If the Lean project or Mathlib cache changes, run a direct
  `lake env lean Candidate.lean` smoke from the Lean project before blaming the
  backend.
- Keep generated runtime files, SQLite files, frontend `dist/`, and logs out
  of commits.

## SQLite Backup

SQLite is the MVP persistence layer. Back it up before upgrades or restarts
that might change runtime state.

When the backend is stopped:

```bash
cp /var/lib/ai4math/ai4math.db \
  /var/lib/ai4math/backups/ai4math-YYYYMMDD-HHMMSS.db
```

For the default Compose layout, the SQLite file is:

```text
./var/data/ai4math.db
```

When the backend may be running, use SQLite's online backup command if
available:

```bash
sqlite3 /var/lib/ai4math/ai4math.db \
  ".backup '/var/lib/ai4math/backups/ai4math-YYYYMMDD-HHMMSS.db'"
```

Store backups with the same sensitivity as production data. They can contain
submitted problems, generated Lean, validation reports, review notes, and
trusted formalizations.

## Security Checklist

- `OPENAI_API_KEY` is present only in deployment-managed backend environment.
- `AI4MATH_API_KEYS` are product API keys, not OpenAI keys.
- Public website mode uses `AI4MATH_REQUIRE_API_KEY=false` and
  `AI4MATH_RATE_LIMIT_ENABLED=true`.
- Controlled/internal mode uses `AI4MATH_REQUIRE_API_KEY=true` with non-empty
  `AI4MATH_API_KEYS`.
- External retrieval remains disabled unless deliberately tested.
- `/health` remains the only public unauthenticated endpoint.
- The frontend build does not contain secrets.
- `.env.local`, `/etc/ai4math/ai4math.env`, SQLite DB files, logs, Lean cache,
  and `frontend/dist/` are not committed.
- `AI4MATH_LEAN_PROJECT_DIR` points to a prepared Lake project on a fast local
  filesystem.
- Lean `TIMEOUT`, `SYNTAX_ERROR`, and other failed checker results remain hard
  failures.
- Human accept remains the only trusted DB write path.
- Proof generation remains out of scope.
