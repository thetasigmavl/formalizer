"""P2C.3 warm Lean checker feasibility report.

This module is intentionally report-only. It does not start Lean, Lake, a
worker process, or any provider client. P2C.3 keeps the P2C.2 JSON-lines
backend framework and records the remaining proof points before any real warm
Lean/Mathlib latency claim is safe.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from typing import Any, Sequence

from app.lean.checker import DEFAULT_LEAN_CHECKER_BACKEND


@dataclass(frozen=True)
class WarmWorkerFeasibilityReport:
    """Structured P2C.3 feasibility conclusion."""

    phase: str
    result: str
    real_warm_worker_implemented: bool
    latency_claim: str
    production_default_backend: str
    worker_backend_status: str
    blocked_reason: tuple[str, ...]
    viable_routes: tuple[str, ...]
    required_proof_points: tuple[str, ...]
    next_phases: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_p2c3_feasibility_report() -> WarmWorkerFeasibilityReport:
    """Return the current P2C.3 conclusion without running any checker."""

    return WarmWorkerFeasibilityReport(
        phase="P2C.3",
        result="blocked_without_proven_native_warm_interface",
        real_warm_worker_implemented=False,
        latency_claim="none",
        production_default_backend=DEFAULT_LEAN_CHECKER_BACKEND,
        worker_backend_status=(
            "P2C.2 JSON-lines worker supervisor remains experimental and opt-in; "
            "the bundled reference worker still delegates to lake env lean per request."
        ),
        blocked_reason=(
            "The repository has no proven native Lean API, Lean LSP/REPL adapter, "
            "or checker service that can reuse a loaded Mathlib environment for "
            "the pinned Lean/Mathlib version.",
            "Wrapping lake env lean in a Python JSON-lines worker still starts a "
            "fresh Lean process for each check and still pays per-request "
            "startup/import cost.",
            "A safe warm checker must prove fresh per-candidate isolation for "
            "declarations, options, namespaces, diagnostics, and errors.",
            "A safe warm checker must prove timeout cancellation, crash restart, "
            "memory bounds, result parity, and fail-closed behavior before "
            "production use or latency claims.",
        ),
        viable_routes=(
            "Native Lean checker executable that loads Mathlib once and checks "
            "each candidate in a fresh elaboration context.",
            "Lean LSP/REPL-style adapter with proven document reset, diagnostic "
            "parity, timeout cancellation, and no stale state leakage.",
            "Separate checker service or sidecar container owning a bounded "
            "warm-worker pool and exposing only normalized LeanCheckResult data.",
        ),
        required_proof_points=(
            "classification parity with subprocess on pass, syntax error, "
            "unknown identifier, type mismatch, import error, timeout, and crash",
            "sanitizer always runs before worker dispatch",
            "no cross-request declaration, option, namespace, or diagnostic leakage",
            "per-check timeout cancels or kills the stuck work and returns TIMEOUT",
            "worker crash, protocol violation, invalid status, and nonzero exit fail closed",
            "bounded memory growth and deterministic max-check or health-based recycle",
            "operator-approved non-live benchmark proving real latency improvement",
            "one-env rollback to AI4MATH_LEAN_CHECKER_BACKEND=subprocess",
        ),
        next_phases=(
            "P2C.4: safe narrow-import fast path with full Mathlib fallback, "
            "kept behind an explicit import-strategy flag.",
            "P2C.5: operator-approved non-live benchmark and production decision "
            "only after parity, latency, timeout, memory, restart, and rollback "
            "proof points pass.",
        ),
    )


def warm_worker_isolation_probe_cases() -> dict[str, str]:
    """Return lightweight snippets for mocked warm-worker isolation tests.

    The snippets are sanitizer-compatible and are meant for fake or future
    opt-in checker workers. They do not execute Lean here.
    """

    return {
        "prior_declaration": """\
import Mathlib

set_option autoImplicit false

theorem p2c3_prior_name : (0 : Nat) = 0 := by
  sorry
""",
        "uses_prior_declaration": """\
import Mathlib

set_option autoImplicit false

theorem p2c3_uses_prior_name : p2c3_prior_name = p2c3_prior_name := by
  sorry
""",
        "sets_option": """\
import Mathlib

set_option autoImplicit false
set_option pp.all true

theorem p2c3_sets_option : True := by
  sorry
""",
        "option_probe": """\
import Mathlib

set_option autoImplicit false

theorem p2c3_option_probe : True := by
  sorry
""",
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print the P2C.3 warm Lean worker feasibility report.",
    )
    parser.add_argument("--json", action="store_true", help="Print JSON.")
    args = parser.parse_args(argv)

    report = build_p2c3_feasibility_report()
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(f"{report.phase}: {report.result}")
        print(f"real_warm_worker_implemented={report.real_warm_worker_implemented}")
        print(f"latency_claim={report.latency_claim}")
        print(f"production_default_backend={report.production_default_backend}")
        print("blocked_reason:")
        for reason in report.blocked_reason:
            print(f"- {reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
