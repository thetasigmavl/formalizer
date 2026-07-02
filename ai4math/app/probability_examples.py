"""Reusable Lean snippets and Semantic IR fixtures for probability tests."""

from __future__ import annotations

from typing import Any


JsonDict = dict[str, Any]


POLYA_RANDOM_WALK_PROBLEM = (
    "A simple symmetric random walk on the integer lattice Z^d is recurrent "
    "if and only if d is 1 or 2."
)

POLYA_RANDOM_WALK_CANONICAL = (
    "For a simple symmetric random walk on the integer lattice Z^d started at "
    "the origin, recurrence is equivalent to d = 1 or d = 2."
)

POLYA_RANDOM_WALK_LEAN = """\
import Mathlib.MeasureTheory.Measure.Typeclasses.Probability
import Mathlib.Data.Fin.Basic
import Mathlib.Data.Int.Basic
import Mathlib.Logic.Function.Basic

set_option autoImplicit false

open MeasureTheory

namespace ProbabilityTheory

abbrev Zd (d : Nat) := Fin d -> Int

def origin (d : Nat) : Zd d := fun _ => 0

def returnsInfinitelyOften {d : Nat} {Omega : Type*} [MeasurableSpace Omega]
    (mu : Measure Omega) (X : Nat -> Omega -> Zd d) : Prop :=
  ∀ᵐ omega ∂mu, ∀ N : Nat, ∃ n : Nat, N < n ∧ X n omega = origin d

structure SimpleSymmetricRandomWalk (d : Nat) where
  Omega : Type*
  measurableSpace : MeasurableSpace Omega
  mu : @Measure Omega measurableSpace
  isProbabilityMeasure : @IsProbabilityMeasure Omega measurableSpace mu
  X : Nat -> Omega -> Zd d
  measurable_X : letI := measurableSpace; ∀ n : Nat, Measurable (X n)
  startsAtOrigin : letI := measurableSpace; ∀ᵐ omega ∂mu, X 0 omega = origin d
  nearestNeighbor : letI := measurableSpace; ∀ᵐ omega ∂mu, ∀ n : Nat,
    ∃ i : Fin d,
      X (n + 1) omega = Function.update (X n omega) i (X n omega i + 1) ∨
      X (n + 1) omega = Function.update (X n omega) i (X n omega i - 1)
  coordinateSignSymmetric : Prop
  independentIncrements : Prop

namespace SimpleSymmetricRandomWalk

def Recurrent {d : Nat} (W : SimpleSymmetricRandomWalk d) : Prop :=
  letI := W.measurableSpace
  returnsInfinitelyOften W.mu W.X

theorem recurrent_iff_dim_one_or_two (d : Nat) (W : SimpleSymmetricRandomWalk d) :
    W.Recurrent ↔ d = 1 \\/ d = 2 := by
  sorry

end SimpleSymmetricRandomWalk
end ProbabilityTheory
"""

FAKE_TRUE_POLYA_LEAN = """\
import Mathlib

set_option autoImplicit false

theorem simple_symmetric_random_walk_zd_recurrent_iff_dimension_one_or_two :
    True := by
  sorry
"""


def polya_probability_ir() -> JsonDict:
    return {
        "probability_space": {
            "sample_space": "Omega",
            "measurable_space": "MeasurableSpace Omega",
            "measure": "mu",
        },
        "measure": {
            "name": "mu",
            "type": "MeasureTheory.Measure Omega",
        },
        "probability_measure": {
            "name": "mu",
            "mathlib_hint": "MeasureTheory.IsProbabilityMeasure mu",
        },
        "events": [
            {
                "name": "return_event",
                "description": "X n omega equals the origin in Z^d",
            }
        ],
        "random_variables": [
            {
                "name": "X n",
                "type": "Omega -> Zd d",
                "description": "position of the walk at time n",
            }
        ],
        "stochastic_processes": [
            {
                "name": "X",
                "type": "Nat -> Omega -> Zd d",
                "time_index": "Nat",
                "state_space": "Zd d",
            }
        ],
        "distributions": [
            {
                "description": "one-step distribution is uniform on coordinate unit steps",
            }
        ],
        "independence": [
            {
                "description": "increments are independent in the simple random walk model",
            }
        ],
        "almost_sure": [
            {
                "claim": "for almost every omega, X returns to origin infinitely often",
            }
        ],
        "probability_one": [
            {
                "event": "infinitely many returns to origin",
            }
        ],
        "expectation": [],
        "markov_chain": {
            "state_space": "Zd d",
            "transition": "nearest-neighbor symmetric transition law",
        },
        "random_walk": {
            "process": "X",
            "time_index": "Nat",
            "state_space": "Zd d",
            "increments": "nearest-neighbor coordinate increments",
        },
        "simple_symmetric_random_walk": {
            "nearest_neighbor": True,
            "symmetric": True,
            "started_at_origin": True,
            "transition_law": "uniform over +/- coordinate unit vectors",
        },
        "integer_lattice": {
            "notation": "Z^d",
            "lean_representation": "Zd d",
            "definition": "Fin d -> Int",
        },
        "lattice_point": {
            "type": "Fin d -> Int",
            "origin": "fun _ => 0",
        },
        "recurrence": {
            "return_state": "origin d",
            "definition": "almost surely infinitely many returns",
            "lean_shape": "Filter.Eventually (fun omega => forall N, exists n, N <= n /\\ X n omega = origin d) (MeasureTheory.ae mu)",
        },
        "transience": {
            "return_state": "origin d",
            "definition": "eventually no returns after a random finite time",
        },
        "hitting_time": {
            "target": "origin d",
            "mathlib_hint": "MeasureTheory.hittingAfter",
        },
        "return_time": {
            "target": "origin d",
        },
        "dimension_parameter": {
            "name": "d",
            "type": "Nat",
            "assumptions": ["1 <= d"],
        },
        "classification": {
            "parameter": "d",
            "recurrent_iff": "d = 1 or d = 2",
            "lean_shape": "returnsInfinitelyOften d X mu <-> d = 1 \\/ d = 2",
        },
        "missing_api": [
            "missing_api: local Mathlib has no standard simple symmetric random walk on Z^d API",
            "missing_api: local Mathlib has no Polya recurrence theorem identifier",
            "missing_api: local Mathlib has no canonical random-walk recurrence/transience predicate",
        ],
        "modeling_choices": [
            "modeling_choice: define Zd d as Fin d -> Int",
            "modeling_choice: define recurrence as almost surely infinitely many returns to origin",
            "modeling_choice: transition law is represented as semantic structure fields, not as a proved Mathlib Markov chain theorem",
        ],
    }


def polya_semantic_ir() -> JsonDict:
    return {
        "theorem_id": "simple_symmetric_random_walk_zd_recurrent_iff_dimension_one_or_two",
        "source_text": POLYA_RANDOM_WALK_PROBLEM,
        "canonical_statement": POLYA_RANDOM_WALK_CANONICAL,
        "domain_tags": ["probability", "random_walk", "measure_theory"],
        "variables": [
            {
                "name": "d",
                "type": "Nat",
                "role": "lattice_dimension",
                "domain": "random_walk",
                "properties": ["positive_dimension"],
            },
            {
                "name": "Omega",
                "type": "Type*",
                "role": "sample_space",
                "domain": "probability",
            },
            {
                "name": "mu",
                "type": "MeasureTheory.Measure Omega",
                "role": "probability_measure",
                "domain": "probability",
            },
            {
                "name": "X",
                "type": "Nat -> Omega -> Fin d -> Int",
                "role": "random_walk_process",
                "domain": "random_walk",
                "properties": ["simple", "symmetric", "nearest_neighbor"],
            },
        ],
        "quantifiers": [
            {
                "kind": "forall",
                "variables": ["d"],
                "scope": "positive lattice dimensions",
                "order": 1,
            },
            {
                "kind": "forall",
                "variables": ["Omega", "mu", "X"],
                "scope": "simple symmetric random walks on Z^d started at origin",
                "order": 2,
            },
        ],
        "assumptions": [
            {
                "id": "positive_dimension",
                "kind": "positivity",
                "statement": "1 <= d",
                "variables": ["d"],
            },
            {
                "id": "probability_space",
                "kind": "probability_space",
                "statement": "mu is a probability measure on Omega",
                "variables": ["mu", "Omega"],
                "mathlib_hints": ["MeasureTheory.IsProbabilityMeasure"],
            },
            {
                "id": "simple_symmetric_walk",
                "kind": "random_walk_law",
                "statement": "X is the simple symmetric nearest-neighbor random walk on Z^d",
                "variables": ["X", "d"],
            },
            {
                "id": "starts_at_origin",
                "kind": "initial_state",
                "statement": "X 0 omega = origin for almost every omega",
                "variables": ["X"],
            },
        ],
        "conclusion": {
            "kind": "iff_classification",
            "statement": "The walk is recurrent iff d = 1 or d = 2",
            "strength": "equivalence",
            "variables": ["d", "W"],
            "expression_hints": [
                "W.Recurrent",
                "d = 1 \\/ d = 2",
                "Fin d -> Int",
            ],
        },
        "theorem_family": "polya_recurrence_theorem",
        "ambiguity_notes": [
            {
                "topic": "random_walk_api",
                "description": "Local Mathlib lacks a standard simple symmetric random walk on Z^d API.",
                "severity": "high",
                "resolution": "Use a self-contained semantic prelude and send to human review.",
            },
            {
                "topic": "recurrence_definition",
                "description": "Recurrence is modeled as almost surely infinitely many returns to the origin.",
                "severity": "medium",
                "resolution": "Human reviewer should confirm this recurrence convention.",
            },
        ],
        "mathlib_hints": {
            "imports": [
                "Mathlib.MeasureTheory.Measure.Typeclasses.Probability",
                "Mathlib.Data.Fin.Basic",
                "Mathlib.Data.Int.Basic",
                "Mathlib.Logic.Function.Basic",
            ],
            "namespaces": ["MeasureTheory", "Filter", "Fin", "Int"],
            "structures": ["MeasureTheory.Measure", "MeasureTheory.IsProbabilityMeasure"],
            "theorem_names": [],
            "api_names": [
                "MeasureTheory.Measure",
                "MeasureTheory.IsProbabilityMeasure",
                "MeasureTheory.ae",
                "Filter.Eventually",
                "Fin",
                "Int",
            ],
            "expression_hints": [
                "Fin d -> Int",
                "Filter.Eventually",
                "MeasureTheory.ae",
            ],
        },
        "target_lean_shape_hints": [
            "Define Zd d as Fin d -> Int if no standard lattice API is retrieved.",
            "Use X : Nat -> Omega -> Zd d as the stochastic process.",
            "Use open MeasureTheory with @Measure Omega measurableSpace and @IsProbabilityMeasure Omega measurableSpace mu in structure fields.",
            "Conclusion must be W.Recurrent <-> d = 1 \\/ d = 2.",
            "Do not generate theorem : True or fake IsRecurrent predicate parameters.",
        ],
        "validation_expectations": {
            "required_assumption_kinds": [
                "positivity",
                "probability_space",
                "random_walk_law",
                "initial_state",
            ],
            "expected_conclusion_kinds": ["iff_classification"],
            "forbidden_weakenings": ["True placeholder", "uninterpreted recurrence predicate"],
            "requires_human_ambiguity_resolution": True,
        },
        "probability_ir": polya_probability_ir(),
        "version": "semantic_ir_v1",
        "metadata": {
            "mathlib_probe": {
                "confirmed_modules": [
                    "Mathlib.MeasureTheory.Measure.Typeclasses.Probability",
                    "Mathlib.Probability.Process.HittingTime",
                    "Mathlib.Data.Fin.Basic",
                    "Mathlib.Data.Int.Basic",
                    "Mathlib.Logic.Function.Basic",
                ],
                "missing_api": [
                    "SimpleSymmetricRandomWalk on Z^d",
                    "Polya recurrence theorem",
                    "random-walk recurrence predicate",
                ],
            }
        },
    }


def polya_normalizer_response() -> JsonDict:
    return {
        "domain": "probability",
        "variables": [
            {"name": "d", "type": "Nat", "role": "lattice_dimension"},
            {"name": "Omega", "type": "Type*", "role": "sample_space"},
            {
                "name": "mu",
                "type": "MeasureTheory.Measure Omega",
                "role": "probability_measure",
            },
            {
                "name": "X",
                "type": "Nat -> Omega -> Fin d -> Int",
                "role": "simple_symmetric_random_walk_process",
            },
        ],
        "assumptions": [
            "1 <= d",
            "mu is a probability measure",
            "X is a simple symmetric nearest-neighbor random walk on Z^d",
            "X starts at the origin almost surely",
        ],
        "claim": "W.Recurrent iff d = 1 or d = 2",
        "formal_choices": [
            "Use Zd d := Fin d -> Int for the integer lattice Z^d.",
            "Use X : Nat -> Omega -> Zd d for the stochastic process.",
            "Use open MeasureTheory with @Measure Omega measurableSpace and @IsProbabilityMeasure Omega measurableSpace mu.",
            "Use Filter.Eventually over MeasureTheory.ae mu for almost sure recurrence.",
            "missing_api: local Mathlib has no standard simple symmetric random walk on Z^d API.",
        ],
        "ambiguities": [
            "missing_api: local Mathlib lacks a standard simple symmetric random walk / Polya recurrence API.",
            "modeling_choice: recurrence is represented as almost surely infinitely many returns to origin.",
        ],
        "confidence": 0.72,
        "semantic_ir": polya_semantic_ir(),
    }


def polya_base_normalizer_response() -> JsonDict:
    semantic_ir = polya_semantic_ir()
    base_semantic_ir = {
        **semantic_ir,
        "domain_tags": ["probability", "measure_theory"],
        "ambiguity_notes": [
            {
                "topic": "probability_random_walk_enrichment_required",
                "description": (
                    "Detailed probability_ir for the random-walk recurrence "
                    "classification is handled by the probability normalizer "
                    "enrichment prompt."
                ),
                "severity": "high",
                "resolution": "Run normalizer_probability enrichment before Lean generation.",
            }
        ],
        "validation_expectations": {
            **dict(semantic_ir.get("validation_expectations") or {}),
            "requires_human_ambiguity_resolution": True,
        },
    }
    base_semantic_ir.pop("probability_ir", None)
    base_semantic_ir.pop("metadata", None)
    return {
        "domain": "probability",
        "variables": [
            {"name": "d", "type": "Nat", "role": "lattice_dimension"},
            {"name": "Omega", "type": "Type*", "role": "sample_space"},
            {
                "name": "mu",
                "type": "MeasureTheory.Measure Omega",
                "role": "probability_measure",
            },
            {
                "name": "X",
                "type": "Nat -> Omega -> Fin d -> Int",
                "role": "simple_symmetric_random_walk_process",
            },
        ],
        "assumptions": [
            "1 <= d",
            "mu is a probability measure",
            "X is a simple symmetric nearest-neighbor random walk on Z^d",
            "X starts at the origin almost surely",
        ],
        "claim": "W.Recurrent iff d = 1 or d = 2",
        "formal_choices": [
            "Use high-level probability and random-walk Semantic IR in base normalization.",
            "Detailed probability_ir is supplied by normalizer_probability enrichment.",
        ],
        "ambiguities": [
            "Detailed random-walk recurrence/transience modeling is handled by enrichment.",
            "Local Mathlib random-walk and Polya recurrence APIs are not canonical.",
        ],
        "confidence": 0.68,
        "semantic_ir": base_semantic_ir,
    }


def polya_candidate() -> JsonDict:
    return {
        "theorem_name": "simple_symmetric_random_walk_zd_recurrent_iff_dimension_one_or_two",
        "lean_code": POLYA_RANDOM_WALK_LEAN,
        "imports": [
            "Mathlib.MeasureTheory.Measure.Typeclasses.Probability",
            "Mathlib.Data.Fin.Basic",
            "Mathlib.Data.Int.Basic",
            "Mathlib.Logic.Function.Basic",
        ],
        "formalization_notes": [
            "Defines Zd d as Fin d -> Int for the integer lattice Z^d.",
            "Represents recurrence as almost surely infinitely many returns to origin using MeasureTheory.ae.",
            "Uses a semantic structure for simple symmetric random walk fields instead of fake predicate parameters.",
        ],
        "possible_issues": [
            "missing_api: local Mathlib has no standard simple symmetric random walk on Z^d API.",
            "missing_api: local Mathlib has no Polya recurrence theorem identifier.",
            "modeling_choice: transition law is represented by semantic structure fields; human review required.",
            "modeling_choice: recurrence means almost surely infinitely many returns to the origin.",
        ],
        "confidence": 0.76,
    }


def fake_true_polya_candidate() -> JsonDict:
    return {
        "theorem_name": "simple_symmetric_random_walk_zd_recurrent_iff_dimension_one_or_two",
        "lean_code": FAKE_TRUE_POLYA_LEAN,
        "imports": ["Mathlib"],
        "formalization_notes": ["Bad fixture: erases the random-walk theorem to True."],
        "possible_issues": [],
        "confidence": 0.9,
    }
