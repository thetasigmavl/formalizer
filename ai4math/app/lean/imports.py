"""Safe Lean import rewriting for experimental checker strategies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence


LEAN_IMPORT_STRATEGY_ENV = "AI4MATH_LEAN_IMPORT_STRATEGY"
DEFAULT_LEAN_IMPORT_STRATEGY = "mathlib"
GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY = "generated_with_mathlib_fallback"
SUPPORTED_LEAN_IMPORT_STRATEGIES = frozenset(
    {
        DEFAULT_LEAN_IMPORT_STRATEGY,
        GENERATED_WITH_MATHLIB_FALLBACK_IMPORT_STRATEGY,
    }
)

_SAFE_MODULE_RE = re.compile(r"^(?:Mathlib|Std|Init)(?:\.[A-Za-z][A-Za-z0-9_]*)*$")


@dataclass(frozen=True)
class GeneratedImportPlan:
    modules: tuple[str, ...]
    safe: bool
    reason: str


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
