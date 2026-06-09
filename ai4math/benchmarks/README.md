# Benchmarks

The Phase 9 benchmark runner measures statement formalization quality, not
proof generation. It reads local JSONL datasets, runs the existing
`FormalizationPipeline`, and writes reproducible reports with aggregate metrics
and per-case results.

## Input Schema

Each JSONL line is one benchmark case:

```json
{
  "id": "nt_sum_first_n_odd_numbers_en",
  "domain": "number_theory",
  "language": "en",
  "problem": "The sum of the first n odd numbers is n squared.",
  "expected_concepts": ["Nat", "Finset.range", "odd numbers"],
  "expected_lean_contains": [
    "(n : Nat)",
    "(Finset.range n).sum (fun k => 2 * k + 1)",
    "n ^ 2"
  ],
  "notes": "Use parser-stable .sum syntax over Finset.range n."
}
```

Required fields are `id`, `domain`, `language`, and `problem`.
`expected_concepts`, `expected_lean_contains`, and `notes` are optional.
`expected_lean_contains` is checked as a benchmark warning signal; it is not a
semantic correctness proof.

Semantic calibration labels are also optional:

```json
{
  "expected_semantic_label": "semantically_correct",
  "expected_drift_categories": ["wrong_domain", "missing_assumption"],
  "expected_validation_verdict": "REJECTED"
}
```

Allowed P3C semantic labels are:

- `semantically_correct`
- `semantic_mismatch`
- `ambiguous_or_underspecified`
- `hard_gate_failure`
- `unknown`

`expected_semantic_label` is optional and backward-compatible. Old datasets
without it still run and are excluded from semantic-label denominators. These
labels are for offline benchmark calibration and regression gating only. They
are not proofs, do not replace Lean checking, do not change production
validation thresholds, and do not promote any candidate to the trusted
database.

The runner derives `actual_semantic_label` from the validation report, final
validation verdict, issue taxonomy, and Lean status:

- non-`PASS_WITH_SORRY` Lean status or explicit hard-gate failure becomes
  `hard_gate_failure`
- `ambiguous_original` becomes `ambiguous_or_underspecified`
- `wrong_conclusion`, `wrong_domain`, `wrong_object_model`, `off_by_one`,
  `stronger_statement`, `missing_assumption`, or `extra_assumption` becomes
  `semantic_mismatch`
- `HIGH_CONFIDENCE` with no prior issue becomes `semantically_correct`
- otherwise the label is `unknown`

P3B `concept_diagnostics` remains report-only metadata and is not folded into
`issue_taxonomy` by default. The benchmark label logic uses the same
validation report fields already produced by P3A/P3B and does not alter
production verdict behavior.

## Checked-In Smoke Datasets

- `benchmarks/datasets/number_theory_smoke.jsonl`
- `benchmarks/datasets/group_theory_smoke.jsonl`
- `benchmarks/datasets/semantic_validation_smoke.jsonl`
- `benchmarks/datasets/semantic_reliability_smoke.jsonl`

These are small offline fixtures for runner and metrics testing. The semantic
validation smoke dataset is a label-calibration set for drift categories such
as wrong domain, missing assumptions, stronger statements, off-by-one
indexing, wrong conclusions, and ambiguity. The P3C semantic reliability smoke
dataset is calibrated for the regression gate and covers correct, wrong
domain, wrong conclusion, stronger statement, missing assumption, off-by-one,
ambiguous original, hard-gate failure, and group/monoid wrong-object-model
cases. It is not a proof benchmark and is not run by default. These files are
not the full curated benchmark set.

Use `semantic_reliability_smoke.jsonl` for `--fail-on-semantic-regression`.
`semantic_validation_smoke.jsonl` is kept as a drift-label reference set and is
not calibrated to pass the gate under the generic mock runner.

## Running

Default runs are hermetic: mock LLM provider, fake Lean checker, in-memory
repository, and disabled external retrieval. They do not require an OpenAI key,
Loogle/network access, or a Lean cache.

```bash
.venv/bin/python -m benchmarks.runner \
  --dataset benchmarks/datasets/number_theory_smoke.jsonl
```

Optional filters:

```bash
.venv/bin/python -m benchmarks.runner \
  --dataset benchmarks/datasets/group_theory_smoke.jsonl \
  --domain group_theory \
  --limit 1 \
  --output benchmarks/reports/group_theory_smoke.json \
  --markdown-output benchmarks/reports/group_theory_smoke.md
```

`--real` opts into the configured application pipeline and may use real
providers or Lean depending on environment settings. Do not use `--real` for
offline CI.

When `--output` is omitted, the JSON report defaults to
`benchmarks/reports/<dataset-stem>.json`.

P3C adds an explicit offline regression gate:

```bash
.venv/bin/python -m benchmarks.runner \
  --dataset benchmarks/datasets/semantic_reliability_smoke.jsonl \
  --fail-on-semantic-regression
```

The gate is opt-in. By default the runner writes reports and exits with the
existing behavior. With `--fail-on-semantic-regression`, it exits nonzero when
any labeled semantic case has a false accept, an `unknown` actual label, or a
semantic label match rate below `1.0`.

## Report

JSON reports include:

- `timestamp`
- `dataset_path`
- `runner_config`
- `metrics`
- `per_case_results`

Metrics include total/completed/failed cases, Lean pass count/rate, validation
verdict counts, human-review/high-confidence/rejected counts, average
validation score, expected-fragment pass count/rate, semantic label counts and
match rate, false accepts/rejects, unknown-label count, semantic confusion
matrix, and error category counts.
`completed_cases` means the pipeline returned a task record for the case;
`failed_cases` means the runner caught an unexpected per-case exception.
Rejected formalizations are counted through `validation_verdict_counts` and
`rejected_count`. `lean_pass_rate` uses `total_cases` as the denominator and is
`null` for empty datasets. `average_validation_score` averages cases that have
a numeric validation score and ignores cases without one. Cases without
`expected_lean_contains` are excluded from the expected-fragment denominator.
Cases without semantic labels or expected drift categories are excluded from
semantic-label and category-match denominators. The runner reports
`actual_semantic_label`, `semantic_label_match`, and `actual_drift_categories`
extracted from validation `issue_taxonomy` and legacy `detected_drifts`.

`semantic_false_accept_count` counts labeled cases where the expected semantic
label is not `semantically_correct` but the actual label is
`semantically_correct` or the validation verdict is `HIGH_CONFIDENCE`.
`semantic_false_reject_count` counts labeled cases where the expected label is
`semantically_correct` but the actual label is not `semantically_correct` or
the validation verdict is not `HIGH_CONFIDENCE`.

Generated files under `benchmarks/reports/` are ignored by git. Keep fixture
datasets checked in; do not commit generated reports.

Validation reports may include P3A.4 `mathlib_context` metadata from the
offline fixture resolver. The benchmark runner does not need to expand per-case
reports with this context; semantic drift metrics still come from
`issue_taxonomy` and legacy `detected_drifts`, and offline benchmark runs do
not call live Mathlib, Lean, Loogle, network, or provider resolvers.
