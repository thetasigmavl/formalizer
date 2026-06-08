# P3A Semantic Reliability Runbook

## Goal

P3A reduces the unexplained failure mode where a Lean theorem statement passes
with `by sorry` but does not match the natural-language mathematical intent.
It makes semantic validation more reproducible and reviewer-readable. It does
not prove theorem statements correct.

## Implemented Offline Toolchain

P3A includes:

- normalized issue taxonomy with `issue_taxonomy`,
  `primary_rejection_reason`, and `review_summary`
- offline semantic validation audit harness
- deterministic `aria_scorer_v0` diagnostics
- benchmark semantic labels for calibration datasets
- curated number-theory and group-theory semantic audit fixtures
- offline Mathlib context fixture resolver
- context-aware diagnostics that cite resolved context tags
- P3B offline concept/dependency diagnostics over fixture concept metadata
- CLI report generation for JSON and Markdown audit artifacts

## Run The Audit

Default run prints a compact summary and writes no files:

```bash
.venv/bin/python -m app.validation.audit_cli
```

Write reports:

```bash
.venv/bin/python -m app.validation.audit_cli \
  --json-output benchmarks/reports/p3a-semantic-audit.json \
  --markdown-output benchmarks/reports/p3a-semantic-audit.md \
  --include-context-summary \
  --include-concept-summary
```

Include full per-case validation reports in JSON:

```bash
.venv/bin/python -m app.validation.audit_cli \
  --json-output benchmarks/reports/p3a-semantic-audit-full.json \
  --include-validation-report
```

Fail CI or local scripts when curated calibration breaks:

```bash
.venv/bin/python -m app.validation.audit_cli --fail-on-audit-failure
```

Generated files under `benchmarks/reports/` are ignored by git.

## Read The Report

Important top-level fields:

- `total_cases`: number of curated audit fixtures run
- `passed_cases` / `failed_cases`: fixture calibration pass/fail counts
- `expected_category_match_rate`: fraction of expected semantic categories
  found in the validation output
- `category_counts`: detected semantic issue category frequencies
- `verdict_counts`: production validation verdict frequencies under mocked
  audit inputs

Important per-case fields:

- `detected_categories`: categories found in `issue_taxonomy` or legacy
  `detected_drifts`
- `primary_rejection_reason`: first blocking issue by validation priority, if
  any
- `validation_report.issue_taxonomy`: normalized issue list with category,
  severity, source, message, and evidence
- `validation_report.semantic_diagnostics`: deterministic diagnostic metadata
  and warnings
- `validation_report.mathlib_context`: offline fixture context for extracted
  Lean symbols
- `validation_report.concept_diagnostics`: P3B metadata comparing expected
  concepts from normalized intent with actual concepts from Lean/context,
  including missing/extra concepts, stronger/weaker concepts, dependency
  warnings, model mismatch warnings, notes, and a compact summary

Use `--include-context-summary` for Markdown reports when reviewers need a
compact view of resolved symbols such as `Finset.range`, `Group`,
`CommGroup`, or unresolved symbols.

Use `--include-concept-summary` for Markdown reports when reviewers need a
compact view of expected, actual, and missing concepts plus dependency/model
warning counts. This remains report metadata only and does not affect audit
category calibration.

## Safety Boundary

The P3A offline audit uses `MockLLMProvider` responses and fake Lean results.
It does not:

- call live OpenAI, OpenAI-compatible, or other provider APIs
- call `/formalize`
- run Lean, Lake, Mathlib, or `lake env lean`
- call Loogle, LeanSearch, local Mathlib search, or network services
- read `.env.local`, `.env.production`, or API keys
- change `score_validation` thresholds or final verdict logic
- bypass or weaken Lean hard gates in production
- write trusted examples or bypass human review
- generate proofs

`TIMEOUT`, `SYNTAX_ERROR`, nonzero Lean exits, and checker crashes remain
failed hard gates in production. The audit harness only supplies fake Lean
results to exercise validation behavior offline.

## Current Limits

- `mathlib_context` is a small fixture resolver, not real Mathlib metadata.
- `aria_scorer_v0` diagnostics are heuristic reviewer metadata, not a proof.
- `concept_diagnostics` uses a fixture concept graph, not a real Mathlib
  dependency graph.
- Complex semantic equivalence still requires human review.
- The toolchain is calibrated mainly on MVP number-theory and group-theory
  fixtures.
- P3A does not reduce Lean/Mathlib runtime latency.

## Next Stage

P3B now adds the offline concept/dependency diagnostics layer while keeping the
same theorem-statement-only and human-review boundaries. A future real local
Mathlib metadata or dependency resolver is separate opt-in work and needs its
own design, safety gates, offline tests, and rollback path.
