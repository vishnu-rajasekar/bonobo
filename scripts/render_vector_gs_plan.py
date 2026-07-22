#!/usr/bin/env python3
"""Deterministic vector-first plan renderer for VectorGS run evidence."""

import argparse
import html
import json
import math
from pathlib import Path


WIDTH = 2036
HEIGHT = 1386
TENSION = "#C83E4D"
COMPRESSION = "#154C79"
LOAD = "#00A6D6"
REACTION = "#009E73"
TEMPORARY = "#E69F00"
UNKNOWN = "#7A7A7A"
INK = "#202124"
FONT = "Times New Roman,Times,serif"


def _assembly_at_step(payload, step):
    trace = payload.get("trace") or []
    if step is None or step >= len(trace):
        return payload["assembly"], len(trace)
    if step <= 0:
        return trace[0].get("assembly_before", payload["assembly"]), 0
    return trace[step - 1].get("assembly_after", payload["assembly"]), step


def _member_class(member):
    declared = member.get("force_class")
    if declared:
        return declared
    direction = (member.get("force") or {}).get("direction")
    return "tension" if direction == 1 else "compression" if direction == -1 else "unknown"


def _arrow(x1, y1, x2, y2, color, width, marker):
    return (
        '<line x1="{:.2f}" y1="{:.2f}" x2="{:.2f}" y2="{:.2f}" '
        'stroke="{}" stroke-width="{}" marker-end="url(#{})"/>'.format(
            x1, y1, x2, y2, color, width, marker
        )
    )


def render_payload(payload, output_path, title, step=None, dimensions=True):
    assembly, resolved_step = _assembly_at_step(payload, step)
    boundary = assembly["boundary"]
    xmin, ymin = map(float, boundary["min"][:2])
    xmax, ymax = map(float, boundary["max"][:2])
    span_x, span_y = max(xmax - xmin, 1.0), max(ymax - ymin, 1.0)
    margin_x, margin_y = 0.1 * span_x, 0.1 * span_y
    view = (xmin - margin_x, xmax + margin_x, ymin - margin_y, ymax + margin_y)
    left, top, right, bottom = 105.0, 190.0, WIDTH - 105.0, HEIGHT - 130.0
    scale = min((right - left) / (view[1] - view[0]), (bottom - top) / (view[3] - view[2]))
    used_w, used_h = (view[1] - view[0]) * scale, (view[3] - view[2]) * scale
    origin_x = left + ((right - left) - used_w) / 2.0
    origin_y = top + ((bottom - top) - used_h) / 2.0

    def project(point):
        return (
            origin_x + (float(point[0]) - view[0]) * scale,
            origin_y + (view[3] - float(point[1])) * scale,
        )

    nodes = {node["node_id"]: node for node in assembly.get("nodes", [])}
    trace_count = len(payload.get("trace") or [])
    is_final = resolved_step >= trace_count
    termination = payload.get("termination_reason", "in progress") if is_final else "in progress"
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="{}" height="{}" viewBox="0 0 {} {}">'.format(
            WIDTH, HEIGHT, WIDTH, HEIGHT
        ),
        '<!-- renderer: render_vector_gs_plan.py; projection: orthographic-plan; '
        'fixed extent: [{}, {}, {}, {}]; grid: false; axes: false -->'.format(
            xmin, xmax, ymin, ymax
        ),
        "<defs>",
    ]
    for name, color in (("load", LOAD), ("reaction", REACTION), ("temporary", TEMPORARY)):
        lines.append(
            '<marker id="{}" markerWidth="10" markerHeight="10" refX="8" refY="3" '
            'orient="auto" markerUnits="strokeWidth"><path d="M0,0 L0,6 L9,3 z" fill="{}"/></marker>'.format(
                name, color
            )
        )
    lines.extend(
        [
            "</defs>",
            '<rect width="100%" height="100%" fill="white"/>',
            '<text x="70" y="55" font-family="{}" font-size="34" font-weight="700" fill="{}">{}</text>'.format(
                FONT, INK, html.escape(title)
            ),
            '<text x="70" y="94" font-family="{}" font-size="22" fill="#555">seed {} · step {}/{} · phase {} · termination {}</text>'.format(
                FONT,
                payload.get("seed", "?"),
                resolved_step,
                trace_count,
                html.escape(str(assembly.get("state", "?"))),
                html.escape(str(termination)),
            ),
        ]
    )
    legend = (
        (TENSION, 3.0, "tension (+)"),
        (COMPRESSION, 8.0, "compression (-)"),
        (LOAD, 5.0, "applied load"),
        (REACTION, 5.0, "reaction"),
        (TEMPORARY, 4.0, "temporary force"),
    )
    for index, (color, width, label) in enumerate(legend):
        x, y = 70 + index * 365, 135
        lines.append('<line x1="{}" y1="{}" x2="{}" y2="{}" stroke="{}" stroke-width="{}"/>'.format(x, y, x + 45, y, color, width))
        lines.append('<text x="{}" y="{}" font-family="{}" font-size="20" fill="#333">{}</text>'.format(x + 55, y + 7, FONT, label))

    for member in assembly.get("members", []):
        start, end = nodes[member["start_node"]], nodes[member["end_node"]]
        x1, y1 = project(start["coordinate"])
        x2, y2 = project(end["coordinate"])
        force_class = _member_class(member)
        if force_class == "tension":
            color, width, dash = TENSION, 3.0, ""
        elif force_class == "compression":
            color, width, dash = COMPRESSION, 8.0, ""
        else:
            color, width, dash = UNKNOWN, 5.0, ' stroke-dasharray="12 8"'
        lines.append('<line x1="{:.2f}" y1="{:.2f}" x2="{:.2f}" y2="{:.2f}" stroke="{}" stroke-width="{}" stroke-linecap="round"{}/>'.format(x1, y1, x2, y2, color, width, dash))

    for node in assembly.get("nodes", []):
        x, y = project(node["coordinate"])
        if node.get("type") == "support":
            lines.append('<circle cx="{:.2f}" cy="{:.2f}" r="14" fill="white" stroke="{}" stroke-width="3"/>'.format(x, y, INK))
            lines.append('<path d="M {:.2f} {:.2f} L {:.2f} {:.2f} L {:.2f} {:.2f} Z" fill="white" stroke="{}" stroke-width="3"/>'.format(x, y + 13, x - 35, y + 66, x + 35, y + 66, INK))
        else:
            lines.append('<circle cx="{:.2f}" cy="{:.2f}" r="9" fill="{}"/>'.format(x, y, INK))
        lines.append('<text x="{:.2f}" y="{:.2f}" font-family="{}" font-size="18" fill="{}">{}</text>'.format(x + 13, y - 12, FONT, INK, html.escape(str(node["node_id"]))))
        for force in node.get("forces", []):
            kind = force.get("kind")
            if kind not in ("applied", "reaction", "temporary"):
                continue
            vector = [float(value) for value in force.get("vector", [0.0, 0.0, 0.0])]
            magnitude = math.sqrt(sum(value * value for value in vector))
            if magnitude <= 1e-12:
                continue
            length = 105.0 if kind != "temporary" else 82.0
            x2, y2 = x + vector[0] / magnitude * length, y - vector[1] / magnitude * length
            color = LOAD if kind == "applied" else REACTION if kind == "reaction" else TEMPORARY
            lines.append(_arrow(x, y, x2, y2, color, 5 if kind != "temporary" else 4, "load" if kind == "applied" else kind))

    if dimensions:
        dimension_y = bottom + 55
        x_a, _ = project([xmin, ymin, 0.0])
        x_b, _ = project([xmax, ymin, 0.0])
        lines.append('<line x1="{:.2f}" y1="{}" x2="{:.2f}" y2="{}" stroke="#555" stroke-width="2"/>'.format(x_a, dimension_y, x_b, dimension_y))
        for x in (x_a, x_b):
            lines.append('<line x1="{:.2f}" y1="{}" x2="{:.2f}" y2="{}" stroke="#555" stroke-width="2"/>'.format(x, dimension_y - 11, x, dimension_y + 11))
        lines.append('<text x="{:.2f}" y="{}" text-anchor="middle" font-family="{}" font-size="20" fill="#444">fixed problem extent {:.2f}</text>'.format((x_a + x_b) / 2.0, dimension_y - 12, FONT, span_x))

    diagnostics = (payload.get("final_metrics") or {}).get("member_force_diagnostics") or {}
    if diagnostics and is_final:
        note = "signed-force audit: {} tension, {} compression, {} unknown; {} invalid".format(
            diagnostics.get("tension_count", 0),
            diagnostics.get("compression_count", 0),
            diagnostics.get("unknown_count", 0),
            diagnostics.get("invalid_classification_count", 0),
        )
        lines.append('<text x="70" y="{}" font-family="{}" font-size="18" fill="#555">{}</text>'.format(HEIGHT - 42, FONT, note))
    lines.append("</svg>")
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines), encoding="utf-8")


def render_run(run_json, output_svg, title, step=None, dimensions=True):
    payload = json.loads(Path(run_json).read_text(encoding="utf-8"))
    render_payload(payload, output_svg, title, step=step, dimensions=dimensions)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run_json", type=Path)
    parser.add_argument("output_svg", type=Path)
    parser.add_argument("--title", default="Bonobo equilibrium-informed growth")
    parser.add_argument("--step", type=int)
    parser.add_argument("--no-dimensions", action="store_true")
    args = parser.parse_args()
    render_run(
        args.run_json,
        args.output_svg,
        args.title,
        step=args.step,
        dimensions=not args.no_dimensions,
    )


if __name__ == "__main__":
    raise SystemExit(main())
