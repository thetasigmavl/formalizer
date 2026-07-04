# LLM Agent Guide

`app/llm` owns all language-model interaction. Other modules should never call
provider SDKs directly.

## Roles

Implement separate prompt roles:

- Canonicalizer: Chinese or English problem -> canonical English
- Normalizer: canonical English -> structured mathematical intent
- Formalizer: intent + retrieval -> Lean theorem candidates
- Backtranslator: Lean theorem -> natural-language paraphrase
- Critic: original intent vs Lean theorem -> semantic judgment

Do not combine these into one large opaque prompt. Normalization is split:
live `/formalize` uses the deterministic normalizer in `app.core` first, and
the LLM base normalizer is reserved for explicit/offline use. The deterministic
`app.core.normalization_policy` decides whether enrichment would be useful;
`normalizer_probability` is only an explicit/offline enrichment prompt for
probability, stochastic-process, random-walk, Polya, Markov, recurrence,
transience, or almost-sure signals.
Ordinary algebra, number theory, geometry, inequalities, and basic analysis
requests must stay on the deterministic base path.

## Provider Abstraction

Create a provider-agnostic client interface. The production target is GPT-5.5,
but code should be testable with mocks.

The client should record:

- provider
- model
- prompt version or hash
- temperature
- token limits
- raw response
- parsed response

## Output Format

All LLM calls that feed the pipeline must return JSON matching a schema. Reject
or repair malformed JSON instead of guessing.

## Canonicalizer Output

```json
{
  "language": "zh",
  "canonical_english": "For every natural number n, ...",
  "ambiguities": [],
  "confidence": 0.93
}
```

## Normalizer Output

```json
{
  "domain": "number_theory",
  "variables": [
    {"name": "n", "type": "Nat", "role": "quantity"}
  ],
  "assumptions": [],
  "claim": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
  "formal_choices": [
    "Use Nat for n",
    "Use Finset.range n"
  ],
  "semantic_ir": {
    "variables": [],
    "quantifiers": [],
    "assumptions": [],
    "conclusion": "sum_{k=0}^{n-1} (2*k + 1) = n^2",
    "theorem_family": "finite_sum_identity",
    "validation_expectations": []
  },
  "ambiguities": [],
  "confidence": 0.91
}
```

## Formalizer Output

```json
{
  "candidates": [
    {
      "theorem_name": "number_theory_sum_first_n_odd_numbers",
      "lean_code": "import Mathlib\n\nset_option autoImplicit false\n\ntheorem ... := by\n  sorry",
      "imports": ["Mathlib"],
      "formalization_notes": [
        "Finset.range n represents k = 0,...,n-1."
      ],
      "possible_issues": [],
      "confidence": 0.86
    }
  ]
}
```

## Prompt Safety Rules

Formalizer prompts must say:

- Use Lean 4 and Mathlib.
- Generate theorem statements only.
- Use `theorem`, not `example`.
- Use a safe narrower import only when known; otherwise use `import Mathlib`.
- Use `set_option autoImplicit false`.
- Do not add assumptions absent from the informal problem.
- Do not use `axiom`, `constant`, `unsafe`, or custom fake definitions.
- The proof body should be `:= by sorry`.

## Critic Rules

The critic must compare:

- variables
- domains
- quantifiers
- assumptions
- conclusion
- indexing
- typeclass strength
- finite/infinite object choices
- Nat vs Int vs Rat vs Real

Allowed labels:

```text
PASS
FAIL
UNCERTAIN
```

Use `UNCERTAIN` when the original problem is ambiguous or the Lean statement may
be a reasonable but non-obvious formalization.
