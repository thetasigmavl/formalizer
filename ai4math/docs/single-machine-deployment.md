# Local Single-Host Runbook

This runbook is for a local or private single-host AI4Math install without the
verified VPS Docker Compose path. Use `docs/vps-deployment.md` for the public
Ubuntu VPS deployment, host Nginx, HTTPS, Compose env handling, and container
operations.

This document keeps only the local/manual shape:

- one backend process
- optional local frontend dev/preview process
- SQLite database file
- prepared Lean/Lake/Mathlib project on a fast local filesystem
- backend-owned OpenAI/OpenAI-compatible provider key when live provider mode
  is explicitly enabled
- public mode or controlled product API key mode

It does not cover high availability, public HTTPS hardening, PostgreSQL,
Redis/Celery workers, proof generation, or live provider/Loogle smoke
automation.

Do not paste real secrets into this file, commit secret files, print env files,
or run live OpenAI/Loogle smoke as routine setup.

## Runtime Paths

Keep code, secrets, data, and Lean cache separate:

```text
/opt/ai4math/app/                 checked-out application code
/etc/ai4math/ai4math.env          secret env file, chmod 600, ignored by git
/var/lib/ai4math/ai4math.db       SQLite database file
/var/lib/ai4math/lean-project/    Lean/Lake/Mathlib project and .lake cache
/var/log/ai4math/                 local logs if you redirect process output
```

Home-directory equivalents are fine for local staging. Keep generated SQLite,
Lean cache, logs, frontend builds, and secret files out of commits.

## Environment

Create an operator-owned env file manually:

```bash
sudo install -d -m 750 /etc/ai4math /var/lib/ai4math /var/log/ai4math
sudo install -m 600 /dev/null /etc/ai4math/ai4math.env
```

Placeholder shape:

```dotenv
AI4MATH_LLM_PROVIDER=mock
# For live provider mode only:
# AI4MATH_LLM_PROVIDER=openai
# OPENAI_API_KEY=replace-with-server-side-provider-key
# AI4MATH_OPENAI_BASE_URL=https://provider.example/v1
AI4MATH_OPENAI_MODEL=gpt-5.5

AI4MATH_DATABASE_URL=sqlite:////var/lib/ai4math/ai4math.db
AI4MATH_LEAN_PROJECT_DIR=/var/lib/ai4math/lean-project
AI4MATH_LEAN_TIMEOUT_SECONDS=180
AI4MATH_LEAN_CHECKER_BACKEND=subprocess
AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback

AI4MATH_ASYNC_FORMALIZE_ENABLED=true
AI4MATH_FORMALIZE_MAX_CONCURRENT=2
AI4MATH_FORMALIZE_QUEUE_MAX_SIZE=2

AI4MATH_REQUIRE_API_KEY=false
AI4MATH_API_KEYS=
AI4MATH_RATE_LIMIT_ENABLED=true
AI4MATH_RATE_LIMIT_BACKEND=memory
AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE=30
AI4MATH_RATE_LIMIT_BURST=30

AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false
AI4MATH_LOG_LEVEL=INFO
AI4MATH_STRUCTURED_LOGS=true
AI4MATH_LOG_INCLUDE_INPUT_PREVIEW=false

AI4MATH_NORMALIZER_PROVIDER_RETRIES=0
AI4MATH_NORMALIZER_BAD_RESPONSE_RETRIES=1
AI4MATH_NORMALIZER_PROBABILITY_PROVIDER_RETRIES=0
AI4MATH_NORMALIZER_PROBABILITY_BAD_RESPONSE_RETRIES=0
```

`OPENAI_API_KEY` belongs only in the backend environment. Product API keys in
`AI4MATH_API_KEYS` are AI4Math access keys, not provider keys.

## Lean Project

Prepare a Lake project on a local Linux filesystem:

```bash
mkdir -p /var/lib/ai4math/lean-project
cp -a /opt/ai4math/app/app/lean/project/. /var/lib/ai4math/lean-project/

cd /var/lib/ai4math/lean-project
lake update
lake exe cache get
# If cache artifacts are unavailable:
# lake build
```

Run a direct smoke before using `/formalize`:

```bash
cat > /var/lib/ai4math/lean-project/Candidate.lean <<'LEAN'
import Mathlib

set_option autoImplicit false

theorem ai4math_lean_smoke (n : Nat) : n = n := by
  rfl
LEAN

cd /var/lib/ai4math/lean-project
lake env lean Candidate.lean
rm Candidate.lean
```

If this direct check times out or fails, fix Lean/cache setup first. Do not
treat `TIMEOUT` as a pass.

## Backend

```bash
cd /opt/ai4math/app
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

set -a
source /etc/ai4math/ai4math.env
set +a

.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Keep the backend bound to `127.0.0.1` unless a firewall and reverse proxy are
configured deliberately.

Health:

```bash
curl -s http://127.0.0.1:8000/health
```

Expected:

```json
{"status":"ok"}
```

## Frontend

For local development:

```bash
cd /opt/ai4math/app/frontend
npm install
npm run dev
```

For a static public-mode build:

```bash
cd /opt/ai4math/app/frontend
VITE_AI4MATH_PUBLIC_MODE=true npm run build
```

The frontend must never contain `OPENAI_API_KEY` or product API keys.

## Smoke Sequence

Health first:

```bash
curl -s http://127.0.0.1:8000/health
```

Submit:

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

Poll:

```bash
curl -s http://127.0.0.1:8000/formalize/<task_id>
```

Expected successful terminal shape is `HUMAN_REVIEW`, Lean
`PASS_WITH_SORRY`, and a validation report. This is not trusted until a human
accepts the candidate.

Controlled/operator accept:

```bash
curl -s http://127.0.0.1:8000/review/<candidate_id>/accept \
  -H 'Content-Type: application/json' \
  -d '{"accepted_by": "local-reviewer", "notes": "Local single-host smoke."}'
```

Only this accept path writes `accepted_formalizations`.

## SQLite Backup

When stopped:

```bash
cp /var/lib/ai4math/ai4math.db \
  /var/lib/ai4math/ai4math-YYYYMMDD-HHMMSS.db
```

When running and `sqlite3` is available:

```bash
sqlite3 /var/lib/ai4math/ai4math.db \
  ".backup '/var/lib/ai4math/ai4math-YYYYMMDD-HHMMSS.db'"
```

Backups can contain submitted problems, generated Lean, validation reports,
review notes, and trusted formalizations. Treat them as sensitive data.

## Safety Checklist

- Provider keys are only in backend-managed env files.
- Public mode enables rate limiting.
- Controlled mode sets non-empty `AI4MATH_API_KEYS`.
- External retrieval stays disabled unless deliberately tested.
- `/health` stays lightweight and public.
- Real `/formalize` is not used for cron or uptime monitoring.
- Lean `TIMEOUT`, syntax, import, and type failures remain failures.
- Human accept remains the only trusted write path.
- Proof generation remains out of scope.
