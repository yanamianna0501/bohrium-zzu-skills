#!/usr/bin/env python3
"""Build, edit, probe, and export source-bound apparatus and route diagrams."""

from __future__ import annotations

import argparse
from collections import defaultdict
from math import ceil
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

from route_common import (discover_inputs, element, indexed_ids, read_json, sha256_file,
                          validate_output_contract, write_json, write_text)
from route_edit import edit_svg, finish_edit_diff
from route_exports import probe_environment, render_svg
from route_graph import add_stream_defs, flow_element, legend_layer, main_sequence, normalize_graph, unit_element

ZONE_PALETTE = [("#f8fafc", "#64748b"), ("#f0f9ff", "#0284c7"), ("#f0fdf4", "#15803d"), ("#fefce8", "#a16207")]


def _place_units(spec):
    groups = defaultdict(list)
    for record in spec.get("units", []):
        unit = dict(record)
        zone = unit.get("zone") or unit.get("phase") or unit.get("phase_or_zone") or "Main Process"
        unit["zone"] = zone
        groups[zone].append(unit)
    units, zones = [], {}
    for col, (zone, group) in enumerate(groups.items()):
        group.sort(key=lambda u: (u.get("step_num") or 9999, u.get("id", "")))
        x, y = 42 + col*302, 86
        height = max(140, 58 + 112*len(group))
        zones[zone] = (x, y, 254, height)
        for row, unit in enumerate(group):
            tall = unit.get("params") and unit.get("terminal")
            w, h = float(unit.get("width", 202)), float(unit.get("height", 76 if tall else 62))
            unit.update(x=float(unit.get("x", x+(254-w)/2)), y=float(unit.get("y", y+42+112*row)), width=w, height=h)
            units.append(unit)
    return units, zones


def build_route_svg(spec: dict, font_family: str) -> tuple[ET.Element, dict]:
    placed, zones = _place_units(spec)
    units, flows, uncertainties = normalize_graph(placed, spec.get("flows", []), infer_ports=True)
    occupied = [(u["x"], u["y"], u["x"]+u["width"], u["y"]+u["height"]) for u in units.values()]
    streams = list(dict.fromkeys(flow["stream_type"] for flow in flows.values()))
    lane_base = max([300, *(y+h for _, y, _, h in zones.values()), *(b[3] for b in occupied)])
    legend_x = max(775, 50 + 302*len(zones), ceil(max((b[2] for b in occupied), default=0))+40)
    width = max(int(spec.get("width", 0)), legend_x+205)
    recycle_count = sum(flow["stream_type"] == "recycle" for flow in flows.values())
    height = max(int(spec.get("height", 0)), 460, lane_base+48+34*recycle_count, 155+24*len(streams))
    root = element("svg", {"width": width, "height": height, "viewBox": f"0 0 {width} {height}"})
    add_stream_defs(root)
    bg = element("g", {"id": "layer-background"})
    bg.append(element("rect", {"width": width, "height": height, "fill": "#ffffff"}))
    bg.append(element("text", {"id": "diagram-title", "x": 42, "y": 36, "font-size": 18, "font-weight": "bold",
                               "fill": "#0f172a", "font-family": font_family}, spec.get("title") or "Experimental Apparatus & Technical Route"))
    if spec.get("subtitle"):
        bg.append(element("text", {"id": "diagram-subtitle", "x": 42, "y": 58, "font-size": 12,
                                   "fill": "#475569", "font-family": font_family}, spec["subtitle"]))
    zone_layer = element("g", {"id": "layer-zones"})
    for i, (zone, (x, y, w, h)) in enumerate(zones.items()):
        fill, stroke = ZONE_PALETTE[i % len(ZONE_PALETTE)]
        group = element("g", {"id": f"zone-{i+1}", "data-zone": zone})
        group.append(element("rect", {"x": x, "y": y, "width": w, "height": h, "rx": 10, "fill": fill,
                                      "stroke": stroke, "stroke-width": 1.6, "stroke-dasharray": "6,3"}))
        group.append(element("text", {"id": f"label-zone-{i+1}", "x": x+12, "y": y+22, "font-size": 12, "font-weight": "bold",
                                      "fill": "#1e293b", "font-family": font_family}, zone))
        zone_layer.append(group)
    unit_layer = element("g", {"id": "layer-units"})
    unit_layer.extend(unit_element(u, font_family) for u in units.values())
    flow_layer = element("g", {"id": "layer-flows"})
    lane = 0
    for flow in flows.values():
        lane_y = None
        if flow["stream_type"] == "recycle":
            lane += 1
            lane_y = lane_base+24+34*(lane-1)
        flow_layer.append(flow_element(flow, units, font_family, lane_y=lane_y, occupied=occupied))
    root.extend((bg, zone_layer, flow_layer, unit_layer, legend_layer(streams, legend_x, 86, font_family)))
    indexed_ids(root)
    return root, {
        "mode": spec.get("diagram_mode", "hybrid"), "zones": list(zones), "units": len(units), "flows": len(flows),
        "streams": streams, "unit_manifest": list(units.values()), "flow_manifest": list(flows.values()),
        "main_sequence": spec.get("main_sequence", main_sequence(units)), "uncertainties": uncertainties,
    }


def cmd_probe(args):
    info = discover_inputs(args.input_dir)
    env = probe_environment(args.input_dir, args.resources)
    if args.probe_out:
        write_json(args.probe_out, {"inputs": info, "environment": env})
    case = info["case"] or {}
    status = "indeterminate" if info["case_error"] else "partial"
    result = {
        "case_id": case.get("case_id"), "output_contract": case.get("output_contract"),
        "editable_sources": [], "exports": {}, "unit_manifest": [], "flow_manifest": [], "uncertainties": [],
        "environment_probe": env,
        "run_status": {"status": status, "reasons": [info["case_error"] or "Waiting for a source-bound diagram specification."]},
    }
    write_json(args.output, result)
    print(json.dumps({"status": status, "case_id": result["case_id"]}, ensure_ascii=False))
    return 0


def cmd_build_or_edit(args):
    info = discover_inputs(args.input_dir)
    env = probe_environment(args.input_dir, args.resources)
    case = info["case"] or {}
    font = env["recommended_font_family"]
    diff = None
    baseline = {}
    if args.mode == "build":
        spec = read_json(args.spec)
        root, graph = build_route_svg(spec, font)
        ET.indent(root, space="  ")
    else:
        spec = read_json(args.edits)
        baseline = read_json(args.source_result) if args.source_result else {}
        if "case_id" in baseline and baseline["case_id"] != case.get("case_id"):
            raise ValueError("--source-result case_id differs from the current case")
        root, graph, diff = edit_svg(args.source_svg, spec, baseline, font)

    prior_notes = [note for note in baseline.get("uncertainties", [])
                   if not isinstance(note, dict) or note.get("code") not in {"stream_type_unknown", "stream_type_unspecified"}]
    supplied_uncertainties = spec.get("uncertainties", prior_notes)
    contract_fields = spec.get("contract_fields", {})
    if not isinstance(supplied_uncertainties, list) or not isinstance(contract_fields, dict):
        raise ValueError("uncertainties must be an array and contract_fields must be an object")
    uncertainties = supplied_uncertainties + graph.pop("uncertainties")
    out_dir = (args.out_dir or args.svg.parent).resolve()
    result_path = (args.result or out_dir / "result.json").resolve()
    svg = args.svg.resolve()
    rel_svg = svg.relative_to(result_path.parent).as_posix()
    out_dir.relative_to(result_path.parent)
    png, pdf = out_dir / f"{svg.stem}.png", out_dir / f"{svg.stem}.pdf"
    if result_path in {svg, png, pdf}:
        raise ValueError("Result and diagram export paths must be distinct")
    if args.mode == "edit" and result_path == args.source_svg.resolve():
        raise ValueError("Result path would overwrite the input SVG")
    if not 1 <= args.dpi <= 1200:
        raise ValueError("DPI must be between 1 and 1200")

    write_text(svg, '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n")
    if diff is not None:
        finish_edit_diff(diff, svg)
    render = (render_svg(svg, png, pdf, args.dpi, env) if args.render else
              {"status": "not_requested", "svg_sha256": sha256_file(svg), "artifacts": {}, "errors": []})
    exports = {"svg": rel_svg}
    exports.update({fmt: path.relative_to(result_path.parent).as_posix() for fmt, path in (("png", png), ("pdf", pdf))
                    if fmt in render["artifacts"]})
    payload = {**baseline, **contract_fields,
               "case_id": case.get("case_id"), "output_contract": case.get("output_contract"),
               "editable_sources": [rel_svg], "exports": exports, "render_report": render,
               "edit_diff": diff, "uncertainties": uncertainties, "environment_probe": env}
    if "protocol_sections" in spec:
        payload["protocol_sections"] = spec["protocol_sections"]
    for key in ("unit_manifest", "flow_manifest", "main_sequence"):
        payload[key] = graph.pop(key)
    payload["layout_summary"] = graph
    payload["run_status"] = {"status": "success", "reasons": []}

    from route_audit import audit_route

    audit = audit_route(args.input_dir, svg, result_path, result=payload, resources=args.resources,
                        reproduce=args.render, check_contract=False)
    reasons = [issue["code"] for issue in [*audit["issues"], *audit["warnings"]]]
    reasons += render["errors"]
    if uncertainties:
        reasons.append(f"{len(uncertainties)} unresolved item(s) in uncertainties")
    status = "indeterminate" if info["case_error"] else "partial" if reasons else "success"
    payload["run_status"] = {"status": status, "reasons": list(dict.fromkeys(reasons))}
    payload["audit_summary"] = audit
    contract_issues = validate_output_contract(payload, info["case"], result_path.parent, pending_file=result_path)
    if contract_issues:
        audit["issues"].extend(contract_issues)
        audit["status"] = "failed"
        status = "indeterminate" if info["case_error"] else "partial"
        payload["run_status"] = {"status": status, "reasons": list(dict.fromkeys([*reasons, *(i["code"] for i in contract_issues)]))}
    write_json(result_path, payload)
    print(json.dumps({"status": status, "exports": exports}, ensure_ascii=False))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    probe = commands.add_parser("probe")
    probe.add_argument("--input-dir", required=True, type=Path)
    probe.add_argument("--output", required=True, type=Path)
    probe.add_argument("--probe-out", type=Path)
    probe.add_argument("--resources", type=Path)
    for mode in ("build", "edit"):
        command = commands.add_parser(mode)
        command.add_argument("--input-dir", required=True, type=Path)
        command.add_argument("--resources", type=Path)
        if mode == "build":
            command.add_argument("--spec", required=True, type=Path)
        else:
            command.add_argument("--source-svg", required=True, type=Path)
            command.add_argument("--edits", required=True, type=Path)
            command.add_argument("--source-result", type=Path)
        command.add_argument("--svg", required=True, type=Path)
        command.add_argument("--render", action="store_true")
        command.add_argument("--dpi", type=int, default=300)
        command.add_argument("--out-dir", type=Path)
        command.add_argument("--result", type=Path)
    args = parser.parse_args()
    try:
        return cmd_probe(args) if args.mode == "probe" else cmd_build_or_edit(args)
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError) as exc:
        print(f"route_builder: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
