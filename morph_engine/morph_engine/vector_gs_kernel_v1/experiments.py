from copy import deepcopy
from collections import Counter
from time import perf_counter

from .engine import GDGS_NODE_RULE_UNIFORM_POLICY_ID
from .engine import ENTROPY_CONVERGENT_POLICY_ID
from .engine import VectorGSKernelV1
from .metrics import compute_kernel_metrics
from .guidance import GREEDY_SCORE
from .guidance import HARD_CONSTRAINT_MASK
from .guidance import LEXICOGRAPHIC
from .guidance import WEIGHTED_STOCHASTIC_SCORE
from .guidance import GuidanceEngine
from .guidance import MemberLengthGoal
from .guidance import CrossingAvoidanceGoal, DesignDomainGoal, NodeAngleRangeGoal
from .guidance import NodeValenceRangeGoal, TotalLoadPathGoal
from .scenarios import make_default_cantilever_scenario
from .scenarios import make_michell_diversity_cantilever_scenario
from .learning import MINIMAL_TABULAR_Q_POLICY_ID
from .learning import TabularQLearner, TabularProposalPolicy
from .learning import characteristic_length, objective_values, transition_reward


DEFAULT_POLICY_ID = GDGS_NODE_RULE_UNIFORM_POLICY_ID

PHASE_10_POLICY_IDS = (
    GDGS_NODE_RULE_UNIFORM_POLICY_ID, ENTROPY_CONVERGENT_POLICY_ID,
    "member_length_hard_mask_v1", MINIMAL_TABULAR_Q_POLICY_ID,
)
PHASE_10_TRAINING_SEEDS = tuple(range(1000, 1100))
PHASE_10_VALIDATION_SEEDS = tuple(range(1100, 1125))
PHASE_10_HELD_OUT_SEEDS = tuple(range(2000, 2100))
PHASE_10_CHECKPOINTS = (25, 50, 75, 100)

MEMBER_LENGTH_STRATEGIES = (
    "neutral", "hard_mask", "soft_greedy", "soft_stochastic",
)

SINGLE_GOAL_IDS = ("angle", "crossing", "load-path", "valence", "domain")
MULTIOBJECTIVE_STRATEGY_IDS = (
    "neutral", "weighted_sum", "lexicographic", "hard_soft", "pareto_filter",
)
MULTIOBJECTIVE_WEIGHTS = ((0.75, 0.25), (0.5, 0.5), (0.25, 0.75))
MULTIOBJECTIVE_ORDERINGS = (("length", "load_path"), ("load_path", "length"))


def deduplicate_objective_topology_alternatives(rows):
    """Retain one deterministic representative per objective pair and topology.

    Strategy labels are deliberately absent from the identity: two policies that
    produce the same objective pair on the same unlabeled topology are evidence
    for one structural outcome, not two alternatives.
    """
    retained = []
    seen = set()
    for row in rows:
        metrics = row["metrics"]
        topology_signature = metrics.get("diversity_signature")
        if topology_signature is None:
            raise ValueError("multi-objective alternatives require a topology signature")
        key = (
            float(metrics["member_length_objective"]),
            float(metrics["total_load_path_objective"]),
            str(topology_signature),
        )
        if key not in seen:
            seen.add(key)
            retained.append(row)
    return retained


def make_single_goal(goal_id, assembly):
    characteristic = max(1e-12, sum((assembly.boundary["max"][i]-assembly.boundary["min"][i])**2 for i in range(2))**0.5)
    goals = {
        "angle": NodeAngleRangeGoal(25.0, 155.0),
        "crossing": CrossingAvoidanceGoal(hard=True),
        "load-path": TotalLoadPathGoal(characteristic),
        "valence": NodeValenceRangeGoal(1, 4),
        "domain": DesignDomainGoal(assembly.boundary, hard=True),
    }
    if goal_id not in goals: raise ValueError("unsupported single goal: {0}".format(goal_id))
    return goals[goal_id]


class _SingleGoalPolicy:
    def __init__(self, assembly, neutral_policy, goal_id):
        self.assembly = assembly; self.neutral_policy = neutral_policy; self.goal_id = goal_id
        self.engine = GuidanceEngine([make_single_goal(goal_id, assembly)], GREEDY_SCORE)
    def select(self, state, feasible_proposals, rng):
        selected = self.engine.select(self.assembly, feasible_proposals, rng)
        self.last_explanation = {"policy_id": "single_goal_{0}_v1".format(self.goal_id), **deepcopy(self.engine.last_trace)}
        return selected


def run_single_goal_episode(*, seed, goal_id=None, evaluation_goal_id=None,
                            max_steps=12, scenario_builder=None):
    assembly=(scenario_builder or make_default_cantilever_scenario)()
    kernel=VectorGSKernelV1(seed=int(seed), policy_id=DEFAULT_POLICY_ID)
    comparator_id = goal_id or "neutral"
    if goal_id is not None: kernel.policy=_SingleGoalPolicy(assembly,kernel.policy,goal_id)
    started = perf_counter()
    final,trace=kernel.run(assembly,max_steps=int(max_steps)); elapsed = perf_counter() - started
    metrics=compute_kernel_metrics(final,trace=trace)
    evaluated_goal_id = evaluation_goal_id if evaluation_goal_id is not None else goal_id
    goal = None if evaluated_goal_id is None else make_single_goal(evaluated_goal_id, final)
    goal_result = None if goal is None else goal.evaluate_state(final)
    return {"phase_id":"phase-08","seed":int(seed),"comparator_id":comparator_id,
            "problem_id":assembly.metadata.get("problem_id","kernel_scenario"),"step_budget":int(max_steps),
            "termination_reason":final.metadata.get("termination_reason"),"runtime_seconds":elapsed,"metrics":{
                "completion":bool(metrics.get("benchmark_complete")),"validity":bool(metrics.get("benchmark_validity",{}).get("geometrically_valid")),
                "dead_end":final.metadata.get("termination_reason") not in ("equilibrium_reached","completed"),
                "diversity_signature":metrics.get("topology_signature"),
                "total_load_path_efficiency": make_single_goal("load-path", final).evaluate_state(final)["value_before"],
                "crossing_count":metrics["crossing_count"],"valence_mean":metrics["valence_stats"]["mean"],
                "goal_response":goal_result},"trace":list(trace),"assembly":final.to_data()}


class _MultiObjectivePolicy:
    """Two-goal policy which consumes only kernel-filtered feasible proposals."""

    def __init__(self, assembly, neutral_policy, strategy_id, maximum_length, variant_index=0):
        if strategy_id not in MULTIOBJECTIVE_STRATEGY_IDS:
            raise ValueError("unsupported multi-objective strategy: {0}".format(strategy_id))
        self.assembly, self.neutral_policy, self.strategy_id = assembly, neutral_policy, strategy_id
        characteristic = max(1e-12, sum(
            (assembly.boundary["max"][i] - assembly.boundary["min"][i]) ** 2
            for i in range(2)) ** 0.5)
        if strategy_id == "weighted_sum":
            length_weight, load_weight = MULTIOBJECTIVE_WEIGHTS[variant_index % len(MULTIOBJECTIVE_WEIGHTS)]
            goals = (MemberLengthGoal(maximum_length, weight=length_weight),
                     TotalLoadPathGoal(characteristic, weight=load_weight))
            mode = GREEDY_SCORE
        elif strategy_id == "lexicographic":
            ordering = MULTIOBJECTIVE_ORDERINGS[variant_index % len(MULTIOBJECTIVE_ORDERINGS)]
            goal_by_name = {"length": MemberLengthGoal(maximum_length),
                            "load_path": TotalLoadPathGoal(characteristic)}
            goals = tuple(goal_by_name[name] for name in ordering)
            mode = LEXICOGRAPHIC
        elif strategy_id == "hard_soft":
            goals = (MemberLengthGoal(maximum_length, hard=True),
                     TotalLoadPathGoal(characteristic))
            mode = GREEDY_SCORE
        else:
            goals = (MemberLengthGoal(maximum_length), TotalLoadPathGoal(characteristic))
            mode = GREEDY_SCORE
        self.engine = GuidanceEngine(goals, mode)

    @staticmethod
    def _pareto_front(evaluated):
        retained = []
        for candidate in evaluated:
            values = tuple(result["predicted_value_after"]
                           for result in candidate["evaluations"].values())
            dominated = any(
                all(a <= b for a, b in zip(
                    (result["predicted_value_after"] for result in other["evaluations"].values()), values))
                and any(a < b for a, b in zip(
                    (result["predicted_value_after"] for result in other["evaluations"].values()), values))
                for other in evaluated if other is not candidate)
            if not dominated:
                retained.append(candidate)
        return retained

    def select(self, state, feasible_proposals, rng):
        proposals = list(feasible_proposals)
        if self.strategy_id == "neutral":
            selected = self.neutral_policy.select(state, proposals, rng)
            self.last_explanation = {"policy_id": "multiobjective_neutral_v1",
                                     **deepcopy(self.neutral_policy.last_explanation)}
            return selected
        if self.strategy_id != "pareto_filter":
            selected = self.engine.select(self.assembly, proposals, rng)
            self.last_explanation = {"policy_id": "multiobjective_{0}_v1".format(self.strategy_id),
                                     **deepcopy(self.engine.last_trace)}
            return selected
        state_results, evaluated = self.engine.evaluate(self.assembly, proposals, rng=rng)
        retained = self._pareto_front(evaluated)
        selected = retained[0]["proposal"] if retained else None
        self.last_explanation = {
            "policy_id": "multiobjective_pareto_filter_v1", "strategy": "pareto_filter",
            "basis": "nondominated_proposals_then_declared_order",
            "feasible_proposal_count": len(proposals),
            "selected_proposal_id": None if selected is None else selected.proposal_id,
            "retained_alternative_ids": [item["proposal"].proposal_id for item in retained],
            "state_evaluations": state_results,
            "proposal_evaluations": [{"proposal_id": item["proposal"].proposal_id,
                                      "evaluations": deepcopy(item["evaluations"])}
                                     for item in evaluated],
        }
        return selected


def run_multiobjective_episode(*, seed, strategy_id, maximum_length=1.5,
                               max_steps=12, variant_index=0, scenario_builder=None):
    assembly = (scenario_builder or make_default_cantilever_scenario)()
    kernel = VectorGSKernelV1(seed=int(seed), policy_id=DEFAULT_POLICY_ID)
    kernel.policy = _MultiObjectivePolicy(
        assembly, kernel.policy, strategy_id, maximum_length, variant_index)
    started = perf_counter()
    final, trace = kernel.run(assembly, max_steps=int(max_steps))
    elapsed = perf_counter() - started
    metrics = compute_kernel_metrics(final, trace=trace)
    characteristic = max(1e-12, sum(
        (final.boundary["max"][i] - final.boundary["min"][i]) ** 2
        for i in range(2)) ** 0.5)
    completion = bool(metrics.get("benchmark_complete"))
    validity = bool(metrics.get("benchmark_validity", {}).get("geometrically_valid"))
    outcome_classification = (
        "verified_completed" if completion else
        "admissible_incomplete_partial" if validity else
        "invalid_incomplete_partial"
    )
    return {
        "phase_id": "phase-09", "seed": int(seed), "comparator_id": strategy_id,
        "problem_id": assembly.metadata.get("problem_id", "kernel_scenario"),
        "step_budget": int(max_steps), "termination_reason": final.metadata.get("termination_reason"),
        "variant_index": int(variant_index), "runtime_seconds": elapsed,
        "outcome_classification": outcome_classification,
        "metrics": {"completion": completion,
                    "validity": validity,
                    "dead_end": final.metadata.get("termination_reason") not in ("equilibrium_reached", "completed"),
                    "diversity_signature": metrics.get("topology_signature"),
                    "member_length_objective": MemberLengthGoal(maximum_length).evaluate_state(final)["value_before"],
                    "total_load_path_objective": TotalLoadPathGoal(characteristic).evaluate_state(final)["value_before"],
                    "member_count": metrics.get("member_count")},
        "trace": list(trace), "assembly": final.to_data(),
    }


class _MemberLengthPolicy:
    def __init__(self, assembly, neutral_policy, strategy_id, maximum_length):
        self.assembly = assembly
        self.neutral_policy = neutral_policy
        self.strategy_id = strategy_id
        if strategy_id == "neutral":
            self.engine = GuidanceEngine()
        elif strategy_id == "hard_mask":
            self.engine = GuidanceEngine(
                [MemberLengthGoal(maximum_length, hard=True)], HARD_CONSTRAINT_MASK
            )
        elif strategy_id == "soft_greedy":
            self.engine = GuidanceEngine(
                [MemberLengthGoal(maximum_length)], GREEDY_SCORE
            )
        elif strategy_id == "soft_stochastic":
            self.engine = GuidanceEngine(
                [MemberLengthGoal(maximum_length)], WEIGHTED_STOCHASTIC_SCORE
            )
        else:
            raise ValueError("unsupported member-length strategy: {0}".format(strategy_id))

    def select(self, state, feasible_proposals, rng):
        if self.strategy_id == "neutral":
            selected = self.neutral_policy.select(state, feasible_proposals, rng)
            self.last_explanation = deepcopy(self.neutral_policy.last_explanation)
            return selected
        selected = self.engine.select(self.assembly, feasible_proposals, rng)
        self.last_explanation = {
            "policy_id": "member_length_{0}_v1".format(self.strategy_id),
            **deepcopy(self.engine.last_trace),
        }
        return selected


def run_member_length_episode(*, seed, strategy_id, maximum_length, max_steps=12,
                              scenario_builder=None, problem_id=None,
                              growth_limit=None, rule_parameter_configuration=None,
                              rules=None):
    scenario_builder = scenario_builder or make_default_cantilever_scenario
    assembly = scenario_builder()
    kernel = VectorGSKernelV1(
        seed=int(seed), policy_id=DEFAULT_POLICY_ID, growth_limit=growth_limit,
        rule_parameter_configuration=rule_parameter_configuration,
        rules=rules,
    )
    kernel.policy = _MemberLengthPolicy(
        assembly, kernel.policy, strategy_id, maximum_length
    )
    final_assembly, trace = kernel.run(assembly, max_steps=int(max_steps))
    metrics = compute_kernel_metrics(final_assembly, trace=trace)
    lengths = metrics["member_length_distribution"]
    normalized = [value / float(maximum_length) for value in lengths]
    metrics.update({
        "maximum_length": float(maximum_length),
        "normalized_member_length_distribution": normalized,
        "member_length_violation_count": sum(value > 1.0 for value in normalized),
        "member_length_violation_rate": (
            sum(value > 1.0 for value in normalized) / float(len(normalized))
            if normalized else 0.0
        ),
        "member_length_soft_penalty": sum(max(0.0, value - 1.0) ** 2 for value in normalized),
    })
    return {
        "problem_id": problem_id or assembly.metadata.get("problem_id", "kernel_scenario"),
        "comparator_id": strategy_id, "seed": int(seed), "step_budget": int(max_steps),
        "termination_reason": final_assembly.metadata.get("termination_reason"),
        "assembly": final_assembly, "trace": list(trace), "metrics": metrics,
    }


def run_minimal_rl_episode(*, seed, policy_id, learner=None, learn=False,
                           epsilon=0.0, maximum_length=1.5, max_steps=12,
                           scenario_builder=None):
    """Run one Phase-10 comparator through the unchanged feasible-proposal seam."""
    if policy_id not in PHASE_10_POLICY_IDS:
        raise ValueError("unsupported Phase-10 policy: {0}".format(policy_id))
    builder = scenario_builder or make_default_cantilever_scenario
    assembly = builder()
    initial_objectives = objective_values(assembly, maximum_length)
    kernel_policy = (ENTROPY_CONVERGENT_POLICY_ID if policy_id == ENTROPY_CONVERGENT_POLICY_ID
                     else DEFAULT_POLICY_ID)
    kernel = VectorGSKernelV1(seed=int(seed), policy_id=kernel_policy)
    learning_policy = None
    if policy_id == "member_length_hard_mask_v1":
        kernel.policy = _MemberLengthPolicy(assembly, kernel.policy, "hard_mask", maximum_length)
    elif policy_id == MINIMAL_TABULAR_Q_POLICY_ID:
        learning_policy = TabularProposalPolicy(
            assembly, learner or TabularQLearner(), epsilon=epsilon, learn=learn,
            maximum_length=maximum_length)
        kernel.policy = learning_policy
    started = perf_counter()
    final, trace = kernel.run(assembly, max_steps=int(max_steps))
    elapsed = perf_counter() - started
    raw = compute_kernel_metrics(final, trace=trace)
    completion = bool(raw.get("benchmark_complete"))
    validity = bool(raw.get("benchmark_validity", {}).get("geometrically_valid"))
    dead_end = not completion and final.metadata.get("termination_reason") not in (
        "equilibrium_reached", "completed")
    if learning_policy is not None:
        reward = learning_policy.finish(final, trace)
    else:
        value, components = transition_reward(
            initial_objectives, objective_values(final, maximum_length),
            completion=completion, dead_end=dead_end)
        reward = {"episode_reward": value, "reward_components": [components],
                  "observation_examples": []}
    objectives = objective_values(final, maximum_length)
    return {
        "phase_id": "phase-10", "seed": int(seed), "policy_id": policy_id,
        "comparator_id": policy_id,
        "problem_id": assembly.metadata.get("problem_id", "kernel_scenario"),
        "step_budget": int(max_steps), "termination_reason": final.metadata.get("termination_reason"),
        "runtime_seconds": elapsed,
        "metrics": {"completion": completion, "validity": validity, "dead_end": dead_end,
                    "diversity_signature": raw.get("topology_signature"),
                    "member_length_objective": objectives["member_length"],
                    "total_load_path_objective": objectives["total_load_path"],
                    "member_count": raw.get("member_count"),
                    "episode_reward": reward["episode_reward"]},
        "reward_record": reward, "trace": list(trace), "assembly": final.to_data(),
    }


def train_minimal_tabular_q(*, maximum_length=1.5, max_steps=12):
    """Train on frozen seeds; select only among frozen checkpoints by validation."""
    learner = TabularQLearner(alpha=.25, gamma=.9)
    checkpoints, curve = {}, []
    started = perf_counter()
    for episode, seed in enumerate(PHASE_10_TRAINING_SEEDS, 1):
        epsilon = .30 + (.05 - .30) * (episode - 1) / 99.0
        row = run_minimal_rl_episode(
            seed=seed, policy_id=MINIMAL_TABULAR_Q_POLICY_ID, learner=learner,
            learn=True, epsilon=epsilon, maximum_length=maximum_length, max_steps=max_steps)
        curve.append({"episode": episode, "seed": seed, "epsilon": epsilon,
                      "reward": row["metrics"]["episode_reward"],
                      "completion": row["metrics"]["completion"],
                      "q_entry_count": len(learner.values)})
        if episode in PHASE_10_CHECKPOINTS:
            checkpoints[episode] = learner.copy()
    validation = []
    for checkpoint in PHASE_10_CHECKPOINTS:
        candidate = checkpoints[checkpoint]
        rows = [run_minimal_rl_episode(
            seed=seed, policy_id=MINIMAL_TABULAR_Q_POLICY_ID, learner=candidate,
            maximum_length=maximum_length, max_steps=max_steps)
            for seed in PHASE_10_VALIDATION_SEEDS]
        validation.append({"checkpoint_episode": checkpoint,
                           "mean_reward": sum(row["metrics"]["episode_reward"] for row in rows) / len(rows),
                           "completion_rate": sum(row["metrics"]["completion"] for row in rows) / len(rows),
                           "validity_rate": sum(row["metrics"]["validity"] for row in rows) / len(rows)})
    # Frozen deterministic rule: maximum validation reward, then earliest checkpoint.
    selected = max(validation, key=lambda row: (row["mean_reward"], -row["checkpoint_episode"]))
    return {"learner": checkpoints[selected["checkpoint_episode"]], "learning_curve": curve,
            "validation": validation, "selected_checkpoint": selected["checkpoint_episode"],
            "training_seconds": perf_counter() - started}


def run_kernel_episode(
    *,
    seed,
    max_steps=12,
    scenario_builder=None,
    problem_id=None,
    policy_id=DEFAULT_POLICY_ID,
    growth_limit=None,
    rule_parameter_configuration=None,
):
    scenario_builder = scenario_builder or make_default_cantilever_scenario
    assembly = scenario_builder()
    scenario_name = assembly.metadata.get("scenario_name", "kernel_scenario")
    resolved_problem_id = problem_id or scenario_name

    kernel = VectorGSKernelV1(
        seed=int(seed),
        policy_id=policy_id,
        growth_limit=growth_limit,
        rule_parameter_configuration=rule_parameter_configuration,
    )
    final_assembly, trace = kernel.run(assembly, max_steps=int(max_steps))
    final_metrics = compute_kernel_metrics(final_assembly, trace=trace)

    return {
        "problem_id": resolved_problem_id,
        "policy_id": policy_id,
        "scenario_name": scenario_name,
        "seed": int(seed),
        "step_budget": int(max_steps),
        "growth_limit": kernel.growth_limit,
        "reaction_angle_configuration": deepcopy(
            final_assembly.metadata.get("reaction_angle_configuration")
        ),
        "rule_parameter_configuration": deepcopy(
            final_assembly.metadata.get("rule_parameter_configuration")
        ),
        "growth_step_count": final_assembly.metadata.get("growth_step_count", 0),
        "closure_step_count": final_assembly.metadata.get("closure_step_count", 0),
        "closure_started_at_step": final_assembly.metadata.get("closure_started_at_step"),
        "final_phase": final_assembly.metadata.get("final_phase", final_assembly.state),
        "termination_reason": final_assembly.metadata.get("termination_reason"),
        "assembly": deepcopy(final_assembly),
        "trace": list(trace),
        "final_metrics": final_metrics,
    }


def _aggregate_batch_metrics(records):
    if not records:
        return {
            "run_count": 0,
            "completion_rate": 0.0,
            "benchmark_completion_rate": 0.0,
            "mean_accepted_steps": 0.0,
            "mean_final_residual_magnitude": 0.0,
            "mean_material_proxy_total_member_length": 0.0,
            "support_connected_run_count": 0,
            "geometrically_valid_run_count": 0,
            "benchmark_complete_run_count": 0,
            "invalidity_reason_counts": {},
            "termination_reason_counts": {},
            "mean_growth_steps": 0.0,
            "mean_closure_steps": 0.0,
            "closure_start_step_distribution": {},
            "phase_transition_counts": {},
            "member_force_classification_valid_run_count": 0,
            "total_tension_member_count": 0,
            "total_compression_member_count": 0,
            "total_unknown_member_count": 0,
            "entropy_class_counts": {"convergence": 0, "stagnation": 0, "divergence": 0},
            "maximum_front_count": 0,
            "final_front_count": 0,
        }

    run_count = len(records)
    completed = sum(1 for record in records if record["final_metrics"]["equilibrium_reached"])
    benchmark_completed = sum(1 for record in records if record["final_metrics"].get("benchmark_complete"))
    support_connected = sum(
        1 for record in records if record["final_metrics"]["support_connectivity"]["support_connected"]
    )
    geometrically_valid = sum(
        1
        for record in records
        if record["final_metrics"].get("benchmark_validity", {}).get("geometrically_valid")
    )
    member_force_diagnostics = [
        record["final_metrics"].get("member_force_diagnostics", {}) for record in records
    ]
    invalidity_reason_counts = Counter()
    termination_reason_counts = Counter(record.get("termination_reason") or "unknown" for record in records)
    closure_start_step_distribution = Counter(
        str(record["closure_started_at_step"])
        for record in records
        if record.get("closure_started_at_step") is not None
    )
    phase_transition_counts = Counter(
        "{0}->{1}".format(step["phase_before"], step["phase_after"])
        for record in records
        for step in record["trace"]
        if step["phase_before"] != step["phase_after"]
    )
    entropy_class_counts = Counter()
    for record in records:
        entropy_class_counts.update(record["final_metrics"]["entropy_class_counts"])
    for record in records:
        invalidity_reason_counts.update(
            record["final_metrics"].get("benchmark_validity", {}).get("invalid_reasons", [])
        )
    return {
        "run_count": run_count,
        "completion_rate": completed / float(run_count),
        "benchmark_completion_rate": benchmark_completed / float(run_count),
        "mean_accepted_steps": sum(record["final_metrics"]["accepted_step_count"] for record in records) / float(run_count),
        "mean_final_residual_magnitude": sum(
            record["final_metrics"]["final_residual_magnitude"] for record in records
        )
        / float(run_count),
        "mean_material_proxy_total_member_length": sum(
            record["final_metrics"]["material_proxy_total_member_length"] for record in records
        )
        / float(run_count),
        "support_connected_run_count": support_connected,
        "geometrically_valid_run_count": geometrically_valid,
        "benchmark_complete_run_count": benchmark_completed,
        "invalidity_reason_counts": dict(sorted(invalidity_reason_counts.items())),
        "termination_reason_counts": dict(sorted(termination_reason_counts.items())),
        "mean_growth_steps": sum(record["growth_step_count"] for record in records) / float(run_count),
        "mean_closure_steps": sum(record["closure_step_count"] for record in records) / float(run_count),
        "closure_start_step_distribution": dict(sorted(closure_start_step_distribution.items())),
        "phase_transition_counts": dict(sorted(phase_transition_counts.items())),
        "member_force_classification_valid_run_count": sum(
            1 for diagnostic in member_force_diagnostics if diagnostic.get("all_classifications_valid")
        ),
        "total_tension_member_count": sum(
            diagnostic.get("tension_count", 0) for diagnostic in member_force_diagnostics
        ),
        "total_compression_member_count": sum(
            diagnostic.get("compression_count", 0) for diagnostic in member_force_diagnostics
        ),
        "total_unknown_member_count": sum(
            diagnostic.get("unknown_count", 0) for diagnostic in member_force_diagnostics
        ),
        "entropy_class_counts": {
            name: entropy_class_counts.get(name, 0)
            for name in ("convergence", "stagnation", "divergence")
        },
        "maximum_front_count": max(
            record["final_metrics"]["maximum_front_count"] for record in records
        ),
        "final_front_count": sum(
            record["final_metrics"]["final_front_count"] for record in records
        ) / float(run_count),
    }


def run_kernel_batch(
    *,
    seeds,
    max_steps=12,
    scenario_builder=None,
    problem_id=None,
    policy_id=DEFAULT_POLICY_ID,
    growth_limit=None,
    rule_parameter_configuration=None,
):
    records = [
        run_kernel_episode(
            seed=seed,
            max_steps=max_steps,
            scenario_builder=scenario_builder,
            problem_id=problem_id,
            policy_id=policy_id,
            growth_limit=growth_limit,
            rule_parameter_configuration=rule_parameter_configuration,
        )
        for seed in list(seeds)
    ]
    return {
        "study_name": "vector_gs_kernel_batch_v1",
        "problem_id": records[0]["problem_id"] if records else (problem_id or "kernel_problem"),
        "policy_id": policy_id,
        "seeds": [record["seed"] for record in records],
        "seed_count": len(records),
        "step_budget": int(max_steps),
        "growth_limit": records[0]["growth_limit"] if records else growth_limit,
        "reaction_angle_configuration": (
            records[0]["reaction_angle_configuration"] if records else None
        ),
        "rule_parameter_configuration": (
            records[0]["rule_parameter_configuration"] if records else None
        ),
        "runs": records,
        "aggregate_metrics": _aggregate_batch_metrics(records),
    }
