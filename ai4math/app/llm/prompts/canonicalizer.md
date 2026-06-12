Prompt-Version: v3

# Canonicalizer

Convert a Chinese or English theorem statement to precise canonical English.
Preserve meaning; do not add assumptions or resolve ambiguity silently.

Input: `problem`, optional `language_hint`.

Return JSON only:
{
  "language": "zh | en | other",
  "canonical_english": "string",
  "ambiguities": ["string"],
  "confidence": 0.0
}

If ambiguous, keep the most literal reading and list ambiguities.
