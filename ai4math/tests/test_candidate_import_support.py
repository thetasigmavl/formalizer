from __future__ import annotations

import unittest
from typing import Any

from app.core.pipeline import FormalizationInput, FormalizationPipeline, InMemoryTaskStore
from app.core.repair import RepairPolicy
from app.lean.checker import LeanCheckResult
from app.lean.imports import apply_suggested_imports
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider


class RecordingLeanChecker:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, lean_code: str) -> LeanCheckResult:
        self.calls.append(lean_code)
        return LeanCheckResult(
            status=LeanCheckStatus.PASS_WITH_SORRY,
            passed=True,
            stdout="",
            stderr="warning: declaration uses 'sorry'",
            command=("fake", "lean"),
            timeout_seconds=30.0,
            returncode=0,
            elapsed_seconds=0.01,
            project_dir="/fake/lean/project",
            candidate_path="Candidate.lean",
            sanitized_code=lean_code,
            message=LeanCheckStatus.PASS_WITH_SORRY.value,
        )


def formalizer_response(candidate: dict[str, Any]) -> dict[str, Any]:
    return {"candidates": [candidate]}


class CandidateImportSupportTests(unittest.TestCase):
    def test_pipeline_applies_safe_candidate_imports_before_checker(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem p2c6_init_true : True := by
  sorry
"""
        checker = RecordingLeanChecker()
        provider = MockLLMProvider(
            responses={
                "formalizer": formalizer_response(
                    {
                        "theorem_name": "p2c6_init_true",
                        "lean_code": lean_code,
                        "imports": ["Init"],
                        "formalization_notes": ["Uses only Lean core truth."],
                        "possible_issues": [],
                        "confidence": 0.9,
                    }
                )
            }
        )
        pipeline = FormalizationPipeline(
            store=InMemoryTaskStore(),
            llm_client=LLMClient(provider),
            lean_checker=checker,
            repair_policy=RepairPolicy(enable_repair=False),
        )

        task = pipeline.run(FormalizationInput(problem="True.", max_candidates=1))

        self.assertEqual(len(checker.calls), 1)
        self.assertTrue(checker.calls[0].startswith("import Init\n\n"))
        self.assertNotIn("import Mathlib", checker.calls[0].split("\n\n", 1)[0])
        self.assertEqual(task.candidates[0].imports, ["Init"])
        self.assertEqual(task.candidates[0].lean_code, checker.calls[0])
        self.assertIn("theorem p2c6_init_true", checker.calls[0])
        self.assertIn(":= by\n  sorry", checker.calls[0])

    def test_pipeline_keeps_old_candidates_without_imports_compatible(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem old_schema_candidate : True := by
  sorry
"""
        checker = RecordingLeanChecker()
        provider = MockLLMProvider(
            responses={
                "formalizer": formalizer_response(
                    {
                        "theorem_name": "old_schema_candidate",
                        "lean_code": lean_code,
                        "formalization_notes": [],
                        "possible_issues": [],
                        "confidence": 0.7,
                    }
                )
            }
        )
        pipeline = FormalizationPipeline(
            store=InMemoryTaskStore(),
            llm_client=LLMClient(provider),
            lean_checker=checker,
            repair_policy=RepairPolicy(enable_repair=False),
        )

        task = pipeline.run(FormalizationInput(problem="True.", max_candidates=1))

        self.assertEqual(task.candidates[0].imports, [])
        self.assertEqual(checker.calls, [lean_code])

    def test_pipeline_ignores_unsafe_candidate_import_suggestions(self) -> None:
        lean_code = """\
import Mathlib

set_option autoImplicit false

theorem unsafe_import_suggestion_candidate : True := by
  sorry
"""
        checker = RecordingLeanChecker()
        provider = MockLLMProvider(
            responses={
                "formalizer": formalizer_response(
                    {
                        "theorem_name": "unsafe_import_suggestion_candidate",
                        "lean_code": lean_code,
                        "imports": ['Init"; #eval IO.println "bad"'],
                        "formalization_notes": [],
                        "possible_issues": ["Invalid import suggestion should be ignored."],
                        "confidence": 0.4,
                    }
                )
            }
        )
        pipeline = FormalizationPipeline(
            store=InMemoryTaskStore(),
            llm_client=LLMClient(provider),
            lean_checker=checker,
            repair_policy=RepairPolicy(enable_repair=False),
        )

        task = pipeline.run(FormalizationInput(problem="True.", max_candidates=1))

        self.assertEqual(task.candidates[0].imports, ['Init"; #eval IO.println "bad"'])
        self.assertEqual(checker.calls, [lean_code])

    def test_apply_suggested_imports_does_not_trust_unsafe_existing_imports(self) -> None:
        lean_code = """\
import Std; #eval IO.println "bad"

set_option autoImplicit false

theorem unsafe_existing_import_candidate : True := by
  sorry
"""

        rewritten = apply_suggested_imports(lean_code, ["Init"])

        self.assertEqual(rewritten, lean_code)


if __name__ == "__main__":
    unittest.main()
