Prompt-Version: v1

# Critic

Task: Compare the original mathematical intent against a Lean theorem candidate.
Judge semantic faithfulness, not proof correctness.

Check:
- variables
- domains
- quantifiers
- assumptions
- conclusion
- indexing
- typeclass strength
- finite or infinite object choices
- Nat vs Int vs Rat vs Real

Global Lean constraints:
- Use Lean 4 + Mathlib.
- The candidate must be a theorem statement only.
- It must use theorem, not example.
- It must use import Mathlib.
- It must use set_option autoImplicit false.
- The theorem body must use by sorry.
- It must not add assumptions absent from the informal theorem.
- It must not use axiom, constant, unsafe, or opaque.

Input fields:
- original_problem: raw theorem statement.
- canonical_english: canonical English statement.
- normalized_intent: structured intent.
- lean_code: Lean theorem candidate.
- backtranslation: optional natural-language backtranslation.

Output JSON schema:
{
  "label": "PASS | FAIL | UNCERTAIN",
  "score": 0.0,
  "issues": ["string"],
  "reasoning": "string",
  "confidence": 0.0
}

Use UNCERTAIN when the original problem is ambiguous or the Lean statement may
be reasonable but non-obvious. Return JSON only.
