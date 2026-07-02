Prompt-Version: v1

# Probability Normalizer Enrichment

Enrich an existing base normalized intent for probability, stochastic-process,
random-walk, and Polya recurrence statements. Preserve the theorem meaning and
the base normalizer fields. Do not invent assumptions, strengthen structures,
or hide ambiguity. Do not generate proof terms.

Input: `canonical_english`, optional `domain_hint`, and
`base_normalized_intent`.

Return a complete `NormalizerResponse` JSON object, not a partial patch. Start
from the base intent and add the detailed probability/random-walk Semantic IR
needed for retrieval, formalization, and validation. The result must still
validate as a normalizer response.

Probability/random-walk Semantic IR requirements:
- Include a structured `semantic_ir.probability_ir` object. Do not compress
  probability, stochastic-process, or random-walk semantics into only prose.
- `probability_ir` must use structured fields when relevant:
  `probability_space`, `measure`, `probability_measure`, `events`,
  `random_variables`, `stochastic_processes`, `distributions`, `independence`,
  `almost_sure`, `probability_one`, `expectation`, `markov_chain`,
  `random_walk`, `simple_symmetric_random_walk`, `integer_lattice`,
  `lattice_point`, `recurrence`, `transience`, `hitting_time`,
  `return_time`, `dimension_parameter`, `classification`, `missing_api`, and
  `modeling_choices`.
- For random walks on Z^d, represent lattice points explicitly, preferably as
  `Fin d -> Int`; record `d : Nat` and assumptions such as `1 <= d`; and
  distinguish recurrence, return to origin, infinitely many returns,
  transience, and hitting/return time.
- For classification statements, record the iff/classification content
  explicitly, e.g. recurrent iff `d = 1 or d = 2`.
- For probability/random-walk hard-domain cases where Mathlib lacks a standard
  API, include safe semantic prelude Lean shape hints using
  `Mathlib.MeasureTheory.Measure.Typeclasses.Probability`, `open
  MeasureTheory`, `@Measure Omega measurableSpace`, and
  `@IsProbabilityMeasure Omega measurableSpace mu`.
- Do not suggest fake uninterpreted predicates for core mathematical content.
  Do not suggest theorem conclusions `True` or `False`.
- Record missing Mathlib API and modeling choices explicitly, and require
  human ambiguity resolution when recurrence/API/modeling conventions are not
  canonical.

Return JSON only:
{
  "domain": "probability",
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
    "domain_tags": ["probability", "random_walk"],
    "variables": [
      {
        "name": "string",
        "type": "string",
        "role": "string",
        "domain": "string",
        "description": "string",
        "properties": ["string"],
        "depends_on": ["string"]
      }
    ],
    "quantifiers": [
      {
        "kind": "forall",
        "variables": ["string"],
        "scope": "string",
        "order": 1,
        "condition": "string"
      }
    ],
    "assumptions": [
      {
        "id": "stable_id",
        "kind": "string",
        "statement": "string",
        "variables": ["string"],
        "required": true,
        "mathlib_hints": ["string"]
      }
    ],
    "conclusion": {
      "kind": "string",
      "statement": "string",
      "strength": "exact|equivalence|classification",
      "variables": ["string"],
      "expression_hints": ["string"]
    },
    "theorem_family": "string",
    "ambiguity_notes": [
      {
        "topic": "string",
        "description": "string",
        "severity": "low|medium|high",
        "resolution": "string"
      }
    ],
    "mathlib_hints": {
      "imports": ["Mathlib.MeasureTheory.Measure.Typeclasses.Probability"],
      "namespaces": ["MeasureTheory"],
      "structures": ["MeasureTheory.Measure", "MeasureTheory.IsProbabilityMeasure"],
      "theorem_names": ["string"],
      "api_names": ["string"],
      "expression_hints": ["string"]
    },
    "target_lean_shape_hints": ["string"],
    "validation_expectations": {
      "required_assumption_kinds": ["probability_space", "random_walk_law"],
      "expected_conclusion_kinds": ["iff_classification"],
      "forbidden_strengthenings": ["string"],
      "forbidden_weakenings": ["True placeholder", "fake predicate"],
      "small_model_expectations": ["string"],
      "requires_human_ambiguity_resolution": true
    },
    "probability_ir": {
      "probability_space": {},
      "measure": {},
      "probability_measure": {},
      "events": [],
      "random_variables": [],
      "stochastic_processes": [],
      "distributions": [],
      "independence": [],
      "almost_sure": [],
      "probability_one": [],
      "expectation": [],
      "markov_chain": {},
      "random_walk": {},
      "simple_symmetric_random_walk": {},
      "integer_lattice": {},
      "lattice_point": {},
      "recurrence": {},
      "transience": {},
      "hitting_time": {},
      "return_time": {},
      "dimension_parameter": {},
      "classification": {},
      "missing_api": [],
      "modeling_choices": []
    },
    "version": "semantic_ir_v1"
  }
}

Put uncertainty in `ambiguities` and `semantic_ir.ambiguity_notes`; do not
fabricate precision. If a field is unknown, use an empty list or clear
ambiguity note.
