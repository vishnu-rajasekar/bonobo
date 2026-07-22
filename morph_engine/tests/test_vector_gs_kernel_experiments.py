import json
import hashlib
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
from morph_engine.vector_gs_kernel_v1.rules import ActionProposal
from morph_engine.vector_gs_kernel_v1 import NeutralProposalPolicy
from morph_engine.vector_gs_kernel_v1.metrics import compute_kernel_metrics
from morph_engine.vector_gs_kernel_v1.learning import MINIMAL_TABULAR_Q_POLICY_ID
from morph_engine.vector_gs_kernel_v1.learning import TabularQLearner
from morph_engine.vector_gs_kernel_v1.learning import observation_action_reward_schema


ACTION_PROPOSAL_ARTIFACT_DIR = (
    Path(__file__).resolve().parents[2] / "experiments" / "vector_gs_action_proposals_v1"
)
SEMANTIC_FAMILY_ARTIFACT_DIR = (
    Path(__file__).resolve().parents[2] / "experiments" / "vector_gs_semantic_families_v1"
)
NEUTRAL_POLICY_ARTIFACT_DIR = (
    Path(__file__).resolve().parents[2] / "experiments" / "vector_gs_neutral_policies_v1"
)


def _write_neutral_policy_artifact(name, payload):
    NEUTRAL_POLICY_ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    path = NEUTRAL_POLICY_ARTIFACT_DIR / name
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return path


def _neutral_proposal(proposal_id, family, target, entropy):
    return ActionProposal(
        proposal_id=proposal_id,
        rule_family=family,
        rule_name=family,
        target_nodes=[target],
        parameters={},
        phase="grow",
        front_count_before=2,
        predicted_front_count_after=2 + entropy,
        entropy_rate=float(entropy),
        validity=True,
        weight=1,
    )


def test_neutral_policy_contract_determinism_baseline_and_relabel_invariance():
    import random

    policy_ids = [
        "gdgs_node_rule_uniform_v1",
        "proposal_instance_uniform_v1",
        "entropy_convergent_v1",
        "entropy_stagnant_v1",
    ]
    proposals = [
        _neutral_proposal("a-create", "creation", "a", 1),
        _neutral_proposal("a-connect", "connectivity", "a", -1),
        _neutral_proposal("b-split", "modification", "b", 0),
    ]
    relabeled = [
        _neutral_proposal(item.proposal_id, item.rule_family, {"a": "z", "b": "q"}[item.target_node_ids[0]], int(item.entropy_rate))
        for item in proposals
    ]
    decisions = {}
    relabel_checks = {}
    for policy_id in policy_ids:
        first_policy = NeutralProposalPolicy(policy_id)
        first = first_policy.select("grow", proposals, random.Random(19))
        second = NeutralProposalPolicy(policy_id).select("grow", proposals, random.Random(19))
        renamed = NeutralProposalPolicy(policy_id).select("grow", relabeled, random.Random(19))
        assert first.proposal_id == second.proposal_id
        assert first.rule_family == renamed.rule_family
        assert first.validity
        assert first_policy.last_explanation["goal_score"] is None
        def selection_sequence():
            sequence_policy = NeutralProposalPolicy(policy_id)
            sequence_rng = random.Random(19)
            return [
                sequence_policy.select(
                    "grow", proposals, sequence_rng
                ).proposal_id
                for _ in range(5)
            ]

        first_sequence = selection_sequence()
        second_sequence = selection_sequence()
        assert first_sequence == second_sequence
        decisions[policy_id] = {
            "selected_proposal_id": first.proposal_id,
            "selected_rule_family": first.rule_family,
            "explanation": first_policy.last_explanation,
            "first_proposal_sequence": first_sequence,
            "second_proposal_sequence": second_sequence,
            "sequences_equal": first_sequence == second_sequence,
        }
        relabel_checks[policy_id] = {
            "original_rule_family": first.rule_family,
            "relabeled_rule_family": renamed.rule_family,
            "equal": first.rule_family == renamed.rule_family,
        }

    reference_seeds = [10, 48]
    expected = {
        "10": [
            "StartGeneration", "CreateNode", "SplitNode", "SplitNode",
            "ConnectTwoNodes", "CloseStructure",
        ],
        "48": [
            "StartGeneration", "CreateNode", "ExtendNode", "SplitNode",
            "SplitNode", "CloseStructure", "CloseStructure",
        ],
    }
    observed = {}
    for seed in reference_seeds:
        _, trace = VectorGSKernelV1(
            seed=seed,
            growth_limit=4,
            policy_id="gdgs_node_rule_uniform_v1",
        ).run(
            make_default_cantilever_scenario(), max_steps=30
        )
        observed[str(seed)] = [step["rule"] for step in trace if step["proposal"] is not None]
    assert observed == expected

    contract_path = _write_neutral_policy_artifact("policy-interface-contract.json", {
        "phase_id": "phase-04",
        "signature": "select(state, feasible_proposals, rng) -> ActionProposal",
        "policy_ids": policy_ids,
        "input_contract": "Only validity=true typed proposals; policy does not enumerate or realize rules.",
        "forbidden_inputs": ["invalid_proposals", "node_id_semantics", "absolute_coordinates", "scenario_names", "benchmark_completion_flags"],
        "goal_score": None,
    })
    trace_path = _write_neutral_policy_artifact("per-policy-decision-trace.json", {
        "phase_id": "phase-04", "seed": 19, "decisions": decisions,
    })
    baseline_path = _write_neutral_policy_artifact("baseline-equivalence.json", {
        "phase_id": "phase-04", "reference_phase": "phase-03",
        "baseline_commit": "9520a89131580c8802833507353eac0aa93b9ccb",
        "baseline_policy_id": "gdgs_node_rule_uniform_v1", "seeds": reference_seeds,
        "expected_rule_sequences": expected, "observed_rule_sequences": observed,
        "equivalent": observed == expected,
    })
    relabel_path = _write_neutral_policy_artifact("node-relabel-invariance.json", {
        "phase_id": "phase-04", "seed": 19, "mapping": {"a": "z", "b": "q"},
        "family_level_checks": relabel_checks,
        "all_equal": all(item["equal"] for item in relabel_checks.values()),
    })
    assert all(path.exists() for path in (contract_path, trace_path, baseline_path, relabel_path))


def test_neutral_policy_rejects_invalid_proposal_input_and_entropy_uses_declared_value_only():
    import random

    proposals = [
        _neutral_proposal("convergent", "creation", "a", -1),
        _neutral_proposal("stagnant", "modification", "b", 0),
    ]
    assert NeutralProposalPolicy("entropy_convergent_v1").select(None, proposals, random.Random(0)).proposal_id == "convergent"
    assert NeutralProposalPolicy("entropy_stagnant_v1").select(None, proposals, random.Random(0)).proposal_id == "stagnant"
    proposals[0].validity = False
    with pytest.raises(ValueError, match="only feasible"):
        NeutralProposalPolicy("proposal_instance_uniform_v1").select(None, proposals, random.Random(0))


def test_neutral_policy_singleton_selection_does_not_consume_rng():
    import random

    rng = random.Random(23)
    state_before = rng.getstate()
    selected = NeutralProposalPolicy("gdgs_node_rule_uniform_v1").select(
        None, [_neutral_proposal("only", "creation", "opaque", 1)], rng
    )

    assert selected.proposal_id == "only"
    assert rng.getstate() == state_before


def test_production_gdgs_policy_receives_multiple_feasible_proposals():
    kernel = VectorGSKernelV1(
        seed=10,
        growth_limit=4,
        policy_id="gdgs_node_rule_uniform_v1",
    )
    delegate = kernel.policy
    proposal_counts = []

    class RecordingPolicy:
        last_explanation = None

        def select(self, state, feasible_proposals, rng):
            proposal_counts.append(len(feasible_proposals))
            selected = delegate.select(state, feasible_proposals, rng)
            self.last_explanation = delegate.last_explanation
            return selected

    kernel.policy = RecordingPolicy()
    assembly = make_default_cantilever_scenario()
    assembly.state = GenerationState.GO
    proposal, _ = kernel._growth_selection(assembly)

    assert proposal is not None
    assert proposal_counts and proposal_counts[0] > 1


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
            "StartGeneration", "CreateNode", "CreateNode", "SplitNode", "ConnectTwoNodes",
            "CloseStructure", "CloseStructure",
        ],
        "48": [
            "StartGeneration", "CreateNode", "CreateNode", "CreateNode",
            "SplitNode", "CloseStructure", "CloseStructure",
        ],
    }
    expected_proposal_order = [
        ["CreateNode", ["0"]],
        ["SplitNode", ["0"]],
        ["CreateNode", ["1"]],
        ["SplitNode", ["1"]],
        ["CreateNode", ["2"]],
        ["SplitNode", ["2"]],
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


def test_topology_signature_is_invariant_to_node_relabeling():
    episode = run_kernel_episode(seed=7, max_steps=12, policy_id="proposal_instance_uniform_v1")
    relabeled = episode["assembly"].clone()
    mapping = {node.node_id: "renamed-" + str(index)
               for index, node in enumerate(reversed(relabeled.nodes))}
    for node in relabeled.nodes:
        node.node_id = mapping[node.node_id]
    for member in relabeled.members:
        member.start_node = mapping[member.start_node]
        member.end_node = mapping[member.end_node]
    assert (compute_kernel_metrics(episode["assembly"], episode["trace"])["topology_signature"] ==
            compute_kernel_metrics(relabeled, episode["trace"])["topology_signature"])


def test_phase_05_reference_batch_has_paired_complete_frozen_evidence():
    root = Path(__file__).resolve().parents[2] / "experiments" / "vector_gs_neutral_prior_v1"
    manifest = json.loads((root / "experiment_manifest.json").read_text())
    assert manifest["phase_id"] == "phase-05"
    assert manifest["seeds"] == list(range(100))
    assert len(manifest["policy_ids"]) == 4
    assert manifest["matched_seeds"] is True
    assert manifest["determinism_passed"] is True
    assert len(manifest["run_files"]) == 400
    assert all(not item["triggered"] for item in manifest["stop_conditions"])
    for item in manifest["run_files"] + manifest["artifact_inventory"]:
        relative = item["path"].split("vector_gs_neutral_prior_v1/", 1)[1]
        assert hashlib.sha256((root / relative).read_bytes()).hexdigest() == item["sha256"]
    summary = json.loads((root / "four-policy-aggregate-summary.json").read_text())
    assert summary["valid_non_isomorphic_topology_count"] >= 2
    paired = json.loads((root / "paired-statistical-comparison.json").read_text())
    assert paired["comparisons"]
    assert all(row["paired_seed_count"] == 100 for row in paired["comparisons"])
    metrics = {row["metric"] for row in paired["comparisons"]}
    assert {
        "completion", "equilibrium_valid", "geometry_valid", "support_connected",
        "proposal_count", "effective_branching", "depth", "closure_occurred",
        "closure_timing_step_or_censored_13", "front_trajectory_area",
        "maximum_front_count", "final_front_count", "topology_signature",
        "rule_sequence_signature", "degree_distribution_mean", "total_member_length",
        "maximum_member_length", "member_length_distribution_standard_deviation",
        "support_path_count", "crossing_count", "valence_mean",
        "angle_distribution_mean_degrees", "termination_reason",
        "entropy_class_count_convergence", "entropy_class_count_stagnation",
        "entropy_class_count_divergence", "rule_family_count_CreateNode",
        "rule_family_count_CloseStructure",
    } <= metrics
    assert all("confidence_interval_95" in row for row in paired["comparisons"])
    assert all("cohen_dz" in row or "effect_size" in row for row in paired["comparisons"])
    assert summary["completion_and_closure_failures"]["no_valid_closure_counts"]
    assert summary["negative_or_null_results"]
    assert summary["limitations"]
    assert "no winner" in summary["conclusion"]
    records = json.loads((root / "per-run-records.json").read_text())
    observed_nontrivial_branching = False
    for record in records:
        decisions = [step["policy_decision"] for step in record["trace"]
                     if step.get("proposal") is not None and "policy_decision" in step]
        counts = [decision["feasible_proposal_count"] for decision in decisions]
        assert counts
        assert all(count > 0 for count in counts)
        assert record["proposal_count"] == sum(counts)
        assert record["effective_branching"] == pytest.approx(sum(counts) / len(counts))
        observed_nontrivial_branching |= any(count > 1 for count in counts)
    assert observed_nontrivial_branching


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
            "4",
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
    assert json.loads(summary_path.read_text())["growth_limit"] == 4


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
def test_phase_six_guidance_artifacts_are_complete_and_explicit():
    root = Path(__file__).resolve().parents[2] / "experiments" / "vector_gs_guidance_engine_v1"
    expected = {
        "guidance-goal-module-api.json",
        "strategy-decision-traces.json",
        "mutation-audit.json",
        "neutral-equivalence.json",
        "relabel-invariance.json",
    }
    assert {path.name for path in root.glob("*.json")} == expected
    payloads = {name: json.loads((root / name).read_text()) for name in expected}
    assert all(payload["phase_id"] == "phase-06" for payload in payloads.values())
    assert payloads["guidance-goal-module-api.json"]["mutation_free"] is True
    traces = payloads["strategy-decision-traces.json"]
    assert {item["strategy"] for item in traces["strategies"]} == {
        "hard_constraint_mask", "greedy_score", "weighted_stochastic_score", "lexicographic"
    }
    assert all(item["input"] == "feasible_only" for item in traces["strategies"])
    assert traces["trace_schema"]["proposal_level"] is True
    assert traces["trace_schema"]["selected_proposal_recorded"] is True
    expected_result_fields = {
        "value_before",
        "predicted_value_after",
        "delta",
        "violation",
        "explanation",
    }
    assert set(traces["trace_schema"]["evaluation_result_fields"]) == expected_result_fields
    for strategy_trace in traces["strategies"]:
        assert strategy_trace["selected_proposal_id"]
        assert strategy_trace["proposal_evaluations"]
        for proposal_record in strategy_trace["proposal_evaluations"]:
            assert proposal_record["proposal_id"]
            assert proposal_record["evaluations"]
            for result in proposal_record["evaluations"].values():
                assert set(result) == expected_result_fields
                assert isinstance(result["violation"], bool)
                assert result["explanation"]
    mutation_audit = payloads["mutation-audit.json"]
    assert mutation_audit["callback_isolation"] == "deepcopy_per_callback"
    assert mutation_audit["adversarial_mutation_attempted"] is True
    assert mutation_audit["serialized_state_unchanged"] is True
    assert mutation_audit["canonical_graph_unchanged"] is True
    assert mutation_audit["proposal_set_unchanged"] is True
    assert mutation_audit["rng_state_unchanged"] is True
    assert mutation_audit["evaluation_results_traceable"] is True
    assert payloads["neutral-equivalence.json"]["selected_proposal_equal"] is True
    assert "rng_state_equal" not in payloads["neutral-equivalence.json"]
    assert payloads["relabel-invariance.json"]["node_identifiers_consumed"] is False


def test_phase_seven_member_length_artifacts_are_paired_complete_and_hashed():
    root = Path(__file__).resolve().parents[2] / "experiments" / "vector_gs_member_length_v1"
    manifest = json.loads((root / "experiment_manifest.json").read_text())
    assert manifest["phase_id"] == "phase-07"
    assert manifest["seeds"] == list(range(100))
    assert manifest["strategy_ids"] == ["neutral", "hard_mask", "soft_greedy", "soft_stochastic"]
    assert manifest["matched_seeds"] is True and manifest["determinism_passed"] is True
    assert {
        item["comparator_id"] for item in manifest["determinism_checks"]
    } == set(manifest["strategy_ids"])
    assert all(
        item["seed"] == 0
        and item["canonical_record_equal_excluding_runtime"] is True
        for item in manifest["determinism_checks"]
    )
    assert len(manifest["run_files"]) == 400
    assert all(not item["triggered"] for item in manifest["stop_conditions"])
    records = json.loads((root / "per-run-and-aggregate-records.json").read_text())
    assert len(records["runs"]) == 400
    assert {(row["comparator_id"], row["seed"]) for row in records["runs"]} == {
        (strategy, seed) for strategy in manifest["strategy_ids"] for seed in range(100)
    }
    hard_rows = [
        row for row in records["runs"]
        if row["comparator_id"] == "hard_mask"
    ]
    assert all(row["metrics"]["violation_count"] == 0 for row in hard_rows)
    assert all(row["metrics"]["violation_rate"] == 0.0 for row in hard_rows)
    closure_decisions = [
        step["policy_decision"]
        for row in hard_rows
        for step in row["trace"]
        if step.get("phase_before") == "close"
        and step.get("proposal") is not None
    ]
    assert closure_decisions
    assert all(
        decision["policy_id"] == "member_length_hard_mask_v1"
        and decision["strategy"] == "hard_constraint_mask"
        and decision["proposal_evaluations"]
        for decision in closure_decisions
    )
    prereg = json.loads((root / "preregistered-configuration.json").read_text())
    assert prereg["hard_definition"] == "L_i <= L_max"
    assert prereg["soft_definition"] == "sum(max(0,(L_i-L_max)/L_max)^2)"
    effects = json.loads((root / "paired-uncertainty-effect-size.json").read_text())
    assert effects["effects"] and all(item["paired_n"] == 100 for item in effects["effects"])
    effect_metrics = {item["metric"] for item in effects["effects"]}
    assert {"runtime_seconds", "topology_diversity"} <= effect_metrics
    assert all(
        "confidence_interval_95" in item
        and (
            "paired_standardized_effect" in item
            or "effect_size" in item
        )
        for item in effects["effects"]
    )
    failures = json.loads((root / "failure-dead-end-manifest.json").read_text())
    expected_failures = [row for row in records["runs"]
                         if row["metrics"]["dead_end"] or not row["metrics"]["completion"]]
    assert len(failures["records"]) == len(expected_failures)
    scale = json.loads((root / "scale-normalization-check.json").read_text())
    assert scale["rankings_preserved_modulo_ties"] is True
    assert scale["method"].startswith("actual uniformly scaled scenario")
    assert all(
        item["dimensionless_distribution_equal"]
        and item["rule_sequence_equal"]
        and item["semantic_ranking_equal_modulo_ties"]
        for item in scale["checks"]
    )
    for item in manifest["run_files"] + manifest["artifact_inventory"]:
        relative = item["path"].split("vector_gs_member_length_v1/", 1)[1]
        assert hashlib.sha256((root / relative).read_bytes()).hexdigest() == item["sha256"]


def test_phase_eight_single_goal_artifacts_are_paired_complete_and_hashed():
    root = Path(__file__).resolve().parents[2] / "experiments" / "vector_gs_single_goals_v1"
    manifest = json.loads((root / "experiment_manifest.json").read_text())
    assert manifest["phase_id"] == "phase-08"
    assert manifest["baseline_commit"] == "e5a65c65c128dc6bfc670ce8f88825d8b6a4b8dc"
    assert manifest["seeds"] == list(range(100))
    assert manifest["goal_ids"] == ["angle", "crossing", "load-path", "valence", "domain"]
    assert manifest["matched_seeds"] is True and manifest["determinism_passed"] is True
    assert len(manifest["run_files"]) == 500
    assert {(item["comparator_id"], item["seed"]) for item in manifest["run_files"]} == {
        (comparator, seed) for comparator in manifest["goal_ids"]
        for seed in range(100)
    }
    assert all(
        json.loads((root / item["path"].split("vector_gs_single_goals_v1/", 1)[1]).read_text())
        ["paired_neutral"]["comparator_id"] == "neutral"
        for item in manifest["run_files"]
    )
    assert all(not item["triggered"] for item in manifest["stop_conditions"])
    prereg = json.loads((root / "preregistered-goal-configurations.json").read_text())
    assert prereg["no_combined_goals"] is True and prereg["vector_backend_dimension"] == "2D"
    assert [item["goal_id"] for item in prereg["goals"]] == manifest["goal_ids"]
    paired = json.loads((root / "per-goal-paired-results.json").read_text())
    assert {item["goal_id"] for item in paired["effects"]} == set(manifest["goal_ids"])
    assert all(item["baseline_id"] == "neutral" and item["paired_n"] == 100
               and "confidence_interval_95" in item for item in paired["effects"])
    for goal_id in manifest["goal_ids"]:
        goal_effects = {item["metric"]: item for item in paired["effects"]
                        if item["goal_id"] == goal_id}
        assert {"runtime_seconds", "diversity", "goal_response",
                "total_load_path_efficiency"} <= set(goal_effects)
        assert all("confidence_interval_95" in goal_effects[metric]
                   for metric in ("runtime_seconds", "diversity", "goal_response"))
    invariance = json.loads((root / "invariance-report.json").read_text())
    assert all(item["classification"] == "pass" and item["node_relabel"]
               and item["translation"] and item["rotation"] and item["scale"]
               for item in invariance["checks"])
    domain_check = next(item for item in invariance["checks"]
                        if item["goal_id"] == "domain")
    assert domain_check["rotation"] is True
    assert "90-degree planar rotation" in domain_check["evidence"]
    assert {path.name for path in root.glob("goal-*-paired.png")} == {
        "goal-angle-paired.png", "goal-crossing-paired.png", "goal-load-path-paired.png",
        "goal-valence-paired.png", "goal-domain-paired.png",
    }
    for item in manifest["run_files"] + manifest["artifact_inventory"]:
        relative = item["path"].split("vector_gs_single_goals_v1/", 1)[1]
        assert hashlib.sha256((root / relative).read_bytes()).hexdigest() == item["sha256"]


def test_phase_nine_multiobjective_artifacts_report_partial_sensitivity_and_replay_contract():
    root = Path(__file__).resolve().parents[2] / "experiments" / "vector_gs_multiobjective_v1"
    manifest = json.loads((root / "experiment_manifest.json").read_text())
    assert manifest["phase_id"] == "phase-09"
    assert manifest["baseline_commit"] == "7c171c471bf8dd1116706fc3f83ddea03ef7e313"
    assert manifest["strategy_ids"] == [
        "neutral", "weighted_sum", "lexicographic", "hard_soft", "pareto_filter"]
    assert manifest["seeds"] == list(range(100)) and manifest["matched_seeds"] is True
    assert manifest["determinism_passed"] is True and len(manifest["run_files"]) == 500
    assert all(item["comparator_id"] in manifest["strategy_ids"]
               for item in manifest["run_files"])
    assert {(item["comparator_id"], item["seed"]) for item in manifest["run_files"]} == {
        (strategy, seed) for strategy in manifest["strategy_ids"] for seed in range(100)}
    prereg = json.loads((root / "preregistered-strategy-weights.json").read_text())
    assert prereg["frozen_before_batch"] is True
    assert len(prereg["weighted_sum_grid"]) == 3
    assert prereg["lexicographic_orderings"] == [["length", "load_path"],
                                                  ["load_path", "length"]]
    assert "none is universal" in prereg["non_universality_statement"]
    sensitivity = json.loads((root / "weight-sensitivity.json").read_text())
    assert sensitivity["post_hoc_selection"] is False
    assert {(row["strategy_id"], row["variant_index"]) for row in sensitivity["results"]} == {
        ("weighted_sum", 0), ("weighted_sum", 1), ("weighted_sum", 2),
        ("lexicographic", 0), ("lexicographic", 1)}
    assert all(row["n"] == row["paired_neutral_n"] == len(row["assigned_seeds"])
               for row in sensitivity["results"])
    for row in sensitivity["results"]:
        assert row["assigned_seeds"] == [
            seed for seed in range(100)
            if seed % row["variant_count"] == row["variant_index"]
        ]
        assert {effect["metric"] for effect in row["paired_effects_vs_matched_neutral"]} == {
            "member_length_objective", "total_load_path_objective",
            "completion", "validity", "dead_end",
        }
    alternatives = json.loads((root / "pareto-alternatives.json").read_text())
    assert len(alternatives["by_seed"]) == 100
    assert alternatives["deduplication_identity"] == [
        "member_length_objective", "total_load_path_objective", "topology_signature"]
    for row in alternatives["by_seed"]:
        assert row["verified_completed_alternative_count"] == len(
            row["verified_completed_alternatives"])
        assert row["admissible_incomplete_partial_outcome_count"] == len(
            row["admissible_incomplete_partial_outcomes"])
        for alternative in (row["verified_completed_alternatives"]
                            + row["admissible_incomplete_partial_outcomes"]):
            assert alternative["topology_signature"]
            assert alternative["equivalent_run_evidence"]
            assert all(evidence["run_path"].endswith(".json")
                       and len(evidence["run_sha256"]) == 64
                       for evidence in alternative["equivalent_run_evidence"])
        completed_keys = {
            (tuple(item["objectives"]), item["topology_signature"])
            for item in row["verified_completed_alternatives"]
        }
        partial_keys = {
            (tuple(item["objectives"]), item["topology_signature"])
            for item in row["admissible_incomplete_partial_outcomes"]
        }
        assert len(completed_keys) == row["verified_completed_alternative_count"]
        assert len(partial_keys) == row["admissible_incomplete_partial_outcome_count"]
    uncertainty = json.loads((root / "paired-uncertainty.json").read_text())
    assert "never pooled" in uncertainty["method"]
    assert all(row["paired_n"] == len(row["assigned_seeds"])
               and len(row["confidence_interval_95"]) == 2
               for row in uncertainty["effects"])
    failure = json.loads((root / "failure-manifest.json").read_text())
    assert failure["evidence_classification"] == "negative_partial_structure_evidence"
    assert failure["summary"] == {
        "run_count": 500, "verified_completed_count": 1, "incomplete_count": 499,
        "guided_run_count": 400, "guided_verified_completed_count": 0,
        "guided_completion_rate": 0.0,
    }
    assert manifest["outcome_classification"] == "negative_partial_structure_evidence"
    assert manifest["completion_summary"] == failure["summary"]
    provenance = json.loads((root / "screenshot-provenance.json").read_text())
    assert provenance["seed"] == 88
    assert provenance["classification"] == "incomplete_partial_comparison"
    assert len(provenance["panels"]) == 2
    assert all(panel["completion"] is False for panel in provenance["panels"])
    invariance = json.loads((root / "objective-invariance.json").read_text())
    assert all(row["node_relabel"] and row["scale"] for row in invariance["checks"])
    assert sum(row["path"].endswith("artifact-sha256.json")
               for row in manifest["artifact_inventory"]) == 1
    artifact_hashes = json.loads((root / "artifact-sha256.json").read_text())
    assert not any(row["path"].endswith("artifact-sha256.json")
                   for row in artifact_hashes["files"])
    for item in manifest["run_files"] + manifest["artifact_inventory"]:
        relative = item["path"].split("vector_gs_multiobjective_v1/", 1)[1]
        assert hashlib.sha256((root / relative).read_bytes()).hexdigest() == item["sha256"]


def test_phase_nine_pareto_policy_retains_feasible_alternatives_deterministically():
    first = kernel_experiments.run_multiobjective_episode(seed=0, strategy_id="pareto_filter")
    second = kernel_experiments.run_multiobjective_episode(seed=0, strategy_id="pareto_filter")
    first.pop("runtime_seconds"); second.pop("runtime_seconds")
    assert first == second
    decisions = [entry["policy_decision"] for entry in first["trace"]
                 if entry.get("policy_decision", {}).get("policy_id") == "multiobjective_pareto_filter_v1"]
    assert decisions
    assert all(decision["selected_proposal_id"] in decision["retained_alternative_ids"]
               for decision in decisions if decision["selected_proposal_id"] is not None)
    assert any(len(decision["retained_alternative_ids"]) > 1 for decision in decisions)


def test_phase_nine_alternative_deduplication_uses_objectives_and_topology():
    def row(length, load_path, topology, strategy):
        return {
            "comparator_id": strategy,
            "metrics": {
                "member_length_objective": length,
                "total_load_path_objective": load_path,
                "diversity_signature": topology,
            },
        }

    rows = [
        row(1.0, 2.0, "topology-a", "weighted_sum"),
        row(1.0, 2.0, "topology-a", "lexicographic"),
        row(1.0, 2.0, "topology-b", "hard_soft"),
        row(1.0, 3.0, "topology-a", "pareto_filter"),
    ]
    retained = kernel_experiments.deduplicate_objective_topology_alternatives(rows)
    assert retained == [rows[0], rows[2], rows[3]]
    missing = row(1.0, 2.0, None, "neutral")
    with pytest.raises(ValueError, match="topology signature"):
        kernel_experiments.deduplicate_objective_topology_alternatives([missing])


def test_phase_six_neutral_traces_match_all_phase_five_reference_runs():
    experiment_root = Path(__file__).resolve().parents[2] / "experiments"
    phase_five_root = experiment_root / "vector_gs_neutral_prior_v1"
    phase_six_root = experiment_root / "vector_gs_guidance_engine_v1"
    reference_records = json.loads(
        (phase_five_root / "per-run-records.json").read_text()
    )
    mismatches = []
    for reference in reference_records:
        current = run_kernel_episode(
            seed=reference["seed"],
            max_steps=reference["step_budget"],
            policy_id=reference["comparator_id"],
        )
        if current["trace"] != reference["trace"]:
            mismatches.append(
                {
                    "seed": reference["seed"],
                    "policy_id": reference["comparator_id"],
                }
            )

    policy_ids = sorted(
        {record["comparator_id"] for record in reference_records}
    )
    seeds = sorted({record["seed"] for record in reference_records})
    payload = {
        "phase_id": "phase-06",
        "reference_phase": "phase-05",
        "reference_run_count": len(reference_records),
        "policy_ids": policy_ids,
        "seeds": seeds,
        "trace_comparison": "exact serialized trace equality",
        "selected_proposal_equal": not mismatches,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
        "all_traces_equal": not mismatches,
    }
    phase_six_root.mkdir(parents=True, exist_ok=True)
    (phase_six_root / "neutral-equivalence.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n"
    )

    assert len(reference_records) == 400
    assert len(policy_ids) == 4
    assert len(seeds) == 100
    assert not mismatches


def test_phase_ten_compact_contract_excludes_identity_geometry_and_equilibrium_reward():
    schema = observation_action_reward_schema()
    assert schema["policy_id"] == "minimal_tabular_q_v1"
    assert schema["observation_fields"] == [
        "active_front_count", "entropy_class", "rule_family_availability",
        "normalized_distance_to_support", "length_violation",
        "load_path_increment", "closure_availability",
    ]
    assert schema["equilibrium_reward"] is False
    assert set(schema["excluded_fields"]) == {
        "node_ids", "absolute_coordinates", "complete_adjacency",
        "scenario_names", "benchmark_flags",
    }


def test_phase_ten_evaluation_is_seed_deterministic_and_uses_feasible_actions():
    learner = TabularQLearner()
    first = kernel_experiments.run_minimal_rl_episode(
        seed=2000, policy_id=MINIMAL_TABULAR_Q_POLICY_ID, learner=learner)
    second = kernel_experiments.run_minimal_rl_episode(
        seed=2000, policy_id=MINIMAL_TABULAR_Q_POLICY_ID, learner=learner)
    first.pop("runtime_seconds"); second.pop("runtime_seconds")
    assert first == second
    selected = [step for step in first["trace"] if step.get("proposal")]
    assert selected
    assert all(step["proposal"]["validity"] for step in selected)


def test_phase_ten_learned_terminal_reward_reaches_final_q_update_once():
    learner = TabularQLearner()
    row = kernel_experiments.run_minimal_rl_episode(
        seed=2000, policy_id=MINIMAL_TABULAR_Q_POLICY_ID,
        learner=learner, learn=True)
    components = row["reward_record"]["reward_components"]
    assert row["metrics"]["dead_end"] is True
    assert sum(item["dead_end_penalty"] for item in components) == 2.0
    assert sum(item["completion_bonus"] for item in components) == 0.0
    assert learner.update_count == len(components)
    assert components[-1]["dead_end_penalty"] == 2.0
    assert sum(bool(item["dead_end_penalty"]) for item in components) == 1


def test_phase_ten_frozen_splits_are_pairwise_disjoint_and_transfer_is_held_out():
    train = set(kernel_experiments.PHASE_10_TRAINING_SEEDS)
    validation = set(kernel_experiments.PHASE_10_VALIDATION_SEEDS)
    held_out = set(kernel_experiments.PHASE_10_HELD_OUT_SEEDS)
    assert not train & validation and not train & held_out and not validation & held_out
    row = kernel_experiments.run_minimal_rl_episode(
        seed=2050, policy_id=MINIMAL_TABULAR_Q_POLICY_ID,
        learner=TabularQLearner(), scenario_builder=make_michell_diversity_cantilever_scenario)
    assert row["problem_id"] != kernel_experiments.run_minimal_rl_episode(
        seed=2050, policy_id=MINIMAL_TABULAR_Q_POLICY_ID,
        learner=TabularQLearner())["problem_id"]


def test_phase_ten_artifacts_are_hashed_stratified_and_report_negative_completion_result():
    root = Path(__file__).resolve().parents[2] / "experiments" / "vector_gs_minimal_rl_v1"
    manifest = json.loads((root / "experiment_manifest.json").read_text())
    assert manifest["phase_id"] == "phase-10"
    assert manifest["determinism_passed"] is True
    assert len(manifest["run_files"]) == 400
    assert len({(row["policy_id"], row["seed"]) for row in manifest["run_files"]}) == 400
    for row in manifest["run_files"] + manifest["artifact_inventory"]:
        relative = row["path"].split("vector_gs_minimal_rl_v1/", 1)[1]
        artifact = root / relative
        assert artifact.is_file()
        assert hashlib.sha256(artifact.read_bytes()).hexdigest() == row["sha256"]

    records = []
    for item in manifest["run_files"]:
        relative = item["path"].split("vector_gs_minimal_rl_v1/", 1)[1]
        records.append(json.loads((root / relative).read_text()))
    for record in records:
        components = record["reward_record"]["reward_components"]
        expected_dead_end = 2.0 if record["metrics"]["dead_end"] else 0.0
        expected_completion = 5.0 if record["metrics"]["completion"] else 0.0
        assert sum(item["dead_end_penalty"] for item in components) == expected_dead_end
        assert sum(item["completion_bonus"] for item in components) == expected_completion
        assert sum(bool(item["dead_end_penalty"]) for item in components) <= 1
        assert sum(bool(item["completion_bonus"]) for item in components) <= 1

    comparison = json.loads((root / "held-out-paired-comparison.json").read_text())
    assert set(comparison["scenario_summaries"]) == {
        "held_out_reference_geometry", "held_out_reaction_geometry",
    }
    assert all(
        summary[policy_id]["run_count"] == 50
        for summary in comparison["scenario_summaries"].values()
        for policy_id in comparison["policy_ids"]
    )
    assert comparison["transfer_scope"]["not_demonstrated"] == "starting-topology transfer"

    negative = json.loads((root / "negative-result-record.json").read_text())
    assert negative["negative_result"] is True
    assert negative["learned_completion_rate"] == 0.04
    assert negative["neutral_completion_rate"] == 0.01
    assert negative["paired_completion_difference_95pct"][0] <= 0.0
    assert negative["paired_completion_difference_95pct"][1] >= 0.0
    assert negative["completion_improvement_supported"] is False
    assert negative["completion_claimed"] is False
    assert negative["topology_transfer_claimed"] is False
    assert negative["partial_objective_response"]["claim_scope"] == "incomplete partial structures only"
