from __future__ import annotations

from numbers import Number
import tempfile
import unittest
from pathlib import Path
from typing import Any, Mapping

import httpx

from app.core.config import AppSettings
from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.core.repair import RepairPolicy
from app.core.status import TaskStatus
from app.db.models import (
    AcceptedFormalizationModel,
    FormalizationTaskModel,
    LeanCandidateModel,
    ValidationRunModel,
)
from app.db.repositories import InMemoryFormalizationRepository, SqlAlchemyFormalizationRepository
from app.db.session import create_database_engine, create_session_factory, init_db
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.lean.sanitizer import sanitize_lean_candidate, semantic_prelude_allowed_for_intent
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app
from app.probability_examples import (
    POLYA_RANDOM_WALK_PROBLEM,
    fake_true_polya_candidate,
    polya_candidate,
    polya_base_normalizer_response,
    polya_normalizer_response,
)
from tests.test_formalize_api import wait_for_terminal_task


def passing_lean_checker(lean_code: str) -> LeanCheckResult:
    return LeanCheckResult(
        status=LeanCheckStatus.PASS_WITH_SORRY,
        passed=True,
        stdout="",
        stderr="warning: declaration uses 'sorry'",
        command=("lake", "env", "lean", "Candidate.lean"),
        timeout_seconds=30.0,
        returncode=0,
        elapsed_seconds=0.01,
        project_dir="/fake/lean/project",
        candidate_path="Candidate.lean",
        sanitized_code=lean_code,
        message=LeanCheckStatus.PASS_WITH_SORRY.value,
    )


def sanitizer_passing_lean_checker(
    lean_code: str,
    *,
    semantic_ir=None,
    retrieval_metadata=None,
) -> LeanCheckResult:
    sanitized = sanitize_lean_candidate(
        lean_code,
        allow_semantic_prelude=semantic_prelude_allowed_for_intent(semantic_ir),
    )
    return LeanCheckResult(
        status=LeanCheckStatus.PASS_WITH_SORRY,
        passed=True,
        stdout="",
        stderr="warning: declaration uses 'sorry'",
        command=("lake", "env", "lean", "Candidate.lean"),
        timeout_seconds=30.0,
        returncode=0,
        elapsed_seconds=0.01,
        project_dir="/fake/lean/project",
        candidate_path="Candidate.lean",
        sanitized_code=sanitized.code,
        message=LeanCheckStatus.PASS_WITH_SORRY.value,
    )


def failing_lean_checker(lean_code: str) -> LeanCheckResult:
    return LeanCheckResult(
        status=LeanCheckStatus.TYPE_MISMATCH,
        passed=False,
        stdout="",
        stderr="Candidate.lean:5:30: error: type mismatch",
        command=("lake", "env", "lean", "Candidate.lean"),
        timeout_seconds=30.0,
        returncode=1,
        elapsed_seconds=0.01,
        project_dir="/fake/lean/project",
        candidate_path="Candidate.lean",
        sanitized_code=lean_code,
        message=LeanCheckStatus.TYPE_MISMATCH.value,
    )


PASSING_TOPOLOGY_LEAN = """\
import Mathlib.Topology.Defs.Filter
import Mathlib.Topology.Separation.Hausdorff
import Mathlib.Data.Set.Basic
import Mathlib.Logic.Function.Basic

universe u v

set_option autoImplicit false

theorem compact_image_pass {X : Type u} {Y : Type v}
    [TopologicalSpace X] [CompactSpace X] [TopologicalSpace Y] [T2Space Y]
    (f : X -> Y) (hf : Continuous f) :
    IsCompact (Set.range f) := by
  sorry
"""

FAILING_TOPOLOGY_LEAN = """\
import Mathlib.Topology.Compactness.Compact
import Mathlib.Topology.Separation.Basic

set_option autoImplicit false

theorem compact_image_fail {X : Type u} {Y : Type v}
    [TopologicalSpace X] [CompactSpace X] [TopologicalSpace Y] [T2Space Y]
    (f : X -> Y) (hf : Continuous f) :
    IsCompact (Set.range f) := by
  sorry
"""

NAT_EQ_SELF_LEAN = """\
import Std

set_option autoImplicit false

theorem nat_eq_self (n : Nat) : n = n := by
  sorry
"""


def _lean_result_dict(
    *,
    passed: bool,
    status: LeanCheckStatus,
    lean_code: str,
) -> dict[str, object]:
    return {
        "status": status.value,
        "classification": status.value,
        "passed": passed,
        "stdout": "",
        "stderr": "" if passed else "unknown universe level `u`\nUnknown identifier `T2Space`",
        "sanitized_code": lean_code,
    }


class DatabasePersistenceTests(unittest.TestCase):
    def make_repository(
        self,
        tmp_dir: str,
    ) -> tuple[SqlAlchemyFormalizationRepository, object]:
        database_url = f"sqlite:///{Path(tmp_dir) / 'phase4.sqlite3'}"
        engine = create_database_engine(database_url)
        init_db(engine)
        session_factory = create_session_factory(engine)
        return SqlAlchemyFormalizationRepository(session_factory), session_factory

    def make_pipeline(
        self,
        repository: SqlAlchemyFormalizationRepository,
        *,
        lean_checker=passing_lean_checker,
    ) -> FormalizationPipeline:
        return FormalizationPipeline(
            repository=repository,
            llm_client=LLMClient(MockLLMProvider()),
            lean_checker=lean_checker,
            repair_policy=RepairPolicy(enable_repair=False),
        )

    def test_post_formalize_persists_task_candidate_and_lean_result(self) -> None:
        import asyncio

        asyncio.run(self._test_post_formalize_persists_task_candidate_and_lean_result())

    async def _test_post_formalize_persists_task_candidate_and_lean_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            app = create_app(pipeline=pipeline, settings=AppSettings())
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.post(
                    "/formalize",
                    json={
                        "problem": "前 n 个奇数之和等于 n 的平方。",
                        "language_hint": "zh",
                        "domain_hint": "number_theory",
                        "max_candidates": 1,
                    },
                )
                queued_payload = response.json()
                payload = await wait_for_terminal_task(
                    client,
                    queued_payload["task_id"],
                )

            self.assertEqual(response.status_code, 200)

            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, payload["task_id"])
                self.assertIsNotNone(task_row)
                self.assertEqual(task_row.status, TaskStatus.HUMAN_REVIEW.value)
                self.assertIn("natural number n", task_row.canonical_english)
                self.assertEqual(task_row.normalized_intent.domain, "number_theory")
                self.assertEqual(len(task_row.candidates), 1)

                candidate = task_row.candidates[0]
                self.assertEqual(candidate.generated_by, "mock")
                self.assertEqual(candidate.generation_model, "mock-ai4math-llm")
                self.assertTrue(candidate.generation_prompt_hash)
                self.assertEqual(len(candidate.validation_runs), 1)
                self.assertTrue(candidate.validation_runs[0].lean_typecheck_passed)
                self.assertTrue(candidate.validation_runs[0].hard_gates_passed)
                self.assertTrue(candidate.validation_runs[0].hidden_assumption_passed)
                self.assertTrue(candidate.validation_runs[0].roundtrip_passed)
                self.assertTrue(candidate.validation_runs[0].critic_passed)
                self.assertGreaterEqual(candidate.validation_runs[0].normalized_score, 0.88)
                self.assertEqual(candidate.validation_runs[0].verdict, "HIGH_CONFIDENCE")
                self.assertTrue(
                    candidate.validation_runs[0].report["lean_check_result"]["passed"]
                )
                self.assert_timing_trace(task_row.timings)

            self.assert_timing_trace(payload["timings"])

    def test_get_task_works_from_new_repository_and_pipeline_instance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            first_pipeline = self.make_pipeline(repository)
            created = first_pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )

            new_repository, _new_session_factory = self.make_repository(tmp_dir)
            new_pipeline = self.make_pipeline(new_repository)
            fetched = new_pipeline.get_task(created.task_id)

            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertEqual(fetched.task_id, created.task_id)
            self.assertEqual(fetched.status, TaskStatus.HUMAN_REVIEW)
            self.assertEqual(
                fetched.best_candidate.candidate_id,
                created.best_candidate.candidate_id,
            )
            self.assertTrue(fetched.lean_check_result["passed"])
            self.assertEqual(fetched.validation_verdict, "HIGH_CONFIDENCE")
            self.assert_timing_trace(fetched.timings)

    def test_pipeline_does_not_write_accepted_formalizations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)

            pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )

            with session_factory() as session:
                self.assertEqual(session.query(AcceptedFormalizationModel).count(), 0)

    def test_pipeline_persists_stage_status_updates(self) -> None:
        repository = SpyRepository()
        pipeline = FormalizationPipeline(
            repository=repository,
            llm_client=LLMClient(MockLLMProvider()),
            lean_checker=passing_lean_checker,
        )

        pipeline.run(
            FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
        )

        self.assertEqual(
            repository.status_updates,
            [
                TaskStatus.CANONICALIZED.value,
                TaskStatus.NORMALIZED.value,
                TaskStatus.RETRIEVED.value,
                TaskStatus.GENERATED.value,
                TaskStatus.LEAN_CHECKED.value,
                TaskStatus.VALIDATED.value,
                TaskStatus.HUMAN_REVIEW.value,
            ],
        )

    def test_rejected_task_errors_are_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository, lean_checker=failing_lean_checker)

            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )

            self.assertEqual(task.status, TaskStatus.REJECTED)
            self.assertEqual(task.errors[0]["stage"], "lean_check")

            fetched = pipeline.get_task(task.task_id)
            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertEqual(fetched.status, TaskStatus.REJECTED)
            self.assertEqual(fetched.errors[0]["stage"], "lean_check")
            self.assertIn("No generated Lean candidate passed", fetched.errors[0]["message"])
            self.assertFalse(fetched.lean_check_result["passed"])

            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task.task_id)
                self.assertEqual(task_row.errors[0]["stage"], "lean_check")
                candidate_row = session.query(LeanCandidateModel).one()
                validation_row = session.query(ValidationRunModel).one()
                self.assertEqual(candidate_row.id, validation_row.candidate_id)
                self.assertFalse(validation_row.lean_typecheck_passed)
                self.assertFalse(validation_row.hard_gates_passed)
                self.assertEqual(validation_row.verdict, "REJECTED")
                self.assertEqual(
                    validation_row.report["lean_check_result"]["classification"],
                    "TYPE_MISMATCH",
                )

    def test_validation_report_scoring_verdict_overrides_stale_rejected_top_level_verdict(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )
            assert task.best_candidate is not None
            candidate_id = task.best_candidate.candidate_id

            with session_factory() as session:
                candidate_row = session.get(LeanCandidateModel, candidate_id)
                assert candidate_row is not None
                candidate_row.validation_runs.clear()
                session.commit()

            repository.save_validation_run(
                candidate_id,
                {
                    "validation_run_id": "validation-run-consistency",
                    "candidate_id": candidate_id,
                    "lean_typecheck_passed": True,
                    "hard_gates_passed": True,
                    "hidden_assumption_passed": True,
                    "roundtrip_passed": True,
                    "critic_passed": True,
                    "small_test_passed": True,
                    "retrieval_consistency_passed": True,
                    "score": 1.0,
                    "normalized_score": 1.0,
                    "verdict": "REJECTED",
                    "report": {
                        "hard_gates": {"passed": True},
                        "hidden_assumption_check": {"passed": True},
                        "roundtrip": {
                            "verdict": "UNCERTAIN",
                            "confidence": 0.5,
                            "backtranslation": "The identity map on any topological space is continuous.",
                        },
                        "critic": {
                            "verdict": "PASS",
                            "effective_verdict": "PASS",
                            "score": 0.82,
                            "effective_score": 0.82,
                            "reasoning": "The theorem states continuity of the identity map without changing the semantic intent.",
                        },
                        "primary_rejection_reason": None,
                        "issue_taxonomy": [],
                        "scoring": {
                            "score": 1.0,
                            "normalized_score": 1.0,
                            "verdict": "HIGH_CONFIDENCE",
                        },
                    },
                },
            )

            fetched_candidate = repository.get_candidate(candidate_id)
            assert fetched_candidate is not None
            self.assertEqual(fetched_candidate["validation_verdict"], "HIGH_CONFIDENCE")

            fetched_task = repository.get_task(task.task_id)
            assert fetched_task is not None
            self.assertEqual(fetched_task["validation_verdict"], "HIGH_CONFIDENCE")
            self.assertEqual(
                fetched_task["validation_report"]["scoring"]["verdict"],
                "HIGH_CONFIDENCE",
            )

            repository.save_validation_run(
                candidate_id,
                {
                    "validation_run_id": "validation-run-nested-stale-rejected",
                    "candidate_id": candidate_id,
                    "lean_typecheck_passed": True,
                    "hard_gates_passed": True,
                    "hidden_assumption_passed": True,
                    "roundtrip_passed": True,
                    "critic_passed": True,
                    "small_test_passed": True,
                    "retrieval_consistency_passed": True,
                    "score": 1.0,
                    "normalized_score": 1.0,
                    "verdict": None,
                    "report": {
                        "hard_gates": {"passed": True},
                        "hidden_assumption_check": {"passed": True},
                        "primary_rejection_reason": None,
                        "issue_taxonomy": [],
                        "scoring": {
                            "score": 1.0,
                            "normalized_score": 1.0,
                            "verdict": "REJECTED",
                        },
                    },
                },
            )

            fetched_candidate = repository.get_candidate(candidate_id)
            assert fetched_candidate is not None
            self.assertEqual(fetched_candidate["validation_verdict"], "HIGH_CONFIDENCE")
            self.assertEqual(
                fetched_candidate["validation_report"]["scoring"]["verdict"],
                "HIGH_CONFIDENCE",
            )

    def test_task_summary_uses_passing_best_candidate_without_mixing_failed_score(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.create_task(
                FormalizationInput(
                    problem=(
                        "Every continuous function from a compact topological space "
                        "to a Hausdorff topological space has compact image."
                    ),
                    domain_hint="topology",
                ),
                status=TaskStatus.VALIDATED,
            )
            task.canonical_english = task.original_problem
            pipeline.persist_task(task)

            failed_candidate = {
                "candidate_id": "failed-topology-candidate",
                "theorem_name": "compact_image_fail",
                "lean_code": FAILING_TOPOLOGY_LEAN,
                "imports": [
                    "Mathlib.Topology.Compactness.Compact",
                    "Mathlib.Topology.Separation.Basic",
                ],
                "formalization_notes": [],
                "possible_issues": [],
                "confidence": 0.95,
            }
            passed_candidate = {
                "candidate_id": "passed-topology-candidate",
                "theorem_name": "compact_image_pass",
                "lean_code": PASSING_TOPOLOGY_LEAN,
                "imports": [
                    "Mathlib.Topology.Defs.Filter",
                    "Mathlib.Topology.Separation.Hausdorff",
                    "Mathlib.Data.Set.Basic",
                    "Mathlib.Logic.Function.Basic",
                ],
                "formalization_notes": [],
                "possible_issues": [],
                "confidence": 0.9,
            }
            repository.save_lean_candidate(task.task_id, failed_candidate)
            repository.save_lean_candidate(task.task_id, passed_candidate)
            repository.save_validation_run(
                failed_candidate["candidate_id"],
                {
                    "validation_run_id": "failed-topology-run",
                    "candidate_id": failed_candidate["candidate_id"],
                    "lean_typecheck_passed": False,
                    "hard_gates_passed": False,
                    "hidden_assumption_passed": False,
                    "roundtrip_passed": True,
                    "critic_passed": True,
                    "small_test_passed": None,
                    "retrieval_consistency_passed": None,
                    "score": 1.0,
                    "normalized_score": 1.0,
                    "verdict": "HIGH_CONFIDENCE",
                    "report": {
                        "lean_check_result": _lean_result_dict(
                            passed=False,
                            status=LeanCheckStatus.OTHER_ERROR,
                            lean_code=FAILING_TOPOLOGY_LEAN,
                        ),
                        "hard_gates": {
                            "passed": False,
                            "lean_typecheck_passed": False,
                        },
                        "scoring": {
                            "score": 1.0,
                            "normalized_score": 1.0,
                            "verdict": "HIGH_CONFIDENCE",
                        },
                    },
                },
            )
            repository.save_validation_run(
                passed_candidate["candidate_id"],
                {
                    "validation_run_id": "passed-topology-run",
                    "candidate_id": passed_candidate["candidate_id"],
                    "lean_typecheck_passed": True,
                    "hard_gates_passed": True,
                    "hidden_assumption_passed": True,
                    "roundtrip_passed": True,
                    "critic_passed": True,
                    "small_test_passed": None,
                    "retrieval_consistency_passed": None,
                    "score": 1.0,
                    "normalized_score": 1.0,
                    "verdict": "HIGH_CONFIDENCE",
                    "report": {
                        "lean_check_result": _lean_result_dict(
                            passed=True,
                            status=LeanCheckStatus.PASS_WITH_SORRY,
                            lean_code=PASSING_TOPOLOGY_LEAN,
                        ),
                        "hard_gates": {
                            "passed": True,
                            "lean_typecheck_passed": True,
                        },
                        "hidden_assumption_check": {"passed": True},
                        "scoring": {
                            "score": 1.0,
                            "normalized_score": 1.0,
                            "verdict": "HIGH_CONFIDENCE",
                        },
                    },
                },
            )
            repository.update_task(
                task.task_id,
                {
                    "status": TaskStatus.REJECTED.value,
                    "best_candidate_id": failed_candidate["candidate_id"],
                    "errors": [
                        {
                            "stage": "validation",
                            "message": "No generated Lean candidate passed semantic validation",
                            "details": {
                                "best_attempt_candidate_id": failed_candidate["candidate_id"],
                                "best_attempt_validation_score": 1.0,
                                "best_attempt_validation_verdict": "REJECTED",
                            },
                            "retryable": False,
                        }
                    ],
                },
            )

            fetched_task_record = repository.get_task(task.task_id)
            assert fetched_task_record is not None
            self.assertEqual(fetched_task_record["status"], TaskStatus.HUMAN_REVIEW.value)
            self.assertEqual(
                fetched_task_record["best_candidate_id"],
                passed_candidate["candidate_id"],
            )
            self.assertEqual(
                fetched_task_record["lean_check_result"]["classification"],
                LeanCheckStatus.PASS_WITH_SORRY.value,
            )
            self.assertEqual(fetched_task_record["validation_verdict"], "HIGH_CONFIDENCE")
            self.assertEqual(fetched_task_record["validation_score"], 1.0)
            self.assertEqual(fetched_task_record["errors"], [])
            failed_record = next(
                candidate
                for candidate in fetched_task_record["candidates"]
                if candidate["candidate_id"] == failed_candidate["candidate_id"]
            )
            self.assertEqual(failed_record["validation_score"], 0.0)
            self.assertEqual(failed_record["validation_verdict"], "REJECTED")
            self.assertEqual(
                failed_record["validation_report"]["scoring"]["verdict"],
                "REJECTED",
            )
            self.assertEqual(
                failed_record["validation_report"]["scoring"]["normalized_score"],
                0.0,
            )

            fetched_task = pipeline.get_task(task.task_id)
            assert fetched_task is not None
            self.assertEqual(fetched_task.status, TaskStatus.HUMAN_REVIEW)
            self.assertIsNotNone(fetched_task.best_candidate)
            assert fetched_task.best_candidate is not None
            self.assertEqual(
                fetched_task.best_candidate.candidate_id,
                passed_candidate["candidate_id"],
            )
            self.assertEqual(fetched_task.validation_score, 1.0)
            self.assertEqual(fetched_task.validation_verdict, "HIGH_CONFIDENCE")
            self.assertTrue(fetched_task.lean_check_result["passed"])
            self.assertEqual(fetched_task.errors, [])

    def test_stale_rejected_task_does_not_override_later_reviewable_candidate(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.create_task(
                FormalizationInput(
                    problem=(
                        "Every continuous function from a compact topological space "
                        "to a Hausdorff topological space has compact image."
                    ),
                    domain_hint="topology",
                ),
                status=TaskStatus.VALIDATED,
            )
            task.canonical_english = task.original_problem
            pipeline.persist_task(task)

            failed_candidate = {
                "candidate_id": "stale-failed-topology-candidate",
                "theorem_name": "compact_image_fail",
                "lean_code": FAILING_TOPOLOGY_LEAN,
                "imports": ["Mathlib"],
                "formalization_notes": [],
                "possible_issues": [],
                "confidence": 0.95,
            }
            reviewable_candidate = {
                "candidate_id": "later-reviewable-topology-candidate",
                "theorem_name": "compact_image_reviewable",
                "lean_code": PASSING_TOPOLOGY_LEAN,
                "imports": ["Mathlib.Topology.Separation.Hausdorff"],
                "formalization_notes": [],
                "possible_issues": [],
                "confidence": 0.94,
            }
            repository.save_lean_candidate(task.task_id, failed_candidate)
            repository.save_lean_candidate(task.task_id, reviewable_candidate)
            repository.save_validation_run(
                failed_candidate["candidate_id"],
                {
                    "validation_run_id": "stale-failed-topology-run",
                    "candidate_id": failed_candidate["candidate_id"],
                    "lean_typecheck_passed": False,
                    "hard_gates_passed": False,
                    "hidden_assumption_passed": False,
                    "roundtrip_passed": None,
                    "critic_passed": None,
                    "small_test_passed": None,
                    "retrieval_consistency_passed": None,
                    "score": 1.0,
                    "normalized_score": 1.0,
                    "verdict": "HIGH_CONFIDENCE",
                    "report": {
                        "lean_check_result": _lean_result_dict(
                            passed=False,
                            status=LeanCheckStatus.OTHER_ERROR,
                            lean_code=FAILING_TOPOLOGY_LEAN,
                        ),
                        "hard_gates": {
                            "passed": False,
                            "lean_typecheck_passed": False,
                        },
                        "hidden_assumption_check": {"passed": False},
                        "scoring": {
                            "score": 1.0,
                            "normalized_score": 1.0,
                            "verdict": "HIGH_CONFIDENCE",
                        },
                    },
                },
            )
            repository.save_validation_run(
                reviewable_candidate["candidate_id"],
                {
                    "validation_run_id": "later-reviewable-topology-run",
                    "candidate_id": reviewable_candidate["candidate_id"],
                    "lean_typecheck_passed": True,
                    "hard_gates_passed": True,
                    "hidden_assumption_passed": True,
                    "roundtrip_passed": False,
                    "critic_passed": True,
                    "small_test_passed": None,
                    "retrieval_consistency_passed": None,
                    "score": 0.75,
                    "normalized_score": 0.75,
                    "verdict": "HUMAN_REVIEW",
                    "report": {
                        "lean_check_result": _lean_result_dict(
                            passed=True,
                            status=LeanCheckStatus.PASS_WITH_SORRY,
                            lean_code=PASSING_TOPOLOGY_LEAN,
                        ),
                        "hard_gates": {
                            "passed": True,
                            "lean_typecheck_passed": True,
                        },
                        "hidden_assumption_check": {"passed": True},
                        "primary_rejection_reason": None,
                        "issue_taxonomy": [],
                        "policy_calibration": {
                            "hard_reject": False,
                            "soft_warning_review_floor": True,
                            "blocking_semantic_drift": False,
                        },
                        "scoring": {
                            "score": 0.75,
                            "normalized_score": 0.75,
                            "raw_score": 0.54,
                            "raw_normalized_score": 0.54,
                            "verdict": "HUMAN_REVIEW",
                        },
                    },
                },
            )
            repository.update_task(
                task.task_id,
                {
                    "status": TaskStatus.REJECTED.value,
                    "best_candidate_id": failed_candidate["candidate_id"],
                    "errors": [
                        {
                            "stage": "validation",
                            "message": "No generated Lean candidate passed semantic validation",
                            "details": {
                                "best_attempt_candidate_id": failed_candidate["candidate_id"],
                                "best_attempt_validation_score": 0.0,
                                "best_attempt_validation_verdict": "REJECTED",
                            },
                            "retryable": False,
                        }
                    ],
                },
            )

            fetched_task_record = repository.get_task(task.task_id)
            assert fetched_task_record is not None
            self.assertEqual(fetched_task_record["status"], TaskStatus.HUMAN_REVIEW.value)
            self.assertEqual(
                fetched_task_record["best_candidate_id"],
                reviewable_candidate["candidate_id"],
            )
            self.assertEqual(fetched_task_record["validation_verdict"], "HUMAN_REVIEW")
            self.assertEqual(fetched_task_record["validation_score"], 0.75)
            self.assertEqual(fetched_task_record["errors"], [])

            fetched_candidate = repository.get_candidate(reviewable_candidate["candidate_id"])
            assert fetched_candidate is not None
            self.assertEqual(
                fetched_task_record["best_candidate_id"],
                fetched_candidate["candidate_id"],
            )
            self.assertEqual(fetched_candidate["validation_verdict"], "HUMAN_REVIEW")
            self.assertEqual(fetched_candidate["validation_score"], 0.75)
            self.assertEqual(
                fetched_task_record["validation_verdict"],
                fetched_candidate["validation_verdict"],
            )
            self.assertEqual(
                fetched_task_record["validation_score"],
                fetched_candidate["validation_score"],
            )
            self.assertEqual(
                fetched_task_record["lean_check_result"]["classification"],
                fetched_candidate["lean_check_result"]["classification"],
            )
            self.assertEqual(
                fetched_candidate["validation_report"]["scoring"]["verdict"],
                "HUMAN_REVIEW",
            )

    def test_validation_roundtrip_preserves_reviewable_verdict_and_score(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )
            assert task.best_candidate is not None
            candidate_id = task.best_candidate.candidate_id

            fetched_candidate = repository.get_candidate(candidate_id)
            fetched_task = repository.get_task(task.task_id)
            assert fetched_candidate is not None
            assert fetched_task is not None

            self.assertEqual(fetched_candidate["validation_verdict"], "HIGH_CONFIDENCE")
            self.assertGreaterEqual(fetched_candidate["validation_score"], 0.88)
            self.assertEqual(fetched_task["validation_verdict"], fetched_candidate["validation_verdict"])
            self.assertEqual(fetched_task["validation_score"], fetched_candidate["validation_score"])
            self.assertEqual(fetched_task["best_candidate_id"], candidate_id)
            self.assertEqual(task.to_dict()["best_candidate_id"], candidate_id)
            self.assertNotIn("No generated Lean candidate passed semantic validation", str(fetched_task.get("errors") or []))

            with session_factory() as session:
                task_row = session.get(FormalizationTaskModel, task.task_id)
                candidate_row = session.get(LeanCandidateModel, candidate_id)
                assert task_row is not None
                assert candidate_row is not None
                self.assertEqual(task_row.best_candidate_id, candidate_id)
                self.assertEqual(candidate_row.validation_runs[-1].verdict, "HIGH_CONFIDENCE")
                self.assertGreaterEqual(candidate_row.validation_runs[-1].normalized_score, 0.88)

    def test_candidate_summary_uses_latest_validation_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(problem="For every natural number n, n is equal to itself.")
            )
            assert task.best_candidate is not None
            candidate_id = task.best_candidate.candidate_id
            repository.save_validation_run(
                candidate_id,
                {
                    "validation_run_id": "latest-reviewable",
                    "candidate_id": candidate_id,
                    "lean_typecheck_passed": True,
                    "hard_gates_passed": True,
                    "hidden_assumption_passed": True,
                    "roundtrip_passed": True,
                    "critic_passed": True,
                    "small_test_passed": None,
                    "retrieval_consistency_passed": None,
                    "score": 0.54,
                    "normalized_score": 0.54,
                    "verdict": "REJECTED",
                    "report": {
                        "lean_check_result": _lean_result_dict(
                            passed=True,
                            status=LeanCheckStatus.PASS_WITH_SORRY,
                            lean_code=NAT_EQ_SELF_LEAN,
                        ),
                        "hard_gates": {"passed": True, "lean_typecheck_passed": True},
                        "hidden_assumption_check": {"passed": True},
                        "roundtrip": {"verdict": "PASS", "confidence": 0.99},
                        "critic": {"effective_verdict": "PASS", "effective_score": 0.99},
                        "policy_calibration": {
                            "hard_reject": False,
                            "blocking_semantic_drift": False,
                            "soft_warning_review_floor": False,
                        },
                        "issue_taxonomy": [],
                        "scoring": {"score": 0.54, "normalized_score": 0.54, "verdict": "REJECTED"},
                    },
                },
            )

            fetched_candidate = repository.get_candidate(candidate_id)
            fetched_task = repository.get_task(task.task_id)
            assert fetched_candidate is not None
            assert fetched_task is not None
            self.assertEqual(fetched_candidate["validation_verdict"], "HIGH_CONFIDENCE")
            self.assertEqual(fetched_task["validation_verdict"], "HIGH_CONFIDENCE")
            self.assertGreaterEqual(fetched_candidate["validation_score"], 0.88)
            self.assertGreaterEqual(fetched_task["validation_score"], 0.88)

    def test_stale_generated_candidate_error_is_cleared_for_reviewable_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )
            fetched_task = repository.get_task(task.task_id)
            assert fetched_task is not None
            self.assertNotIn("No generated Lean candidate passed semantic validation", str(fetched_task.get("errors") or []))

    def test_polya_reviewable_task_and_candidate_summaries_agree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = FormalizationPipeline(
                repository=repository,
                llm_client=LLMClient(MockLLMProvider(responses=_polya_responses())),
                lean_checker=sanitizer_passing_lean_checker,
                repair_policy=RepairPolicy(enable_repair=False),
            )
            task = pipeline.run(
                FormalizationInput(
                    problem=POLYA_RANDOM_WALK_PROBLEM,
                    language_hint="en",
                    domain_hint="probability",
                    max_candidates=1,
                )
            )

            self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
            self.assertIsNotNone(task.best_candidate)
            assert task.best_candidate is not None
            fetched_task = repository.get_task(task.task_id)
            assert fetched_task is not None
            fetched_candidate = repository.get_candidate(task.best_candidate.candidate_id)
            assert fetched_candidate is not None

            self.assertEqual(fetched_task["status"], TaskStatus.HUMAN_REVIEW.value)
            self.assertEqual(
                fetched_task["best_candidate_id"],
                fetched_candidate["candidate_id"],
            )
            self.assertEqual(fetched_task["validation_verdict"], "HUMAN_REVIEW")
            self.assertGreaterEqual(fetched_task["validation_score"], 0.75)
            self.assertEqual(fetched_candidate["validation_verdict"], "HUMAN_REVIEW")
            self.assertEqual(
                fetched_task["validation_verdict"],
                fetched_candidate["validation_verdict"],
            )
            self.assertEqual(
                fetched_task["lean_check_result"]["classification"],
                LeanCheckStatus.PASS_WITH_SORRY.value,
            )
            self.assertEqual(
                fetched_candidate["lean_check_result"]["classification"],
                LeanCheckStatus.PASS_WITH_SORRY.value,
            )
            self.assertNotIn(
                "No generated Lean candidate passed semantic validation",
                str(fetched_task.get("errors") or []),
            )

    def test_repository_summary_normalizes_alias_fields_and_clears_stale_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(
                    problem="The sum of the first n odd numbers is n squared.",
                    language_hint="en",
                    domain_hint="number_theory",
                    max_candidates=1,
                )
            )
            assert task.best_candidate is not None
            candidate_id = task.best_candidate.candidate_id

            repository.save_validation_run(
                candidate_id,
                {
                    "validation_run_id": "production-alias-reviewable-run",
                    "candidate_id": candidate_id,
                    "score": 0.54,
                    "normalized_score": 0.54,
                    "verdict": "REJECTED",
                    "report": {
                        "lean_check_result": _lean_result_dict(
                            passed=True,
                            status=LeanCheckStatus.PASS_WITH_SORRY,
                            lean_code=NAT_EQ_SELF_LEAN,
                        ),
                        "hard_gates": {
                            "passed": True,
                            "lean_typecheck_passed": True,
                        },
                        "hidden_assumption_check": {"passed": True},
                        "roundtrip": {
                            "status": "UNCERTAIN",
                            "confidence": 0.62,
                        },
                        "critic": {
                            "label": "PASS",
                            "score": 0.94,
                            "confidence": 0.93,
                            "issues": [],
                        },
                        "policy_calibration": {
                            "hard_reject": False,
                            "blocking_semantic_drift": False,
                        },
                        "issue_taxonomy": [
                            {
                                "category": "import_strategy",
                                "severity": "warning",
                                "message": "Equivalent import strategy.",
                            }
                        ],
                        "scoring": {
                            "score": 0.54,
                            "normalized_score": 0.54,
                            "verdict": "REJECTED",
                        },
                    },
                    "confidence": 0.97,
                },
            )
            repository.update_task(
                task.task_id,
                {
                    "status": TaskStatus.REJECTED.value,
                    "best_candidate_id": "stale-nonexistent-candidate",
                    "validation_score": 0.54,
                    "validation_verdict": "REJECTED",
                    "errors": [
                        {
                            "stage": "validation",
                            "message": "No generated Lean candidate passed semantic validation",
                            "details": {
                                "best_attempt_candidate_id": candidate_id,
                                "best_attempt_validation_score": 0.54,
                                "best_attempt_validation_verdict": "REJECTED",
                            },
                            "retryable": False,
                        }
                    ],
                },
            )

            fetched_task = repository.get_task(task.task_id)
            fetched_candidate = repository.get_candidate(candidate_id)
            assert fetched_task is not None
            assert fetched_candidate is not None

            self.assertEqual(fetched_task["status"], TaskStatus.HUMAN_REVIEW.value)
            self.assertEqual(fetched_task["best_candidate_id"], candidate_id)
            self.assertEqual(fetched_task["validation_verdict"], "HUMAN_REVIEW")
            self.assertGreaterEqual(fetched_task["validation_score"], 0.75)
            self.assertEqual(
                fetched_task["validation_verdict"],
                fetched_candidate["validation_verdict"],
            )
            self.assertEqual(
                fetched_task["validation_score"],
                fetched_candidate["validation_score"],
            )
            self.assertEqual(
                fetched_task["lean_check_result"]["classification"],
                LeanCheckStatus.PASS_WITH_SORRY.value,
            )
            self.assertEqual(
                fetched_task["validation_report"]["scoring"]["verdict"],
                "HUMAN_REVIEW",
            )
            self.assertNotIn(
                "No generated Lean candidate passed semantic validation",
                str(fetched_task.get("errors") or []),
            )

    def test_sqlite_task_round_trips_timing_trace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = self.make_repository(tmp_dir)
            pipeline = self.make_pipeline(repository)
            task = pipeline.run(
                FormalizationInput(problem="The sum of the first n odd numbers is n squared.")
            )

            fetched_record = repository.get_task(task.task_id)
            self.assertIsNotNone(fetched_record)
            assert fetched_record is not None
            self.assert_timing_trace(fetched_record["timings"])

            fetched_task = pipeline.get_task(task.task_id)
            self.assertIsNotNone(fetched_task)
            assert fetched_task is not None
            self.assert_timing_trace(fetched_task.timings)

    def test_init_db_adds_timings_column_to_existing_sqlite_task_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            engine = create_database_engine(
                f"sqlite:///{Path(tmp_dir) / 'old-schema.sqlite3'}"
            )
            with engine.begin() as connection:
                connection.exec_driver_sql(
                    """
                    CREATE TABLE formalization_tasks (
                        id VARCHAR(36) PRIMARY KEY,
                        original_problem TEXT NOT NULL,
                        status VARCHAR(64) NOT NULL
                    )
                    """
                )

            init_db(engine)

            with engine.connect() as connection:
                columns = {
                    row[1]
                    for row in connection.exec_driver_sql(
                        "PRAGMA table_info(formalization_tasks)"
                    ).fetchall()
                }
            self.assertIn("timings", columns)

    def assert_timing_trace(self, timings: Mapping[str, Any]) -> None:
        self.assertIsInstance(timings.get("total_ms"), Number)
        self.assertGreaterEqual(timings["total_ms"], 0)
        stages = timings.get("stages")
        self.assertIsInstance(stages, list)
        self.assertEqual(
            [stage.get("name") for stage in stages],
            [
                "canonicalize",
                "normalize",
                "retrieval",
                "formalize",
                "lean_check",
                "validation",
                "persistence",
            ],
        )
        for stage in stages:
            self.assertIsInstance(stage.get("duration_ms"), Number)
            self.assertGreaterEqual(stage["duration_ms"], 0)


def _polya_responses() -> dict[str, object]:
    return {
        "canonicalizer": {
            "language": "en",
            "canonical_english": POLYA_RANDOM_WALK_PROBLEM,
            "ambiguities": ["Local Mathlib random-walk APIs are not canonical."],
            "confidence": 0.86,
        },
        "normalizer": polya_base_normalizer_response(),
        "normalizer_probability": polya_normalizer_response(),
        "formalizer": {"candidates": [polya_candidate()]},
        "backtranslator": {
            "natural_language": (
                "For a simple symmetric random walk on the integer lattice Z^d, "
                "recurrence means almost surely infinitely many returns to the "
                "origin, and this holds if and only if d = 1 or d = 2."
            ),
            "variables": ["d", "W"],
            "assumptions": [
                "W is a simple symmetric random walk on Z^d",
                "W starts at the origin almost surely",
            ],
            "claim": "W is recurrent iff d = 1 or d = 2",
            "ambiguities": [
                "missing_api: random-walk transition law is represented by a semantic prelude"
            ],
            "confidence": 0.82,
        },
        "critic": {
            "label": "PASS",
            "score": 0.74,
            "issues": [
                "missing_api: local Mathlib lacks a canonical random-walk API; human review required"
            ],
            "reasoning": (
                "The Lean statement preserves the probability space, process on "
                "Z^d, recurrence as infinitely many returns, and the d = 1 or "
                "d = 2 classification."
            ),
            "confidence": 0.8,
        },
    }


class SpyRepository(InMemoryFormalizationRepository):
    def __init__(self) -> None:
        super().__init__()
        self.status_updates: list[str] = []

    def update_task(self, task_id: str, updates: Mapping[str, Any]) -> None:
        if "status" in updates:
            self.status_updates.append(str(updates["status"]))
        super().update_task(task_id, updates)


if __name__ == "__main__":
    unittest.main()
