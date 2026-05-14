# Project Status

## Completed

- Phase 1: Lean checker adapter.
- Phase 2: LLM abstraction with mock provider.
- Phase 3: FastAPI `/formalize` endpoint with in-memory pipeline skeleton.
- Phase 3.5: OpenAI provider abstraction and error handling implemented; real API key validation remains pending.
- Phase 4: database persistence.
- Phase 5: semantic validation infrastructure with hard gates, hidden-assumption
  checks, round-trip backtranslation, critic validation, and normalized scoring.
- Phase 6: human review accept/reject API. Human accept is the only path that
  writes `accepted_formalizations`, the trusted layer.
- Phase 7: trusted-example retrieval MVP. The pipeline retrieves only from
  human accepted formalizations, stores `retrieved_candidates`, and passes
  compressed `trusted_db` context to the formalizer.
- Phase 8: optional Loogle external retrieval integration. External retrieval
  is disabled by default, runs after trusted DB retrieval when enabled,
  normalizes results into `retrieved_candidates`, persists raw payloads, and
  passes only compressed context to the formalizer. Timeout/error failures are
  recorded as retrieval warnings and do not stop the pipeline.
- Phase 9: benchmark runner MVP. Local JSONL datasets can be run through the
  formalization pipeline with mock LLM, fake Lean checker, in-memory
  persistence, and disabled external retrieval by default. Reports include
  reproducible runner config, aggregate metrics, and per-case results.
- Production server-side LLM provider configuration hardening: backend OpenAI
  provider config supports optional OpenAI-compatible `base_url`, organization,
  and project settings without requiring end-user keys.
- Live OpenAI-compatible provider smoke reached the backend successfully in a
  user-controlled run: the server-side key, compatible `base_url`, model,
  canonicalizer, normalizer, and formalizer all returned JSON. The remaining
  smoke blocker observed in that run was local Lean checker timeout on
  `import Mathlib`, not provider configuration.
- Lean checker timeout is configurable with `AI4MATH_LEAN_TIMEOUT_SECONDS`.
  The default remains 30 seconds; live Mathlib smoke checks should use 120 or
  180 seconds on slower WSL or cold-cache setups.
- Lean checker project location is configurable with
  `AI4MATH_LEAN_PROJECT_DIR`. The default remains the checked-in
  `app/lean/project`, but WSL live smoke should use a prepared Linux-filesystem
  project/cache such as `$HOME/ai4math-lean-project` rather than a `/mnt/d`
  Windows filesystem path. The checker validates that the configured path
  exists and looks like a Lake project before running `lake env lean`.
- Productization Phase A: API access control, rate limiting, and deployment
  safety. The backend can require product API keys through
  `X-AI4Math-API-Key`, protects formalization/candidate/review endpoints, keeps
  `/health` public, and includes optional single-process in-memory rate
  limiting. End users still do not provide OpenAI keys.
- Live formalizer parser-stability hardening: the formalizer prompt, mock
  baseline, tests, and examples now prefer `(Finset.range n).sum (fun k => ...)`
  with `Nat` for the odd-sum MVP target, and avoid `∑ k in Finset.range n, ...`
  as the primary generated form.

## Current

- Use the mock LLM provider by default for Phase 9 benchmark tests.
- Do not continue OpenAI API key investigation in this phase.
- Current live `/formalize` focus: keep the real provider path connected while
  resolving Lean `SYNTAX_ERROR` failures from unstable finite-sum syntax.
- Local MVP database target: SQLite via `AI4MATH_DATABASE_URL`, defaulting to
  `sqlite:///./ai4math.db`.
- Unit tests use fake external retrieval clients only and do not access the
  real Loogle service.
- Benchmark smoke datasets are checked in under `benchmarks/datasets/`.
  Generated benchmark reports belong under `benchmarks/reports/` and are
  ignored by git.
- Offline MVP demo instructions live in `docs/offline-demo-runbook.md`.
- Server-side OpenAI key setup is documented in
  `docs/server-side-openai-key.md`; `.env.local.example` is a non-secret
  template only.
- Live Lean checker setup for WSL/Linux filesystem performance is documented
  in `docs/lean-live-checker-setup.md`. This is separate from provider/key
  setup; `TIMEOUT` remains a failed Lean hard gate.
- Product deployment safety is documented in
  `docs/product-deployment-safety.md`. Pending production server-side LLM work:
  repeat live provider smoke after increasing the Lean checker timeout and add
  deployment-managed secret provisioning.

## Deferred

- pgvector and embedding retrieval.
- LeanSearch.
- Live Loogle external search smoke test.
- Local Mathlib search.
- Frontend.
- Proof generation.
- Alembic/PostgreSQL hardening.
- Official OpenAI endpoint smoke test.
- OAuth/full user accounts, billing, and distributed Redis/gateway rate
  limiting.
