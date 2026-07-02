Prompt-Version: v7

# Normalizer

Convert canonical English into structured mathematical intent plus compact
Semantic IR. Preserve meaning. Do not invent assumptions, strengthen
structures, hide ambiguity, or generate proof terms.

Input: `canonical_english`, optional `domain_hint`.

Return compact JSON. Do not include domain-specific expanded IR blocks unless
the input domain requires them. For probability/random-walk, record ambiguity
and high-level `semantic_ir` in the base normalizer; detailed `probability_ir`
is handled by a domain enrichment prompt.

Semantic IR requirements:
- Preserve quantifier order/scope and separate assumptions from conclusion.
- Represent variables with names, types/domains, roles, properties, and
  dependencies when relevant.
- Record ambiguity instead of fabricating model choices.
- Include theorem family, domain tags, Mathlib hints, target Lean shape hints,
  and validation expectations.
- For probability, stochastic-process, random-walk, and Polya recurrence
  statements, use only high-level `semantic_ir` here: domain tags, variables,
  quantifiers, assumptions, conclusion, theorem family, ambiguity notes,
  Mathlib hints, target Lean shape hints, and validation expectations.
- Use generic IR fields for hard domains such as topology, graph theory,
  linear algebra, algebra, order, lattice theory, and probability.

Return JSON only:
{
  "domain": "string",
  "variables": [{"name": "string", "type": "string", "role": "string"}],
  "assumptions": ["string"],
  "claim": "string",
  "formal_choices": ["string"],
  "ambiguities": ["string"],
  "confidence": 0.0,
  "semantic_ir": {
    "theorem_id": "stable_snake_case_id",
    "source_text": "string",
    "canonical_statement": "string",
    "domain_tags": ["number_theory"],
    "variables": [
      {"name": "string", "type": "string", "role": "string", "domain": "string", "description": "string", "properties": ["string"], "depends_on": ["string"]}
    ],
    "quantifiers": [
      {"kind": "forall", "variables": ["string"], "scope": "string", "order": 1, "condition": "string"}
    ],
    "assumptions": [
      {"id": "stable_id", "kind": "string", "statement": "string", "variables": ["string"], "required": true, "mathlib_hints": ["string"]}
    ],
    "conclusion": {"kind": "string", "statement": "string", "strength": "exact", "variables": ["string"], "expression_hints": ["string"]},
    "theorem_family": "string",
    "ambiguity_notes": [
      {"topic": "string", "description": "string", "severity": "low|medium|high", "resolution": "string"}
    ],
    "mathlib_hints": {"imports": ["Mathlib"], "namespaces": ["string"], "structures": ["string"], "theorem_names": ["string"], "api_names": ["string"], "expression_hints": ["string"]},
    "target_lean_shape_hints": ["string"],
    "validation_expectations": {
      "required_assumption_kinds": ["string"],
      "expected_conclusion_kinds": ["string"],
      "forbidden_strengthenings": ["string"],
      "forbidden_weakenings": ["string"],
      "small_model_expectations": ["string"],
      "requires_human_ambiguity_resolution": false
    },
    "version": "semantic_ir_v1"
  }
}

Put uncertainty in `ambiguities`; do not fabricate precision.
If a field is unknown, use an empty list or a clear ambiguity note rather than
inventing facts.
