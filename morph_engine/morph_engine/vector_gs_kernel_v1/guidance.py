"""Mutation-free guidance over kernel-filtered feasible action proposals."""

from copy import deepcopy

from .geometry import distance


HARD_CONSTRAINT_MASK = "hard_constraint_mask"
GREEDY_SCORE = "greedy_score"
WEIGHTED_STOCHASTIC_SCORE = "weighted_stochastic_score"
LEXICOGRAPHIC = "lexicographic"

GUIDANCE_STRATEGIES = {
    HARD_CONSTRAINT_MASK,
    GREEDY_SCORE,
    WEIGHTED_STOCHASTIC_SCORE,
    LEXICOGRAPHIC,
}


class GoalModule:
    """Interface for declared, mutation-free goal evaluation.

    Implementations return mappings containing ``value_before``,
    ``predicted_value_after``, ``delta``, ``violation``, and ``explanation``.
    Goal modules may consume declared proposal semantics and invariant or
    normalized descriptors; they must not alter canonical state.
    """

    goal_id = "abstract_goal"
    weight = 1.0

    def evaluate_state(self, state):
        raise NotImplementedError

    def evaluate_proposal(self, state, proposal):
        raise NotImplementedError


class MemberLengthGoal(GoalModule):
    """Declared scale-normalized member-length objective."""

    goal_id = "member_length_v1"

    def __init__(self, maximum_length, hard=False, weight=1.0):
        if float(maximum_length) <= 0.0:
            raise ValueError("maximum_length must be positive")
        self.maximum_length = float(maximum_length)
        self.hard = bool(hard)
        self.weight = float(weight)

    def _lengths(self, state):
        nodes = {node.node_id: node for node in state.nodes}
        return [distance(nodes[item.start_node].coordinate, nodes[item.end_node].coordinate)
                for item in state.members]

    def _proposed_lengths(self, state, proposal):
        declared_segments = getattr(
            proposal, "predicted_added_member_segments", None
        )
        if declared_segments is not None:
            return [
                distance(start, end)
                for start, end in declared_segments
            ]
        parameters = proposal.parameters
        lengths = [float(parameters[key]) for key in ("length", "length_a", "length_b")
                   if key in parameters]
        return lengths

    def _penalty(self, lengths):
        return sum(max(0.0, (value - self.maximum_length) / self.maximum_length) ** 2
                   for value in lengths)

    def evaluate_state(self, state):
        lengths = self._lengths(state)
        penalty = self._penalty(lengths)
        return {"value_before": penalty, "predicted_value_after": penalty, "delta": 0.0,
                "violation": self.hard and any(value > self.maximum_length for value in lengths),
                "explanation": "exact normalized squared exceedance over declared L_max"}

    def evaluate_proposal(self, state, proposal):
        before = self._penalty(self._lengths(state))
        added = self._proposed_lengths(state, proposal)
        after = before + self._penalty(added)
        return {"value_before": before, "predicted_value_after": after,
                "delta": before - after,
                "violation": self.hard and any(value > self.maximum_length for value in added),
                "explanation": "proposal member lengths normalized by declared L_max"}


def _validate_result(result):
    required = {
        "value_before",
        "predicted_value_after",
        "delta",
        "violation",
        "explanation",
    }
    if not isinstance(result, dict) or set(result) != required:
        raise ValueError("goal evaluation must return exactly {0}".format(sorted(required)))
    if not isinstance(result["violation"], bool):
        raise ValueError("goal evaluation violation must be boolean")
    if not isinstance(result["explanation"], str) or not result["explanation"]:
        raise ValueError("goal evaluation explanation must be non-empty")
    return deepcopy(result)


class GuidanceEngine:
    """Evaluate and select only from an already-feasible proposal sequence."""

    def __init__(self, goals=(), strategy=GREEDY_SCORE):
        if strategy not in GUIDANCE_STRATEGIES:
            raise ValueError("unsupported guidance strategy: {0}".format(strategy))
        self.goals = tuple(goals)
        self.strategy = strategy
        self.last_trace = None

    def evaluate(self, state, feasible_proposals, rng=None):
        proposals = list(feasible_proposals)
        if not all(proposal.validity for proposal in proposals):
            raise ValueError("guidance input must contain only feasible proposals")
        state_before = deepcopy(state.to_data() if hasattr(state, "to_data") else state)
        proposals_before = deepcopy([proposal.to_data() for proposal in proposals])
        rng_before = None if rng is None else rng.getstate()
        state_results = {}
        proposal_results = []
        for goal in self.goals:
            state_results[goal.goal_id] = _validate_result(
                goal.evaluate_state(deepcopy(state))
            )
        for proposal in proposals:
            evaluations = {}
            for goal in self.goals:
                evaluations[goal.goal_id] = _validate_result(
                    goal.evaluate_proposal(deepcopy(state), deepcopy(proposal))
                )
            proposal_results.append({"proposal": proposal, "evaluations": evaluations})
        state_after = state.to_data() if hasattr(state, "to_data") else state
        if state_after != state_before:
            raise RuntimeError("goal evaluation mutated state")
        if [proposal.to_data() for proposal in proposals] != proposals_before:
            raise RuntimeError("goal evaluation mutated proposals")
        if rng is not None and rng.getstate() != rng_before:
            raise RuntimeError("goal evaluation mutated RNG")
        return state_results, proposal_results

    def select(self, state, feasible_proposals, rng, neutral_policy=None):
        proposals = list(feasible_proposals)
        state_results, evaluated = self.evaluate(state, proposals, rng=rng)
        if not proposals:
            selected = None
            basis = "no_feasible_proposals"
        elif not self.goals:
            if neutral_policy is None:
                selected = proposals[0]
                basis = "neutral_declared_order"
            else:
                selected = neutral_policy.select(state, proposals, rng)
                basis = "neutral_policy_delegation"
        else:
            admissible = [
                item for item in evaluated
                if not any(result["violation"] for result in item["evaluations"].values())
            ]
            if not admissible:
                selected = None
                basis = "hard_constraint_mask_excluded_all"
            elif self.strategy == HARD_CONSTRAINT_MASK:
                selected = admissible[0]["proposal"]
                basis = "hard_constraint_mask_then_declared_order"
            elif self.strategy == GREEDY_SCORE:
                selected = max(admissible, key=self._aggregate_score)["proposal"]
                basis = "maximum_weighted_goal_delta"
            elif self.strategy == LEXICOGRAPHIC:
                selected = max(admissible, key=self._lexicographic_score)["proposal"]
                basis = "lexicographic_goal_delta"
            else:
                # Declared goal deltas can differ by floating-point noise after
                # a uniform geometric rescaling. Quantize only the sampling
                # weights so dimensionally equivalent rankings consume the
                # same random draw and select the same proposal.
                scores = [round(self._aggregate_score(item), 12) for item in admissible]
                minimum = min(scores)
                weights = [
                    score - minimum if minimum < 0.0 else max(0.0, score)
                    for score in scores
                ]
                total = sum(weights)
                weights = weights if total > 0.0 else [1.0] * len(admissible)
                pick = rng.uniform(0.0, sum(weights))
                running = 0.0
                selected = admissible[-1]["proposal"]
                for item, weight in zip(admissible, weights):
                    running += weight
                    if pick <= running:
                        selected = item["proposal"]
                        break
                basis = "weighted_stochastic_goal_delta"
        self.last_trace = {
            "strategy": self.strategy,
            "basis": basis,
            "feasible_proposal_count": len(proposals),
            "selected_proposal_id": None if selected is None else selected.proposal_id,
            "state_evaluations": state_results,
            "proposal_evaluations": [
                {
                    "proposal_id": item["proposal"].proposal_id,
                    "evaluations": deepcopy(item["evaluations"]),
                }
                for item in evaluated
            ],
        }
        return selected

    def _aggregate_score(self, item):
        return sum(
            float(goal.weight) * float(item["evaluations"][goal.goal_id]["delta"])
            for goal in self.goals
        )

    def _lexicographic_score(self, item):
        return tuple(
            float(item["evaluations"][goal.goal_id]["delta"])
            for goal in self.goals
        )
