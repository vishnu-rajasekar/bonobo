from dataclasses import dataclass, field
from math import pi

from .geometry import add
from .geometry import directed_ray_intersection
from .geometry import distance
from .geometry import rotate_z
from .geometry import scale
from .geometry import sub
from .geometry import unit
from .model import ForceDirection
from .model import ForceKind
from .model import GenerationState
from .model import Node
from .model import NodeType
from .operators import active_nodes
from .operators import CLOSURE_MODES
from .operators import STRICT_CLOSURE_MODE
from .operators import assembly_member_between
from .operators import boundary_ok
from .operators import closest_active_nodes
from .operators import closest_link
from .operators import closure_ray_candidate
from .operators import connect_two_forces
from .operators import connect_two_forces_at_existing_hub
from .operators import connection_is_non_degenerate
from .operators import can_resolve_two_forces
from .operators import decompose_force_along_directions
from .operators import equilibrate_node
from .operators import get_line_of_action
from .operators import get_temp_force
from .operators import make_force
from .operators import resolve_two_forces
from .operators import resolve_three_forces_at_existing_node
from .operators import segment_is_admissible
from .operators import structural_completion_reason
from .operators import three_force_closure_hub
from .operators import transfer_member_force


INITIALIZATION_FAMILY = "initialization"
CREATION_FAMILY = "creation"
MODIFICATION_FAMILY = "modification"
CONNECTIVITY_FAMILY = "connectivity"
CLOSURE_FAMILY = "closure"
VERIFICATION_FAMILY = "verification"

VERIFY_PHASE = "verify"
INCOMPLETE_PHASE = "incomplete"

RULE_FAMILIES = {
    "StartGeneration": INITIALIZATION_FAMILY,
    "CreateNode": CREATION_FAMILY,
    "SplitNode": CREATION_FAMILY,
    "ExtendNode": MODIFICATION_FAMILY,
    "ConnectTwoNodes": CONNECTIVITY_FAMILY,
    "ExtendAndConnectTwoNodes": CONNECTIVITY_FAMILY,
    "CloseStructure": CLOSURE_FAMILY,
    "EndGeneration": VERIFICATION_FAMILY,
}


def rule_family(rule):
    return getattr(rule, "family", RULE_FAMILIES.get(rule.name))


@dataclass
class ActionProposal:
    proposal_id: str = ""
    rule_family: str = ""
    rule_name: str = ""
    target_nodes: list[str] = field(default_factory=list)
    parameters: dict = field(default_factory=dict)
    phase: str = ""
    front_count_before: int = 0
    predicted_front_count_after: int = 0
    entropy_rate: float = 0.0
    validity: bool = True
    rejection_reason: str | None = None
    weight: int = 1

    @property
    def target_node_ids(self):
        return self.target_nodes

    @property
    def params(self):
        return self.parameters

    def to_data(self):
        return {
            "proposal_id": self.proposal_id,
            "rule_family": self.rule_family,
            "rule_name": self.rule_name,
            "target_nodes": list(self.target_nodes),
            "parameters": dict(self.parameters),
            "phase": self.phase,
            "front_count_before": int(self.front_count_before),
            "predicted_front_count_after": int(self.predicted_front_count_after),
            "entropy_rate": float(self.entropy_rate),
            "validity": bool(self.validity),
            "rejection_reason": self.rejection_reason,
        }


class RuleProposal(ActionProposal):
    """Compatibility constructor for rule-local, not-yet-typed proposals."""

    def __init__(self, rule_name, target_node_ids, params, weight):
        super().__init__(
            rule_name=rule_name,
            target_nodes=list(target_node_ids),
            parameters=dict(params),
            weight=weight,
        )


@dataclass(frozen=True)
class RuleParameterConfiguration:
    """Serializable local bounds; configuration is not policy state."""

    configuration_id: str = "reference_v1"
    min_length: float = 0.5
    max_length: float = 1.5
    create_min_angle: float = -0.17
    create_max_angle: float = 0.17
    create_min_rotation: float = -pi
    create_max_rotation: float = pi
    split_min_angle: float = 0.17
    split_max_angle: float = 0.52
    create_growth_step_limit: int = 4
    extend_growth_step_limit: int = 8
    split_growth_step_limit: int = 8
    proposal_attempts: int = 16
    closure_mode: str = STRICT_CLOSURE_MODE

    def __post_init__(self):
        if self.min_length <= 0.0 or self.max_length < self.min_length:
            raise ValueError("member-length bounds must be positive and ordered")
        if self.create_max_angle < self.create_min_angle:
            raise ValueError("create-angle bounds must be ordered")
        if self.create_max_rotation < self.create_min_rotation:
            raise ValueError("create-rotation bounds must be ordered")
        if self.split_min_angle <= 0.0 or self.split_max_angle < self.split_min_angle:
            raise ValueError("split-angle bounds must be positive and ordered")
        if min(
            self.create_growth_step_limit,
            self.extend_growth_step_limit,
            self.split_growth_step_limit,
        ) < 0 or self.proposal_attempts < 1:
            raise ValueError("growth-step limits and proposal attempts must be valid")
        if self.closure_mode not in CLOSURE_MODES:
            raise ValueError("unsupported closure mode: {0}".format(self.closure_mode))

    def to_data(self):
        return {
            "configuration_id": self.configuration_id,
            "min_length": float(self.min_length),
            "max_length": float(self.max_length),
            "create_min_angle": float(self.create_min_angle),
            "create_max_angle": float(self.create_max_angle),
            "create_min_rotation": float(self.create_min_rotation),
            "create_max_rotation": float(self.create_max_rotation),
            "split_min_angle": float(self.split_min_angle),
            "split_max_angle": float(self.split_max_angle),
            "create_growth_step_limit": int(self.create_growth_step_limit),
            "extend_growth_step_limit": int(self.extend_growth_step_limit),
            "split_growth_step_limit": int(self.split_growth_step_limit),
            "proposal_attempts": int(self.proposal_attempts),
            "closure_mode": self.closure_mode,
        }


def accepted_growth_count(assembly):
    """Use the canonical growth counter, with a compatibility fallback."""
    if "growth_step_count" in assembly.metadata:
        return int(assembly.metadata["growth_step_count"])
    return max(0, len(assembly.history) - 1)


class BaseRule:
    name = "base_rule"
    weight = 1

    def applicable(self, assembly):
        return True

    def applicable_to(self, assembly, node):
        return node is not None and node.active

    def propose(self, assembly, node, rng):
        return []

    def apply(self, assembly, proposal, rng):
        raise NotImplementedError


class StartGenerationRule(BaseRule):
    name = "StartGeneration"
    family = INITIALIZATION_FAMILY
    weight = 1

    def applicable(self, assembly):
        return assembly.state == GenerationState.START

    def applicable_to(self, assembly, node):
        return self.applicable(assembly)

    def propose(self, assembly, node, rng):
        return [RuleProposal(self.name, [], {}, self.weight)] if self.applicable(assembly) else []

    def apply(self, assembly, proposal, rng):
        assembly.state = GenerationState.GO
        assembly.add_history(self.name, [], {}, {"state": assembly.state})
        return assembly


class CreateNodeRule(BaseRule):
    name = "CreateNode"
    family = CREATION_FAMILY
    weight = 1

    def __init__(
        self,
        min_length=0.5,
        max_length=1.5,
        min_angle=-0.17,
        max_angle=0.17,
        min_rotation=-pi,
        max_rotation=pi,
        cutoff=4,
        proposal_attempts=16,
    ):
        self.min_length = float(min_length)
        self.max_length = float(max_length)
        self.min_angle = float(min_angle)
        self.max_angle = float(max_angle)
        self.min_rotation = float(min_rotation)
        self.max_rotation = float(max_rotation)
        self.cutoff = int(cutoff)
        self.proposal_attempts = int(proposal_attempts)

    def propose(self, assembly, node, rng):
        if assembly.state != GenerationState.GO or accepted_growth_count(assembly) >= self.cutoff or not node.active:
            return []
        if get_line_of_action(node) is None:
            return []
        for _ in range(self.proposal_attempts):
            params = {
                "length": rng.uniform(self.min_length, self.max_length),
                "angle": rng.uniform(self.min_angle, self.max_angle),
                "rotation": rng.uniform(self.min_rotation, self.max_rotation),
            }
            if self._candidate(assembly, node, params) is not None:
                return [RuleProposal(self.name, [node.node_id], params, self.weight)]
        return []

    def applicable_to(self, assembly, node):
        return (
            node is not None
            and assembly.state == GenerationState.GO
            and accepted_growth_count(assembly) < self.cutoff
            and node.active
            and get_line_of_action(node) is not None
        )

    def _candidate(self, assembly, node, params):
        loa = get_line_of_action(node)
        if loa is None or get_temp_force(node) is None:
            return None
        placement_direction = rotate_z(loa["direction"], params["angle"])
        coordinate = add(
            node.coordinate,
            scale(placement_direction, params["length"]),
        )
        if not boundary_ok(coordinate, assembly) or assembly.node_exists_at(coordinate):
            return None
        initial_temp_vector = rotate_z(
            [0.0, 2.0, 0.0],
            params["rotation"],
        )
        return {
            "coordinate": coordinate,
            "initial_temp_vector": initial_temp_vector,
        }

    def apply(self, assembly, proposal, rng):
        node = assembly.node(proposal.target_node_ids[0])
        candidate = self._candidate(assembly, node, proposal.params)
        if candidate is None:
            return assembly
        new_coordinate = candidate["coordinate"]
        initial_temp_force = make_force(
            new_coordinate,
            candidate["initial_temp_vector"],
            ForceKind.TEMPORARY,
            direction=ForceDirection.COMPRESSION,
            semantic_origin="create_node_initial_temp_force",
            temporary_force_role="actionable_front",
        )
        new_node = Node(
            node_id=assembly.next_node_id(),
            coordinate=new_coordinate,
            type=NodeType.FLOAT,
            forces=[initial_temp_force],
            active=True,
            metadata={"semantic_origin": "create_node"},
        )
        equilibrate_node(new_node, replace_temporary=False)
        closing_temp_force = next(
            force
            for force in new_node.temp_forces()
            if force.metadata.get("semantic_origin") == "equilibrate_node"
        )
        closing_temp_force.metadata["temporary_force_role"] = "closing_balance"
        assembly.add_node(new_node)
        assembly.add_history(
            self.name,
            [node.node_id],
            proposal.params,
            {
                "new_node": new_node.node_id,
                "initial_temp_force_vector": list(initial_temp_force.vector),
                "closing_temp_force_vector": list(closing_temp_force.vector),
            },
        )
        return assembly


class ExtendNodeRule(BaseRule):
    name = "ExtendNode"
    family = MODIFICATION_FAMILY
    weight = 1

    def __init__(self, min_length=0.5, max_length=1.5, cutoff=8):
        self.min_length = float(min_length)
        self.max_length = float(max_length)
        self.cutoff = int(cutoff)

    def propose(self, assembly, node, rng):
        if assembly.state != GenerationState.GO or accepted_growth_count(assembly) >= self.cutoff or not node.active:
            return []
        if node.type not in {NodeType.FLOAT, NodeType.END, NodeType.CORNER}:
            return []
        if get_line_of_action(node) is None:
            return []
        length = rng.uniform(self.min_length, self.max_length)
        params = {"length": length}
        if self._candidate(assembly, node, params) is None:
            return []
        return [RuleProposal(self.name, [node.node_id], params, self.weight)]

    def applicable_to(self, assembly, node):
        return (
            node is not None
            and assembly.state == GenerationState.GO
            and accepted_growth_count(assembly) < self.cutoff
            and node.active
            and node.type in {NodeType.FLOAT, NodeType.END, NodeType.CORNER}
            and get_line_of_action(node) is not None
        )

    def _candidate(self, assembly, node, params):
        loa = get_line_of_action(node)
        temp = get_temp_force(node)
        if loa is None or temp is None:
            return None
        new_coordinate = add(node.coordinate, scale(loa["direction"], params["length"]))
        if (
            not boundary_ok(new_coordinate, assembly)
            or assembly.node_exists_at(new_coordinate)
            or not segment_is_admissible(
                assembly,
                node.node_id,
                "__extend_candidate__",
                node.coordinate,
                new_coordinate,
            )
        ):
            return None
        return {"coordinate": new_coordinate, "temp": temp}

    def apply(self, assembly, proposal, rng):
        node = assembly.node(proposal.target_node_ids[0])
        candidate = self._candidate(assembly, node, proposal.params)
        if candidate is None:
            return assembly
        new_coordinate = candidate["coordinate"]
        temp = candidate["temp"]
        member_force = make_force(node.coordinate, temp.vector, ForceKind.MEMBER, direction=temp.direction, semantic_origin="extend_node")
        node.remove_temp_forces()
        node.add_force(member_force)
        node.active = False
        new_node = Node(
            node_id=assembly.next_node_id(),
            coordinate=new_coordinate,
            type=NodeType.END,
            forces=[transfer_member_force(member_force, new_coordinate)],
            active=True,
            metadata={"semantic_origin": "extend_node"},
        )
        equilibrate_node(new_node)
        assembly.add_node(new_node)
        assembly.add_member(assembly_member_between(assembly, node.node_id, new_node.node_id, member_force))
        assembly.add_history(self.name, [node.node_id], proposal.params, {"new_node": new_node.node_id})
        return assembly


class SplitNodeRule(BaseRule):
    name = "SplitNode"
    family = CREATION_FAMILY
    weight = 1

    def __init__(self, min_length=0.5, max_length=1.5, min_angle=0.17, max_angle=0.52, cutoff=8, proposal_attempts=16):
        self.min_length = float(min_length)
        self.max_length = float(max_length)
        self.min_angle = float(min_angle)
        self.max_angle = float(max_angle)
        self.cutoff = int(cutoff)
        self.proposal_attempts = int(proposal_attempts)

    def propose(self, assembly, node, rng):
        if assembly.state != GenerationState.GO or accepted_growth_count(assembly) >= self.cutoff or not node.active:
            return []
        if node.type not in {NodeType.SUPPORT, NodeType.LOAD, NodeType.END, NodeType.CORNER}:
            return []
        if get_line_of_action(node) is None:
            return []
        for _ in range(self.proposal_attempts):
            params = {
                "length_a": rng.uniform(self.min_length, self.max_length),
                "length_b": rng.uniform(self.min_length, self.max_length),
                "angle_a": rng.uniform(self.min_angle, self.max_angle),
                "angle_b": -rng.uniform(self.min_angle, self.max_angle),
            }
            if self._candidate(assembly, node, params) is not None:
                return [RuleProposal(self.name, [node.node_id], params, self.weight)]
        return []

    def applicable_to(self, assembly, node):
        return (
            node is not None
            and assembly.state == GenerationState.GO
            and accepted_growth_count(assembly) < self.cutoff
            and node.active
            and node.type in {NodeType.SUPPORT, NodeType.LOAD, NodeType.END, NodeType.CORNER}
            and get_line_of_action(node) is not None
        )

    def _candidate(self, assembly, node, params):
        temp = get_temp_force(node)
        loa = get_line_of_action(node)
        if temp is None or loa is None:
            return None
        dir_a = rotate_z(loa["direction"], params["angle_a"])
        dir_b = rotate_z(loa["direction"], params["angle_b"])
        decomp = decompose_force_along_directions(temp.vector, dir_a, dir_b)
        if decomp is None:
            return None
        coord_a = add(node.coordinate, scale(dir_a, params["length_a"]))
        coord_b = add(node.coordinate, scale(dir_b, params["length_b"]))
        if not boundary_ok(coord_a, assembly) or not boundary_ok(coord_b, assembly):
            return None
        if assembly.node_exists_at(coord_a) or assembly.node_exists_at(coord_b):
            return None
        if not segment_is_admissible(assembly, node.node_id, "__split_candidate_a__", node.coordinate, coord_a):
            return None
        if not segment_is_admissible(assembly, node.node_id, "__split_candidate_b__", node.coordinate, coord_b):
            return None
        return {
            "temp": temp,
            "decomposition": decomp,
            "coordinate_a": coord_a,
            "coordinate_b": coord_b,
        }

    def apply(self, assembly, proposal, rng):
        node = assembly.node(proposal.target_node_ids[0])
        candidate = self._candidate(assembly, node, proposal.params)
        if candidate is None:
            return assembly
        temp = candidate["temp"]
        decomp = candidate["decomposition"]
        coord_a = candidate["coordinate_a"]
        coord_b = candidate["coordinate_b"]
        force_a = make_force(node.coordinate, decomp["vector_a"], ForceKind.MEMBER, direction=temp.direction, semantic_origin="split_node", branch="a")
        force_b = make_force(node.coordinate, decomp["vector_b"], ForceKind.MEMBER, direction=temp.direction, semantic_origin="split_node", branch="b")
        node.remove_temp_forces()
        node.add_force(force_a)
        node.add_force(force_b)
        node.active = False
        new_node_a = Node(assembly.next_node_id(), coord_a, NodeType.END, [transfer_member_force(force_a, coord_a)], True, {"semantic_origin": "split_node"})
        equilibrate_node(new_node_a)
        assembly.add_node(new_node_a)
        new_node_b = Node(assembly.next_node_id(), coord_b, NodeType.END, [transfer_member_force(force_b, coord_b)], True, {"semantic_origin": "split_node"})
        equilibrate_node(new_node_b)
        assembly.add_node(new_node_b)
        assembly.add_member(assembly_member_between(assembly, node.node_id, new_node_a.node_id, force_a))
        assembly.add_member(assembly_member_between(assembly, node.node_id, new_node_b.node_id, force_b))
        assembly.add_history(self.name, [node.node_id], proposal.params, {"new_nodes": [new_node_a.node_id, new_node_b.node_id]})
        return assembly


class ConnectTwoNodesRule(BaseRule):
    name = "ConnectTwoNodes"
    family = CONNECTIVITY_FAMILY
    weight = 1

    def __init__(self, radius=10.0, factor=0.5):
        self.radius = float(radius)
        self.factor = float(factor)

    def propose(self, assembly, node, rng):
        if (
            assembly.state != GenerationState.GO
            or not node.active
            or node.type not in {NodeType.FLOAT, NodeType.END}
        ):
            return []
        nearest = closest_active_nodes(node, assembly, count=1)
        if not nearest:
            return []
        other = nearest[0]
        if (
            other.type not in {NodeType.FLOAT, NodeType.END}
            or distance(node.coordinate, other.coordinate) > self.radius
            or not segment_is_admissible(
                assembly,
                node.node_id,
                other.node_id,
                node.coordinate,
                other.coordinate,
            )
        ):
            return []
        return [
            RuleProposal(
                self.name,
                [node.node_id, other.node_id],
                {"factor": self.factor},
                self.weight,
            )
        ]

    def applicable_to(self, assembly, node):
        return node is not None and bool(self.propose(assembly, node, None))

    def apply(self, assembly, proposal, rng):
        node1 = assembly.node(proposal.target_node_ids[0])
        node2 = assembly.node(proposal.target_node_ids[1])
        temp1 = get_temp_force(node1)
        temp2 = get_temp_force(node2)
        if temp1 is None or temp2 is None or not segment_is_admissible(
            assembly,
            node1.node_id,
            node2.node_id,
            node1.coordinate,
            node2.coordinate,
        ):
            return assembly
        mag1 = temp1.magnitude
        mag2 = temp2.magnitude
        amplitude = min(mag1, mag2) + abs(mag1 - mag2) * proposal.params["factor"]
        # GDGS Rule 4 creates a compression member: the nodal force points
        # away from the opposite endpoint at each end of the member.
        connector_1 = unit(sub(node1.coordinate, node2.coordinate))
        connector_2 = unit(sub(node2.coordinate, node1.coordinate))
        if connector_1 is None or connector_2 is None:
            return assembly
        force1 = make_force(node1.coordinate, scale(connector_1, amplitude), ForceKind.MEMBER, direction=ForceDirection.COMPRESSION, semantic_origin="connect_two_nodes")
        force2 = make_force(node2.coordinate, scale(connector_2, amplitude), ForceKind.MEMBER, direction=ForceDirection.COMPRESSION, semantic_origin="connect_two_nodes")
        node1.remove_temp_forces()
        node2.remove_temp_forces()
        node1.add_force(force1)
        node2.add_force(force2)
        node1.active = True
        node2.active = True
        node1.type = NodeType.CORNER
        node2.type = NodeType.CORNER
        equilibrate_node(node1)
        equilibrate_node(node2)
        assembly.add_member(assembly_member_between(assembly, node1.node_id, node2.node_id, force1))
        assembly.add_history(self.name, [node1.node_id, node2.node_id], proposal.params, {"member_added": True})
        return assembly


class ExtendAndConnectTwoNodesRule(BaseRule):
    name = "ExtendAndConnectTwoNodes"
    family = CONNECTIVITY_FAMILY
    weight = 1

    def __init__(self, radius=10.0):
        self.radius = float(radius)

    def propose(self, assembly, node, rng):
        if (
            assembly.state != GenerationState.GO
            or not node.active
            or node.type not in {
                NodeType.SUPPORT,
                NodeType.LOAD,
                NodeType.FLOAT,
                NodeType.END,
            }
        ):
            return []
        projection = closest_link(node, assembly)
        if (
            projection is not None
            and projection["distance"] <= self.radius
            and boundary_ok(projection["point"], assembly)
            and connection_is_non_degenerate(node, projection["other"], assembly, projection["point"])
        ):
            return [
                RuleProposal(
                    self.name,
                    [node.node_id, projection["other"].node_id],
                    {"kind": "projection", "point": projection["point"]},
                    self.weight,
                )
            ]
        return []

    def applicable_to(self, assembly, node):
        return node is not None and bool(self.propose(assembly, node, None))

    def apply(self, assembly, proposal, rng):
        node = assembly.node(proposal.target_node_ids[0])
        if proposal.params.get("kind") != "projection" or len(proposal.target_node_ids) != 2:
            return assembly
        other = assembly.node(proposal.target_node_ids[1])
        loa_a = get_line_of_action(node)
        loa_b = get_line_of_action(other)
        if loa_a is None or loa_b is None:
            return assembly
        point = proposal.params.get("point") or directed_ray_intersection(
            loa_a["point"], loa_a["direction"], loa_b["point"], loa_b["direction"]
        )
        if point is None or not boundary_ok(point, assembly):
            return assembly
        if connect_two_forces(node, other, assembly, point):
            assembly.add_history(
                self.name,
                [node.node_id, other.node_id],
                proposal.params,
                {"new_projection_node": assembly.nodes[-1].node_id},
            )
        return assembly


class CloseStructureRule(BaseRule):
    name = "CloseStructure"
    family = CLOSURE_FAMILY
    weight = 1

    def __init__(self, loopcount=4, closure_mode=STRICT_CLOSURE_MODE):
        self.loopcount = int(loopcount)
        if closure_mode not in CLOSURE_MODES:
            raise ValueError("unsupported closure mode: {0}".format(closure_mode))
        self.closure_mode = closure_mode

    def diagnose(self, assembly):
        """Explain an empty closure proposal set without mutating state."""
        nodes = active_nodes(assembly)
        count = len(nodes)
        if count < 2:
            return {
                "active_count": count,
                "diagnostic_reason": "insufficient_active_fronts",
                "candidate_intersections": [],
            }
        if count == 2:
            resolvable = can_resolve_two_forces(
                assembly, closure_mode=self.closure_mode
            )
            return {
                "active_count": count,
                "diagnostic_reason": (
                    "two_force_resolution_available"
                    if resolvable
                    else "two_force_resolution_unavailable"
                ),
                "candidate_intersections": [],
            }
        records = []
        for node in nodes:
            for other in nodes:
                if other.node_id == node.node_id:
                    continue
                for source_sign, target_sign in (
                    (1, 1),
                    (1, -1),
                    (-1, 1),
                    (-1, -1),
                ):
                    records.append(
                        closure_ray_candidate(
                            node,
                            other,
                            assembly,
                            source_sign,
                            target_sign,
                            closure_mode=self.closure_mode,
                        )
                    )
        rejection_counts = {}
        for record in records:
            reason = record["rejection_reason"] or "admissible_candidate"
            rejection_counts[reason] = rejection_counts.get(reason, 0) + 1
        return {
            "active_count": count,
            "diagnostic_reason": "no_admissible_closure_proposal",
            "candidate_intersections": records,
            "rejection_counts": dict(sorted(rejection_counts.items())),
        }

    def propose(self, assembly, node, rng):
        if assembly.state != GenerationState.CLOSE:
            return []
        if node is None or not node.active:
            return []
        count = len(active_nodes(assembly))
        if count == 2:
            if can_resolve_two_forces(assembly, closure_mode=self.closure_mode):
                return [RuleProposal(self.name, [node.node_id], {"active_count": count}, self.weight)]
            return []
        if count == 3:
            hub = three_force_closure_hub(assembly)
            if hub is not None and node.node_id == hub.node_id:
                return [
                    RuleProposal(
                        self.name,
                        [hub.node_id],
                        {"active_count": count, "kind": "reuse_existing_hub"},
                        self.weight,
                    )
                ]
        if count >= 3:
            records = []
            ray_combinations = ((1, 1), (1, -1), (-1, 1), (-1, -1))
            chosen_pair = None
            for source_sign, target_sign in ray_combinations:
                combination_candidates = []
                for other in active_nodes(assembly):
                    if other.node_id == node.node_id:
                        continue
                    record = closure_ray_candidate(
                        node,
                        other,
                        assembly,
                        source_sign,
                        target_sign,
                        closure_mode=self.closure_mode,
                    )
                    records.append(record)
                    if record["rejection_reason"] is None:
                        combination_candidates.append(
                            (
                                record["distance_measure"],
                                other.node_id,
                                other,
                                record,
                            )
                        )
                if chosen_pair is None and combination_candidates:
                    chosen_pair = min(combination_candidates, key=lambda item: (item[0], item[1]))
            if chosen_pair is not None:
                _, _, other, chosen = chosen_pair
                return [
                    RuleProposal(
                        self.name,
                        [node.node_id, other.node_id],
                        {
                            "active_count": count,
                            "kind": "progressive_intersection",
                            "point": chosen["intersection"],
                            "ray_combination": [chosen["source_ray_sign"], chosen["target_ray_sign"]],
                            "candidate_intersections": records,
                            "chosen_candidate": chosen,
                        },
                        self.weight,
                    )
                ]
        return []

    def applicable_to(self, assembly, node):
        return node is not None and bool(self.propose(assembly, node, None))

    def apply(self, assembly, proposal, rng):
        nodes = active_nodes(assembly)
        if len(nodes) == 2:
            if resolve_two_forces(assembly, closure_mode=self.closure_mode) and not active_nodes(assembly):
                assembly.add_history(
                    self.name,
                    [candidate.node_id for candidate in nodes],
                    proposal.params,
                    {"resolved_two_forces": True},
                )
            return assembly
        if proposal.params.get("kind") == "reuse_existing_hub":
            if resolve_three_forces_at_existing_node(assembly) and not active_nodes(assembly):
                assembly.add_history(
                    self.name,
                    list(proposal.target_node_ids),
                    proposal.params,
                    {"resolved_three_forces_at_existing_node": True},
                )
            return assembly
        node = assembly.node(proposal.target_node_ids[0])
        if len(proposal.target_node_ids) != 2:
            return assembly
        other = assembly.node(proposal.target_node_ids[1])
        point = proposal.params.get("point")
        ray_combination = proposal.params.get("ray_combination", [1, 1])
        chosen = proposal.params.get("chosen_candidate", {})
        hub_id = chosen.get("existing_hub_node")
        connected = False
        if hub_id is not None:
            connected = connect_two_forces_at_existing_hub(
                node,
                other,
                assembly.node(hub_id),
                assembly,
                source_ray_sign=ray_combination[0],
                target_ray_sign=ray_combination[1],
                closure_mode=self.closure_mode,
            )
        elif point is not None:
            connected = connect_two_forces(
                node,
                other,
                assembly,
                point,
                source_ray_sign=ray_combination[0],
                target_ray_sign=ray_combination[1],
                closure_mode=self.closure_mode,
            )
        if connected:
            summary = {"progressive_closure_connection": True}
            if hub_id is not None:
                summary["existing_hub_node"] = hub_id
            assembly.add_history(
                self.name,
                [node.node_id, other.node_id],
                proposal.params,
                summary,
            )
        return assembly


class EndGenerationRule(BaseRule):
    name = "EndGeneration"
    family = VERIFICATION_FAMILY
    weight = 1

    def __init__(self, max_steps=20):
        self.max_steps = int(max_steps)

    def propose(self, assembly, node, rng):
        if assembly.state == VERIFY_PHASE:
            return [RuleProposal(self.name, [], {"max_steps": self.max_steps}, self.weight)]
        return []

    def applicable_to(self, assembly, node):
        return False

    def apply(self, assembly, proposal, rng):
        reason = structural_completion_reason(assembly)
        if reason is None:
            assembly.state = GenerationState.END
            assembly.metadata["termination_reason"] = "completed"
            assembly.metadata["verification_transition_reason"] = "verification_passed"
        else:
            assembly.state = INCOMPLETE_PHASE
            assembly.metadata["termination_reason"] = (
                reason
                if reason in {"unresolved_force_fronts", "geometrically_invalid"}
                else "structurally_invalid"
            )
            assembly.metadata["verification_transition_reason"] = reason
        assembly.add_history(self.name, [], proposal.params, {"state": assembly.state, "completion_rejection_reason": reason})
        return assembly


def default_rules(configuration=None):
    configuration = configuration or RuleParameterConfiguration()
    return [
        StartGenerationRule(),
        CreateNodeRule(
            min_length=configuration.min_length,
            max_length=configuration.max_length,
            min_angle=configuration.create_min_angle,
            max_angle=configuration.create_max_angle,
            min_rotation=configuration.create_min_rotation,
            max_rotation=configuration.create_max_rotation,
            cutoff=configuration.create_growth_step_limit,
            proposal_attempts=configuration.proposal_attempts,
        ),
        ExtendNodeRule(
            min_length=configuration.min_length,
            max_length=configuration.max_length,
            cutoff=configuration.extend_growth_step_limit,
        ),
        SplitNodeRule(
            min_length=configuration.min_length,
            max_length=configuration.max_length,
            min_angle=configuration.split_min_angle,
            max_angle=configuration.split_max_angle,
            cutoff=configuration.split_growth_step_limit,
            proposal_attempts=configuration.proposal_attempts,
        ),
        ConnectTwoNodesRule(),
        ExtendAndConnectTwoNodesRule(),
        CloseStructureRule(closure_mode=configuration.closure_mode),
        EndGenerationRule(),
    ]
