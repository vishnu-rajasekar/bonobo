"""Mutation-free guidance over kernel-filtered feasible action proposals."""

from copy import deepcopy

from math import acos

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


def _segments(state):
    nodes = {node.node_id: node.coordinate for node in state.nodes}
    return [(nodes[item.start_node], nodes[item.end_node]) for item in state.members]


def _added(proposal):
    return list(getattr(proposal, "predicted_added_member_segments", None) or ())


def _penalty_result(before, after, hard, explanation):
    return {"value_before": before, "predicted_value_after": after,
            "delta": before - after, "violation": bool(hard and after > 0.0),
            "explanation": explanation}


class NodeAngleRangeGoal(GoalModule):
    goal_id = "node_angle_range_v1"
    units = "degrees"
    normalization = "angular deviation divided by 180 degrees"

    def __init__(self, minimum_degrees=25.0, maximum_degrees=155.0, hard=False, weight=1.0):
        if not 0.0 <= minimum_degrees <= maximum_degrees <= 180.0:
            raise ValueError("angle bounds must lie in [0, 180]")
        self.minimum_degrees, self.maximum_degrees = float(minimum_degrees), float(maximum_degrees)
        self.hard, self.weight = bool(hard), float(weight)

    def _penalty(self, segments):
        incident = {}
        for a, b in segments:
            incident.setdefault(tuple(a), []).append(tuple(b))
            incident.setdefault(tuple(b), []).append(tuple(a))
        penalty = 0.0
        for origin, ends in incident.items():
            vectors = [[end[i] - origin[i] for i in range(3)] for end in ends]
            for index, first in enumerate(vectors):
                for second in vectors[index + 1:]:
                    denominator = distance((0, 0, 0), first) * distance((0, 0, 0), second)
                    if denominator <= 1e-12:
                        continue
                    angle = acos(max(-1.0, min(1.0, sum(a*b for a, b in zip(first, second)) / denominator))) * 180.0 / 3.141592653589793
                    penalty += max(0.0, self.minimum_degrees-angle, angle-self.maximum_degrees) / 180.0
        return penalty

    def evaluate_state(self, state):
        value = self._penalty(_segments(state))
        return _penalty_result(value, value, self.hard, "node-angle range; degrees normalized by 180")

    def evaluate_proposal(self, state, proposal):
        base = _segments(state); before = self._penalty(base)
        return _penalty_result(before, self._penalty(base + _added(proposal)), self.hard,
                               "predicted node-angle range; degrees normalized by 180")


def _orientation(a, b, c):
    return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])


def _proper_cross(first, second, tolerance=1e-12):
    a, b = first; c, d = second
    if any(distance(x, y) <= tolerance for x in first for y in second):
        return False
    return (_orientation(a, b, c) * _orientation(a, b, d) < -tolerance and
            _orientation(c, d, a) * _orientation(c, d, b) < -tolerance)


class CrossingAvoidanceGoal(GoalModule):
    goal_id = "crossing_avoidance_v1"; units = "crossings"
    normalization = "crossing pairs divided by max(1, member-pair count)"
    def __init__(self, hard=True, weight=1.0): self.hard, self.weight = bool(hard), float(weight)
    def _penalty(self, segments):
        pairs = len(segments)*(len(segments)-1)/2.0
        return sum(_proper_cross(a, b) for i, a in enumerate(segments) for b in segments[i+1:]) / max(1.0, pairs)
    def evaluate_state(self, state):
        value=self._penalty(_segments(state)); return _penalty_result(value,value,self.hard,"normalized proper 2D member crossings")
    def evaluate_proposal(self,state,proposal):
        base=_segments(state); return _penalty_result(self._penalty(base),self._penalty(base+_added(proposal)),self.hard,"predicted normalized proper 2D member crossings")


class TotalLoadPathGoal(GoalModule):
    goal_id="total_load_path_v1"; units="dimensionless force-distance"; normalization="sum(member length times axial-force magnitude) divided by characteristic length times total applied-load magnitude"
    def __init__(self, characteristic_length, hard=False, weight=1.0):
        if characteristic_length <= 0: raise ValueError("characteristic_length must be positive")
        self.characteristic_length=float(characteristic_length); self.hard=bool(hard); self.weight=float(weight)
    def _applied_load(self, state):
        return sum(force.magnitude for node in state.nodes for force in node.forces
                   if force.kind == "applied")
    def _member_demand(self, state):
        nodes = {node.node_id: node.coordinate for node in state.nodes}
        return sum(distance(nodes[item.start_node], nodes[item.end_node]) *
                   (0.0 if item.force is None else abs(float(item.force.magnitude)))
                   for item in state.members)
    def _value(self, state, added=()):
        member_forces = [abs(float(item.force.magnitude)) for item in state.members
                         if item.force is not None]
        estimated_added_force = (sum(member_forces) / len(member_forces)
                                 if member_forces else self._applied_load(state))
        demand = self._member_demand(state) + sum(
            distance(a, b) * estimated_added_force for a, b in added
        )
        denominator = self.characteristic_length * self._applied_load(state)
        return demand / denominator if denominator > 1e-12 else 0.0
    def evaluate_state(self,state):
        value=self._value(state); return _penalty_result(value,value,False,"normalized total axial-force-distance demand; lower is more efficient")
    def evaluate_proposal(self,state,proposal):
        before=self._value(state); return _penalty_result(before,self._value(state,_added(proposal)),False,"predicted normalized axial-force-distance demand using the current mean member-force magnitude for added segments")


class NodeValenceRangeGoal(GoalModule):
    goal_id="node_valence_range_v1"; units="incident members"; normalization="integer valence deviation divided by declared maximum"
    def __init__(self, minimum=1, maximum=4, hard=False, weight=1.0):
        if minimum < 0 or maximum < minimum: raise ValueError("invalid valence bounds")
        self.minimum,self.maximum=int(minimum),int(maximum); self.hard,self.weight=bool(hard),float(weight)
    def _value(self, segments):
        counts={}
        for a,b in segments:
            counts[tuple(a)]=counts.get(tuple(a),0)+1; counts[tuple(b)]=counts.get(tuple(b),0)+1
        return sum(max(0,self.minimum-v,v-self.maximum)/float(max(1,self.maximum)) for v in counts.values())
    def evaluate_state(self,state):
        value=self._value(_segments(state)); return _penalty_result(value,value,self.hard,"normalized node-valence range deviation")
    def evaluate_proposal(self,state,proposal):
        base=_segments(state); return _penalty_result(self._value(base),self._value(base+_added(proposal)),self.hard,"predicted normalized node-valence range deviation")


class DesignDomainGoal(GoalModule):
    goal_id="design_domain_v1"; units="dimensionless distance"; normalization="coordinate exceedance divided by declared domain diagonal"
    def __init__(self, bounds, hard=True, weight=1.0):
        self.bounds={key: tuple(map(float,value)) for key,value in bounds.items()}; self.hard,self.weight=bool(hard),float(weight)
        self.diagonal=distance(self.bounds["min"],self.bounds["max"])
        if self.diagonal <= 0: raise ValueError("design domain must have positive diagonal")
    def _value(self, segments):
        points={tuple(point) for segment in segments for point in segment}
        return sum(sum(max(0.0,self.bounds["min"][i]-p[i],p[i]-self.bounds["max"][i]) for i in range(3))/self.diagonal for p in points)
    def evaluate_state(self,state):
        value=self._value(_segments(state)); return _penalty_result(value,value,self.hard,"2D design-domain exceedance normalized by domain diagonal")
    def evaluate_proposal(self,state,proposal):
        base=_segments(state); return _penalty_result(self._value(base),self._value(base+_added(proposal)),self.hard,"predicted 2D design-domain exceedance normalized by domain diagonal")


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
