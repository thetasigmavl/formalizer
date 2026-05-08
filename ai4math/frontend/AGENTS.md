# Frontend Agent Guide

The frontend is a review and inspection interface, not a marketing site. Build
the actual workflow first.

## Primary Screens

1. Submit problem
2. Task status
3. Candidate comparison
4. Validation report
5. Human accept or reject
6. Trusted database browser

## Review UI Requirements

The reviewer must see:

- original problem
- canonical English
- normalized intent
- formal choices
- generated Lean theorem
- validation score
- hard gate results
- round-trip paraphrase
- critic warnings
- retrieved supporting candidates
- accept and reject controls

Do not show only Lean code. The goal is to reduce human review cost by showing
why the statement is believed to preserve intent.

## Interaction Rules

- Accepting a candidate must call the backend review accept endpoint.
- Rejecting a candidate must require a short reason.
- Make validation warnings visible.
- Clearly distinguish high-confidence from human-accepted.

## Design Rules

This is a technical review tool. Prefer dense, readable layouts over decorative
landing pages. Use tables, tabs, code blocks, and side-by-side comparison.

Suggested layout:

```text
left: original/canonical/intent
right: Lean theorem and validation report
bottom: retrieved candidates and reviewer action
```

