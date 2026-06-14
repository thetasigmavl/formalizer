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
- provider or malformed-response failures during validation become `unknown`,
  not semantic mismatch
- `ambiguous_original` becomes `ambiguous_or_underspecified`
- `wrong_conclusion`, `wrong_domain`, `wrong_object_model`, `off_by_one`,
  `wrong_quantifier`, `stronger_statement`, `weaker_statement`,
  `missing_assumption`, or `extra_assumption` becomes `semantic_mismatch`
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
- `benchmarks/datasets/semantic_reliability_extended.jsonl`
- `benchmarks/datasets/hard_theorem_formalization.jsonl`

These are small offline fixtures for runner and metrics testing. The semantic
validation smoke dataset is a label-calibration set for drift categories such
as wrong domain, missing assumptions, stronger statements, off-by-one
indexing, wrong conclusions, and ambiguity. The P3C semantic reliability smoke
dataset is calibrated for the regression gate and covers correct, wrong
domain, wrong conclusion, stronger statement, missing assumption, off-by-one,
ambiguous original, hard-gate failure, and group/monoid wrong-object-model
cases. It is not a proof benchmark and is not run by default. These files are
not the full curated benchmark set.

Use `semantic_reliability_smoke.jsonl` for a fast
`--fail-on-semantic-regression` check. Use
`semantic_reliability_extended.jsonl` for P3D/P3E/P3F/P3G semantic reliability
coverage. The extended dataset covers correct, ambiguous/underspecified,
wrong-domain, wrong-conclusion, wrong-quantifier, off-by-one,
missing-assumption, extra-assumption, stronger/weaker statement,
wrong-object-model, and hard-gate-failure categories. It includes the
regression family around "The sum of the first n odd numbers is n squared",
"first n positive odd integers", and "first n positive integers", including
extra `(hn : 0 < n)`, Nat-to-Int/Real drift, `Finset.range (n + 1)`,
all-numbers-instead-of-odd, and product-instead-of-sum candidates.
`semantic_validation_smoke.jsonl` is kept as a drift-label reference set and is
not calibrated to pass the gate under the generic mock runner.

`hard_theorem_formalization.jsonl` is a P7A/P7B hard-theorem semantic IR
benchmark, not a pipeline smoke set. It currently has 26 nontrivial cases
across number theory, combinatorics, graph theory, real analysis, topology,
probability/random walks, measure theory, linear algebra, abstract algebra,
and order/lattice theory. Rows include expected canonical text, structured
semantic IR, Lean shape/import hints, ambiguity notes, and acceptance notes.
Validate this dataset with `--validate-ir-only`, and run the P7F semantic
drift gate with `--audit-semantic-ir`. Do not send it through the mock
pipeline runner as if expected Lean statements were available.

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

P3C added an explicit offline regression gate, and P3D-G extended it for the
larger semantic reliability corpus:

```bash
.venv/bin/python -m benchmarks.runner \
  --dataset benchmarks/datasets/semantic_reliability_extended.jsonl \
  --fail-on-semantic-regression
```

`--fail-on-p3-regression` is an equivalent stricter P3 alias. The gate is
opt-in. By default the runner writes reports and exits with the existing
behavior. With either gate flag, it exits nonzero when any labeled semantic
case has a false accept, an `unknown` actual label, a false reject of a
semantically correct case, a known mismatch with `HIGH_CONFIDENCE`, a semantic
label match rate below `1.0`, or an expected category match rate below `1.0`.

For hard-theorem semantic IR validation only:

```bash
.venv/bin/python -m benchmarks.runner \
  --dataset benchmarks/datasets/hard_theorem_formalization.jsonl \
  --validate-ir-only
```

This path reads and validates the JSONL/IR schema only. It does not create a
pipeline, run Lean, call providers, call Loogle, or use external retrieval.

For the hard-theorem semantic drift audit gate:

```bash
.venv/bin/python -m benchmarks.runner \
  --dataset benchmarks/datasets/hard_theorem_formalization.jsonl \
  --audit-semantic-ir \
  --output /tmp/hard_theorem_audit.json
```

This path audits expected IR, semantic retrieval plans, formalizer prompt
payloads, and synthetic repair prompt payloads. It checks that complex theorem
structure such as quantifiers, object domains, required assumptions,
measurability/probability-space signals, topology/graph/algebra/order/lattice
signals, Mathlib hints, Lean shape hints, and Polya random-walk dimension plus
recurrence/transience split metadata are preserved. It uses mocks and local
schema objects only: no live provider, live Lean, Loogle, Mathlib search, or
network access is required. The command returns exit code `1` when audit
failures exist and writes a compact JSON report with per-case issues,
warnings, and checked signals.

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
match rate, false accepts/rejects, unknown-label count, known-mismatch
`HIGH_CONFIDENCE` count, semantic confusion matrix, per-category pass/fail
summary, expected category match rate, and error category counts.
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
the validation verdict is `REJECTED`.

`semantic_per_category_summary` records the expected, matched, failed, and
match-rate totals for each expected drift category.

Generated files under `benchmarks/reports/` are ignored by git. Keep fixture
datasets checked in; do not commit generated reports.

Validation reports may include P3A.4 `mathlib_context` metadata from the
offline fixture resolver. The benchmark runner does not need to expand per-case
reports with this context; semantic drift metrics still come from
`issue_taxonomy` and legacy `detected_drifts`, and offline benchmark runs do
not call live Mathlib, Lean, Loogle, network, or provider resolvers.
