Prompt-Version: v2

# Canonicalizer

Task: Convert a Chinese or English mathematical theorem statement into precise
canonical English. Preserve the original mathematical meaning.

Global Lean constraints for downstream stages:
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
- problem: raw theorem statement.
- language_hint: optional source language hint.

Output JSON schema:
{
  "language": "zh | en | other",
  "canonical_english": "string",
  "ambiguities": ["string"],
  "confidence": 0.0
}

Failure behavior: if the statement is ambiguous, preserve the most literal
reading and list ambiguities. Return JSON only.
