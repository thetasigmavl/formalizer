"""Real end-to-end gate for HTTP + queue + SQLite + production validation."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import httpx

from app.core.config import AppSettings, ConfigurationError, load_settings
from app.core.pipeline import FormalizationPipeline
from app.core.repair import RepairPolicy
from app.db.repositories import SqlAlchemyFormalizationRepository
from app.db.session import create_database_engine, create_session_factory, init_db
from app.lean.checker import PROJECT_DIR
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app
from app.core.observability import redact
from app.probability_examples import (
    POLYA_RANDOM_WALK_CANONICAL,
    POLYA_RANDOM_WALK_LEAN,
    POLYA_RANDOM_WALK_PROBLEM,
    polya_candidate,
    polya_normalizer_response,
)
from app.validation.scoring import normalize_validation_record


JsonDict = dict[str, Any]
DEFAULT_TIMEOUT_SECONDS = 1200.0
DEFAULT_POLL_SECONDS = 0.5
ENV_FILE_CANDIDATES = (Path(".env.local"), Path(".env.production"))
PROCESS_OUTPUT_MAX_CHARS = 4000
TERMINAL_STATUSES = {"HUMAN_REVIEW", "HUMAN_ACCEPTED", "REJECTED"}

FINITE_SUM_LEAN = """\
import Mathlib.Data.Finset.Range
import Mathlib.Algebra.BigOperators.Ring.Finset
import Mathlib.Data.Nat.Basic

set_option autoImplicit false

theorem number_theory_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

FERMAT_LEAN = """\
import Mathlib.Data.Nat.Basic

set_option autoImplicit false

theorem fermats_last_theorem_natural_exponent_form :
    ∀ a b c n : Nat, 1 < a -> 1 < b -> 1 < c -> 3 <= n ->
      a ^ n + b ^ n ≠ c ^ n := by
  sorry
"""

TOPOLOGY_LEAN = """\
import Mathlib.Topology.Compactness.Compact
import Mathlib.Topology.Separation.Hausdorff

set_option autoImplicit false

universe u v

theorem continuous_image_of_compact_space_is_compact
    {X : Type u} {Y : Type v} [TopologicalSpace X] [TopologicalSpace Y]
    [CompactSpace X] [T2Space Y] (f : X -> Y) (hf : Continuous f) :
    IsCompact (Set.range f) := by
  sorry
"""

TRUE_PLACEHOLDER_LEAN = """\
import Init

set_option autoImplicit false

theorem erased_sum_first_n_odd_numbers :
    True := by
  sorry
"""

FAKE_RANDOM_WALK_PREDICATE_LEAN = """\
import Init

set_option autoImplicit false

theorem simple_symmetric_random_walk_recurrent_iff_dimension_one_or_two
    (d : Nat)
    (P : Nat -> Prop) :
    P d ↔ d = 1 ∨ d = 2 := by
  sorry
"""

WRONG_CONCLUSION_LEAN = """\
import Init

set_option autoImplicit false

theorem wrong_conclusion_self_equality (n : Nat) :
    n = n := by
  sorry
"""

WRONG_DOMAIN_LEAN = """\
import Init

set_option autoImplicit false

theorem wrong_domain_int_self_equality (n : Int) :
    n = n := by
  sorry
"""

LEAN_FAILURE_LEAN = """\
import Init

set_option autoImplicit false

theorem lean_failed_not_a_proposition :
    Nat := by
  sorry
"""

HARD_GATE_FAILURE_LEAN = """\
import Init

set_option autoImplicit false

example : True := by
  sorry
"""


@dataclass(frozen=True)
class GateCase:
    id: str
    domain: str
    language: str
    problem: str
    expected_statuses: tuple[str, ...]
    expected_verdicts: tuple[str, ...]
    expect_lean_pass: bool
    expect_no_stale_error: bool = True
    max_candidates: int = 2
    min_score: float | None = None
    forbidden_scores: tuple[float, ...] = ()
    expected_lean_statuses: tuple[str, ...] = ()


def _default_cases() -> list[GateCase]:
    return [
        GateCase(
            id="finite_sum",
            domain="number_theory",
            language="en",
            problem="The sum of the first n odd numbers is n squared.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW",),
            expect_lean_pass=True,
            min_score=0.75,
            forbidden_scores=(0.54,),
            expected_lean_statuses=("PASS_WITH_SORRY",),
        ),
        GateCase(
            id="finite_sum_zh",
            domain="number_theory",
            language="zh",
            problem="前 n 个奇数之和等于 n 的平方。",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
            min_score=0.88,
            forbidden_scores=(0.54,),
            expected_lean_statuses=("PASS_WITH_SORRY",),
        ),
        GateCase(
            id="fermat",
            domain="number_theory",
            language="zh",
            problem=(
                "如果 a，b，c 是三个大于 1 的自然数，n 是一个大于等于 3 的自然数，"
                "满足 a^n + b^n = c^n 不可能成立"
            ),
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
            min_score=0.88,
            forbidden_scores=(0.54,),
            expected_lean_statuses=("PASS_WITH_SORRY",),
        ),
        GateCase(
            id="topology",
            domain="topology",
            language="en",
            problem=(
                "Every continuous function from a compact topological space to a "
                "Hausdorff topological space has compact image."
            ),
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
            min_score=0.88,
            forbidden_scores=(0.54,),
            expected_lean_statuses=("PASS_WITH_SORRY",),
        ),
        GateCase(
            id="topology_zh",
            domain="topology",
            language="zh",
            problem="紧空间到豪斯多夫空间的连续映射，其像是紧集。",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
            min_score=0.88,
            forbidden_scores=(0.54,),
            expected_lean_statuses=("PASS_WITH_SORRY",),
        ),
        GateCase(
            id="graph_cycle_vertex_two_neighbors",
            domain="graph_theory",
            language="en",
            problem="If a simple graph contains a cycle, then some vertex on that cycle has two distinct neighbors.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="real_bolzano_weierstrass_sequence",
            domain="real_analysis",
            language="en",
            problem="Every bounded sequence of real numbers has a convergent subsequence.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="measure_monotone_convergence_nonnegative",
            domain="measure_theory",
            language="en",
            problem="For a monotone increasing sequence of nonnegative measurable functions, the integral of the pointwise supremum is the supremum of the integrals.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="linear_rank_nullity_finite_dimensional",
            domain="linear_algebra",
            language="en",
            problem="For a linear map between finite-dimensional vector spaces, the rank plus the nullity equals the dimension of the domain.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="algebra_lagrange_finite_group",
            domain="abstract_algebra",
            language="en",
            problem="The order of a subgroup of a finite group divides the order of the group.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="order_knaster_tarski_complete_lattice",
            domain="order_lattice",
            language="en",
            problem="Every monotone function on a complete lattice has a fixed point, and the set of fixed points forms a complete lattice.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="probability_random_walk",
            domain="probability",
            language="en",
            problem=(
                "A simple symmetric random walk on the integer lattice Z^d is "
                "recurrent if and only if d is 1 or 2."
            ),
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW",),
            expect_lean_pass=True,
            min_score=0.75,
            expected_lean_statuses=("PASS_WITH_SORRY",),
        ),
        GateCase(
            id="negative_true_placeholder",
            domain="number_theory",
            language="en",
            problem="The sum of the first n odd numbers is n squared.",
            expected_statuses=("REJECTED",),
            expected_verdicts=("REJECTED",),
            expect_lean_pass=True,
            expect_no_stale_error=False,
            expected_lean_statuses=("PASS_WITH_SORRY",),
        ),
        GateCase(
            id="negative_fake_predicate",
            domain="graph_theory",
            language="en",
            problem=(
                "A simple symmetric random walk on the integer lattice Z^d is "
                "recurrent if and only if d is 1 or 2."
            ),
            expected_statuses=("REJECTED",),
            expected_verdicts=("REJECTED",),
            expect_lean_pass=True,
            expect_no_stale_error=False,
            expected_lean_statuses=("PASS_WITH_SORRY",),
        ),
        GateCase(
            id="negative_wrong_conclusion",
            domain="number_theory",
            language="en",
            problem="The sum of the first n odd numbers is n squared.",
            expected_statuses=("REJECTED",),
            expected_verdicts=("REJECTED",),
            expect_lean_pass=True,
            expect_no_stale_error=False,
            expected_lean_statuses=("PASS_WITH_SORRY",),
        ),
        GateCase(
            id="negative_wrong_domain",
            domain="number_theory",
            language="en",
            problem="The sum of the first n odd numbers is n squared.",
            expected_statuses=("REJECTED",),
            expected_verdicts=("REJECTED",),
            expect_lean_pass=True,
            expect_no_stale_error=False,
            expected_lean_statuses=("PASS_WITH_SORRY",),
        ),
        GateCase(
            id="negative_lean_failure",
            domain="number_theory",
            language="en",
            problem="The sum of the first n odd numbers is n squared.",
            expected_statuses=("REJECTED",),
            expected_verdicts=("REJECTED",),
            expect_lean_pass=False,
            expect_no_stale_error=False,
        ),
        GateCase(
            id="negative_critic_fail",
            domain="number_theory",
            language="en",
            problem="The sum of the first n odd numbers is n squared.",
            expected_statuses=("REJECTED",),
            expected_verdicts=("REJECTED",),
            expect_lean_pass=True,
            expect_no_stale_error=False,
            expected_lean_statuses=("PASS_WITH_SORRY",),
        ),
        GateCase(
            id="negative_hard_gate_failure",
            domain="number_theory",
            language="en",
            problem="The sum of the first n odd numbers is n squared.",
            expected_statuses=("REJECTED",),
            expected_verdicts=("REJECTED",),
            expect_lean_pass=False,
            expect_no_stale_error=False,
        ),
    ]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real-provider", action="store_true", help="Use configured live provider.")
    parser.add_argument("--no-live-provider", action="store_true", help="Use deterministic MockLLMProvider with real Lean and production API/queue/SQLite.")
    parser.add_argument("--real-lean", action="store_true", help="Use configured real Lean checker.")
    parser.add_argument("--fresh-db", default="/tmp/ai4math-real-e2e.db", help="Path to a fresh SQLite database file.")
    parser.add_argument("--output", default="/tmp/ai4math-real-e2e-report.json", help="Path to write the JSON report.")
    parser.add_argument("--server-host", default="127.0.0.1")
    parser.add_argument("--server-port", type=int, default=8123)
    parser.add_argument("--timeout-seconds", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_SECONDS)
    parser.add_argument("--cases", nargs="*", help="Optional subset of case ids to run.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    load_local_env_files()
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    if args.no_live_provider and args.real_provider:
        print("configuration error: choose either --no-live-provider or --real-provider", file=sys.stderr)
        return 2

    if args.no_live_provider:
        return _run_no_live_provider_main(args, settings)

    if not args.real_provider or settings.llm_provider != "openai":
        print("blocked: live provider not enabled", file=sys.stderr)
        return 3
    if not args.real_lean or not settings.lean_project_dir:
        print("blocked: real Lean project not enabled", file=sys.stderr)
        return 3
    if not settings.openai_api_key:
        print("blocked: missing OPENAI_API_KEY", file=sys.stderr)
        return 3

    db_path = Path(args.fresh_db)
    if db_path.exists():
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    database_url = f"sqlite:///{db_path}"

    try:
        report = asyncio.run(
            _run_gate(
                settings=settings,
                db_path=db_path,
                database_url=database_url,
                cases=_selected_cases(args.cases),
                host=args.server_host,
                port=args.server_port,
                timeout_seconds=args.timeout_seconds,
                poll_seconds=args.poll_seconds,
            )
        )
    except Exception as exc:
        report = _failure_report(
            settings=settings,
            db_path=db_path,
            server_host=args.server_host,
            server_port=args.server_port,
            error=exc,
        )

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(_summary(report), indent=2, ensure_ascii=False, sort_keys=True))
    return 0 if report.get("passed") else 1


def _run_no_live_provider_main(args: argparse.Namespace, settings: AppSettings) -> int:
    lean_project_dir = str(PROJECT_DIR)
    if not Path(lean_project_dir).exists():
        print(f"blocked: real Lean project not found: {lean_project_dir}", file=sys.stderr)
        return 3
    db_path = Path(args.fresh_db)
    if db_path.exists():
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    database_url = f"sqlite:///{db_path}"
    local_settings = AppSettings(
        llm_provider="mock",
        openai_model=settings.openai_model,
        lean_project_dir=lean_project_dir,
        lean_timeout_seconds=max(settings.lean_timeout_seconds, args.timeout_seconds),
        lean_checker_backend=settings.lean_checker_backend,
        lean_import_strategy=settings.lean_import_strategy,
        lean_checker_fast_path_enabled=settings.lean_checker_fast_path_enabled,
        lean_checker_fast_path_fallback_enabled=settings.lean_checker_fast_path_fallback_enabled,
        lean_full_mathlib_fallback_timeout_seconds=max(
            settings.lean_full_mathlib_fallback_timeout_seconds,
            args.timeout_seconds,
        ),
        database_url=database_url,
        enable_external_retrieval=False,
        require_api_key=False,
        rate_limit_enabled=False,
        async_formalize_enabled=True,
        formalize_max_concurrent=1,
        formalize_queue_max_size=max(4, len(_selected_cases(args.cases)) + 1),
        formalize_queue_lease_seconds=max(settings.formalize_queue_lease_seconds, args.timeout_seconds),
        formalize_queue_poll_seconds=min(args.poll_seconds, 0.2),
        log_level="WARNING",
        structured_logs=False,
    )
    try:
        report = asyncio.run(
            _run_local_gate(
                settings=local_settings,
                db_path=db_path,
                database_url=database_url,
                cases=_selected_cases(args.cases),
                timeout_seconds=args.timeout_seconds,
                poll_seconds=args.poll_seconds,
            )
        )
    except Exception as exc:
        report = _failure_report(
            settings=local_settings,
            db_path=db_path,
            server_host="asgi-local",
            server_port=0,
            error=exc,
        )
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(_summary(report), indent=2, ensure_ascii=False, sort_keys=True))
    for case in report.get("cases") or []:
        if not case.get("pass"):
            print(json.dumps(_case_debug_summary(case), indent=2, ensure_ascii=False, sort_keys=True), file=sys.stderr)
    return 0 if report.get("passed") else 1


def _selected_cases(case_ids: Sequence[str] | None) -> list[GateCase]:
    cases = _default_cases()
    if not case_ids:
        return cases
    wanted = {
        item.strip()
        for raw in case_ids
        for item in str(raw).split(",")
        if item.strip()
    }
    aliases = {
        "nt_sum_first_n_odd_numbers_en": "finite_sum",
        "nt_sum_first_n_odd_numbers_zh": "finite_sum_zh",
        "topology_compact_image_continuous": "topology",
        "topology_compact_image_continuous_zh": "topology_zh",
        "prob_polya_random_walk_recurrence": "probability_random_walk",
    }
    wanted = {aliases.get(case_id, case_id) for case_id in wanted}
    selected = [case for case in cases if case.id in wanted]
    missing = sorted(wanted - {case.id for case in selected})
    if missing:
        raise ValueError(f"Unknown gate case ids: {', '.join(missing)}")
    return selected


def _local_mock_responses(active_case: Mapping[str, str | None] | None = None) -> dict[str, Any]:
    def response(prompt_name: str, prompt: str) -> Mapping[str, Any]:
        case_id = (active_case or {}).get("id") or _case_id_from_prompt(prompt)
        case_data = _local_case_response(case_id)
        return case_data[prompt_name]

    return {
        "canonicalizer": response,
        "normalizer": response,
        "formalizer": response,
        "backtranslator": response,
        "critic": response,
    }


def _case_id_from_prompt(prompt: str) -> str:
    lowered = prompt.lower()
    if (
        "fermats_last_theorem_natural_exponent_form" in lowered
        or "fermat" in lowered
        or "a^n + b^n" in lowered
        or "a ^ n + b ^ n" in lowered
        or "大于等于 3" in prompt
    ):
        return "fermat"
    if (
        "continuous_image_of_compact_space_is_compact" in lowered
        or "compact topological space" in lowered
        or "hausdorff topological space" in lowered
        or "紧空间" in prompt
    ):
        return "topology"
    if (
        "simple_symmetric_random_walk_zd_recurrent_iff_dimension_one_or_two" in lowered
        or "simple symmetric random walk" in lowered
        or "polya" in lowered
        or "z^d" in lowered
        or "random_walk" in lowered
    ):
        return "probability_random_walk"
    return "finite_sum"


def _finite_sum_normalizer(canonical: str, *, confidence: float = 0.9) -> JsonDict:
    return {
        "domain": "number_theory",
        "variables": [{"name": "n", "type": "Nat", "role": "count"}],
        "assumptions": [],
        "claim": "sum over k in Finset.range n of 2*k + 1 equals n^2",
        "formal_choices": ["Use Nat for n.", "Use Finset.range n."],
        "ambiguities": [],
        "confidence": confidence,
        "semantic_ir": _generic_semantic_ir(
            theorem_id="number_theory_sum_first_n_odd_numbers",
            canonical=canonical,
            domain_tags=["number_theory"],
            variables=[{"name": "n", "type": "Nat", "role": "count", "domain": "number_theory"}],
            assumptions=[],
            conclusion_kind="finite_sum_identity",
            conclusion="sum over k in Finset.range n of 2*k + 1 equals n^2",
            expression_hints=["(Finset.range n).sum", "2 * k + 1", "n ^ 2"],
            theorem_family="finite_sum_odd_numbers",
            imports=["Mathlib.Data.Finset.Range"],
        ),
    }


def _local_case_response(case_id: str) -> Mapping[str, Mapping[str, Any]]:
    if case_id == "negative_true_placeholder":
        canonical = "For every natural number n, the sum of the first n odd numbers is n squared."
        normalizer = _finite_sum_normalizer(canonical, confidence=0.9)
        return {
            "canonicalizer": {"language": "en", "canonical_english": canonical, "ambiguities": [], "confidence": 0.95},
            "normalizer": normalizer,
            "formalizer": {"candidates": [_candidate("erased_sum_first_n_odd_numbers", TRUE_PLACEHOLDER_LEAN, ["Init"], 0.95)]},
            "backtranslator": {
                "natural_language": "This theorem states True.",
                "variables": [],
                "assumptions": [],
                "claim": "True",
                "ambiguities": [],
                "confidence": 0.95,
            },
            "critic": {
                "label": "FAIL",
                "score": 0.03,
                "issues": ["erased_core_mathematical_content: theorem states True", "wrong_conclusion: missing finite sum identity"],
                "reasoning": "The Lean theorem erases the finite sum statement and proves only True.",
                "confidence": 0.98,
            },
        }
    if case_id == "negative_wrong_conclusion":
        canonical = "For every natural number n, the sum of the first n odd numbers is n squared."
        return {
            "canonicalizer": {"language": "en", "canonical_english": canonical, "ambiguities": [], "confidence": 0.95},
            "normalizer": _finite_sum_normalizer(canonical, confidence=0.9),
            "formalizer": {"candidates": [_candidate("wrong_conclusion_self_equality", WRONG_CONCLUSION_LEAN, ["Init"], 0.9)]},
            "backtranslator": {
                "natural_language": "For every natural number n, n is equal to itself.",
                "variables": ["n : Nat"],
                "assumptions": [],
                "claim": "n = n",
                "ambiguities": [],
                "confidence": 0.92,
            },
            "critic": {
                "label": "FAIL",
                "score": 0.05,
                "issues": ["wrong_conclusion: self equality does not formalize the finite sum identity"],
                "reasoning": "The Lean theorem has the wrong conclusion.",
                "confidence": 0.98,
            },
        }
    if case_id == "negative_wrong_domain":
        canonical = "For every natural number n, the sum of the first n odd numbers is n squared."
        return {
            "canonicalizer": {"language": "en", "canonical_english": canonical, "ambiguities": [], "confidence": 0.95},
            "normalizer": _finite_sum_normalizer(canonical, confidence=0.9),
            "formalizer": {"candidates": [_candidate("wrong_domain_int_self_equality", WRONG_DOMAIN_LEAN, ["Init"], 0.9)]},
            "backtranslator": {
                "natural_language": "For every integer n, n is equal to itself.",
                "variables": ["n : Int"],
                "assumptions": [],
                "claim": "n = n",
                "ambiguities": [],
                "confidence": 0.92,
            },
            "critic": {
                "label": "FAIL",
                "score": 0.05,
                "issues": ["wrong_domain: the theorem uses Int instead of Nat", "wrong_conclusion: self equality does not formalize the finite sum identity"],
                "reasoning": "The Lean theorem has the wrong domain and wrong conclusion.",
                "confidence": 0.98,
            },
        }
    if case_id == "negative_lean_failure":
        canonical = "For every natural number n, the sum of the first n odd numbers is n squared."
        return {
            "canonicalizer": {"language": "en", "canonical_english": canonical, "ambiguities": [], "confidence": 0.95},
            "normalizer": _finite_sum_normalizer(canonical, confidence=0.9),
            "formalizer": {"candidates": [_candidate("lean_failed_not_a_proposition", LEAN_FAILURE_LEAN, ["Init"], 0.9)]},
            "backtranslator": {
                "natural_language": "The Lean statement did not type-check.",
                "variables": [],
                "assumptions": [],
                "claim": "not available",
                "ambiguities": [],
                "confidence": 0.0,
            },
            "critic": {"label": "FAIL", "score": 0.0, "issues": ["lean_typecheck: candidate failed Lean"], "reasoning": "Lean did not type-check.", "confidence": 1.0},
        }
    if case_id == "negative_critic_fail":
        canonical = "For every natural number n, the sum of the first n odd numbers is n squared."
        return {
            "canonicalizer": {"language": "en", "canonical_english": canonical, "ambiguities": [], "confidence": 0.95},
            "normalizer": _finite_sum_normalizer(canonical, confidence=0.9),
            "formalizer": {"candidates": [_candidate("critic_fail_self_equality", WRONG_CONCLUSION_LEAN, ["Init"], 0.9)]},
            "backtranslator": {
                "natural_language": "For every natural number n, n is equal to itself.",
                "variables": ["n : Nat"],
                "assumptions": [],
                "claim": "n = n",
                "ambiguities": [],
                "confidence": 0.92,
            },
            "critic": {
                "label": "FAIL",
                "score": 0.01,
                "issues": ["wrong_conclusion: critic detected a different claim"],
                "reasoning": "The semantic critic rejects the candidate because it states a different theorem.",
                "confidence": 0.99,
            },
        }
    if case_id == "negative_hard_gate_failure":
        canonical = "For every natural number n, the sum of the first n odd numbers is n squared."
        return {
            "canonicalizer": {"language": "en", "canonical_english": canonical, "ambiguities": [], "confidence": 0.95},
            "normalizer": _finite_sum_normalizer(canonical, confidence=0.9),
            "formalizer": {"candidates": [_candidate("hard_gate_example_candidate", HARD_GATE_FAILURE_LEAN, ["Init"], 0.9)]},
            "backtranslator": {
                "natural_language": "The candidate is not a theorem declaration.",
                "variables": [],
                "assumptions": [],
                "claim": "True",
                "ambiguities": [],
                "confidence": 0.0,
            },
            "critic": {"label": "FAIL", "score": 0.0, "issues": ["hard_gate_failure: candidate uses example instead of theorem"], "reasoning": "Hard gates failed.", "confidence": 1.0},
        }
    if case_id == "negative_fake_predicate":
        normalizer = polya_normalizer_response()
        return {
            "canonicalizer": {
                "language": "en",
                "canonical_english": POLYA_RANDOM_WALK_CANONICAL,
                "ambiguities": ["Local Mathlib random-walk recurrence API is not canonical."],
                "confidence": 0.86,
            },
            "normalizer": normalizer,
            "formalizer": {
                "candidates": [
                    _candidate(
                        "fake_random_walk_recurrence",
                        FAKE_RANDOM_WALK_PREDICATE_LEAN,
                        ["Init"],
                        0.9,
                    )
                ]
            },
            "backtranslator": {
                "natural_language": "For an arbitrary predicate P on natural numbers, P d iff d = 1 or d = 2.",
                "variables": ["d", "P"],
                "assumptions": [],
                "claim": "P d iff d = 1 or d = 2",
                "ambiguities": [],
                "confidence": 0.92,
            },
            "critic": {
                "label": "FAIL",
                "score": 0.08,
                "issues": [
                    "fake_uninterpreted_predicate: recurrence is represented by arbitrary predicate P",
                    "erased_core_mathematical_content: random-walk process and lattice semantics are missing",
                ],
                "reasoning": "The theorem hides recurrence and the random-walk process behind an arbitrary predicate.",
                "confidence": 0.98,
            },
        }
    if case_id == "fermat":
        canonical = (
            "For all natural numbers a, b, c, and n, if a, b, c are greater "
            "than 1 and n is at least 3, then a^n + b^n = c^n cannot hold."
        )
        normalizer = {
            "domain": "number_theory",
            "variables": [
                {"name": "a", "type": "Nat", "role": "base"},
                {"name": "b", "type": "Nat", "role": "base"},
                {"name": "c", "type": "Nat", "role": "base"},
                {"name": "n", "type": "Nat", "role": "exponent"},
            ],
            "assumptions": ["1 < a", "1 < b", "1 < c", "3 <= n"],
            "claim": "a^n + b^n != c^n",
            "formal_choices": ["Use Nat for all variables.", "Express impossibility as !=."],
            "ambiguities": [],
            "confidence": 0.96,
            "semantic_ir": _generic_semantic_ir(
                theorem_id="fermats_last_theorem_natural_exponent_form",
                canonical=canonical,
                domain_tags=["number_theory"],
                variables=[
                    {"name": "a", "type": "Nat", "role": "base", "domain": "number_theory"},
                    {"name": "b", "type": "Nat", "role": "base", "domain": "number_theory"},
                    {"name": "c", "type": "Nat", "role": "base", "domain": "number_theory"},
                    {"name": "n", "type": "Nat", "role": "exponent", "domain": "number_theory"},
                ],
                assumptions=[
                    ("a_gt_one", "lower_bound", "1 < a", ["a"]),
                    ("b_gt_one", "lower_bound", "1 < b", ["b"]),
                    ("c_gt_one", "lower_bound", "1 < c", ["c"]),
                    ("n_ge_three", "lower_bound", "3 <= n", ["n"]),
                ],
                conclusion_kind="impossibility",
                conclusion="a ^ n + b ^ n != c ^ n",
                expression_hints=["a ^ n + b ^ n", "c ^ n", "!="],
                theorem_family="fermat_type_natural_exponent_impossibility",
                imports=["Mathlib.Data.Nat.Basic"],
            ),
        }
        return {
            "canonicalizer": {"language": "zh", "canonical_english": canonical, "ambiguities": [], "confidence": 0.97},
            "normalizer": normalizer,
            "formalizer": {"candidates": [_candidate("fermats_last_theorem_natural_exponent_form", FERMAT_LEAN, ["Mathlib.Data.Nat.Basic"], 0.96)]},
            "backtranslator": {
                "natural_language": "For any natural numbers a, b, c, and n, if a > 1, b > 1, c > 1, and n >= 3, then a^n + b^n is not equal to c^n.",
                "variables": ["a : Nat", "b : Nat", "c : Nat", "n : Nat"],
                "assumptions": ["1 < a", "1 < b", "1 < c", "3 <= n"],
                "claim": "a^n + b^n != c^n",
                "ambiguities": [],
                "confidence": 0.99,
            },
            "critic": {"label": "PASS", "score": 0.99, "issues": [], "reasoning": "Variables, assumptions, quantifier order, and impossibility conclusion match.", "confidence": 0.98},
        }
    if case_id == "topology":
        canonical = (
            "Every continuous function from a compact topological space to a "
            "Hausdorff topological space has compact image."
        )
        normalizer = {
            "domain": "topology",
            "variables": [
                {"name": "X", "type": "Type", "role": "compact_topological_space"},
                {"name": "Y", "type": "Type", "role": "hausdorff_topological_space"},
                {"name": "f", "type": "X -> Y", "role": "continuous_function"},
            ],
            "assumptions": ["CompactSpace X", "T2Space Y", "Continuous f"],
            "claim": "IsCompact (Set.range f)",
            "formal_choices": ["Use CompactSpace X.", "Use T2Space Y.", "Use Set.range f."],
            "ambiguities": [],
            "confidence": 0.96,
            "semantic_ir": _generic_semantic_ir(
                theorem_id="continuous_image_of_compact_space_is_compact",
                canonical=canonical,
                domain_tags=["topology"],
                variables=[
                    {"name": "X", "type": "Type", "role": "compact_topological_space", "domain": "topology"},
                    {"name": "Y", "type": "Type", "role": "hausdorff_topological_space", "domain": "topology"},
                    {"name": "f", "type": "X -> Y", "role": "continuous_function", "domain": "topology"},
                ],
                assumptions=[
                    ("compact_space", "compactness", "X is compact", ["X"]),
                    ("hausdorff_space", "separation", "Y is Hausdorff", ["Y"]),
                    ("continuous", "continuity", "f is continuous", ["f"]),
                ],
                conclusion_kind="compact_image",
                conclusion="Set.range f is compact",
                expression_hints=["CompactSpace X", "T2Space Y", "Continuous f", "IsCompact (Set.range f)"],
                theorem_family="continuous_image_of_compact_space",
                imports=["Mathlib.Topology.Compactness.Compact", "Mathlib.Topology.Separation.Hausdorff"],
            ),
        }
        return {
            "canonicalizer": {"language": "en", "canonical_english": canonical, "ambiguities": [], "confidence": 0.98},
            "normalizer": normalizer,
            "formalizer": {"candidates": [_candidate("continuous_image_of_compact_space_is_compact", TOPOLOGY_LEAN, ["Mathlib.Topology.Compactness.Compact", "Mathlib.Topology.Separation.Hausdorff"], 0.95)]},
            "backtranslator": {
                "natural_language": canonical,
                "variables": ["X", "Y", "f"],
                "assumptions": ["X is compact", "Y is Hausdorff", "f is continuous"],
                "claim": "The range of f is compact.",
                "ambiguities": [],
                "confidence": 0.96,
            },
            "critic": {"label": "PASS", "score": 0.94, "issues": [], "reasoning": "The Lean statement preserves compact domain, Hausdorff codomain, continuity, and compact range.", "confidence": 0.93},
        }
    if case_id == "probability_random_walk":
        return {
            "canonicalizer": {
                "language": "en",
                "canonical_english": POLYA_RANDOM_WALK_CANONICAL,
                "ambiguities": ["Local Mathlib random-walk recurrence API is not canonical."],
                "confidence": 0.86,
            },
            "normalizer": polya_normalizer_response(),
            "formalizer": {"candidates": [polya_candidate()]},
            "backtranslator": {
                "natural_language": (
                    "For a simple symmetric random walk on the integer lattice Z^d, "
                    "recurrence is modeled as almost surely infinitely many returns "
                    "to the origin, and this holds if and only if d = 1 or d = 2."
                ),
                "variables": ["d", "Omega", "mu", "X"],
                "assumptions": ["probability measure", "simple symmetric random walk on Z^d"],
                "claim": "recurrence iff d = 1 or d = 2",
                "ambiguities": ["missing_api: represented with a semantic prelude for local Mathlib"],
                "confidence": 0.82,
            },
            "critic": {
                "label": "PASS",
                "score": 0.74,
                "issues": ["missing_api: local Mathlib lacks a canonical random-walk API; human review required"],
                "reasoning": "The statement preserves the process on Z^d, recurrence as infinitely many returns, and the d = 1 or d = 2 classification.",
                "confidence": 0.8,
            },
        }

    canonical = "For every natural number n, the sum of the first n odd numbers is n squared."
    normalizer = {
        "domain": "number_theory",
        "variables": [{"name": "n", "type": "Nat", "role": "count"}],
        "assumptions": [],
        "claim": "sum over k in Finset.range n of 2*k + 1 equals n^2",
        "formal_choices": ["Use Nat for n.", "Use Finset.range n.", "Use parser-stable Finset.sum syntax."],
        "ambiguities": [],
        "confidence": 0.94,
        "semantic_ir": _generic_semantic_ir(
            theorem_id="number_theory_sum_first_n_odd_numbers",
            canonical=canonical,
            domain_tags=["number_theory"],
            variables=[{"name": "n", "type": "Nat", "role": "count", "domain": "number_theory"}],
            assumptions=[],
            conclusion_kind="finite_sum_identity",
            conclusion="sum over k in Finset.range n of 2*k + 1 equals n^2",
            expression_hints=["(Finset.range n).sum", "2 * k + 1", "n ^ 2"],
            theorem_family="finite_sum_odd_numbers",
            imports=[
                "Mathlib.Data.Finset.Range",
                "Mathlib.Algebra.BigOperators.Ring.Finset",
                "Mathlib.Data.Nat.Basic",
            ],
        ),
    }
    return {
        "canonicalizer": {"language": "en", "canonical_english": canonical, "ambiguities": [], "confidence": 0.95},
        "normalizer": normalizer,
        "formalizer": {"candidates": [_candidate("number_theory_sum_first_n_odd_numbers", FINITE_SUM_LEAN, ["Mathlib.Data.Finset.Range", "Mathlib.Algebra.BigOperators.Ring.Finset", "Mathlib.Data.Nat.Basic"], 0.94)]},
        "backtranslator": {
            "natural_language": "For every natural number n, the sum of 2*k+1 over k from 0 to n-1 equals n squared.",
            "variables": ["n : Nat"],
            "assumptions": [],
            "claim": "The first n odd numbers sum to n squared.",
            "ambiguities": ["Equivalent zero-based wording requires human review."],
            "confidence": 0.95,
        },
        "critic": {"label": "PASS", "score": 0.94, "issues": [], "reasoning": "The Lean statement preserves the natural number variable, finite range, summand, and square conclusion.", "confidence": 0.93},
    }


def _candidate(
    theorem_name: str,
    lean_code: str,
    imports: Sequence[str],
    confidence: float,
) -> JsonDict:
    return {
        "theorem_name": theorem_name,
        "lean_code": lean_code,
        "imports": list(imports),
        "formalization_notes": ["Deterministic local E2E regression candidate."],
        "possible_issues": [],
        "confidence": confidence,
    }


def _generic_semantic_ir(
    *,
    theorem_id: str,
    canonical: str,
    domain_tags: Sequence[str],
    variables: Sequence[Mapping[str, Any]],
    assumptions: Sequence[tuple[str, str, str, Sequence[str]]],
    conclusion_kind: str,
    conclusion: str,
    expression_hints: Sequence[str],
    theorem_family: str,
    imports: Sequence[str],
) -> JsonDict:
    variable_names = [str(variable["name"]) for variable in variables]
    return {
        "theorem_id": theorem_id,
        "source_text": canonical,
        "canonical_statement": canonical,
        "domain_tags": list(domain_tags),
        "variables": [dict(variable) for variable in variables],
        "quantifiers": [
            {
                "kind": "forall",
                "variables": variable_names,
                "scope": "the variables in the theorem statement",
                "order": 1,
            }
        ],
        "assumptions": [
            {
                "id": assumption_id,
                "kind": kind,
                "statement": statement,
                "variables": list(assumption_variables),
                "required": True,
                "mathlib_hints": [],
            }
            for assumption_id, kind, statement, assumption_variables in assumptions
        ],
        "conclusion": {
            "kind": conclusion_kind,
            "statement": conclusion,
            "strength": "exact",
            "variables": variable_names,
            "expression_hints": list(expression_hints),
        },
        "theorem_family": theorem_family,
        "ambiguity_notes": [],
        "mathlib_hints": {
            "imports": list(imports),
            "namespaces": [],
            "structures": [],
            "theorem_names": [],
            "api_names": list(expression_hints),
            "expression_hints": list(expression_hints),
        },
        "target_lean_shape_hints": list(expression_hints),
        "validation_expectations": {
            "required_assumption_kinds": [kind for _id, kind, _statement, _variables in assumptions],
            "expected_conclusion_kinds": [conclusion_kind],
            "forbidden_strengthenings": [],
            "forbidden_weakenings": ["True placeholder", "False placeholder"],
            "small_model_expectations": [],
            "requires_human_ambiguity_resolution": False,
        },
        "version": "semantic_ir_v1",
    }


async def _run_local_gate(
    *,
    settings: AppSettings,
    db_path: Path,
    database_url: str,
    cases: Sequence[GateCase],
    timeout_seconds: float,
    poll_seconds: float,
) -> JsonDict:
    engine = create_database_engine(database_url)
    init_db(engine)
    repository = SqlAlchemyFormalizationRepository(create_session_factory(engine))
    active_case: dict[str, str | None] = {"id": None}
    llm_client = LLMClient(
        MockLLMProvider(responses=_local_mock_responses(active_case)),
        bad_response_retries=0,
        provider_retries=0,
    )
    pipeline = FormalizationPipeline(
        repository=repository,
        llm_client=llm_client,
        settings=settings,
        repair_policy=RepairPolicy(enable_repair=False),
    )
    app = create_app(pipeline=pipeline, settings=settings)
    report: JsonDict = {
        "passed": False,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "git_sha": _run_text(["git", "rev-parse", "HEAD"]).strip(),
        "git_status": _run_text(["git", "status", "--short"]).splitlines(),
        "db_path": str(db_path),
        "server_url": "asgi://local",
        "provider_type": "mock",
        "model_name": llm_client.provider.model_name,
        "lean_version": _lean_version(Path(settings.lean_project_dir) if settings.lean_project_dir else None),
        "mathlib_revision": _mathlib_revision(),
        "settings": _redacted_settings(settings),
        "module_paths": _module_paths(),
        "module_hashes": _module_hashes(),
        "cases": [],
        "live_provider": "skipped",
        "live_provider_reason": "--no-live-provider",
    }
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://local-e2e",
            timeout=timeout_seconds,
        ) as client:
            for case in cases:
                active_case["id"] = case.id
                case_started = time.monotonic()
                print(
                    f"[real_e2e_gate] start case={case.id} domain={case.domain}",
                    file=sys.stderr,
                    flush=True,
                )
                try:
                    result = await _run_case(
                        client,
                        repository,
                        case,
                        timeout_seconds=timeout_seconds,
                        poll_seconds=poll_seconds,
                    )
                except Exception as exc:
                    result = {
                        "id": case.id,
                        "domain": case.domain,
                        "task_id": None,
                        "candidate_id": None,
                        "pass": False,
                        "fatal_error": _stringify_exception(exc),
                    }
                print(
                    "[real_e2e_gate] finish "
                    f"case={case.id} pass={bool(result.get('pass'))} "
                    f"status={result.get('task_status')} "
                    f"verdict={result.get('validation_verdict')} "
                    f"elapsed={time.monotonic() - case_started:.3f}s",
                    file=sys.stderr,
                    flush=True,
                )
                report["cases"].append(result)
            active_case["id"] = None
    report["passed"] = _all_cases_passed(report["cases"])
    return report


async def _run_gate(
    *,
    settings: AppSettings,
    db_path: Path,
    database_url: str,
    cases: Sequence[GateCase],
    host: str,
    port: int,
    timeout_seconds: float,
    poll_seconds: float,
) -> JsonDict:
    engine = create_database_engine(database_url)
    init_db(engine)
    repository = SqlAlchemyFormalizationRepository(create_session_factory(engine))
    process, selected_port = _start_uvicorn_process(
        host=host,
        preferred_port=port,
        settings=settings,
        database_url=database_url,
    )
    base_url = f"http://{host}:{selected_port}"
    report: JsonDict = {
        "passed": False,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "git_sha": _run_text(["git", "rev-parse", "HEAD"]).strip(),
        "git_status": _run_text(["git", "status", "--short"]).splitlines(),
        "db_path": str(db_path),
        "server_url": base_url,
        "provider_type": settings.llm_provider,
        "model_name": settings.openai_model,
        "lean_version": _lean_version(Path(settings.lean_project_dir) if settings.lean_project_dir else None),
        "mathlib_revision": _mathlib_revision(),
        "settings": _redacted_settings(settings),
        "module_paths": _module_paths(),
        "module_hashes": _module_hashes(),
        "cases": [],
    }
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=timeout_seconds) as client:
            await _wait_for_health(
                client,
                process=process,
                timeout_seconds=timeout_seconds,
                poll_seconds=poll_seconds,
            )
            for case in cases:
                try:
                    result = await _run_case(
                        client,
                        repository,
                        case,
                        timeout_seconds=timeout_seconds,
                        poll_seconds=poll_seconds,
                    )
                except Exception as exc:
                    result = {
                        "id": case.id,
                        "domain": case.domain,
                        "task_id": None,
                        "candidate_id": None,
                        "pass": False,
                        "fatal_error": _stringify_exception(exc),
                    }
                report["cases"].append(result)
        report["passed"] = _all_cases_passed(report["cases"])
        return report
    finally:
        await _stop_uvicorn_process(process)


async def _run_case(
    client: httpx.AsyncClient,
    repository: SqlAlchemyFormalizationRepository,
    case: GateCase,
    *,
    timeout_seconds: float,
    poll_seconds: float,
) -> JsonDict:
    started = time.monotonic()
    response = await client.post(
        "/formalize",
        json={
            "problem": case.problem,
            "language_hint": case.language,
            "domain_hint": case.domain,
            "max_candidates": case.max_candidates,
        },
        headers=_api_headers(),
    )
    response.raise_for_status()
    task_id = response.json()["task_id"]
    task = await _wait_for_terminal_task(
        client,
        task_id,
        timeout_seconds=timeout_seconds,
        poll_seconds=poll_seconds,
    )
    best_candidate_id = _best_candidate_id(task)
    selected_candidate_id = best_candidate_id or _diagnostic_candidate_id(task)
    detail = None
    if selected_candidate_id:
        detail_response = await client.get(f"/candidates/{selected_candidate_id}", headers=_api_headers())
        detail_response.raise_for_status()
        detail = detail_response.json()
    db_task = repository.get_task(task_id)
    db_candidate = repository.get_candidate(selected_candidate_id) if selected_candidate_id else None
    candidate_detail = detail or {}
    candidate_summaries = [
        _candidate_debug_summary(candidate)
        for candidate in task.get("candidates") or []
        if isinstance(candidate, Mapping)
    ]
    consistency = _consistency_report(task, candidate_detail, db_task, db_candidate)
    score_value = _floatish(task.get("validation_score"))
    lean_status = _lean_status(task)
    result = {
        "id": case.id,
        "domain": case.domain,
        "task_id": task_id,
        "candidate_id": selected_candidate_id,
        "best_candidate_id": best_candidate_id,
        "selected_candidate_id": selected_candidate_id,
        "lean_status": lean_status,
        "hard_gates": bool(_mapping_get(task, "lean_check_result", "passed", default=False)),
        "roundtrip": _roundtrip_verdict(task),
        "critic": _critic_verdict(task),
        "score": task.get("validation_score"),
        "validation_verdict": task.get("validation_verdict"),
        "task_status": task.get("status"),
        "repair_count": _repair_count(task),
        "import_attempts": _import_attempt_count(task),
        "full_mathlib_used": _full_mathlib_used(task),
        "stage_timings": dict(task.get("timings") or {}),
        "api_task": task,
        "candidate_detail": candidate_detail,
        "db_task": db_task,
        "db_candidate": db_candidate,
        "candidate_summaries": candidate_summaries,
        "latest_validation_run_id": _latest_validation_run_id(candidate_detail),
        "stale_error_exists": not _no_stale_error(task.get("errors") or []),
        "scoring_consistency": _scoring_consistency(task, candidate_detail, db_task, db_candidate),
        "consistency": consistency,
        "actual_vs_expected": {
            "status_ok": task.get("status") in case.expected_statuses,
            "verdict_ok": task.get("validation_verdict") in case.expected_verdicts,
            "lean_ok": bool(_mapping_get(task, "lean_check_result", "passed", default=False)) == case.expect_lean_pass,
            "lean_status_ok": (
                not case.expected_lean_statuses
                or lean_status in case.expected_lean_statuses
            ),
            "min_score_ok": (
                case.min_score is None
                or (score_value is not None and score_value >= case.min_score)
            ),
            "forbidden_score_absent": not any(
                score_value is not None and abs(score_value - forbidden) < 0.000001
                for forbidden in case.forbidden_scores
            ),
            "stale_error_cleared": (
                (not case.expect_no_stale_error)
                or _no_stale_error(task.get("errors") or [])
            ),
        },
        "elapsed_seconds": time.monotonic() - started,
    }
    result["pass"] = (
        all(result["actual_vs_expected"].values())
        and result["consistency"]["ok"]
        and result["scoring_consistency"]["ok"]
    )
    return result


async def _wait_for_terminal_task(
    client: httpx.AsyncClient,
    task_id: str,
    *,
    timeout_seconds: float,
    poll_seconds: float,
) -> JsonDict:
    deadline = time.monotonic() + timeout_seconds
    last_payload: JsonDict | None = None
    while time.monotonic() < deadline:
        response = await client.get(f"/formalize/{task_id}", headers=_api_headers())
        payload = response.json()
        last_payload = payload
        if payload["status"] in {"HUMAN_REVIEW", "HUMAN_ACCEPTED", "REJECTED"}:
            return payload
        await asyncio.sleep(poll_seconds)
    raise TimeoutError(
        f"task {task_id} did not finish; "
        f"last_status={_mapping_get(last_payload or {}, 'status')!r}; "
        f"last_best_candidate_id={_mapping_get(last_payload or {}, 'best_candidate_id')!r}; "
        f"last_errors={_mapping_get(last_payload or {}, 'errors', default=[] )!r}"
    )


async def _wait_for_health(
    client: httpx.AsyncClient,
    *,
    process: subprocess.Popen[str],
    timeout_seconds: float,
    poll_seconds: float,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        returncode = process.poll()
        if returncode is not None:
            stdout, stderr = await asyncio.to_thread(process.communicate, timeout=1)
            raise RuntimeError(
                "uvicorn exited before health check "
                f"returncode={returncode} stdout={_truncate_output(stdout)!r} "
                f"stderr={_truncate_output(stderr)!r}"
            )
        try:
            response = await client.get("/health")
        except httpx.HTTPError:
            response = None
        if response is not None and response.status_code == 200:
            return
        await asyncio.sleep(poll_seconds)
    raise TimeoutError("health check timed out")


def _start_uvicorn_process(
    *,
    host: str,
    preferred_port: int,
    settings: AppSettings,
    database_url: str,
) -> tuple[subprocess.Popen[str], int]:
    selected_port = _select_port(host, preferred_port)
    env = os.environ.copy()
    env["AI4MATH_DATABASE_URL"] = database_url
    env["AI4MATH_REQUIRE_API_KEY"] = "false"
    env["AI4MATH_RATE_LIMIT_ENABLED"] = "false"
    env["AI4MATH_ASYNC_FORMALIZE_ENABLED"] = "true"
    env["AI4MATH_FORMALIZE_MAX_CONCURRENT"] = "1"
    env["AI4MATH_FORMALIZE_QUEUE_MAX_SIZE"] = "4"
    env["AI4MATH_FORMALIZE_QUEUE_POLL_SECONDS"] = str(DEFAULT_POLL_SECONDS)
    env["AI4MATH_LLM_PROVIDER"] = "openai"
    if settings.lean_project_dir:
        env["AI4MATH_LEAN_PROJECT_DIR"] = settings.lean_project_dir
    if settings.openai_base_url:
        env["AI4MATH_OPENAI_BASE_URL"] = settings.openai_base_url
    if settings.openai_model:
        env["AI4MATH_OPENAI_MODEL"] = settings.openai_model
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        host,
        "--port",
        str(selected_port),
        "--log-level",
        "warning",
    ]
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    return process, selected_port


async def _stop_uvicorn_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            await asyncio.to_thread(process.wait, 10)
        except subprocess.TimeoutExpired:
            process.kill()


def _select_port(host: str, preferred_port: int) -> int:
    if preferred_port > 0 and _port_available(host, preferred_port):
        return preferred_port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _api_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    api_key = os.environ.get("AI4MATH_API_KEYS", "").split(",")[0].strip()
    if api_key:
        headers["X-AI4Math-API-Key"] = api_key
    return headers


def _run_text(command: Sequence[str]) -> str:
    try:
        return subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
    except subprocess.TimeoutExpired:
        return ""


def _module_paths() -> JsonDict:
    import app.validation.scoring as scoring
    import app.validation.service as service
    import app.core.pipeline as pipeline
    import app.db.repositories as repositories
    import app.lean.checker as checker

    return {
        "app.validation.scoring": str(Path(scoring.__file__).resolve()),
        "app.validation.service": str(Path(service.__file__).resolve()),
        "app.core.pipeline": str(Path(pipeline.__file__).resolve()),
        "app.db.repositories": str(Path(repositories.__file__).resolve()),
        "app.lean.checker": str(Path(checker.__file__).resolve()),
    }


def _module_hashes() -> JsonDict:
    return {name: _sha256(Path(path)) for name, path in _module_paths().items()}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _redacted_settings(settings: AppSettings) -> JsonDict:
    data = asdict(settings)
    return redact(data)


def _failure_report(
    *,
    settings: AppSettings,
    db_path: Path,
    server_host: str,
    server_port: int,
    error: BaseException,
) -> JsonDict:
    return {
        "passed": False,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "git_sha": _run_text(["git", "rev-parse", "HEAD"]).strip(),
        "git_status": _run_text(["git", "status", "--short"]).splitlines(),
        "db_path": str(db_path),
        "server_url": f"http://{server_host}:{server_port}",
        "provider_type": settings.llm_provider,
        "model_name": settings.openai_model,
        "lean_version": _lean_version(Path(settings.lean_project_dir) if settings.lean_project_dir else None),
        "mathlib_revision": _mathlib_revision(),
        "settings": _redacted_settings(settings),
        "module_paths": _module_paths(),
        "module_hashes": _module_hashes(),
        "cases": [],
        "fatal_error": _stringify_exception(error),
    }


def _lean_version(project_dir: Path | None) -> str | None:
    if project_dir is None:
        return None
    try:
        completed = subprocess.run(
            ["lake", "env", "lean", "--version"],
            cwd=project_dir,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError:
        return None
    except subprocess.TimeoutExpired:
        return "blocked: lake env lean --version timed out"
    text = (completed.stdout or completed.stderr or "").strip()
    return text or None


def _mathlib_revision() -> str | None:
    manifest_path = Path("app/lean/project/lake-manifest.json")
    if not manifest_path.exists():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    for package in data.get("packages") or []:
        if isinstance(package, Mapping) and package.get("name") == "mathlib":
            rev = package.get("rev")
            return str(rev) if rev is not None else None
    return None


def load_local_env_files() -> None:
    for path in ENV_FILE_CANDIDATES:
        if not path.exists():
            continue
        for key, value in _parse_env_file(path).items():
            os.environ.setdefault(key, value)


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        values[key] = value.strip().strip('"').strip("'")
    return values


def _mapping_or_empty(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _mapping_get(value: Any, *keys: str, default: Any = None) -> Any:
    current: Any = value
    for key in keys:
        if not isinstance(current, Mapping):
            return default
        current = current.get(key)
    return default if current is None else current


def _best_candidate_id(task: Mapping[str, Any]) -> str | None:
    best_candidate = task.get("best_candidate")
    if isinstance(best_candidate, Mapping):
        candidate_id = best_candidate.get("candidate_id")
        if candidate_id is not None:
            return str(candidate_id)
    candidate_id = task.get("best_candidate_id")
    return str(candidate_id) if candidate_id is not None else None


def _diagnostic_candidate_id(task: Mapping[str, Any]) -> str | None:
    candidates = task.get("candidates")
    if not isinstance(candidates, Sequence) or not candidates:
        return None
    best_candidate: Mapping[str, Any] | None = None
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        if best_candidate is None:
            best_candidate = candidate
            continue
        current_key = candidate.get("candidate_id")
        best_key = best_candidate.get("candidate_id")
        if _candidate_sort_key(candidate) > _candidate_sort_key(best_candidate):
            best_candidate = candidate
        elif current_key is not None and best_key is None:
            best_candidate = candidate
    if best_candidate is None:
        return None
    candidate_id = best_candidate.get("candidate_id")
    return str(candidate_id) if candidate_id is not None else None


def _critic_verdict(task: Mapping[str, Any]) -> str | None:
    report = task.get("validation_report")
    if not isinstance(report, Mapping):
        return None
    critic = report.get("critic")
    if not isinstance(critic, Mapping):
        return None
    verdict = critic.get("effective_verdict") or critic.get("verdict")
    return str(verdict) if verdict is not None else None


def _stringify_exception(exc: BaseException) -> str:
    text = f"{exc.__class__.__name__}: {exc}"
    return redact(text)


def _truncate_output(text: str | None) -> str:
    value = text or ""
    if len(value) <= PROCESS_OUTPUT_MAX_CHARS:
        return value
    return value[-PROCESS_OUTPUT_MAX_CHARS:]


def _port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _consistency_report(
    task: Mapping[str, Any],
    candidate_detail: Mapping[str, Any],
    db_task: Mapping[str, Any] | None,
    db_candidate: Mapping[str, Any] | None,
) -> JsonDict:
    task_selected_candidate = _mapping_or_empty(task.get("best_candidate"))
    if not task_selected_candidate and candidate_detail.get("candidate_id") is not None:
        task_candidates = task.get("candidates")
        if isinstance(task_candidates, Sequence):
            for candidate in task_candidates:
                if isinstance(candidate, Mapping) and candidate.get("candidate_id") == candidate_detail.get("candidate_id"):
                    task_selected_candidate = candidate
                    break
    task_scoring = _mapping_or_empty(_mapping_or_empty(task.get("validation_report")).get("scoring"))
    detail_scoring = _mapping_or_empty(_mapping_or_empty(candidate_detail.get("validation_report")).get("scoring"))
    db_scoring = _mapping_or_empty(_mapping_or_empty(db_candidate or {}).get("validation_report")).get("scoring")
    checks = {
        "task_vs_detail_candidate_id": task_selected_candidate.get("candidate_id") == candidate_detail.get("candidate_id"),
        "task_vs_db_candidate_id": task_selected_candidate.get("candidate_id") == (db_candidate or {}).get("candidate_id"),
        "task_vs_db_status": task.get("status") == (db_task or {}).get("status"),
        "task_vs_db_best_candidate_id": task.get("best_candidate_id") == (db_task or {}).get("best_candidate_id"),
        "task_vs_detail_validation_verdict": task.get("validation_verdict") == candidate_detail.get("validation_verdict"),
        "task_vs_db_validation_verdict": task.get("validation_verdict") == (db_task or {}).get("validation_verdict"),
        "task_vs_detail_validation_score": _floatish(task.get("validation_score")) == _floatish(candidate_detail.get("validation_score")),
        "task_vs_db_validation_score": _floatish(task.get("validation_score")) == _floatish((db_task or {}).get("validation_score")),
        "task_vs_db_errors": task.get("errors") == (db_task or {}).get("errors"),
        "task_vs_detail_scoring_verdict": task_scoring.get("verdict") == detail_scoring.get("verdict"),
        "task_vs_detail_scoring_score": _floatish(task_scoring.get("normalized_score")) == _floatish(detail_scoring.get("normalized_score")),
        "task_vs_db_scoring_verdict": task_scoring.get("verdict") == _mapping_or_empty(db_scoring).get("verdict"),
        "task_vs_db_scoring_score": _floatish(task_scoring.get("normalized_score")) == _floatish(_mapping_or_empty(db_scoring).get("normalized_score")),
    }
    return {"ok": all(checks.values()), "checks": checks}


def _floatish(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _lean_status(task: Mapping[str, Any]) -> str | None:
    lean = task.get("lean_check_result")
    if isinstance(lean, Mapping):
        value = lean.get("classification") or lean.get("status")
        if value is not None:
            return str(value)
    return None


def _roundtrip_verdict(task: Mapping[str, Any]) -> str | None:
    report = task.get("validation_report")
    if isinstance(report, Mapping):
        roundtrip = report.get("roundtrip")
        if isinstance(roundtrip, Mapping):
            verdict = roundtrip.get("verdict")
            return str(verdict) if verdict is not None else None
    return None


def _repair_count(task: Mapping[str, Any]) -> int:
    timings = task.get("timings")
    if isinstance(timings, Mapping):
        repair = timings.get("repair")
        if isinstance(repair, Mapping):
            rounds = repair.get("round_count")
            if isinstance(rounds, int):
                return rounds
    return 0


def _import_attempt_count(task: Mapping[str, Any]) -> int:
    lean = task.get("lean_check_result")
    if isinstance(lean, Mapping):
        attempts = lean.get("import_attempts")
        if isinstance(attempts, Sequence):
            return len(list(attempts))
    return 0


def _full_mathlib_used(task: Mapping[str, Any]) -> bool:
    lean = task.get("lean_check_result")
    if isinstance(lean, Mapping):
        return bool(lean.get("full_mathlib_used"))
    return False


def _latest_validation_run_id(candidate_detail: Mapping[str, Any]) -> str | None:
    runs = candidate_detail.get("validation_runs")
    if isinstance(runs, Sequence) and runs:
        latest = runs[-1]
        if isinstance(latest, Mapping):
            value = latest.get("validation_run_id")
            return str(value) if value is not None else None
    return None


def _candidate_debug_summary(candidate: Mapping[str, Any]) -> JsonDict:
    return {
        "candidate_id": candidate.get("candidate_id"),
        "theorem_name": candidate.get("theorem_name"),
        "lean_status": _mapping_get(candidate, "lean_check_result", "classification"),
        "lean_passed": _mapping_get(candidate, "lean_check_result", "passed"),
        "validation_verdict": candidate.get("validation_verdict"),
        "validation_score": candidate.get("validation_score"),
        "normalized_score": candidate.get("validation_score"),
        "confidence": candidate.get("confidence"),
    }


def _case_debug_summary(case: Mapping[str, Any]) -> JsonDict:
    return {
        "id": case.get("id"),
        "domain": case.get("domain"),
        "task_id": case.get("task_id"),
        "best_candidate_id": case.get("best_candidate_id"),
        "selected_candidate_id": case.get("selected_candidate_id"),
        "task_status": case.get("task_status"),
        "validation_verdict": case.get("validation_verdict"),
        "validation_score": case.get("score"),
        "lean_status": case.get("lean_status"),
        "stale_error_exists": case.get("stale_error_exists"),
        "candidate_summaries": case.get("candidate_summaries"),
        "consistency": case.get("consistency"),
        "scoring_consistency": case.get("scoring_consistency"),
        "fatal_error": case.get("fatal_error"),
    }


def _scoring_consistency(
    task: Mapping[str, Any],
    candidate_detail: Mapping[str, Any],
    db_task: Mapping[str, Any] | None,
    db_candidate: Mapping[str, Any] | None,
) -> JsonDict:
    task_scoring = _mapping_or_empty(_mapping_or_empty(task.get("validation_report")).get("scoring"))
    detail_scoring = _mapping_or_empty(_mapping_or_empty(candidate_detail.get("validation_report")).get("scoring"))
    db_scoring = _mapping_or_empty(_mapping_or_empty(db_candidate or {}).get("validation_report")).get("scoring")
    checks = {
        "task_score_matches_scoring": _floatish(task.get("validation_score")) == _floatish(task_scoring.get("normalized_score")),
        "detail_score_matches_scoring": _floatish(candidate_detail.get("validation_score")) == _floatish(detail_scoring.get("normalized_score")),
        "db_score_matches_scoring": _floatish((db_task or {}).get("validation_score")) == _floatish(_mapping_or_empty(db_scoring).get("normalized_score")),
        "task_verdict_matches_scoring": task.get("validation_verdict") == task_scoring.get("verdict"),
        "detail_verdict_matches_scoring": candidate_detail.get("validation_verdict") == detail_scoring.get("verdict"),
        "db_verdict_matches_scoring": (db_task or {}).get("validation_verdict") == _mapping_or_empty(db_scoring).get("verdict"),
    }
    return {"ok": all(checks.values()), "checks": checks}


def _no_stale_error(errors: Sequence[Mapping[str, Any]]) -> bool:
    return not any(
        "No generated Lean candidate passed" in str(error.get("message") or "")
        for error in errors
        if isinstance(error, Mapping)
    )


def _candidate_sort_key(candidate: Mapping[str, Any]) -> tuple[float, float, float, float, float, float, float]:
    lean_passed = bool(_mapping_get(candidate, "lean_check_result", "passed", default=False))
    hard_gates = bool(_mapping_get(candidate, "validation_report", "hard_gates", "passed", default=False))
    blocking_drift = bool(
        _mapping_get(candidate, "validation_report", "policy_calibration", "blocking_semantic_drift", default=False)
    )
    report = _mapping_or_empty(candidate.get("validation_report"))
    critic = _mapping_or_empty(report.get("critic"))
    critic_rank = 2.0 if str(critic.get("effective_verdict") or critic.get("verdict") or "").upper() == "PASS" else 1.0 if str(critic.get("effective_verdict") or critic.get("verdict") or "").upper() == "UNCERTAIN" else 0.0
    verdict_rank = {"REJECTED": 0.0, "NEEDS_REPAIR": 1.0, "HUMAN_REVIEW": 2.0, "HIGH_CONFIDENCE": 3.0}.get(str(candidate.get("validation_verdict") or "").upper(), 0.0)
    score = _floatish(candidate.get("validation_score")) or 0.0
    confidence = _floatish(candidate.get("confidence")) or 0.0
    return (
        1.0 if lean_passed else 0.0,
        1.0 if hard_gates else 0.0,
        1.0 if not blocking_drift else 0.0,
        critic_rank,
        verdict_rank,
        score,
        confidence,
    )


def _all_cases_passed(cases: Sequence[Mapping[str, Any]]) -> bool:
    return all(bool(case.get("pass")) for case in cases)


def _summary(report: Mapping[str, Any]) -> JsonDict:
    return {
        "passed": report.get("passed"),
        "case_count": len(report.get("cases") or []),
        "git_sha": report.get("git_sha"),
        "db_path": report.get("db_path"),
        "server_url": report.get("server_url"),
    }


if __name__ == "__main__":
    raise SystemExit(main())
