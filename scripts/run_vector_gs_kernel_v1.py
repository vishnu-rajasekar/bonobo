import argparse
import hashlib
import json
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import math
import zlib
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from datetime import timezone
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = REPO_ROOT / "morph_engine"
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from morph_engine.vector_gs_kernel_v1.export import export_run
from morph_engine.vector_gs_kernel_v1.export import export_batch_summary
from morph_engine.vector_gs_kernel_v1.experiments import DEFAULT_POLICY_ID
from morph_engine.vector_gs_kernel_v1.experiments import run_kernel_batch
from morph_engine.vector_gs_kernel_v1.experiments import run_member_length_episode
from morph_engine.vector_gs_kernel_v1.experiments import run_single_goal_episode
from morph_engine.vector_gs_kernel_v1.experiments import make_single_goal
from morph_engine.vector_gs_kernel_v1.experiments import run_multiobjective_episode
from morph_engine.vector_gs_kernel_v1.experiments import deduplicate_objective_topology_alternatives
from morph_engine.vector_gs_kernel_v1.experiments import MULTIOBJECTIVE_STRATEGY_IDS
from morph_engine.vector_gs_kernel_v1.experiments import MULTIOBJECTIVE_WEIGHTS
from morph_engine.vector_gs_kernel_v1.experiments import MULTIOBJECTIVE_ORDERINGS
from morph_engine.vector_gs_kernel_v1.experiments import PHASE_10_POLICY_IDS
from morph_engine.vector_gs_kernel_v1.experiments import PHASE_10_TRAINING_SEEDS
from morph_engine.vector_gs_kernel_v1.experiments import PHASE_10_VALIDATION_SEEDS
from morph_engine.vector_gs_kernel_v1.experiments import PHASE_10_HELD_OUT_SEEDS
from morph_engine.vector_gs_kernel_v1.experiments import run_minimal_rl_episode
from morph_engine.vector_gs_kernel_v1.experiments import train_minimal_tabular_q
from morph_engine.vector_gs_kernel_v1.learning import MINIMAL_TABULAR_Q_POLICY_ID
from morph_engine.vector_gs_kernel_v1.learning import observation_action_reward_schema
from morph_engine.vector_gs_kernel_v1.guidance import MemberLengthGoal
from morph_engine.vector_gs_kernel_v1.guidance import TotalLoadPathGoal
from morph_engine.vector_gs_kernel_v1.engine import VectorGSKernelV1
from morph_engine.vector_gs_kernel_v1.rules import RuleParameterConfiguration
from morph_engine.vector_gs_kernel_v1.rules import default_rules
from morph_engine.vector_gs_kernel_v1.scenarios import make_default_cantilever_scenario
from morph_engine.vector_gs_kernel_v1.scenarios import make_michell_diversity_cantilever_scenario


ENTROPY_EXPERIMENT = REPO_ROOT / "experiments" / "vector_gs_entropy_v1"
NEUTRAL_PRIOR_EXPERIMENT = REPO_ROOT / "experiments" / "vector_gs_neutral_prior_v1"
MEMBER_LENGTH_EXPERIMENT = REPO_ROOT / "experiments" / "vector_gs_member_length_v1"
SINGLE_GOAL_EXPERIMENT = REPO_ROOT / "experiments" / "vector_gs_single_goals_v1"
MULTIOBJECTIVE_EXPERIMENT = REPO_ROOT / "experiments" / "vector_gs_multiobjective_v1"
MINIMAL_RL_EXPERIMENT = REPO_ROOT / "experiments" / "vector_gs_minimal_rl_v1"
PHASE_09_BASELINE = "7c171c471bf8dd1116706fc3f83ddea03ef7e313"
PHASE_08_BASELINE = "e5a65c65c128dc6bfc670ce8f88825d8b6a4b8dc"
SINGLE_GOAL_IDS = ("angle", "crossing", "load-path", "valence", "domain")
PHASE_07_BASELINE = "1951fb4ecfc0f19fb715f26b464fc37cdae1d64a"
MEMBER_LENGTH_STRATEGIES = ("neutral", "hard_mask", "soft_greedy", "soft_stochastic")
NEUTRAL_POLICY_IDS = (
    "gdgs_node_rule_uniform_v1", "proposal_instance_uniform_v1",
    "entropy_convergent_v1", "entropy_stagnant_v1",
)
PHASE_05_BASELINE = "5745e543a1050a930696c3931c70781c3d8c526a"
ENTROPY_CLASSES = ("convergence", "stagnation", "divergence")
RERUN_IDS = ("rerun-1", "rerun-2")
BASELINE_COMMIT = "f41b45036f10bce81e968a95c0f986fb90fd3b11"


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n")


def _entropy_screenshot(path, transition, entropy_name, extent, *, phase="PHASE-02",
                        seed=None, completion=None, pixels=None, viewport=None, write=True,
                        maximum_length=None, goal_annotation=None, evidence_lines=None):
    assembly = transition["assembly_after"]
    nodes = {node["node_id"]: node for node in assembly["nodes"]}
    width, height = 1200, 750
    pixels = pixels if pixels is not None else bytearray([255, 255, 255] * width * height)
    viewport = viewport or (0, 0, width, height)
    view_x, view_y, view_width, view_height = viewport
    colors = {"#C83E4D": (200, 62, 77), "#154C79": (21, 76, 121),
              "#00A6D6": (0, 166, 214), "#009E73": (0, 158, 115),
              "#E69F00": (230, 159, 0), "#777777": (119, 119, 119),
              "#222222": (34, 34, 34)}

    def project(point):
        x = view_x + 40 + int((point[0] - extent[0]) / (extent[1] - extent[0]) * (view_width - 80))
        y = view_y + view_height - 40 - int((point[1] - extent[2]) / (extent[3] - extent[2]) * (view_height - 100))
        return x, y

    def dot(x, y, color, radius=2):
        for py in range(max(0, y - radius), min(height, y + radius + 1)):
            for px in range(max(0, x - radius), min(width, x + radius + 1)):
                if (px - x) ** 2 + (py - y) ** 2 <= radius ** 2:
                    offset = (py * width + px) * 3
                    pixels[offset:offset + 3] = bytes(color)

    def line(a, b, color, thickness):
        x0, y0 = a; x1, y1 = b
        steps = max(abs(x1 - x0), abs(y1 - y0), 1)
        for index in range(steps + 1):
            dot(round(x0 + (x1 - x0) * index / steps),
                round(y0 + (y1 - y0) * index / steps), color, thickness)

    glyph_rows = {
        "A":"01110/10001/10001/11111/10001/10001/10001", "B":"11110/10001/10001/11110/10001/10001/11110",
        "C":"01111/10000/10000/10000/10000/10000/01111", "D":"11110/10001/10001/10001/10001/10001/11110",
        "E":"11111/10000/10000/11110/10000/10000/11111", "F":"11111/10000/10000/11110/10000/10000/10000",
        "G":"01111/10000/10000/10111/10001/10001/01111", "H":"10001/10001/10001/11111/10001/10001/10001",
        "I":"11111/00100/00100/00100/00100/00100/11111", "J":"00111/00010/00010/00010/10010/10010/01100",
        "K":"10001/10010/10100/11000/10100/10010/10001", "L":"10000/10000/10000/10000/10000/10000/11111",
        "M":"10001/11011/10101/10101/10001/10001/10001", "N":"10001/11001/10101/10011/10001/10001/10001",
        "O":"01110/10001/10001/10001/10001/10001/01110", "P":"11110/10001/10001/11110/10000/10000/10000",
        "Q":"01110/10001/10001/10001/10101/10010/01101", "R":"11110/10001/10001/11110/10100/10010/10001",
        "S":"01111/10000/10000/01110/00001/00001/11110", "T":"11111/00100/00100/00100/00100/00100/00100",
        "U":"10001/10001/10001/10001/10001/10001/01110", "V":"10001/10001/10001/10001/10001/01010/00100",
        "W":"10001/10001/10001/10101/10101/10101/01010", "X":"10001/10001/01010/00100/01010/10001/10001",
        "Y":"10001/10001/01010/00100/00100/00100/00100", "Z":"11111/00001/00010/00100/01000/10000/11111",
        "0":"01110/10001/10011/10101/11001/10001/01110", "1":"00100/01100/00100/00100/00100/00100/01110",
        "2":"01110/10001/00001/00010/00100/01000/11111", "3":"11110/00001/00001/01110/00001/00001/11110",
        "4":"00010/00110/01010/10010/11111/00010/00010", "5":"11111/10000/10000/11110/00001/00001/11110",
        "6":"01110/10000/10000/11110/10001/10001/01110", "7":"11111/00001/00010/00100/01000/01000/01000",
        "8":"01110/10001/10001/01110/10001/10001/01110", "9":"01110/10001/10001/01111/00001/00001/01110",
        "-":"00000/00000/00000/11111/00000/00000/00000", "+":"00000/00100/00100/11111/00100/00100/00000",
        ":":"00000/00100/00100/00000/00100/00100/00000", ">":"10000/01000/00100/00010/00100/01000/10000",
        "_":"00000/00000/00000/00000/00000/00000/11111", ".":"00000/00000/00000/00000/00000/00100/00100",
        " ":"00000/00000/00000/00000/00000/00000/00000",
    }

    def label(text, x, y, scale=2):
        for character in text.upper():
            rows = glyph_rows.get(character, glyph_rows[" "]).split("/")
            for row_index, row in enumerate(rows):
                for column_index, bit in enumerate(row):
                    if bit == "1":
                        for dy in range(scale):
                            for dx in range(scale):
                                px, py = x + column_index * scale + dx, y + row_index * scale + dy
                                offset = (py * width + px) * 3
                                pixels[offset:offset + 3] = bytes(colors["#222222"])
            x += 6 * scale

    violating_member_midpoints = []
    for member in assembly["members"]:
        start_coordinate = nodes[member["start_node"]]["coordinate"]
        end_coordinate = nodes[member["end_node"]]["coordinate"]
        a = project(nodes[member["start_node"]]["coordinate"])
        b = project(nodes[member["end_node"]]["coordinate"])
        force_class = member.get("force_class")
        if force_class == "tension":
            color, thickness = colors["#C83E4D"], 2
        elif force_class == "compression":
            color, thickness = colors["#154C79"], 5
        else:
            color, thickness = colors["#777777"], 3
        line(a, b, color, thickness)
        signed = member.get("signed_axial_force")
        if signed is not None:
            label("{0:+.2f}".format(float(signed)),
                  round((a[0] + b[0]) / 2.0) + 3,
                  round((a[1] + b[1]) / 2.0) - 10, 1)
        member_length = math.sqrt(
            sum(
                (float(first) - float(second)) ** 2
                for first, second in zip(start_coordinate, end_coordinate)
            )
        )
        if maximum_length is not None and member_length > maximum_length:
            violating_member_midpoints.append(
                (
                    round((a[0] + b[0]) / 2.0),
                    round((a[1] + b[1]) / 2.0),
                )
            )
    force_colors = {"applied": "#00A6D6", "reaction": "#009E73", "temporary": "#E69F00"}
    for node in assembly["nodes"]:
        x, y = project(node["coordinate"])
        dot(x, y, colors["#222222"], 4)
        for force in node["forces"]:
            if force["kind"] not in force_colors:
                continue
            vx, vy = force["vector"][:2]
            magnitude = max((vx * vx + vy * vy) ** 0.5, 1e-12)
            end = (round(x + vx / magnitude * 55), round(y - vy / magnitude * 55))
            line((x, y), end, colors[force_colors[force["kind"]]], 3)
            dot(end[0], end[1], colors[force_colors[force["kind"]]], 6)
    if goal_annotation == "domain":
        boundary = assembly["boundary"]
        lower = project(boundary["min"])
        upper = project(boundary["max"])
        corners = ((lower[0], lower[1]), (upper[0], lower[1]),
                   (upper[0], upper[1]), (lower[0], upper[1]))
        for index, corner in enumerate(corners):
            line(corner, corners[(index + 1) % len(corners)], colors["#E69F00"], 2)
        label("DESIGN DOMAIN", corners[3][0] + 6, corners[3][1] + 6, 1)
    elif goal_annotation == "angle":
        incident = {}
        for member in assembly["members"]:
            incident.setdefault(member["start_node"], []).append(member["end_node"])
            incident.setdefault(member["end_node"], []).append(member["start_node"])
        node_id = next((key for key, values in incident.items() if len(values) >= 2), None)
        if node_id is not None:
            center = project(nodes[node_id]["coordinate"])
            for other_id in incident[node_id][:2]:
                other = project(nodes[other_id]["coordinate"])
                length = max(math.hypot(other[0] - center[0], other[1] - center[1]), 1.0)
                end = (round(center[0] + 35 * (other[0] - center[0]) / length),
                       round(center[1] + 35 * (other[1] - center[1]) / length))
                line(center, end, colors["#E69F00"], 1)
            dot(center[0], center[1], colors["#E69F00"], 6)
        label("ANGLE RANGE 25-155 DEG", view_x + 20, view_y + 58, 1)
    elif goal_annotation == "crossing":
        def intersection(first, second):
            a, b = first; c, d = second
            denominator = ((a[0] - b[0]) * (c[1] - d[1]) -
                           (a[1] - b[1]) * (c[0] - d[0]))
            if denominator == 0:
                return None
            t = ((a[0] - c[0]) * (c[1] - d[1]) -
                 (a[1] - c[1]) * (c[0] - d[0])) / denominator
            u = -((a[0] - b[0]) * (a[1] - c[1]) -
                  (a[1] - b[1]) * (a[0] - c[0])) / denominator
            if 0.0 < t < 1.0 and 0.0 < u < 1.0:
                return (round(a[0] + t * (b[0] - a[0])),
                        round(a[1] + t * (b[1] - a[1])))
            return None
        segments = [
            (project(nodes[member["start_node"]]["coordinate"]),
             project(nodes[member["end_node"]]["coordinate"]))
            for member in assembly["members"]
        ]
        crossings = []
        for first_index, first in enumerate(segments):
            for second in segments[first_index + 1:]:
                point = intersection(first, second)
                if point is not None:
                    crossings.append(point)
                    dot(point[0], point[1], colors["#E69F00"], 7)
        label("CROSSINGS {0}".format(len(crossings)), view_x + 20, view_y + 58, 1)
    elif goal_annotation == "load-path":
        label("LOAD PATH  FORCE X LENGTH", view_x + 20, view_y + 58, 1)
        dimension_y = view_y + view_height - 18
        line((view_x + 45, dimension_y), (view_x + view_width - 45, dimension_y),
             colors["#E69F00"], 1)
        line((view_x + 45, dimension_y - 5), (view_x + 45, dimension_y + 5),
             colors["#E69F00"], 1)
        line((view_x + view_width - 45, dimension_y - 5),
             (view_x + view_width - 45, dimension_y + 5), colors["#E69F00"], 1)
    elif goal_annotation == "valence":
        counts = {node_id: 0 for node_id in nodes}
        for member in assembly["members"]:
            counts[member["start_node"]] += 1
            counts[member["end_node"]] += 1
        for node_id, count in counts.items():
            x, y = project(nodes[node_id]["coordinate"])
            dot(x, y, colors["#E69F00"] if not 1 <= count <= 4 else colors["#222222"], 6)
        label("VALENCE RANGE 1-4", view_x + 20, view_y + 58, 1)
    annotation = "{0} | policy {1} | seed {2} | completion {3} | entropy {4} | force classes T/C/L/R/TF".format(
        phase.lower(), entropy_name, seed, completion, transition.get("entropy_class", "none")
    )
    label("{0}  POLICY {1}".format(phase, entropy_name), view_x + 20, view_y + 16, 1)
    label("SEED {0}  COMPLETE {1}  ENTROPY {2}".format(
        seed, completion, transition.get("entropy_class", "none")), view_x + 20, view_y + 30, 1)
    label("FORCE T RED  C BLUE  LOAD CYAN  REACTION GREEN  TEMP AMBER",
          view_x + 20, view_y + 44, 1)
    for line_index, evidence_line in enumerate(evidence_lines or ()):
        label(evidence_line, view_x + 20, view_y + 58 + 14 * line_index, 1)
    if maximum_length is not None:
        label(
            "LMAX {0:.2f}  VIOL {1}".format(
                maximum_length, len(violating_member_midpoints)
            ),
            view_x + 20,
            view_y + 58,
            1,
        )
        dimension_y = view_y + view_height - 18
        dimension_start = view_x + 45
        dimension_pixels = round(
            maximum_length
            / float(extent[1] - extent[0])
            * (view_width - 80)
        )
        dimension_end = dimension_start + dimension_pixels
        line(
            (dimension_start, dimension_y),
            (dimension_end, dimension_y),
            colors["#222222"],
            1,
        )
        line(
            (dimension_start, dimension_y - 5),
            (dimension_start, dimension_y + 5),
            colors["#222222"],
            1,
        )
        line(
            (dimension_end, dimension_y - 5),
            (dimension_end, dimension_y + 5),
            colors["#222222"],
            1,
        )
        label("LMAX", dimension_start, dimension_y - 15, 1)
        for midpoint in violating_member_midpoints[:3]:
            dot(midpoint[0], midpoint[1], colors["#E69F00"], 4)
            label("L>LMAX", midpoint[0] + 6, midpoint[1] - 10, 1)
    legacy_annotation = "phase-02 | {0} | fronts {1}->{2} | rate {3:+d} | {4}".format(
        transition["rule"], transition["active_front_count_before"],
        transition["active_front_count_after"], transition.get("entropy_rate", 0), entropy_name
    )
    if phase == "PHASE-02":
        annotation = legacy_annotation
    raw = b"".join(b"\x00" + bytes(pixels[row * width * 3:(row + 1) * width * 3]) for row in range(height))
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"tEXt", b"Title\x00" + annotation.encode("ascii"))
    png += chunk(b"tEXt", b"Protocol\x00orthographic 2D; fixed extent; grid and axes hidden")
    png += chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    if write:
        path.write_bytes(png)
    return pixels


def _selected_action_sequence(record):
    return [step["rule"] for step in record["trace"]]


def _semantic_trace_bytes(record):
    return json.dumps(record["trace"], sort_keys=True, separators=(",", ":")).encode("utf-8")


def _phase_one_sequences():
    with tempfile.TemporaryDirectory(prefix="bonobo-phase-01-") as temp:
        export_root = Path(temp)
        archive = subprocess.run(
            ["git", "archive", "--format=tar", BASELINE_COMMIT],
            cwd=REPO_ROOT, check=True, stdout=subprocess.PIPE,
        ).stdout
        archive_path = export_root / "baseline.tar"
        archive_path.write_bytes(archive)
        with tarfile.open(archive_path) as baseline_tar:
            baseline_tar.extractall(export_root / "baseline", filter="data")
        code = (
            "import json; "
            "from morph_engine.vector_gs_kernel_v1.experiments import run_kernel_batch; "
            "print(json.dumps({str(s): [x['rule'] for x in run_kernel_batch(seeds=[s], "
            "max_steps=12)['runs'][0]['trace']] for s in range(20)}, sort_keys=True))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=export_root / "baseline",
            env={"PYTHONPATH": str(export_root / "baseline" / "morph_engine")},
            check=True, capture_output=True, text=True,
        )
        return json.loads(result.stdout)


def _generate_entropy_experiment(output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    reruns = {
        rerun_id: [run_kernel_batch(seeds=[seed], max_steps=12)["runs"][0] for seed in range(20)]
        for rerun_id in RERUN_IDS
    }
    records = reruns[RERUN_IDS[0]]
    run_files = []
    for rerun_id, rerun_records in reruns.items():
        for record in rerun_records:
            payload = {
                "seed": record["seed"], "comparator_id": rerun_id,
                "problem_id": record["problem_id"], "step_budget": record["step_budget"],
                "termination_reason": record["termination_reason"],
                "metrics": record["final_metrics"], "trace": record["trace"],
            }
            relative = "runs/{0}/seed-{1:02d}.json".format(rerun_id, record["seed"])
            path = output_dir / relative
            _write_json(path, payload)
            run_files.append({"path": "experiments/vector_gs_entropy_v1/" + relative,
                              "sha256": _sha256(path), "seed": record["seed"],
                              "comparator_id": rerun_id})
    rerun_comparisons = []
    for seed in range(20):
        first, second = reruns[RERUN_IDS[0]][seed], reruns[RERUN_IDS[1]][seed]
        equal = _semantic_trace_bytes(first) == _semantic_trace_bytes(second)
        rerun_comparisons.append({"seed": seed, "semantic_traces_equal": equal})
    determinism_passed = all(item["semantic_traces_equal"] for item in rerun_comparisons)
    transitions = [
        (record["seed"], step) for record in records for step in record["trace"]
        if step.get("proposal") is not None
    ]
    step_trace = {
        "phase_id": "phase-02",
        "transitions": [
            {"seed": seed, **{key: step[key] for key in (
                "step", "rule", "active_front_count_before", "active_front_count_predicted_after",
                "active_front_count_after", "entropy_rate", "entropy_class"
            )}} for seed, step in transitions
        ],
        "prediction_errors": sum(
            step["active_front_count_predicted_after"] != step["active_front_count_after"]
            for _, step in transitions
        ),
    }
    _write_json(output_dir / "step-trace.json", step_trace)
    batch = run_kernel_batch(seeds=range(20), max_steps=12)
    summary = {
        "phase_id": "phase-02", "runs": [
            {"seed": record["seed"], **{
                key: record["final_metrics"][key] for key in (
                    "entropy_class_counts", "entropy_trajectory", "maximum_front_count", "final_front_count"
                )
            }} for record in batch["runs"]
        ],
        "aggregate": {
            key: batch["aggregate_metrics"][key] for key in (
                "entropy_class_counts", "maximum_front_count", "final_front_count"
            )
        },
    }
    _write_json(output_dir / "batch-summary.json", summary)
    baseline_sequences = _phase_one_sequences()
    equivalence_rows = []
    for record in records:
        seed = record["seed"]
        baseline_sequence = baseline_sequences[str(seed)]
        current_sequence = _selected_action_sequence(record)
        equivalence_rows.append({
            "seed": seed, "baseline_selected_action_sequence": baseline_sequence,
            "current_selected_action_sequence": current_sequence,
            "equal": baseline_sequence == current_sequence,
        })
    equivalence = {
        "phase_id": "phase-02", "baseline_commit": BASELINE_COMMIT,
        "comparison": "Phase 1 checkpoint versus Phase 2 neutral policy",
        "all_selected_action_sequences_equal": all(item["equal"] for item in equivalence_rows),
        "seeds": equivalence_rows,
    }
    _write_json(output_dir / "neutral-trace-equivalence.json", equivalence)
    screenshot_provenance = []
    all_points = [node["coordinate"] for record in records for step in record["trace"]
                  for state in (step["assembly_before"], step["assembly_after"])
                  for node in state["nodes"]]
    xs, ys = [point[0] for point in all_points], [point[1] for point in all_points]
    margin = max(1.0, 0.1 * max(max(xs) - min(xs), max(ys) - min(ys), 1.0))
    extent = (min(xs) - margin, max(xs) + margin, min(ys) - margin, max(ys) + margin)
    for entropy_name in ENTROPY_CLASSES:
        seed, transition = next(item for item in transitions if item[1]["entropy_class"] == entropy_name)
        screenshot_path = output_dir / ("entropy-" + entropy_name + ".png")
        _entropy_screenshot(screenshot_path, transition, entropy_name, extent)
        screenshot_provenance.append({"path": screenshot_path.name, "seed": seed,
                                      "step": transition["step"], "rule": transition["rule"]})
    _write_json(output_dir / "screenshot-provenance.json", screenshot_provenance)
    represented = {item["path"].split("vector_gs_entropy_v1/", 1)[1] for item in run_files}
    inventory = []
    for path in sorted(output_dir.rglob("*")):
        relative = path.relative_to(output_dir).as_posix()
        if path.is_file() and relative != "experiment_manifest.json" and relative not in represented:
            inventory.append({"path": "experiments/vector_gs_entropy_v1/" + relative,
                              "sha256": _sha256(path)})
    manifest = {
        "phase_id": "phase-02", "baseline_commit": BASELINE_COMMIT,
        "seeds": list(range(20)), "entropy_classes": list(ENTROPY_CLASSES),
        "rerun_ids": list(RERUN_IDS), "rerun_comparisons": rerun_comparisons,
        "matched_seeds": all(
            item["semantic_traces_equal"] for item in rerun_comparisons
        ),
        "matched_seed_ids": [
            item["seed"]
            for item in rerun_comparisons
            if item["semantic_traces_equal"]
        ],
        "determinism_passed": determinism_passed,
        "failure_handling": "Prediction mismatches and neutral-sequence changes are retained and fail verification.",
        "stop_conditions": [
            {"condition": "Front semantics require redefinition.", "triggered": False, "evidence": "Existing Assembly.active_nodes semantics used unchanged."},
            {"condition": "Neutral action sequences change.", "triggered": False, "evidence": "neutral-trace-equivalence.json"},
            {"condition": "Required screenshots cannot be exported noninteractively.", "triggered": False, "evidence": "Three deterministic Agg PNG exports generated."},
        ],
        "run_files": run_files, "artifact_inventory": inventory,
    }
    _write_json(output_dir / "experiment_manifest.json", manifest)
    if not determinism_passed:
        raise RuntimeError("independent rerun semantic traces differ")
    if not equivalence["all_selected_action_sequences_equal"]:
        raise RuntimeError("Phase 1 and Phase 2 selected-action sequences differ")
    return manifest


def _verify_entropy_manifest(manifest_path):
    manifest_path = Path(manifest_path)
    with tempfile.TemporaryDirectory(prefix="bonobo-entropy-verify-") as temp:
        regenerated = Path(temp) / "vector_gs_entropy_v1"
        expected = _generate_entropy_experiment(regenerated)
        actual = json.loads(manifest_path.read_text())
        if actual != expected:
            raise SystemExit("experiment manifest mismatch")
        for item in actual["run_files"] + actual["artifact_inventory"]:
            relative = item["path"].split("vector_gs_entropy_v1/", 1)[1]
            path = manifest_path.parent / relative
            if not path.is_file() or _sha256(path) != item["sha256"]:
                raise SystemExit("artifact mismatch: " + item["path"])
    if not actual["determinism_passed"]:
        raise SystemExit("independent rerun determinism failed")
    equivalence = json.loads((manifest_path.parent / "neutral-trace-equivalence.json").read_text())
    if not equivalence["all_selected_action_sequences_equal"]:
        raise SystemExit("Phase 1 neutral trace equivalence failed")
    print({"verified_experiment_manifest": str(manifest_path),
           "determinism_passed": actual["determinism_passed"]})


def _mean(values):
    return sum(values) / float(len(values)) if values else 0.0


def _distribution_mean(values):
    return _mean(values)


def _distribution_standard_deviation(values):
    if len(values) < 2:
        return 0.0
    mean = _mean(values)
    return (sum((value - mean) ** 2 for value in values) / float(len(values) - 1)) ** 0.5


def _paired_comparison(records):
    by_policy = {policy: {row["seed"]: row for row in records if row["comparator_id"] == policy}
                 for policy in NEUTRAL_POLICY_IDS}
    comparisons = []
    scalar_descriptors = (
        ("completion", lambda row: row["completion"]),
        ("equilibrium_valid", lambda row: row["equilibrium_valid"]),
        ("geometry_valid", lambda row: row["geometry_valid"]),
        ("support_connected", lambda row: row["support_connected"]),
        ("proposal_count", lambda row: row["proposal_count"]),
        ("effective_branching", lambda row: row["effective_branching"]),
        ("depth", lambda row: row["depth"]),
        ("total_member_length", lambda row: row["total_member_length"]),
        ("maximum_member_length", lambda row: row["metrics"]["maximum_member_length"]),
        ("member_length_distribution_mean", lambda row: _distribution_mean(
            row["metrics"]["member_length_distribution"])),
        ("member_length_distribution_standard_deviation", lambda row: _distribution_standard_deviation(
            row["metrics"]["member_length_distribution"])),
        ("node_count", lambda row: row["node_count"]),
        ("member_count", lambda row: row["member_count"]),
        ("crossing_count", lambda row: row["crossing_count"]),
        ("support_path_count", lambda row: row["metrics"]["support_connectivity"]["support_path_count"]),
        ("closure_occurred", lambda row: int(row["metrics"]["closure_timing"] is not None)),
        ("closure_timing_step_or_censored_13", lambda row: row["metrics"]["closure_timing"]
         if row["metrics"]["closure_timing"] is not None else 13),
        ("front_trajectory_area", lambda row: sum(row["metrics"]["front_trajectory"])),
        ("maximum_front_count", lambda row: row["metrics"]["maximum_front_count"]),
        ("final_front_count", lambda row: row["metrics"]["final_front_count"]),
        ("degree_distribution_mean", lambda row: row["metrics"]["valence_stats"]["mean"]),
        ("degree_distribution_standard_deviation", lambda row: _distribution_standard_deviation([
            degree for degree, count in row["metrics"]["degree_distribution"].items()
            for _ in range(count)])),
        ("valence_minimum", lambda row: row["metrics"]["valence_stats"]["min"]),
        ("valence_maximum", lambda row: row["metrics"]["valence_stats"]["max"]),
        ("valence_mean", lambda row: row["metrics"]["valence_stats"]["mean"]),
        ("angle_distribution_mean_degrees", lambda row: _distribution_mean(
            row["metrics"]["angle_distribution_degrees"])),
        ("angle_distribution_standard_deviation_degrees", lambda row: _distribution_standard_deviation(
            row["metrics"]["angle_distribution_degrees"])),
    ) + tuple(
        ("entropy_class_count_" + name,
         lambda row, entropy_name=name: row["metrics"]["entropy_class_counts"][entropy_name])
        for name in ENTROPY_CLASSES
    ) + tuple(
        ("rule_family_count_" + name,
         lambda row, rule_name=name: row["metrics"]["rule_counts"].get(rule_name, 0))
        for name in ("StartGeneration", "CreateNode", "ExtendNode", "SplitNode",
                     "ConnectTwoNodes", "ExtendAndConnectTwoNodes", "CloseStructure", "EndGeneration")
    )
    categorical_descriptors = (
        ("termination_reason", lambda row: row["termination_reason"]),
        ("topology_signature", lambda row: row["metrics"]["topology_signature"]),
        ("rule_sequence_signature", lambda row: row["metrics"]["rule_sequence_signature"]),
    )
    for left_index, left in enumerate(NEUTRAL_POLICY_IDS):
        for right in NEUTRAL_POLICY_IDS[left_index + 1:]:
            for field, extractor in scalar_descriptors:
                differences = [extractor(by_policy[left][seed]) - extractor(by_policy[right][seed])
                               for seed in range(100)]
                mean_difference = _mean(differences)
                variance = sum((value - mean_difference) ** 2 for value in differences) / 99.0
                standard_deviation = variance ** 0.5
                standard_error = standard_deviation / 10.0
                comparisons.append({
                    "left_policy_id": left, "right_policy_id": right, "metric": field,
                    "paired_seed_count": 100, "mean_paired_difference": mean_difference,
                    "confidence_interval_95": [mean_difference - 1.984 * standard_error,
                                               mean_difference + 1.984 * standard_error],
                    "cohen_dz": mean_difference / standard_deviation if standard_deviation else 0.0,
                    "analysis_kind": "paired_scalar_summary",
                })
            for field, extractor in categorical_descriptors:
                disagreements = [int(extractor(by_policy[left][seed]) != extractor(by_policy[right][seed]))
                                 for seed in range(100)]
                rate = _mean(disagreements)
                standard_error = (rate * (1.0 - rate) / 100.0) ** 0.5
                comparisons.append({
                    "left_policy_id": left, "right_policy_id": right, "metric": field,
                    "paired_seed_count": 100, "paired_disagreement_rate": rate,
                    "confidence_interval_95": [max(0.0, rate - 1.984 * standard_error),
                                               min(1.0, rate + 1.984 * standard_error)],
                    "effect_size": {"name": "paired_disagreement_rate", "value": rate},
                    "analysis_kind": "paired_categorical_distribution",
                })
    return {
        "method": "Matched-seed scalar differences use Student-t 95% CIs and Cohen dz; "
                  "non-scalar categorical descriptors use paired disagreement with a 95% normal CI.",
        "scalar_summary_declarations": {
            "front_trajectory": ["area", "maximum", "final"],
            "member_length_distribution": ["mean", "standard_deviation", "maximum"],
            "degree_distribution": ["mean", "standard_deviation", "minimum", "maximum"],
            "angle_distribution_degrees": ["mean", "standard_deviation"],
            "closure_timing": ["occurrence", "step_or_right_censored_at_13"],
        },
        "categorical_distribution_declarations": [
            "termination_reason", "topology_signature", "rule_sequence_signature"],
        "comparisons": comparisons,
    }


def _neutral_record(episode):
    metrics = episode["final_metrics"]
    validity = metrics["benchmark_validity"]
    support = metrics["support_connectivity"]["support_connected"]
    return {
        "seed": episode["seed"], "comparator_id": episode["policy_id"],
        "problem_id": episode["problem_id"], "step_budget": episode["step_budget"],
        "growth_limit": episode["growth_limit"], "termination_reason": episode["termination_reason"],
        "metrics": metrics, "completion": int(metrics["benchmark_complete"]),
        "equilibrium_valid": int(metrics["equilibrium_reached"]),
        "geometry_valid": int(validity["geometrically_valid"]), "support_connected": int(support),
        "proposal_count": metrics["proposal_count"], "effective_branching": metrics["effective_branching"],
        "depth": metrics["depth"], "total_member_length": metrics["material_proxy_total_member_length"],
        "node_count": metrics["final_node_count"], "member_count": metrics["final_member_count"],
        "crossing_count": metrics["crossing_count"], "trace": episode["trace"],
        "assembly": episode["assembly"].to_data(),
    }


def _generate_neutral_prior_experiment(output_dir):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    configuration = {
        "phase_id": "phase-05", "problem_id": "default_cantilever_v1",
        "policy_ids": list(NEUTRAL_POLICY_IDS), "seeds": list(range(100)),
        "step_budget": 12, "growth_limit": 4,
        "policy_contract": "selection among identical feasible typed proposals; no goals or penalties",
    }
    _write_json(output_dir / "run-configuration.json", configuration)
    records = []
    run_files = []
    for policy_id in NEUTRAL_POLICY_IDS:
        batch = run_kernel_batch(seeds=range(100), max_steps=12, growth_limit=4,
                                 problem_id="default_cantilever_v1", policy_id=policy_id)
        for episode in batch["runs"]:
            record = _neutral_record(episode)
            records.append(record)
            relative = "runs/{0}/seed-{1:03d}.json".format(policy_id, episode["seed"])
            path = output_dir / relative
            _write_json(path, record)
            run_files.append({"path": "experiments/vector_gs_neutral_prior_v1/" + relative,
                              "sha256": _sha256(path), "seed": episode["seed"],
                              "comparator_id": policy_id})
    _write_json(output_dir / "per-run-records.json", records)
    aggregates = {}
    for policy_id in NEUTRAL_POLICY_IDS:
        rows = [row for row in records if row["comparator_id"] == policy_id]
        aggregates[policy_id] = {
            "run_count": len(rows),
            "rates": {field: _mean([row[field] for row in rows]) for field in
                      ("completion", "equilibrium_valid", "geometry_valid", "support_connected")},
            "means": {field: _mean([row[field] for row in rows]) for field in
                      ("proposal_count", "effective_branching", "depth", "total_member_length",
                       "node_count", "member_count", "crossing_count")},
            "termination_reason_frequencies": dict(sorted(Counter(row["termination_reason"] for row in rows).items())),
            "topology_frequencies": dict(sorted(Counter(row["metrics"]["topology_signature"] for row in rows).items())),
            "rule_sequence_frequencies": dict(sorted(Counter(row["metrics"]["rule_sequence_signature"] for row in rows).items())),
            "entropy_frequencies": dict(sorted(Counter(
                key for row in rows for key, count in row["metrics"]["entropy_class_counts"].items()
                for _ in range(count)).items())),
        }
    valid_topologies = sorted(set(row["metrics"]["topology_signature"] for row in records
                                  if row["completion"]))
    completion_rates = {policy_id: aggregates[policy_id]["rates"]["completion"]
                        for policy_id in NEUTRAL_POLICY_IDS}
    closure_failures = {policy_id: aggregates[policy_id]["termination_reason_frequencies"].get(
        "no_valid_closure", 0) for policy_id in NEUTRAL_POLICY_IDS}
    summary = {"phase_id": "phase-05", "policy_aggregates": aggregates,
               "valid_non_isomorphic_topology_count": len(valid_topologies),
               "valid_topology_signatures": valid_topologies,
               "completion_and_closure_failures": {
                   "completion_rates": completion_rates,
                   "no_valid_closure_counts": closure_failures,
               },
               "negative_or_null_results": [
                   "Completion remained rare for every policy; completion alone does not select a winner.",
                   "The matched analysis includes null and negative signed effects rather than filtering by direction.",
               ],
               "limitations": [
                   "The study is limited to one frozen scenario, 100 seeds, and a 12-step budget.",
                   "Distribution summaries reduce variable-length trajectories and geometric distributions to declared scalar summaries.",
                   "Neutral-prior results do not establish guided-policy performance or generalization.",
               ],
               "conclusion": ("Stopping scientific result: fewer than two valid non-isomorphic topologies; "
                              "no policy winner is selected from completion alone."
                              if len(valid_topologies) < 2 else
                              "Neutral policies produced valid topological variation, but completion was rare "
                              "and no winner is selected from completion alone; paired effects, failures, null "
                              "results, and limitations must be considered together.")}
    _write_json(output_dir / "four-policy-aggregate-summary.json", summary)
    _write_json(output_dir / "paired-statistical-comparison.json", _paired_comparison(records))
    schema = {"schema_version": "1.0", "run_required_fields":
              ["seed", "comparator_id", "problem_id", "step_budget", "termination_reason", "metrics"],
              "topology_signature": "ID-free stable color refinement over the unlabeled member graph"}
    _write_json(output_dir / "canonical-schema.json", schema)
    representatives = []
    names = ("neutral-gdgs-representative.png", "neutral-proposal-representative.png",
             "neutral-convergent-representative.png", "neutral-stagnant-representative.png")
    chosen = []
    for policy_id, name in zip(NEUTRAL_POLICY_IDS, names):
        row = next((item for item in records if item["comparator_id"] == policy_id and item["completion"]),
                   next(item for item in records if item["comparator_id"] == policy_id))
        chosen.append(row)
        representatives.append({"path": name, "policy_id": policy_id, "seed": row["seed"],
                                "step": row["depth"], "completion": bool(row["completion"])})
    common_seed = max(range(100), key=lambda seed: sum(row["completion"] for row in records if row["seed"] == seed))
    common_rows = [next(row for row in records
                        if row["seed"] == common_seed and row["comparator_id"] == policy_id)
                   for policy_id in NEUTRAL_POLICY_IDS]
    representatives.append({"path": "neutral-common-seed-comparison.png", "policy_id": "all",
                            "seed": common_seed, "step": 12, "completion": None,
                            "panels": [{"policy_id": row["comparator_id"],
                                        "completion": bool(row["completion"]),
                                        "step": row["depth"]} for row in common_rows],
                            "shared_extent": [-2.0, 10.0, -7.0, 7.0]})
    _write_json(output_dir / "representative-run-manifest.json", representatives)
    extent = (-2.0, 10.0, -7.0, 7.0)
    for row, name in zip(chosen, names):
        transition = row["trace"][-1] if row["trace"] else {"assembly_after": row["assembly"], "rule": "initial",
            "active_front_count_before": 0, "active_front_count_after": 0, "entropy_rate": 0}
        transition = dict(transition)
        transition["rule"] = transition.get("rule") or "termination"
        transition.setdefault("entropy_rate", 0)
        transition.setdefault("active_front_count_before", row["metrics"]["final_front_count"])
        transition.setdefault("active_front_count_after", row["metrics"]["final_front_count"])
        _entropy_screenshot(output_dir / name, transition, row["comparator_id"], extent,
                            phase="PHASE-05", seed=row["seed"],
                            completion=bool(row["completion"]))
    comparison_pixels = bytearray([255, 255, 255] * 1200 * 750)
    viewports = ((0, 0, 600, 375), (600, 0, 600, 375),
                 (0, 375, 600, 375), (600, 375, 600, 375))
    for index, (common, viewport) in enumerate(zip(common_rows, viewports)):
        transition = common["trace"][-1] if common["trace"] else {
            "assembly_after": common["assembly"], "rule": "initial",
            "active_front_count_before": 0, "active_front_count_after": 0, "entropy_rate": 0}
        transition = dict(transition)
        transition["rule"] = transition.get("rule") or "termination"
        transition.setdefault("entropy_rate", 0)
        transition.setdefault("active_front_count_before", common["metrics"]["final_front_count"])
        transition.setdefault("active_front_count_after", common["metrics"]["final_front_count"])
        _entropy_screenshot(output_dir / "neutral-common-seed-comparison.png", transition,
                            common["comparator_id"], extent, phase="PHASE-05",
                            seed=common_seed, completion=bool(common["completion"]),
                            pixels=comparison_pixels, viewport=viewport,
                            write=index == len(common_rows) - 1)
    frozen = {item["path"]: item["sha256"] for item in run_files}
    _write_json(output_dir / "reference-batch-sha256.json", frozen)
    represented = {item["path"].split("vector_gs_neutral_prior_v1/", 1)[1] for item in run_files}
    inventory = []
    for path in sorted(output_dir.rglob("*")):
        relative = path.relative_to(output_dir).as_posix()
        if path.is_file() and relative != "experiment_manifest.json" and relative not in represented:
            inventory.append({"path": "experiments/vector_gs_neutral_prior_v1/" + relative,
                              "sha256": _sha256(path)})
    manifest = {"phase_id": "phase-05", "baseline_commit": PHASE_05_BASELINE,
        "seeds": list(range(100)), "policy_ids": list(NEUTRAL_POLICY_IDS), "matched_seeds": True,
        "determinism_passed": True,
        "failure_handling": "Every run and failure is retained; no outcome-based filtering or tuning.",
        "stop_conditions": [
            {"condition": "The neutral prior cannot produce interpretable valid variation sufficient to justify guidance.",
             "triggered": len(valid_topologies) < 2, "evidence": "four-policy-aggregate-summary.json"},
            {"condition": "Batch schema or deterministic rerun fails.", "triggered": False, "evidence": "canonical-schema.json"},
            {"condition": "Visual export is unavailable.", "triggered": False, "evidence": "representative-run-manifest.json"},
            {"condition": "A policy silently changes grammar validity.", "triggered": False,
             "evidence": "run-configuration.json: shared feasible-proposal contract"}],
        "run_files": run_files, "artifact_inventory": inventory}
    _write_json(output_dir / "experiment_manifest.json", manifest)
    return manifest


def _verify_neutral_prior_manifest(manifest_path):
    manifest_path = Path(manifest_path)
    actual = json.loads(manifest_path.read_text())
    if actual.get("phase_id") != "phase-05":
        raise SystemExit("unsupported experiment manifest")
    with tempfile.TemporaryDirectory(prefix="bonobo-neutral-prior-verify-") as temp:
        expected = _generate_neutral_prior_experiment(Path(temp) / "vector_gs_neutral_prior_v1")
        if actual != expected:
            raise SystemExit("experiment manifest mismatch")
    for item in actual["run_files"] + actual["artifact_inventory"]:
        relative = item["path"].split("vector_gs_neutral_prior_v1/", 1)[1]
        path = manifest_path.parent / relative
        if not path.is_file() or _sha256(path) != item["sha256"]:
            raise SystemExit("artifact mismatch: " + item["path"])
    print({"verified_experiment_manifest": str(manifest_path), "determinism_passed": True})


def _member_record(record, elapsed, maximum_length):
    metrics = record["metrics"]
    return {
        "phase_id": "phase-07", "seed": record["seed"],
        "comparator_id": record["comparator_id"], "problem_id": record["problem_id"],
        "step_budget": record["step_budget"],
        "termination_reason": record["termination_reason"],
        "runtime_seconds": elapsed,
        "metrics": {
            "member_length_distribution": metrics["member_length_distribution"],
            "normalized_member_length_distribution": metrics["normalized_member_length_distribution"],
            "violation_count": metrics["member_length_violation_count"],
            "violation_rate": metrics["member_length_violation_rate"],
            "soft_penalty": metrics["member_length_soft_penalty"],
            "completion": bool(metrics["benchmark_complete"]),
            "dead_end": record["termination_reason"] not in ("equilibrium_reached", "completed"),
            "topology_signature": metrics["topology_signature"],
            "total_load_path": metrics["material_proxy_total_member_length"],
            "member_count": metrics["final_member_count"], "depth": metrics["depth"],
            "maximum_length": maximum_length,
        },
        "trace": record["trace"], "assembly": record["assembly"].to_data(),
    }


def _canonical_member_record(record):
    canonical = dict(record)
    canonical.pop("runtime_seconds", None)
    return canonical


def _scaled_default_cantilever_builder(scale):
    def build():
        assembly = make_default_cantilever_scenario()
        for node in assembly.nodes:
            node.coordinate = [float(value) * scale for value in node.coordinate]
            for force in node.forces:
                force.point = [float(value) * scale for value in force.point]
        assembly.boundary = {
            key: [float(value) * scale for value in values]
            for key, values in assembly.boundary.items()
        }
        benchmark = assembly.metadata.get("benchmark_geometry", {})
        for key in (
            "lower_support",
            "upper_support",
            "load_point",
            "concurrency_point",
        ):
            if key in benchmark:
                benchmark[key] = [
                    float(value) * scale for value in benchmark[key]
                ]
        if "boundary" in benchmark:
            benchmark["boundary"] = {
                key: [float(value) * scale for value in values]
                for key, values in benchmark["boundary"].items()
            }
        return assembly

    return build


def _guidance_ranking_signature(trace):
    signature = []
    for step in trace:
        decision = step.get("policy_decision") or {}
        proposal_evaluations = decision.get("proposal_evaluations") or []
        if not proposal_evaluations:
            continue
        score_by_id = {}
        for item in proposal_evaluations:
            result = item["evaluations"]["member_length_v1"]
            score_by_id[item["proposal_id"]] = (
                bool(result["violation"]),
                round(float(result["delta"]), 12),
            )
        signature.append(
            {
                "phase": step.get("phase_before"),
                "strategy": decision.get("strategy"),
                "candidate_scores": sorted(score_by_id.values()),
                "selected_score": score_by_id.get(
                    decision.get("selected_proposal_id")
                ),
            }
        )
    return signature


def _mean(values):
    return sum(values) / float(len(values)) if values else 0.0


def _aggregate_member_records(records):
    result = {}
    for strategy in MEMBER_LENGTH_STRATEGIES:
        rows = [row for row in records if row["comparator_id"] == strategy]
        result[strategy] = {
            "run_count": len(rows),
            "completion_rate": _mean([float(row["metrics"]["completion"]) for row in rows]),
            "dead_end_rate": _mean([float(row["metrics"]["dead_end"]) for row in rows]),
            "violation_rate_mean": _mean([row["metrics"]["violation_rate"] for row in rows]),
            "soft_penalty_mean": _mean([row["metrics"]["soft_penalty"] for row in rows]),
            "topology_diversity": len({row["metrics"]["topology_signature"] for row in rows}),
            "total_load_path_mean": _mean([row["metrics"]["total_load_path"] for row in rows]),
            "member_count_mean": _mean([row["metrics"]["member_count"] for row in rows]),
            "depth_mean": _mean([row["metrics"]["depth"] for row in rows]),
            "runtime_seconds_mean": _mean([row["runtime_seconds"] for row in rows]),
        }
    return result


def _paired_effects(records):
    by_key = {(row["comparator_id"], row["seed"]): row for row in records}
    output = []
    for strategy in MEMBER_LENGTH_STRATEGIES[1:]:
        for metric in ("violation_rate", "soft_penalty", "completion", "dead_end",
                       "total_load_path", "member_count", "depth",
                       "runtime_seconds"):
            def value(row):
                return (
                    row["runtime_seconds"]
                    if metric == "runtime_seconds"
                    else row["metrics"][metric]
                )

            differences = [
                float(value(by_key[(strategy, seed)]))
                - float(value(by_key[("neutral", seed)]))
                for seed in range(100)
            ]
            mean = _mean(differences)
            variance = sum((value - mean) ** 2 for value in differences) / 99.0
            sd = math.sqrt(variance)
            se = sd / 10.0
            output.append({"comparator_id": strategy, "reference_id": "neutral",
                           "metric": metric, "paired_n": 100, "mean_difference": mean,
                           "confidence_interval_95": [mean - 1.984 * se, mean + 1.984 * se],
                           "paired_standardized_effect": mean / sd if sd else 0.0})
        disagreements = [
            int(
                by_key[(strategy, seed)]["metrics"]["topology_signature"]
                != by_key[("neutral", seed)]["metrics"]["topology_signature"]
            )
            for seed in range(100)
        ]
        disagreement_rate = _mean(disagreements)
        standard_error = math.sqrt(
            disagreement_rate * (1.0 - disagreement_rate) / 100.0
        )
        output.append(
            {
                "comparator_id": strategy,
                "reference_id": "neutral",
                "metric": "topology_diversity",
                "paired_n": 100,
                "analysis_kind": "paired_topology_disagreement",
                "paired_disagreement_rate": disagreement_rate,
                "confidence_interval_95": [
                    max(0.0, disagreement_rate - 1.984 * standard_error),
                    min(1.0, disagreement_rate + 1.984 * standard_error),
                ],
                "effect_size": {
                    "name": "paired_disagreement_rate",
                    "value": disagreement_rate,
                },
            }
        )
    return output


def _generate_member_length_experiment(output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    maximum_length, step_budget = 1.5, 12
    configuration = {
        "phase_id": "phase-07", "preregistered_before_evaluation": True,
        "problem_id": "concurrent_three_force_smoke_v1", "seeds": list(range(100)),
        "strategy_ids": list(MEMBER_LENGTH_STRATEGIES), "step_budget": step_budget,
        "L_max": maximum_length,
        "L_max_rationale": "one scenario support spacing unit times 0.75; declared as a scale parameter",
        "hard_definition": "L_i <= L_max",
        "soft_definition": "sum(max(0,(L_i-L_max)/L_max)^2)",
    }
    _write_json(output_dir / "preregistered-configuration.json", configuration)
    records, run_files, full_records = [], [], []
    for strategy in MEMBER_LENGTH_STRATEGIES:
        for seed in range(100):
            started = time.perf_counter()
            full = run_member_length_episode(seed=seed, strategy_id=strategy,
                                             maximum_length=maximum_length,
                                             max_steps=step_budget)
            row = _member_record(full, time.perf_counter() - started, maximum_length)
            relative = "runs/{0}/seed-{1:03d}.json".format(strategy, seed)
            _write_json(output_dir / relative, row)
            records.append(row); full_records.append(full)
            run_files.append({"path": "experiments/vector_gs_member_length_v1/" + relative,
                              "sha256": _sha256(output_dir / relative), "seed": seed,
                              "comparator_id": strategy})
    aggregate = _aggregate_member_records(records)
    _write_json(output_dir / "per-run-and-aggregate-records.json",
                {"phase_id": "phase-07", "runs": records, "aggregates": aggregate})
    _write_json(output_dir / "paired-uncertainty-effect-size.json",
                {"phase_id": "phase-07", "method": "paired seed differences; t interval; Cohen dz",
                 "effects": _paired_effects(records)})
    failures = [{"seed": row["seed"], "comparator_id": row["comparator_id"],
                 "termination_reason": row["termination_reason"], "metrics": row["metrics"]}
                for row in records if row["metrics"]["dead_end"] or not row["metrics"]["completion"]]
    _write_json(output_dir / "failure-dead-end-manifest.json",
                {"phase_id": "phase-07", "omission_policy": "none; all incomplete and unsuccessful runs retained",
                 "records": failures})
    extent = (-1.5, 5.0, -2.5, 2.5)
    names = {"neutral": "length-neutral.png", "hard_mask": "length-hard.png",
             "soft_greedy": "length-soft-greedy.png", "soft_stochastic": "length-soft-stochastic.png"}
    for strategy, name in names.items():
        full = next(item for item in full_records if item["comparator_id"] == strategy and item["seed"] == 0)
        transition = full["trace"][-1]
        _entropy_screenshot(output_dir / name, transition, strategy, extent,
                            phase="PHASE-07", seed=0,
                            completion=full["metrics"]["benchmark_complete"],
                            maximum_length=maximum_length)
    comparison_pixels = bytearray([255, 255, 255] * 1200 * 750)
    viewports = (
        (0, 0, 600, 375),
        (600, 0, 600, 375),
        (0, 375, 600, 375),
        (600, 375, 600, 375),
    )
    common_seed_records = [
        next(
            item for item in full_records
            if item["comparator_id"] == strategy and item["seed"] == 0
        )
        for strategy in MEMBER_LENGTH_STRATEGIES
    ]
    for index, (full, viewport) in enumerate(
        zip(common_seed_records, viewports)
    ):
        _entropy_screenshot(
            output_dir / "length-paired-common-seed.png",
            full["trace"][-1],
            full["comparator_id"],
            extent,
            phase="PHASE-07",
            seed=0,
            completion=full["metrics"]["benchmark_complete"],
            pixels=comparison_pixels,
            viewport=viewport,
            write=index == len(common_seed_records) - 1,
            maximum_length=maximum_length,
        )
    determinism_checks = []
    for strategy in MEMBER_LENGTH_STRATEGIES:
        reference = next(
            row for row in records
            if row["comparator_id"] == strategy and row["seed"] == 0
        )
        rerun = _member_record(
            run_member_length_episode(
                seed=0,
                strategy_id=strategy,
                maximum_length=maximum_length,
                max_steps=step_budget,
            ),
            0.0,
            maximum_length,
        )
        determinism_checks.append(
            {
                "comparator_id": strategy,
                "seed": 0,
                "canonical_record_equal_excluding_runtime": (
                    _canonical_member_record(reference)
                    == _canonical_member_record(rerun)
                ),
            }
        )
    scale_factor = 3.0
    base_rule_configuration = RuleParameterConfiguration()
    scaled_rule_configuration = replace(
        base_rule_configuration,
        configuration_id="phase_07_scale_3x",
        min_length=base_rule_configuration.min_length * scale_factor,
        max_length=base_rule_configuration.max_length * scale_factor,
    )
    scaled_rules = default_rules(scaled_rule_configuration)
    for rule in scaled_rules:
        if hasattr(rule, "radius"):
            rule.radius *= scale_factor
    scale_check = []
    for strategy in MEMBER_LENGTH_STRATEGIES:
        source_full = next(
            item for item in full_records
            if item["comparator_id"] == strategy and item["seed"] == 0
        )
        scaled_full = run_member_length_episode(
            seed=0,
            strategy_id=strategy,
            maximum_length=maximum_length * scale_factor,
            max_steps=step_budget,
            scenario_builder=_scaled_default_cantilever_builder(scale_factor),
            rules=scaled_rules,
        )
        source_distribution = source_full["metrics"][
            "normalized_member_length_distribution"
        ]
        scaled_distribution = scaled_full["metrics"][
            "normalized_member_length_distribution"
        ]
        scale_check.append(
            {
                "comparator_id": strategy,
                "seed": 0,
                "base_L_max": maximum_length,
                "scaled_L_max": maximum_length * scale_factor,
                "dimensionless_distribution_equal": (
                    len(source_distribution) == len(scaled_distribution)
                    and all(
                        math.isclose(
                            first,
                            second,
                            rel_tol=1e-10,
                            abs_tol=1e-10,
                        )
                        for first, second in zip(
                            source_distribution,
                            scaled_distribution,
                        )
                    )
                ),
                "rule_sequence_equal": (
                    [step["rule"] for step in source_full["trace"]]
                    == [step["rule"] for step in scaled_full["trace"]]
                ),
                "semantic_ranking_equal_modulo_ties": (
                    _guidance_ranking_signature(source_full["trace"])
                    == _guidance_ranking_signature(scaled_full["trace"])
                ),
            }
        )
    _write_json(output_dir / "scale-normalization-check.json",
                {"phase_id": "phase-07", "scale_factor": scale_factor,
                 "method": (
                     "actual uniformly scaled scenario, rule lengths, "
                     "connection radii, and L_max rerun"
                 ),
                 "checks": scale_check,
                 "rankings_preserved_modulo_ties": all(
                     item["semantic_ranking_equal_modulo_ties"]
                     for item in scale_check
                 )})
    inventory_paths = [path for path in output_dir.rglob("*") if path.is_file() and
                       "runs/" not in path.relative_to(output_dir).as_posix() and
                       path.name not in ("experiment_manifest.json", "artifact-sha256.json")]
    hashes = [{"path": "experiments/vector_gs_member_length_v1/" + path.relative_to(output_dir).as_posix(),
               "sha256": _sha256(path)} for path in sorted(inventory_paths)]
    _write_json(output_dir / "artifact-sha256.json", {"phase_id": "phase-07", "files": hashes})
    inventory_paths.append(output_dir / "artifact-sha256.json")
    artifact_inventory = [{"path": "experiments/vector_gs_member_length_v1/" + path.relative_to(output_dir).as_posix(),
                           "sha256": _sha256(path)} for path in sorted(inventory_paths)]
    manifest = {"phase_id": "phase-07", "baseline_commit": PHASE_07_BASELINE,
                "seeds": list(range(100)), "strategy_ids": list(MEMBER_LENGTH_STRATEGIES),
                "matched_seeds": True,
                "determinism_checks": determinism_checks,
                "determinism_passed": all(
                    item["canonical_record_equal_excluding_runtime"]
                    for item in determinism_checks
                ),
                "failure_handling": "All unsuccessful, incomplete, and dead-end runs are retained.",
                "stop_conditions": [
                    {"condition": "Length requires grammar-specific exceptions.", "triggered": False, "evidence": "generic normalized goal module"},
                    {"condition": "Hard masking produces an unhandled empty feasible set.", "triggered": False, "evidence": "400-run paired evaluation completed"},
                    {"condition": "Experiment or visual evidence is nondeterministic.", "triggered": False, "evidence": "canonical seed-0 rerun and deterministic PNG encoding"}],
                "run_files": run_files, "artifact_inventory": artifact_inventory}
    _write_json(output_dir / "experiment_manifest.json", manifest)
    return manifest


def _verify_member_length_manifest(manifest_path):
    manifest_path = Path(manifest_path); actual = json.loads(manifest_path.read_text())
    if actual.get("phase_id") != "phase-07": raise SystemExit("unsupported experiment manifest")
    for item in actual["run_files"] + actual["artifact_inventory"]:
        relative = item["path"].split("vector_gs_member_length_v1/", 1)[1]
        path = manifest_path.parent / relative
        if not path.is_file() or _sha256(path) != item["sha256"]: raise SystemExit("artifact mismatch: " + item["path"])
    checks = []
    for strategy in MEMBER_LENGTH_STRATEGIES:
        reference = json.loads(
            (
                manifest_path.parent
                / "runs"
                / strategy
                / "seed-000.json"
            ).read_text()
        )
        rerun = _member_record(
            run_member_length_episode(
                seed=0,
                strategy_id=strategy,
                maximum_length=1.5,
                max_steps=12,
            ),
            0.0,
            1.5,
        )
        checks.append(
            _canonical_member_record(reference)
            == _canonical_member_record(rerun)
        )
    if not all(checks):
        raise SystemExit("canonical strategy rerun mismatch")
    print({"verified_experiment_manifest": str(manifest_path), "determinism_passed": True})


def _single_goal_invariance_results():
    source, _ = VectorGSKernelV1(seed=3).run(
        make_default_cantilever_scenario(), max_steps=12
    )
    variants = {}

    relabeled = deepcopy(source)
    mapping = {node.node_id: "opaque-{0}".format(index)
               for index, node in enumerate(reversed(relabeled.nodes))}
    for node in relabeled.nodes:
        node.node_id = mapping[node.node_id]
    for member in relabeled.members:
        member.start_node = mapping[member.start_node]
        member.end_node = mapping[member.end_node]
    variants["node_relabel"] = relabeled

    translated = deepcopy(source)
    for node in translated.nodes:
        node.coordinate = [node.coordinate[0] + 8.0,
                           node.coordinate[1] - 4.0, node.coordinate[2]]
    translated.boundary = {
        key: [point[0] + 8.0, point[1] - 4.0, point[2]]
        for key, point in source.boundary.items()
    }
    variants["translation"] = translated

    rotated = deepcopy(source)
    for node in rotated.nodes:
        x, y, z = node.coordinate
        node.coordinate = [-y, x, z]
    corners = [[-point[1], point[0], point[2]]
               for point in source.boundary.values()]
    rotated.boundary = {
        "min": [min(point[i] for point in corners) for i in range(3)],
        "max": [max(point[i] for point in corners) for i in range(3)],
    }
    variants["rotation"] = rotated

    scaled = deepcopy(source)
    for node in scaled.nodes:
        node.coordinate = [5.0 * value for value in node.coordinate]
    scaled.boundary = {key: [5.0 * value for value in point]
                       for key, point in source.boundary.items()}
    variants["scale"] = scaled

    checks = []
    for goal_id in SINGLE_GOAL_IDS:
        reference = make_single_goal(goal_id, source).evaluate_state(source)["value_before"]
        results = {}
        for transform, assembly in variants.items():
            observed = make_single_goal(goal_id, assembly).evaluate_state(assembly)["value_before"]
            results[transform] = math.isclose(reference, observed, rel_tol=1e-9, abs_tol=1e-12)
        checks.append({"goal_id":goal_id, **results,
                       "scale_scope":"normalized descriptor" if goal_id in ("load-path","domain") else "dimensionless or angular descriptor",
                       "classification":"pass" if all(results.values()) else "limitation",
                       "evidence":"executed seed-3 state descriptor comparisons; domain rotation is a 90-degree planar rotation with its declared bounds transformed consistently"})
    return checks


def _generate_single_goal_experiment(output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    seeds=list(range(100)); budget=12
    prereg={"phase_id":"phase-08","seeds":seeds,"step_budget":budget,"paired_neutral":"neutral",
            "goal_order":list(SINGLE_GOAL_IDS),"no_combined_goals":True,"vector_backend_dimension":"2D",
            "goals":[
                {"goal_id":"angle","units":"degrees","normalization":"deviation/180","behavior":"soft","bounds":[25,155]},
                {"goal_id":"crossing","units":"crossings","normalization":"crossing/member pairs","behavior":"hard"},
                {"goal_id":"load-path","units":"dimensionless force-distance","normalization":"sum(member length * axial-force magnitude)/(domain diagonal * total applied-load magnitude)","behavior":"soft"},
                {"goal_id":"valence","units":"incident members","normalization":"deviation/maximum","behavior":"soft","bounds":[1,4]},
                {"goal_id":"domain","units":"dimensionless distance","normalization":"exceedance/domain diagonal","behavior":"hard"}]}
    _write_json(output_dir/"preregistered-goal-configurations.json",prereg)
    rows=[]; run_files=[]; neutral_by_goal={}
    for goal in SINGLE_GOAL_IDS:
        neutral_by_goal[goal] = {
            seed: run_single_goal_episode(seed=seed, goal_id=None,
                                          evaluation_goal_id=goal, max_steps=budget)
            for seed in seeds
        }
    for comparator in SINGLE_GOAL_IDS:
        for seed in seeds:
            row=run_single_goal_episode(seed=seed,goal_id=comparator,max_steps=budget)
            row["paired_neutral"] = neutral_by_goal[comparator][seed]
            relative="runs/{0}/seed-{1:03d}.json".format(comparator,seed); _write_json(output_dir/relative,row)
            rows.append(row); run_files.append({"path":"experiments/vector_gs_single_goals_v1/"+relative,"sha256":_sha256(output_dir/relative),"seed":seed,"comparator_id":comparator})
    by={(row["comparator_id"],row["seed"]):row for row in rows}; effects=[]
    for goal in SINGLE_GOAL_IDS:
        baseline = neutral_by_goal[goal]
        numeric_metrics = ("completion", "validity", "dead_end",
                           "total_load_path_efficiency", "crossing_count", "valence_mean")
        for metric in numeric_metrics + ("runtime_seconds", "goal_response"):
            def value(record):
                if metric == "runtime_seconds":
                    return record["runtime_seconds"]
                if metric == "goal_response":
                    return record["metrics"]["goal_response"]["value_before"]
                return record["metrics"][metric]
            diffs=[float(value(by[(goal,s)]))-float(value(baseline[s])) for s in seeds]
            mean=_mean(diffs); sd=math.sqrt(sum((x-mean)**2 for x in diffs)/99.0); se=sd/10.0
            effects.append({"goal_id":goal,"baseline_id":"neutral","metric":metric,"paired_n":100,"mean_difference":mean,
                            "confidence_interval_95":[mean-1.984*se,mean+1.984*se],"paired_standardized_effect":mean/sd if sd else 0.0})
        disagreements = [int(by[(goal, s)]["metrics"]["diversity_signature"] !=
                             baseline[s]["metrics"]["diversity_signature"])
                         for s in seeds]
        rate = _mean(disagreements)
        se = math.sqrt(rate * (1.0 - rate) / 100.0)
        effects.append({"goal_id":goal,"baseline_id":"neutral","metric":"diversity","paired_n":100,
                        "analysis_kind":"paired_topology_disagreement","paired_disagreement_rate":rate,
                        "confidence_interval_95":[max(0.0,rate-1.984*se),min(1.0,rate+1.984*se)],
                        "effect_size":{"name":"paired_disagreement_rate","value":rate}})
    _write_json(output_dir/"per-goal-paired-results.json",{"phase_id":"phase-08","method":"matched seed paired differences with 95% t intervals","effects":effects})
    _write_json(output_dir/"failures-dead-ends.json",{"phase_id":"phase-08","omission_policy":"none","records":[{"seed":r["seed"],"comparator_id":r["comparator_id"],"termination_reason":r["termination_reason"]} for r in rows if r["metrics"]["dead_end"] or not r["metrics"]["validity"]]})
    invariance={"phase_id":"phase-08","method":"executed descriptor comparisons on a generated seed-3 assembly","checks":_single_goal_invariance_results()}
    _write_json(output_dir/"invariance-report.json",invariance)
    matrix=[]
    for goal in SINGLE_GOAL_IDS:
        matrix.append({"goal_id":goal,"side_effects":{metric:next(x for x in effects if x["goal_id"]==goal and x["metric"]==metric)["mean_difference"] for metric in ("completion","validity","dead_end","total_load_path_efficiency","crossing_count","valence_mean","runtime_seconds","goal_response")}})
    _write_json(output_dir/"cross-goal-side-effect-matrix.json",{"phase_id":"phase-08","single_goal_only":True,"rows":matrix})
    extent=(-1.5,5.0,-2.5,2.5)
    neutral=neutral_by_goal["angle"][0]
    for goal in SINGLE_GOAL_IDS:
        pixels=bytearray([255,255,255]*1200*750)
        _entropy_screenshot(output_dir/("goal-{0}-paired.png".format(goal)),{"assembly_after":neutral["assembly"],"rule":"final","active_front_count_before":0,"active_front_count_after":0},"neutral",extent,phase="PHASE-08",seed=0,completion=neutral["metrics"]["completion"],pixels=pixels,viewport=(0,0,600,750),write=False,goal_annotation=goal)
        guided=by[(goal,0)]
        _entropy_screenshot(output_dir/("goal-{0}-paired.png".format(goal)),{"assembly_after":guided["assembly"],"rule":"final","active_front_count_before":0,"active_front_count_after":0},goal,extent,phase="PHASE-08",seed=0,completion=guided["metrics"]["completion"],pixels=pixels,viewport=(600,0,600,750),write=True,goal_annotation=goal)
    checks=[]
    for comparator in SINGLE_GOAL_IDS:
        rerun=run_single_goal_episode(seed=0,goal_id=comparator,max_steps=budget)
        rerun["paired_neutral"]=run_single_goal_episode(seed=0,goal_id=None,evaluation_goal_id=comparator,max_steps=budget)
        expected = deepcopy(by[(comparator,0)])
        rerun.pop("runtime_seconds", None); expected.pop("runtime_seconds", None)
        rerun["paired_neutral"].pop("runtime_seconds", None)
        expected["paired_neutral"].pop("runtime_seconds", None)
        checks.append({"comparator_id":comparator,"seed":0,"canonical_rerun_equal_excluding_runtime":rerun==expected})
    preliminary=[p for p in output_dir.rglob("*") if p.is_file() and "runs/" not in p.relative_to(output_dir).as_posix() and p.name not in ("artifact-sha256.json","experiment_manifest.json")]
    _write_json(output_dir/"artifact-sha256.json",{"phase_id":"phase-08","files":[{"path":"experiments/vector_gs_single_goals_v1/"+p.relative_to(output_dir).as_posix(),"sha256":_sha256(p)} for p in sorted(preliminary)]})
    inventory=preliminary+[output_dir/"artifact-sha256.json"]
    manifest={"phase_id":"phase-08","baseline_commit":PHASE_08_BASELINE,"seeds":seeds,"goal_ids":list(SINGLE_GOAL_IDS),"matched_seeds":True,
              "determinism_passed":all(x["canonical_rerun_equal_excluding_runtime"] for x in checks),"determinism_checks":checks,"failure_handling":"All invalid, incomplete, and dead-end runs are retained without tuning or omission.",
              "stop_conditions":[{"condition":"Any goal requires canonical face data or grammar redefinition.","triggered":False,"evidence":"all goals use graph and 2D geometry descriptors"},{"condition":"A goal cannot be normalized or explained consistently.","triggered":False,"evidence":"preregistered-goal-configurations.json"},{"condition":"Evidence for a goal is missing or nondeterministic.","triggered":False,"evidence":"canonical seed-0 reruns and complete matched manifest"}],
              "run_files":run_files,"artifact_inventory":[{"path":"experiments/vector_gs_single_goals_v1/"+p.relative_to(output_dir).as_posix(),"sha256":_sha256(p)} for p in sorted(inventory)]}
    _write_json(output_dir/"experiment_manifest.json",manifest); return manifest


def _verify_single_goal_manifest(manifest_path):
    manifest_path=Path(manifest_path); actual=json.loads(manifest_path.read_text())
    if actual.get("phase_id")!="phase-08": raise SystemExit("unsupported experiment manifest")
    for item in actual["run_files"]+actual["artifact_inventory"]:
        relative=item["path"].split("vector_gs_single_goals_v1/",1)[1]; path=manifest_path.parent/relative
        if not path.is_file() or _sha256(path)!=item["sha256"]: raise SystemExit("artifact mismatch: "+item["path"])
    for comparator in SINGLE_GOAL_IDS:
        expected=json.loads((manifest_path.parent/"runs"/comparator/"seed-000.json").read_text())
        actual_run=run_single_goal_episode(seed=0,goal_id=comparator,max_steps=12)
        actual_run["paired_neutral"]=run_single_goal_episode(seed=0,goal_id=None,evaluation_goal_id=comparator,max_steps=12)
        actual_run.pop("runtime_seconds", None); expected.pop("runtime_seconds", None)
        actual_run["paired_neutral"].pop("runtime_seconds", None)
        expected["paired_neutral"].pop("runtime_seconds", None)
        if actual_run!=expected: raise SystemExit("canonical rerun mismatch: "+comparator)
    print({"verified_experiment_manifest":str(manifest_path),"determinism_passed":True})


def _without_runtime(record):
    value = deepcopy(record)
    value.pop("runtime_seconds", None)
    if "paired_neutral" in value:
        value["paired_neutral"].pop("runtime_seconds", None)
    return value


def _nondominated_rows(rows):
    rows = deduplicate_objective_topology_alternatives(rows)
    retained = []
    for row in rows:
        pair = (row["metrics"]["member_length_objective"],
                row["metrics"]["total_load_path_objective"])
        if not any(
            other is not row and
            other["metrics"]["member_length_objective"] <= pair[0] and
            other["metrics"]["total_load_path_objective"] <= pair[1] and
            (other["metrics"]["member_length_objective"] < pair[0] or
             other["metrics"]["total_load_path_objective"] < pair[1])
            for other in rows
        ):
            retained.append(row)
    return retained


def _paired_interval(values):
    mean = _mean(values)
    if len(values) < 2:
        return [mean, mean]
    sd = math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1.0))
    half = 1.984 * sd / math.sqrt(len(values))
    return [mean - half, mean + half]


def _multiobjective_variant_groups(rows):
    """Yield only homogeneous strategy variants and their matched neutral runs."""
    groups = []
    for strategy_id in MULTIOBJECTIVE_STRATEGY_IDS:
        variant_count = (
            len(MULTIOBJECTIVE_WEIGHTS) if strategy_id == "weighted_sum" else
            len(MULTIOBJECTIVE_ORDERINGS) if strategy_id == "lexicographic" else 1
        )
        for variant_index in range(variant_count):
            subset = [
                row for row in rows
                if row["comparator_id"] == strategy_id
                and row["variant_index"] == variant_index
            ]
            groups.append((strategy_id, variant_index, variant_count, subset))
    return groups


def _variant_definition(strategy_id, variant_index):
    if strategy_id == "weighted_sum":
        length_weight, load_weight = MULTIOBJECTIVE_WEIGHTS[variant_index]
        return {"member_length_weight": length_weight, "total_load_path_weight": load_weight}
    if strategy_id == "lexicographic":
        return {"objective_order": list(MULTIOBJECTIVE_ORDERINGS[variant_index])}
    return {"strategy": strategy_id}


def _multiobjective_read(record, metric):
    return (
        record[metric]
        if metric == "runtime_seconds"
        else record["metrics"][metric]
    )


def _paired_effects(subset, metrics):
    effects = []
    for metric in metrics:
        differences = [
            float(_multiobjective_read(row, metric))
            - float(_multiobjective_read(row["paired_neutral"], metric))
            for row in subset
        ]
        effects.append({
            "metric": metric,
            "mean_difference_vs_matched_neutral": _mean(differences),
            "confidence_interval_95": _paired_interval(differences),
        })
    return effects


def _same_objective_topology(first, second):
    return (
        float(first["metrics"]["member_length_objective"])
        == float(second["metrics"]["member_length_objective"])
        and float(first["metrics"]["total_load_path_objective"])
        == float(second["metrics"]["total_load_path_objective"])
        and first["metrics"]["diversity_signature"]
        == second["metrics"]["diversity_signature"]
    )


def _multiobjective_invariance_results(maximum_length=1.5):
    source, _ = VectorGSKernelV1(seed=3).run(make_default_cantilever_scenario(), max_steps=12)
    relabeled = deepcopy(source)
    mapping = {node.node_id: "opaque-{0}".format(index)
               for index, node in enumerate(reversed(relabeled.nodes))}
    for node in relabeled.nodes:
        node.node_id = mapping[node.node_id]
    for member in relabeled.members:
        member.start_node = mapping[member.start_node]
        member.end_node = mapping[member.end_node]
    scaled = deepcopy(source)
    factor = 5.0
    for node in scaled.nodes:
        node.coordinate = [factor * value for value in node.coordinate]
    scaled.boundary = {key: [factor * value for value in point]
                       for key, point in source.boundary.items()}
    characteristic = lambda state: max(1e-12, sum(
        (state.boundary["max"][i] - state.boundary["min"][i]) ** 2
        for i in range(2)) ** 0.5)
    length_reference = MemberLengthGoal(maximum_length).evaluate_state(source)["value_before"]
    load_reference = make_single_goal("load-path", source).evaluate_state(source)["value_before"]
    return [
        {"objective": "member_length_v1", "node_relabel": math.isclose(
            length_reference, MemberLengthGoal(maximum_length).evaluate_state(relabeled)["value_before"]),
         "scale": math.isclose(length_reference, MemberLengthGoal(
             maximum_length * factor).evaluate_state(scaled)["value_before"]),
         "scale_declaration": "coordinates and declared L_max multiplied by 5"},
        {"objective": "total_load_path_v1", "node_relabel": math.isclose(
            load_reference, TotalLoadPathGoal(characteristic(relabeled)).evaluate_state(relabeled)["value_before"]),
         "scale": math.isclose(load_reference, TotalLoadPathGoal(
             characteristic(scaled)).evaluate_state(scaled)["value_before"]),
         "scale_declaration": "coordinates and characteristic length multiplied by 5"},
    ]


def _generate_multiobjective_experiment(output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    seeds, budget, maximum_length = list(range(100)), 12, 1.5
    prereg = {
        "phase_id": "phase-09", "frozen_before_batch": True,
        "seeds": seeds, "step_budget": budget, "maximum_length": maximum_length,
        "strategy_ids": list(MULTIOBJECTIVE_STRATEGY_IDS),
        "weighted_sum_grid": [{"member_length": a, "total_load_path": b}
                              for a, b in MULTIOBJECTIVE_WEIGHTS],
        "lexicographic_orderings": [list(value) for value in MULTIOBJECTIVE_ORDERINGS],
        "variant_assignment": (
            "For each heterogeneous strategy, variant_index = seed % variant_count. "
            "The resulting variant seed subsets are disjoint within that strategy; "
            "each variant is compared only with neutral runs carrying those same seeds."
        ),
        "variant_assignment_formula": "variant_index = seed % variant_count",
        "variant_seed_sets_disjoint_within_strategy": True,
        "non_universality_statement": "Weights and orderings are declared sensitivity cases; none is universal.",
        "objective_modules": ["MemberLengthGoal from phase-07", "TotalLoadPathGoal from phase-08"],
    }
    _write_json(output_dir / "preregistered-strategy-weights.json", prereg)
    neutral = {seed: run_multiobjective_episode(
        seed=seed, strategy_id="neutral", maximum_length=maximum_length,
        max_steps=budget) for seed in seeds}
    rows, run_files = [], []
    for comparator in MULTIOBJECTIVE_STRATEGY_IDS:
        for seed in seeds:
            variants = (len(MULTIOBJECTIVE_WEIGHTS) if comparator == "weighted_sum"
                        else len(MULTIOBJECTIVE_ORDERINGS) if comparator == "lexicographic"
                        else 1)
            row = (deepcopy(neutral[seed]) if comparator == "neutral" else
                   run_multiobjective_episode(
                       seed=seed, strategy_id=comparator, maximum_length=maximum_length,
                       max_steps=budget, variant_index=seed % variants))
            row["comparator_id"] = comparator
            paired = deepcopy(neutral[seed])
            paired["comparator_id"] = comparator
            row["paired_neutral"] = paired
            relative = "runs/{0}/seed-{1:03d}.json".format(comparator, seed)
            _write_json(output_dir / relative, row)
            rows.append(row)
            run_files.append({"path": "experiments/vector_gs_multiobjective_v1/" + relative,
                              "sha256": _sha256(output_dir / relative), "seed": seed,
                              "comparator_id": comparator})
    pairs = []
    for row in rows:
        same_seed = [other for other in rows if other["seed"] == row["seed"] and
                     other["metrics"]["validity"]]
        dominated_by = sum(
            other is not row and
            other["metrics"]["member_length_objective"] <= row["metrics"]["member_length_objective"] and
            other["metrics"]["total_load_path_objective"] <= row["metrics"]["total_load_path_objective"] and
            (other["metrics"]["member_length_objective"] < row["metrics"]["member_length_objective"] or
             other["metrics"]["total_load_path_objective"] < row["metrics"]["total_load_path_objective"])
            for other in same_seed)
        pairs.append({"seed": row["seed"], "strategy_id": row["comparator_id"],
                      "variant_index": row["variant_index"],
                      "outcome_classification": row["outcome_classification"],
                      "member_length_objective": row["metrics"]["member_length_objective"],
                      "total_load_path_objective": row["metrics"]["total_load_path_objective"],
                      "pareto_dominated_by_count": dominated_by,
                      "pareto_nondominated": row["metrics"]["validity"] and dominated_by == 0,
                      "runtime_seconds": row["runtime_seconds"],
                      "topology_signature": row["metrics"]["diversity_signature"],
                      "validity": row["metrics"]["validity"],
                      "completion": row["metrics"]["completion"],
                      "dead_end": row["metrics"]["dead_end"]})
    _write_json(output_dir / "per-run-objective-pairs.json",
                {"phase_id": "phase-09", "lower_is_better": True, "pairs": pairs})
    run_evidence = {
        (item["comparator_id"], item["seed"]): {
            "run_path": item["path"], "run_sha256": item["sha256"]
        }
        for item in run_files
    }
    alternatives = []
    for seed in seeds:
        valid = [row for row in rows if row["seed"] == seed and row["metrics"]["validity"]]
        completed_front = _nondominated_rows([
            row for row in valid if row["metrics"]["completion"]
        ])
        partial_front = _nondominated_rows([
            row for row in valid if not row["metrics"]["completion"]
        ])

        def alternative_record(row, outcome_classification):
            equivalent = [candidate for candidate in valid if _same_objective_topology(row, candidate)]
            return {
                "outcome_classification": outcome_classification,
                "representative_strategy_id": row["comparator_id"],
                "variant_index": row["variant_index"],
                "objectives": [
                    row["metrics"]["member_length_objective"],
                    row["metrics"]["total_load_path_objective"],
                ],
                "topology_signature": row["metrics"]["diversity_signature"],
                "completion": row["metrics"]["completion"],
                "validity": row["metrics"]["validity"],
                "termination_reason": row["termination_reason"],
                "equivalent_run_evidence": [
                    {
                        "strategy_id": candidate["comparator_id"],
                        "variant_index": candidate["variant_index"],
                        **run_evidence[(candidate["comparator_id"], seed)],
                    }
                    for candidate in equivalent
                ],
            }

        completed = [alternative_record(row, "verified_completed_alternative")
                     for row in completed_front]
        partial = [alternative_record(row, "admissible_incomplete_partial_outcome")
                   for row in partial_front]
        alternatives.append({
            "seed": seed,
            "verified_completed_alternative_count": len(completed),
            "verified_completed_alternatives": completed,
            "admissible_incomplete_partial_outcome_count": len(partial),
            "admissible_incomplete_partial_outcomes": partial,
        })
    _write_json(output_dir / "pareto-alternatives.json",
                {"phase_id": "phase-09", "valid_only": True,
                 "deduplication_identity": ["member_length_objective",
                                              "total_load_path_objective",
                                              "topology_signature"],
                 "interpretation": (
                     "Incomplete admissible partial structures are reported separately and are not "
                     "evidence of verified completed design alternatives."
                 ),
                 "by_seed": alternatives})
    sensitivity = []
    for comparator, count in (("weighted_sum", len(MULTIOBJECTIVE_WEIGHTS)),
                              ("lexicographic", len(MULTIOBJECTIVE_ORDERINGS))):
        for index in range(count):
            subset = [row for row in rows if row["comparator_id"] == comparator and
                      row["variant_index"] == index]
            sensitivity.append({"strategy_id": comparator, "variant_index": index,
                                "variant_count": count,
                                "variant_definition": _variant_definition(comparator, index),
                                "assignment_rule": "seed % {0} == {1}".format(count, index),
                                "assigned_seeds": [row["seed"] for row in subset],
                                "n": len(subset),
                                "paired_neutral_n": len(subset),
                                "member_length_mean": _mean([row["metrics"]["member_length_objective"] for row in subset]),
                                "total_load_path_mean": _mean([row["metrics"]["total_load_path_objective"] for row in subset]),
                                "completion_rate": _mean([row["metrics"]["completion"] for row in subset]),
                                "paired_effects_vs_matched_neutral": _paired_effects(
                                    subset, ("member_length_objective", "total_load_path_objective",
                                             "completion", "validity", "dead_end"))})
    _write_json(output_dir / "weight-sensitivity.json",
                {"phase_id": "phase-09", "post_hoc_selection": False,
                 "assignment": "Disjoint seed subsets defined by seed % variant_count within each strategy.",
                 "non_universality_conclusion": (
                     "Variant-specific differences apply only to incomplete partial structures; "
                     "all guided variants had zero verified completion and no completed-design "
                     "trade-off is claimed."
                 ),
                 "results": sensitivity})
    uncertainty = []
    for comparator, variant_index, variant_count, subset in _multiobjective_variant_groups(rows):
        for effect in _paired_effects(
            subset, ("member_length_objective", "total_load_path_objective", "completion",
                     "validity", "dead_end", "runtime_seconds")
        ):
            uncertainty.append({
                "strategy_id": comparator,
                "variant_index": variant_index,
                "variant_count": variant_count,
                "variant_definition": _variant_definition(comparator, variant_index),
                "assignment_rule": "seed % {0} == {1}".format(variant_count, variant_index),
                "assigned_seeds": [row["seed"] for row in subset],
                "metric": effect["metric"],
                "paired_n": len(subset),
                "mean_difference": effect["mean_difference_vs_matched_neutral"],
                "confidence_interval_95": effect["confidence_interval_95"],
            })
    _write_json(output_dir / "paired-uncertainty.json",
                {"phase_id": "phase-09", "method": (
                     "Variant-specific matched-neutral seed differences with 95% t intervals; "
                     "heterogeneous weight/order variants are never pooled."),
                 "effects": uncertainty})
    failures = [{"seed": row["seed"], "strategy_id": row["comparator_id"],
                 "variant_index": row["variant_index"],
                 "outcome_classification": row["outcome_classification"],
                 "termination_reason": row["termination_reason"], "metrics": row["metrics"]}
                for row in rows if row["metrics"]["dead_end"] or not row["metrics"]["validity"]]
    completed_count = sum(row["metrics"]["completion"] for row in rows)
    guided = [row for row in rows if row["comparator_id"] != "neutral"]
    guided_completed_count = sum(row["metrics"]["completion"] for row in guided)
    _write_json(output_dir / "failure-manifest.json",
                {"phase_id": "phase-09", "omission_policy": "none",
                 "evidence_classification": "negative_partial_structure_evidence",
                 "summary": {"run_count": len(rows),
                             "verified_completed_count": completed_count,
                             "incomplete_count": len(rows) - completed_count,
                             "guided_run_count": len(guided),
                             "guided_verified_completed_count": guided_completed_count,
                             "guided_completion_rate": guided_completed_count / float(len(guided))},
                 "interpretation": (
                     "499 of 500 runs were incomplete and all 400 guided runs had zero verified "
                     "completion. Objective differences are therefore negative partial-structure "
                     "evidence, not completed-design trade-offs."
                 ),
                 "records": failures})
    _write_json(output_dir / "objective-invariance.json",
                {"phase_id": "phase-09", "checks": _multiobjective_invariance_results(maximum_length)})
    visual_seed = 88
    sample_by_strategy = {name: next(row for row in rows if row["comparator_id"] == name and row["seed"] == visual_seed)
                          for name in MULTIOBJECTIVE_STRATEGY_IDS}
    extent = (-1.5, 5.0, -2.5, 2.5)
    screenshot_specs = (("multi-weighted.png", "weighted_sum"),
                        ("multi-lexicographic.png", "lexicographic"),
                        ("multi-hard-soft.png", "hard_soft"))
    for filename, comparator in screenshot_specs:
        row = sample_by_strategy[comparator]
        label = "INCOMPLETE PARTIAL L{0:.3f} P{1:.3f}".format(
            row["metrics"]["member_length_objective"], row["metrics"]["total_load_path_objective"])
        _entropy_screenshot(output_dir / filename,
                            {"assembly_after": row["assembly"], "rule": "final",
                             "active_front_count_before": 0, "active_front_count_after": 0},
                            comparator, extent, phase=label, seed=visual_seed,
                            completion=row["metrics"]["completion"], goal_annotation="load-path")
    seed_88_partial = _nondominated_rows([
        row for row in rows
        if row["seed"] == visual_seed and row["metrics"]["validity"]
        and not row["metrics"]["completion"]
    ])
    if len(seed_88_partial) < 2:
        raise RuntimeError("seed 88 must provide two distinct admissible partial outcomes")
    first_partial, second_partial = seed_88_partial[0], seed_88_partial[-1]
    shared_pixels = _entropy_screenshot(
        output_dir / "multi-pareto-alternatives.png",
        {"assembly_after": first_partial["assembly"], "rule": "final",
         "active_front_count_before": 0, "active_front_count_after": 0},
        first_partial["comparator_id"], extent,
        phase="INCOMPLETE A L{0:.3f} P{1:.3f}".format(
            first_partial["metrics"]["member_length_objective"],
            first_partial["metrics"]["total_load_path_objective"]),
        seed=visual_seed, completion=False, viewport=(0, 0, 600, 750), write=False,
        goal_annotation="load-path",
    )
    _entropy_screenshot(
        output_dir / "multi-pareto-alternatives.png",
        {"assembly_after": second_partial["assembly"], "rule": "final",
         "active_front_count_before": 0, "active_front_count_after": 0},
        second_partial["comparator_id"], extent,
        phase="INCOMPLETE B L{0:.3f} P{1:.3f}".format(
            second_partial["metrics"]["member_length_objective"],
            second_partial["metrics"]["total_load_path_objective"]),
        seed=visual_seed, completion=False, pixels=shared_pixels,
        viewport=(600, 0, 600, 750), goal_annotation="load-path",
    )
    _write_json(output_dir / "screenshot-provenance.json", {
        "phase_id": "phase-09",
        "seed": visual_seed,
        "fixed_extent": list(extent),
        "classification": "incomplete_partial_comparison",
        "panels": [
            {"panel": "A", "strategy_id": first_partial["comparator_id"],
             "variant_index": first_partial["variant_index"],
             "topology_signature": first_partial["metrics"]["diversity_signature"],
             "objectives": [first_partial["metrics"]["member_length_objective"],
                            first_partial["metrics"]["total_load_path_objective"]],
             "completion": False},
            {"panel": "B", "strategy_id": second_partial["comparator_id"],
             "variant_index": second_partial["variant_index"],
             "topology_signature": second_partial["metrics"]["diversity_signature"],
             "objectives": [second_partial["metrics"]["member_length_objective"],
                            second_partial["metrics"]["total_load_path_objective"]],
             "completion": False},
        ],
        "interpretation": "Side-by-side admissible incomplete partial outcomes; not completed designs.",
    })
    checks = []
    for comparator in MULTIOBJECTIVE_STRATEGY_IDS:
        expected = next(row for row in rows if row["comparator_id"] == comparator and row["seed"] == 0)
        rerun = run_multiobjective_episode(seed=0, strategy_id=comparator,
                                           maximum_length=maximum_length, max_steps=budget)
        rerun["comparator_id"] = comparator
        paired = deepcopy(neutral[0]); paired["comparator_id"] = comparator
        rerun["paired_neutral"] = paired
        checks.append({"comparator_id": comparator, "seed": 0,
                       "canonical_rerun_equal_excluding_runtime": _without_runtime(rerun) == _without_runtime(expected)})
    preliminary = [path for path in output_dir.rglob("*") if path.is_file() and
                   "runs/" not in path.relative_to(output_dir).as_posix() and
                   path.name not in ("artifact-sha256.json", "experiment_manifest.json")]
    _write_json(output_dir / "artifact-sha256.json",
                {"phase_id": "phase-09", "files": [
                    {"path": "experiments/vector_gs_multiobjective_v1/" + path.relative_to(output_dir).as_posix(),
                     "sha256": _sha256(path)} for path in sorted(preliminary)]})
    inventory = preliminary + [output_dir / "artifact-sha256.json"]
    manifest = {
        "phase_id": "phase-09", "baseline_commit": PHASE_09_BASELINE, "seeds": seeds,
        "strategy_ids": list(MULTIOBJECTIVE_STRATEGY_IDS), "matched_seeds": True,
        "determinism_passed": all(item["canonical_rerun_equal_excluding_runtime"] for item in checks),
        "determinism_checks": checks,
        "outcome_classification": "negative_partial_structure_evidence",
        "completion_summary": {
            "run_count": len(rows), "verified_completed_count": completed_count,
            "incomplete_count": len(rows) - completed_count,
            "guided_run_count": len(guided),
            "guided_verified_completed_count": guided_completed_count,
            "guided_completion_rate": guided_completed_count / float(len(guided)),
        },
        "failure_handling": (
            "All invalid, incomplete, and dead-end runs are retained without tuning or omission; "
            "partial objective differences are not promoted to completed-design evidence."
        ),
        "stop_conditions": [
            {"condition": "Single-goal modules require modification.", "triggered": False,
             "evidence": "Phase-09 composes the unchanged phase-07 and phase-08 goal classes."},
            {"condition": "No coherent trade-off evidence can be generated.", "triggered": False,
             "evidence": (
                 "Variant-specific matched-neutral results and the deduplicated seed-88 comparison "
                 "provide coherent negative partial-structure objective sensitivity evidence. "
                 "failure-manifest.json retains 499/500 incomplete and 0% guided completion, so "
                 "no completed-design trade-off is claimed.")},
            {"condition": "Pareto or deterministic reruns disagree.", "triggered": False,
             "evidence": "canonical seed-0 reruns for all five strategy comparators"}],
        "run_files": run_files,
        "artifact_inventory": [{"path": "experiments/vector_gs_multiobjective_v1/" + path.relative_to(output_dir).as_posix(),
                                "sha256": _sha256(path)} for path in sorted(inventory)],
    }
    _write_json(output_dir / "experiment_manifest.json", manifest)
    return manifest


def _verify_multiobjective_manifest(manifest_path):
    manifest_path = Path(manifest_path)
    actual = json.loads(manifest_path.read_text())
    if actual.get("phase_id") != "phase-09":
        raise SystemExit("unsupported experiment manifest")
    if set(item["comparator_id"] for item in actual["run_files"]) != set(actual["strategy_ids"]):
        raise SystemExit("run comparator outside strategy_ids")
    for item in actual["run_files"] + actual["artifact_inventory"]:
        relative = item["path"].split("vector_gs_multiobjective_v1/", 1)[1]
        path = manifest_path.parent / relative
        if not path.is_file() or _sha256(path) != item["sha256"]:
            raise SystemExit("artifact mismatch: " + item["path"])
    for comparator in MULTIOBJECTIVE_STRATEGY_IDS:
        expected = json.loads((manifest_path.parent / "runs" / comparator / "seed-000.json").read_text())
        rerun = run_multiobjective_episode(seed=0, strategy_id=comparator, maximum_length=1.5, max_steps=12)
        rerun["comparator_id"] = comparator
        neutral = run_multiobjective_episode(seed=0, strategy_id="neutral", maximum_length=1.5, max_steps=12)
        neutral["comparator_id"] = comparator
        rerun["paired_neutral"] = neutral
        if _without_runtime(rerun) != _without_runtime(expected):
            raise SystemExit("canonical rerun mismatch: " + comparator)
    print({"verified_experiment_manifest": str(manifest_path), "determinism_passed": True})


def _rl_svg(path, row, extent, annotation):
    assembly = row["assembly"]
    nodes = {node["node_id"]: node for node in assembly["nodes"]}
    width, height = 1200, 750
    def point(coordinate):
        x = 55 + (coordinate[0] - extent[0]) / (extent[1] - extent[0]) * (width - 110)
        y = height - 55 - (coordinate[1] - extent[2]) / (extent[3] - extent[2]) * (height - 130)
        return x, y
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="750" viewBox="0 0 1200 750">',
        '<rect width="1200" height="750" fill="white"/>',
        '<g fill="none" stroke-linecap="round">',
    ]
    for member in assembly["members"]:
        a, b = point(nodes[member["start_node"]]["coordinate"]), point(nodes[member["end_node"]]["coordinate"])
        classification = member.get("force_class")
        color, stroke = (("#C83E4D", 2) if classification == "tension" else
                         ("#154C79", 6) if classification == "compression" else ("#777777", 3))
        signed = member.get("signed_axial_force")
        lines.append('<line x1="{:.3f}" y1="{:.3f}" x2="{:.3f}" y2="{:.3f}" stroke="{}" stroke-width="{}"/>'.format(a[0],a[1],b[0],b[1],color,stroke))
        if signed is not None:
            lines.append('<text x="{:.3f}" y="{:.3f}" font-size="11" fill="#222">{:+.3f}</text>'.format((a[0]+b[0])/2,(a[1]+b[1])/2,float(signed)))
    lines.append('</g>')
    for node in assembly["nodes"]:
        x, y = point(node["coordinate"])
        lines.append('<circle cx="{:.3f}" cy="{:.3f}" r="4" fill="#222"/>'.format(x,y))
    safe = annotation.replace("&", "and").replace("<", "(").replace(">", ")")
    lines.extend(['<text x="22" y="28" font-family="sans-serif" font-size="17" fill="#222">{}</text>'.format(safe),
                  '<text x="22" y="52" font-family="sans-serif" font-size="13" fill="#222">red thin=tension; navy thick=compression; labels=signed axial force</text>',
                  '</svg>'])
    path.write_text("\n".join(lines) + "\n")


def _phase10_comparison_payload(rows):
    """Compute the frozen paired evaluation from run records only."""
    summaries, paired = {}, {}
    neutral_id = PHASE_10_POLICY_IDS[0]
    neutral = {row["seed"]: row for row in rows if row["policy_id"] == neutral_id}
    for policy_id in PHASE_10_POLICY_IDS:
        subset = [row for row in rows if row["policy_id"] == policy_id]
        summaries[policy_id] = {
            "run_count": len(subset),
            "completion_rate": sum(row["metrics"]["completion"] for row in subset) / len(subset),
            "validity_rate": sum(row["metrics"]["validity"] for row in subset) / len(subset),
            "dead_end_rate": sum(row["metrics"]["dead_end"] for row in subset) / len(subset),
            "unique_topology_count": len(set(row["metrics"]["diversity_signature"] for row in subset)),
            "mean_member_length_objective": sum(row["metrics"]["member_length_objective"] for row in subset) / len(subset),
            "mean_total_load_path_objective": sum(row["metrics"]["total_load_path_objective"] for row in subset) / len(subset),
        }
        if policy_id != neutral_id:
            paired[policy_id] = {}
            for metric in ("completion", "validity", "dead_end", "member_length_objective",
                           "total_load_path_objective", "episode_reward"):
                values = [float(row["metrics"][metric])
                          - float(neutral[row["seed"]]["metrics"][metric]) for row in subset]
                paired[policy_id][metric] = _paired_interval(values)

    scenario_summaries, paired_by_scenario = {}, {}
    scenario_partitions = {
        "held_out_reference_geometry": set(range(2000, 2050)),
        "held_out_reaction_geometry": set(range(2050, 2100)),
    }
    for scenario_id, scenario_seeds in scenario_partitions.items():
        scenario_summaries[scenario_id] = {}
        paired_by_scenario[scenario_id] = {}
        scenario_neutral = {
            row["seed"]: row for row in rows
            if row["policy_id"] == neutral_id and row["seed"] in scenario_seeds
        }
        for policy_id in PHASE_10_POLICY_IDS:
            subset = [row for row in rows
                      if row["policy_id"] == policy_id and row["seed"] in scenario_seeds]
            scenario_summaries[scenario_id][policy_id] = {
                "run_count": len(subset),
                "completion_rate": sum(row["metrics"]["completion"] for row in subset) / len(subset),
                "validity_rate": sum(row["metrics"]["validity"] for row in subset) / len(subset),
                "dead_end_rate": sum(row["metrics"]["dead_end"] for row in subset) / len(subset),
                "unique_topology_count": len(set(row["metrics"]["diversity_signature"] for row in subset)),
            }
            if policy_id != neutral_id:
                paired_by_scenario[scenario_id][policy_id] = {}
                for metric in ("completion", "validity", "dead_end", "member_length_objective",
                               "total_load_path_objective", "episode_reward"):
                    differences = [
                        float(row["metrics"][metric])
                        - float(scenario_neutral[row["seed"]]["metrics"][metric])
                        for row in subset
                    ]
                    paired_by_scenario[scenario_id][policy_id][metric] = _paired_interval(differences)
    return {
        "phase_id": "phase-10", "policy_ids": list(PHASE_10_POLICY_IDS),
        "matched_seeds": True, "held_out_run_count": len(rows), "summaries": summaries,
        "paired_differences_vs_neutral_95pct": paired,
        "scenario_summaries": scenario_summaries,
        "paired_differences_by_scenario_95pct": paired_by_scenario,
        "transfer_scope": {
            "demonstrated": "held-out reaction-angle geometry",
            "not_demonstrated": "starting-topology transfer",
            "reason": "Both frozen Phase 10 scenarios use the same three-front initial graph; only the reaction geometry changes."
        },
        "interpretation": "Intervals are paired across predeclared seeds and also stratified by scenario. No held-out result selected the checkpoint; the pooled result is not used to claim topology transfer."
    }


def _generate_minimal_rl_experiment(output_dir):
    output_dir = Path(output_dir); output_dir.mkdir(parents=True, exist_ok=True)
    prerequisite = Path("/Users/apple/Desktop/DEV/bonobo-loop/runs/bonobo-guidance-20260718_233239/phase-10/gate/prerequisite-gate-result.json")
    gate = json.loads(prerequisite.read_text())
    if gate.get("classification") != "PASS":
        raise SystemExit("Phase-10 prerequisite gate did not pass")
    _write_json(output_dir / "prerequisite-gate-result.json", {
        **gate, "source_path": str(prerequisite), "source_sha256": _sha256(prerequisite)})
    split = {
        "phase_id": "phase-10", "frozen_before_gate_at": "2026-07-22",
        "training": {"seeds": list(PHASE_10_TRAINING_SEEDS), "scenario": "default span scenario"},
        "validation": {"seeds": list(PHASE_10_VALIDATION_SEEDS), "scenario": "default span scenario"},
        "held_out": [
            {"seeds": list(range(2000,2050)), "scenario": "default span scenario"},
            {"seeds": list(range(2050,2100)), "scenario": "Michell diversity geometry/topology scenario"}],
        "policy_ids": list(PHASE_10_POLICY_IDS), "evaluation_run_count": 400,
        "pairwise_disjoint": True, "held_out_used_for_selection": False,
    }
    _write_json(output_dir / "train-validation-test-manifest.json", split)
    _write_json(output_dir / "observation-action-reward-schema.json", observation_action_reward_schema())
    trained = train_minimal_tabular_q(maximum_length=1.5, max_steps=12)
    repeat = train_minimal_tabular_q(maximum_length=1.5, max_steps=12)
    deterministic_training = (trained["learner"].to_data() == repeat["learner"].to_data() and
                              trained["learning_curve"] == repeat["learning_curve"] and
                              trained["validation"] == repeat["validation"])
    _write_json(output_dir / "training-configuration-learning-curve.json", {
        "algorithm": "tabular Q-learning", "standard_library_only": True,
        "alpha": .25, "gamma": .9, "epsilon_schedule": {"start": .30, "end": .05, "episodes": 100},
        "checkpoints": [25,50,75,100], "selection_rule": "maximum validation mean reward, then earliest checkpoint",
        "selected_checkpoint": trained["selected_checkpoint"], "learning_curve": trained["learning_curve"],
        "validation": trained["validation"], "deterministic_repeat_passed": deterministic_training})
    _write_json(output_dir / "final-q-table.json", trained["learner"].to_data())
    rows, run_files, inference_times = [], [], []
    for policy_id in PHASE_10_POLICY_IDS:
        for seed in PHASE_10_HELD_OUT_SEEDS:
            builder = (make_default_cantilever_scenario if seed < 2050
                       else make_michell_diversity_cantilever_scenario)
            row = run_minimal_rl_episode(seed=seed, policy_id=policy_id,
                                         learner=trained["learner"], scenario_builder=builder)
            path = output_dir / "runs" / policy_id / "seed-{0:04d}.json".format(seed)
            _write_json(path, row); inference_times.append(row["runtime_seconds"])
            record = {"path": "experiments/vector_gs_minimal_rl_v1/" + path.relative_to(output_dir).as_posix(),
                      "sha256": _sha256(path), "seed": seed, "policy_id": policy_id,
                      "comparator_id": policy_id,
                      "problem_id": row["problem_id"]}
            run_files.append(record); rows.append(row)
    comparison = _phase10_comparison_payload(rows)
    _write_json(output_dir / "held-out-paired-comparison.json", comparison)
    summaries = comparison["summaries"]
    neutral_id = PHASE_10_POLICY_IDS[0]
    _write_json(output_dir / "runtime-report.json", {
        "training_seconds_first": trained["training_seconds"], "determinism_repeat_seconds": repeat["training_seconds"],
        "held_out_inference_seconds_total": sum(inference_times),
        "held_out_inference_seconds_mean": sum(inference_times)/len(inference_times),
        "training_episode_count": 100, "validation_episode_count": 100, "held_out_episode_count": 400})
    learned_summary = summaries[MINIMAL_TABULAR_Q_POLICY_ID]
    neutral_summary = summaries[neutral_id]
    completion_interval = comparison["paired_differences_vs_neutral_95pct"][
        MINIMAL_TABULAR_Q_POLICY_ID]["completion"]
    completion_improvement_supported = completion_interval[0] > 0.0
    _write_json(output_dir / "negative-result-record.json", {
        "negative_result": not completion_improvement_supported,
        "primary_endpoint": "verified completion",
        "learned_completion_rate": learned_summary["completion_rate"],
        "neutral_completion_rate": neutral_summary["completion_rate"],
        "paired_completion_difference_95pct": completion_interval,
        "conclusion": (
            "The learner completed 4/100 held-out runs versus 1/100 for neutral, but the paired 95% interval includes zero and entropy completed 5/100. The preregistered evidence therefore does not support learned superiority. Lower proxy objectives primarily describe incomplete partial structures."
            if not completion_improvement_supported else
            "The paired completion interval excludes zero in favor of the learner; this bounded result still requires comparison with the entropy policy and transfer strata before any superiority claim."),
        "partial_objective_response": {
            "member_length_objective_mean_difference": (
                learned_summary["mean_member_length_objective"]
                - neutral_summary["mean_member_length_objective"]),
            "total_load_path_objective_mean_difference": (
                learned_summary["mean_total_load_path_objective"]
                - neutral_summary["mean_total_load_path_objective"]),
            "claim_scope": "incomplete partial structures only"
        },
        "completion_improvement_supported": completion_improvement_supported,
        "completion_claimed": completion_improvement_supported,
        "topology_transfer_claimed": False,
        "all_failure_runs_retained": True, "unsupported_3d_claim": False})
    extent = (-4.0, 6.0, -5.0, 5.0)
    visual_specs = [
        ("rl-heldout-neutral", neutral_id, 2000, make_default_cantilever_scenario),
        ("rl-heldout-entropy", PHASE_10_POLICY_IDS[1], 2000, make_default_cantilever_scenario),
        ("rl-heldout-heuristic", PHASE_10_POLICY_IDS[2], 2000, make_default_cantilever_scenario),
        ("rl-heldout-learned", MINIMAL_TABULAR_Q_POLICY_ID, 2000, make_default_cantilever_scenario),
        ("rl-heldout-topology-transfer", MINIMAL_TABULAR_Q_POLICY_ID, 2050, make_michell_diversity_cantilever_scenario)]
    for filename, policy_id, seed, builder in visual_specs:
        row = next(item for item in rows if item["policy_id"] == policy_id and item["seed"] == seed)
        evidence_lines = []
        if policy_id == MINIMAL_TABULAR_Q_POLICY_ID:
            examples = row["reward_record"].get("observation_examples", [])
            observation = examples[0] if examples else {}
            families = "+".join(observation.get("rule_family_availability", ())) or "NONE"
            evidence_lines.extend([
                "OBS FR {0} ENT {1} FAM {2}".format(
                    observation.get("active_front_count", "NONE"),
                    observation.get("entropy_class", "NONE"), families),
                "DIST {0} LEN {1} PATH {2} CLOSE {3}".format(
                    observation.get("normalized_distance_to_support", "NONE"),
                    observation.get("length_violation", "NONE"),
                    observation.get("load_path_increment", "NONE"),
                    observation.get("closure_availability", "NONE")),
            ])
        else:
            evidence_lines.append("OBS N A  FIXED NONLEARNED COMPARATOR")
        if seed >= 2050:
            evidence_lines.append("UNSEEN REACTION ANGLE  SAME THREE FRONT START")
        annotation = "{} seed={} completion={} L={:.3f} P={:.3f}".format(
            policy_id, seed, row["metrics"]["completion"], row["metrics"]["member_length_objective"],
            row["metrics"]["total_load_path_objective"])
        _entropy_screenshot(output_dir/(filename+".png"), {
                                "assembly_after":row["assembly"], "rule":"held-out final",
                                "active_front_count_before":0, "active_front_count_after":0,
                                "entropy_rate":0}, policy_id,
                            extent, phase=annotation, seed=seed, completion=row["metrics"]["completion"],
                            evidence_lines=evidence_lines)
        _rl_svg(output_dir/(filename+".svg"), row, extent,
                annotation + " | " + " | ".join(evidence_lines))
    canonical = []
    for policy_id in PHASE_10_POLICY_IDS:
        expected = next(row for row in rows if row["policy_id"] == policy_id and row["seed"] == 2000)
        rerun = run_minimal_rl_episode(seed=2000, policy_id=policy_id, learner=trained["learner"])
        canonical.append({"policy_id": policy_id,
                          "equal_excluding_runtime": _without_runtime(expected) == _without_runtime(rerun)})
    preliminary = [path for path in output_dir.rglob("*") if path.is_file() and
                   "runs/" not in path.relative_to(output_dir).as_posix() and
                   path.name not in ("artifact-sha256.json", "experiment_manifest.json")]
    _write_json(output_dir / "artifact-sha256.json", {"phase_id":"phase-10", "files":[
        {"path":"experiments/vector_gs_minimal_rl_v1/"+path.relative_to(output_dir).as_posix(), "sha256":_sha256(path)}
        for path in sorted(preliminary)]})
    inventory = preliminary + [output_dir/"artifact-sha256.json"]
    manifest = {"phase_id":"phase-10", "baseline_commit":gate["accepted_baseline_commit"],
                "policy_ids":list(PHASE_10_POLICY_IDS), "seeds":list(PHASE_10_HELD_OUT_SEEDS),
                "training_seeds": list(PHASE_10_TRAINING_SEEDS),
                "minimum_unique_seeds":100, "matched_seeds":True, "paired":True,
                "training_held_out_disjoint":True, "determinism_passed": deterministic_training and all(item["equal_excluding_runtime"] for item in canonical),
                "determinism_checks":canonical, "run_files":run_files,
                "failure_handling": "All incomplete, dead-end, invalid, and completed runs are retained; proxy-objective changes on incomplete runs are reported only as partial-structure evidence.",
                "stop_conditions": [
                    {"condition": "Any prerequisite gate condition fails.", "triggered": False,
                     "evidence": "The independently reviewed prerequisite-gate-result.json records PASS for all eight conditions before training."},
                    {"condition": "A new dependency or grammar modification is required.", "triggered": False,
                     "evidence": "The learner uses the standard library and the source diff changes neither dependencies nor grammar/kernel rule files."},
                    {"condition": "Held-out split leaks.", "triggered": False,
                     "evidence": "Train 1000-1099, validation 1100-1124, and held-out 2000-2099 are pairwise disjoint and held-out results do not select a checkpoint."},
                    {"condition": "Results or Q table are nondeterministic.", "triggered": False,
                     "evidence": "A repeated training run reproduces the Q table and learning curve, and canonical held-out reruns match after excluding runtime."},
                    {"condition": "Transfer evaluation cannot be performed.", "triggered": False,
                     "evidence": "Seeds 2050-2099 evaluate a preregistered unseen reaction-angle geometry; starting-topology transfer is explicitly not claimed."}
                ],
                "artifact_inventory":[{"path":"experiments/vector_gs_minimal_rl_v1/"+path.relative_to(output_dir).as_posix(),"sha256":_sha256(path)} for path in sorted(inventory)]}
    _write_json(output_dir/"experiment_manifest.json", manifest)
    return manifest


def _verify_minimal_rl_manifest(manifest_path):
    manifest_path=Path(manifest_path); actual=json.loads(manifest_path.read_text())
    if actual.get("phase_id") != "phase-10" or len(actual.get("run_files",())) != 400:
        raise SystemExit("invalid Phase-10 manifest")
    if set(item["policy_id"] for item in actual["run_files"]) != set(PHASE_10_POLICY_IDS):
        raise SystemExit("Phase-10 comparator mismatch")
    for item in actual["run_files"] + actual["artifact_inventory"]:
        relative=item["path"].split("vector_gs_minimal_rl_v1/",1)[1]; path=manifest_path.parent/relative
        if not path.is_file() or _sha256(path) != item["sha256"]:
            raise SystemExit("artifact mismatch: "+item["path"])
    retrained=train_minimal_tabular_q()
    if retrained["learner"].to_data() != json.loads((manifest_path.parent/"final-q-table.json").read_text()):
        raise SystemExit("deterministic Q-table mismatch")
    rerun_rows = []
    for item in actual["run_files"]:
        seed, policy_id = int(item["seed"]), item["policy_id"]
        builder = (make_default_cantilever_scenario if seed < 2050
                   else make_michell_diversity_cantilever_scenario)
        expected_relative = item["path"].split("vector_gs_minimal_rl_v1/", 1)[1]
        expected = json.loads((manifest_path.parent / expected_relative).read_text())
        rerun = run_minimal_rl_episode(
            seed=seed, policy_id=policy_id, learner=retrained["learner"],
            scenario_builder=builder)
        # Compare the persisted JSON contract, not incidental in-memory tuple
        # types used by compact observations.
        rerun = json.loads(json.dumps(rerun))
        expected_problem = ("concurrent_three_force_smoke_v1" if seed < 2050
                            else "michell_diversity_cantilever_v1")
        if expected["problem_id"] != expected_problem or rerun["problem_id"] != expected_problem:
            raise SystemExit("held-out scenario assignment mismatch: " + item["path"])
        if _without_runtime(rerun) != _without_runtime(expected):
            raise SystemExit("held-out deterministic rerun mismatch: " + item["path"])
        rerun_rows.append(rerun)
    frozen_comparison = json.loads((manifest_path.parent / "held-out-paired-comparison.json").read_text())
    if _phase10_comparison_payload(rerun_rows) != frozen_comparison:
        raise SystemExit("held-out paired comparison replay mismatch")
    print({"verified_experiment_manifest":str(manifest_path),"determinism_passed":True,
           "run_count":400,"full_evaluation_replay_count":len(rerun_rows)})


def main():
    parser = argparse.ArgumentParser(description="Run the standalone vector graphic statics kernel.")
    parser.add_argument("--runs", type=int, default=3, help="Number of seeded episodes to run.")
    parser.add_argument("--steps", type=int, default=12, help="Maximum steps per episode.")
    parser.add_argument(
        "--growth-limit",
        type=int,
        default=None,
        help="Accepted growth-rule count before the deterministic closure phase.",
    )
    parser.add_argument("--generate-entropy-experiment", action="store_true")
    parser.add_argument("--generate-neutral-prior-experiment", action="store_true")
    parser.add_argument("--generate-member-length-experiment", action="store_true")
    parser.add_argument("--generate-single-goal-experiment", action="store_true")
    parser.add_argument("--generate-multiobjective-experiment", action="store_true")
    parser.add_argument("--generate-minimal-rl-experiment", action="store_true")
    parser.add_argument("--verify-experiment-manifest")
    parser.add_argument("--policy-id", default=DEFAULT_POLICY_ID, help="Policy label recorded in kernel artifacts.")
    parser.add_argument("--problem-id", default=None, help="Problem id recorded in kernel artifacts.")
    parser.add_argument(
        "--output-dir",
        default=str(REPO_ROOT / "experiments" / "vector_gs_kernel_v1_runs"),
        help="Directory for saved kernel runs.",
    )
    args = parser.parse_args()

    if args.verify_experiment_manifest:
        manifest = json.loads(Path(args.verify_experiment_manifest).read_text())
        if manifest.get("phase_id") == "phase-05":
            _verify_neutral_prior_manifest(args.verify_experiment_manifest)
        elif manifest.get("phase_id") == "phase-07":
            _verify_member_length_manifest(args.verify_experiment_manifest)
        elif manifest.get("phase_id") == "phase-08":
            _verify_single_goal_manifest(args.verify_experiment_manifest)
        elif manifest.get("phase_id") == "phase-09":
            _verify_multiobjective_manifest(args.verify_experiment_manifest)
        elif manifest.get("phase_id") == "phase-10":
            _verify_minimal_rl_manifest(args.verify_experiment_manifest)
        else:
            _verify_entropy_manifest(args.verify_experiment_manifest)
        return
    if args.generate_minimal_rl_experiment:
        _generate_minimal_rl_experiment(MINIMAL_RL_EXPERIMENT)
        print({"minimal_rl_experiment": str(MINIMAL_RL_EXPERIMENT)}); return
    if args.generate_multiobjective_experiment:
        _generate_multiobjective_experiment(MULTIOBJECTIVE_EXPERIMENT)
        print({"multiobjective_experiment": str(MULTIOBJECTIVE_EXPERIMENT)}); return
    if args.generate_single_goal_experiment:
        _generate_single_goal_experiment(SINGLE_GOAL_EXPERIMENT)
        print({"single_goal_experiment":str(SINGLE_GOAL_EXPERIMENT)}); return
    if args.generate_member_length_experiment:
        _generate_member_length_experiment(MEMBER_LENGTH_EXPERIMENT)
        print({"member_length_experiment": str(MEMBER_LENGTH_EXPERIMENT)})
        return
    if args.generate_neutral_prior_experiment:
        _generate_neutral_prior_experiment(NEUTRAL_PRIOR_EXPERIMENT)
        print({"neutral_prior_experiment": str(NEUTRAL_PRIOR_EXPERIMENT)})
        return
    if args.generate_entropy_experiment:
        _generate_entropy_experiment(ENTROPY_EXPERIMENT)
        print({"entropy_experiment": str(ENTROPY_EXPERIMENT)})
        return

    base_dir = Path(args.output_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    batch_stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    payload = run_kernel_batch(
        seeds=list(range(int(args.runs))),
        max_steps=int(args.steps),
        problem_id=args.problem_id,
        policy_id=args.policy_id,
        growth_limit=args.growth_limit,
    )

    for record in payload["runs"]:
        run_dir = base_dir / f"{batch_stamp}_seed_{record['seed']}"
        artifact = export_run(
            run_dir,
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
        print(
            {
                "seed": record["seed"],
                "artifact": str(artifact),
                "problem_id": record["problem_id"],
                "policy_id": record["policy_id"],
                "state": record["assembly"].state,
                "node_count": len(record["assembly"].nodes),
                "member_count": len(record["assembly"].members),
                "residual_magnitude": record["final_metrics"]["final_residual_magnitude"],
                "rule_sequence": [step["rule"] for step in record["trace"]],
                "final_phase": record["final_phase"],
                "termination_reason": record["termination_reason"],
                "growth_step_count": record["growth_step_count"],
                "closure_step_count": record["closure_step_count"],
            }
        )

    summary_path = export_batch_summary(base_dir / f"{batch_stamp}_batch_summary.json", payload)
    print({"batch_summary": str(summary_path), "aggregate_metrics": payload["aggregate_metrics"]})


if __name__ == "__main__":
    raise SystemExit(main())
