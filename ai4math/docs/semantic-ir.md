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
