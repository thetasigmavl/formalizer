from __future__ import annotations

import unittest

from app.core.normalization_policy import (
    BASE_ONLY,
    PROBABILITY_ENRICHMENT,
    decide_normalization_policy,
)


class NormalizationPolicyTests(unittest.TestCase):
    def test_ordinary_math_defaults_to_base_only(self) -> None:
        ordinary_cases = [
            ("For every natural number n, the sum of the first n odd numbers is n squared.", "number_theory"),
            ("Every subgroup of a cyclic group is cyclic.", "group_theory"),
            ("If x and y are real numbers and x <= y, then x + 1 <= y + 1.", "analysis"),
            ("The base angles of an isosceles triangle are equal.", "geometry"),
        ]

        for canonical, domain_hint in ordinary_cases:
            with self.subTest(domain_hint=domain_hint):
                decision = decide_normalization_policy(
                    canonical_english=canonical,
                    domain_hint=domain_hint,
                    problem_text=canonical,
                    base_normalized_intent={"domain": domain_hint},
                )

                self.assertEqual(decision.decision, BASE_ONLY)
                self.assertFalse(decision.enrichment_required)
                self.assertEqual(decision.matched_signals, [])

    def test_probability_keywords_trigger_probability_enrichment(self) -> None:
        canonical = (
            "A simple symmetric random walk on Z^d is recurrent in dimensions "
            "one and two and transient in dimension at least three."
        )

        decision = decide_normalization_policy(
            canonical_english=canonical,
            domain_hint=None,
            problem_text="Polya recurrence theorem for random walks.",
            base_normalized_intent={"domain": "probability"},
        )

        self.assertEqual(decision.decision, PROBABILITY_ENRICHMENT)
        self.assertEqual(decision.enrichment_prompt, "normalizer_probability")
        self.assertTrue(decision.enrichment_required)
        self.assertTrue(any("random walk" in signal for signal in decision.matched_signals))

    def test_accented_polya_keyword_triggers_probability_enrichment(self) -> None:
        decision = decide_normalization_policy(
            canonical_english="Po\u0301lya recurrence theorem for random walks.",
            domain_hint=None,
            problem_text=None,
            base_normalized_intent=None,
        )

        self.assertEqual(decision.decision, PROBABILITY_ENRICHMENT)
        self.assertIn("keyword:p\u00f3lya", decision.matched_signals)

    def test_base_semantic_ir_probability_domain_tags_trigger_enrichment(self) -> None:
        decision = decide_normalization_policy(
            canonical_english="A theorem about a process.",
            domain_hint=None,
            problem_text=None,
            base_normalized_intent={
                "domain": "analysis",
                "semantic_ir": {"domain_tags": ["stochastic_process"]},
            },
        )

        self.assertEqual(decision.decision, PROBABILITY_ENRICHMENT)
        self.assertIn("domain:stochastic_process", decision.matched_signals)


if __name__ == "__main__":
    unittest.main()
