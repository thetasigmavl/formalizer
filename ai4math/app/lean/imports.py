"""Safe Lean import rewriting for experimental checker strategies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from app.lean.sanitizer import strip_comments_and_strings


LEAN_IMPORT_STRATEGY_ENV = "AI4MATH_LEAN_IMPORT_STRATEGY"
MATHLIB_IMPORT_STRATEGY = "mathlib"
GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY = "generated_with_mathlib_fallback"
DEFAULT_LEAN_IMPORT_STRATEGY = GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY
SUPPORTED_LEAN_IMPORT_STRATEGIES = frozenset(
    {
        MATHLIB_IMPORT_STRATEGY,
        GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
    }
)

_SAFE_MODULE_RE = re.compile(r"^(?:Mathlib|Std|Init)(?:\.[A-Za-z][A-Za-z0-9_]*)*$")
_INIT_IMPORT = ("Init",)
_INIT_SAFE_ALLOWED_QUALIFIERS = frozenset({"Nat", "Int", "Bool"})
_INIT_SAFE_ALLOWED_CAPITALIZED = frozenset(
    {
        "And",
        "Bool",
        "Eq",
        "False",
        "Iff",
        "Int",
        "Nat",
        "Not",
        "Or",
        "Prop",
        "Sort",
        "True",
        "Type",
    }
)
_INIT_SAFE_ALLOWED_LOWER_IDENTIFIERS = frozenset(
    {
        "by",
        "else",
        "exists",
        "false",
        "forall",
        "fun",
        "if",
        "sorry",
        "then",
        "theorem",
        "true",
    }
)
_INIT_SAFE_FORBIDDEN_TOKENS = frozenset(
    {
        "BigOperators",
        "CommGroup",
        "Field",
        "Finset",
        "Fintype",
        "Group",
        "LinearOrderedField",
        "Mathlib",
        "Monoid",
        "Rat",
        "Real",
        "Ring",
        "Semigroup",
        "Set",
        "Std",
        "field",
        "linarith",
        "norm_num",
        "omega",
        "range",
        "ring",
        "simp",
        "sum",
    }
)
_INIT_SAFE_FORBIDDEN_COMMANDS = frozenset(
    {
        "attribute",
        "export",
        "local",
        "namespace",
        "noncomputable",
        "notation",
        "open",
        "section",
        "universe",
        "variable",
    }
)
_INIT_SAFE_FORBIDDEN_SUBSTRINGS = (
    "simp?",
    "import ",
    "∑",
    "ℝ",
    "ℚ",
    "ℕ",
    "ℤ",
    "⁻¹",
)


@dataclass(frozen=True)
class GeneratedImportPlan:
    modules: tuple[str, ...]
    safe: bool
    reason: str


@dataclass(frozen=True)
class InitFastPathPlan:
    checked_modules: tuple[str, ...]
    original_modules: tuple[str, ...]
    safe: bool
    reason: str
    explicit_init_only: bool
    import_minimized: bool


def normalize_import_strategy(value: str | None) -> str:
    normalized = (value or DEFAULT_LEAN_IMPORT_STRATEGY).strip().lower()
    if not normalized:
        normalized = DEFAULT_LEAN_IMPORT_STRATEGY
    if normalized not in SUPPORTED_LEAN_IMPORT_STRATEGIES:
        raise ValueError(
            f"{LEAN_IMPORT_STRATEGY_ENV} must be one of "
            f"{sorted(SUPPORTED_LEAN_IMPORT_STRATEGIES)}, got {normalized!r}"
        )
    return normalized


def plan_generated_imports(sanitized_code: str) -> GeneratedImportPlan:
    modules, unsafe_tokens = extract_top_import_modules(sanitized_code)
    if unsafe_tokens:
        return GeneratedImportPlan(
            modules=(),
            safe=False,
            reason=f"unsafe generated import token(s): {', '.join(unsafe_tokens)}",
        )
    if not modules:
        return GeneratedImportPlan(
            modules=(),
            safe=False,
            reason="no generated imports found",
        )
    if "Mathlib" in modules:
        return GeneratedImportPlan(
            modules=modules,
            safe=False,
            reason="generated imports include full Mathlib",
        )
    return GeneratedImportPlan(
        modules=modules,
        safe=True,
        reason="safe generated imports",
    )


def rewrite_to_generated_imports(sanitized_code: str, modules: Sequence[str]) -> str:
    return rewrite_top_import_block(sanitized_code, tuple(modules))


def rewrite_to_mathlib_import(sanitized_code: str) -> str:
    return rewrite_top_import_block(sanitized_code, ("Mathlib",))


def rewrite_to_init_import(sanitized_code: str) -> str:
    return rewrite_top_import_block(sanitized_code, _INIT_IMPORT)


def plan_init_fast_path(
    sanitized_code: str,
    *,
    import_inserted: bool = False,
) -> InitFastPathPlan:
    """Conservatively decide whether a theorem can be checked with `import Init`.

    This is a latency optimization only. It deliberately rejects many snippets
    Lean core could handle because an uncertain symbol must stay on the normal
    Lake/Mathlib checker path.
    """

    modules, unsafe_tokens, body = _split_top_import_block(sanitized_code)
    original_modules = () if import_inserted else modules
    explicit_init_only = bool(original_modules) and all(
        module == "Init" or module.startswith("Init.") for module in original_modules
    )
    import_minimized = original_modules != _INIT_IMPORT

    if unsafe_tokens:
        return InitFastPathPlan(
            checked_modules=_INIT_IMPORT,
            original_modules=original_modules,
            safe=False,
            reason=f"unsafe generated import token(s): {', '.join(unsafe_tokens)}",
            explicit_init_only=explicit_init_only,
            import_minimized=import_minimized,
        )
    if any(module == "Mathlib" or module.startswith("Mathlib.") for module in original_modules):
        return _init_fast_path_rejection(
            original_modules,
            explicit_init_only,
            import_minimized,
            "explicit Mathlib import requires the normal checker path",
        )

    scrubbed = strip_comments_and_strings(body)
    scrubbed = _remove_allowed_set_option_lines(scrubbed)
    user_identifiers = _init_safe_user_identifiers(scrubbed)
    if re.search(r"(?m)^\s*set_option\b", scrubbed):
        return _init_fast_path_rejection(
            original_modules,
            explicit_init_only,
            import_minimized,
            "non-core set_option is present",
        )

    lowered = scrubbed.lower()
    for command in _INIT_SAFE_FORBIDDEN_COMMANDS:
        if re.search(rf"(?m)^\s*{re.escape(command)}\b", lowered):
            return _init_fast_path_rejection(
                original_modules,
                explicit_init_only,
                import_minimized,
                f"Lean command {command!r} is outside the Init fast path",
            )

    for needle in _INIT_SAFE_FORBIDDEN_SUBSTRINGS:
        if needle in scrubbed:
            return _init_fast_path_rejection(
                original_modules,
                explicit_init_only,
                import_minimized,
                f"symbol or syntax {needle!r} requires the normal checker path",
            )

    for token in _INIT_SAFE_FORBIDDEN_TOKENS:
        if re.search(_token_pattern(token), scrubbed):
            return _init_fast_path_rejection(
                original_modules,
                explicit_init_only,
                import_minimized,
                f"symbol {token!r} requires the normal checker path",
            )

    unknown_qualifiers = sorted(
        {
            qualifier
            for qualifier in re.findall(r"\b([A-Za-z][A-Za-z0-9_']*)\s*\.", scrubbed)
            if qualifier not in _INIT_SAFE_ALLOWED_QUALIFIERS
            and qualifier not in user_identifiers
        }
    )
    if unknown_qualifiers:
        return _init_fast_path_rejection(
            original_modules,
            explicit_init_only,
            import_minimized,
            "qualified identifier(s) outside Init-safe set: "
            + ", ".join(unknown_qualifiers),
        )

    unknown_capitalized = sorted(
        {
            token
            for token in re.findall(r"\b[A-Z][A-Za-z0-9_']*\b", scrubbed)
            if len(token) > 1
            and token not in _INIT_SAFE_ALLOWED_CAPITALIZED
            and token not in user_identifiers
        }
    )
    if unknown_capitalized:
        return _init_fast_path_rejection(
            original_modules,
            explicit_init_only,
            import_minimized,
            "capitalized identifier(s) outside Init-safe set: "
            + ", ".join(unknown_capitalized),
        )

    unknown_lower_identifiers = sorted(
        {
            token
            for token in re.findall(r"\b[a-z_][A-Za-z0-9_']*\b", scrubbed)
            if token not in _INIT_SAFE_ALLOWED_LOWER_IDENTIFIERS
            and token not in user_identifiers
        }
    )
    if unknown_lower_identifiers:
        return _init_fast_path_rejection(
            original_modules,
            explicit_init_only,
            import_minimized,
            "lowercase identifier(s) outside Init-safe binding set: "
            + ", ".join(unknown_lower_identifiers),
        )

    return InitFastPathPlan(
        checked_modules=_INIT_IMPORT,
        original_modules=original_modules,
        safe=True,
        reason="surface syntax is Init-safe",
        explicit_init_only=explicit_init_only,
        import_minimized=import_minimized,
    )


def apply_suggested_imports(lean_code: str, modules: Sequence[str]) -> str:
    safe_modules = normalize_suggested_imports(modules)
    if not safe_modules:
        return lean_code
    if lean_code.strip().startswith("```"):
        return lean_code
    _existing_modules, unsafe_tokens = extract_top_import_modules(lean_code)
    if unsafe_tokens:
        return lean_code
    return rewrite_top_import_block(lean_code, safe_modules)


def normalize_suggested_imports(modules: Sequence[str]) -> tuple[str, ...]:
    normalized_modules: list[str] = []
    for raw_module in modules:
        module = str(raw_module).strip()
        if not module or not is_safe_import_module(module):
            return ()
        normalized_modules.append(module)
    return _dedupe_modules(normalized_modules)


def rewrite_top_import_block(sanitized_code: str, modules: Sequence[str]) -> str:
    safe_modules = tuple(_dedupe_modules(modules))
    if not safe_modules:
        safe_modules = ("Mathlib",)
    for module in safe_modules:
        if not is_safe_import_module(module):
            raise ValueError(f"Unsafe Lean import module: {module!r}")

    _existing, _unsafe, body = _split_top_import_block(sanitized_code)
    import_block = "".join(f"import {module}\n" for module in safe_modules)
    rewritten = f"{import_block}\n{body.lstrip(chr(10))}"
    if not rewritten.endswith("\n"):
        rewritten += "\n"
    return rewritten


def extract_top_import_modules(sanitized_code: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    modules, unsafe_tokens, _body = _split_top_import_block(sanitized_code)
    return modules, unsafe_tokens


def is_safe_import_module(module: str) -> bool:
    return bool(_SAFE_MODULE_RE.fullmatch(module))


def _split_top_import_block(sanitized_code: str) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    lines = sanitized_code.splitlines(keepends=True)
    prefix_end = 0
    block_comment_depth = 0
    while prefix_end < len(lines):
        stripped = lines[prefix_end].strip()
        if block_comment_depth:
            block_comment_depth = _next_block_comment_depth(stripped, block_comment_depth)
            prefix_end += 1
            continue
        if stripped.startswith("/-"):
            block_comment_depth = _next_block_comment_depth(stripped, block_comment_depth)
            prefix_end += 1
            continue
        if stripped == "" or stripped.startswith("--"):
            prefix_end += 1
            continue
        break

    index = prefix_end
    block_end = prefix_end
    seen_import = False
    modules: list[str] = []
    unsafe_tokens: list[str] = []

    while index < len(lines):
        stripped = lines[index].strip()
        if block_comment_depth:
            block_comment_depth = _next_block_comment_depth(stripped, block_comment_depth)
            if seen_import:
                block_end = index + 1
            index += 1
            continue
        if stripped.startswith("import "):
            seen_import = True
            block_end = index + 1
            raw_modules = stripped[len("import ") :].split()
            if not raw_modules:
                unsafe_tokens.append("<empty>")
            for module in raw_modules:
                if is_safe_import_module(module):
                    modules.append(module)
                else:
                    unsafe_tokens.append(module)
            index += 1
            continue
        if seen_import and (stripped == "" or stripped.startswith("--")):
            block_end = index + 1
            index += 1
            continue
        if seen_import and stripped.startswith("/-"):
            block_comment_depth = _next_block_comment_depth(stripped, block_comment_depth)
            block_end = index + 1
            index += 1
            continue
        break

    if not seen_import:
        return (), (), sanitized_code

    body = "".join(lines[:prefix_end]) + "".join(lines[block_end:])
    return tuple(_dedupe_modules(modules)), tuple(_dedupe_modules(unsafe_tokens)), body


def _next_block_comment_depth(line: str, depth: int) -> int:
    return max(0, depth + line.count("/-") - line.count("-/"))


def _dedupe_modules(modules: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for module in modules:
        if module not in seen:
            seen.add(module)
            result.append(module)
    return tuple(result)


def _init_fast_path_rejection(
    original_modules: Sequence[str],
    explicit_init_only: bool,
    import_minimized: bool,
    reason: str,
) -> InitFastPathPlan:
    return InitFastPathPlan(
        checked_modules=_INIT_IMPORT,
        original_modules=tuple(original_modules),
        safe=False,
        reason=reason,
        explicit_init_only=explicit_init_only,
        import_minimized=import_minimized,
    )


def _remove_allowed_set_option_lines(source: str) -> str:
    return re.sub(
        r"(?m)^\s*set_option\s+autoImplicit\s+(?:=|:=)?\s*false\s*$",
        "",
        source,
    )


def _token_pattern(token: str) -> str:
    return rf"(?<![A-Za-z0-9_']){re.escape(token)}(?![A-Za-z0-9_'])"


def _init_safe_user_identifiers(source: str) -> set[str]:
    identifiers: set[str] = set()
    theorem_match = re.search(r"\btheorem\s+([A-Za-z_][A-Za-z0-9_']*)", source)
    if theorem_match:
        identifiers.add(theorem_match.group(1))

    for binder in re.findall(r"[\(\{\[]\s*([^:\)\}\]]+?)\s*:", source):
        for token in re.findall(r"\b[A-Za-z_][A-Za-z0-9_']*\b", binder):
            identifiers.add(token)

    for quantifier in re.findall(r"(?:∀|forall|∃|exists)\s+([^:,]+?)\s*:", source):
        for token in re.findall(r"\b[A-Za-z_][A-Za-z0-9_']*\b", quantifier):
            identifiers.add(token)

    return identifiers
