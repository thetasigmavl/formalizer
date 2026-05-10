# Project Status

## Completed

- Phase 1: Lean checker adapter.
- Phase 2: LLM abstraction with mock provider.
- Phase 3: FastAPI `/formalize` endpoint with in-memory pipeline skeleton.
- Phase 3.5: OpenAI provider abstraction and error handling implemented; real API key validation remains pending.
- Phase 4: database persistence.

## Current

- Phase 5 has not started.
- Use the mock LLM provider by default for Phase 4 tests.
- Do not continue OpenAI API key investigation in this phase.
- Local MVP database target: SQLite via `AI4MATH_DATABASE_URL`, defaulting to
  `sqlite:///./ai4math.db`.

## Deferred

- Retrieval.
- Semantic validation.
- Frontend.
- Proof generation.
