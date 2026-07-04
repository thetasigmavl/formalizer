# Documentation Agent Guide

`docs` contains project design notes, architecture diagrams, operational
runbooks, deployment safety notes, and current/historical implementation
context.

## Required Current Docs

Keep these documents current:

```text
README.md
architecture.md
pipeline.md
validation.md
database.md
retrieval.md
semantic-ir.md
lean-runtime-architecture.md
vps-deployment.md
product-deployment-safety.md
```

## Documentation Priorities

Document:

- what the system guarantees
- what it does not guarantee
- why Lean type-checking is not enough
- how human review promotes candidates to trusted examples
- how prompt versions and validation reports are stored
- how retrieval sources are ranked

## Decision Context

Use `PROJECT_STATUS.md` Current/Deferred sections and `docs/README.md` as the
active documentation map. Historical phase names may remain in status notes,
benchmark helpers, and migration names, but should not be treated as the
active roadmap unless Current says so.

When documenting architectural decisions, include:

- chosen database
- chosen queue
- chosen Lean checking method
- prompt schema changes
- validator threshold changes
- date
- decision
- reason
- alternatives considered
- consequences
