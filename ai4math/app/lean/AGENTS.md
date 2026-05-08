# Lean Layer Agent Guide

`app/lean` owns Lean project setup, candidate sanitization, Lean execution, and
Lean output parsing. It does not decide semantic equivalence.

## MVP Checking Strategy

Create a local Lean 4 + Mathlib project under:

```text
app/lean/project/
```

Check temporary candidate files with:

```text
lake env lean Candidate.lean
```

Do not run with `--noSorry` in the MVP because statement checking intentionally
uses `sorry`.

## Required Candidate Shape

The checker should accept candidates like:

```lean
import Mathlib

set_option autoImplicit false

theorem theorem_name (n : Nat) :
    SomeProp n := by
  sorry
```

## Hard Rejections

Reject Lean code containing:

```lean
axiom
constant
unsafe
opaque
set_option autoImplicit true
```

Also reject candidates that:

- do not contain a `theorem`
- use `example` as the main declaration
- define extra custom mathematical objects without explicit permission
- contain multiple unrelated theorem declarations
- contain proof content beyond the placeholder in the MVP

## Lean Result Parsing

Classify Lean output as:

```text
PASS_WITH_SORRY
SYNTAX_ERROR
UNKNOWN_IDENTIFIER
TYPE_MISMATCH
INSTANCE_SYNTHESIS_FAILED
IMPORT_ERROR
TIMEOUT
OTHER_ERROR
```

Only `PASS_WITH_SORRY` should pass the Lean hard gate.

## Performance

Initial implementation may start a new Lean process per candidate. Later,
replace this with a warm Lean server or worker pool if startup cost dominates.

## Reproducibility

Store:

- Lean version
- Mathlib commit or dependency lock
- command used
- timeout
- stdout
- stderr
- normalized error classification

