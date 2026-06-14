from __future__ import annotations

import unittest
from typing import Any, Mapping

from app.core.pipeline import FormalizationTask
from app.core.status import TaskStatus
from app.retrieval.models import (
    LOOGLE_SOURCE,
    RetrievedCandidate,
    RetrievalRequest,
    RetrievalResult,
)
from app.retrieval.semantic_ir import (
    DEFAULT_MAX_SEMANTIC_SUBQUERIES,
    SemanticRetrievalPlanError,
    build_semantic_retrieval_plan,
)
from app.retrieval.service import RetrievalService, RetrievalServiceSettings
from app.validation.semantic_ir import load_hard_theorem_benchmark_jsonl


HARD_DATASET = "benchmarks/datasets/hard_theorem_formalization.jsonl"


class FakeRepository:
    def __init__(self, examples: list[Mapping[str, Any]] | None = None) -> None:
        self.examples = list(examples or [])

    def list_accepted_formalizations(self) -> list[Mapping[str, Any]]:
        return [dict(example) for example in self.examples]


class FakeExternalClient:
    source = LOOGLE_SOURCE

    def __init__(
        self,
        results_by_query: Mapping[str, list[RetrievedCandidate]] | None = None,
        *,
        default_results: list[RetrievedCandidate] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.results_by_query = dict(results_by_query or {})
        self.default_results = list(default_results or [])
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def search(
        self,
        request: RetrievalRequest,
        *,
        top_k: int,
    ) -> list[RetrievedCandidate]:
        self.calls.append({"request": request.to_dict(), "top_k": top_k})
        if self.error is not None:
            raise self.error
        for marker, results in self.results_by_query.items():
            if marker in request.canonical_english:
                return results[:top_k]
        return self.default_results[:top_k]


class FakeStore(FakeRepository):
    def __init__(self, examples: list[Mapping[str, Any]] | None = None) -> None:
        super().__init__(examples)
        self.saved: list[dict[str, Any]] = []

    def save_retrieved_candidate(
        self,
        task_id: str,
        candidate: Mapping[str, Any],
    ) -> str:
        record = dict(candidate)
        record["saved_for_task"] = task_id
        self.saved.append(record)
        return f"retrieved-{len(self.saved)}"


class CapturingSemanticRetrievalService:
    def __init__(self) -> None:
        self.semantic_calls: list[dict[str, Any]] = []
        self.retrieve_calls: list[RetrievalRequest] = []

    def retrieve_for_semantic_ir(
        self,
        *,
        semantic_ir: Mapping[str, Any],
        canonical_english: str,
        normalized_intent: Mapping[str, Any],
        domain: str | None = None,
        top_k: int = 5,
    ) -> RetrievalResult:
        self.semantic_calls.append(
            {
                "semantic_ir": dict(semantic_ir),
                "canonical_english": canonical_english,
                "normalized_intent": dict(normalized_intent),
                "domain": domain,
                "top_k": top_k,
            }
        )
        return RetrievalResult(candidates=[])

    def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        self.retrieve_calls.append(request)
        return RetrievalResult(candidates=[])


class SemanticIRRetrievalTests(unittest.TestCase):
    def test_retrieval_plan_generation_is_deterministic(self) -> None:
        ir = _row("linear_rank_nullity_finite_dimensional").expected_ir

        first = build_semantic_retrieval_plan(
            semantic_ir=ir,
            canonical_english=ir.canonical_statement,
            top_k=5,
        )
        second = build_semantic_retrieval_plan(
            semantic_ir=ir.to_dict(),
            canonical_english=ir.canonical_statement,
            top_k=5,
        )

        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertEqual(len(first.queries), DEFAULT_MAX_SEMANTIC_SUBQUERIES)
        self.assertEqual(
            [query.query_type for query in first.queries],
            ["canonical", "lean_shape", "mathlib_hints", "theorem_family"],
        )
        plan_text = _plan_text(first)
        self.assertIn("LinearMap", plan_text)
        self.assertIn("finrank", plan_text)
        self.assertIn("rank_nullity_theorem", plan_text)

    def test_invalid_semantic_ir_plan_rejects_before_retrieval(self) -> None:
        with self.assertRaises(SemanticRetrievalPlanError):
            build_semantic_retrieval_plan(
                semantic_ir={"theorem_id": "bad"},
                canonical_english="bad",
            )

    def test_missing_semantic_ir_falls_back_safely(self) -> None:
        service = RetrievalService(FakeRepository())

        result = service.retrieve_for_semantic_ir(
            semantic_ir=None,
            canonical_english="The continuous image of a compact set is compact.",
            normalized_intent={"domain": "topology", "claim": "image compact"},
            top_k=5,
        )

        self.assertEqual(result.candidates, [])
        self.assertEqual(result.warnings[0].category, "missing_semantic_ir")

    def test_invalid_semantic_ir_falls_back_safely(self) -> None:
        service = RetrievalService(FakeRepository())

        result = service.retrieve_for_semantic_ir(
            semantic_ir={"theorem_id": "bad"},
            canonical_english="The continuous image of a compact set is compact.",
            normalized_intent={"domain": "topology", "claim": "image compact"},
            top_k=5,
        )

        self.assertEqual(result.candidates, [])
        self.assertEqual(result.warnings[0].category, "invalid_semantic_ir")
        self.assertNotIn("http", str(result.warnings[0].details).lower())

    def test_existing_retrieve_remains_backward_compatible(self) -> None:
        repository = FakeRepository([_trusted_odd_sum_example()])
        service = RetrievalService(repository)

        result = service.retrieve(
            RetrievalRequest(
                canonical_english=(
                    "For every natural number n, the sum of the first n odd "
                    "numbers is n squared."
                ),
                domain="number_theory",
                normalized_intent={
                    "domain": "number_theory",
                    "claim": "sum odd numbers = n^2",
                    "variables": [{"name": "n", "type": "Nat"}],
                    "assumptions": [],
                },
                top_k=5,
            )
        )

        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].source, "trusted_db")
        self.assertNotIn("semantic_retrieval", result.candidates[0].raw_result)

    def test_duplicate_candidates_from_subqueries_are_deduped(self) -> None:
        ir = _row("topology_compact_image_continuous").expected_ir
        external = RetrievedCandidate(
            source=LOOGLE_SOURCE,
            name="IsCompact.image",
            lean_type="theorem IsCompact.image (hK : IsCompact K) (hf : Continuous f) : IsCompact (f '' K)",
            import_module="Mathlib.Topology.Basic",
            score=0.71,
            why_relevant="matched image compactness",
            raw_result={"name": "IsCompact.image", "url": "https://loogle.example/raw"},
        )
        client = FakeExternalClient(default_results=[external])
        service = RetrievalService(
            FakeRepository(),
            settings=RetrievalServiceSettings(enable_external_retrieval=True),
            external_client=client,
        )

        result = service.retrieve_for_semantic_ir(
            semantic_ir=ir,
            canonical_english=ir.canonical_statement,
            top_k=5,
        )

        self.assertEqual(len(client.calls), DEFAULT_MAX_SEMANTIC_SUBQUERIES)
        self.assertEqual(len(result.candidates), 1)
        raw = result.candidates[0].raw_result
        self.assertEqual(
            raw["semantic_retrieval"]["matched_query_types"],
            ["canonical", "lean_shape", "mathlib_hints", "theorem_family"],
        )
        self.assertNotIn("url", raw)

    def test_reranking_promotes_semantic_domain_import_type_and_conclusion_match(self) -> None:
        ir = _row("prob_polya_random_walk_recurrence").expected_ir
        weak = RetrievedCandidate(
            source=LOOGLE_SOURCE,
            name="Nat.recurrence",
            lean_type="theorem Nat.recurrence : True",
            import_module="Mathlib.Data.Nat.Basic",
            score=0.92,
            why_relevant="lexical recurrence match",
            raw_result={"doc": "recurrence relation over natural numbers"},
        )
        strong = RetrievedCandidate(
            source=LOOGLE_SOURCE,
            name="polya_recurrence",
            lean_type=(
                "theorem polya_recurrence (d : Nat) "
                "(S : Nat -> (Fin d -> Int)) (P : Measure path_space) : "
                "recurrent S ∧ transient S"
            ),
            import_module="Mathlib.Probability.RandomWalk",
            score=0.62,
            why_relevant="random walk recurrence theorem",
            raw_result={"doc": "simple symmetric random walk on Z^d recurrent transient"},
        )
        client = FakeExternalClient(default_results=[weak, strong])
        service = RetrievalService(
            FakeRepository(),
            settings=RetrievalServiceSettings(enable_external_retrieval=True),
            external_client=client,
        )

        result = service.retrieve_for_semantic_ir(
            semantic_ir=ir,
            canonical_english=ir.canonical_statement,
            top_k=2,
        )

        self.assertEqual(result.candidates[0].name, "polya_recurrence")
        self.assertIn("random", result.candidates[0].why_relevant.lower())
        self.assertIn("probability", result.candidates[0].why_relevant.lower())
        self.assertIn(
            "semantic_retrieval",
            result.candidates[0].raw_result,
        )

    def test_external_retrieval_not_called_when_disabled(self) -> None:
        ir = _row("topology_connected_image_continuous").expected_ir
        client = FakeExternalClient(default_results=[_loogle_candidate("IsConnected.image")])
        service = RetrievalService(
            FakeRepository(),
            settings=RetrievalServiceSettings(enable_external_retrieval=False),
            external_client=client,
        )

        result = service.retrieve_for_semantic_ir(
            semantic_ir=ir,
            canonical_english=ir.canonical_statement,
            top_k=5,
        )

        self.assertEqual(client.calls, [])
        self.assertEqual(result.candidates, [])

    def test_fake_external_receives_bounded_subqueries_and_merges_warnings(self) -> None:
        from app.retrieval.external import ExternalSearchError

        ir = _row("measure_tonelli_nonnegative").expected_ir
        client = FakeExternalClient(
            error=ExternalSearchError(
                "failed at https://secret.example with OPENAI_API_KEY=abc"
            )
        )
        service = RetrievalService(
            FakeRepository(),
            settings=RetrievalServiceSettings(enable_external_retrieval=True),
            external_client=client,
        )

        result = service.retrieve_for_semantic_ir(
            semantic_ir=ir,
            canonical_english=ir.canonical_statement,
            top_k=5,
        )

        self.assertEqual(len(client.calls), DEFAULT_MAX_SEMANTIC_SUBQUERIES)
        self.assertEqual(len(result.warnings), DEFAULT_MAX_SEMANTIC_SUBQUERIES)
        warning_text = str([warning.to_dict() for warning in result.warnings])
        self.assertNotIn("https://secret.example", warning_text)
        self.assertNotIn("OPENAI_API_KEY", warning_text)

    def test_hard_benchmark_expected_ir_rows_generate_valid_plans_for_broad_domains(self) -> None:
        ids = {
            "topology_compact_image_continuous",
            "measure_tonelli_nonnegative",
            "graph_mantel_triangle_free",
            "linear_rank_nullity_finite_dimensional",
            "algebra_lagrange_finite_group",
            "order_knaster_tarski_complete_lattice",
        }
        rows = [_row(row_id) for row_id in ids]

        for row in rows:
            with self.subTest(row=row.id):
                plan = build_semantic_retrieval_plan(
                    semantic_ir=row.expected_ir,
                    canonical_english=row.expected_canonical,
                    top_k=5,
                )
                self.assertGreaterEqual(len(plan.queries), 3)
                self.assertLessEqual(len(plan.queries), DEFAULT_MAX_SEMANTIC_SUBQUERIES)
                self.assertIn(row.domain, plan.context.domain_tags)
                self.assertTrue(plan.context.api_names or plan.context.namespaces)

    def test_polya_plan_contains_random_walk_probability_dimension_and_recurrence_terms(self) -> None:
        ir = _row("prob_polya_random_walk_recurrence").expected_ir

        plan = build_semantic_retrieval_plan(
            semantic_ir=ir,
            canonical_english=ir.canonical_statement,
            top_k=5,
        )

        text = _plan_text(plan).lower()
        self.assertIn("random walk", text)
        self.assertIn("simple symmetric random walk", text)
        self.assertIn("lattice", text)
        self.assertIn("integer lattice", text)
        self.assertIn("z^d", text)
        self.assertIn("dimension", text)
        self.assertIn("recurrent", text)
        self.assertIn("transient", text)
        self.assertIn("probability", text)
        self.assertIn("measuretheory", text)
        self.assertIn("probabilitytheory", text)
        self.assertIn("markovchain", text)
        self.assertIn("kernel", text)
        self.assertIn("ennreal", text)
        self.assertIn("int", text)
        self.assertIn("pi", text)

    def test_random_walk_empty_candidate_result_keeps_planning_metadata(self) -> None:
        ir = _row("prob_polya_random_walk_recurrence").expected_ir
        service = RetrievalService(FakeRepository())

        result = service.retrieve_for_semantic_ir(
            semantic_ir=ir,
            canonical_english=ir.canonical_statement,
            top_k=5,
        )

        self.assertEqual(result.candidates, [])
        metadata = result.to_dict()["metadata"]["semantic_retrieval_plan"]
        self.assertEqual(metadata["theorem_id"], "prob_polya_random_walk_recurrence")
        self.assertGreater(metadata["query_count"], 0)
        self.assertIn("random_walk", metadata["domain_tags"])
        metadata_text = str(metadata).lower()
        self.assertIn("random", metadata_text)
        self.assertIn("recurrence", metadata_text)
        self.assertIn("dimension", metadata_text)
        self.assertIn("probability", metadata_text)

    def test_pipeline_uses_semantic_ir_retrieval_and_persists_compact_metadata(self) -> None:
        from app.core.pipeline import FormalizationPipeline

        ir = _row("topology_compact_image_continuous").expected_ir
        client = FakeExternalClient(default_results=[_loogle_candidate("IsCompact.image")])
        store = FakeStore()
        service = RetrievalService(
            store,
            settings=RetrievalServiceSettings(enable_external_retrieval=True),
            external_client=client,
        )
        pipeline = FormalizationPipeline(
            repository=store,  # type: ignore[arg-type]
            llm_client=object(),  # type: ignore[arg-type]
            lean_checker=lambda code: {},  # type: ignore[arg-type]
            retrieval_service=service,
        )
        task = FormalizationTask(
            task_id="task-semantic",
            status=TaskStatus.NORMALIZED,
            original_problem=ir.source_text,
            canonical_english=ir.canonical_statement,
            normalized_intent={
                "domain": "topology",
                "claim": ir.conclusion.statement,
                "variables": [],
                "assumptions": [],
                "semantic_ir": ir.to_dict(),
            },
        )

        pipeline.retrieve_context(task, persist=False)

        self.assertEqual(task.status, TaskStatus.RETRIEVED)
        self.assertEqual(len(task.retrieved_candidates), 1)
        self.assertEqual(store.saved[0]["raw_result"]["semantic_retrieval"]["theorem_id"], ir.theorem_id)
        self.assertEqual(len(client.calls), DEFAULT_MAX_SEMANTIC_SUBQUERIES)

    def test_pipeline_dispatches_normalized_semantic_ir_to_retrieval_service(self) -> None:
        from app.core.pipeline import FormalizationPipeline

        ir = _row("linear_rank_nullity_finite_dimensional").expected_ir
        store = FakeStore()
        service = CapturingSemanticRetrievalService()
        pipeline = FormalizationPipeline(
            repository=store,  # type: ignore[arg-type]
            llm_client=object(),  # type: ignore[arg-type]
            lean_checker=lambda code: {},  # type: ignore[arg-type]
            retrieval_service=service,  # type: ignore[arg-type]
        )
        task = FormalizationTask(
            task_id="task-normalizer-ir",
            status=TaskStatus.NORMALIZED,
            original_problem=ir.source_text,
            canonical_english=ir.canonical_statement,
            normalized_intent={
                "domain": "linear_algebra",
                "claim": ir.conclusion.statement,
                "variables": [],
                "assumptions": [],
                "semantic_ir": ir.to_dict(),
            },
        )

        pipeline.retrieve_context(task, persist=False)

        self.assertEqual(
            service.semantic_calls[0]["semantic_ir"]["theorem_id"],
            ir.theorem_id,
        )
        self.assertEqual(service.semantic_calls[0]["domain"], "linear_algebra")
        self.assertEqual(service.retrieve_calls, [])


def _row(row_id: str):
    rows = load_hard_theorem_benchmark_jsonl(HARD_DATASET)
    return next(row for row in rows if row.id == row_id)


def _plan_text(plan: Any) -> str:
    return " ".join(
        [
            str(plan.to_dict()),
            " ".join(query.text for query in plan.queries),
            " ".join(term for query in plan.queries for term in query.semantic_terms),
        ]
    )


def _loogle_candidate(name: str) -> RetrievedCandidate:
    return RetrievedCandidate(
        source=LOOGLE_SOURCE,
        name=name,
        lean_type=f"theorem {name} : True",
        import_module="Mathlib",
        score=0.7,
        why_relevant="fake external result",
        raw_result={"name": name, "url": "https://loogle.example/raw"},
    )


def _trusted_odd_sum_example() -> dict[str, Any]:
    lean_code = """\
import Mathlib

set_option autoImplicit false

theorem number_theory_sum_first_n_odd_numbers (n : Nat) :
    (Finset.range n).sum (fun k => 2 * k + 1) = n ^ 2 := by
  sorry
"""
    return {
        "accepted_formalization_id": "accepted-odd-sum",
        "task_id": "trusted-task",
        "candidate_id": "trusted-candidate",
        "task": {
            "canonical_english": (
                "For every natural number n, the sum of the first n odd "
                "numbers is n squared."
            ),
            "domain": "number_theory",
        },
        "normalized_intent": {
            "domain": "number_theory",
            "variables": [{"name": "n", "type": "Nat", "role": "quantity"}],
            "assumptions": [],
            "claim": "sum odd numbers = n^2",
            "formal_choices": ["Use Finset.range n"],
        },
        "candidate": {
            "theorem_name": "number_theory_sum_first_n_odd_numbers",
            "lean_code": lean_code,
            "imports": ["Mathlib"],
            "formalization_notes": ["Finset.range n"],
        },
    }


if __name__ == "__main__":
    unittest.main()
