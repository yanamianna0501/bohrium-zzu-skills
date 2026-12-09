#!/usr/bin/env python3
"""Audit pathway geometry, SVG claims, source evidence, and export parity."""

from __future__ import annotations

import argparse
from copy import deepcopy
from itertools import combinations
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pathway_common import (
    BIO_RELATION_STYLES, COMPARTMENT_ORDER, COMPARTMENT_STYLE, ENTITY_STYLE, FOLD_CHANGE_STYLES,
    boxes_overlap, confined_file, discover_inputs, estimate_text_bbox, finite_number, fold_change_bucket,
    read_json, write_json,
)
from pathway_contract import validate_output_contract
from pathway_evidence import check_evidence
from pathway_exports import digest, verify_exports
from pathway_geometry import (
    CONNECTORS, SHAPES, attr, bounds, child_geometry, connector, contains,
    distance_from_shape, endpoint_probe, index, local, number, numbers,
    parent_map, parse_svg, path_segments, point, visible, world,
)
from pathway_svg_data import manifests, semantic, text_element, text_value


def _audit_text(root, parents, viewport, issues, warnings):
    texts = []
    for el in root.iter():
        if local(el) != "text" or not (label := text_value(el)):
            continue
        identifier = el.get("id") or f"text[{len(texts)}]"
        try:
            if not visible(el, parents):
                continue
            x0, y0, x1, y1 = estimate_text_bbox(label, number(el, "x", 0), number(el, "y", 0),
                                                  number(el, "font-size", 12), attr(el, "text-anchor", "start"))
            projected = [point(world(el, parents), p) for p in ((x0, y0), (x0, y1), (x1, y0), (x1, y1))]
            xs, ys = zip(*projected)
            bbox = min(xs), min(ys), max(xs), max(ys)
            texts.append((identifier, bbox))
            if not contains(viewport, bbox, pad=2):
                issues.append({"code": "viewbox_clipping", "id": identifier})
        except ValueError as exc:
            warnings.append({"code": "text_geometry_unverified", "id": identifier, "message": str(exc)})
    if not texts:
        issues.append({"code": "no_editable_text"})
    for (a, box_a), (b, box_b) in combinations(texts, 2):
        if boxes_overlap(box_a, box_b, pad=1.5):
            # Estimated glyph extents are diagnostic, including for fonts supplied by the host.
            warnings.append({"code": "text_overlap", "ids": [a, b]})
    return len(texts)


def _marker_valid(marker, relation, parents):
    if marker is None or local(marker) != "marker" or attr(marker, "orient") not in {"auto", "auto-start-reverse"}:
        return False
    if not visible(marker, parents) or attr(marker, "transform") or len(marker) != 1:
        return False
    width, height = number(marker, "markerWidth", 3), number(marker, "markerHeight", 3)
    if min(width, height) <= 0 or attr(marker, "markerUnits", "strokeWidth") not in {"strokeWidth", "userSpaceOnUse"}:
        return False
    child = marker[0]
    if not visible(child, parents) or attr(child, "transform"):
        return False
    x, y = number(marker, "refX", 0), number(marker, "refY", 0)
    if relation == "inhibition":
        if local(child) != "line" or attr(child, "stroke", "none") == "none" or min(number(child, "stroke-width", 1), number(child, "stroke-opacity", 1)) <= 0:
            return False
        x1, y1, x2, y2 = [number(child, coord, 0) for coord in ("x1", "y1", "x2", "y2")]
        return abs(x1-x2) < 0.1 and abs(x-x1) < 0.15 and min(y1, y2) < y < max(y1, y2)
    if relation == "binding":
        return (local(child) == "circle" and number(child, "r") > 0 and
                abs(number(child, "cx", 0)-x) < 0.15 and abs(number(child, "cy", 0)-y) < 0.15 and
                attr(child, "fill", "black") != "none")
    if attr(child, "fill", "black") == "none" or number(child, "fill-opacity", 1) <= 0:
        return False
    if local(child) == "path":
        segments = path_segments(attr(child, "d", ""))
        pts = [segments[0][0], *(segment[-1] for segment in segments)]
        if any(len(segment) != 2 for segment in segments):
            return False
    elif local(child) == "polygon":
        values = numbers(attr(child, "points", ""))
        if len(values) % 2:
            return False
        pts = list(zip(values[::2], values[1::2]))
    else:
        return False
    pts = list(dict.fromkeys(pts))
    if len(pts) != 3:
        return False
    tip = max(pts)
    wings = [p for p in pts if p != tip]
    return (abs(tip[0]-x) < 0.2 and abs(tip[1]-y) < 0.2
            and all(x-p[0] > 0.1 for p in wings) and min(p[1] for p in wings) < y < max(p[1] for p in wings))


def _stroke_and_markers(el, style):
    observed = tuple(attr(el, k, "") for k in ("marker-start", "marker-end", "marker-mid",
                                                  "stroke", "stroke-dasharray"))
    marker_start, marker_end, marker_mid, stroke, dash = ("" if v in {"none", None} else v for v in observed)
    return (marker_start == style["marker_start"] and marker_end == style["marker_end"] and not marker_mid,
            stroke.lower() == style["stroke"] and re.split(r"[ ,]+", dash) == style["dash"].split(","))


def _audit_geometry(root, ids, node_rows, edge_rows, issues, warnings):
    node_groups, edge_groups, comp_groups = semantic(root)
    parents = parent_map(root)
    if any(local(el) in {"style", "script"} for el in root.iter()):
        issues.append({"code": "unverified_svg_styles", "message": "External or programmatic SVG geometry requires review."})
    vb = numbers(root.get("viewBox", ""))
    if len(vb) == 4 and min(vb[2:]) > 0:
        viewport = (vb[0], vb[1], vb[0]+vb[2], vb[1]+vb[3])
    elif not vb:
        viewport = 0, 0, number(root, "width"), number(root, "height")
        if min(viewport[2:]) <= 0:
            raise ValueError("SVG dimensions must be positive")
    else:
        raise ValueError("Invalid SVG viewBox")
    texts = _audit_text(root, parents, viewport, issues, warnings)

    comp_bounds = {}
    for name, group in comp_groups.items():
        try:
            rect = child_geometry(group, {"rect"})
            if not visible(rect, parents):
                raise ValueError("Compartment box is not visible")
            if name not in COMPARTMENT_STYLE:
                issues.append({"code": "invalid_svg_compartment", "compartment": name})
            comp_bounds[name] = bounds(rect, parents)
            if not contains(viewport, comp_bounds[name]):
                issues.append({"code": "compartment_outside_viewbox", "compartment": name})
        except ValueError as exc:
            issues.append({"code": "invalid_compartment_geometry", "compartment": name, "message": str(exc)})

    ordered = [name for name in COMPARTMENT_ORDER if name in comp_bounds]
    for above, below in zip(ordered, ordered[1:]):
        if comp_bounds[above][1] >= comp_bounds[below][1]:
            issues.append({"code": "compartment_order_inverted", "above": above, "below": below})
        elif comp_bounds[above][3] > comp_bounds[below][1] + 0.5:
            issues.append({"code": "compartment_overlap", "above": above, "below": below})

    shapes = {}
    for key, group in node_groups.items():
        row = node_rows[key]
        comp = row["compartment"]
        kind = row["kind"]
        try:
            shape = child_geometry(group, SHAPES)
            if not visible(shape, parents):
                raise ValueError("Entity is not visible")
            shapes[key] = shape
            actual = bounds(shape, parents)
            if comp not in comp_bounds:
                issues.append({"code": "missing_compartment_box", "id": key, "compartment": comp})
            elif not contains(comp_bounds[comp], actual):
                issues.append({"code": "entity_outside_compartment", "id": key, "compartment": comp})
            label = text_element(group, "data-label-id", f"label-{key}", primary=True)
            if not row["label"] or label is None or not visible(label, parents):
                issues.append({"code": "missing_editable_entity_label", "id": key})
            elif kind == "gene" and attr(label, "font-style") != "italic":
                warnings.append({"code": "gene_label_not_italic", "id": key})
            if kind not in ENTITY_STYLE:
                issues.append({"code": "invalid_svg_entity_kind", "id": key, "kind": kind})
            if kind == "receptor" and comp not in {"plasma_membrane", "unspecified"}:
                warnings.append({"code": "receptor_outside_plasma_membrane", "id": key, "compartment": comp})
            if "fold_change" in row:
                label = text_element(group, "data-fold-change-id", f"fc-{key}")
                value = text_value(label)
                if (value is None or not value.startswith("FC=") or not visible(label, parents)
                        or finite_number(value[3:]) != row["fold_change"]):
                    issues.append({"code": "quantitative_label_mismatch", "id": key})
                fc = row["fold_change"]
                legend_key = fold_change_bucket(fc)
                expected = FOLD_CHANGE_STYLES[legend_key][0]
                if attr(shape, "fill") != expected:
                    issues.append({"code": "quantitative_fill_mismatch", "id": key, "expected": expected})
                swatch = ids.get(f"legend-fc-{legend_key}")
                if swatch is None or attr(swatch, "fill") != expected or not visible(swatch, parents):
                    issues.append({"code": "legend_quantitative_missing", "id": key})
            if "quantitative_label" in row:
                label = text_element(group, "data-quant-id", f"quant-{key}")
                if text_value(label) != row["quantitative_label"] or not visible(label, parents):
                    issues.append({"code": "quantitative_label_mismatch", "id": key})
        except ValueError as exc:
            issues.append({"code": "invalid_entity_geometry", "id": key, "message": str(exc)})

    used = set()
    for key, group in edge_groups.items():
        row = edge_rows[key]
        relation = row["relation"]
        style = BIO_RELATION_STYLES.get(relation)
        if not style:
            issues.append({"code": "invalid_svg_relation", "edge": key, "relation": relation})
            continue
        used.add(relation)
        try:
            line = child_geometry(group, CONNECTORS)
            if not visible(line, parents) or min(number(line, "stroke-width", 1), number(line, "stroke-opacity", 1)) <= 0:
                raise ValueError("Edge is not visible")
            markers, stroke = _stroke_and_markers(line, style)
            if not markers:
                issues.append({"code": "polarity_marker_mismatch", "edge": key, "relation": relation})
            if not stroke:
                issues.append({"code": "polarity_stroke_mismatch", "edge": key, "relation": relation})
            marker_ref = re.fullmatch(r"url\(#([^\s)]+)\)", attr(line, "marker-end", ""))
            if not marker_ref or not _marker_valid(ids.get(marker_ref[1]), relation, parents):
                issues.append({"code": "marker_geometry_or_orientation", "edge": key, "relation": relation})
            label = row.get("label") or ""
            label_el = text_element(group, "data-label-id", f"label-edge-{key}")
            if relation == "unknown" and ("?" not in label or not visible(label_el, parents)):
                issues.append({"code": "missing_uncertain_edge_label", "edge": key})
            if "quantitative_label" in row and (row["quantitative_label"] not in label or not visible(label_el, parents)):
                issues.append({"code": "quantitative_label_mismatch", "edge": key})
            if "fold_change" in row and (not visible(label_el, parents) or not any(
                    finite_number(value) == row["fold_change"]
                    for value in re.findall(r"FC=([-+\d.eE]+)", label))):
                issues.append({"code": "quantitative_label_mismatch", "edge": key})
            src, dst = row["source"], row["target"]
            if src not in shapes or dst not in shapes:
                issues.append({"code": "edge_missing_endpoint", "edge": key, "source": src, "target": dst})
                continue
            segments = connector(line, parents)
            ends = (segments[0][0], segments[-1][-1])
            tangents = (endpoint_probe(segments[0]), endpoint_probe(segments[-1][::-1]))
            for role, node, tip, approach in zip(("source", "target"), (src, dst), ends, tangents):
                if not contains(viewport, (*tip, *tip)):
                    issues.append({"code": "edge_endpoint_outside_viewbox", "edge": key, "role": role})
                if abs(distance_from_shape(shapes[node], parents, tip)) > 2.2:
                    issues.append({"code": "edge_endpoint_disconnected", "edge": key, "role": role, "id": node})
                elif distance_from_shape(shapes[node], parents, approach) < -0.8:
                    issues.append({"code": "edge_endpoint_direction", "edge": key, "role": role, "id": node})
            if src != dst and all(abs(distance_from_shape(shapes[node], parents, tip)) <= 2.2
                                  for node, tip in zip((src, dst), ends[::-1])):
                issues.append({"code": "edge_direction_reversed", "edge": key})
        except ValueError as exc:
            issues.append({"code": "invalid_edge_geometry", "edge": key, "message": str(exc)})

    legends = [el for el in root.iter() if el.get("id") == "layer-legend" or el.get("data-pathway-layer") == "legend"]
    for relation in sorted(used):
        style = BIO_RELATION_STYLES[relation]
        keys = [el for legend in legends for el in legend.iter() if local(el) in CONNECTORS
                and (el.get("id") == f"legend-rel-{relation}" or el.get("data-legend-relation") == relation)]
        if not any(all(_stroke_and_markers(el, style)) and visible(el, parents) for el in keys):
            issues.append({"code": "legend_relation_missing", "relation": relation})
    return ordered, texts


def _manifest_rows(result, name, issues):
    rows = result.get(name)
    if not isinstance(rows, list):
        issues.append({"code": "invalid_manifest", "manifest": name})
        return {}
    indexed = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            issues.append({"code": "invalid_manifest_row", "manifest": name})
        elif row["id"] in indexed:
            issues.append({"code": "duplicate_manifest_id", "manifest": name, "id": row["id"]})
        else:
            indexed[row["id"]] = dict(row)
            if row.get("source_ref"):
                if not row.get("source_file"):
                    indexed[row["id"]]["source_file"] = row["source_ref"]
                elif row["source_file"] != row["source_ref"]:
                    issues.append({"code": "conflicting_source_file", "manifest": name, "id": row["id"]})
    return indexed


def _compare_manifest(actual, recorded, kind, issues):
    if not actual and kind == "entity":
        issues.append({"code": "empty_manifest", "manifest": kind})
    for key in sorted(actual.keys() - recorded.keys()):
        issues.append({"code": "svg_element_missing_from_manifest", "manifest": kind, "id": key})
    for key in sorted(recorded.keys() - actual.keys()):
        issues.append({"code": "manifest_element_missing_from_svg", "manifest": kind, "id": key})
    for key in sorted(actual.keys() & recorded.keys()):
        a, r = actual[key], recorded[key]
        fields = set(a) | {"source_file", "quote", "page", "fold_change", "modification", "quantitative_label"}
        if kind == "edge" and "label" not in r:
            fields.discard("label")  # Older manifests omitted the annotation shown on the line.
        for field in sorted(fields):
            av, rv = a.get(field), r.get(field)
            if av != rv or isinstance(av, bool) != isinstance(rv, bool):
                issues.append({"code": "manifest_svg_mismatch", "manifest": kind, "id": key, "field": field,
                               "svg_value": av, "result_value": rv})


def _uncertainty_flags(entities, edges, result, issues, warnings):
    flags = result.get("uncertainties")
    flags = flags if isinstance(flags, list) else []
    recorded = {(row.get("id"), row.get("code")) for row in flags if isinstance(row, dict)
                and isinstance(row.get("id"), str) and isinstance(row.get("code"), str)}
    expected = [(key, f"unspecified_{field}") for key, row in entities.items()
                for field in ("kind", "compartment") if row[field] == "unspecified"]
    expected += [(key, "unspecified_relation") for key, row in edges.items() if row["relation"] == "unknown"]
    for key, code in expected:
        warnings.append({"code": code, "id": key})
        if (key, code) not in recorded:
            issues.append({"code": "missing_uncertainty_flag", "id": key, "flag": code})


def audit_pathway(input_dir: Path, svg_path: Path, result_path: Path) -> dict:
    issues, warnings = [], []
    info = discover_inputs(input_dir)
    if info["case_error"]:
        issues.append({"code": "case_invalid", "message": info["case_error"]})
    try:
        result = read_json(result_path)
    except (OSError, ValueError) as exc:
        result = {}
        issues.append({"code": "invalid_result", "message": str(exc)})
    issues.extend(validate_output_contract(result, info["case"], result_dir=result_path.parent))
    report = {"status": "failed", "issues": issues, "warnings": warnings}
    try:
        if not svg_path.is_file():
            issues.append({"code": "missing_svg"})
            return report
        editable = result.get("editable_sources")
        if not isinstance(editable, list) or not any(
                confined_file(result_path.parent, name) == svg_path.resolve() for name in editable):
            issues.append({"code": "missing_editable_svg_reference"})
        diff = result.get("edit_diff")
        if isinstance(diff, dict) and diff.get("after_sha256") != digest(svg_path):
            issues.append({"code": "edit_revision_mismatch"})
        root = parse_svg(svg_path)
        ids = index(root)
        actual_nodes, actual_edges = manifests(root)
        recorded_nodes = _manifest_rows(result, "entity_manifest", issues)
        recorded_edges = _manifest_rows(result, "edge_manifest", issues)
        _compare_manifest(actual_nodes, recorded_nodes, "entity", issues)
        _compare_manifest(actual_edges, recorded_edges, "edge", issues)
        _uncertainty_flags(actual_nodes, actual_edges, result, issues, warnings)

        ordered, text_count = _audit_geometry(root, ids, actual_nodes, actual_edges, issues, warnings)
        report.update(compartments=ordered, text_elements=text_count)
        # The manifests and the editable drawing are independently checked against their anchors.
        report["evidence"] = check_evidence(input_dir, actual_nodes, actual_edges, issues)
        manifest_issues = []
        if any(issue["code"] in {"manifest_svg_mismatch", "manifest_element_missing_from_svg"} for issue in issues):
            check_evidence(input_dir, recorded_nodes, recorded_edges, manifest_issues)
        issues.extend(issue for issue in manifest_issues if issue not in issues)
        report["exports"] = verify_exports(svg_path, result, result_path.parent, issues, warnings)
    except (OSError, ET.ParseError, TypeError, ValueError) as exc:
        issues.append({"code": "invalid_svg_or_claim", "message": str(exc)})

    if not issues:
        report["status"] = "passed"
    report["verification"] = ("failed" if issues else "partial" if any(
        row.get("status") != "verified" for row in report["exports"].values()) or warnings else "verified")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit biological pathway SVG and result.json.")
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--svg", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--update-result", action="store_true")
    args = parser.parse_args()

    rep = audit_pathway(args.input_dir, args.svg, args.result)
    if args.report:
        write_json(args.report, rep)
    if args.update_result:
        try:
            original = read_json(args.result)
            result = deepcopy(original)
            result["audit"] = rep
            run = result.get("run_status")
            if isinstance(run, dict) and rep.get("verification") != "verified" and run.get("status") != "indeterminate":
                run["status"] = "partial"
                reason = "Audit reports unresolved checks; see audit.issues and audit.warnings."
                if isinstance(run.get("reasons"), list) and reason not in run["reasons"]:
                    run["reasons"].append(reason)
            result_dir = args.result.parent
            case = discover_inputs(args.input_dir)["case"]
            before = validate_output_contract(original, case, result_dir)
            after = validate_output_contract(result, case, result_dir)
            if any(issue not in before for issue in after):
                result.pop("audit", None)
                after = validate_output_contract(result, case, result_dir)
            if not any(issue not in before for issue in after):
                write_json(args.result, result)
        except (ValueError, OSError) as exc:
            print(f"Cannot update result: {exc}", file=sys.stderr)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
