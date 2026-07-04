# AI4Math Documentation Map

This directory describes the current AI4Math theorem-statement formalization
system. Treat code, configuration, tests, and the `PROJECT_STATUS.md` Current
section as the source of truth when a historical note disagrees with current
behavior.

AI4Math translates Chinese or English mathematical statements into Lean 4 /
Mathlib theorem statements with a `by sorry` proof placeholder. It is not a
proof generator. The trusted path is:

```text
formalize -> LLM -> Lean PASS_WITH_SORRY -> semantic validation
  -> human review -> accepted_formalizations -> trusted retrieval
```

`HIGH_CONFIDENCE` is a review verdict, not a trusted write. Only human accept
creates `accepted_formalizations`.

## Current Core Documents

- `../README.md`: quick start, API overview, frontend entry points, and links
  to deeper operations docs.
- `../PROJECT_STATUS.md`: authoritative project status. Use its Current and
  Deferred sections to resolve roadmap or deployment questions.
- `architecture.md`: module boundaries, trust boundaries, queue/rate-limit
  boundaries, and observability model.
- `pipeline.md`: stage order and per-stage contracts, including base
  normalization plus probability/random-walk enrichment.
- `validation.md`: Lean hard gates, semantic validation, scoring, issue
  taxonomy, fake-predicate guard, and offline semantic audit commands.
- `database.md`: SQLAlchemy/Alembic schema contract, SQLite local/dev behavior,
  DB-backed queue table, and trusted write rules.
- `semantic-ir.md`: Semantic IR schema, prompt/runtime use, hard-theorem audit,
  and semantic-IR retrieval behavior.
- `retrieval.md`: trusted retrieval, optional external Loogle evidence, and
  semantic-IR-aware retrieval planning.
- `lean-runtime-architecture.md`: Lean checker backends, import strategy,
  direct `lean` fast path, benchmark helpers, and current rollback options.
- `vps-deployment.md`: primary single-Ubuntu-VPS Docker Compose deployment and
  update runbook.
- `ops-runbook.md`: routine operations only: health checks, logs, backups,
  restore outline, and non-live ingress checks.
- `product-deployment-safety.md`: public/controlled access modes, product API
  keys, rate limiting, logging/redaction, and diagnostics safety.
- `server-side-openai-key.md`: provider-key setup and local/live provider smoke
  guidance. It intentionally does not cover deployment access policy in full.
- `single-machine-deployment.md`: local single-host/manual runbook for
  operators not using the VPS Docker Compose path.
- `offline-demo-runbook.md`: mock/offline demo and regression flow. It does
  not use real providers, Loogle, or a live Lean cache.

## Historical Material

Earlier implementation-plan and phase-specific runbook content has been folded
into the current documents above. Historical phase names such as P2C/P3/P4 may
remain where they identify test fixtures, benchmark helpers, migrations, or
previously verified operator evidence. They should not be read as the active
roadmap unless the Current or Deferred section in `PROJECT_STATUS.md` says so.

Runtime prompts under `app/llm/prompts/*.md` are not general documentation.
They are versioned runtime inputs and must not be deleted during documentation
cleanup.
