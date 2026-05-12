# Product Deployment Safety

Productization Phase A adds the minimum access-control layer needed before the
AI4Math backend is exposed to real users. It protects the server-side LLM key
and reduces accidental or abusive API cost, without adding accounts, billing,
OAuth, Redis, or frontend work.

## Key Model

- End users do not provide `OPENAI_API_KEY`.
- The deployed backend owns `OPENAI_API_KEY` as a server-side secret.
- End users call the AI4Math backend with a product API key in:

```text
X-AI4Math-API-Key: replace-with-product-api-key
```

Product API keys are configured with `AI4MATH_API_KEYS`. They are separate from
the OpenAI key and must not be logged, stored in database rows, written to
reports, returned in responses, or committed to git.

## Environment Variables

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

`GET /health` remains public and returns:

```json
{"status":"ok"}
```

It does not return `OPENAI_API_KEY`, `AI4MATH_API_KEYS`, or provider endpoint
values.

## Rate Limiting

`AI4MATH_RATE_LIMIT_ENABLED=true` enables a single-process in-memory token
bucket limiter:

- If product API auth is enabled, the bucket identity is a SHA-256 digest of
  the product API key.
- If product API auth is disabled, the bucket identity is a SHA-256 digest of
  the client host/IP.
- Over-limit requests return `429` and include `Retry-After` when available.

This limiter is an MVP safety guard only. It is not shared across Uvicorn
workers, containers, or hosts. Multi-instance production deployments should put
rate limiting at an API gateway, reverse proxy, or Redis-backed service.

## Deployment Notes

- Store both `OPENAI_API_KEY` and `AI4MATH_API_KEYS` in deployment-managed
  secrets, not in the repository.
- Do not use `.env.local` for production. `.env.local` is a local developer
  convenience and must not be read, printed, summarized, or committed by
  automation.
- Keep `AI4MATH_LLM_PROVIDER=mock` for offline demos and tests.
- Keep external retrieval disabled unless deliberately testing it.
- Productization Phase A does not implement frontend, proof generation, OAuth,
  billing, Redis/distributed rate limiting, or live provider smoke tests.
