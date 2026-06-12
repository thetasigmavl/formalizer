"""Offline Mathlib semantic context extraction for validation reports.

This module is deterministic report metadata only. It does not call Lean,
Loogle, network services, providers, or environment files.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from app.lean.sanitizer import strip_comments_and_strings
from app.validation.assumption_check import extract_theorem_binders


JsonDict = dict[str, Any]
RESOLVER_NAME = "fixture_mathlib_context_resolver"
RESOLVER_VERSION = "mathlib_context_fixture_v0"


@dataclass(frozen=True)
class LeanSymbolOccurrence:
    symbol: str
    normalized_symbol: str
    kind: str
    raw: str
    evidence: str
    location: JsonDict | None = None

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class LeanSymbolExtractionResult:
    theorem_name: str | None
    symbols: list[LeanSymbolOccurrence] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)
    has_mathlib_import: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> JsonDict:
        return {
            "theorem_name": self.theorem_name,
            "symbols": [symbol.to_dict() for symbol in self.symbols],
            "imports": list(self.imports),
            "has_mathlib_import": self.has_mathlib_import,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class MathlibContextItem:
    symbol: str
    canonical_name: str
    kind: str
    mathlib_area: str
    description: str
    semantic_tags: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    source: str = "fixture"
    confidence: float = 1.0
    type_signature: str | None = None

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass(frozen=True)
class MathlibContextResult:
    extracted_symbols: list[JsonDict]
    resolved_items: list[JsonDict]
    unresolved_symbols: list[str]
    warnings: list[str]
    resolver_name: str
    resolver_version: str
    theorem_name: str | None = None
    imports: list[str] = field(default_factory=list)
    has_mathlib_import: bool = False
    extraction_notes: list[str] = field(default_factory=list)

    def to_dict(self) -> JsonDict:
        return asdict(self)


class MathlibContextResolver(Protocol):
    resolver_name: str
    resolver_version: str

    def resolve(self, extraction: LeanSymbolExtractionResult) -> MathlibContextResult:
        """Resolve extracted Lean symbols into compact Mathlib context."""


class FixtureMathlibContextResolver:
    resolver_name = RESOLVER_NAME
    resolver_version = RESOLVER_VERSION

    def __init__(self, items: list[MathlibContextItem] | None = None) -> None:
        self._items = list(items or _fixture_items())
        self._alias_index = _alias_index(self._items)

    def resolve(self, extraction: LeanSymbolExtractionResult) -> MathlibContextResult:
        resolved: list[MathlibContextItem] = []
        resolved_keys: set[str] = set()
        unresolved: list[str] = []
        seen_unresolved: set[str] = set()

        for occurrence in extraction.symbols:
            if not _should_resolve_occurrence(occurrence):
                continue
            key = _lookup_key(occurrence)
            item = self._alias_index.get(key)
            if item is None and occurrence.symbol != key:
                item = self._alias_index.get(occurrence.symbol)
            if item is None:
                if key not in seen_unresolved:
                    seen_unresolved.add(key)
                    unresolved.append(key)
                continue
            if item.canonical_name not in resolved_keys:
                resolved_keys.add(item.canonical_name)
                resolved.append(item)

        warnings: list[str] = []
        if unresolved:
            warnings.append(
                "Some extracted symbols are not covered by the offline Mathlib fixture resolver."
            )

        return MathlibContextResult(
            extracted_symbols=[symbol.to_dict() for symbol in extraction.symbols],
            resolved_items=[item.to_dict() for item in resolved],
            unresolved_symbols=unresolved,
            warnings=warnings,
            resolver_name=self.resolver_name,
            resolver_version=self.resolver_version,
            theorem_name=extraction.theorem_name,
            imports=list(extraction.imports),
            has_mathlib_import=extraction.has_mathlib_import,
            extraction_notes=list(extraction.notes),
        )


def extract_lean_symbols(lean_code: str) -> LeanSymbolExtractionResult:
    """Conservatively extract Lean symbols from a theorem statement.

    The extractor is intentionally shallow. It recognizes common MVP theorem
    statement surface syntax without trying to parse the Lean grammar.
    """

    normalized = lean_code.replace("\r\n", "\n").replace("\r", "\n")
    scrubbed = strip_comments_and_strings(normalized)
    imports = _extract_imports(scrubbed)
    theorem_name = _extract_theorem_name(scrubbed)
    statement, statement_offset = _statement_region(scrubbed)
    notes: list[str] = []
    if theorem_name is None:
        notes.append("No theorem declaration name was detected.")

    symbols: list[LeanSymbolOccurrence] = []
    symbols.extend(_binder_variable_occurrences(scrubbed, normalized))
    symbols.extend(_known_symbol_occurrences(statement, normalized, statement_offset))
    symbols.extend(_operator_occurrences(statement, normalized, statement_offset))
    symbols.extend(
        _unknown_identifier_occurrences(
            statement,
            normalized,
            statement_offset,
            theorem_name,
            imports,
            symbols,
        )
    )
    symbols = _dedupe_occurrences(symbols)

    return LeanSymbolExtractionResult(
        theorem_name=theorem_name,
        symbols=symbols,
        imports=imports,
        has_mathlib_import=any(item == "Mathlib" or item.startswith("Mathlib.") for item in imports),
        notes=notes,
    )


def build_fixture_mathlib_context(lean_code: str) -> JsonDict:
    """Build the default offline fixture context report for a Lean statement."""

    try:
        extraction = extract_lean_symbols(lean_code)
        return FixtureMathlibContextResolver().resolve(extraction).to_dict()
    except Exception as exc:  # pragma: no cover - defensive metadata boundary
        return MathlibContextResult(
            extracted_symbols=[],
            resolved_items=[],
            unresolved_symbols=[],
            warnings=[f"Mathlib context extraction failed: {type(exc).__name__}"],
            resolver_name=RESOLVER_NAME,
            resolver_version=RESOLVER_VERSION,
        ).to_dict()


def _fixture_items() -> list[MathlibContextItem]:
    return [
        MathlibContextItem(
            symbol="Nat",
            canonical_name="Nat",
            kind="type",
            mathlib_area="data.nat",
            type_signature="Type",
            description="Natural numbers.",
            semantic_tags=["natural_number", "discrete", "number_theory"],
            aliases=["Nat"],
        ),
        MathlibContextItem(
            symbol="Int",
            canonical_name="Int",
            kind="type",
            mathlib_area="data.int",
            type_signature="Type",
            description="Integers.",
            semantic_tags=["integer", "number_theory"],
            aliases=["Int"],
        ),
        MathlibContextItem(
            symbol="Real",
            canonical_name="Real",
            kind="type",
            mathlib_area="data.real",
            type_signature="Type",
            description="Real numbers.",
            semantic_tags=["real_number", "ordered_field", "analysis"],
            aliases=["Real"],
        ),
        MathlibContextItem(
            symbol="Rat",
            canonical_name="Rat",
            kind="type",
            mathlib_area="data.rat",
            type_signature="Type",
            description="Rational numbers.",
            semantic_tags=["rational_number", "field", "number_theory"],
            aliases=["Rat"],
        ),
        MathlibContextItem(
            symbol="Prop",
            canonical_name="Prop",
            kind="type",
            mathlib_area="core",
            type_signature="Type",
            description="Universe of propositions.",
            semantic_tags=["proposition", "logical_statement"],
            aliases=["Prop"],
        ),
        MathlibContextItem(
            symbol="Finset",
            canonical_name="Finset",
            kind="namespace",
            mathlib_area="finset",
            description="Namespace and type family for finite sets.",
            semantic_tags=["finite_set", "collection", "namespace"],
            aliases=["Finset"],
        ),
        MathlibContextItem(
            symbol="Finset.range",
            canonical_name="Finset.range",
            kind="function",
            mathlib_area="finset",
            type_signature="Nat -> Finset Nat",
            description="Finite set of natural numbers below n, used as a finite index range.",
            semantic_tags=["finite_set", "finite_index_range", "natural_number", "zero_based"],
            aliases=["Finset.range", "range"],
        ),
        MathlibContextItem(
            symbol="Finset.sum",
            canonical_name="Finset.sum",
            kind="function",
            mathlib_area="finset",
            description="Finite sum over a Finset.",
            semantic_tags=["finite_sum", "collection_operator", "sum"],
            aliases=["Finset.sum", "sum", ".sum"],
        ),
        MathlibContextItem(
            symbol="List",
            canonical_name="List",
            kind="type",
            mathlib_area="data.list",
            description="Finite ordered lists.",
            semantic_tags=["list", "collection", "ordered_collection"],
            aliases=["List"],
        ),
        MathlibContextItem(
            symbol="Set",
            canonical_name="Set",
            kind="type",
            mathlib_area="data.set",
            description="Sets over a type.",
            semantic_tags=["set", "collection", "membership"],
            aliases=["Set"],
        ),
        MathlibContextItem(
            symbol="∈",
            canonical_name="Membership.mem",
            kind="operator",
            mathlib_area="core",
            description="Membership relation notation.",
            semantic_tags=["membership", "relation", "collection"],
            aliases=["∈", "Membership.mem", "mem"],
        ),
        MathlibContextItem(
            symbol="Group",
            canonical_name="Group",
            kind="typeclass",
            mathlib_area="algebra",
            type_signature="Type u -> Type u",
            description="Group structure with multiplication, identity, and inverse.",
            semantic_tags=["group", "multiplication", "identity", "inverse"],
            aliases=["Group"],
        ),
        MathlibContextItem(
            symbol="CommGroup",
            canonical_name="CommGroup",
            kind="typeclass",
            mathlib_area="algebra",
            type_signature="Type u -> Type u",
            description="Commutative group structure; this is stronger than Group.",
            semantic_tags=[
                "commutative",
                "commutative_group",
                "stronger_than_group",
                "group",
                "multiplication",
                "identity",
                "inverse",
            ],
            aliases=["CommGroup"],
        ),
        MathlibContextItem(
            symbol="Monoid",
            canonical_name="Monoid",
            kind="typeclass",
            mathlib_area="algebra",
            type_signature="Type u -> Type u",
            description="Monoid structure with multiplication and identity; inverse is not required.",
            semantic_tags=["monoid", "multiplication", "identity", "no_inverse"],
            aliases=["Monoid"],
        ),
        MathlibContextItem(
            symbol="Semigroup",
            canonical_name="Semigroup",
            kind="typeclass",
            mathlib_area="algebra",
            type_signature="Type u -> Type u",
            description="Semigroup structure with associative multiplication.",
            semantic_tags=["semigroup", "multiplication", "no_identity", "no_inverse"],
            aliases=["Semigroup"],
        ),
        MathlibContextItem(
            symbol="=",
            canonical_name="Eq",
            kind="operator",
            mathlib_area="core",
            description="Equality relation.",
            semantic_tags=["equality", "relation", "proposition"],
            aliases=["=", "Eq"],
        ),
        MathlibContextItem(
            symbol="*",
            canonical_name="Mul.mul",
            kind="operator",
            mathlib_area="algebra",
            description="Overloaded multiplication notation.",
            semantic_tags=["multiplication", "binary_operator", "overloaded"],
            aliases=["*", "Mul.mul"],
        ),
        MathlibContextItem(
            symbol="^",
            canonical_name="Pow.pow",
            kind="operator",
            mathlib_area="algebra",
            description="Power notation.",
            semantic_tags=["power", "exponentiation", "iteration", "notation"],
            aliases=["^", "Pow.pow", "pow"],
        ),
        MathlibContextItem(
            symbol="⁻¹",
            canonical_name="Inv.inv",
            kind="notation",
            mathlib_area="algebra",
            description="Inverse notation, requiring an inverse-capable structure.",
            semantic_tags=["inverse", "notation", "requires_inverse_structure"],
            aliases=["⁻¹", "Inv.inv", "inv"],
        ),
        MathlibContextItem(
            symbol="1",
            canonical_name="OfNat.ofNat 1 / One.one",
            kind="notation",
            mathlib_area="core",
            description="Literal one or algebraic identity, depending on type.",
            semantic_tags=["one", "identity", "numeric_literal", "overloaded"],
            aliases=["1", "One.one"],
        ),
        MathlibContextItem(
            symbol="<",
            canonical_name="LT.lt",
            kind="operator",
            mathlib_area="order",
            description="Strict less-than relation.",
            semantic_tags=["order", "strict_inequality", "less_than"],
            aliases=["<", "LT.lt"],
        ),
        MathlibContextItem(
            symbol=">",
            canonical_name="GT.gt",
            kind="operator",
            mathlib_area="order",
            description="Strict greater-than relation.",
            semantic_tags=["order", "strict_inequality", "greater_than"],
            aliases=[">", "GT.gt"],
        ),
        MathlibContextItem(
            symbol="≤",
            canonical_name="LE.le",
            kind="operator",
            mathlib_area="order",
            description="Less-than-or-equal relation.",
            semantic_tags=["order", "weak_inequality", "less_equal"],
            aliases=["≤", "LE.le"],
        ),
        MathlibContextItem(
            symbol="≥",
            canonical_name="GE.ge",
            kind="operator",
            mathlib_area="order",
            description="Greater-than-or-equal relation.",
            semantic_tags=["order", "weak_inequality", "greater_equal"],
            aliases=["≥", "GE.ge"],
        ),
    ]


def _extract_imports(source: str) -> list[str]:
    imports: list[str] = []
    for match in re.finditer(r"(?m)^\s*import\s+(.+?)\s*$", source):
        for module in match.group(1).split():
            if module and module not in imports:
                imports.append(module)
    return imports


def _extract_theorem_name(source: str) -> str | None:
    match = re.search(r"(?<![A-Za-z0-9_'])theorem\s+([A-Za-z_][A-Za-z0-9_'.]*)", source)
    return match.group(1) if match else None


def _statement_region(source: str) -> tuple[str, int]:
    marker = re.search(r"(?<![A-Za-z0-9_'])theorem(?![A-Za-z0-9_'])", source)
    if not marker:
        return source, 0
    body_marker = source.find(":=", marker.end())
    if body_marker == -1:
        return source[marker.start() :], marker.start()
    return source[marker.start() : body_marker], marker.start()


def _binder_variable_occurrences(source: str, original: str) -> list[LeanSymbolOccurrence]:
    theorem_start = _theorem_start(source)
    symbols: list[LeanSymbolOccurrence] = []
    for binder in extract_theorem_binders(source):
        if not binder.names:
            continue
        binder_index = source.find(binder.raw, theorem_start)
        for name in binder.names:
            if not _is_identifier(name):
                continue
            symbols.append(
                LeanSymbolOccurrence(
                    symbol=name,
                    normalized_symbol=name,
                    kind="binder_type",
                    raw=binder.raw,
                    evidence=f"binder variable with type {binder.type_expr or 'unknown'}",
                    location=_location(original, binder_index) if binder_index >= 0 else None,
                )
            )
    return symbols


def _known_symbol_occurrences(
    source: str,
    original: str,
    base_offset: int,
) -> list[LeanSymbolOccurrence]:
    symbols: list[LeanSymbolOccurrence] = []
    for item in _known_patterns():
        for match in re.finditer(item["pattern"], source):
            symbols.append(
                LeanSymbolOccurrence(
                    symbol=item["symbol"],
                    normalized_symbol=item["normalized_symbol"],
                    kind=item["kind"],
                    raw=match.group(0),
                    evidence=item["evidence"],
                    location=_location(original, base_offset + match.start()),
                )
            )
    return symbols


def _operator_occurrences(
    source: str,
    original: str,
    base_offset: int,
) -> list[LeanSymbolOccurrence]:
    symbols: list[LeanSymbolOccurrence] = []
    for index, char in enumerate(source):
        if char == "=" and _is_equality_operator(source, index):
            symbols.append(_operator(char, "=", "operator", source, original, base_offset, index))
        elif char == "*" and _is_multiplication_operator(source, index):
            symbols.append(_operator(char, "*", "operator", source, original, base_offset, index))
        elif char == "^":
            symbols.append(_operator(char, "^", "operator", source, original, base_offset, index))
        elif char == "⁻" and source[index : index + 2] == "⁻¹":
            symbols.append(_operator("⁻¹", "⁻¹", "notation", source, original, base_offset, index))
        elif char == "1" and _is_literal_one(source, index):
            symbols.append(_operator(char, "1", "notation", source, original, base_offset, index))
        elif char == "∈":
            symbols.append(_operator(char, "∈", "operator", source, original, base_offset, index))
        elif char in {"<", ">", "≤", "≥"} and _is_order_operator(source, index):
            symbols.append(_operator(char, char, "operator", source, original, base_offset, index))
    return symbols


def _unknown_identifier_occurrences(
    source: str,
    original: str,
    base_offset: int,
    theorem_name: str | None,
    imports: list[str],
    existing_symbols: list[LeanSymbolOccurrence],
) -> list[LeanSymbolOccurrence]:
    known = {symbol.normalized_symbol for symbol in existing_symbols}
    known.update(_reserved_identifiers())
    known.update(imports)
    if theorem_name is not None:
        known.add(theorem_name)
    binder_variables = {
        symbol.normalized_symbol
        for symbol in existing_symbols
        if symbol.kind == "binder_type"
    }

    symbols: list[LeanSymbolOccurrence] = []
    for match in re.finditer(r"\b[A-Za-z][A-Za-z0-9_']*(?:\.[A-Za-z][A-Za-z0-9_']*)*\b", source):
        token = match.group(0)
        if token in known or token in binder_variables:
            continue
        if token.split(".")[0] in binder_variables:
            continue
        if token.islower() and "." not in token:
            continue
        symbols.append(
            LeanSymbolOccurrence(
                symbol=token,
                normalized_symbol=token,
                kind="unknown",
                raw=token,
                evidence="unresolved identifier-like token in theorem statement",
                location=_location(original, base_offset + match.start()),
            )
        )
    return symbols


def _known_patterns() -> list[JsonDict]:
    word = r"(?<![A-Za-z0-9_'.]){}(?![A-Za-z0-9_'])"
    return [
        {
            "symbol": "Finset",
            "normalized_symbol": "Finset",
            "kind": "namespace",
            "pattern": word.format("Finset"),
            "evidence": "namespace/type token",
        },
        {
            "symbol": "Finset.range",
            "normalized_symbol": "Finset.range",
            "kind": "function",
            "pattern": r"(?<![A-Za-z0-9_'.])Finset\.range(?![A-Za-z0-9_'])",
            "evidence": "qualified finite range function",
        },
        {
            "symbol": ".sum",
            "normalized_symbol": "sum",
            "kind": "function",
            "pattern": r"\.sum(?![A-Za-z0-9_'])",
            "evidence": "Finset method-style sum notation",
        },
        {
            "symbol": "sum",
            "normalized_symbol": "sum",
            "kind": "function",
            "pattern": word.format("sum"),
            "evidence": "unqualified sum token",
        },
        {
            "symbol": "range",
            "normalized_symbol": "range",
            "kind": "function",
            "pattern": word.format("range"),
            "evidence": "unqualified range token",
        },
        *[
            {
                "symbol": token,
                "normalized_symbol": token,
                "kind": "typeclass" if token in {"Group", "CommGroup", "Monoid", "Semigroup"} else "type",
                "pattern": word.format(re.escape(token)),
                "evidence": "recognized typeclass token"
                if token in {"Group", "CommGroup", "Monoid", "Semigroup"}
                else "recognized type token",
            }
            for token in (
                "Nat",
                "Int",
                "Real",
                "Rat",
                "Prop",
                "List",
                "Set",
                "Group",
                "CommGroup",
                "Monoid",
                "Semigroup",
            )
        ],
    ]


def _operator(
    symbol: str,
    normalized_symbol: str,
    kind: str,
    source: str,
    original: str,
    base_offset: int,
    index: int,
) -> LeanSymbolOccurrence:
    return LeanSymbolOccurrence(
        symbol=symbol,
        normalized_symbol=normalized_symbol,
        kind=kind,
        raw=source[index : index + len(symbol)],
        evidence="recognized notation/operator token",
        location=_location(original, base_offset + index),
    )


def _is_equality_operator(source: str, index: int) -> bool:
    prev_char = source[index - 1] if index > 0 else ""
    next_char = source[index + 1] if index + 1 < len(source) else ""
    return prev_char not in {":", "!", "<", ">", "="} and next_char != "="


def _is_multiplication_operator(source: str, index: int) -> bool:
    prefix = source[max(0, index - 5) : index]
    return not prefix.endswith("Type")


def _is_literal_one(source: str, index: int) -> bool:
    prev_char = source[index - 1] if index > 0 else ""
    next_char = source[index + 1] if index + 1 < len(source) else ""
    return not (prev_char.isalnum() or prev_char in "_.") and not (next_char.isalnum() or next_char in "_.")


def _is_order_operator(source: str, index: int) -> bool:
    char = source[index]
    prev_char = source[index - 1] if index > 0 else ""
    next_char = source[index + 1] if index + 1 < len(source) else ""
    if char in {"<", ">"} and next_char in {"=", ">"}:
        return False
    if char in {"<", ">"} and prev_char in {"<", "=", "-"}:
        return False
    return True


def _lookup_key(occurrence: LeanSymbolOccurrence) -> str:
    return occurrence.normalized_symbol or occurrence.symbol


def _should_resolve_occurrence(occurrence: LeanSymbolOccurrence) -> bool:
    return occurrence.kind != "binder_type"


def _alias_index(items: list[MathlibContextItem]) -> dict[str, MathlibContextItem]:
    index: dict[str, MathlibContextItem] = {}
    for item in items:
        for alias in {item.symbol, item.canonical_name, *item.aliases}:
            index[alias] = item
    return index


def _dedupe_occurrences(symbols: list[LeanSymbolOccurrence]) -> list[LeanSymbolOccurrence]:
    result: list[LeanSymbolOccurrence] = []
    seen: set[tuple[str, str, str, str]] = set()
    for symbol in symbols:
        location_key = ""
        if symbol.location is not None:
            location_key = f"{symbol.location.get('line')}:{symbol.location.get('column')}"
        key = (symbol.normalized_symbol, symbol.kind, symbol.raw, location_key)
        if key in seen:
            continue
        seen.add(key)
        result.append(symbol)
    return result


def _location(source: str, index: int) -> JsonDict:
    if index < 0:
        return {"line": 1, "column": 1}
    line = source.count("\n", 0, index) + 1
    last_newline = source.rfind("\n", 0, index)
    column = index + 1 if last_newline == -1 else index - last_newline
    return {"line": line, "column": column}


def _theorem_start(source: str) -> int:
    match = re.search(r"(?<![A-Za-z0-9_'])theorem(?![A-Za-z0-9_'])", source)
    return match.start() if match else 0


def _is_identifier(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_']*", value))


def _reserved_identifiers() -> set[str]:
    return {
        "Type",
        "Sort",
        "import",
        "set_option",
        "theorem",
        "example",
        "by",
        "sorry",
        "fun",
        "where",
        "let",
        "in",
        "if",
        "then",
        "else",
        "forall",
        "True",
        "False",
        "Mathlib",
    }
