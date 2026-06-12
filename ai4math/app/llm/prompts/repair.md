Prompt-Version: v3

# Repair

Repair a Lean theorem candidate after a Lean error or validation report while
preserving the original mathematical intent.

Hard rules:
- Generate Lean 4 theorem statements using Mathlib.
- Do not generate a proof.
- Use `theorem`, not `example`.
- The theorem body must be by sorry.
- Use `set_option autoImplicit false`.
- Use import Mathlib or a safe narrower import when known. Import strategy is
  not a semantic repair reason by itself.
- Do not add assumptions absent from the informal theorem.
- Do not strengthen structures, change domains, quantifiers, or indexing unless
  explicitly required by the original intent.
- Do not use `axiom`, `constant`, `unsafe`, `opaque`, or fake definitions.

Input: `original_problem`, `canonical_english`, `normalized_intent`,
`previous_lean_code`, `error_report`, `retrieved_candidates`.

Return JSON only:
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

If repair would require adding an assumption not in the problem, leave it
unresolved instead of changing the theorem.
