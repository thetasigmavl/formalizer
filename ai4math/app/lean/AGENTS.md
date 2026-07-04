# Lean Layer Agent Guide

`app/lean` owns Lean project setup, candidate sanitization, Lean execution, and
Lean output parsing. It does not decide semantic equivalence.

## Current Checking Strategy

Maintain a local Lean 4 + Mathlib project under:

```text
app/lean/project/
```

The default checker backend is `subprocess`. Candidate files are sanitized,
written under `.ai4math_tmp/candidate_*/Candidate.lean`, and checked with real
Lean. Init-safe statements may use direct `lean`; other statements use:

```text
lake env lean Candidate.lean
```

`AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback` is the current
default/recommended import strategy. `AI4MATH_LEAN_IMPORT_STRATEGY=mathlib`
is the rollback override. Do not run with `--noSorry` because the current
theorem-statement formalizer intentionally checks statements with `sorry`.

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
- contain proof content beyond the placeholder in the current
  theorem-statement formalizer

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

The current default starts a subprocess per candidate. The `worker` backend is
an opt-in protocol/isolation experiment that requires
`AI4MATH_LEAN_WORKER_COMMAND`; it is not a proven warm Mathlib latency fix.
Future warm worker/service designs must preserve isolation, timeout behavior,
diagnostic parity, and the rule that only `PASS_WITH_SORRY` passes the Lean
hard gate.

## Reproducibility

Store:

- Lean version
- Mathlib commit or dependency lock
- command used
- timeout
- stdout
- stderr
- normalized error classification
