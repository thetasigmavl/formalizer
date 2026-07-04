# AI4Math Frontend

The AI4Math frontend is a local/public review and submission UI for the
theorem-statement formalizer. Phase 1, 1.5, and 1.6 remain useful historical
milestones for the local workbench and live-smoke path, but the current UI is
not just an attachment to an early backend prototype. It is built with Vite,
React, and TypeScript.

## Run Locally

Start the backend from the repository root:

```bash
python3 -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Start the frontend:

```bash
cd frontend
npm install
npm run dev
```

The app defaults to:

```text
API base URL: http://127.0.0.1:8000
Vite dev URL: http://127.0.0.1:5173
```

The workbench can be used for local live smoke of backend online status,
formalization results, normalized intent interpretation notes, retrieval
evidence, candidate detail, validation summary, and human accept/reject review
controls. Do not enter real keys unless you are running a deliberate local
protected-backend smoke; never commit keys.

## Public Mode

Build public website mode when users should submit problems without entering a
product API key:

```bash
VITE_AI4MATH_PUBLIC_MODE=true npm run build
```

Public mode hides API base URL, product API key, language, and domain controls.
It uses the build-time API base URL when provided, otherwise the current site
origin; it does not read or write stored API base URL or product key values from
browser `localStorage`, and it does not send `X-AI4Math-API-Key`. Language and
domain hints are omitted so the backend can auto-detect English/Chinese input
and run with broad domain handling. The backend must use server-side provider
credentials and should be configured with:

```text
AI4MATH_REQUIRE_API_KEY=false
AI4MATH_RATE_LIMIT_ENABLED=true
```

If public mode receives `401`, the backend is still configured to require a
product API key. If it receives `429`, the public rate limit was exceeded.
Never expose `OPENAI_API_KEY`, `AI4MATH_API_KEYS`, or provider credentials
through frontend env variables.

## Controlled Mode Product API Key

If the backend has `AI4MATH_REQUIRE_API_KEY=true`, enter the AI4Math product
API key in the UI. This key is for calling the AI4Math backend. It is not
`OPENAI_API_KEY`, and the frontend must never receive or store a server-side
OpenAI key.

Do not commit real product API keys. The local UI stores the entered product
API key in browser `localStorage` for developer convenience only.

## Scope

The frontend calls the existing backend API:

- `GET /health`
- `POST /formalize`
- `GET /formalize/{task_id}`
- `GET /candidates/{candidate_id}`
- `POST /review/{candidate_id}/accept`
- `POST /review/{candidate_id}/reject`

It does not generate proofs, does not bypass Lean checking, and does not write
trusted data except through the backend human review accept endpoint.
Public mode hides reviewer controls; controlled mode keeps them available.

## Build

```bash
npm run build
```

Generated `dist/` output and `node_modules/` are ignored by git.

## Container Static Server

`frontend/Dockerfile` builds the frontend and serves `dist/` with nginx on port
80. It does not include provider or product keys. Public mode is selected at
build time through the non-secret build arg `VITE_AI4MATH_PUBLIC_MODE=true`;
controlled mode sets it false and keeps the workbench connection controls
available.
