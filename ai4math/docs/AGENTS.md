# Documentation Agent Guide

`docs` contains project design notes, architecture diagrams, prompt rationale,
benchmark descriptions, and implementation decisions.

## Required Docs

Create these documents as the project develops:

```text
architecture.md
pipeline.md
validation.md
database.md
retrieval.md
benchmark.md
review-ui.md
decisions.md
```

## Documentation Priorities

Document:

- what the system guarantees
- what it does not guarantee
- why Lean type-checking is not enough
- how human review promotes candidates to trusted examples
- how prompt versions and validation reports are stored
- how retrieval sources are ranked

## Decision Log

Use `decisions.md` to record architectural decisions such as:

- chosen database
- chosen queue
- chosen Lean checking method
- prompt schema changes
- validator threshold changes
- trust-level changes

Each decision should include:

- date
- decision
- reason
- alternatives considered
- consequences

