# VPS Deployment Runbook

This runbook prepares AI4Math for a single Ubuntu VPS deployment using Docker
Compose. It deploys the current MVP shape only: FastAPI backend, static
frontend container, SQLite persistence, a mounted Lean/Lake/Mathlib project
and cache, server-side LLM provider credentials, public rate limiting, and
optional AI4Math product API key auth for controlled/internal deployments.

Do not paste real secrets into this file, commit secret files, read SSH private
keys in automation, or run live OpenAI or Loogle smoke tests unless an operator
deliberately chooses to do so outside this preparation phase.

## Scope

Included:

- one Ubuntu VPS
- Docker Compose backend and frontend containers
- SQLite MVP persistence on the VPS filesystem
- Lean project/cache on the VPS Linux filesystem
- static frontend serving through the frontend nginx container
- public website mode where users do not enter product API keys
- controlled/internal mode with product API key authentication
- optional host reverse proxy for domain and HTTPS

Deferred:

- PostgreSQL and Alembic migrations
- persistent or distributed rate limiting
- pgvector and embedding retrieval
- proof generation
- live Loogle enablement
- monitoring, alerts, and structured production observability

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
/opt/ai4math/app/             checked-out repository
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
git clone <repo-url> /opt/ai4math/app
cd /opt/ai4math/app
```

Update an existing checkout:

```bash
cd /opt/ai4math/app
git pull --ff-only
```

Keep runtime state outside git. The directories under `/opt/ai4math/data`,
`/opt/ai4math/lean-project`, `/opt/ai4math/secrets`, and
`/opt/ai4math/backups` are operator-managed.

## Production Env File

Create the deployment env file from the checked-in placeholder template:

```bash
cd /opt/ai4math/app
cp .env.production.example .env.production
chmod 600 .env.production
```

Edit `.env.production` on the VPS only. Do not commit it, print it, paste it
into chat, or copy it into frontend assets.

Required MVP values:

```dotenv
AI4MATH_LLM_PROVIDER=openai
OPENAI_API_KEY=replace-with-server-side-provider-key
AI4MATH_OPENAI_BASE_URL=https://provider.example/v1
AI4MATH_OPENAI_MODEL=gpt-5.5

AI4MATH_REQUIRE_API_KEY=false
AI4MATH_API_KEYS=
AI4MATH_RATE_LIMIT_ENABLED=true
AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE=30
AI4MATH_RATE_LIMIT_BURST=30

AI4MATH_DATABASE_URL=sqlite:////data/ai4math.db
AI4MATH_LEAN_PROJECT_DIR=/lean-project
AI4MATH_LEAN_TIMEOUT_SECONDS=180
AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false

VITE_AI4MATH_PUBLIC_MODE=true
VITE_AI4MATH_API_BASE_URL=
```

`OPENAI_API_KEY` is the backend/server-side LLM provider key. It belongs only
in the backend container environment. Browsers and API users never receive it.

Public website mode uses `AI4MATH_REQUIRE_API_KEY=false` plus rate limiting.
Users only enter math problems; the frontend does not read, store, or send
`X-AI4Math-API-Key`.

For controlled/internal mode, set `AI4MATH_REQUIRE_API_KEY=true`, provide
`AI4MATH_API_KEYS`, and build with `VITE_AI4MATH_PUBLIC_MODE=false`.
`AI4MATH_API_KEYS` are product keys, not OpenAI keys.

`AI4MATH_OPENAI_BASE_URL` is required for OpenAI-compatible gateways. Leave it
empty only when intentionally using the official default OpenAI endpoint.

The SQLite and Lean paths above are container paths. The host paths are passed
to Compose through `AI4MATH_DATA_DIR` and `AI4MATH_LEAN_PROJECT_HOST_DIR` in
the startup command. The `VITE_*` values are public frontend build options,
never provider keys.

## Lean Project And Cache

Prepare the Lean project on the VPS Linux filesystem. The backend image
contains an elan-managed Lean/Lake launcher, so the preparation can run through
the API container instead of installing Lean on the host.

Copy the checked-in Lake project template:

```bash
cd /opt/ai4math/app
cp -a app/lean/project/. /opt/ai4math/lean-project/
```

Fetch dependencies and Mathlib cache artifacts:

```bash
cd /opt/ai4math/app
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose -f docker-compose.example.yml --env-file .env.production \
  run --rm ai4math-api sh -lc 'cd /lean-project && lake update && lake exe cache get'
```

If cache artifacts are unavailable for the pinned revision, use `lake build`
and expect it to take longer:

```bash
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose -f docker-compose.example.yml --env-file .env.production \
  run --rm ai4math-api sh -lc 'cd /lean-project && lake build'
```

Direct Lean smoke, run only after the project/cache is prepared:

```bash
cat > /opt/ai4math/lean-project/Candidate.lean <<'LEAN'
import Mathlib

set_option autoImplicit false

theorem ai4math_lean_smoke (n : Nat) : n = n := by
  rfl
LEAN

AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose -f docker-compose.example.yml --env-file .env.production \
  run --rm ai4math-api sh -lc 'cd /lean-project && lake env lean Candidate.lean'

rm /opt/ai4math/lean-project/Candidate.lean
```

If this direct smoke times out or fails, fix the Lean project/cache first.
`TIMEOUT`, `SYNTAX_ERROR`, and other Lean failures remain failed hard gates.

## Start Containers

Start or rebuild the MVP containers:

```bash
cd /opt/ai4math/app
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
AI4MATH_API_HOST_BIND=127.0.0.1 \
AI4MATH_API_HOST_PORT=8000 \
AI4MATH_FRONTEND_HOST_BIND=127.0.0.1 \
AI4MATH_FRONTEND_HOST_PORT=8080 \
docker compose -f docker-compose.example.yml --env-file .env.production \
  up -d --build
```

The `--env-file .env.production` option feeds Compose variable substitution.
The `AI4MATH_ENV_FILE=.env.production` prefix tells the service `env_file`
which file to inject into the backend container. Keep both for real starts.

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
cd /opt/ai4math/app
docker compose -f docker-compose.example.yml logs -f ai4math-api
docker compose -f docker-compose.example.yml logs -f ai4math-frontend
```

Logs must not contain full provider keys or product keys. If a key leaks,
rotate it immediately.

## Restart Or Update

```bash
cd /opt/ai4math/app
git pull --ff-only
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose -f docker-compose.example.yml --env-file .env.production \
  up -d --build
```

Restart after changing `.env.production`; running containers do not reload
environment values automatically.

## Shutdown

```bash
cd /opt/ai4math/app
docker compose -f docker-compose.example.yml down
```

This stops containers but leaves SQLite data and the Lean project/cache in
`/opt/ai4math`.

## SQLite Backup And Restore

Default VPS SQLite file:

```text
/opt/ai4math/data/ai4math.db
```

Offline backup after stopping the backend:

```bash
cp /opt/ai4math/data/ai4math.db \
  /opt/ai4math/backups/ai4math-YYYYMMDD-HHMMSS.db
chmod 600 /opt/ai4math/backups/ai4math-YYYYMMDD-HHMMSS.db
```

Online backup when `sqlite3` is available:

```bash
sqlite3 /opt/ai4math/data/ai4math.db \
  ".backup '/opt/ai4math/backups/ai4math-YYYYMMDD-HHMMSS.db'"
```

Restore while containers are stopped:

```bash
cd /opt/ai4math/app
docker compose -f docker-compose.example.yml down
cp /opt/ai4math/backups/ai4math-YYYYMMDD-HHMMSS.db \
  /opt/ai4math/data/ai4math.db
chmod 600 /opt/ai4math/data/ai4math.db
```

Backups can contain submitted problems, generated Lean, validation reports,
review notes, and trusted formalizations. Store them as sensitive data.

## HTTPS And Reverse Proxy

For public use, put a host reverse proxy such as Nginx, Caddy, or Traefik in
front of the localhost-bound containers. Terminate HTTPS at the host proxy.

Recommended route shape until production CORS is explicitly implemented:

- serve the frontend at `https://your-domain.example/`
- proxy public backend routes such as `/health`, `/formalize`, and
  `/candidates/` on the same origin to `http://127.0.0.1:8000`
- expose `/review/` only through a controlled operator path or network if
  public review access should be separated
- keep the frontend container reachable only from the host at
  `http://127.0.0.1:8080`

This avoids wildcard production CORS and keeps the current backend CORS policy
unchanged.

## Security Checklist

- No real secrets are committed to git.
- `.env.production` exists only on the VPS and is `chmod 600`.
- `.env.local` is not used for production.
- `OPENAI_API_KEY` is only in the backend/server-side environment.
- Public frontend users enter only math problems, never OpenAI keys.
- Keep `AI4MATH_RATE_LIMIT_ENABLED=true` before public exposure.
- For controlled/internal mode, frontend users enter AI4Math product API keys,
  not OpenAI keys.
- Rotate `AI4MATH_API_KEYS` if a controlled-mode product key is shared too
  broadly.
- Keep `AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false` unless deliberately testing Loogle.
- Bind Compose ports to `127.0.0.1` when using a reverse proxy.
- Open only SSH, HTTP, and HTTPS in the firewall for public use.
- Use HTTPS before sending product keys from a browser.
- Back up `/opt/ai4math/data/ai4math.db` and store backups securely.
- Keep `/opt/ai4math/lean-project` on the Linux filesystem with writable
  `.ai4math_tmp` space for checker candidates.
- Lean `TIMEOUT`, `SYNTAX_ERROR`, and other checker failures remain failures.
- Human accept remains the only trusted DB write path.
- Proof generation remains out of scope.

## Helper Templates

Optional operator helper templates live under `deploy/`:

```text
deploy/check_env.example.sh    validates required env presence without printing secrets
deploy/smoke_vps.example.sh    localhost health/auth smoke without formalization
```

They are examples. Review them before use, pass only deployment env files, and
do not run them against `.env.local`.
