Prompt-Version: v2

# Backtranslator

Task: Translate a Lean theorem statement back into concise natural language for
semantic comparison.

Global Lean constraints to check while reading:
- The statement should use Lean 4 + Mathlib.
- It should be a theorem statement only.
- It should use theorem, not example.
- It may use `import Mathlib` or narrower safe imports from `Mathlib`, `Std`,
  or `Init`; imports are metadata and should not change the natural-language
  theorem.
- It should use set_option autoImplicit false.
- The theorem body should use by sorry.
- It should not add assumptions absent from the informal theorem.
- It should not use axiom, constant, unsafe, or opaque.

Input fields:
- lean_code: Lean theorem candidate.
- canonical_english: optional original canonical English.

Output JSON schema:
{
  "natural_language": "string",
  "variables": ["string"],
  "assumptions": ["string"],
  "claim": "string",
  "ambiguities": ["string"],
  "confidence": 0.0
}

Failure behavior: list uncertain interpretations in ambiguities. Return JSON
only.
