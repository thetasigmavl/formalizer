from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Sequence
from unittest.mock import patch

from app.lean.checker import (
    LeanCheckResult,
    LeanChecker,
    SubprocessLeanCheckerBackend,
    create_lean_checker_backend,
)
from app.lean.parser import LeanCheckStatus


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


def write_minimal_lake_project(project_dir: str | Path) -> None:
    path = Path(project_dir)
    (path / "lakefile.toml").write_text('name = "test_project"\n', encoding="utf-8")
    (path / "lean-toolchain").write_text("leanprover/lean4:v4.29.1\n", encoding="utf-8")
    (path / "lake-manifest.json").write_text('{"version": "1.1.0"}\n', encoding="utf-8")


class FakeLeanRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], Path, float]] = []

    def __call__(
        self,
        command: Sequence[str],
        cwd: Path,
        timeout_seconds: float,
    ) -> subprocess.CompletedProcess[str]:
        command_tuple = tuple(command)
        self.calls.append((command_tuple, cwd, timeout_seconds))

        candidate = (cwd / command_tuple[-1]).read_text(encoding="utf-8")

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
    def check_with_fake_runner(self, lean_code: str) -> tuple[LeanCheckResult, FakeLeanRunner]:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            result = LeanChecker(project_dir=project_dir, runner=runner).check(lean_code)
        return result, runner

    def test_default_backend_is_subprocess(self) -> None:
        runner = FakeLeanRunner()
        with tempfile.TemporaryDirectory() as project_dir:
            write_minimal_lake_project(project_dir)
            backend = create_lean_checker_backend(project_dir=project_dir, runner=runner)

        self.assertIsInstance(backend, SubprocessLeanCheckerBackend)
        self.assertEqual(backend.name, "subprocess")

    def test_unknown_backend_fails_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "AI4MATH_LEAN_CHECKER_BACKEND"):
            create_lean_checker_backend("worker", runner=FakeLeanRunner())

    def test_valid_theorem_with_sorry_passes(self) -> None:
        result, runner = self.check_with_fake_runner(VALID_THEOREM)

        self.assertTrue(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertEqual(runner.calls[0][0][:3], ("lake", "env", "lean"))
        self.assertIn("set_option autoImplicit false", result.sanitized_code)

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
"""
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
"""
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
"""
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
"""
        )

        self.assertEqual(len(runner.calls), 1)
        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.TIMEOUT)
        self.assertIsNone(result.returncode)
        self.assertEqual(result.stdout, "partial stdout")
        self.assertEqual(result.stderr, "partial stderr")
        self.assertEqual(result.message, "Lean check timed out")

    def test_nonzero_unclassified_error_is_failed(self) -> None:
        result, runner = self.check_with_fake_runner(
            """\
import Mathlib

set_option autoImplicit false

theorem other_error_test : True := by
  sorry
"""
        )

        self.assertEqual(len(runner.calls), 1)
        self.assertFalse(result.passed)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertEqual(result.returncode, 1)


if __name__ == "__main__":
    unittest.main()
