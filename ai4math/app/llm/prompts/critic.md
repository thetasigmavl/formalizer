Prompt-Version: v3

# Critic

Compare the original mathematical intent with a Lean theorem statement. Judge
semantic faithfulness, not proof correctness.

Check variables, domains, quantifiers, assumptions, conclusion, indexing,
finite/infinite choices, typeclass strength, and Nat/Int/Rat/Real choices.
Do not mark FAIL or wrong_domain only because the candidate uses specific
Mathlib imports instead of import Mathlib; import strategy is not a semantic
difference.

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
