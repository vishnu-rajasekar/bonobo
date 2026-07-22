"""Minimal, dependency-free learning over kernel-filtered VGS proposals.

The learner is deliberately outside the grammar and graphic-statics kernel.  It
can rank only proposals which the kernel has already declared feasible.
"""

from copy import deepcopy

from .engine import entropy_class
from .geometry import distance
from .guidance import MemberLengthGoal, TotalLoadPathGoal
from .metrics import compute_kernel_metrics


MINIMAL_TABULAR_Q_POLICY_ID = "minimal_tabular_q_v1"
OBSERVATION_FIELDS = (
    "active_front_count", "entropy_class", "rule_family_availability",
    "normalized_distance_to_support", "length_violation",
    "load_path_increment", "closure_availability",
)
EXCLUDED_FIELDS = (
    "node_ids", "absolute_coordinates", "complete_adjacency",
    "scenario_names", "benchmark_flags",
)


def characteristic_length(assembly):
    return max(1e-12, sum(
        (assembly.boundary["max"][axis] - assembly.boundary["min"][axis]) ** 2
        for axis in range(2)) ** 0.5)


def objective_values(assembly, maximum_length=1.5):
    return {
        "member_length": MemberLengthGoal(maximum_length).evaluate_state(assembly)["value_before"],
        "total_load_path": TotalLoadPathGoal(characteristic_length(assembly)).evaluate_state(assembly)["value_before"],
    }


def transition_reward(before, after, *, completion=False, dead_end=False,
                      completion_bonus=5.0, dead_end_penalty=2.0):
    improvements = {key: float(before[key]) - float(after[key]) for key in sorted(before)}
    goal_improvement = sum(improvements.values())
    reward = goal_improvement + (completion_bonus if completion else 0.0) - (
        dead_end_penalty if dead_end else 0.0)
    return reward, {
        "goal_improvement": goal_improvement,
        "goal_improvement_components": improvements,
        "completion_bonus": completion_bonus if completion else 0.0,
        "dead_end_penalty": dead_end_penalty if dead_end else 0.0,
        "equilibrium_reward": 0.0,
    }


def _bin(value, low, high):
    return "low" if value <= low else "medium" if value <= high else "high"


def encode_feasible_proposals(assembly, proposals, maximum_length=1.5):
    """Return compact candidate observations; raw geometry/identity is discarded."""
    proposals = list(proposals)
    if any(not proposal.validity for proposal in proposals):
        raise ValueError("minimal learner accepts feasible proposals only")
    families = tuple(sorted(set(proposal.rule_family for proposal in proposals)))
    closure_available = "closure" in families
    support_coordinates = [node.coordinate for node in assembly.nodes
                           if str(node.type) == "support"]
    nodes = {node.node_id: node for node in assembly.nodes}
    scale = characteristic_length(assembly)
    length_goal = MemberLengthGoal(maximum_length)
    path_goal = TotalLoadPathGoal(scale)
    encoded = []
    for proposal in proposals:
        targets = [nodes[node_id].coordinate for node_id in proposal.target_nodes if node_id in nodes]
        normalized = None
        if targets and support_coordinates:
            normalized = min(distance(point, support) for point in targets
                             for support in support_coordinates) / scale
        length = length_goal.evaluate_proposal(assembly, proposal)
        load_path = path_goal.evaluate_proposal(assembly, proposal)
        observation = {
            "active_front_count": str(min(4, int(proposal.front_count_before))),
            "entropy_class": getattr(proposal, "entropy_class", entropy_class(proposal.entropy_rate)),
            "rule_family_availability": families,
            "normalized_distance_to_support": "none" if normalized is None else _bin(normalized, .25, .6),
            "length_violation": _bin(max(0.0, length["predicted_value_after"] - length["value_before"]), 0.0, .25),
            "load_path_increment": _bin(load_path["predicted_value_after"] - load_path["value_before"], 0.0, .25),
            "closure_availability": bool(closure_available),
        }
        state_key = tuple((field, observation[field]) for field in OBSERVATION_FIELDS)
        action = (proposal.rule_family, proposal.rule_name,
                  observation["entropy_class"])
        encoded.append({"proposal": proposal, "observation": observation,
                        "state_key": state_key, "action_key": action})
    return encoded


class TabularQLearner:
    def __init__(self, alpha=.25, gamma=.9):
        self.alpha, self.gamma = float(alpha), float(gamma)
        self.values = {}
        self.update_count = 0

    def value(self, state_key, action_key):
        return self.values.get((state_key, action_key), 0.0)

    def update(self, state_key, action_key, reward, maximum_next=0.0):
        key = (state_key, action_key)
        old = self.values.get(key, 0.0)
        self.values[key] = old + self.alpha * (reward + self.gamma * maximum_next - old)
        self.update_count += 1

    def to_data(self):
        rows = []
        for (state, action), value in sorted(self.values.items(), key=lambda item: repr(item[0])):
            rows.append({"observation": {key: list(value) if isinstance(value, tuple) else value
                                         for key, value in state},
                         "action": {"rule_family": action[0], "rule_name": action[1],
                                    "entropy_class": action[2]}, "q_value": value})
        return {"policy_id": MINIMAL_TABULAR_Q_POLICY_ID, "alpha": self.alpha,
                "gamma": self.gamma, "update_count": self.update_count, "entries": rows}

    def copy(self):
        other = TabularQLearner(self.alpha, self.gamma)
        other.values, other.update_count = deepcopy(self.values), self.update_count
        return other


class TabularProposalPolicy:
    def __init__(self, assembly, learner, *, epsilon=0.0, learn=False,
                 maximum_length=1.5, completion_bonus=5.0, dead_end_penalty=2.0):
        self.assembly, self.learner = assembly, learner
        self.epsilon, self.learn = float(epsilon), bool(learn)
        self.maximum_length = float(maximum_length)
        self.completion_bonus, self.dead_end_penalty = completion_bonus, dead_end_penalty
        self.pending = None
        self.cumulative_reward = 0.0
        self.reward_components = []
        self.observation_examples = []

    def _consume(self, candidates, *, terminal=False, completion=False, dead_end=False):
        if self.pending is None:
            return
        after = objective_values(self.assembly, self.maximum_length)
        reward, components = transition_reward(
            self.pending["objectives"], after, completion=completion, dead_end=dead_end,
            completion_bonus=self.completion_bonus, dead_end_penalty=self.dead_end_penalty)
        maximum_next = 0.0 if terminal or not candidates else max(
            self.learner.value(item["state_key"], item["action_key"]) for item in candidates)
        if self.learn:
            self.learner.update(self.pending["state_key"], self.pending["action_key"], reward, maximum_next)
        self.cumulative_reward += reward
        self.reward_components.append(components)
        self.pending = None

    def select(self, state, feasible_proposals, rng):
        candidates = encode_feasible_proposals(self.assembly, feasible_proposals, self.maximum_length)
        if not candidates:
            # The kernel asks once more after the preceding action reaches a
            # dead end.  Preserve that pending transition until ``finish`` can
            # classify it as terminal and apply the dead-end penalty exactly
            # once.  Consuming it here would incorrectly make the terminal
            # transition look nonterminal.
            self.last_explanation = {"policy_id": MINIMAL_TABULAR_Q_POLICY_ID,
                                     "feasible_proposal_count": 0}
            return None
        self._consume(candidates)
        exploring = self.learn and rng.random() < self.epsilon
        if exploring:
            chosen = candidates[rng.randrange(len(candidates))]
        else:
            best = max(self.learner.value(item["state_key"], item["action_key"])
                       for item in candidates)
            chosen = next(item for item in candidates
                          if self.learner.value(item["state_key"], item["action_key"]) == best)
        self.pending = {"state_key": chosen["state_key"], "action_key": chosen["action_key"],
                        "objectives": objective_values(self.assembly, self.maximum_length)}
        if len(self.observation_examples) < 8:
            self.observation_examples.append(deepcopy(chosen["observation"]))
        self.last_explanation = {
            "policy_id": MINIMAL_TABULAR_Q_POLICY_ID,
            "feasible_proposal_count": len(candidates), "selected_proposal_id": chosen["proposal"].proposal_id,
            "compact_observation": deepcopy(chosen["observation"]),
            "typed_action": {"rule_family": chosen["action_key"][0], "rule_name": chosen["action_key"][1],
                             "entropy_class": chosen["action_key"][2]},
            "q_value": self.learner.value(chosen["state_key"], chosen["action_key"]),
            "epsilon": self.epsilon, "exploration": exploring,
        }
        return chosen["proposal"]

    def finish(self, final, trace):
        metrics = compute_kernel_metrics(final, trace=trace)
        completion = bool(metrics.get("benchmark_complete"))
        dead_end = not completion and final.metadata.get("termination_reason") not in (
            "equilibrium_reached", "completed")
        self._consume([], terminal=True, completion=completion, dead_end=dead_end)
        return {"episode_reward": self.cumulative_reward,
                "reward_components": deepcopy(self.reward_components),
                "observation_examples": deepcopy(self.observation_examples)}


def observation_action_reward_schema():
    return {
        "policy_id": MINIMAL_TABULAR_Q_POLICY_ID,
        "observation_fields": list(OBSERVATION_FIELDS),
        "excluded_fields": list(EXCLUDED_FIELDS),
        "actions": "typed proposals already filtered feasible by the unchanged grammar/kernel",
        "reward_terms": ["goal_improvement", "completion_bonus", "dead_end_penalty"],
        "equilibrium_reward": False,
    }
