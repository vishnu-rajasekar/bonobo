import json
import runpy
import sys
from pathlib import Path

import pytest

import morph_engine.vector_gs_kernel_v1.experiments as kernel_experiments
from morph_engine.vector_gs_kernel_v1.experiments import run_kernel_batch
from morph_engine.vector_gs_kernel_v1.experiments import run_kernel_episode
from morph_engine.vector_gs_kernel_v1.export import export_batch_summary
from morph_engine.vector_gs_kernel_v1.export import export_run
from morph_engine.vector_gs_kernel_v1.scenarios import make_michell_diversity_cantilever_scenario
from morph_engine.vector_gs_kernel_v1 import GenerationState
from morph_engine.vector_gs_kernel_v1 import VectorGSKernelV1
from morph_engine.vector_gs_kernel_v1.scenarios import make_default_cantilever_scenario
from morph_engine.vector_gs_kernel_v1.rules import RULE_FAMILIES
from morph_engine.vector_gs_kernel_v1.rules import rule_family


ACTION_PROPOSAL_ARTIFACT_DIR = (
    Path(__file__).resolve().parents[2] / "experiments" / "vector_gs_action_proposals_v1"
)
SEMANTIC_FAMILY_ARTIFACT_DIR = (
    Path(__file__).resolve().parents[2] / "experiments" / "vector_gs_semantic_families_v1"
)


def _write_action_proposal_artifact(name, payload):
    ACTION_PROPOSAL_ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    path = ACTION_PROPOSAL_ARTIFACT_DIR / name
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return path


def _write_semantic_family_artifact(name, payload):
    SEMANTIC_FAMILY_ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    path = SEMANTIC_FAMILY_ARTIFACT_DIR / name
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return path


def test_semantic_family_artifacts_are_regenerated_with_complete_matrix_and_trace():
    reference_seeds = [10, 48]
    kernel = VectorGSKernelV1(seed=48, growth_limit=4)
    rule_table = [
        {"rule_family": rule_family(rule), "rule_name": rule.name}
        for rule in kernel.rules
    ]
    phase_matrix = {
        "start": ["initialization"],
        "grow": ["connectivity", "creation", "modification"],
        "close": ["closure"],
        "verify": ["verification"],
        "end": [],
        "incomplete": [],
    }
    _, trace = kernel.run(make_default_cantilever_scenario(), max_steps=30)
    expected_selected_rule_order = {
        "10": [
            "StartGeneration", "CreateNode", "CreateNode", "SplitNode", "CreateNode",
            "CloseStructure", "CloseStructure",
        ],
        "48": [
            "StartGeneration", "CreateNode", "SplitNode", "CreateNode", "SplitNode",
        ],
    }
    expected_proposal_order = [
        ["CreateNode", ["0"]],
        ["SplitNode", ["0"]],
        ["ConnectTwoNodes", ["0", "1"]],
        ["CreateNode", ["1"]],
        ["SplitNode", ["1"]],
        ["ConnectTwoNodes", ["1", "0"]],
        ["CreateNode", ["2"]],
        ["SplitNode", ["2"]],
        ["ConnectTwoNodes", ["2", "0"]],
    ]
    observed_selected_rule_order = {}
    observed_proposal_order = {}
    for seed in reference_seeds:
        assembly = make_default_cantilever_scenario()
        assembly.state = GenerationState.GO
        proposals, _ = VectorGSKernelV1(
            seed=seed, growth_limit=4
        ).enumerate_action_proposals(assembly)
        observed_proposal_order[str(seed)] = [
            [proposal.rule_name, proposal.target_node_ids] for proposal in proposals
        ]
        _, seed_trace = VectorGSKernelV1(seed=seed, growth_limit=4).run(
            make_default_cantilever_scenario(), max_steps=30
        )
        observed_selected_rule_order[str(seed)] = [
            step["rule"] for step in seed_trace if step["proposal"] is not None
        ]

    rule_path = _write_semantic_family_artifact(
        "rule-family-table.json",
        {"phase_id": "phase-03", "rules": rule_table},
    )
    matrix_path = _write_semantic_family_artifact(
        "phase-family-admissibility.json",
        {"phase_id": "phase-03", "phase_families": phase_matrix},
    )
    trace_path = _write_semantic_family_artifact(
        "reference-trace.json",
        {
            "phase_id": "phase-03",
            "seed": 48,
            "trace": trace,
            "research_record": {
                "stable_abstract_vocabulary": sorted(set(RULE_FAMILIES.values())),
                "phase_family_matrix": phase_matrix,
                "behavioral_equivalence_evidence": {
                    "annotation_fields_excluded": ["rule_family", "rule_name"],
                    "expected_proposal_order": {
                        str(seed): expected_proposal_order for seed in reference_seeds
                    },
                    "observed_proposal_order": observed_proposal_order,
                    "expected_selected_rule_order": expected_selected_rule_order,
                    "observed_selected_rule_order": observed_selected_rule_order,
                    "reference_seeds": reference_seeds,
                    "sample_size": len(reference_seeds),
                    "failures_or_negative_results": (
                        "None observed in the two reference seeds."
                    ),
                },
                "backend_transfer_rationale": (
                    "The abstract family vocabulary is geometry/topology independent and "
                    "therefore a candidate for reuse by another GS realization; this is "
                    "rationale only, not demonstrated cross-backend parity."
                ),
            },
        },
    )

    assert {item["rule_name"]: item["rule_family"] for item in rule_table} == RULE_FAMILIES
    assert len(rule_table) == len({item["rule_name"] for item in rule_table}) == 8
    assert json.loads(rule_path.read_text())["rules"] == rule_table
    assert json.loads(matrix_path.read_text())["phase_families"] == phase_matrix
    exported = json.loads(trace_path.read_text())
    exported_trace = exported["trace"]
    assert exported_trace == trace
    evidence = exported["research_record"]["behavioral_equivalence_evidence"]
    assert evidence["sample_size"] == 2
    assert evidence["observed_proposal_order"] == evidence["expected_proposal_order"]
    assert (
        evidence["observed_selected_rule_order"]
        == evidence["expected_selected_rule_order"]
    )
    assert evidence["failures_or_negative_results"] == (
        "None observed in the two reference seeds."
    )
    assert "not demonstrated cross-backend parity" in exported["research_record"][
        "backend_transfer_rationale"
    ]
    assert all(
        step["rule_family"] is not None and step["rule_name"] is not None
        for step in exported_trace
        if step["proposal"] is not None
    )


def test_action_proposal_artifacts_are_regenerated_with_semantic_content():
    assembly = make_default_cantilever_scenario()
    assembly.state = GenerationState.GO
    kernel = VectorGSKernelV1(seed=11, policy_id="rule_uniform_random_v1")
    state_before = assembly.to_data()
    rng_before = kernel.rng.getstate()
    feasible, rejected = kernel.enumerate_action_proposals(assembly)
    feasible_again, rejected_again = kernel.enumerate_action_proposals(assembly)
    selected = feasible[0]
    rule = kernel._rule_for(selected)
    applied = rule.apply(assembly.clone(), selected, __import__("random").Random(11))
    applied_history = applied.history[-1].to_data()

    proposal_path = _write_action_proposal_artifact(
        "feasible-and-rejected-proposals.json",
        {
            "phase_id": "phase-01",
            "feasible": [item.to_data() for item in feasible],
            "rejected": [item.to_data() for item in rejected],
        },
    )
    reconstruction_path = _write_action_proposal_artifact(
        "selected-action-reconstruction.json",
        {
            "phase_id": "phase-01",
            "selected_proposal": selected.to_data(),
            "reconstructed_applied_action": applied_history,
        },
    )
    determinism_path = _write_action_proposal_artifact(
        "determinism-comparison.json",
        {
            "phase_id": "phase-01",
            "ordered_proposal_sets_equal": [item.to_data() for item in feasible] == [item.to_data() for item in feasible_again],
            "ordered_rejection_sets_equal": [item.to_data() for item in rejected] == [item.to_data() for item in rejected_again],
            "selected_proposal_ids_equal": selected.proposal_id == feasible_again[0].proposal_id,
            "serialized_state_unchanged": assembly.to_data() == state_before,
            "rng_state_unchanged": kernel.rng.getstate() == rng_before,
        },
    )

    proposal_payload = json.loads(proposal_path.read_text())
    reconstruction_payload = json.loads(reconstruction_path.read_text())
    determinism_payload = json.loads(determinism_path.read_text())
    assert proposal_payload["feasible"] and proposal_payload["rejected"]
    assert all(item["validity"] for item in proposal_payload["feasible"])
    assert all(not item["validity"] and item["rejection_reason"] for item in proposal_payload["rejected"])
    assert reconstruction_payload["selected_proposal"]["rule_name"] == applied_history["rule_name"]
    assert reconstruction_payload["selected_proposal"]["target_nodes"] == applied_history["target_node_ids"]
    assert reconstruction_payload["selected_proposal"]["parameters"] == applied_history["params"]
    assert all(value is True for key, value in determinism_payload.items() if key.endswith(("_equal", "_unchanged")))


def test_run_kernel_episode_is_reproducible_for_same_seed():
    episode_a = run_kernel_episode(seed=0, max_steps=8)
    episode_b = run_kernel_episode(seed=0, max_steps=8)

    assert episode_a["problem_id"] == episode_b["problem_id"]
    assert episode_a["policy_id"] == episode_b["policy_id"]
    assert episode_a["trace"] == episode_b["trace"]
    assert episode_a["final_metrics"] == episode_b["final_metrics"]
    assert episode_a["assembly"].to_data() == episode_b["assembly"].to_data()
    assert episode_a["termination_reason"] == episode_b["termination_reason"]


def test_export_run_writes_enriched_kernel_payload(tmp_path):
    episode = run_kernel_episode(
        seed=1,
        max_steps=8,
        problem_id="paper_case_v1",
        policy_id="rule_uniform_random_v1",
    )
    out_path = export_run(
        tmp_path / "seed_1",
        episode["assembly"],
        episode["trace"],
        episode["scenario_name"],
        episode["seed"],
        problem_id=episode["problem_id"],
        policy_id=episode["policy_id"],
        final_metrics=episode["final_metrics"],
    )

    payload = json.loads(out_path.read_text())
    assert payload["seed"] == 1
    assert payload["problem_id"] == "paper_case_v1"
    assert payload["policy_id"] == "rule_uniform_random_v1"
    assert "final_metrics" in payload
    assert "accepted_step_count" in payload["final_metrics"]
    assert "support_connectivity" in payload["final_metrics"]
    assert "boundary_force_polygon" in payload["final_metrics"]
    assert "member_force_diagnostics" in payload["final_metrics"]
    assert payload["final_metrics"]["member_force_diagnostics"]["classification_is_policy_input"] is False
    assert payload["final_metrics"]["boundary_force_polygon"]["externally_balanced"] is True


def test_run_kernel_batch_and_summary_shape(tmp_path):
    payload = run_kernel_batch(seeds=[0, 1], max_steps=8, problem_id="kernel_case_v1", policy_id="rule_weighted_random_v1")
    out_path = export_batch_summary(tmp_path / "batch_summary.json", payload)
    exported = json.loads(out_path.read_text())

    assert exported["study_name"] == "vector_gs_kernel_batch_v1"
    assert exported["problem_id"] == "kernel_case_v1"
    assert exported["policy_id"] == "rule_weighted_random_v1"
    assert exported["seeds"] == [0, 1]
    assert exported["seed_count"] == 2
    assert exported["step_budget"] == 8
    assert exported["growth_limit"] == 4
    assert len(exported["runs"]) == 2
    assert all(record["step_budget"] == 8 for record in exported["runs"])
    assert "aggregate_metrics" in exported
    assert "completion_rate" in exported["aggregate_metrics"]
    assert "benchmark_completion_rate" in exported["aggregate_metrics"]
    assert "benchmark_complete_run_count" in exported["aggregate_metrics"]
    assert "support_connected_run_count" in exported["aggregate_metrics"]
    assert "geometrically_valid_run_count" in exported["aggregate_metrics"]
    assert "invalidity_reason_counts" in exported["aggregate_metrics"]
    assert "termination_reason_counts" in exported["aggregate_metrics"]
    assert "mean_growth_steps" in exported["aggregate_metrics"]
    assert "mean_closure_steps" in exported["aggregate_metrics"]
    assert "closure_start_step_distribution" in exported["aggregate_metrics"]
    assert "phase_transition_counts" in exported["aggregate_metrics"]
    assert "member_force_classification_valid_run_count" in exported["aggregate_metrics"]
    assert "total_tension_member_count" in exported["aggregate_metrics"]
    assert "total_compression_member_count" in exported["aggregate_metrics"]
    assert "total_unknown_member_count" in exported["aggregate_metrics"]
    assert all("final_phase" in record for record in exported["runs"])
    assert all("growth_step_count" in record for record in exported["runs"])
    assert all("closure_step_count" in record for record in exported["runs"])
    assert set(exported["aggregate_metrics"]["entropy_class_counts"]) == {
        "convergence", "stagnation", "divergence"
    }
    assert "maximum_front_count" in exported["aggregate_metrics"]
    assert "final_front_count" in exported["aggregate_metrics"]
    assert all("entropy_trajectory" in record["final_metrics"] for record in exported["runs"])


def test_kernel_cli_exports_step_budget_to_run_and_batch_artifacts(tmp_path, monkeypatch):
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "run_vector_gs_kernel_v1.py"
    module = runpy.run_path(str(script_path), run_name="vector_gs_kernel_cli_test")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(script_path),
            "--runs",
            "1",
            "--steps",
            "3",
            "--growth-limit",
            "1",
            "--policy-id",
            "rule_uniform_random_v1",
            "--output-dir",
            str(tmp_path),
        ],
    )

    module["main"]()

    run_path = next(tmp_path.glob("*_seed_0/kernel_run.json"))
    summary_path = next(tmp_path.glob("*_batch_summary.json"))
    run_payload = json.loads(run_path.read_text())
    assert run_payload["step_budget"] == 3
    assert run_payload["termination_reason"] == "step_budget_exhausted"
    assert json.loads(summary_path.read_text())["step_budget"] == 3
    assert json.loads(summary_path.read_text())["growth_limit"] == 1


def test_run_kernel_episode_threads_policy_id_to_engine(monkeypatch):
    captured = {}

    class StubKernel:
        def __init__(
            self,
            *,
            seed,
            policy_id,
            growth_limit,
            rule_parameter_configuration,
        ):
            captured["seed"] = seed
            captured["policy_id"] = policy_id
            captured["rule_parameter_configuration"] = rule_parameter_configuration
            self.growth_limit = 4 if growth_limit is None else growth_limit

        def run(self, assembly, max_steps):
            captured["max_steps"] = max_steps
            return assembly, []

    monkeypatch.setattr(kernel_experiments, "VectorGSKernelV1", StubKernel)

    episode = run_kernel_episode(seed=3, max_steps=5, policy_id="rule_uniform_random_v1")

    assert captured == {
        "seed": 3,
        "policy_id": "rule_uniform_random_v1",
        "rule_parameter_configuration": None,
        "max_steps": 5,
    }
    assert episode["policy_id"] == "rule_uniform_random_v1"


def test_run_kernel_episode_rejects_unknown_policy():
    with pytest.raises(ValueError, match="Unsupported kernel policy_id"):
        run_kernel_episode(seed=0, max_steps=4, policy_id="unknown_policy_v1")


def test_diversity_episode_records_scenario_identity_and_is_deterministic():
    first = run_kernel_episode(
        seed=7,
        max_steps=12,
        scenario_builder=make_michell_diversity_cantilever_scenario,
        policy_id="rule_uniform_random_v1",
    )
    second = run_kernel_episode(
        seed=7,
        max_steps=12,
        scenario_builder=make_michell_diversity_cantilever_scenario,
        policy_id="rule_uniform_random_v1",
    )

    assert first["problem_id"] == "michell_diversity_cantilever_v1"
    assert first["scenario_name"] == "michell_diversity_cantilever_v1"
    assert first["trace"] == second["trace"]
    assert first["assembly"].to_data() == second["assembly"].to_data()
