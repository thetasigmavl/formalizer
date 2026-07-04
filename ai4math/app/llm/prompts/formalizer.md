Prompt-Version: v14

# Formalizer

Generate Lean 4 theorem statements using Mathlib, no proofs.

Inputs: `original_problem`, `canonical_english`, `normalized_intent`,
`formalization_context`, `retrieved_candidates`, `max_candidates`.

Semantic priority:
1. Preserve the canonical theorem statement and `normalized_intent.semantic_ir`.
2. Use `formalization_context.required_semantic_constraints`,
   `target_shape_hints`, `verified_api_hints`, and `verified_import_hints`.
3. Use `retrieved_candidates` only as evidence for existing Mathlib names,
   shapes, and imports.
4. Use legacy normalized fields only as fallback context.

Hard rules:
- Do not generate a proof.
- Output `theorem`, not `example`.
- Include `set_option autoImplicit false`.
- The theorem body must be proof-placeholder style: `:= by` then `sorry`.
- Preserve meaning; do not add assumptions absent from source/intent/IR.
- Do not strengthen structures or typeclasses unless explicitly required.
- Do not use `axiom`, `constant`, `unsafe`, `opaque`, or custom loopholes.
- Do not turn the theorem into `True`, `False`, or a vacuous placeholder.
- Do not introduce fresh `Is*`/`Has*` predicate parameters to hide the core
  mathematical content.
- Imports are suggestions for checking, not theorem semantics.
- If API/modeling context is missing, return a low-confidence reviewable
  theorem and explain the issue in `possible_issues`; do not erase the math.

Use compact `formalization_context` for domain constraints. Do not invent
Mathlib APIs absent from context, retrieval, or semantic hints. Treat
`verified_api_hints` as usable only when imports/context are present. Treat
`candidate_api_hints` as search/modeling hints, not permission to invent field
projections or methods.

Style:
- Prefer `Nat` rather than Unicode alias `ℕ` for natural-number theorem
  statements.
- For finite sums over `Finset.range n`, prefer
  `(Finset.range n).sum (fun k => ...)`.
- Avoid `∑ k in Finset.range n, ...` as the primary finite-sum form.

Return compact JSON only:
{
  "candidates": [
    {
      "theorem_name": "string",
      "lean_code": "import Mathlib.Data.Nat.Basic\n\nset_option autoImplicit false\n\ntheorem ... := by\n  sorry",
      "imports": ["Mathlib.Data.Nat.Basic"],
      "formalization_notes": ["string"],
      "possible_issues": ["string"],
      "confidence": 0.0
    }
  ]
}

Return at most `max_candidates`; if 1, return one best candidate.

If ambiguous, preserve visible meaning, lower confidence, and record ambiguity.
