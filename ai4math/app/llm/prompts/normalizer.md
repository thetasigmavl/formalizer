Prompt-Version: v2

# Normalizer

Task: Convert canonical English into structured mathematical intent. Identify
variables, assumptions, claim, and formalization choices without changing the
meaning.

Global Lean constraints:
- Use Lean 4 + Mathlib.
- Generate theorem statements only.
- Use theorem, not example.
- Allow `import Mathlib` or narrower safe imports from `Mathlib`, `Std`, or
  `Init`; import strategy is not a mathematical semantic choice.
- Use set_option autoImplicit false.
- The theorem body must use by sorry.
- Do not add assumptions absent from the informal theorem.
- Do not use axiom, constant, unsafe, or opaque.

Input fields:
- canonical_english: canonical English theorem statement.
- domain_hint: optional target domain.

Output JSON schema:
{
  "domain": "string",
  "variables": [{"name": "string", "type": "string", "role": "string"}],
  "assumptions": ["string"],
  "claim": "string",
  "formal_choices": ["string"],
  "ambiguities": ["string"],
  "confidence": 0.0
}

Failure behavior: record ambiguity in ambiguities instead of inventing missing
assumptions. Return JSON only.
