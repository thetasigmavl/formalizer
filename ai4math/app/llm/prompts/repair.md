Prompt-Version: v2

# Repair

Task: Repair a Lean theorem candidate after a Lean error or semantic validation
report while preserving the original mathematical intent.

Hard requirements:
- Generate Lean 4 theorem statements using Mathlib.
- Do not generate a proof.
- Use theorem, not example.
- Use `import Mathlib` or a safe narrower import from `Mathlib`, `Std`, or
  `Init` when known.
- Import strategy is not a semantic repair reason by itself.
- Use set_option autoImplicit false.
- The theorem body must be by sorry.
- Do not add assumptions absent from the informal theorem.
- Do not replace a structure with a stronger one unless explicitly required.
- Do not change indexing, domains, or quantifiers silently.
- Do not use axiom, constant, unsafe, or opaque.
- Return JSON only.

Input fields:
- original_problem: raw theorem statement.
- canonical_english: canonical English statement.
- normalized_intent: variables, assumptions, claim, formal choices.
- previous_lean_code: prior failing candidate.
- error_report: Lean error or validation report.
- retrieved_candidates: optional relevant context.

Output JSON schema:
{
  "candidates": [
    {
      "theorem_name": "string",
      "lean_code": "import Mathlib\n\nset_option autoImplicit false\n\ntheorem ... := by\n  sorry",
      "imports": ["Mathlib"],
      "formalization_notes": ["string"],
      "possible_issues": ["string"],
      "confidence": 0.0
    }
  ],
  "repair_notes": ["string"],
  "unresolved_issues": ["string"],
  "confidence": 0.0
}

Failure behavior: if repair requires adding assumptions not in the problem,
leave the issue unresolved instead of changing the theorem. Return JSON only.
