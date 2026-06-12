"""Offline P3A/P3B semantic validation audit CLI."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.validation.audit import (
    render_semantic_audit_markdown,
    run_semantic_validation_audit,
)
from app.validation.audit_fixtures import curated_semantic_audit_cases


JsonDict = dict[str, Any]


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    summary = run_semantic_validation_audit(
        curated_semantic_audit_cases(),
        include_validation_report=args.include_validation_report,
    )
    _print_summary(summary)

    if args.json_output is not None:
        _write_json(summary, args.json_output)
    if args.markdown_output is not None:
        markdown_summary = summary
        needs_markdown_report = args.include_context_summary or args.include_concept_summary
        if needs_markdown_report and not args.include_validation_report:
            markdown_summary = run_semantic_validation_audit(
                curated_semantic_audit_cases(),
                include_validation_report=True,
            )
        _write_markdown(
            markdown_summary,
            args.markdown_output,
            include_context_summary=args.include_context_summary,
            include_concept_summary=args.include_concept_summary,
        )

    if args.fail_on_audit_failure and int(summary.get("failed_cases") or 0) > 0:
        return 1
    return 0


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run the offline P3A curated semantic validation audit. "
            "This uses mock LLM responses and fake Lean results only."
        ),
    )
    parser.add_argument(
        "--json-output",
        type=Path,
        default=None,
        help="Optional path to write the full JSON audit report.",
    )
    parser.add_argument(
        "--markdown-output",
        type=Path,
        default=None,
        help="Optional path to write a Markdown audit report.",
    )
    parser.add_argument(
        "--include-validation-report",
        action="store_true",
        help="Include full per-case validation_report payloads in JSON output.",
    )
    parser.add_argument(
        "--include-context-summary",
        action="store_true",
        help="Include compact Mathlib context summaries in Markdown output.",
    )
    parser.add_argument(
        "--include-concept-summary",
        action="store_true",
        help="Include compact P3B concept diagnostic summaries in Markdown output.",
    )
    parser.add_argument(
        "--fail-on-audit-failure",
        action="store_true",
        help="Exit nonzero if any curated audit case fails calibration.",
    )
    return parser


def _print_summary(summary: Mapping[str, Any]) -> None:
    compact = {
        "total_cases": summary.get("total_cases"),
        "passed_cases": summary.get("passed_cases"),
        "failed_cases": summary.get("failed_cases"),
        "expected_category_match_rate": summary.get("expected_category_match_rate"),
        "semantic_label_match_rate": summary.get("semantic_label_match_rate"),
        "semantic_false_accept_count": summary.get("semantic_false_accept_count"),
        "semantic_false_reject_count": summary.get("semantic_false_reject_count"),
        "semantic_unknown_count": summary.get("semantic_unknown_count"),
        "top_semantic_failure_categories": summary.get("top_semantic_failure_categories") or [],
        "verdict_counts": summary.get("verdict_counts") or {},
        "category_counts": summary.get("category_counts") or {},
    }
    print("P3A semantic validation audit summary")
    print(json.dumps(compact, ensure_ascii=False, indent=2, sort_keys=True))


def _write_json(summary: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _write_markdown(
    summary: Mapping[str, Any],
    path: Path,
    *,
    include_context_summary: bool,
    include_concept_summary: bool,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        render_semantic_audit_markdown(
            summary,
            include_context_summary=include_context_summary,
            include_concept_summary=include_concept_summary,
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
