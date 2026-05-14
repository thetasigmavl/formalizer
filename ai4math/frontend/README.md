# AI4Math Frontend

Frontend Phase 1 is a local review workbench for the backend MVP. It is built
with Vite, React, and TypeScript.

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

## Product API Key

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

## Build

```bash
npm run build
```

Generated `dist/` output and `node_modules/` are ignored by git.
