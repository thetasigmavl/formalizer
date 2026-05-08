# Validation Agent Guide

`app/validation` decides whether a Lean candidate is plausible enough for human
review. It combines hard gates and soft semantic checks. It never promotes a
candidate directly into the trusted database.

## Hard Gates

Required:

- Lean checker passed.
- Main declaration is `theorem`.
- No prohibited Lean constructs.
- No extra assumptions absent from normalized intent.
- No stronger typeclass assumptions unless required.
- The result is a proposition-level theorem statement.

Failure of a hard gate means the candidate is rejected or sent for repair.

## Hidden Assumption Check

Compare normalized intent against Lean binders. Examples:

Bad if original says "for every natural number n":

```lean
theorem foo (n : Nat) (h : 0 < n) : ...
```

Potentially bad if original says "for every group G":

```lean
theorem foo {G : Type*} [CommGroup G] : ...
```

because `CommGroup` is stronger than `Group`.

Accept typeclass assumptions that are necessary to represent the original
mathematical object, such as `[Group G]` for "a group G".

## Round-Trip Validation

Backtranslate Lean statement to natural language, then compare against
canonical English. Save:

- backtranslated statement
- equivalence verdict
- differences
- confidence

## LLM Critic

The critic should return:

```json
{
  "verdict": "PASS | FAIL | UNCERTAIN",
  "reasons": [],
  "detected_drifts": []
}
```

Drift categories:

```text
extra_assumption
missing_assumption
wrong_domain
wrong_quantifier
off_by_one
stronger_statement
weaker_statement
wrong_object_model
wrong_conclusion
```

## Small-Instance Testing

Where feasible, test small finite cases. This is useful for number theory and
some combinatorics. It is not a proof and must not replace semantic validation.

## Scoring

Suggested scoring:

```text
round_trip_equivalence: 0-30
critic_judgment:       0-25
retrieval_consistency: 0-20
small_instance_tests:  0-15
style_import_quality:  0-10
```

Hard gates must pass before soft scores are meaningful.

## Output

```json
{
  "candidate_id": "uuid",
  "hard_gates_passed": true,
  "score": 0.91,
  "verdict": "HIGH_CONFIDENCE",
  "report": {
    "warnings": [],
    "roundtrip": "...",
    "critic": {}
  }
}
```

