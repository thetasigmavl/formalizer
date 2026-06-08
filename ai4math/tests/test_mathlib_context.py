from __future__ import annotations

import unittest

from app.validation.audit_fixtures import (
    COMM_GROUP_LEAN,
    MONOID_INVERSE_MODEL_LEAN,
    ODD_SUM_LEAN,
)
from app.validation.mathlib_context import (
    FixtureMathlibContextResolver,
    extract_lean_symbols,
)


GROUP_INVERSE_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem group_inverse_mul {G : Type*} [Group G] (a : G) :
    a * a⁻¹ = 1 := by
  sorry
"""


UNKNOWN_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem unknown_statement (x : MysteryType) :
    Custom.Namespace.foo x = x := by
  sorry
"""


class MathlibContextTests(unittest.TestCase):
    def test_extractor_reads_odd_sum_statement_symbols(self) -> None:
        result = extract_lean_symbols(ODD_SUM_LEAN)
        symbols = _normalized_symbols(result)

        self.assertEqual(result.theorem_name, "number_theory_sum_first_n_odd_numbers")
        self.assertIn("Mathlib", result.imports)
        self.assertTrue(result.has_mathlib_import)
        for expected in ("Nat", "Finset.range", "sum", "^", "="):
            self.assertIn(expected, symbols)

    def test_extractor_reads_group_inverse_statement_symbols(self) -> None:
        result = extract_lean_symbols(GROUP_INVERSE_LEAN)
        symbols = _normalized_symbols(result)

        self.assertEqual(result.theorem_name, "group_inverse_mul")
        for expected in ("Group", "*", "⁻¹", "1", "="):
            self.assertIn(expected, symbols)

    def test_fixture_resolver_resolves_known_and_keeps_unknown(self) -> None:
        resolver = FixtureMathlibContextResolver()
        result = resolver.resolve(extract_lean_symbols(UNKNOWN_LEAN))
        resolved = _canonical_names(result.to_dict())

        self.assertIn("Eq", resolved)
        self.assertIn("MysteryType", result.unresolved_symbols)
        self.assertIn("Custom.Namespace.foo", result.unresolved_symbols)
        self.assertGreaterEqual(len(result.warnings), 1)

    def test_commgroup_context_marks_commutative_stronger_group_semantics(self) -> None:
        result = FixtureMathlibContextResolver().resolve(extract_lean_symbols(COMM_GROUP_LEAN))
        comm_group = _resolved_item(result.to_dict(), "CommGroup")

        self.assertIn("commutative", comm_group["semantic_tags"])
        self.assertIn("stronger_than_group", comm_group["semantic_tags"])
        self.assertIn("group", comm_group["semantic_tags"])
        self.assertIn("commutative group", comm_group["description"].lower())

    def test_monoid_context_does_not_claim_inverse_capability(self) -> None:
        result = FixtureMathlibContextResolver().resolve(
            extract_lean_symbols(MONOID_INVERSE_MODEL_LEAN)
        )
        monoid = _resolved_item(result.to_dict(), "Monoid")

        self.assertIn("monoid", monoid["semantic_tags"])
        self.assertIn("no_inverse", monoid["semantic_tags"])
        self.assertIn("inverse is not required", monoid["description"])
        self.assertNotIn("inverse", monoid["semantic_tags"])


def _normalized_symbols(result: object) -> set[str]:
    return {
        symbol.normalized_symbol
        for symbol in result.symbols  # type: ignore[attr-defined]
    }


def _canonical_names(report: dict[str, object]) -> set[str]:
    items = report.get("resolved_items")
    if not isinstance(items, list):
        return set()
    return {
        item["canonical_name"]
        for item in items
        if isinstance(item, dict) and isinstance(item.get("canonical_name"), str)
    }


def _resolved_item(report: dict[str, object], canonical_name: str) -> dict[str, object]:
    items = report.get("resolved_items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and item.get("canonical_name") == canonical_name:
                return item
    raise AssertionError(f"missing resolved item {canonical_name}")


if __name__ == "__main__":
    unittest.main()
