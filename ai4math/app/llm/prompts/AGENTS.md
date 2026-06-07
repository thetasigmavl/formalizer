# Prompt Files Agent Guide

Store prompt templates here as versioned text or Markdown files. Do not bury
important prompt behavior inside Python strings unless there is a clear test
benefit.

## Required Prompt Files

Create these files during implementation:

```text
canonicalizer.md
normalizer.md
formalizer.md
backtranslator.md
critic.md
repair.md
```

## Prompt Versioning

Every pipeline output should record a prompt hash or version. If a prompt
changes in a way that could affect outputs, update the version.

## Style

Prompts must be explicit and short enough to audit. They should include:

- task definition
- input fields
- output JSON schema
- failure behavior
- examples only when useful

Do not put large benchmark sets directly into prompt files. Retrieve few-shot
examples dynamically from trusted examples.

## Formalizer Prompt Requirements

The formalizer prompt must contain these constraints:

```text
Generate Lean 4 theorem statements using Mathlib.
Do not generate a proof.
Use theorem, not example.
Use a safe narrower import only when known; otherwise use import Mathlib.
Use set_option autoImplicit false.
The theorem body must be by sorry.
Do not add assumptions absent from the informal theorem.
Do not replace a structure with a stronger one unless explicitly required.
Return JSON only.
```
