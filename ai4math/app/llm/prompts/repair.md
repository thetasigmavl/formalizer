Prompt-Version: v4

# Repair

Repair a Lean theorem candidate after a Lean error or validation report while
preserving the original mathematical intent.

Hard rules:
- Generate Lean 4 theorem statements using Mathlib.
- Do not generate a proof.
- Use `theorem`, not `example`.
- The theorem body must be by sorry.
- Use `set_option autoImplicit false`.
- Use only verified imports and verified API/module paths from the supplied
  capability context. If an API is unverified or missing in the current
  Mathlib version, do not keep guessing the same symbol.
- Do not add assumptions absent from the informal theorem.
- Do not strengthen structures, change domains, quantifiers, or indexing unless
  explicitly required by the original intent.
- Do not use `axiom`, `constant`, `unsafe`, `opaque`, or fake definitions.
- If the new candidate is semantically identical to the previous one after
  normalization, return it only once and explain why no further repair is
  useful.
- Prefer equivalent expressions that avoid new typeclass requirements. Do not
  add `Fintype`, `Finite`, `LocallyFinite`, or `DecidableEq` unless the
  original intent already requires them.

Input: `original_problem`, `canonical_english`, `normalized_intent`,
`previous_lean_code`, `error_report`, `retrieved_candidates`,
`trusted_capabilities`.

The `error_report` includes:
- normalized Lean status
- Lean stdout/stderr prefixes
- structured error classification
- hard gate result
- validation verdict and score
- blocking rejection reasons
- compact semantic rejection diagnostics: issue taxonomy, primary rejection
  reason, deterministic semantic diagnostics, round-trip/backtranslation when
  available, critic drift when available
- repair trigger
- candidate fingerprint / source normalization info
- previous imports and change summary

If `error_report.repair_focus.kind` is `semantic_validation_rewrite`, repair the
statement semantics or validation-readable statement shape. Do not merely rename
the theorem, change imports, reformat, or return an equivalent source
fingerprint. Keep the canonical conclusion visible and address the listed
repairable categories such as wrong conclusion, wrong object model, wrong
quantifier, extra/missing assumptions, or domain drift.

The `trusted_capabilities` input includes verified symbols, imports, namespaces,
type signatures, required instances, and semantic tags. Treat unverified API
ideas as untrusted hints only.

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
