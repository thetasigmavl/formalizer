# Benchmarks Agent Guide

Benchmarks measure statement formalization quality. They are not proof
benchmarks.

## Current Smoke And Regression Benchmark Set

The historical initial target was 60 examples:

```text
number_theory: 40
group_theory: 20
```

Each example should have both English and Chinese forms when possible.

## Benchmark Record Shape

Use JSONL records:

```json
{
  "id": "nt_001",
  "domain": "number_theory",
  "difficulty": 1,
  "ambiguity": "medium",
  "zh": "前 n 个奇数之和等于 n 的平方。",
  "en": "The sum of the first n odd numbers is n squared.",
  "expected_lean_statement": "theorem ...",
  "notes": "Use parser-stable (Finset.range n).sum (fun k => ...) syntax."
}
```

## Metrics

Track:

- Lean type-check success rate
- high-confidence rate
- human acceptance rate among high-confidence candidates
- hidden-assumption failure rate
- average number of candidates generated
- average number of repair attempts
- failure categories by domain

Suggested smoke/regression goals:

```text
Lean type-check success rate >= 80%
Automatic high-confidence rate >= 50%
Human acceptance among high-confidence >= 85%
Average repair attempts <= 2
No hidden-assumption acceptance in reviewed samples
```

## Data Hygiene

Keep benchmark expected statements human-reviewed. Do not use raw synthetic data
as benchmark ground truth.
