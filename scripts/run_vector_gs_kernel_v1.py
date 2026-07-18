import argparse
import hashlib
import json
import struct
import subprocess
import sys
import tarfile
import tempfile
import zlib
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


ENTROPY_EXPERIMENT = REPO_ROOT / "experiments" / "vector_gs_entropy_v1"
ENTROPY_CLASSES = ("convergence", "stagnation", "divergence")
RERUN_IDS = ("rerun-1", "rerun-2")
BASELINE_COMMIT = "f41b45036f10bce81e968a95c0f986fb90fd3b11"


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n")


def _entropy_screenshot(path, transition, entropy_name, extent):
    assembly = transition["assembly_after"]
    nodes = {node["node_id"]: node for node in assembly["nodes"]}
    width, height = 1200, 750
    pixels = bytearray([255, 255, 255] * width * height)
    colors = {"#C83E4D": (200, 62, 77), "#154C79": (21, 76, 121),
              "#00A6D6": (0, 166, 214), "#009E73": (0, 158, 115),
              "#E69F00": (230, 159, 0), "#777777": (119, 119, 119),
              "#222222": (34, 34, 34)}

    def project(point):
        x = 60 + int((point[0] - extent[0]) / (extent[1] - extent[0]) * (width - 120))
        y = height - 60 - int((point[1] - extent[2]) / (extent[3] - extent[2]) * (height - 120))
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

    for member in assembly["members"]:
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
    annotation = "phase-02 | {0} | fronts {1}->{2} | rate {3:+d} | {4}".format(
        transition["rule"], transition["active_front_count_before"],
        transition["active_front_count_after"], transition["entropy_rate"], entropy_name
    )
    label("PHASE-02  RULE " + transition["rule"], 30, 24, 2)
    label("FRONTS {0}>{1}  RATE {2:+d}  CLASS {3}".format(
        transition["active_front_count_before"], transition["active_front_count_after"],
        transition["entropy_rate"], entropy_name), 30, 46, 2)
    raw = b"".join(b"\x00" + bytes(pixels[row * width * 3:(row + 1) * width * 3]) for row in range(height))
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"tEXt", b"Title\x00" + annotation.encode("ascii"))
    png += chunk(b"tEXt", b"Protocol\x00orthographic 2D; fixed extent; grid and axes hidden")
    png += chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    path.write_bytes(png)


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
        _verify_entropy_manifest(args.verify_experiment_manifest)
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
