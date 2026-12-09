#!/usr/bin/env python3
"""Audit route SVG topology, source alignment, edits, contract and rendered previews."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from math import isclose, isfinite
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

from route_common import (STREAM_STYLES, boxes_overlap, discover_inputs, estimate_text_bbox, indexed_ids,
                          local_name, norm_space, parse_svg, read_json, sha256_file, validate_output_contract,
                          viewbox, write_json)
from route_edit import bound_child, compare_elements, flow_nodes, svg_fingerprints, unit_nodes, visible_text
from route_exports import probe_environment, verify_exports
from route_graph import (FORWARD_STREAMS, condition_text, evidence_file, flow_label, flow_ports, normalize_graph,
                         params_text, port_element, records_by_id, unit_label)
from route_sources import Evidence, measurement_tokens


def _float(el, attr, default=None):
    return float(el.get(attr, default))


def _same_point(a, b):
    return len(a) == len(b) and all(isclose(x, y, abs_tol=0.06) for x, y in zip(a, b))


def _points(text):
    values = [float(v) for v in re.split(r"[\s,]+", text.strip())]
    if len(values) < 4 or len(values) % 2 or not all(map(isfinite, values)):
        raise ValueError("Invalid SVG coordinate pairs")
    return list(zip(values[::2], values[1::2]))


def _endpoints(line):
    if local_name(line) == "line":
        start = _float(line, "x1", "0"), _float(line, "y1", "0")
        end = _float(line, "x2", "0"), _float(line, "y2", "0")
        return start, end
    if local_name(line) == "polyline":
        points = _points(line.get("points", ""))
    elif local_name(line) == "path":
        moves = line.get("d", "").strip()
        if not re.fullmatch(r"M[\d\s.,+\-eECLQST]+", moves):
            raise ValueError("Flow path requires one absolute move and absolute line or curve segments")
        points = _points(re.sub(r"[MCLQST]+", " ", moves))
    else:
        raise ValueError("Missing editable line, polyline or path")
    return points[0], points[-1]


def _audit_layout(root, box, issues, warnings):
    x, y, w, h = box
    text_boxes = []
    nonlocal_geometry = False
    pending = [(root, False, False)]
    while pending:
        node, transformed, hidden = pending.pop()
        style = node.get("style", "")
        transformed = transformed or bool(node.get("transform")) or bool(re.search(r"\btransform\s*:", style))
        hidden = hidden or local_name(node) in {"defs", "clipPath", "mask", "symbol", "metadata"} or node.get("display") == "none" or "display:none" in style.replace(" ", "")
        pending.extend((child, transformed, hidden) for child in reversed(list(node)))
        if hidden or local_name(node) != "text" or not visible_text(node):
            continue
        if transformed or any(local_name(child) == "textPath" or child.get("x") or child.get("y") for child in node):
            nonlocal_geometry = True
            continue
        try:
            bounds = estimate_text_bbox(visible_text(node), _float(node, "x", "0"), _float(node, "y", "0"),
                                        _float(node, "font-size", "12"), node.get("text-anchor", "start"))
        except (ValueError, TypeError):
            nonlocal_geometry = True
            continue
        eid = node.get("id", f"text-{len(text_boxes)}")
        text_boxes.append((eid, bounds))
        if bounds[0] < x-2 or bounds[1] < y-2 or bounds[2] > x+w+2 or bounds[3] > y+h+2:
            issues.append({"code": "viewbox_clipping", "id": eid})
    if nonlocal_geometry:
        warnings.append({"code": "complex_text_layout_unverified", "message": "Inspect transformed or individually positioned SVG text in the previews"})
    if not text_boxes and not nonlocal_geometry:
        issues.append({"code": "no_editable_text"})
    for i, (left, a) in enumerate(text_boxes):
        for right, b in text_boxes[i+1:]:
            if boxes_overlap(a, b, pad=1.5):
                issues.append({"code": "text_overlap", "ids": [left, right]})


def _reachable(graph, start, omit=()):
    pending, reached = list(graph[start]), set()
    while pending:
        node = pending.pop()
        if node not in reached and node not in omit:
            reached.add(node)
            pending.extend(graph[node])
    return reached


def _audit_sequence(units, flows, result, issues, warnings):
    main = sorted((u for u in units.values() if u.get("step_num") is not None and u.get("step_role", "main") == "main"), key=lambda u: u["step_num"])
    order = [unit["id"] for unit in main]
    nums = sorted(unit["step_num"] for unit in units.values() if unit.get("step_num") is not None)
    declared = result.get("main_sequence", order)
    if not isinstance(declared, list) or declared != order:
        issues.append({"code": "main_sequence_mismatch", "expected": order})
    if nums and (len(nums) != len(set(nums)) or nums != list(range(nums[0], nums[0]+len(nums)))):
        issues.append({"code": "step_numbers_not_contiguous_unique", "step_numbers": nums})

    forward = defaultdict(set)
    main_edges = defaultdict(set)
    branches, recycles = [], []
    for fid, flow in flows.items():
        src, dst, kind = flow["source"], flow["target"], flow["stream_type"]
        if kind in FORWARD_STREAMS:
            forward[src].add(dst)
            if kind != "branch":
                main_edges[src].add(dst)
            else:
                branches.append((src, dst, fid))
        elif kind == "recycle":
            recycles.append((src, dst, fid))
        first, last = units[src].get("step_num"), units[dst].get("step_num")
        if kind in FORWARD_STREAMS and first is not None and last is not None and first >= last:
            issues.append({"code": "step_order_inverted", "flow": fid, "from_step": first, "to_step": last})
        if kind == "recycle" and first is not None and last is not None and last >= first:
            issues.append({"code": "recycle_not_upstream", "flow": fid})
        if units[src].get("terminal") and kind in FORWARD_STREAMS | {"recycle", "unknown", "unspecified"}:
            issues.append({"code": "terminal_has_outgoing_flow", "id": src, "flow": fid})

    workflow = bool(order or branches or any(f["stream_type"] == "step" for f in flows.values()) or result.get("layout_summary", {}).get("mode") == "route")
    for i, src in enumerate(order[:-1]):
        nxt = order[i+1]
        if nxt not in _reachable(main_edges, src, omit=set(order)-{src, nxt}):
            issues.append({"code": "main_sequence_disconnected", "from": src, "to": nxt})
        elif any(other in main_edges[src] for other in order[i+2:]):
            issues.append({"code": "step_order_skipped", "id": src})
    if workflow:
        participating = set(order)
        for src, outgoing in forward.items():
            if outgoing:
                participating.add(src)
                participating.update(outgoing)
        for uid in sorted(participating):
            reached = _reachable(forward, uid)
            if uid in reached:
                issues.append({"code": "forward_cycle", "id": uid})
            if not forward[uid] and not units[uid].get("terminal"):
                issues.append({"code": "unmarked_termination", "id": uid})
        if order and not units[order[-1]].get("terminal") and not any(units[uid].get("terminal") for uid in _reachable(forward, order[-1])):
            issues.append({"code": "main_sequence_has_no_termination", "id": order[-1]})
    marked_terminals = {uid for uid, unit in units.items() if unit.get("terminal")}
    for uid, unit in units.items():
        if unit.get("termination_condition") and not unit.get("terminal"):
            issues.append({"code": "condition_without_termination", "id": uid})
    for src, dst, fid in branches:
        if len(forward[src]) < 2:
            issues.append({"code": "branch_without_split", "flow": fid})
        reached = _reachable(forward, dst) | {dst}
        if not (reached & marked_terminals) and not any(reached & (_reachable(forward, alt) | {alt}) for alt in forward[src] - {dst}):
            issues.append({"code": "branch_without_merge_or_termination", "flow": fid})
    for src, dst, fid in recycles:
        if src not in _reachable(forward, dst) and not (src == dst and condition_text(flows[fid])):
            if any(flow["stream_type"] in {"unknown", "unspecified"} for flow in flows.values()):
                warnings.append({"code": "recycle_loop_unverified", "flow": fid})
            else:
                issues.append({"code": "recycle_without_forward_path", "flow": fid})
    return order


def _check_attrs(node, expected, issue, id, issues):
    for field, value in expected.items():
        actual = node.get(field)
        if (None if actual in (None, "") else actual) != (None if value in (None, "") else str(value)):
            issues.append({"code": issue, "id": id, "attribute": field, "expected": value, "actual": actual})


def _source_attrs(record):
    return {"data-source-file": evidence_file(record), "data-source-page": record.get("source_page"), "data-quote": record.get("quote")}


def _coordinate_transform(root, node):
    parent = {child: el for el in root.iter() for child in el}
    while node is not None:
        if node.get("transform") or re.search(r"\btransform\s*:", node.get("style", "")):
            return True
        node = parent.get(node)
    return False


def _check_port_geometry(glyph, port, uid, body, issues):
    expected = port_element(uid, port)
    if local_name(glyph) != local_name(expected):
        issues.append({"code": "wrong_port_shape", "id": uid, "port": port["id"]})
        return
    if local_name(expected) == "polygon":
        actual, target = _points(glyph.get("points", "")), _points(expected.get("points", ""))
        matches = len(actual) == len(target) and all(_same_point(a, b) for a, b in zip(actual, target))
    else:
        attrs = ("cx", "cy", "r") if local_name(glyph) == "circle" else ("x", "y", "width", "height")
        matches = _same_point([_float(glyph, a) for a in attrs], [_float(expected, a) for a in attrs])
    if not matches:
        issues.append({"code": "misplaced_port_geometry", "id": uid, "port": port["id"]})
    if body is not None:
        x, y = _float(body, "x", "0"), _float(body, "y", "0")
        w, h = _float(body, "width"), _float(body, "height")
        px, py = port["x"], port["y"]
        distance = {"top": py-y, "bottom": py-y-h, "left": px-x, "right": px-x-w}[port["side"]]
        if abs(distance) > 0.08 or not (x-0.05 <= px <= x+w+0.05 and y-0.05 <= py <= y+h+0.05):
            issues.append({"code": "port_off_unit_boundary", "id": uid, "port": port["id"]})


def _audit_units(root, units, groups, evidence, issues, warnings):
    locations, labels = {}, set()
    for uid, unit in units.items():
        located = locations[uid] = evidence.locate(unit, uid)
        evidence.verify_params(unit, located)
        evidence.verify_values(unit.get("label") or "", located, uid)
        evidence.verify_condition(unit, located, "termination_condition")
        node = groups.get(uid)
        if node is None:
            issues.append({"code": "unit_missing_from_svg", "id": uid})
            continue
        _check_attrs(node, {"data-step-num": unit.get("step_num"), "data-terminal": "true" if unit.get("terminal") else None,
                            "data-termination-condition": condition_text(unit, "termination_condition") or None, **_source_attrs(unit)},
                     "unit_manifest_svg_mismatch", uid, issues)
        if node.get("data-step-role", "main") != unit.get("step_role", "main"):
            issues.append({"code": "unit_manifest_svg_mismatch", "id": uid, "attribute": "data-step-role"})
        term = condition_text(unit, "termination_condition") or "End"
        for role, prefix, expected in (("label", "label", unit_label(unit)), ("params", "param", params_text(unit.get("params"))),
                                       ("termination", "terminal", term if unit.get("terminal") else "")):
            label = bound_child(node, role, unit, f"{prefix}-unit-{uid}")
            text = visible_text(label)
            if norm_space(text) != norm_space(expected):
                issues.append({"code": "unit_label_mismatch", "id": uid, "role": role, "expected": expected, "actual": text})
                evidence.verify_values(text, located, uid, require_literal=role == "params" and bool(text))
            if label is not None:
                labels.add(label)
        ports = records_by_id(unit["ports"], f"ports of {uid}")
        actual_ports = {}
        for glyph in node.iter():
            pid = glyph.get("data-port-id")
            if pid:
                if pid in actual_ports:
                    issues.append({"code": "duplicate_svg_port", "id": uid, "port": pid})
                actual_ports[pid] = glyph
        body = bound_child(node, "body", unit, f"rect-unit-{uid}")
        anchors = set()
        for pid in sorted(actual_ports.keys() | ports.keys()):
            if pid not in ports or pid not in actual_ports:
                issues.append({"code": "port_manifest_svg_mismatch", "id": uid, "port": pid})
                continue
            port, glyph = ports[pid], actual_ports[pid]
            _check_attrs(glyph, {"data-port-kind": port["kind"], "data-port-direction": port["direction"], "data-port-side": port["side"],
                                 "data-port-label": port.get("label")}, "port_manifest_svg_mismatch", f"{uid}:{pid}", issues)
            if port.get("label_id"):
                caption = bound_child(node, "label", port, None)
                labels.add(caption)
                if norm_space(visible_text(caption)) != norm_space(port.get("label") or ""):
                    issues.append({"code": "port_label_mismatch", "id": uid, "port": pid})
                evidence.verify_values(visible_text(caption), located, f"{uid}:{pid}")
            try:
                point = float(port["x"]), float(port["y"])
                if not all(map(isfinite, point)) or not _same_point(point, (_float(glyph, "data-port-x"), _float(glyph, "data-port-y"))):
                    raise ValueError("Invalid port anchor")
                if point in anchors:
                    issues.append({"code": "overlapping_port_anchors", "id": uid, "port": pid})
                anchors.add(point)
                if _coordinate_transform(root, glyph) or (body is not None and _coordinate_transform(root, body)):
                    warnings.append({"code": "transformed_port_geometry_unverified", "id": uid, "port": pid})
                else:
                    _check_port_geometry(glyph, port, uid, body, issues)
            except (TypeError, ValueError, KeyError) as exc:
                issues.append({"code": "invalid_port_geometry", "id": uid, "port": pid, "message": str(exc)})
    return locations, labels


def _check_style(node, stream, fid, issues):
    style = STREAM_STYLES[stream]
    _check_attrs(node, {"stroke": style["stroke"], "stroke-dasharray": style["dash"], "marker-end": style["marker"],
                         "marker-start": None}, "stream_style_mismatch", fid, issues)


def _audit_flows(root, units, flows, groups, result, evidence, issues, warnings):
    connected, streams, labels = set(), set(), set()
    ids = indexed_ids(root)
    for fid, flow in flows.items():
        located = evidence.locate(flow, fid)
        evidence.verify_condition(flow, located, "condition")
        evidence.verify_values(flow.get("label") or "", located, fid)
        stream = flow["stream_type"]
        if stream in {"unspecified", "unknown"}:
            warnings.append({"code": f"stream_type_{stream}", "flow": fid})
        source, target = flow["source"], flow["target"]
        node = groups.get(fid)
        if node is None:
            issues.append({"code": "flow_missing_from_svg", "flow": fid})
            continue
        connected.update((source, target))
        streams.add(stream)
        for attr in ("data-source", "data-target"):
            if node.get(attr) not in units:
                issues.append({"code": "unresolved_flow_endpoint", "flow": fid, "attribute": attr, "endpoint": node.get(attr)})
        _check_attrs(node, {"data-stream": stream, "data-source": source, "data-target": target,
                            "data-port-from": flow["port_from"], "data-port-to": flow["port_to"],
                            "data-condition": condition_text(flow) or None, **_source_attrs(flow)}, "flow_manifest_svg_mismatch", fid, issues)
        line = bound_child(node, "line", flow, f"line-{fid}")
        if line is None:
            issues.append({"code": "missing_flow_geometry", "flow": fid})
        else:
            _check_style(line, stream, fid, issues)
            if f"stream-{stream}" not in ids:
                issues.append({"code": "missing_arrow_definition", "flow": fid})
            try:
                start, end = _endpoints(line)
                a, b = flow_ports(flow, units)
                if _coordinate_transform(root, line):
                    warnings.append({"code": "transformed_flow_geometry_unverified", "flow": fid})
                elif not (_same_point(start, (a["x"], a["y"])) and _same_point(end, (b["x"], b["y"]))) or _same_point(start, end):
                    issues.append({"code": "flow_geometry_port_mismatch", "flow": fid})
            except (TypeError, ValueError, KeyError) as exc:
                issues.append({"code": "invalid_flow_geometry", "flow": fid, "message": str(exc)})
        label = bound_child(node, "label", flow, f"label-flow-{fid}")
        if norm_space(visible_text(label)) != norm_space(flow_label(flow)):
            issues.append({"code": "flow_label_mismatch", "flow": fid})
            evidence.verify_values(visible_text(label), located, fid)
        if label is not None:
            labels.add(label)
    for uid, unit in units.items():
        if uid not in connected and not unit.get("standalone"):
            issues.append({"code": "orphan_unit", "unit_id": uid})
    layer_id = result.get("layout_summary", {}).get("layers", {}).get("legend", "layer-legend")
    legend = ids.get(layer_id)
    entries = {} if legend is None else {n.get("data-legend-stream"): n for n in legend.iter() if n.get("data-legend-stream")}
    for stream in sorted(streams):
        key = f"legend-stream-{stream}"
        line = entries.get(stream)
        if line is None and legend is not None:
            line = indexed_ids(legend).get(key)
        if line is None:
            issues.append({"code": "legend_stream_missing", "stream": stream})
        else:
            _check_style(line, stream, key, issues)
            legend_label = ids.get(f"legend-lbl-{stream}")
            if legend_label is not None and norm_space(visible_text(legend_label)) != norm_space(STREAM_STYLES[stream]["desc"]):
                issues.append({"code": "legend_label_mismatch", "stream": stream})
    return labels


def _audit_edit(root, svg_path, edit, source_svg, issues):
    if not edit and source_svg is None:
        return
    if not isinstance(edit, dict) or not isinstance(edit.get("preserved_elements"), dict):
        issues.append({"code": "missing_edit_preservation_record"})
        return
    if sha256_file(svg_path) != edit.get("after_sha256"):
        issues.append({"code": "edited_svg_digest_mismatch"})
    after = svg_fingerprints(root)
    protected = edit.get("preserve_ids", [])
    if not isinstance(protected, list) or any(not isinstance(eid, str) or eid not in edit["preserved_elements"] for eid in protected):
        issues.append({"code": "protected_edit_element_changed"})
    for eid, digest in edit["preserved_elements"].items():
        if after.get(eid) != digest:
            issues.append({"code": "untouched_element_changed", "id": eid})
    if source_svg is not None:
        if sha256_file(source_svg) != edit.get("before_sha256"):
            issues.append({"code": "edit_source_digest_mismatch"})
        actual = compare_elements(svg_fingerprints(parse_svg(source_svg)), after)
        for key, value in actual.items():
            if value != edit.get(key):
                issues.append({"code": "edit_preservation_mismatch", "field": key})


def audit_route(input_dir: Path, svg_path: Path, result_path: Path, *, result=None, source_svg=None,
                resources=None, reproduce=True, check_contract=True):
    issues, warnings = [], []
    report = {"issues": issues, "warnings": warnings}

    def finish():
        report["status"] = "failed" if issues else "partial" if warnings else "passed"
        return report

    info = discover_inputs(input_dir)
    if info["case_error"]:
        issues.append({"code": "case_invalid", "message": info["case_error"]})
    try:
        result = read_json(result_path) if result is None else result
    except (OSError, ValueError) as exc:
        issues.append({"code": "invalid_result", "message": str(exc)})
        return finish()
    if check_contract:
        issues.extend(validate_output_contract(result, info["case"], result_dir=result_path.parent))
    try:
        root = parse_svg(svg_path)
        ids = indexed_ids(root)
        box = viewbox(root)
        unit_svg, flow_svg = unit_nodes(root), flow_nodes(root)
    except (OSError, ValueError, ET.ParseError) as exc:
        issues.append({"code": "invalid_svg", "message": str(exc)})
        return finish()
    _audit_layout(root, box, issues, warnings)
    try:
        raw_units, raw_flows = result.get("unit_manifest", []), result.get("flow_manifest", [])
        units, flows, _ = normalize_graph(raw_units, raw_flows)
        if not units:
            warnings.append({"code": "empty_unit_manifest", "message": "No apparatus units or workflow steps were available to verify"})
        for uid in sorted(unit_svg.keys()-units.keys()):
            issues.append({"code": "svg_unit_missing_from_manifest", "id": uid})
        for fid in sorted(flow_svg.keys()-flows.keys()):
            issues.append({"code": "svg_flow_missing_from_manifest", "flow": fid})
        for raw in raw_flows:
            if not raw.get("stream_type"):
                warnings.append({"code": "stream_type_missing_from_manifest", "flow": raw.get("id")})
        evidence = Evidence(input_dir, issues, warnings)
        locations, unit_labels = _audit_units(root, units, unit_svg, evidence, issues, warnings)
        flow_labels = _audit_flows(root, units, flows, flow_svg, result, evidence, issues, warnings)
        order = _audit_sequence(units, flows, result, issues, warnings)
        evidence.verify_sequence(order, units, locations, result.get("protocol_sections"))
        for node in ids.values():
            if local_name(node) == "text" and node not in unit_labels and node not in flow_labels and measurement_tokens(visible_text(node)):
                issues.append({"code": "unbound_parameter_label", "id": node.get("id")})
        report.update(units_checked=len(units), flows_checked=len(flows), steps_checked=len(order),
                      source_sha256=evidence.digests)
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        code = str(exc).partition(":")[0]
        issues.append({"code": code if code in {"unresolved_flow_endpoint", "unresolved_flow_port", "incompatible_flow_port"} else "invalid_route_manifest",
                       "message": str(exc)})
    try:
        _audit_edit(root, svg_path, result.get("edit_diff"), source_svg, issues)
        env = probe_environment(input_dir, resources) if reproduce or not result.get("environment_probe") else result["environment_probe"]
        export_issues, export_warnings, export_report = verify_exports(svg_path, root, result, result_path.parent, env, reproduce=reproduce)
        issues.extend(export_issues)
        warnings.extend(export_warnings)
        report["export_checks"] = export_report
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError) as exc:
        issues.append({"code": "invalid_export_or_edit_record", "message": str(exc)})
    return finish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--svg", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--resources", type=Path)
    parser.add_argument("--source-svg", type=Path, help="Original SVG for independent edit preservation verification")
    args = parser.parse_args()
    report = audit_route(args.input_dir, args.svg, args.result, source_svg=args.source_svg, resources=args.resources)
    if args.report:
        write_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
