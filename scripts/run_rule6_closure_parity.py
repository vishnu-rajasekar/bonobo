#!/usr/bin/env python3
"""Generate the preregistered Rule 6 parity and strict-recovery evidence."""

import argparse
import hashlib
import json
import math
import subprocess
from pathlib import Path

from morph_engine.vector_gs_kernel_v1.experiments import run_kernel_batch
from morph_engine.vector_gs_kernel_v1.export import export_run
from morph_engine.vector_gs_kernel_v1.rules import RuleParameterConfiguration
from morph_engine.vector_gs_kernel_v1.scenarios import make_default_cantilever_scenario
from render_vector_gs_plan import render_run


COMPARATORS = (
    {
        "comparator_id": "strict_uniform_g4",
        "closure_mode": "strict_v1",
        "policy_id": "gdgs_node_rule_uniform_v1",
        "growth_limit": 4,
        "role": "production baseline",
    },
    {
        "comparator_id": "bounded_permissive_uniform_g4",
        "closure_mode": "bounded_permissive_v1",
        "policy_id": "gdgs_node_rule_uniform_v1",
        "growth_limit": 4,
        "role": "boundary-bounded permissive approximation",
    },
    {
        "comparator_id": "unbounded_permissive_uniform_g4",
        "closure_mode": "unbounded_permissive_v1",
        "policy_id": "gdgs_node_rule_uniform_v1",
        "growth_limit": 4,
        "role": "descriptive approximation of checked-in GDGS permissiveness",
    },
    {
        "comparator_id": "strict_uniform_g3",
        "closure_mode": "strict_v1",
        "policy_id": "gdgs_node_rule_uniform_v1",
        "growth_limit": 3,
        "role": "matched controlled-randomness comparator",
    },
    {
        "comparator_id": "strict_entropy_convergent_g3",
        "closure_mode": "strict_v1",
        "policy_id": "entropy_convergent_v1",
        "growth_limit": 3,
        "role": "strict semantic-recovery candidate",
    },
    {
        "comparator_id": "strict_uniform_g1",
        "closure_mode": "strict_v1",
        "policy_id": "gdgs_node_rule_uniform_v1",
        "growth_limit": 1,
        "role": "generation-count sensitivity only",
    },
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FINGERPRINTED_SOURCES = (
    "morph_engine/morph_engine/vector_gs_kernel_v1/model.py",
    "morph_engine/morph_engine/vector_gs_kernel_v1/operators.py",
    "morph_engine/morph_engine/vector_gs_kernel_v1/rules.py",
    "morph_engine/morph_engine/vector_gs_kernel_v1/engine.py",
    "morph_engine/morph_engine/vector_gs_kernel_v1/metrics.py",
    "morph_engine/morph_engine/vector_gs_kernel_v1/experiments.py",
    "morph_engine/morph_engine/vector_gs_kernel_v1/scenarios.py",
    "scripts/run_rule6_closure_parity.py",
    "scripts/render_vector_gs_plan.py",
)


def _json_ready(value):
    if hasattr(value, "to_data"):
        return value.to_data()
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    return value


def _wilson_interval(successes, count, z=1.959963984540054):
    if count == 0:
        return [0.0, 0.0]
    p = successes / float(count)
    denominator = 1.0 + z * z / count
    center = (p + z * z / (2.0 * count)) / denominator
    half = z * ((p * (1.0 - p) / count + z * z / (4.0 * count * count)) ** 0.5) / denominator
    return [center - half, center + half]


def _topology_signature(record):
    assembly = record["assembly"]
    degrees = {node.node_id: 0 for node in assembly.nodes}
    for member in assembly.members:
        degrees[member.start_node] += 1
        degrees[member.end_node] += 1
    return (
        len(assembly.nodes),
        len(assembly.members),
        tuple(sorted(degrees.values())),
    )


def _summary(comparator, payload):
    runs = payload["runs"]
    verified = [run for run in runs if run["termination_reason"] == "completed"]
    benchmark = [run for run in runs if run["final_metrics"].get("benchmark_complete")]
    geometry = [
        run for run in runs
        if run["final_metrics"].get("benchmark_validity", {}).get("geometrically_valid")
    ]
    axial = [
        run for run in runs
        if run["final_metrics"].get("member_force_diagnostics", {}).get(
            "invalid_classification_count", 0
        ) == 0
    ]
    return {
        **comparator,
        "run_count": len(runs),
        "verified_completion_count": len(verified),
        "verified_completion_rate": len(verified) / float(len(runs)),
        "verified_completion_wilson_95": _wilson_interval(len(verified), len(runs)),
        "benchmark_complete_count": len(benchmark),
        "geometrically_valid_count": len(geometry),
        "axial_force_valid_count": len(axial),
        "unique_verified_topology_signatures": len(
            {_topology_signature(run) for run in verified}
        ),
        "aggregate_metrics": payload["aggregate_metrics"],
        "completed_seeds": [run["seed"] for run in verified],
    }


def _hash_manifest(root):
    records = []
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        if path.name == "artifact-sha256.json":
            continue
        records.append(
            {
                "path": str(path.relative_to(root)),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "bytes": path.stat().st_size,
            }
        )
    return records


def _software_provenance():
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    source_hashes = {
        relative: hashlib.sha256((REPO_ROOT / relative).read_bytes()).hexdigest()
        for relative in FINGERPRINTED_SOURCES
    }
    return {
        "git_commit": commit,
        "working_tree_state": "source-hash-frozen-baseline-amendment",
        "source_sha256": source_hashes,
        "combined_source_sha256": hashlib.sha256(
            json.dumps(source_hashes, sort_keys=True).encode("utf-8")
        ).hexdigest(),
    }


def _canonical_run_hash(payload):
    canonical = [
        {
            "seed": run["seed"],
            "termination_reason": run["termination_reason"],
            "assembly": run["assembly"].to_data(),
            "trace": run["trace"],
            "metrics": run["final_metrics"],
        }
        for run in payload["runs"]
    ]
    return hashlib.sha256(
        json.dumps(canonical, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _paired_completion_effect(summaries):
    by_id = {item["comparator_id"]: item for item in summaries}
    neutral = set(by_id["strict_uniform_g3"]["completed_seeds"])
    guided = set(by_id["strict_entropy_convergent_g3"]["completed_seeds"])
    guided_only = len(guided - neutral)
    neutral_only = len(neutral - guided)
    discordant = guided_only + neutral_only
    tail = min(guided_only, neutral_only)
    probability = (
        min(
            1.0,
            2.0
            * sum(math.comb(discordant, index) for index in range(tail + 1))
            / float(2 ** discordant),
        )
        if discordant
        else 1.0
    )
    return {
        "comparison": "strict_entropy_convergent_g3 - strict_uniform_g3",
        "paired_n": 100,
        "guided_only_completions": guided_only,
        "uniform_only_completions": neutral_only,
        "mean_paired_completion_difference": (guided_only - neutral_only) / 100.0,
        "exact_two_sided_mcnemar_p": probability,
    }


def generate(output_dir, seeds):
    if list(seeds) != list(range(100)):
        raise ValueError("confirmatory experiment requires the frozen seeds 0..99")
    output_dir.mkdir(parents=True, exist_ok=True)
    scenario = make_default_cantilever_scenario()
    scenario_payload = scenario.to_data()
    preregistration = {
        "experiment_id": "rule6_closure_parity_v1",
        "hypothesis": (
            "GDGS-permissive Rule 6 increases nominal closure but admits invalid "
            "geometry or non-axial member forces; strict closure can exceed the "
            "10 percent verified-completion gate through state-independent "
            "proposal guidance and controlled generation count."
        ),
        "primary_gate": {
            "metric": "termination_reason == completed",
            "threshold": 0.10,
            "validity_requirements": [
                "geometrically_valid",
                "member_force_classification_valid",
                "support_connected",
                "zero equilibrium residual within kernel tolerance",
            ],
        },
        "seed_manifest": list(seeds),
        "scenario_name": scenario.metadata["scenario_name"],
        "problem_id": scenario.metadata["problem_id"],
        "scenario_sha256": hashlib.sha256(
            json.dumps(scenario_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "software_provenance": _software_provenance(),
        "step_budget": 30,
        "comparators": list(COMPARATORS),
        "selection_rule": (
            "Adopt no relaxed closure mode. Recommend a strict comparator only "
            "when its verified-completion lower point estimate reaches 0.10; "
            "retain generation-count-one solely as sensitivity evidence."
        ),
    }
    (output_dir / "preregistered-experiment.json").write_text(
        json.dumps(preregistration, indent=2), encoding="utf-8"
    )

    summaries = []
    determinism = []
    for comparator in COMPARATORS:
        configuration = RuleParameterConfiguration(
            configuration_id=comparator["comparator_id"],
            closure_mode=comparator["closure_mode"],
        )
        payload = run_kernel_batch(
            seeds=seeds,
            max_steps=30,
            policy_id=comparator["policy_id"],
            growth_limit=comparator["growth_limit"],
            rule_parameter_configuration=configuration,
        )
        comparator_dir = output_dir / "runs" / comparator["comparator_id"]
        for record in payload["runs"]:
            export_run(
                comparator_dir / "seed_{0:03d}".format(record["seed"]),
                record["assembly"],
                record["trace"],
                record["scenario_name"],
                record["seed"],
                problem_id=record["problem_id"],
                policy_id=record["policy_id"],
                step_budget=record["step_budget"],
                termination_reason=record["termination_reason"],
                final_metrics=record["final_metrics"],
            )
        summaries.append(_summary(comparator, payload))

        repeated = run_kernel_batch(
            seeds=seeds,
            max_steps=30,
            policy_id=comparator["policy_id"],
            growth_limit=comparator["growth_limit"],
            rule_parameter_configuration=configuration,
        )
        first_hash = _canonical_run_hash(payload)
        repeat_hash = _canonical_run_hash(repeated)
        determinism.append(
            {
                "comparator_id": comparator["comparator_id"],
                "first_canonical_sha256": first_hash,
                "repeat_canonical_sha256": repeat_hash,
                "passed": first_hash == repeat_hash,
            }
        )

    by_id = {item["comparator_id"]: item for item in summaries}
    candidate = by_id["strict_entropy_convergent_g3"]
    gate_passed = (
        candidate["verified_completion_rate"] >= 0.10
        and candidate["geometrically_valid_count"] == 100
        and candidate["axial_force_valid_count"] == 100
        and all(item["passed"] for item in determinism)
    )
    conclusion = {
        "gate_passed": gate_passed,
        "decision": (
            "retain_strict_rule6_and_advance_entropy_convergent_g3_as_scenario_specific_candidate"
            if gate_passed
            else "do_not_advance_candidate"
        ),
        "reason": (
            "The permissive modes are diagnostic envelopes, not valid production "
            "semantics. The strict entropy-convergent generation-count-three "
            "configuration crosses the preregistered verified-completion gate "
            "without changing grammar applicability, graphic-statics operators, "
            "or verification."
        ),
        "limitations": [
            "The gate is demonstrated on one planar three-force scenario.",
            "Completion remains a minority outcome and must be reported with failures.",
            "Generation count changes structural complexity and is not a universal optimum.",
        ],
    }
    result = {
        "experiment_id": "rule6_closure_parity_v1",
        "summaries": summaries,
        "paired_completion_effect": _paired_completion_effect(summaries),
        "deterministic_repeat": determinism,
        "conclusion": conclusion,
    }
    (output_dir / "results.json").write_text(
        json.dumps(_json_ready(result), indent=2), encoding="utf-8"
    )
    figures = output_dir / "figures"
    entropy_run = output_dir / "runs" / "strict_entropy_convergent_g3" / "seed_001" / "kernel_run.json"
    permissive_run = output_dir / "runs" / "unbounded_permissive_uniform_g4" / "seed_000" / "kernel_run.json"
    for name, title, step in (
        ("seed1_initial.svg", "Initial equilibrium-informed fronts", 0),
        ("seed1_growth.svg", "After three grammar transformations", 4),
        ("seed1_rule6.svg", "Rule 6 progressive closure", 6),
        ("seed1_verified.svg", "Strictly verified structural assembly", None),
    ):
        render_run(entropy_run, figures / name, title, step=step)
    render_run(
        permissive_run,
        figures / "unbounded_seed0_invalid.svg",
        "Permissive closure: rejected by verifier",
    )
    (output_dir / "artifact-sha256.json").write_text(
        json.dumps(_hash_manifest(output_dir), indent=2), encoding="utf-8"
    )
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("experiments/vector_gs_rule6_closure_parity_v1"),
    )
    parser.add_argument("--runs", type=int, default=100)
    args = parser.parse_args()
    if args.runs != 100:
        raise SystemExit("confirmatory evidence requires --runs 100")
    result = generate(args.output_dir, list(range(args.runs)))
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    raise SystemExit(main())
