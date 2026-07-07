from __future__ import annotations

import unittest
from typing import Any, Mapping

from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.core.repair import RepairPolicy, build_repair_decision, build_repair_error_report
from app.core.status import TaskStatus
from app.db.repositories import InMemoryFormalizationRepository
from app.lean.checker import LeanCheckResult
from app.lean.parser import LeanCheckStatus
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from app.validation.service import SemanticValidationInput, SemanticValidationResult


BAD_LEAN = (
    "import Mathlib\n\n"
    "set_option autoImplicit false\n\n"
    "theorem bad_initial (n : Nat) : n = n := by\n"
    "  sorry"
)
REPAIRED_LEAN = (
    "import Mathlib\n\n"
    "set_option autoImplicit false\n\n"
    "theorem repaired_candidate (n : Nat) : n = n + 0 := by\n"
    "  sorry"
)
WORSE_REPAIR_LEAN = (
    "import Mathlib\n\n"
    "set_option autoImplicit false\n\n"
    "theorem worse_repair (n : Nat) : n + 0 = n := by\n"
    "  sorry"
)


def _candidate_response(
    *,
    theorem_name: str,
    lean_code: str,
    confidence: float = 0.8,
) -> dict[str, Any]:
    return {
        "theorem_name": theorem_name,
        "lean_code": lean_code,
        "imports": ["Mathlib"],
        "formalization_notes": [],
        "possible_issues": [],
        "confidence": confidence,
    }


def _provider(
    *,
    formalizer_candidates: list[dict[str, Any]] | None = None,
    repair_candidates: list[dict[str, Any]] | None = None,
    repair_response: Any | None = None,
) -> MockLLMProvider:
    responses: dict[str, Any] = {}
    if formalizer_candidates is not None:
        responses["formalizer"] = {"candidates": formalizer_candidates}
    if repair_response is not None:
        responses["repair"] = repair_response
    elif repair_candidates is not None:
        responses["repair"] = {
            "candidates": repair_candidates,
            "repair_notes": ["Preserved theorem intent."],
            "unresolved_issues": [],
            "confidence": 0.82,
        }
    return MockLLMProvider(responses=responses)


def _llm_client(provider: MockLLMProvider) -> LLMClient:
    return LLMClient(provider, bad_response_retries=0, provider_retries=0)


def _lean_result(
    lean_code: str,
    *,
    status: LeanCheckStatus,
    passed: bool,
    stderr: str = "",
) -> LeanCheckResult:
    return LeanCheckResult(
        status=status,
        passed=passed,
        stdout="",
        stderr=stderr,
        command=("lake", "env", "lean", "Candidate.lean"),
        timeout_seconds=30.0,
        returncode=0 if passed else 1,
        elapsed_seconds=0.01,
        project_dir="/fake/lean/project",
        candidate_path="Candidate.lean",
        sanitized_code=lean_code,
        message=status.value,
    )


class MappingLeanChecker:
    def __init__(self, statuses: Mapping[str, LeanCheckStatus]) -> None:
        self.statuses = {key.strip(): value for key, value in statuses.items()}
        self.calls: list[str] = []

    def __call__(self, lean_code: str) -> LeanCheckResult:
        normalized_code = lean_code.strip()
        self.calls.append(normalized_code)
        status = self.statuses.get(normalized_code, LeanCheckStatus.PASS_WITH_SORRY)
        return _lean_result(
            lean_code,
            status=status,
            passed=status == LeanCheckStatus.PASS_WITH_SORRY,
            stderr="" if status == LeanCheckStatus.PASS_WITH_SORRY else f"{status.value} failed",
        )


class FakeSemanticValidator:
    def __init__(
        self,
        specs: Mapping[str, tuple[str, float, list[str]]],
    ) -> None:
        self.specs = {key.strip(): value for key, value in specs.items()}
        self.calls: list[str] = []

    def validate(
        self,
        request: SemanticValidationInput,
        *,
        llm_cache: dict[str, Any] | None = None,
    ) -> SemanticValidationResult:
        normalized_code = request.lean_code.strip()
        self.calls.append(normalized_code)
        verdict, score, categories = self.specs.get(
            normalized_code,
            ("HIGH_CONFIDENCE", 0.95, []),
        )
        lean_passed = bool(request.lean_check_result and request.lean_check_result.get("passed"))
        report = {
            "phase": "semantic_validation",
            "hard_gates": {
                "passed": lean_passed,
                "lean_typecheck_passed": lean_passed,
                "issues": [] if lean_passed else [{"gate": "lean_typecheck"}],
            },
            "lean_check_result": dict(request.lean_check_result or {}),
            "issue_taxonomy": [
                {"category": category, "severity": "medium", "message": category}
                for category in categories
            ],
            "detected_drifts": [],
            "review_summary": "fake validation",
        }
        if categories:
            report["primary_rejection_reason"] = {
                "category": categories[0],
                "severity": "medium",
                "message": categories[0],
            }
        return SemanticValidationResult(
            candidate_id=request.candidate_id,
            hard_gates_passed=lean_passed,
            hidden_assumption_passed=lean_passed,
            roundtrip_passed=None,
            critic_passed=None,
            retrieval_consistency_passed=None,
            small_test_passed=None,
            score=score,
            normalized_score=score,
            verdict=verdict,
            report=report,
        )


def _pipeline(
    *,
    provider: MockLLMProvider,
    lean_checker: MappingLeanChecker,
    validator: FakeSemanticValidator,
    policy: RepairPolicy | None = None,
) -> FormalizationPipeline:
    return FormalizationPipeline(
        store=InMemoryFormalizationRepository(),
        llm_client=_llm_client(provider),
        lean_checker=lean_checker,
        validator=validator,
        repair_policy=policy or RepairPolicy(),
    )


def _run_pipeline(
    *,
    provider: MockLLMProvider,
    lean_checker: MappingLeanChecker,
    validator: FakeSemanticValidator,
    policy: RepairPolicy | None = None,
) -> Any:
    pipeline = _pipeline(
        provider=provider,
        lean_checker=lean_checker,
        validator=validator,
        policy=policy,
    )
    return pipeline.run(FormalizationInput(problem="For every n, n equals itself."))


def _repair_call_count(provider: MockLLMProvider) -> int:
    return sum(1 for call in provider.calls if call.prompt_name == "repair")


class RepairRerankTests(unittest.TestCase):
    def test_successful_first_pass_does_not_call_repair(self) -> None:
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="good_initial", lean_code=BAD_LEAN)
            ]
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=MappingLeanChecker({BAD_LEAN: LeanCheckStatus.PASS_WITH_SORRY}),
            validator=FakeSemanticValidator({BAD_LEAN: ("HIGH_CONFIDENCE", 0.94, [])}),
        )

        self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
        self.assertEqual(_repair_call_count(provider), 0)
        self.assertEqual(len(task.candidates), 1)

    def test_lean_syntax_failure_triggers_one_repair_round(self) -> None:
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="bad_initial", lean_code=BAD_LEAN)
            ],
            repair_candidates=[
                _candidate_response(theorem_name="repaired_candidate", lean_code=REPAIRED_LEAN)
            ],
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=MappingLeanChecker(
                {
                    BAD_LEAN: LeanCheckStatus.SYNTAX_ERROR,
                    REPAIRED_LEAN: LeanCheckStatus.PASS_WITH_SORRY,
                }
            ),
            validator=FakeSemanticValidator(
                {
                    BAD_LEAN: ("REJECTED", 0.0, ["lean_typecheck"]),
                    REPAIRED_LEAN: ("HIGH_CONFIDENCE", 0.96, []),
                }
            ),
        )

        self.assertEqual(_repair_call_count(provider), 1)
        self.assertEqual(len(task.candidates), 2)
        self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
        self.assertIsNotNone(task.best_candidate)
        self.assertEqual(task.best_candidate.theorem_name, "repaired_candidate")
        self.assertTrue(task.best_candidate.passed_lean)
        self.assertEqual(task.best_candidate.validation_verdict, "HIGH_CONFIDENCE")
        self.assertEqual(task.best_candidate.generated_by, "mock:repair")

    def test_lean_timeout_does_not_trigger_repair(self) -> None:
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="timeout_initial", lean_code=BAD_LEAN)
            ],
            repair_candidates=[
                _candidate_response(theorem_name="repaired_candidate", lean_code=REPAIRED_LEAN)
            ],
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=MappingLeanChecker({BAD_LEAN: LeanCheckStatus.TIMEOUT}),
            validator=FakeSemanticValidator({BAD_LEAN: ("REJECTED", 0.0, ["lean_typecheck"])}),
        )

        self.assertEqual(_repair_call_count(provider), 0)
        self.assertEqual(task.status, TaskStatus.REJECTED)
        self.assertIsNone(task.best_candidate)

    def test_upstream_provider_error_does_not_trigger_repair(self) -> None:
        provider = MockLLMProvider(
            responses={
                "formalizer": lambda _name, _prompt: (_ for _ in ()).throw(
                    TimeoutError("provider timed out")
                )
            }
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=MappingLeanChecker({}),
            validator=FakeSemanticValidator({}),
        )

        self.assertEqual(task.status, TaskStatus.REJECTED)
        self.assertEqual(_repair_call_count(provider), 0)
        self.assertTrue(any(error.get("stage") == "formalize" for error in task.errors))

    def test_low_validation_score_in_repairable_range_triggers_repair(self) -> None:
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="wrong_domain", lean_code=BAD_LEAN)
            ],
            repair_candidates=[
                _candidate_response(theorem_name="repaired_candidate", lean_code=REPAIRED_LEAN)
            ],
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=MappingLeanChecker(
                {
                    BAD_LEAN: LeanCheckStatus.PASS_WITH_SORRY,
                    REPAIRED_LEAN: LeanCheckStatus.PASS_WITH_SORRY,
                }
            ),
            validator=FakeSemanticValidator(
                {
                    BAD_LEAN: ("NEEDS_REPAIR", 0.62, ["wrong_domain"]),
                    REPAIRED_LEAN: ("HIGH_CONFIDENCE", 0.93, []),
                }
            ),
        )

        self.assertEqual(_repair_call_count(provider), 1)
        self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
        self.assertEqual(task.best_candidate.theorem_name, "repaired_candidate")

    def test_extremely_low_semantic_mismatch_triggers_repair_when_hard_gates_pass(self) -> None:
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="wrong_family", lean_code=BAD_LEAN)
            ],
            repair_candidates=[
                _candidate_response(theorem_name="repaired_candidate", lean_code=REPAIRED_LEAN)
            ],
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=MappingLeanChecker(
                {
                    BAD_LEAN: LeanCheckStatus.PASS_WITH_SORRY,
                    REPAIRED_LEAN: LeanCheckStatus.PASS_WITH_SORRY,
                }
            ),
            validator=FakeSemanticValidator(
                {
                    BAD_LEAN: ("REJECTED", 0.0, ["wrong_conclusion"]),
                    REPAIRED_LEAN: ("HIGH_CONFIDENCE", 0.93, []),
                }
            ),
        )

        self.assertEqual(_repair_call_count(provider), 1)
        self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
        self.assertIsNotNone(task.best_candidate)
        self.assertEqual(task.best_candidate.theorem_name, "repaired_candidate")

    def test_fake_predicate_semantic_rejection_does_not_trigger_repair(self) -> None:
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="fake_predicate", lean_code=BAD_LEAN)
            ],
            repair_candidates=[
                _candidate_response(theorem_name="repaired_candidate", lean_code=REPAIRED_LEAN)
            ],
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=MappingLeanChecker({BAD_LEAN: LeanCheckStatus.PASS_WITH_SORRY}),
            validator=FakeSemanticValidator(
                {
                    BAD_LEAN: (
                        "REJECTED",
                        0.0,
                        [
                            "fake_uninterpreted_predicate",
                            "erased_core_mathematical_content",
                        ],
                    )
                }
            ),
        )

        self.assertEqual(_repair_call_count(provider), 0)
        self.assertEqual(task.status, TaskStatus.REJECTED)
        self.assertIsNone(task.best_candidate)

    def test_good_human_review_or_high_confidence_does_not_trigger_repair(self) -> None:
        high = _stub_candidate(verdict="HIGH_CONFIDENCE", score=0.91)
        human = _stub_candidate(verdict="HUMAN_REVIEW", score=0.86)

        self.assertFalse(build_repair_decision(candidates=[high]).should_repair)
        self.assertFalse(build_repair_decision(candidates=[human]).should_repair)

    def test_repair_candidates_are_limited_and_rechecked(self) -> None:
        repair_candidates = [
            _candidate_response(theorem_name="repair_one", lean_code=REPAIRED_LEAN),
            _candidate_response(theorem_name="repair_two", lean_code=WORSE_REPAIR_LEAN),
            _candidate_response(
                theorem_name="repair_three",
                lean_code=REPAIRED_LEAN.replace("repaired_candidate", "repair_three"),
            ),
        ]
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="bad_initial", lean_code=BAD_LEAN)
            ],
            repair_candidates=repair_candidates,
        )
        lean_checker = MappingLeanChecker(
            {
                BAD_LEAN: LeanCheckStatus.TYPE_MISMATCH,
                REPAIRED_LEAN: LeanCheckStatus.PASS_WITH_SORRY,
                WORSE_REPAIR_LEAN: LeanCheckStatus.PASS_WITH_SORRY,
            }
        )
        validator = FakeSemanticValidator(
            {
                BAD_LEAN: ("REJECTED", 0.0, ["lean_typecheck"]),
                REPAIRED_LEAN: ("HIGH_CONFIDENCE", 0.94, []),
                WORSE_REPAIR_LEAN: ("HUMAN_REVIEW", 0.82, []),
            }
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=lean_checker,
            validator=validator,
            policy=RepairPolicy(max_repair_candidates=2),
        )

        self.assertEqual(_repair_call_count(provider), 1)
        self.assertEqual(len(task.candidates), 3)
        self.assertEqual(len(lean_checker.calls), 3)
        self.assertIn(REPAIRED_LEAN, validator.calls)
        self.assertIn(WORSE_REPAIR_LEAN, validator.calls)
        self.assertEqual(task.best_candidate.theorem_name, "repair_one")

    def test_repair_skips_duplicate_fingerprint_candidates(self) -> None:
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="bad_initial", lean_code=BAD_LEAN)
            ],
            repair_candidates=[
                _candidate_response(theorem_name="duplicate_initial", lean_code=BAD_LEAN),
                _candidate_response(theorem_name="fresh_repair", lean_code=REPAIRED_LEAN),
            ],
        )
        lean_checker = MappingLeanChecker(
            {
                BAD_LEAN: LeanCheckStatus.TYPE_MISMATCH,
                REPAIRED_LEAN: LeanCheckStatus.PASS_WITH_SORRY,
            }
        )
        validator = FakeSemanticValidator(
            {
                BAD_LEAN: ("REJECTED", 0.0, ["lean_typecheck"]),
                REPAIRED_LEAN: ("HIGH_CONFIDENCE", 0.95, []),
            }
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=lean_checker,
            validator=validator,
        )

        self.assertEqual(_repair_call_count(provider), 1)
        self.assertEqual(len(task.candidates), 2)
        self.assertEqual(len({candidate.lean_code.strip() for candidate in task.candidates}), 2)
        self.assertEqual(task.best_candidate.theorem_name, "fresh_repair")
        self.assertEqual(
            [candidate.theorem_name for candidate in task.candidates],
            ["bad_initial", "fresh_repair"],
        )
        self.assertEqual(len(lean_checker.calls), 2)
        self.assertEqual(
            [code.strip() for code in validator.calls],
            [BAD_LEAN.strip(), REPAIRED_LEAN.strip()],
        )

    def test_no_op_semantic_repair_is_visible_in_timing_metadata(self) -> None:
        duplicate_with_new_name = BAD_LEAN.replace("bad_initial", "renamed_duplicate")
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="bad_initial", lean_code=BAD_LEAN)
            ],
            repair_candidates=[
                _candidate_response(
                    theorem_name="renamed_duplicate",
                    lean_code=duplicate_with_new_name,
                )
            ],
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=MappingLeanChecker({BAD_LEAN: LeanCheckStatus.PASS_WITH_SORRY}),
            validator=FakeSemanticValidator(
                {BAD_LEAN: ("REJECTED", 0.0, ["wrong_conclusion"])}
            ),
        )

        self.assertEqual(_repair_call_count(provider), 1)
        self.assertEqual(len(task.candidates), 1)
        persistence_stage = next(
            stage for stage in task.timings["stages"] if stage["name"] == "persistence"
        )
        self.assertTrue(persistence_stage["repair_attempted"])
        self.assertEqual(persistence_stage["repair_candidate_count"], 0)
        self.assertEqual(persistence_stage["repair_no_op_count"], 1)
        self.assertEqual(persistence_stage["repair_ineffective_count"], 1)
        self.assertIn("repair_ineffective_reason", persistence_stage)
        self.assertEqual(task.status, TaskStatus.REJECTED)

    def test_original_remains_best_when_repair_is_worse(self) -> None:
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="low_review", lean_code=BAD_LEAN)
            ],
            repair_candidates=[
                _candidate_response(theorem_name="worse_repair", lean_code=WORSE_REPAIR_LEAN)
            ],
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=MappingLeanChecker(
                {
                    BAD_LEAN: LeanCheckStatus.PASS_WITH_SORRY,
                    WORSE_REPAIR_LEAN: LeanCheckStatus.PASS_WITH_SORRY,
                }
            ),
            validator=FakeSemanticValidator(
                {
                    BAD_LEAN: ("HUMAN_REVIEW", 0.78, ["wrong_domain"]),
                    WORSE_REPAIR_LEAN: ("REJECTED", 0.5, ["wrong_conclusion"]),
                }
            ),
        )

        self.assertEqual(_repair_call_count(provider), 1)
        self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
        self.assertEqual(task.best_candidate.theorem_name, "low_review")

    def test_repair_call_failure_records_sanitized_error_and_continues(self) -> None:
        secret_message = (
            "failed at https://api.example.test/v1 with OPENAI_API_KEY "
            "AI4MATH_OPENAI_BASE_URL api_key=sk-test"
        )
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="bad_initial", lean_code=BAD_LEAN)
            ],
            repair_response=lambda _name, _prompt: (_ for _ in ()).throw(
                RuntimeError(secret_message)
            ),
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=MappingLeanChecker({BAD_LEAN: LeanCheckStatus.SYNTAX_ERROR}),
            validator=FakeSemanticValidator({BAD_LEAN: ("REJECTED", 0.0, ["lean_typecheck"])}),
        )

        self.assertEqual(_repair_call_count(provider), 1)
        self.assertEqual(task.status, TaskStatus.REJECTED)
        repair_errors = [error for error in task.errors if error.get("stage") == "repair"]
        self.assertEqual(len(repair_errors), 1)
        serialized = str(repair_errors[0])
        self.assertNotIn("https://api.example.test", serialized)
        self.assertNotIn("OPENAI_API_KEY", serialized)
        self.assertNotIn("AI4MATH_OPENAI_BASE_URL", serialized)
        self.assertNotIn("sk-test", serialized)

    def test_repair_prompt_error_report_is_compact_and_sanitized(self) -> None:
        provider = _provider(
            formalizer_candidates=[
                _candidate_response(theorem_name="bad_initial", lean_code=BAD_LEAN)
            ],
            repair_candidates=[
                _candidate_response(theorem_name="repaired_candidate", lean_code=REPAIRED_LEAN)
            ],
        )
        task = _run_pipeline(
            provider=provider,
            lean_checker=MappingLeanChecker({BAD_LEAN: LeanCheckStatus.SYNTAX_ERROR}),
            validator=FakeSemanticValidator({BAD_LEAN: ("REJECTED", 0.5, ["lean_typecheck"])}),
        )

        self.assertEqual(task.status, TaskStatus.HUMAN_REVIEW)
        repair_prompts = [call.prompt for call in provider.calls if call.prompt_name == "repair"]
        self.assertEqual(len(repair_prompts), 1)
        prompt = repair_prompts[0]
        self.assertIn("repair_trigger", prompt)
        self.assertIn("stderr_prefix", prompt)
        self.assertIn("error_summary", prompt)
        self.assertIn('"semantic_ir"', prompt)
        self.assertIn('"theorem_family": "finite_sum_odd_numbers"', prompt)
        self.assertLess(len(prompt), 20000)
        self.assertNotIn("provider_config", prompt)
        self.assertNotIn("AI4MATH_OPENAI_BASE_URL", prompt)
        self.assertNotIn("OPENAI_API_KEY", prompt)

    def test_repair_error_report_includes_semantic_failure_signals(self) -> None:
        class StubCandidate:
            candidate_id = "semantic-bad"
            theorem_name = "semantic_bad"
            lean_code = BAD_LEAN
            confidence = 0.6
            lean_check_result = {
                "status": LeanCheckStatus.PASS_WITH_SORRY.value,
                "passed": True,
            }
            validation_report = {
                "hard_gates": {"passed": True, "issues": []},
                "roundtrip": {
                    "status": "not_run",
                    "reason": "semantic diagnostic gate",
                },
                "critic": {
                    "status": "not_run",
                    "reason": "semantic diagnostic gate",
                },
                "issue_taxonomy": [
                    {
                        "category": "wrong_conclusion",
                        "severity": "fail",
                        "message": "Conclusion encodes a different theorem family.",
                    }
                ],
                "detected_drifts": [
                    {
                        "category": "wrong_conclusion",
                        "severity": "fail",
                        "message": "Cycle witness shape was not recognized.",
                    }
                ],
                "semantic_diagnostics": {
                    "diagnostic_issues": [
                        {
                            "category": "wrong_conclusion",
                            "severity": "fail",
                            "message": "Lean surface is missing an expected claim term.",
                        }
                    ]
                },
                "primary_rejection_reason": {
                    "category": "wrong_conclusion",
                    "severity": "fail",
                    "message": "Semantic mismatch.",
                },
            }
            validation_verdict = "REJECTED"
            validation_score = 0.0

            @property
            def passed_lean(self) -> bool:
                return True

        decision = build_repair_decision(candidates=[StubCandidate()])
        self.assertTrue(decision.should_repair)
        report = build_repair_error_report(
            candidate=StubCandidate(),
            decision=decision,
            policy=RepairPolicy(),
        )

        validation = report["validation"]
        self.assertEqual(validation["roundtrip"]["status"], "not_run")
        self.assertEqual(validation["critic"]["status"], "not_run")
        self.assertEqual(validation["issue_categories"], ["wrong_conclusion"])
        self.assertIn("detected_drifts", validation)
        self.assertIn("issue_taxonomy", validation)
        self.assertIn(
            "wrong_conclusion",
            validation["semantic_diagnostics"]["issue_categories"],
        )
        self.assertEqual(report["repair_focus"]["kind"], "semantic_validation_rewrite")
        self.assertTrue(report["repair_focus"]["source_candidate_must_change"])
        self.assertIn("wrong_conclusion", report["repair_focus"]["repairable_categories"])

    def test_repair_error_report_structures_invalid_field_feedback(self) -> None:
        class StubCandidate:
            candidate_id = "bad-api"
            theorem_name = "bad_api"
            confidence = 0.6
            lean_check_result = {
                "status": LeanCheckStatus.OTHER_ERROR.value,
                "classification": LeanCheckStatus.OTHER_ERROR.value,
                "passed": False,
                "message": LeanCheckStatus.OTHER_ERROR.value,
                "stdout": (
                    "Candidate.lean:8:21: error(lean.invalidField): Invalid field `Walk`: "
                    "The environment does not contain `SimpleGraph.Walk`, so it is not "
                    "possible to project the field `Walk` from an expression"
                ),
                "stderr": "",
            }
            validation_report: dict[str, Any] = {}
            validation_verdict = "REJECTED"
            validation_score = 0.0

        decision = build_repair_decision(candidates=[StubCandidate()])
        report = build_repair_error_report(
            candidate=StubCandidate(),
            decision=decision,
            policy=RepairPolicy(),
        )

        summary = report["lean"]["error_summary"]
        self.assertEqual(summary["kind"], "invalid_field_projection")
        self.assertEqual(summary["field"], "Walk")
        self.assertEqual(summary["missing_declaration"], "SimpleGraph.Walk")
        self.assertIn("Do not reuse this field projection", summary["guidance"])


def _stub_candidate(*, verdict: str, score: float) -> Any:
    class StubCandidate:
        candidate_id = "stub"
        theorem_name = "stub"
        lean_code = BAD_LEAN
        confidence = 0.8
        lean_check_result = {"passed": True, "status": LeanCheckStatus.PASS_WITH_SORRY.value}
        validation_report = {"issue_taxonomy": []}
        validation_verdict = verdict
        validation_score = score

        @property
        def passed_lean(self) -> bool:
            return True

    return StubCandidate()


if __name__ == "__main__":
    unittest.main()
