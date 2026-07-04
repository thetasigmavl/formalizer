# Server-Side OpenAI Key Runbook

This runbook documents how AI4Math should use OpenAI from the backend. It does
not change Codex credentials, does not require end users to bring their own
keys, and should not be used by automation to make a live OpenAI request.

## Key Model

- The Linux Codex key and the AI4Math backend project key are two independent
  keys.
- The backend project key is a server-side secret.
- End users do not need and should not provide an OpenAI key.
- The backend uses `AI4MATH_LLM_PROVIDER=openai` and `OPENAI_API_KEY` to call
  OpenAI through `app/llm`.
- If the server-side key belongs to an OpenAI-compatible gateway or provider,
  the backend must also set `AI4MATH_OPENAI_BASE_URL` to that provider's
  OpenAI-compatible endpoint and `AI4MATH_OPENAI_MODEL` to a model name that
  provider accepts.
- Local live smoke demos and future production user traffic use the same
  server-side key model: the request enters the AI4Math backend, and the
  backend reads its environment to call OpenAI.

## Historical Live Smoke

The OpenAI-compatible provider/key path is no longer the current backend
blocker. A past manual live smoke test validated provider calls through
`provider=openai` with `model=gpt-5.5` and an OpenAI-compatible base URL
configured. Current live `/formalize` no longer synchronously calls the base
LLM normalizer; the remaining provider calls are canonicalizer, formalizer,
backtranslator, critic, and any explicitly enabled non-default workflows. The
same smoke run then passed the independent live Lean checker hard gate with
`PASS_WITH_SORRY`, reached semantic validation `HIGH_CONFIDENCE`, was accepted
by the human review API, and became
available to later trusted retrieval.

Provider setup and Lean setup remain independent. A provider smoke can succeed
while Lean fails locally because of cache, filesystem, or timeout issues. Lean
failures are still failures; `TIMEOUT` and `SYNTAX_ERROR` must not be treated
as pass.

## Local Template

The checked-in template is `.env.local.example` and intentionally contains no
real secret:

```dotenv
AI4MATH_LLM_PROVIDER=openai
# Server-side provider model settings. The frontend must never receive
# OPENAI_API_KEY.
AI4MATH_OPENAI_MODEL=gpt-5.5
AI4MATH_OPENAI_BASE_URL=
AI4MATH_OPENAI_ORG_ID=
AI4MATH_OPENAI_PROJECT_ID=
AI4MATH_FORMALIZER_MODEL=
AI4MATH_FORMALIZER_FALLBACK_MODELS=
AI4MATH_FORMALIZER_MAX_TOKENS=1024
AI4MATH_LLM_TEMPERATURE=0
AI4MATH_LLM_TIMEOUT_SECONDS=60
# SQLite local/single-host persistence. For single-machine deployment, prefer an absolute
# data path such as sqlite:////var/lib/ai4math/ai4math.db.
AI4MATH_DATABASE_URL=sqlite:///./ai4math.db
# Optional. On WSL live smoke, prefer a prepared Linux-filesystem Lean project,
# for example $HOME/ai4math-lean-project, instead of /mnt/d.
AI4MATH_LEAN_PROJECT_DIR=
# Live Mathlib smoke checks may need 120 or 180 on slower WSL/filesystem setups.
AI4MATH_LEAN_TIMEOUT_SECONDS=120
# Keep external retrieval disabled unless deliberately testing Loogle.
AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false
AI4MATH_RETRIEVAL_TIMEOUT_SECONDS=5
AI4MATH_EXTERNAL_RETRIEVAL_TOP_K=5
AI4MATH_EXTERNAL_RETRIEVAL_MAX_TOP_K=20
AI4MATH_LOOGLE_BASE_URL=https://loogle.lean-lang.org/json
# Product API access control is disabled by default for local development.
# For deployment, set AI4MATH_REQUIRE_API_KEY=true and provide AI4Math product
# API keys for clients/frontend. These are not OpenAI keys.
AI4MATH_REQUIRE_API_KEY=false
AI4MATH_API_KEYS=
AI4MATH_RATE_LIMIT_ENABLED=false
AI4MATH_RATE_LIMIT_REQUESTS_PER_MINUTE=30
AI4MATH_RATE_LIMIT_BURST=30
# Server-side provider key placeholder only. Do not commit real keys.
OPENAI_API_KEY=replace-with-server-side-project-key
```

Formalizer-only model overrides and fallback models are optional and should be
configured only after a sanitized provider replay proves the alternate model
works on the same `base_url`; they do not increase global timeout or retry
budgets.

Create the local secret file manually:

```bash
cp .env.local.example .env.local
chmod 600 .env.local
```

Then edit `.env.local` locally and replace the placeholder with the backend
project key. `.env.local` must never be committed. Codex should not read,
print, summarize, or copy `.env.local`. Ordinary end users do not need this
file; only environments running the backend need the server-side secret.

## Loading Env Locally

Linux/WSL commands:

```bash
cd /mnt/d/ai4mathproject/ai4math
source .venv/bin/activate
set -a
source .env.local
set +a
```

Safe key check. This prints only the first 8 characters and length, not the
full key. It also reports only whether a provider endpoint is configured, not
the endpoint value:

```bash
python - <<'PY'
import os
k = os.environ.get("OPENAI_API_KEY")
print("OPENAI_API_KEY=<unset>" if not k else f"OPENAI_API_KEY prefix8={k[:8]} length={len(k)}")
base_url = os.environ.get("AI4MATH_OPENAI_BASE_URL")
print("AI4MATH_OPENAI_BASE_URL set=" + ("yes" if base_url else "no"))
print("AI4MATH_OPENAI_MODEL=" + os.environ.get("AI4MATH_OPENAI_MODEL", "<unset>"))
PY
```

## Minimal SDK Live Smoke Test

This is a manual live smoke test for a developer to run only when explicitly
checking the backend project key. Do not run it from automation. The test reads
`AI4MATH_OPENAI_BASE_URL` when set, so it works for both the official OpenAI
endpoint and OpenAI-compatible gateways.

```bash
python - <<'PY'
import os
from openai import OpenAI

key = os.environ["OPENAI_API_KEY"]
base_url = os.environ.get("AI4MATH_OPENAI_BASE_URL") or None
organization = os.environ.get("AI4MATH_OPENAI_ORG_ID") or None
project = os.environ.get("AI4MATH_OPENAI_PROJECT_ID") or None
client = OpenAI(
    api_key=key,
    base_url=base_url,
    organization=organization,
    project=project,
    timeout=20,
)
models = client.models.list()
first = next(iter(models.data), None)
print("models.list=OK")
print("first_model=" + (first.id if first else "<none>"))
PY
```

Do not save or print the full key. If an error output appears to contain the
full key, treat it as leaked and revoke/rotate immediately. This smoke test
only validates the key and OpenAI SDK; it does not validate the full
`/formalize` pipeline.

If `models.list()` returns `401` against the default official endpoint but the
same key works elsewhere, check the working environment for its
OpenAI-compatible `base_url` and model name. A gateway key often cannot be used
against `https://api.openai.com/v1` directly.

Some OpenAI-compatible providers do not implement `models.list()`. If the
provider documents that limitation, use a minimal chat completion smoke test
instead:

```bash
python - <<'PY'
import os
from openai import OpenAI

key = os.environ["OPENAI_API_KEY"]
base_url = os.environ.get("AI4MATH_OPENAI_BASE_URL") or None
organization = os.environ.get("AI4MATH_OPENAI_ORG_ID") or None
project = os.environ.get("AI4MATH_OPENAI_PROJECT_ID") or None
model = os.environ.get("AI4MATH_OPENAI_MODEL", "gpt-5.5")
client = OpenAI(
    api_key=key,
    base_url=base_url,
    organization=organization,
    project=project,
    timeout=20,
)
response = client.chat.completions.create(
    model=model,
    messages=[{"role": "user", "content": "Return exactly: OK"}],
    max_tokens=8,
    temperature=0,
)
text = response.choices[0].message.content or ""
print("chat.completions=OK")
print("response_prefix=" + text[:16])
PY
```

This fallback still must not print the full key or endpoint value.

## Running Backend With Server-Side Key

Start Uvicorn after loading `.env.local` so the backend process inherits the
environment:

```bash
python -m uvicorn app.main:app --reload
```

If Uvicorn was started with an old key or old env, stop it with `Ctrl+C` and
restart it after loading the new environment. API clients and end users do not
send an OpenAI key; the backend uses the server-side environment.

## `/formalize` Live Smoke Test

Keep external retrieval disabled:

```bash
export AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false
export AI4MATH_LEAN_PROJECT_DIR="$HOME/ai4math-lean-project"
export AI4MATH_LEAN_TIMEOUT_SECONDS=180
```

Then call the backend:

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

Include the `X-AI4Math-API-Key` header when
`AI4MATH_REQUIRE_API_KEY=true`. The product API key is separate from
`OPENAI_API_KEY` and must not be logged, committed, or copied into reports.

For the odd-sum smoke case, the expected parser-stable Lean shape is:

```lean
import Mathlib

set_option autoImplicit false

theorem sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
```

Do not treat a candidate using `∑ k in Finset.range n, ...` or `ℕ` as the
preferred smoke baseline for this case; keep the generated candidate on
`.sum` method syntax with `Nat`.

Expected shape: `task_id`, `status`, and either candidate/validation details or
a provider error recorded on the task. If a provider error is returned, check
the key, model access, quota, whether `AI4MATH_OPENAI_BASE_URL` is required for
the key, and whether Uvicorn inherited the intended environment. Do not enable
Loogle for this smoke test.

The current live-validated backend result for this odd-sum path is:
`status = HUMAN_REVIEW`, Lean `classification = PASS_WITH_SORRY`,
`validation_verdict = HIGH_CONFIDENCE`, human accept returning
`task_status = HUMAN_ACCEPTED`, and a later similar request retrieving the
accepted theorem with source `trusted_db`. UUIDs are run-specific and should be
treated as placeholders in documentation.

If canonicalization, normalization, and formalization all return provider JSON
but the final response is rejected with `lean_check_result.status = TIMEOUT`,
the live provider path is connected and the remaining blocker is local Lean
checking. `import Mathlib` can take longer than the default 30 seconds on a
first check or cold cache. For live smoke tests, set
`AI4MATH_LEAN_TIMEOUT_SECONDS=120` or `180`; TIMEOUT remains a failed Lean hard
gate and must not be treated as a pass. On WSL, a project under `/mnt/d` can be
slower than one under the Linux filesystem. If Lean remains consistently slow,
prefer a prepared Lean project/cache under a Linux path such as `$HOME/...` and
point `AI4MATH_LEAN_PROJECT_DIR` there. Do not migrate directories as part of a
smoke test. The setup commands and a direct `lake env lean Candidate.lean`
smoke file are documented in `docs/lean-runtime-architecture.md`.

## Product/User Behavior

- End users call `/formalize` without providing an OpenAI key.
- Public website deployments can set `AI4MATH_REQUIRE_API_KEY=false` so users
  submit only a math problem. In that mode, enable
  `AI4MATH_RATE_LIMIT_ENABLED=true`; the limiter buckets by client host/IP.
- Controlled/internal deployments set `AI4MATH_REQUIRE_API_KEY=true` and
  provide comma-separated product API keys in `AI4MATH_API_KEYS`.
- Controlled requests then use `X-AI4Math-API-Key`; these product keys are not
  OpenAI keys and should not be stored in responses, logs, database rows, or
  reports.
- `AI4MATH_RATE_LIMIT_ENABLED=true` enables in-memory rate limiting by
  product API key, or by client host/IP when product API auth is disabled.
- API responses must never include `OPENAI_API_KEY`.
- Logs, errors, database rows, and reports must never include the full key.
- If a key leaks, revoke/rotate it immediately.
- The in-memory rate limiter is single-process. Multi-worker or multi-instance
  production should enforce limits through a gateway, reverse proxy, or
  Redis-backed service.

See `docs/product-deployment-safety.md` for endpoint coverage and deployment
safety details.

## Production Deployment Notes

Do not use a repo-local `.env.local` for production. Prefer deployment-managed
secrets:

```text
systemd EnvironmentFile=/etc/ai4math/ai4math.env
Docker --env-file /path/to/ai4math.env
Kubernetes Secret or cloud secret manager injected as environment variables
```

These secret files must not enter the Git repository.

## Cleanup

Stop Uvicorn:

```text
Ctrl+C
```

Clean temporary shell state:

```bash
unset OPENAI_API_KEY
unset AI4MATH_LLM_PROVIDER
```

`.env.local` may remain on the developer machine as the backend secret file,
but it must not be committed.

## Troubleshooting

### `OPENAI_API_KEY` Unset

Reload `.env.local` in the same shell that starts Uvicorn:

```bash
set -a
source .env.local
set +a
```

### `401 invalid_api_key`

Check that the backend project key was copied correctly. If the key works in
another application or gateway but not against the default endpoint, compare the
other application's `base_url` and model configuration and set
`AI4MATH_OPENAI_BASE_URL` accordingly. Do not paste the full key into logs or
chat. If the key may have leaked, revoke/rotate it.

### Model Not Found Or Access Denied

Confirm `AI4MATH_OPENAI_MODEL` is available to the backend project or
OpenAI-compatible provider. For gateway-backed keys, set both the provider's
OpenAI-compatible `AI4MATH_OPENAI_BASE_URL` and its accepted model name.

### Quota Or Rate Limit

Check the backend project billing, quota, and rate limits. Add application auth
and rate limiting before exposing the server-side key to broad user traffic.

### Uvicorn Still Uses Old Key

Stop Uvicorn with `Ctrl+C`, reload `.env.local`, run the safe key check, and
restart Uvicorn.

### Key Was Committed Or Printed

Revoke/rotate the key immediately. Remove the secret from Git history or logs
using an appropriate secret-removal process.

### Codex Key Confused With Backend Key

Use separate shell environments. The Codex key is for this coding assistant
environment; the AI4Math backend key is the server-side project secret read by
the backend process. Restart the backend after correcting the environment.

## Scope Confirmation

- This does not change the Codex API key.
- This does not require end users to bring their own key.
- This does not enable Loogle.
- This does not require frontend changes.
- This does not implement proof generation.
- This does not run live OpenAI automatically.
