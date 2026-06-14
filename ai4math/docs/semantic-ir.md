# Semantic IR Contract

The semantic IR is an offline, structured representation of theorem intent.
It exists to make hard theorem formalization measurable before Lean statement
generation. It does not call Lean, LLM providers, Mathlib search, Loogle,
network services, or environment files, and it does not change production
validation thresholds or trusted-write rules.

## Purpose

Hard theorem statements often need modeling choices before Lean generation:
object models, domains, quantifier order, hidden finiteness or measurability
requirements, conclusion strength, and Mathlib API hints. The IR captures
those choices explicitly so prompt outputs and benchmark expected records can
be compared structurally instead of only by surface text.

## Required Shape

`app.validation.semantic_ir.SemanticIR` validates JSON with these required
top-level fields:

```json
{
  "theorem_id": "prob_polya_random_walk_recurrence",
  "source_text": "...",
  "canonical_statement": "...",
  "domain_tags": ["probability", "random_walk"],
  "variables": [],
  "quantifiers": [],
  "assumptions": [],
  "conclusion": {},
  "theorem_family": "polya_recurrence_theorem",
  "ambiguity_notes": [],
  "mathlib_hints": {},
  "target_lean_shape_hints": [],
  "validation_expectations": {},
  "version": "semantic_ir_v1"
}
```

Variables record name, type/domain, role, optional properties, and dependency
links. Quantifiers record kind, variables, scope, and order. Assumptions have
stable ids, kinds, statements, variables, and whether they are required.
Conclusions record kind, statement, strength, variables, and expression hints.

Domain tags are checked against a stable allow-list covering number theory,
combinatorics, graph theory, real analysis, topology, probability, random
walks, measure theory, linear algebra, abstract algebra, group/ring theory,
order theory, lattice theory, set theory, logic, and analysis.

## Domain Tag Normalization

P8A adds a normalization layer before Semantic IR validation rejects domain
tags. The normalizer accepts canonical tags such as `probability` and
`random_walk`, plus common natural phrases and delimited phrases such as:

- `probability theory` -> `probability`
- `probability theory / random walks on lattices` ->
  `probability`, `random_walk`, `lattice_theory`
- `measure theory` -> `measure_theory`
- `topological spaces` -> `topology`
- `graph theory`, `linear algebra`, `abstract algebra`, `order theory`,
  `number theory`, `real analysis`, and `combinatorics`

The accepted delimiters are `/`, `,`, `;`, `and`, and `&`. Unknown residual
fragments are kept as sanitized snake_case tags and reported as
`unknown_domain_tag` warnings. They no longer null the entire IR when the
remaining structure is valid. The IR is still dropped for genuinely malformed
structure, such as a missing `conclusion` object or non-list fields that
cannot be interpreted safely.

## Diagnostics

`compare_semantic_ir(...)` produces internal/test-facing diagnostics for
structural drift:

- `missing_domain`
- `missing_quantifier`
- `missing_assumption`
- `missing_positivity_assumption`
- `missing_finiteness_assumption`
- `missing_measurability_assumption`
- `wrong_conclusion`
- `stronger_statement`
- `weaker_statement`
- `ambiguous_theorem_statement`
- `unknown_domain_tag`

These diagnostics are benchmark/debug metadata. They are not public reviewer
explanations and do not promote candidates to trusted data.

## LLM Prompt Use

P7E wires Semantic IR into the LLM boundary. The normalizer prompt now asks for
the legacy normalized-intent fields plus an optional `semantic_ir` object in
the shape above. `NormalizerResponse` remains backward-compatible with older
provider and mock outputs that omit `semantic_ir`.

When `semantic_ir` is present, the schema layer attempts to parse it with
`SemanticIR.from_dict(...)` and runs deterministic semantic diagnostics. Valid
IR is normalized back to stable JSON before it is stored. Missing IR is
accepted. Malformed or semantically incomplete IR does not fail an otherwise
valid normalizer response; the field is ignored for Semantic-IR-aware stages
and a sanitized `semantic_ir_warnings` entry is retained for debugging.
Unknown natural-language domain fragments are nonfatal warnings; malformed
object structure remains fatal for that optional IR payload.

The formalizer prompt treats `normalized_intent.semantic_ir` as the primary
statement contract when present. It should use the IR's objects, domains,
quantifier order, assumptions, conclusion, ambiguity notes, Mathlib hints, and
target Lean shape hints before falling back to legacy `domain`, `variables`,
`assumptions`, `claim`, and `formal_choices`. Retrieved candidates, including
semantic retrieval metadata, are evidence for Lean shape and Mathlib names, not
proof of equivalence.

The repair prompt receives the same `normalized_intent`, so repair uses the
same Semantic IR contract as retrieval and first-pass formalization. Repair
still remains bounded and judged only by Lean checking plus semantic
validation.

This does not add proof generation, does not hard-code benchmark answers into
runtime logic, and does not change Lean checker gates, semantic validation
thresholds, human review, or trusted-write rules.

## Hard-Theorem Dataset

`benchmarks/datasets/hard_theorem_formalization.jsonl` stores broad-domain
hard theorem cases. Each row includes:

- `id`
- `domain`
- `difficulty`
- `natural_language`
- `expected_canonical`
- `expected_ir`
- `lean_shape_hints`
- `required_import_hints`
- `ambiguity_notes`
- `acceptance_notes`

The dataset is validated offline:

```bash
.venv/bin/python3 -m benchmarks.runner \
  --dataset benchmarks/datasets/hard_theorem_formalization.jsonl \
  --validate-ir-only
```

This command only parses JSONL and validates semantic IR records. It does not
run the formalization pipeline, Lean, retrieval, or any provider.

## Hard-Theorem Audit Gate

P7F adds an offline semantic drift audit in
`app.validation.hard_theorem_audit`. It is a quality gate over the hard theorem
dataset and the prompt/retrieval payloads that can be built from that dataset;
it is not a live formalization run.

Run it with:

```bash
.venv/bin/python3 -m benchmarks.runner \
  --dataset benchmarks/datasets/hard_theorem_formalization.jsonl \
  --audit-semantic-ir \
  --output /tmp/hard_theorem_audit.json
```

The audit exits nonzero when any case has structural issues. Its JSON report
contains `case_id`, `domain`, `difficulty`, `passed`, `issue_count`,
`warning_count`, `issues`, `warnings`, and `checked_signals` for each case.

The audit checks deterministic hard-theorem drift risks:

- missing quantifiers or changed quantifier order
- missing object type/domain metadata
- missing validation-required assumptions
- missing positivity, finiteness, measurability, probability-space, topology,
  graph, algebraic-structure, order, or lattice signals when the IR expects
  them
- wrong, weakened, or strengthened conclusion structure
- missing theorem family, ambiguity notes, Mathlib hints, or Lean shape hints
- missing random-walk state-space/lattice, dimension, probability/measure, and
  Polya recurrence/transience split signals
- semantic retrieval plans that are empty, unbounded, or missing hard-domain
  signals, including random-walk/probability/dimension/recurrence terms for
  Polya-style cases
- formalizer request payloads that would drop `normalized_intent.semantic_ir`,
  legacy normalized-intent fields, retrieval context, ambiguity notes,
  Mathlib hints, or Lean shape hints
- repair request payloads that would drop `semantic_ir` or include oversized or
  unsanitized error reports

The checks use structured IR fields first. Text matching is only a fallback
for compact signal checks. The audit constructs `FormalizerRequest` and
`RepairRequest` payloads locally and builds semantic retrieval plans locally.
It does not call providers, Lean, Loogle, Mathlib search, network services, or
the production pipeline.

Failures mean a future code or data change may have silently lost semantic
structure needed for hard theorem formalization. They do not prove a theorem
false and do not change production validation thresholds. Fix the IR, prompt
payload construction, or retrieval planning issue, then rerun the audit.

## Retrieval Use

P7C adds semantic-IR-aware retrieval planning in
`app.retrieval.semantic_ir`. This is still retrieval evidence only. It does
not replace the trusted accepted-example database, does not make unreviewed
results trusted, and does not change Lean checking, semantic validation, score
thresholds, or human-review requirements.

When a normalized intent includes a valid `semantic_ir`, `expected_ir`, or
`semantic_ir_v1` object, the pipeline asks
`RetrievalService.retrieve_for_semantic_ir(...)` for context. If the field is
missing, malformed, or cannot produce a plan, retrieval falls back to the
existing `RetrievalService.retrieve(...)` path and records at most a retrieval
warning.

The semantic planner builds a bounded deterministic plan, with at most four
subqueries by default:

- `canonical`: canonical English plus assumption, conclusion, and ambiguity
  text.
- `lean_shape`: variable/object types, quantifiers, assumptions, conclusion
  expression hints, and target Lean-shape hints.
- `mathlib_hints`: imports, namespaces, structures, theorem names, API names,
  expression hints, plus table-driven domain hints.
- `theorem_family`: theorem family/category, domain tags, object roles,
  assumption kinds, and conclusion kind/strength.

Each subquery is converted back into the existing `RetrievalRequest` schema, so
trusted DB retrieval and optional external Loogle retrieval remain the only
retrieval mechanisms. External retrieval is still disabled unless
`enable_external_retrieval=True`; tests use fake clients and do not call the
network.

For probability/random-walk/lattice IR, the plan includes bounded signals for
random walk, simple symmetric random walk, recurrence/recurrent,
transience/transient, integer lattice, `Z^d`, dimension, probability, measure,
and Mathlib-facing terms such as `ProbabilityTheory`, `MeasureTheory`,
`Measure`, `Kernel`, `Markov`, `ENNReal`, `Fin`, `Int`, and `Pi`. The plan is
created even when the trusted database returns no candidates; in that case the
retrieval result can have an empty `candidates` list with compact
`metadata.semantic_retrieval_plan` explaining the attempted subqueries.

Candidates from multiple subqueries are deduplicated by
`source + name + lean_type + import_module`, then reranked deterministically.
The reranker combines the original candidate score with transparent semantic
signals:

- domain tag and theorem-family matches
- object/type and variable-role overlap
- assumption and conclusion token overlap
- import/namespace compatibility
- Mathlib theorem/API/name hints
- source priority, with trusted accepted examples stronger than external
  hints

The persisted `raw_result.semantic_retrieval` metadata is compact and
JSON-serializable: theorem id, domain tags, family, matched query types,
original scores, score breakdown, and compact Mathlib context. Prompt-facing
context remains compressed to source, name, Lean type, import module, score,
and relevance reason; raw external payloads, URLs, provider endpoints, env
values, and secrets are not included.
