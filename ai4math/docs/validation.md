# Validation

## Purpose

Validation checks whether a generated Lean theorem statement is both:

1. Lean-valid
2. faithful to the original mathematical intent

Lean type-checking alone is not enough. A theorem can compile while formalizing
a different statement.

## Validation Overview

```mermaid
flowchart TB
    C["Lean Candidate"] --> GATE["Hard Gates"]

    GATE --> H1["Lean type-check passes"]
    GATE --> H2["Main declaration is theorem"]
    GATE --> H3["No axiom / constant / unsafe"]
    GATE --> H4["No extra custom definitions"]
    GATE --> H5["autoImplicit false"]
    GATE --> H6["No hidden assumptions"]
    GATE --> H7["No stronger typeclass assumptions"]

    H1 --> SOFT["Soft Validation"]
    H2 --> SOFT
    H3 --> SOFT
    H4 --> SOFT
    H5 --> SOFT
    H6 --> SOFT
    H7 --> SOFT

    SOFT --> S1["Round-trip equivalence<br/>0-30"]
    SOFT --> S2["LLM critic judgment<br/>0-25"]
    SOFT --> S3["Retrieval consistency<br/>0-20"]
    SOFT --> S4["Small-instance tests<br/>0-15"]
    SOFT --> S5["Style/import quality<br/>0-10"]

    S1 --> TOTAL["Total Score"]
    S2 --> TOTAL
    S3 --> TOTAL
    S4 --> TOTAL
    S5 --> TOTAL

    TOTAL --> R1["score < 0.55<br/>REJECTED"]
    TOTAL --> R2["0.55 - 0.75<br/>NEEDS_REPAIR"]
    TOTAL --> R3["0.75 - 0.88<br/>HUMAN_REVIEW"]
    TOTAL --> R4[">= 0.88<br/>HIGH_CONFIDENCE + HUMAN_REVIEW"]
```

## Hard Gates

Reject candidates that violate any hard gate.

### Lean Check

The candidate must pass:

```text
lake env lean Candidate.lean
```

The only acceptable Lean warning for a generated theorem statement is the
expected `sorry` warning.

### Declaration Shape

Accept:

```lean
import Mathlib

set_option autoImplicit false

theorem some_name (...) : SomeProp := by
  sorry
```

Reject:

```lean
example ...
axiom ...
constant ...
unsafe ...
opaque ...
```

### Hidden Assumptions

Bad if the original says "for every natural number n":

```lean
theorem foo (n : Nat) (h : 0 < n) : ...
```

The assumption `h : 0 < n` was added and may weaken the theorem.

### Typeclass Strength

Bad if the original says "for every group G":

```lean
theorem foo {G : Type*} [CommGroup G] : ...
```

`CommGroup` is stronger than `Group` unless commutativity is explicit in the
problem.

Accept if the typeclass represents the original object:

```lean
theorem foo {G : Type*} [Group G] : ...
```

### Fake Predicate Abstraction

P8A adds a deterministic hard-domain semantic guard for Lean-passing theorem
statements that erase the theorem behind fresh predicate parameters. This is
especially important for probability/random-walk, topology, measure theory,
graph theory, and linear algebra statements where a fake abstraction can
compile with `by sorry` while saying almost nothing concrete.

Reject patterns such as:

```lean
theorem bad
    (IsSimpleSymmetricRandomWalkOnIntLattice :
      Nat -> (Nat -> Ω -> (Fin d -> Int)) -> Prop)
    (IsRecurrent : (Nat -> Ω -> (Fin d -> Int)) -> Prop) :
    IsRecurrent X ↔ d = 1 ∨ d = 2 := by
  sorry
```

The validator reports categories including `fake_uninterpreted_predicate`,
`erased_core_mathematical_content`, and
`schematic_hard_domain_formalization`. These categories force rejection in the
same way as other blocking semantic drift diagnostics. Legitimate Mathlib
typeclasses and imported predicates remain allowed; the guard targets fresh
theorem parameters of shape `... -> Prop` that stand in for core mathematical
content, unless the original theorem explicitly asks about abstract
predicates.

## Soft Checks

### Round-Trip Backtranslation

Backtranslate Lean to natural language and compare with canonical English.

Store:

```json
{
  "backtranslation": "For every natural number n, ...",
  "verdict": "PASS",
  "differences": [],
  "confidence": 0.9
}
```

### LLM Critic

The critic must compare:

- variables
- domains
- quantifiers
- assumptions
- conclusion
- indexing
- finite vs infinite object choices
- typeclass strength
- Nat vs Int vs Rat vs Real

Allowed verdicts:

```text
PASS
FAIL
UNCERTAIN
```

Use `UNCERTAIN` when a human choice is needed.

### Retrieval Consistency

Compare generated statements against retrieved trusted examples and Mathlib
declarations. Mark warnings when:

- retrieved examples use `Finset.range n` but generated code uses
  `Finset.range (n + 1)`
- retrieved examples use `Nat` but generated code switches to `Int`
- retrieved theorem has assumptions missing from the generated statement

### Small-Instance Testing

Use only where feasible. It can catch off-by-one errors but does not prove
semantic correctness.

## Drift Categories

Use these categories in validation reports:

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
ambiguous_original
```

P3A.1 adds a normalized issue taxonomy on top of these drift categories. The
legacy `detected_drifts` list remains in reports. New reports may also include
`issue_taxonomy`, `primary_rejection_reason`, and `review_summary`, where each
classified issue records its category, severity, source, message, and optional
evidence. This makes semantic rejections easier to reproduce and debug without
changing the verdict thresholds.

P3D extends the taxonomy with stable non-drift categories for
`import_strategy`, `style_issue`, and `provider_validation_error`.
Import-only and style-only differences are warnings or info; they are not
semantic blockers. Provider validation failures are classified as provider
validation errors and should not be reported as semantic mismatch.

## Validation Output

```json
{
  "candidate_id": "uuid",
  "hard_gates_passed": true,
  "score": 0.91,
  "verdict": "HIGH_CONFIDENCE",
  "report": {
    "roundtrip": {
      "verdict": "PASS",
      "backtranslation": "..."
    },
    "critic": {
      "verdict": "PASS",
      "reasons": []
    },
    "warnings": []
  }
}
```

## Phase 5 Normalized Scoring

Phase 5 implements round-trip backtranslation, LLM critic judgment, and
style/import quality. Retrieval consistency and small-instance tests are marked
`not_run` until their phases are implemented and do not reduce the denominator.

Implemented maximum points in Phase 5:

```text
round_trip:           30
critic:               25
style_import_quality: 10
implemented_max:      65
```

Use:

```text
normalized_score = earned_points / implemented_max
```

Thresholds:

```text
normalized_score < 0.55       -> REJECTED
0.55 - 0.75                   -> NEEDS_REPAIR
0.75 - 0.88                   -> HUMAN_REVIEW
>= 0.88                       -> HIGH_CONFIDENCE
```

If hard gates fail, the verdict is `REJECTED`. A critic `FAIL`, round-trip
`FAIL`, token overlap, keyword/domain marker, theorem name, or surface
quantifier signal cannot independently reject a Lean-passing candidate. In the
absence of deterministic fail evidence these signals force `HUMAN_REVIEW`,
never `HIGH_CONFIDENCE`.

## P3A Mathlib-Grounded Semantic Validation

P3A should add a lightweight ARIA-style semantic scorer after P2C Lean runtime
work. The goal is not to prove the theorem. The goal is to make the semantic
critic less dependent on surface text by grounding generated Lean terms in
actual Mathlib context.

Planned flow:

1. Extract Lean/Mathlib terms, typeclass names, functions, namespaces, and
   notation-sensitive constructs from the generated theorem statement.
2. Retrieve their actual Mathlib definitions, types, and relevant docs or
   local declaration metadata.
3. Compress that grounded context into a reviewer-readable validation payload.
4. Feed the grounded context, canonical English, normalized intent, and Lean
   statement into the semantic critic.
5. Flag hidden assumptions, type/term mismatches, parameter mistakes,
   indexing/model drift, stronger typeclass assumptions, and statements that
   compile with `by sorry` while saying the wrong thing.

This reinforces the existing rule: Lean type-checking and `PASS_WITH_SORRY`
are necessary but not sufficient. `TIMEOUT`, `SYNTAX_ERROR`, and other Lean
failures still reject candidates. A high semantic score still cannot write to
the trusted layer without human review.

### P3A.1 Offline Audit Harness

P3A.1 introduces an offline semantic validation audit harness for fixed
fixtures. It uses `MockLLMProvider` responses and fake Lean results so it does
not call live providers, `/formalize`, or a real Lean cache. The harness checks
expected verdicts and expected issue categories such as hidden assumptions,
stronger statements, missing assumptions, wrong conclusions, and ambiguous
original wording.

This harness is a validation-quality tool only. It does not replace Lean
checking, does not prove semantic correctness, does not change production
scoring thresholds, and does not promote any candidate into the trusted
database. Its purpose is to make semantic rejection behavior reproducible,
explainable, and easier to tune under human review.

P3A batch 3 adds curated offline semantic fixtures under
`app.validation.audit_fixtures`. These fixtures cover number theory and group
theory drift families such as wrong domain, missing or extra assumptions,
off-by-one indexing, stronger typeclasses, wrong object models, wrong
conclusions, and ambiguous original wording. They use fake Lean results and
mock critic responses; they are calibration fixtures, not proofs.

The audit harness also produces summary fields for category counts, verdict
counts, passed and failed case ids, and expected-category match rates.
`render_semantic_audit_markdown(...)` and `write_semantic_audit_report(...)`
can create reviewer/debug artifacts when called explicitly. They do not write
files by default.

### P3A.2 AriaScorer v0 Diagnostics

P3A.2 adds `aria_scorer_v0`, a lightweight deterministic diagnostics pass over
the normalized intent, Lean statement text, and existing validation report. It
extracts binder/type/domain/operator surface features and emits severity-tagged
diagnostics for mismatches such as Nat/Int/Real/Rat domain drift, Group vs
CommGroup strengthening, missing positive assumptions, obvious
`Finset.range n` versus `Finset.range (n + 1)` indexing drift, missing surface
claim terms, and unresolved normalized ambiguities.

This pass is offline and deterministic: it does not call an LLM, Lean,
Mathlib, Loogle, network services, or environment files. It does not replace
Lean checking, does not change production score thresholds, does not prove
semantic correctness, and cannot write trusted records. Its output appears as
`report["semantic_diagnostics"]`.

P3D promotes deterministic evidence for real semantic drift into blocking
issue taxonomy categories: extra or missing assumptions, wrong domain, wrong
quantifier, wrong conclusion, off-by-one indexing, stronger or weaker
statements, and wrong object models. Only `severity="fail"` deterministic
issues enter blocking categories. `ambiguous_original` and every other warning
remain non-blocking; if an ambiguous original also has independently proven
semantic mismatch evidence, that fail issue still rejects. Import-only and
other soft warnings such as unresolved round-trip ambiguity, uncertain
assumption equivalence, or equivalent formalization choices cannot cause
rejection when Lean and hard gates pass; those cases stay at `HUMAN_REVIEW`.

Quantifier drift is blocking only when a reliable structured Semantic IR
quantifier contract contradicts the outer quantifier of the Lean theorem.
Deterministic/incomplete normalization and claim/formal-choice regexes are not
reliable contracts and can emit only warning-level quantifier evidence. An
outer universal theorem whose conclusion contains an existential witness is
not a contradiction when the structured outer quantifier remains universal.

Soft warnings include `ambiguous_original`, unresolved round-trip uncertainty,
redundant assumptions, alternative equivalent formalization, and missing API
surface that still preserves theorem shape. Hard failures still reject.
Import- and style-only issues remain non-blocking warning/info categories.

The hidden-assumption checker treats normalized assumptions as a completeness
boundary. An explicitly added proposition or stronger typeclass is a hard
failure only when the source structure establishes that it is absent and
strength-changing. If the normalized assumption list is incomplete, or a
different Lean surface may be equivalent but equivalence cannot be established,
the checker emits a warning with an uncertainty evidence code and requires
human review.

P3D also adds a deterministic modifier-attachment diagnostic for phrases such
as "first n positive odd integers". The positive modifier attaches to the odd
integers being summed, not to the count variable `n`; therefore validation
must not infer a required `0 < n` assumption from that phrase. If a Lean
candidate adds `(hn : 0 < n)` anyway, it is classified as `extra_assumption`
and rejected.

P3D follow-up calibration separately handles the case where normalized intent
explicitly makes `n` a positive integer count/index variable for a first-`n`
finite sum. In that context, a Lean statement using `(n : Nat)`, `(hn : 0 <
n)`, and `(Finset.range n).sum ...` is compatible with the normalized
positive-integer wording and must not create a blocking `wrong_domain` or
`extra_assumption` issue. The compatibility is intentionally narrow: arbitrary
integer statements formalized over `Nat`, real/rational mismatches,
off-by-one ranges, wrong conclusions, wrong quantifiers, hidden assumptions on
other variables, and the "positive odd integers" modifier-attachment case
still reject.

### P3A.5 Context-Aware Diagnostics v0

P3A.5 lets deterministic semantic diagnostics consume the offline
`report["mathlib_context"]` metadata from P3A.4. The validator builds the
fixture Mathlib context once from the Lean statement, passes that context into
`run_semantic_diagnostics(...)`, and stores both `semantic_diagnostics` and
`mathlib_context` in the report. Diagnostics do not call the resolver
themselves.

This still uses offline context only. Context-aware diagnostics do not call
live Lean, Lake, Mathlib search, Loogle, providers, network services,
`/formalize`, or environment files. They do not change Lean hard gates,
trusted writes, or the requirement that human review confirms accepted
formalizations.

`semantic_diagnostics["grounded_context_summary"]` records:

- resolved canonical Mathlib names used by diagnostics
- relevant semantic tags from the offline fixture resolver
- unresolved symbols
- reviewer/debug notes

Diagnostic issue evidence can now include resolved context tags and
descriptions. Examples include `CommGroup` tags such as `commutative` and
`stronger_than_group` for a Group-vs-CommGroup issue, `Monoid` tags such as
`no_inverse` for inverse claims modeled with only a monoid, `Finset.range`
tags such as `finite_index_range` and `zero_based` for off-by-one evidence, and
`Nat`/`Int`/`Real`/`Rat` domain tags for wrong-domain evidence.
Unresolved symbols are surfaced in the grounded summary for reviewer/debug
visibility only; they are not warnings or failures by default.

Diagnostics warnings are deduplicated by category, source, and evidence.
Diagnostics issues use `source="diagnostics"`. Concept and unresolved-context
metadata remains report-only, while deterministic semantic drift diagnostics
for the blocking categories listed above can force a rejected verdict. Hard
gates and hidden-assumption failures keep higher priority for primary
rejection reasons.

### P3A.4 Offline Mathlib Context v0

P3A.4 adds `mathlib_context` to validation reports as reviewer/debug metadata.
It statically extracts Lean theorem-statement symbols and resolves a small
fixture knowledge base for common Mathlib concepts: `Nat`, `Int`, `Real`,
`Rat`, `Prop`, `Finset.range`, finite sums, `Group`, `CommGroup`, `Monoid`,
`Semigroup`, equality, multiplication, powers, inverse notation, identity
literal `1`, and basic order operators.

This resolver is offline only. It does not call Lean, Lake, Loogle, Mathlib
search, network services, providers, `/formalize`, or environment files. It is
not a proof and does not replace the Lean hard gate. Unresolved symbols are
reported for reviewer visibility, but they are not failures by themselves.

The `mathlib_context` payload contains extracted symbols, resolved fixture
items, unresolved symbols, warnings, resolver name/version, theorem name, and
imports. It does not change `score_validation`, `normalized_score`, verdict
thresholds, hard-gate semantics, human review requirements, or trusted
database writes. Later P3A work may add an opt-in local Mathlib metadata
resolver after the offline skeleton is stable.

### Offline Semantic Audit CLI

P3A closeout adds a handoff-ready offline CLI:

```bash
.venv/bin/python -m app.validation.audit_cli
```

By default it runs the curated semantic audit fixtures and prints a compact
summary only. Optional `--json-output` and `--markdown-output` paths write
reports. `--include-validation-report` includes full per-case validation
payloads in JSON, `--include-context-summary` expands Markdown with compact
Mathlib context summaries, and `--fail-on-audit-failure` exits nonzero if any
curated fixture fails calibration.

The CLI uses the existing offline audit harness with mock LLM responses and
fake Lean results. It does not call live providers, `/formalize`, Lean, Lake,
Mathlib search, Loogle, network services, or env/key files. It does not change
production verdict thresholds, Lean gates, trusted writes, or human review
requirements.

## P3B Concept/Dependency Diagnostics

P3B adds an offline concept/dependency diagnostics layer on top of P3A. P3A
answers where a generated statement appears to drift; P3B records which
mathematical concepts the normalized intent expected, which concepts the Lean
statement and offline Mathlib context actually use, and whether the concept
dependencies make the model choice explainable.

The validator now stores `report["concept_diagnostics"]` alongside
`semantic_diagnostics` and `mathlib_context`. The payload contains:

- expected concept occurrences extracted from `normalized_intent`
- actual concept occurrences extracted from Lean surface syntax and
  `mathlib_context`
- matched, missing, extra, stronger, and weaker concepts
- dependency warnings such as inverse without group structure or finite sum
  without a visible finite range/set
- model mismatch warnings such as Nat intent formalized over Int/Real/Rat,
  Group intent formalized as CommGroup, or inverse claims modeled with Monoid
- concept graph notes for ambiguity and unresolved-symbol visibility
- a compact summary and version string

The fixture graph covers the P3A/P3B offline target domains: natural,
integer, real, and rational number domains; finite sets, finite ranges,
finite sums, zero-based indexing, List/Set membership, odd and even numbers,
powers/squares, equality, order and positivity; and algebraic structures from
semigroup through monoid, group, and commutative group with multiplication,
identity, inverse, associativity, commutativity, and group elements.

This is report metadata only. P3B/P3F concept diagnostics do not call live Lean, Lake, Mathlib
search, Loogle, providers, network services, `/formalize`, or environment
files. Concept diagnostics do not by themselves change `score_validation`,
score thresholds, final verdicts, hard gates, issue taxonomy priority,
trusted writes, or human review requirements; blocking still requires explicit
semantic drift evidence. This is not proof generation and does not implement
automatic repair.

Audit Markdown remains compact by default. Pass
`include_concept_summary=True` to `render_semantic_audit_markdown(...)`, or use
the CLI option `--include-concept-summary`, to show the first few expected,
actual, and missing concepts plus compact warning counts per case.

## P3C Semantic Reliability Benchmark Gate

P3C/P3G turn the existing P3A/P3B/P3D/P3F diagnostic reports into an offline
semantic reliability benchmark and regression gate. Benchmark cases may define
`expected_semantic_label` with one of:

```text
semantically_correct
semantic_mismatch
ambiguous_or_underspecified
hard_gate_failure
unknown
```

The benchmark runner derives `actual_semantic_label` only from existing
validation artifacts: Lean status, `hard_gates`, `issue_taxonomy`,
`detected_drifts`, and final validation verdict. Non-`PASS_WITH_SORRY` Lean
status or explicit hard-gate failures become `hard_gate_failure`;
`ambiguous_original` becomes `ambiguous_or_underspecified`; semantic drift
categories such as `wrong_domain`, `wrong_conclusion`,
`wrong_object_model`, `wrong_quantifier`, `off_by_one`,
`stronger_statement`, `weaker_statement`, `missing_assumption`, and
`extra_assumption` become `semantic_mismatch`; provider validation errors
become `unknown`; a clean `HIGH_CONFIDENCE` result becomes
`semantically_correct`; otherwise the label is `unknown`.

The runner reports semantic label totals, match counts/rates, false accepts,
false rejects, unknown counts, known-mismatch `HIGH_CONFIDENCE` count,
expected/actual label counts, a confusion matrix, expected category match
rate, and a per-category pass/fail summary. `--fail-on-semantic-regression`
and `--fail-on-p3-regression` are explicit opt-in offline gates. They fail if
there is any semantic false accept, unknown actual label, false reject of a
semantically correct case, known mismatch accepted as `HIGH_CONFIDENCE`,
semantic label match rate below `1.0`, or expected category match rate below
`1.0`.

The checked-in `benchmarks/datasets/semantic_reliability_extended.jsonl`
dataset covers correct, ambiguous/underspecified, wrong-domain,
wrong-conclusion, wrong-quantifier, off-by-one, missing-assumption,
extra-assumption, stronger/weaker statement, wrong-object-model, and
hard-gate-failure categories across number theory, finite sums/ranges,
sets/lists, order/equality, and semigroup/monoid/group/commutative-group
fixtures.

P3C does not change production `score_validation`, verdict thresholds, Lean
hard-gate behavior, issue-taxonomy priority, concept diagnostics defaults,
human-review requirements, or trusted writes. It does not call live providers,
`/formalize`, Lean, Lake, Mathlib search, Loogle, network services, or
environment/key files when run with the default mock benchmark settings.

## Human Review Rule

No validation verdict promotes a candidate to trusted status automatically.
A validation verdict of `HIGH_CONFIDENCE` only means the candidate should be
easy for a human to review.
