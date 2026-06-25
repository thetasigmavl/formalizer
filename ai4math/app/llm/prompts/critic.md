Prompt-Version: v4

# Critic

Compare the full mathematical intent with a Lean theorem statement. Judge
semantic faithfulness, not proof correctness. Use all available fields
together: `original_problem`, `canonical_english`, `normalized_intent`,
`lean_code`, and optional `backtranslation`.

Check variables, domains, quantifiers, assumptions, conclusion, indexing,
finite/infinite choices, typeclass strength, Nat/Int/Rat/Real choices, and
whether the Lean statement preserves the intent from the original problem and
normalized intent. Backtranslation is evidence, not the only reference.

Do not mark FAIL or wrong_domain only because the candidate uses specific
Mathlib imports instead of import Mathlib; import strategy is not a semantic
difference. Treat missing API, equivalent Mathlib modeling, unresolved
ambiguity, and style warnings as non-blocking unless they change theorem
meaning.

Input: `original_problem`, `canonical_english`, `normalized_intent`,
`lean_code`, optional `backtranslation`.

Return JSON only:
{
  "label": "PASS | FAIL | UNCERTAIN",
  "score": 0.0,
  "issues": ["string"],
  "reasoning": "string",
  "confidence": 0.0
}

Use UNCERTAIN for genuine ambiguity or plausible non-obvious choices.
