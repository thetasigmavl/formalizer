from __future__ import annotations

import json
import os
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Sequence
from unittest.mock import patch

from app.lean.checker import (
    PROJECT_DIR,
    LeanCheckResult,
    LeanChecker,
    SubprocessLeanCheckerBackend,
    create_lean_checker_backend,
)
from app.lean.worker_backend import JSONLinesLeanWorkerBackend
from app.lean.parser import LeanCheckStatus
from app.probability_examples import POLYA_RANDOM_WALK_LEAN, polya_semantic_ir


VALID_THEOREM = """\
import Mathlib

set_option autoImplicit false

theorem valid_theorem_with_sorry : True := by
  sorry
"""

ODD_SUM_THEOREM = """\
import Mathlib

set_option autoImplicit false

theorem sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""

TOPOLOGY_COMPACT_IMAGE_THEOREM = """\
import Mathlib

universe u v

set_option autoImplicit false

theorem topology_compact_image_continuous {X : Type u} {Y : Type v}
    [TopologicalSpace X] [CompactSpace X] [TopologicalSpace Y] [T2Space Y]
    (f : X -> Y) (hf : Continuous f) :
    IsCompact (Set.range f) := by
  sorry
"""

TOPOLOGY_COMPACT_IMAGE_THEOREM_WITHOUT_UNIVERSES = """\
import Mathlib

set_option autoImplicit false

theorem topology_compact_image_continuous {X : Type u} {Y : Type v}
    [TopologicalSpace X] [CompactSpace X] [TopologicalSpace Y] [T2Space Y]
    (f : X -> Y) (hf : Continuous f) :
    IsCompact (Set.range f) := by
  sorry
"""

TOPOLOGY_COMPACT_IMAGE_THEOREM_WITH_BAD_BASIC_IMPORT = """\
import Mathlib.Topology.Compactness.Compact
import Mathlib.Topology.Separation.Basic

set_option autoImplicit false

theorem topology_compact_image_bad_basic_import {X : Type u} {Y : Type v}
    [TopologicalSpace X] [CompactSpace X] [TopologicalSpace Y] [T2Space Y]
    (f : X -> Y) (hf : Continuous f) :
    IsCompact (Set.range f) := by
  sorry
"""


def write_minimal_lake_project(project_dir: str | Path) -> None:
    path = Path(project_dir)
    (path / "lakefile.toml").write_text('name = "test_project"\n', encoding="utf-8")
    (path / "lean-toolchain").write_text("leanprover/lean4:v4.29.1\n", encoding="utf-8")
    (path / "lake-manifest.json").write_text('{"version": "1.1.0"}\n', encoding="utf-8")


class FakeLeanRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], Path, float]] = []
        self.candidates: list[str] = []

    def __call__(
        self,
        command: Sequence[str],
        cwd: Path,
        timeout_seconds: float,
    ) -> subprocess.CompletedProcess[str]:
        if timeout_seconds <= 0:
            raise AssertionError("Lean runner timeout must be positive")
        command_tuple = tuple(command)
        self.calls.append((command_tuple, cwd, timeout_seconds))

        candidate = (cwd / command_tuple[-1]).read_text(encoding="utf-8")
        self.candidates.append(candidate)

        is_direct_lean = command_tuple[:1] == ("lean",)

        if is_direct_lean and "fast_path_unknown_identifier_fallback" in candidate:
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:5:8: error: unknown identifier 'mystery'",
            )

        if is_direct_lean and "fast_path_timeout_test" in candidate:
            raise subprocess.TimeoutExpired(
                list(command_tuple),
                timeout_seconds,
                output=b"fast stdout",
                stderr=b"fast timeout",
            )

        if is_direct_lean and "fast_path_syntax_error_test" in candidate:
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:5:8: error: syntax error",
            )

        if is_direct_lean and "fast_path_other_error_test" in candidate:
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:5:8: error: unexpected checker failure",
            )

        if is_direct_lean and "fast_path_file_not_found_test" in candidate:
            raise FileNotFoundError("lean")

        if "generated_import_fail_then_fallback" in candidate and candidate.startswith(
            "import Std"
        ):
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:1:0: error: unknown module prefix 'Std'",
            )

        if (
            "p2c7_invalid_import_module_fallback" in candidate
            and candidate.startswith(
                "import Mathlib.Ai4Math.GeneratedImportProbe.DoesNotExist"
            )
        ):
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr=(
                    "Candidate.lean:1:0: error: unknown module prefix "
                    "'Mathlib.Ai4Math.GeneratedImportProbe.DoesNotExist'"
                ),
            )

        if (
            "mathlib_inferred_import_fail_then_fallback" in candidate
            and not candidate.startswith("import Mathlib\n")
        ):
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:1:0: error: unknown module prefix 'Mathlib.Data.Finset.Range'",
            )

        narrow_failure_markers = {
            "narrow_instance_then_mathlib_pass": "failed to synthesize instance OfNat Mystery 1",
            "narrow_type_mismatch_then_mathlib_pass": (
                "application type mismatch: notation resolved with the incomplete import plan"
            ),
            "narrow_syntax_then_mathlib_pass": (
                "syntax error: unexpected token from unresolved notation"
            ),
            "narrow_other_then_mathlib_pass": "unexpected checker failure under narrow imports",
        }
        if not candidate.startswith("import Mathlib\n"):
            for marker, error in narrow_failure_markers.items():
                if marker in candidate:
                    return subprocess.CompletedProcess(
                        list(command_tuple),
                        1,
                        stdout="",
                        stderr=f"Candidate.lean:5:8: error: {error}",
                    )

        if "narrow_failure_then_mathlib_timeout" in candidate:
            if candidate.startswith("import Mathlib\n"):
                raise subprocess.TimeoutExpired(
                    list(command_tuple),
                    timeout_seconds,
                    output=b"full stdout",
                    stderr=b"full Mathlib timeout",
                )
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:5:8: error: unknown identifier 'narrowOnly'",
            )

        if "narrow_failure_then_mathlib_crash" in candidate:
            if candidate.startswith("import Mathlib\n"):
                raise FileNotFoundError("lake")
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:5:8: error: unknown identifier 'narrowOnly'",
            )

        if "mathlib_inferred_import_and_mathlib_fail" in candidate:
            if not candidate.startswith("import Mathlib\n"):
                return subprocess.CompletedProcess(
                    list(command_tuple),
                    1,
                    stdout="",
                    stderr="Candidate.lean:1:0: error: unknown module prefix 'Mathlib.Data.Finset.Range'",
                )
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:5:8: error: syntax error",
            )

        if (
            "topology_compact_image_continuous" in candidate
            and candidate.startswith("import Mathlib\n")
        ):
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:1:0: error: full Mathlib should not be needed in this fixture",
            )

        if (
            "topology_compact_image_bad_basic_import" in candidate
            and "import Mathlib.Topology.Separation.Basic" in candidate
        ):
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:2:0: error: unknown identifier 'T2Space'",
            )

        if "generated_timeout_then_fallback" in candidate and candidate.startswith(
            "import Std"
        ):
            raise subprocess.TimeoutExpired(
                list(command_tuple),
                timeout_seconds,
                output=b"generated stdout",
                stderr=b"generated timeout",
            )

        if "generated_and_mathlib_fail" in candidate:
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:5:8: error: syntax error",
            )

        if "unknown_identifier_test" in candidate:
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:5:28: error: unknown identifier 'not_a_known_identifier'",
            )

        if "type_mismatch_test" in candidate:
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr=(
                    "Candidate.lean:5:30: error: type mismatch\n"
                    "  (1 : Int)\n"
                    "has type\n"
                    "  Int\n"
                    "but is expected to have type\n"
                    "  Nat"
                ),
            )

        if "syntax_error_test" in candidate:
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:5:8: error: syntax error",
            )

        if "timeout_test" in candidate:
            raise subprocess.TimeoutExpired(
                list(command_tuple),
                timeout_seconds,
                output=b"partial stdout",
                stderr=b"partial stderr",
            )

        if "other_error_test" in candidate:
            return subprocess.CompletedProcess(
                list(command_tuple),
                1,
                stdout="",
                stderr="Candidate.lean:5:8: error: unexpected checker failure",
            )

        return subprocess.CompletedProcess(
            list(command_tuple),
            0,
            stdout="",
            stderr="warning: declaration uses 'sorry'",
        )


class LeanCheckerTests(unittest.TestCase):
    def check_with_fake_runner(
        self,
        lean_code: str,
        *,
        import_strategy: str | None = None,
        fast_path_enabled: bool | None = False,
        fast_path_fallback_enabled: bool | None = None,
        full_mathlib_fallback_timeout_seconds: float | None = None,
        timeout_seconds: float = 30.0,
    ) -> tuple[LeanCheckResult, FakeLeanRunner]:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            result = LeanChecker(
                project_dir=project_dir,
                runner=runner,
                import_strategy=import_strategy,
                fast_path_enabled=fast_path_enabled,
                fast_path_fallback_enabled=fast_path_fallback_enabled,
                full_mathlib_fallback_timeout_seconds=(
                    full_mathlib_fallback_timeout_seconds
                ),
                timeout_seconds=timeout_seconds,
            ).check(lean_code)
        return result, runner

    def check_with_fake_runner_and_intent(
        self,
        lean_code: str,
        *,
        semantic_ir: dict[str, object] | None,
        import_strategy: str | None = None,
        fast_path_enabled: bool | None = False,
    ) -> tuple[LeanCheckResult, FakeLeanRunner]:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            result = LeanChecker(
                project_dir=project_dir,
                runner=runner,
                import_strategy=import_strategy,
                fast_path_enabled=fast_path_enabled,
            ).check(lean_code, semantic_ir=semantic_ir)
        return result, runner

    def test_default_backend_is_subprocess(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            backend = create_lean_checker_backend(project_dir=project_dir, runner=runner)

        self.assertIsInstance(backend, SubprocessLeanCheckerBackend)
        self.assertEqual(backend.name, "subprocess")

    def test_default_import_strategy_uses_generated_with_mathlib_fallback(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            result = LeanChecker(
                project_dir=project_dir,
                runner=runner,
                fast_path_enabled=False,
            ).check(
                """\
import Std

set_option autoImplicit false

theorem default_import_strategy_uses_generated_imports : True := by
  sorry
"""
            )

        self.assertTrue(result.passed)
        self.assertEqual(result.import_strategy, "generated_with_mathlib_fallback")
        self.assertFalse(result.import_fallback_used)
        self.assertEqual(len(result.import_attempts), 1)
        self.assertEqual(result.import_attempts[0]["attempt"], "generated")
        self.assertEqual(len(runner.calls), 1)
        self.assertTrue(runner.candidates[0].startswith("import Std\n"))

    def test_import_strategy_env_override_uses_mathlib(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            with patch.dict(
                "os.environ",
                {"AI4MATH_LEAN_IMPORT_STRATEGY": "mathlib"},
                clear=False,
            ):
                result = LeanChecker(
                    project_dir=project_dir,
                    runner=runner,
                    fast_path_enabled=False,
                ).check(
                    """\
import Std

set_option autoImplicit false

theorem env_override_import_strategy_uses_mathlib : True := by
  sorry
"""
                )

        self.assertTrue(result.passed)
        self.assertEqual(result.import_strategy, "mathlib")
        self.assertFalse(result.import_fallback_used)
        self.assertEqual(result.import_attempts[0]["attempt"], "mathlib")
        self.assertTrue(runner.candidates[0].startswith("import Mathlib\n"))
        self.assertNotIn("import Std", runner.candidates[0])

    def test_init_safe_nat_equality_uses_direct_lean_fast_path_by_default(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
theorem nat_eq_self (n : Nat) : n = n := by
  sorry
""",
            fast_path_enabled=True,
        )

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(runner.calls[0][0][0], "lean")
        self.assertEqual(result.checker_backend, "subprocess")
        self.assertEqual(result.checker_command_kind, "direct_lean")
        self.assertTrue(result.fast_path_attempted)
        self.assertTrue(result.fast_path_used)
        self.assertFalse(result.import_fallback_used)
        self.assertEqual(result.checked_imports, ("Init",))
        self.assertEqual(result.original_imports, ())
        self.assertTrue(result.import_minimized)
        self.assertTrue(runner.candidates[0].startswith("import Init\n"))
        result_dict = result.to_dict()
        for key in (
            "checker_backend",
            "checker_command_kind",
            "fast_path_attempted",
            "fast_path_used",
            "fast_path_fallback_reason",
            "checked_imports",
            "original_imports",
        ):
            self.assertIn(key, result_dict)
        self.assertEqual(
            result.import_attempts[0]["checker_command_kind"],
            "direct_lean",
        )

    def test_std_import_init_safe_nat_equality_minimizes_to_init_fast_path(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Std

set_option autoImplicit false

theorem std_import_nat_eq_self (n : Nat) : n = n := by
  sorry
""",
            fast_path_enabled=True,
        )

        self.assertTrue(result.passed)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(runner.calls[0][0][0], "lean")
        self.assertTrue(result.fast_path_used)
        self.assertEqual(result.original_imports, ("Std",))
        self.assertEqual(result.checked_imports, ("Init",))
        self.assertTrue(result.import_minimized)
        self.assertTrue(runner.candidates[0].startswith("import Init\n"))
        self.assertNotIn("import Std", runner.candidates[0])

    def test_mathlib_and_non_init_symbols_do_not_use_direct_init_fast_path(self) -> None:
        cases = {
            "explicit_mathlib": """\
import Mathlib

set_option autoImplicit false

theorem explicit_mathlib_finset_not_fast_path (n : Nat) :
    (Finset.range n).sum (fun k => k) = n := by
  sorry
""",
            "finset": """\
import Std

set_option autoImplicit false

theorem finset_not_fast_path (n : Nat) :
    (Finset.range n).sum (fun k => k) = n := by
  sorry
""",
            "group": """\
import Std

set_option autoImplicit false

theorem group_not_fast_path {G : Type} [Group G] (a : G) : a = a := by
  sorry
""",
            "real": """\
import Std

set_option autoImplicit false

theorem real_not_fast_path (x : Real) : x = x := by
  sorry
""",
            "bigoperators": """\
import Std

set_option autoImplicit false

theorem bigoperators_not_fast_path : BigOperators = BigOperators := by
  sorry
""",
        }

        for name, code in cases.items():
            with self.subTest(name=name):
                result, runner = self.check_with_fake_runner(
                    code,
                    fast_path_enabled=True,
                )
                self.assertTrue(result.passed)
                self.assertEqual(len(runner.calls), 1)
                self.assertEqual(runner.calls[0][0][:3], ("lake", "env", "lean"))
                self.assertFalse(result.fast_path_attempted)
                self.assertFalse(result.fast_path_used)
                self.assertEqual(result.checker_command_kind, "lake_env_lean")
                self.assertTrue(result.fast_path_fallback_reason)

    def test_mathlib_import_init_safe_nat_equality_minimizes_to_direct_fast_path(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem mathlib_import_nat_eq_self (n : Nat) : n = n := by
  sorry
""",
            fast_path_enabled=True,
        )

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(runner.calls[0][0][0], "lean")
        self.assertTrue(runner.candidates[0].startswith("import Init\n"))
        self.assertTrue(result.fast_path_attempted)
        self.assertTrue(result.fast_path_used)
        self.assertEqual(result.original_imports, ("Mathlib",))
        self.assertEqual(result.checked_imports, ("Init",))
        self.assertEqual(result.inferred_imports, ("Init",))
        self.assertTrue(result.import_minimized)
        self.assertEqual(
            result.import_inference_reason,
            "surface syntax is Init-safe",
        )

    def test_fast_path_unknown_identifier_can_fallback_when_original_not_init_only(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Std

set_option autoImplicit false

theorem fast_path_unknown_identifier_fallback : True := by
  sorry
""",
            fast_path_enabled=True,
        )

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(runner.calls[0][0][0], "lean")
        self.assertEqual(runner.calls[1][0][:3], ("lake", "env", "lean"))
        self.assertTrue(runner.candidates[0].startswith("import Init\n"))
        self.assertTrue(runner.candidates[1].startswith("import Std\n"))
        self.assertTrue(result.fast_path_attempted)
        self.assertFalse(result.fast_path_used)
        self.assertIn("UNKNOWN_IDENTIFIER", result.fast_path_fallback_reason or "")
        self.assertEqual(result.checker_command_kind, "lake_env_lean")
        self.assertEqual(result.checked_imports, ("Std",))
        self.assertEqual(result.original_imports, ("Std",))
        self.assertEqual(
            [attempt["attempt"] for attempt in result.import_attempts],
            ["init_fast_path", "generated"],
        )

    def test_fast_path_unknown_identifier_uses_authoritative_fallback_for_explicit_init(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Init

set_option autoImplicit false

theorem fast_path_unknown_identifier_fallback : True := by
  sorry
""",
            fast_path_enabled=True,
        )

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(runner.calls[0][0][0], "lean")
        self.assertTrue(result.fast_path_attempted)
        self.assertFalse(result.fast_path_used)
        self.assertIn("UNKNOWN_IDENTIFIER", result.fast_path_fallback_reason or "")

    def test_fast_path_failures_continue_to_normal_import_strategy(self) -> None:
        cases = (
            ("fast_path_timeout_test", LeanCheckStatus.TIMEOUT, None),
            ("fast_path_syntax_error_test", LeanCheckStatus.SYNTAX_ERROR, 1),
            ("fast_path_other_error_test", LeanCheckStatus.OTHER_ERROR, 1),
            ("fast_path_file_not_found_test", LeanCheckStatus.OTHER_ERROR, None),
        )

        for theorem_name, expected_status, expected_returncode in cases:
            with self.subTest(theorem_name=theorem_name):
                result, runner = self.check_with_fake_runner(
                    f"""\
import Std

set_option autoImplicit false

theorem {theorem_name} : True := by
  sorry
""",
                    fast_path_enabled=True,
                )

                if theorem_name == "fast_path_file_not_found_test":
                    self.assertTrue(result.passed)
                    self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
                    self.assertEqual(len(runner.calls), 2)
                else:
                    self.assertFalse(result.passed)
                    self.assertEqual(result.status, expected_status)
                    self.assertEqual(result.returncode, expected_returncode)
                    self.assertEqual(len(runner.calls), 3)
                    self.assertTrue(result.full_mathlib_used)
                self.assertEqual(runner.calls[0][0][0], "lean")
                self.assertTrue(result.fast_path_attempted)
                self.assertFalse(result.fast_path_used)
                self.assertIn(expected_status.value, result.fast_path_fallback_reason or "")

    def test_generated_import_strategy_passes_without_fallback(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            result = LeanChecker(
                project_dir=project_dir,
                runner=runner,
                import_strategy="generated_with_mathlib_fallback",
                fast_path_enabled=False,
            ).check(
                """\
import Std

set_option autoImplicit false

theorem generated_import_success : True := by
  sorry
"""
            )

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertFalse(result.import_fallback_used)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(result.import_attempts[0]["attempt"], "generated")
        self.assertEqual(result.import_attempts[0]["imports"], ["Std"])
        self.assertTrue(runner.candidates[0].startswith("import Std\n"))

    def test_mathlib_odd_sum_infers_narrow_generated_imports(self) -> None:
        result, runner = self.check_with_fake_runner(
            ODD_SUM_THEOREM,
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        expected_imports = (
            "Mathlib.Data.Finset.Range",
            "Mathlib.Algebra.BigOperators.Ring.Finset",
            "Mathlib.Data.Nat.Basic",
        )
        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertFalse(result.import_fallback_used)
        self.assertEqual(len(runner.calls), 1)
        for module in expected_imports:
            self.assertIn(f"import {module}", runner.candidates[0])
        self.assertNotIn("import Mathlib\n\n", runner.candidates[0])
        self.assertEqual(result.original_imports, ("Mathlib",))
        self.assertEqual(result.checked_imports, expected_imports)
        self.assertEqual(result.inferred_imports, expected_imports)
        self.assertTrue(result.import_minimized)
        self.assertIn("finite sums", result.import_inference_reason or "")
        self.assertEqual(result.import_attempts[0]["attempt"], "catalog_minimized")
        self.assertEqual(result.import_attempts[0]["imports"], list(expected_imports))
        self.assertEqual(result.import_attempts[0]["original_imports"], ["Mathlib"])
        self.assertTrue(result.import_attempts[0]["inferred"])
        self.assertTrue(result.import_attempts[0]["import_minimized"])

    def test_topology_compact_image_uses_catalog_imports_without_full_mathlib(self) -> None:
        result, runner = self.check_with_fake_runner(
            TOPOLOGY_COMPACT_IMAGE_THEOREM,
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        expected_imports = (
            "Mathlib.Topology.Defs.Filter",
            "Mathlib.Topology.Separation.Hausdorff",
            "Mathlib.Data.Set.Basic",
            "Mathlib.Logic.Function.Basic",
        )
        self.assertTrue(result.passed)
        self.assertFalse(result.import_fallback_used)
        self.assertFalse(result.full_mathlib_used)
        self.assertEqual(len(runner.calls), 1)
        self.assertFalse(runner.candidates[0].startswith("import Mathlib\n"))
        self.assertIn("universe u v", runner.candidates[0])
        for module in expected_imports:
            self.assertIn(f"import {module}", runner.candidates[0])
            self.assertIn(module, result.checked_imports)
        self.assertEqual(result.import_attempts[0]["attempt"], "catalog_minimized")
        self.assertEqual(result.import_attempts[0]["full_mathlib"], False)
        self.assertIn("topology", result.import_attempts[0]["reason"])

    def test_graph_walk_cycle_surface_uses_walks_catalog_imports(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem simple_graph_walk_cycle_surface
    {V : Type*} [Fintype V] (G : SimpleGraph V) [DecidableRel G.Adj]
    (hdeg : ∀ v : V, 2 ≤ G.degree v) :
    ∃ v : V, ∃ p : G.Walk v v, p.IsCycle := by
  sorry
"""
        result, runner = self.check_with_fake_runner(
            lean_code,
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertTrue(result.passed)
        self.assertFalse(result.full_mathlib_used)
        self.assertEqual(result.import_attempts[0]["attempt"], "catalog_minimized")
        self.assertEqual(len(runner.calls), 1)
        self.assertIn("Mathlib.Combinatorics.SimpleGraph.Basic", result.checked_imports)
        self.assertIn("Mathlib.Combinatorics.SimpleGraph.Finite", result.checked_imports)
        self.assertIn("Mathlib.Combinatorics.SimpleGraph.Walks.Basic", result.checked_imports)
        self.assertIn("Mathlib.Combinatorics.SimpleGraph.Paths", result.checked_imports)
        self.assertFalse(runner.candidates[0].startswith("import Mathlib\n"))

    def test_missing_universe_declarations_are_inserted_before_lean_check(self) -> None:
        result, runner = self.check_with_fake_runner(
            TOPOLOGY_COMPACT_IMAGE_THEOREM_WITHOUT_UNIVERSES,
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertFalse(result.full_mathlib_used)
        self.assertIn("universe u v", runner.candidates[0])
        self.assertLess(
            runner.candidates[0].index("universe u v"),
            runner.candidates[0].index("theorem topology_compact_image_continuous"),
        )
        self.assertIn("Mathlib.Topology.Separation.Hausdorff", result.checked_imports)

    def test_bad_topology_basic_import_falls_back_to_hausdorff_catalog(self) -> None:
        result, runner = self.check_with_fake_runner(
            TOPOLOGY_COMPACT_IMAGE_THEOREM_WITH_BAD_BASIC_IMPORT,
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertFalse(result.full_mathlib_used)
        self.assertEqual(
            [attempt["attempt"] for attempt in result.import_attempts],
            ["generated", "catalog_minimized"],
        )
        self.assertEqual(
            result.import_attempts[1]["imports"],
            [
                "Mathlib.Topology.Defs.Filter",
                "Mathlib.Topology.Separation.Hausdorff",
                "Mathlib.Data.Set.Basic",
                "Mathlib.Logic.Function.Basic",
            ],
        )
        self.assertIn("universe u v", runner.candidates[-1])
        self.assertIn("Mathlib.Topology.Separation.Hausdorff", runner.candidates[-1])
        self.assertNotIn("Mathlib.Topology.Separation.Basic", runner.candidates[-1])

    def test_real_lean_topology_import_benchmark_uses_narrow_imports(self) -> None:
        self._require_responsive_lake_project()

        result = LeanChecker(
            project_dir=PROJECT_DIR,
            timeout_seconds=float(
                os.environ.get("AI4MATH_REAL_LEAN_TOPOLOGY_TIMEOUT_SECONDS", "60")
            ),
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
            full_mathlib_fallback_timeout_seconds=0.0,
        ).check(TOPOLOGY_COMPACT_IMAGE_THEOREM)

        self.assertTrue(result.passed, result.stderr)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertFalse(result.import_fallback_used)
        self.assertFalse(result.full_mathlib_used)
        self.assertEqual(result.import_attempts[0]["attempt"], "catalog_minimized")
        self.assertFalse(result.import_attempts[0]["full_mathlib"])
        self.assertIn("Mathlib.Topology.Defs.Filter", result.checked_imports)
        self.assertIn("Mathlib.Topology.Separation.Hausdorff", result.checked_imports)
        self.assertIn("Mathlib.Data.Set.Basic", result.checked_imports)
        self.assertGreaterEqual(result.elapsed_seconds, 0.0)

    def test_real_lean_full_mathlib_fallback_inherits_positive_backend_timeout(self) -> None:
        self._require_responsive_lake_project()
        normal_timeout = 600.0
        lean_code = """\
import Std

set_option autoImplicit false

theorem complex_i_square : Complex.I * Complex.I = -1 := by
  sorry
"""

        result = LeanChecker(
            project_dir=PROJECT_DIR,
            timeout_seconds=normal_timeout,
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
            full_mathlib_fallback_timeout_seconds=0.0,
        ).check(lean_code)

        self.assertTrue(result.passed, result.stderr)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertTrue(result.import_fallback_used)
        self.assertTrue(result.full_mathlib_used)
        self.assertEqual(len(result.import_attempts), 2)
        self.assertFalse(result.import_attempts[0]["passed"])
        self.assertEqual(result.import_attempts[0]["imports"], ["Std"])
        self.assertEqual(result.import_attempts[-1]["imports"], ["Mathlib"])
        self.assertEqual(
            result.import_attempts[-1]["timeout_seconds"],
            normal_timeout,
        )
        self.assertEqual(
            result.import_attempts[-1]["status"],
            LeanCheckStatus.PASS_WITH_SORRY.value,
        )
        self.assertGreater(result.timeout_seconds, 0)
        self.assertEqual(result.timeout_seconds, normal_timeout)
        self.assertEqual(
            result.full_mathlib_fallback_timeout_seconds,
            normal_timeout,
        )

    def test_universe_and_open_commands_do_not_block_catalog_inference(self) -> None:
        lean_code = """\
import Mathlib

universe u
open Set
open scoped BigOperators

set_option autoImplicit false

theorem topology_open_commands_do_not_block {X : Type u} [TopologicalSpace X]
    (s : Set X) (hs : IsCompact s) :
    IsCompact s := by
  sorry
"""
        result, runner = self.check_with_fake_runner(
            lean_code,
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertTrue(result.passed)
        self.assertFalse(result.import_fallback_used)
        self.assertFalse(result.full_mathlib_used)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(result.import_attempts[0]["attempt"], "catalog_minimized")
        self.assertIn("Mathlib.Topology.Defs.Filter", result.checked_imports)
        self.assertIn("Mathlib.Data.Set.Basic", result.checked_imports)
        self.assertIn("open Set", runner.candidates[0])
        self.assertIn("open scoped BigOperators", runner.candidates[0])

    def _require_responsive_lake_project(self) -> None:
        try:
            completed = subprocess.run(
                ("lake", "env", "lean", "--version"),
                cwd=PROJECT_DIR,
                timeout=10,
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError:
            self.skipTest("lake executable is not available for the real Lean benchmark")
        except subprocess.TimeoutExpired:
            self.skipTest("lake env lean --version did not return within 10 seconds")
        if completed.returncode != 0:
            self.skipTest(
                "lake env lean is not available for the real Lean benchmark: "
                + (completed.stderr or completed.stdout).strip()
            )

    def test_mathlib_common_symbols_infer_narrow_imports_without_full_mathlib(self) -> None:
        cases = {
            "real_order": (
                """\
import Mathlib

set_option autoImplicit false

theorem real_order_common_symbols (x : Real) : x <= x := by
  sorry
""",
                ("Mathlib.Data.Real.Basic", "Mathlib.Order.Basic"),
            ),
            "list_range_sum": (
                """\
import Mathlib

set_option autoImplicit false

theorem list_range_common_symbols (n : Nat) : (List.range n).sum = (List.range n).sum := by
  sorry
""",
                (
                    "Mathlib.Data.List.Basic",
                    "Mathlib.Data.List.Range",
                    "Mathlib.Data.Nat.Basic",
                ),
            ),
            "ring_structure": (
                """\
import Mathlib

set_option autoImplicit false

theorem ring_common_symbols {R : Type} [Ring R] (x : R) : x = x := by
  sorry
""",
                ("Mathlib.Algebra.Ring.Basic",),
            ),
        }
        for case_id, (lean_code, expected_imports) in cases.items():
            with self.subTest(case_id=case_id):
                result, runner = self.check_with_fake_runner(
                    lean_code,
                    import_strategy="generated_with_mathlib_fallback",
                    fast_path_enabled=False,
                )
                self.assertTrue(result.passed)
                self.assertFalse(result.import_fallback_used)
                self.assertEqual(len(runner.calls), 1)
                self.assertFalse(runner.candidates[0].startswith("import Mathlib\n"))
                for module in expected_imports:
                    self.assertIn(f"import {module}", runner.candidates[0])
                    self.assertIn(module, result.checked_imports)
                self.assertTrue(result.import_minimized)

    def test_lean_checker_reuses_identical_candidate_result_cache(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            checker = LeanChecker(
                project_dir=project_dir,
                runner=runner,
                import_strategy="generated_with_mathlib_fallback",
                fast_path_enabled=False,
            )
            first = checker.check(ODD_SUM_THEOREM)
            second = checker.check(ODD_SUM_THEOREM)

        self.assertTrue(first.passed)
        self.assertTrue(second.passed)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(second.checked_imports, first.checked_imports)

    def test_mathlib_inferred_import_failure_keeps_mathlib_fallback(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem mathlib_inferred_import_fail_then_fallback (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertTrue(result.passed)
        self.assertTrue(result.import_fallback_used)
        self.assertTrue(result.full_mathlib_used)
        self.assertTrue(result.fallback_warning)
        self.assertEqual(len(runner.calls), 2)
        self.assertFalse(runner.candidates[0].startswith("import Mathlib\n\n"))
        self.assertTrue(runner.candidates[1].startswith("import Mathlib\n"))
        self.assertEqual(result.original_imports, ("Mathlib",))
        self.assertTrue(result.import_minimized)
        self.assertTrue(result.inferred_imports)
        self.assertEqual(
            result.import_attempts[0]["status"],
            LeanCheckStatus.IMPORT_ERROR.value,
        )
        self.assertEqual(
            result.import_attempts[1]["status"],
            LeanCheckStatus.PASS_WITH_SORRY.value,
        )

    def test_full_mathlib_fallback_is_authoritative_even_with_zero_timeout_setting(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem mathlib_inferred_import_fail_then_fallback (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
            full_mathlib_fallback_timeout_seconds=0.0,
            timeout_seconds=37.0,
        )

        self.assertTrue(result.passed)
        self.assertTrue(result.import_fallback_used)
        self.assertTrue(result.full_mathlib_used)
        self.assertFalse(result.fallback_skipped_due_budget)
        self.assertEqual(len(runner.calls), 2)
        self.assertFalse(runner.candidates[0].startswith("import Mathlib\n\n"))
        self.assertEqual(
            result.import_attempts[-1]["status"],
            LeanCheckStatus.PASS_WITH_SORRY.value,
        )
        self.assertEqual(result.import_attempts[-1]["attempt"], "mathlib_fallback")
        self.assertEqual(result.import_attempts[-1]["timeout_seconds"], 37.0)
        self.assertEqual(runner.calls[-1][2], 37.0)
        self.assertEqual(result.timeout_seconds, 37.0)
        self.assertEqual(result.full_mathlib_fallback_timeout_seconds, 37.0)

    def test_positive_full_mathlib_fallback_timeout_overrides_backend_timeout(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem mathlib_inferred_import_fail_then_fallback (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
            full_mathlib_fallback_timeout_seconds=73.0,
            timeout_seconds=31.0,
        )

        self.assertTrue(result.passed)
        self.assertEqual(runner.calls[0][2], 31.0)
        self.assertEqual(runner.calls[-1][2], 73.0)
        self.assertEqual(result.timeout_seconds, 73.0)
        self.assertEqual(result.full_mathlib_fallback_timeout_seconds, 73.0)

    def test_mathlib_inferred_import_and_fallback_failure_remains_failed(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem mathlib_inferred_import_and_mathlib_fail (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.SYNTAX_ERROR)
        self.assertTrue(result.import_fallback_used)
        self.assertTrue(result.full_mathlib_used)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(
            result.import_attempts[-1]["status"],
            LeanCheckStatus.SYNTAX_ERROR.value,
        )

    def test_mathlib_unknown_symbol_skips_inference_and_remains_failed(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem unknown_identifier_test : Mystery.foo = 0 := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.UNKNOWN_IDENTIFIER)
        self.assertTrue(result.import_fallback_used)
        self.assertEqual(len(runner.calls), 1)
        self.assertTrue(runner.candidates[0].startswith("import Mathlib\n"))
        self.assertEqual(result.import_attempts[0]["status"], "SKIPPED")
        self.assertIn(
            "could not safely infer",
            result.import_attempts[0]["reason"],
        )
        self.assertEqual(result.original_imports, ("Mathlib",))
        self.assertEqual(result.inferred_imports, ())

    def test_generated_import_strategy_falls_back_to_mathlib_on_failure(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            result = LeanChecker(
                project_dir=project_dir,
                runner=runner,
                import_strategy="generated_with_mathlib_fallback",
                fast_path_enabled=False,
            ).check(
                """\
import Std

set_option autoImplicit false

theorem generated_import_fail_then_fallback : True := by
  sorry
"""
            )

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertTrue(result.import_fallback_used)
        self.assertEqual(len(runner.calls), 2)
        self.assertTrue(runner.candidates[0].startswith("import Std\n"))
        self.assertTrue(runner.candidates[1].startswith("import Mathlib\n"))
        self.assertEqual(
            result.import_attempts[0]["status"],
            LeanCheckStatus.IMPORT_ERROR.value,
        )
        self.assertEqual(
            result.import_attempts[1]["status"],
            LeanCheckStatus.PASS_WITH_SORRY.value,
        )

    def test_narrow_instance_synthesis_failure_full_mathlib_passes(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Std

set_option autoImplicit false

theorem narrow_instance_then_mathlib_pass : True := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertTrue(result.import_fallback_used)
        self.assertTrue(result.full_mathlib_used)
        self.assertEqual(
            result.import_attempts[0]["status"],
            LeanCheckStatus.INSTANCE_SYNTHESIS_FAILED.value,
        )
        self.assertEqual(result.import_attempts[-1]["imports"], ["Mathlib"])
        self.assertTrue(runner.candidates[-1].startswith("import Mathlib\n"))

    def test_narrow_type_mismatch_full_mathlib_passes(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Std

set_option autoImplicit false

theorem narrow_type_mismatch_then_mathlib_pass : True := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertTrue(result.full_mathlib_used)
        self.assertEqual(
            result.import_attempts[0]["status"],
            LeanCheckStatus.TYPE_MISMATCH.value,
        )
        self.assertEqual(result.import_attempts[-1]["status"], "PASS_WITH_SORRY")
        self.assertTrue(runner.candidates[-1].startswith("import Mathlib\n"))

    def test_narrow_notation_syntax_failure_full_mathlib_passes(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Std

set_option autoImplicit false

theorem narrow_syntax_then_mathlib_pass : True := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertTrue(result.full_mathlib_used)
        self.assertEqual(
            result.import_attempts[0]["status"],
            LeanCheckStatus.SYNTAX_ERROR.value,
        )
        self.assertEqual(result.import_attempts[-1]["status"], "PASS_WITH_SORRY")
        self.assertTrue(runner.candidates[-1].startswith("import Mathlib\n"))

    def test_narrow_other_error_full_mathlib_passes(self) -> None:
        result, _runner = self.check_with_fake_runner(
            """\
import Std

set_option autoImplicit false

theorem narrow_other_then_mathlib_pass : True := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertTrue(result.full_mathlib_used)
        self.assertEqual(
            result.import_attempts[0]["status"],
            LeanCheckStatus.OTHER_ERROR.value,
        )

    def test_full_mathlib_timeout_remains_timeout_after_narrow_failure(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Std

set_option autoImplicit false

theorem narrow_failure_then_mathlib_timeout : True := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.TIMEOUT)
        self.assertTrue(result.import_fallback_used)
        self.assertTrue(result.full_mathlib_used)
        self.assertTrue(result.fallback_timeout)
        self.assertEqual(result.import_attempts[-1]["status"], "TIMEOUT")
        self.assertTrue(runner.candidates[-1].startswith("import Mathlib\n"))

    def test_full_mathlib_crash_remains_other_error_after_narrow_failure(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Std

set_option autoImplicit false

theorem narrow_failure_then_mathlib_crash : True := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
            fast_path_enabled=False,
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertTrue(result.import_fallback_used)
        self.assertTrue(result.full_mathlib_used)
        self.assertEqual(result.import_attempts[-1]["status"], "OTHER_ERROR")
        self.assertTrue(runner.candidates[-1].startswith("import Mathlib\n"))

    def test_generated_import_timeout_continues_to_mathlib_authority(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Std

set_option autoImplicit false

theorem generated_timeout_then_fallback : True := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
        )

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertTrue(result.import_fallback_used)
        self.assertTrue(result.full_mathlib_used)
        self.assertGreaterEqual(len(runner.calls), 2)
        self.assertEqual(
            result.import_attempts[0]["status"],
            LeanCheckStatus.TIMEOUT.value,
        )
        self.assertEqual(
            result.import_attempts[-1]["status"],
            LeanCheckStatus.PASS_WITH_SORRY.value,
        )

    def test_generated_import_strategy_returns_fallback_failure(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Std

set_option autoImplicit false

theorem generated_and_mathlib_fail : True := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.SYNTAX_ERROR)
        self.assertTrue(result.import_fallback_used)
        self.assertTrue(result.full_mathlib_used)
        self.assertGreaterEqual(len(runner.calls), 2)
        self.assertEqual(
            result.import_attempts[-1]["status"],
            LeanCheckStatus.SYNTAX_ERROR.value,
        )

    def test_unsafe_generated_import_is_skipped_and_not_executed(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            result = LeanChecker(
                project_dir=project_dir,
                runner=runner,
                import_strategy="generated_with_mathlib_fallback",
                fast_path_enabled=False,
            ).check(
                """\
import Std; #eval IO.println "boom"

set_option autoImplicit false

theorem unsafe_import_string_fallback : True := by
  sorry
"""
            )

        self.assertFalse(result.passed)
        self.assertTrue(result.rejected_by_sanitizer)
        self.assertEqual(result.sanitizer_reason, "FORBIDDEN_DECLARATION")
        self.assertIn("Unsafe Lean command", result.message)
        self.assertEqual(runner.calls, [])

    def test_invalid_safe_generated_import_records_error_and_uses_policy_fallback(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            result = LeanChecker(
                project_dir=project_dir,
                runner=runner,
                import_strategy="generated_with_mathlib_fallback",
                fast_path_enabled=False,
            ).check(
                """\
import Mathlib.Ai4Math.GeneratedImportProbe.DoesNotExist

set_option autoImplicit false

theorem p2c7_invalid_import_module_fallback (n : Nat) : n = n := by
  sorry
"""
            )

        self.assertTrue(result.passed)
        self.assertTrue(result.import_fallback_used)
        self.assertFalse(result.full_mathlib_used)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(
            result.import_attempts[0]["status"],
            LeanCheckStatus.IMPORT_ERROR.value,
        )
        self.assertIn(
            "unknown module prefix",
            result.import_attempts[0]["stderr_summary"],
        )
        self.assertTrue(result.import_attempts[1]["fallback_used"])
        self.assertFalse(result.import_attempts[1]["full_mathlib"])
        self.assertEqual(result.import_attempts[1]["attempt"], "catalog_minimized")
        self.assertTrue(
            runner.candidates[0].startswith(
                "import Mathlib.Ai4Math.GeneratedImportProbe.DoesNotExist\n"
            )
        )
        self.assertFalse(runner.candidates[1].startswith("import Mathlib\n"))

    def test_missing_imports_can_be_minimized_after_sanitizer_inserts_mathlib(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            result = LeanChecker(
                project_dir=project_dir,
                runner=runner,
                import_strategy="generated_with_mathlib_fallback",
                fast_path_enabled=False,
            ).check(
                """\
set_option autoImplicit false

theorem missing_imports_use_mathlib_fallback : True := by
  sorry
"""
            )

        self.assertTrue(result.passed)
        self.assertFalse(result.import_fallback_used)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(result.import_attempts[0]["attempt"], "catalog_minimized")
        self.assertEqual(
            result.import_attempts[0]["status"],
            LeanCheckStatus.PASS_WITH_SORRY.value,
        )
        self.assertEqual(result.checked_imports, ("Init",))
        self.assertTrue(result.import_minimized)
        self.assertTrue(runner.candidates[0].startswith("import Init\n"))

    def test_unsafe_import_after_top_comment_is_removed_before_fallback(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            result = LeanChecker(
                project_dir=project_dir,
                runner=runner,
                import_strategy="generated_with_mathlib_fallback",
                fast_path_enabled=False,
            ).check(
                """\
import Std
-- generated import comment
import Mathlib.Data.Nat.Basic "bad"

set_option autoImplicit false

theorem unsafe_import_after_comment_fallback : True := by
  sorry
"""
            )

        self.assertTrue(result.passed)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(result.import_attempts[0]["status"], "SKIPPED")
        self.assertTrue(runner.candidates[0].startswith("import Mathlib\n"))
        self.assertNotIn('"bad"', runner.candidates[0])
        self.assertNotIn("generated import comment", runner.candidates[0])

    def test_unknown_backend_fails_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "AI4MATH_LEAN_CHECKER_BACKEND"):
            create_lean_checker_backend("definitely-not-a-backend", runner=FakeLeanRunner())

    def test_unknown_import_strategy_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            with self.assertRaisesRegex(ValueError, "AI4MATH_LEAN_IMPORT_STRATEGY"):
                LeanChecker(
                    project_dir=project_dir,
                    runner=FakeLeanRunner(),
                    import_strategy="not-a-strategy",
                )

    def test_worker_backend_requires_command(self) -> None:
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            with self.assertRaisesRegex(ValueError, "AI4MATH_LEAN_WORKER_COMMAND"):
                create_lean_checker_backend("worker", project_dir=project_dir)

    def test_worker_backend_can_be_selected_with_command(self) -> None:
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            backend = create_lean_checker_backend(
                "worker",
                project_dir=project_dir,
                worker_command=(sys.executable, "-c", "import sys; sys.exit(0)"),
            )
            try:
                self.assertIsInstance(backend, JSONLinesLeanWorkerBackend)
                self.assertEqual(backend.name, "worker")
            finally:
                backend.close()

    def test_valid_theorem_with_sorry_passes(self) -> None:
        result, runner = self.check_with_fake_runner(VALID_THEOREM)

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertEqual(runner.calls[0][0][:3], ("lake", "env", "lean"))
        self.assertIn("set_option autoImplicit false", result.sanitized_code)

    def test_safe_probability_semantic_prelude_reaches_lean_runner(self) -> None:
        result, runner = self.check_with_fake_runner_and_intent(
            POLYA_RANDOM_WALK_LEAN,
            semantic_ir=polya_semantic_ir(),
            import_strategy="generated_with_mathlib_fallback",
        )

        self.assertTrue(result.passed)
        self.assertFalse(result.rejected_by_sanitizer)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertEqual(len(runner.calls), 1)
        assert result.sanitized_code is not None
        self.assertIn("structure SimpleSymmetricRandomWalk", result.sanitized_code)
        self.assertIn("def returnsInfinitelyOften", result.sanitized_code)
        self.assertIn("theorem recurrent_iff_dim_one_or_two", result.sanitized_code)
        self.assertIn("end ProbabilityTheory", result.sanitized_code)

    def test_theorem_non_placeholder_proof_is_rejected(self) -> None:
        cases = (
            """\
import Mathlib

set_option autoImplicit false

theorem non_placeholder_proof : True := by
  trivial
""",
            """\
import Mathlib

set_option autoImplicit false

theorem non_placeholder_proof : True := by
  sorry
  trivial
""",
            """\
import Mathlib

set_option autoImplicit false

theorem non_placeholder_proof : True := by sorry; trivial
""",
        )

        for code in cases:
            with self.subTest(code=code):
                result, runner = self.check_with_fake_runner(code)
                self.assertFalse(result.passed)
                self.assertTrue(result.rejected_by_sanitizer)
                self.assertEqual(result.sanitizer_reason, "NON_PLACEHOLDER_PROOF")
                self.assertIn("proof body", result.message)
                self.assertEqual(runner.calls, [])

    def test_semantic_prelude_rejects_unsafe_commands(self) -> None:
        for snippet in (
            "#eval 1",
            "run_cmd IO.println \"bad\"",
            "initialize x : Nat := 1",
            "syntax \"bad\" : term",
            "macro \"bad\" : term => `(True)",
            "elab \"bad\" : term => pure (.const ``True [])",
        ):
            with self.subTest(snippet=snippet):
                result, runner = self.check_with_fake_runner_and_intent(
                    f"""\
import Mathlib

set_option autoImplicit false

{snippet}

theorem unsafe_semantic_prelude : True := by
  sorry
""",
                    semantic_ir=polya_semantic_ir(),
                )

                self.assertFalse(result.passed)
                self.assertTrue(result.rejected_by_sanitizer)
                self.assertEqual(result.sanitizer_reason, "FORBIDDEN_DECLARATION")
                self.assertIn("Unsafe Lean command", result.message)
                self.assertEqual(runner.calls, [])

    def test_parser_stable_odd_sum_shape_reaches_lean_runner(self) -> None:
        result, runner = self.check_with_fake_runner(ODD_SUM_THEOREM)

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertEqual(len(runner.calls), 1)
        assert result.sanitized_code is not None
        self.assertIn("(n : Nat)", result.sanitized_code)
        self.assertIn(
            "(Finset.range n).sum (fun k => 2 * k + 1)",
            result.sanitized_code,
        )
        self.assertNotIn("∑", result.sanitized_code)
        self.assertNotIn("ℕ", result.sanitized_code)

    def test_project_dir_can_come_from_environment(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            with patch.dict(
                "os.environ",
                {"AI4MATH_LEAN_PROJECT_DIR": project_dir},
                clear=False,
            ):
                result = LeanChecker(runner=runner).check(VALID_THEOREM)

        self.assertTrue(result.passed)
        self.assertEqual(Path(result.project_dir), Path(project_dir))
        self.assertEqual(runner.calls[0][1], Path(project_dir))

    def test_invalid_project_dir_is_rejected_clearly(self) -> None:
        missing_dir = Path(tempfile.gettempdir()) / "ai4math_missing_lean_project"

        with self.assertRaisesRegex(ValueError, "does not exist"):
            LeanChecker(project_dir=missing_dir, runner=FakeLeanRunner())

    def test_non_lake_project_dir_is_rejected_clearly(self) -> None:
        with tempfile.TemporaryDirectory() as project_dir:
            with self.assertRaisesRegex(ValueError, "missing required file"):
                LeanChecker(project_dir=project_dir, runner=FakeLeanRunner())

    def test_example_is_rejected_before_lean(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

example : True := by
  sorry
"""
        )

        self.assertFalse(result.passed)
        self.assertTrue(result.rejected_by_sanitizer)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertIn("example", result.stderr.lower())
        self.assertEqual(runner.calls, [])

    def test_generated_import_strategy_rejects_before_any_attempt(self) -> None:
        result, runner = self.check_with_fake_runner(
            "example : True := by\n  sorry\n",
            import_strategy="generated_with_mathlib_fallback",
        )

        self.assertFalse(result.passed)
        self.assertTrue(result.rejected_by_sanitizer)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertEqual(result.import_attempts, ())
        self.assertEqual(runner.calls, [])

    def test_forbidden_constructs_are_rejected_before_lean(self) -> None:
        cases = {
            "axiom": "axiom forbidden_axiom : True",
            "constant": "constant forbidden_constant : Nat",
            "unsafe": "unsafe theorem forbidden_unsafe : True := by\n  sorry",
            "opaque": "opaque forbidden_opaque : True := by\n  trivial",
            "autoImplicit true": (
                "import Mathlib\n\n"
                "set_option autoImplicit true\n\n"
                "theorem forbidden_auto_implicit : True := by\n"
                "  sorry\n"
            ),
        }

        for name, code in cases.items():
            with self.subTest(name=name):
                result, runner = self.check_with_fake_runner(code)
                self.assertFalse(result.passed)
                self.assertTrue(result.rejected_by_sanitizer)
                self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
                self.assertEqual(runner.calls, [])

    def test_unknown_identifier_is_classified(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem unknown_identifier_test : not_a_known_identifier = 0 := by
  sorry
""",
            import_strategy="mathlib",
        )

        self.assertEqual(len(runner.calls), 1)
        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.UNKNOWN_IDENTIFIER)

    def test_type_mismatch_is_classified(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem type_mismatch_test : (1 : Nat) = (1 : Int) := by
  sorry
""",
            import_strategy="mathlib",
        )

        self.assertEqual(len(runner.calls), 1)
        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.TYPE_MISMATCH)

    def test_syntax_error_is_classified_as_failed(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem syntax_error_test : True := by
  sorry
""",
            import_strategy="mathlib",
        )

        self.assertEqual(len(runner.calls), 1)
        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.SYNTAX_ERROR)
        self.assertEqual(result.returncode, 1)

    def test_timeout_is_classified_as_failed(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem timeout_test : True := by
  sorry
""",
            import_strategy="mathlib",
        )

        self.assertEqual(len(runner.calls), 1)
        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.TIMEOUT)
        self.assertIsNone(result.returncode)
        self.assertEqual(result.stdout, "partial stdout")
        self.assertEqual(result.stderr, "partial stderr")
        self.assertEqual(result.message, "Lean check timed out")

    def test_generated_and_full_mathlib_timeout_remains_failed(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Std

set_option autoImplicit false

theorem timeout_test : True := by
  sorry
""",
            import_strategy="generated_with_mathlib_fallback",
        )

        self.assertGreaterEqual(len(runner.calls), 2)
        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.TIMEOUT)
        self.assertTrue(result.import_fallback_used)
        self.assertTrue(result.full_mathlib_used)
        self.assertTrue(result.fallback_timeout)
        self.assertEqual(
            result.import_attempts[-1]["status"],
            LeanCheckStatus.TIMEOUT.value,
        )

    def test_nonzero_unclassified_error_is_failed(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem other_error_test : True := by
  sorry
""",
            import_strategy="mathlib",
        )

        self.assertEqual(len(runner.calls), 1)
        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertEqual(result.returncode, 1)

    def test_worker_pass_with_sorry_maps_to_passed_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            log_path = Path(tmp_dir) / "worker.log"
            worker_script = write_fake_worker(
                tmp_dir,
                behavior="""
response = {
    "id": request["id"],
    "status": "PASS_WITH_SORRY",
    "passed": True,
    "stdout": "",
    "stderr": "warning: declaration uses 'sorry'",
    "returncode": 0,
    "candidate_path": None,
    "message": "PASS_WITH_SORRY",
}
print(json.dumps(response), flush=True)
""",
            )
            backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=1.0,
                worker_command=(sys.executable, str(worker_script), str(log_path)),
            )
            try:
                result = backend.check(VALID_THEOREM)
            finally:
                backend.close()

            self.assertTrue(result.passed)
            self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
            self.assertEqual(result.command[:2], (sys.executable, str(worker_script)))
            assert result.sanitized_code is not None
            self.assertIn("set_option autoImplicit false", result.sanitized_code)
            self.assertEqual(read_worker_log(log_path)["count"], 1)

    def test_worker_failure_statuses_map_to_passed_false(self) -> None:
        cases = (
            (LeanCheckStatus.SYNTAX_ERROR, 1),
            (LeanCheckStatus.TIMEOUT, None),
            (LeanCheckStatus.OTHER_ERROR, 2),
        )
        for status, returncode in cases:
            with self.subTest(status=status.value):
                with tempfile.TemporaryDirectory() as tmp_dir:
                    project_dir = Path(tmp_dir) / "project"
                    project_dir.mkdir()
                    write_minimal_lake_project(project_dir)
                    worker_script = write_fake_worker(
                        tmp_dir,
                        behavior=f"""
response = {{
    "id": request["id"],
    "status": {status.value!r},
    "passed": False,
    "stdout": "",
    "stderr": "simulated failure",
    "returncode": {returncode!r},
    "message": {status.value!r},
}}
print(json.dumps(response), flush=True)
""",
                    )
                    backend = JSONLinesLeanWorkerBackend(
                        project_dir=project_dir,
                        timeout_seconds=1.0,
                        worker_command=(sys.executable, str(worker_script)),
                    )
                    try:
                        result = backend.check(VALID_THEOREM)
                    finally:
                        backend.close()

                    self.assertFalse(result.passed)
                    self.assertEqual(result.status, status)

    def test_worker_protocol_rejects_passed_true_for_failing_status(self) -> None:
        result = self.run_single_worker_behavior(
            """
print(json.dumps({
    "id": request["id"],
    "status": "SYNTAX_ERROR",
    "passed": True,
    "stdout": "",
    "stderr": "bad worker",
    "returncode": 1,
}), flush=True)
"""
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertIn("passed=true", result.stderr)

    def test_worker_protocol_rejects_nonzero_pass(self) -> None:
        result = self.run_single_worker_behavior(
            """
print(json.dumps({
    "id": request["id"],
    "status": "PASS_WITH_SORRY",
    "passed": True,
    "stdout": "",
    "stderr": "",
    "returncode": 9,
}), flush=True)
"""
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertIn("nonzero", result.stderr)

    def test_worker_protocol_rejects_pass_status_with_passed_false(self) -> None:
        result = self.run_single_worker_behavior(
            """
print(json.dumps({
    "id": request["id"],
    "status": "PASS_WITH_SORRY",
    "passed": False,
    "stdout": "",
    "stderr": "",
    "returncode": 0,
}), flush=True)
"""
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertIn("passed=false", result.stderr)

    def test_worker_invalid_json_maps_to_other_error(self) -> None:
        result = self.run_single_worker_behavior(
            """
print("not-json", flush=True)
"""
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertIn("invalid JSON", result.message)

    def test_worker_invalid_status_maps_to_other_error(self) -> None:
        result = self.run_single_worker_behavior(
            """
print(json.dumps({
    "id": request["id"],
    "status": "NOT_A_STATUS",
    "passed": False,
}), flush=True)
"""
        )

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertIn("invalid status", result.message)

    def test_worker_crash_maps_to_other_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            worker_script = write_fake_worker(
                tmp_dir,
                behavior="""
sys.exit(7)
""",
            )
            backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=1.0,
                worker_command=(sys.executable, str(worker_script)),
            )
            try:
                result = backend.check(VALID_THEOREM)
            finally:
                backend.close()

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertEqual(result.returncode, 7)

    def test_worker_bad_startup_readiness_maps_to_other_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            worker_script = Path(tmp_dir) / "bad_startup_worker.py"
            worker_script.write_text(
                """\
from __future__ import annotations

import json
import sys

for line in sys.stdin:
    request = json.loads(line)
    print(json.dumps({"id": request.get("id"), "ready": False}), flush=True)
""",
                encoding="utf-8",
            )
            backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=1.0,
                worker_command=(sys.executable, str(worker_script)),
            )
            try:
                result = backend.check(VALID_THEOREM)
            finally:
                backend.close()

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertIn("readiness", result.stderr)

    def test_worker_exit_after_response_maps_to_other_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            worker_script = Path(tmp_dir) / "short_lived_worker.py"
            worker_script.write_text(
                """\
from __future__ import annotations

import json
import sys

for line in sys.stdin:
    request = json.loads(line)
    if request.get("method") == "ping":
        print(json.dumps({"id": request["id"], "ready": True}), flush=True)
        continue
    print(json.dumps({
        "id": request["id"],
        "status": "PASS_WITH_SORRY",
        "passed": True,
        "stdout": "",
        "stderr": "warning: declaration uses 'sorry'",
        "returncode": 0,
    }), flush=True)
    sys.exit(0)
""",
                encoding="utf-8",
            )
            backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=1.0,
                worker_command=(sys.executable, str(worker_script)),
            )
            try:
                result = backend.check(VALID_THEOREM)
            finally:
                backend.close()

        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertIn("exited", result.stderr)

    def test_worker_timeout_kills_and_restarts_worker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            log_path = Path(tmp_dir) / "worker.log"
            worker_script = write_fake_worker(
                tmp_dir,
                behavior="""
if "slow_worker_test" in request["lean_code"]:
    time.sleep(5)
else:
    print(json.dumps({
        "id": request["id"],
        "status": "PASS_WITH_SORRY",
        "passed": True,
        "stdout": "",
        "stderr": "warning: declaration uses 'sorry'",
        "returncode": 0,
    }), flush=True)
""",
            )
            backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=0.1,
                worker_command=(sys.executable, str(worker_script), str(log_path)),
            )
            try:
                timeout_result = backend.check(
                    """\
import Mathlib

set_option autoImplicit false

theorem slow_worker_test : True := by
  sorry
"""
                )
                pass_result = backend.check(VALID_THEOREM)
            finally:
                backend.close()

            self.assertFalse(timeout_result.passed)
            self.assertEqual(timeout_result.status, LeanCheckStatus.TIMEOUT)
            self.assertTrue(pass_result.passed)
            self.assertEqual(pass_result.status, LeanCheckStatus.PASS_WITH_SORRY)
            self.assertEqual(read_worker_log(log_path)["starts"], 2)

    def test_worker_max_checks_recycles_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            log_path = Path(tmp_dir) / "worker.log"
            worker_script = write_fake_worker(
                tmp_dir,
                behavior="""
print(json.dumps({
    "id": request["id"],
    "status": "PASS_WITH_SORRY",
    "passed": True,
    "stdout": "",
    "stderr": "warning: declaration uses 'sorry'",
    "returncode": 0,
}), flush=True)
""",
            )
            backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=1.0,
                worker_command=(sys.executable, str(worker_script), str(log_path)),
                max_checks=1,
            )
            try:
                first = backend.check(VALID_THEOREM)
                second = backend.check(VALID_THEOREM)
            finally:
                backend.close()

            self.assertTrue(first.passed)
            self.assertTrue(second.passed)
            self.assertEqual(read_worker_log(log_path)["starts"], 2)

    def test_worker_sanitizer_rejection_happens_before_worker_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            log_path = Path(tmp_dir) / "worker.log"
            worker_script = write_fake_worker(
                tmp_dir,
                behavior="""
print(json.dumps({
    "id": request["id"],
    "status": "PASS_WITH_SORRY",
    "passed": True,
}), flush=True)
""",
            )
            backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=1.0,
                worker_command=(sys.executable, str(worker_script), str(log_path)),
            )
            try:
                result = backend.check("example : True := by\n  sorry\n")
            finally:
                backend.close()

            self.assertFalse(result.passed)
            self.assertTrue(result.rejected_by_sanitizer)
            self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
            self.assertFalse(log_path.exists())

    def test_worker_receives_sanitized_code_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            log_path = Path(tmp_dir) / "worker.log"
            worker_script = write_fake_worker(
                tmp_dir,
                behavior="""
print(json.dumps({
    "id": request["id"],
    "status": "PASS_WITH_SORRY",
    "passed": True,
    "stdout": request["lean_code"],
    "stderr": "",
    "returncode": 0,
}), flush=True)
""",
            )
            backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=1.0,
                worker_command=(sys.executable, str(worker_script), str(log_path)),
            )
            try:
                result = backend.check("theorem inserts_required_headers : True := by\n  sorry\n")
            finally:
                backend.close()

            self.assertTrue(result.passed)
            self.assertIn("import Mathlib", result.stdout)
            self.assertIn("set_option autoImplicit false", result.stdout)
            self.assertEqual(read_worker_log(log_path)["count"], 1)

    def run_single_worker_behavior(self, behavior: str) -> LeanCheckResult:
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            worker_script = write_fake_worker(tmp_dir, behavior=behavior)
            backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=1.0,
                worker_command=(sys.executable, str(worker_script)),
            )
            try:
                return backend.check(VALID_THEOREM)
            finally:
                backend.close()


def write_fake_worker(tmp_dir: str | Path, *, behavior: str) -> Path:
    script_path = Path(tmp_dir) / "fake_lean_worker.py"
    script_path.write_text(
        f"""\
from __future__ import annotations

import json
from pathlib import Path
import sys
import time

log_path = Path(sys.argv[1]) if len(sys.argv) > 1 else None
if log_path is not None:
    if log_path.exists():
        state = json.loads(log_path.read_text(encoding="utf-8"))
    else:
        state = {{"starts": 0, "count": 0}}
    state["starts"] = state.get("starts", 0) + 1
    log_path.write_text(json.dumps(state), encoding="utf-8")

for line in sys.stdin:
    request = json.loads(line)
    if request.get("method") == "ping":
        print(json.dumps({{"id": request["id"], "ready": True}}), flush=True)
        continue
    if log_path is not None:
        state = json.loads(log_path.read_text(encoding="utf-8"))
        state["count"] = state.get("count", 0) + 1
        state["last_code"] = request.get("lean_code")
        log_path.write_text(json.dumps(state), encoding="utf-8")
{indent_fake_worker_behavior(behavior)}
""",
        encoding="utf-8",
    )
    return script_path


def indent_fake_worker_behavior(behavior: str) -> str:
    lines = behavior.strip("\n").splitlines()
    return "\n".join(f"    {line}" if line else "" for line in lines) + "\n"


def read_worker_log(log_path: Path) -> dict[str, object]:
    return json.loads(log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
