#!/usr/bin/env python3
"""Audit visible figure structure, source evidence, Harbor contracts and exports."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

from ga_common import (GA_STAGES, boxes_overlap, discover_inputs, element_index, estimate_text_bbox, local,
                       norm_space, parse_svg, read_json, sha256, text_content, write_json)
from ga_contract import validate_output_contract
from ga_exports import audit_exports, svg_size
from ga_layout import RELATIONS, build_ga_svg
from ga_sources import decimal_value, evidence_issues, source_versions


GEOMETRY = {"x", "y", "width", "height", "cx", "cy", "r", "x1", "x2", "y1", "y2", "d", "text-anchor",
            "viewBox", "markerWidth", "markerHeight", "refX", "refY", "orient", "markerUnits", "transform"}
MARKS = {"rect", "line", "circle", "ellipse", "path", "polygon", "polyline", "use", "image"}
NON_RENDERING = {"defs", "symbol", "clipPath", "mask", "pattern", "marker", "metadata", "desc", "title"}
IDENTITY = (1., 0., 0., 1., 0., 0.)


def style(node):
    return {key.strip(): value.strip() for part in (node.get("style") or "").split(";")
            if ":" in part for key, value in [part.split(":", 1)]}


def attr(node, key, default=None):
    return style(node).get(key, node.get(key, default))


def number(node, key, default=0., *, presentation=False):
    value = attr(node, key) if presentation else node.get(key)
    if value is None:
        return default
    result = float(value.removesuffix("px"))
    if not math.isfinite(result):
        raise ValueError(f"Non-finite SVG coordinate {key}")
    return result


def compose(a, b):
    x, y, z, w, u, v = a
    i, j, k, l, m, n = b
    return (x*i + z*j, y*i + w*j, x*k + z*l, y*k + w*l, x*m + z*n + u, y*m + w*n + v)


def transform(value):
    if not value:
        return IDENTITY
    matrix = IDENTITY
    items = re.findall(r"([a-zA-Z]+)\(([^)]*)\)", value)
    if not items or re.sub(r"[a-zA-Z]+\([^)]*\)|[ ,\s]", "", value):
        raise ValueError(f"Unsupported SVG transform: {value}")
    for name, args in items:
        nums = [float(v) for v in re.split(r"[\s,]+", args.strip())]
        if name == "matrix" and len(nums) == 6:
            local_matrix = tuple(nums)
        elif name == "translate" and len(nums) in (1, 2):
            local_matrix = (1, 0, 0, 1, nums[0], nums[1] if len(nums) == 2 else 0)
        elif name == "scale" and len(nums) in (1, 2):
            local_matrix = (nums[0], 0, 0, nums[-1], 0, 0)
        elif name == "rotate" and len(nums) in (1, 3):
            angle = math.radians(nums[0])
            c, s = math.cos(angle), math.sin(angle)
            local_matrix = (c, s, -s, c, 0, 0)
            if len(nums) == 3:
                _, x, y = nums
                local_matrix = (c, s, -s, c, x - c*x + s*y, y - s*x - c*y)
        else:
            raise ValueError(f"Unsupported SVG transform: {value}")
        matrix = compose(matrix, local_matrix)
    if not all(math.isfinite(n) for n in matrix):
        raise ValueError("Non-finite SVG transform")
    return matrix


def xy(matrix, x, y):
    a, b, c, d, e, f = matrix
    return a*x + c*y + e, b*x + d*y + f


class Canvas:
    def __init__(self, root):
        self.root = root
        self.ids = element_index(root)
        self.parents = {child: node for node in root.iter() for child in node}

    def chain(self, node):
        while node is not None:
            yield node
            node = self.parents.get(node)

    def inherited(self, node, key, default):
        return next((value for ancestor in self.chain(node) if (value := attr(ancestor, key)) is not None), default)

    def visible(self, node):
        ancestors = list(self.chain(node))
        return (not any(local(ancestor.tag) in NON_RENDERING or attr(ancestor, "display") == "none"
                        or re.fullmatch(r"(?:0+(?:\.0*)?|\.0+)%?", attr(ancestor, "opacity", "1"))
                        for ancestor in ancestors)
                and self.inherited(node, "visibility", "visible") not in {"hidden", "collapse"})

    def paint(self, node, key):
        color = self.inherited(node, key, "#000000" if key == "fill" else "none").casefold().replace(" ", "")
        if color == "currentcolor":
            color = self.inherited(node, "color", "#000000")
        if re.fullmatch(r"#[0-9a-f]{3}", color):
            color = "#" + "".join(char * 2 for char in color[1:])
        if match := re.fullmatch(r"rgb\((\d+),(\d+),(\d+)\)", color):
            color = "#" + "".join(f"{int(channel):02x}" for channel in match.groups())
        return color

    def matrix(self, node):
        output = IDENTITY
        for ancestor in reversed(list(self.chain(node))):
            output = compose(output, transform(attr(ancestor, "transform")))
        return output

    def bbox(self, node, rect):
        x, y, x2, y2 = rect
        matrix = self.matrix(node)
        coords = [xy(matrix, left, top) for left in (x, x2) for top in (y, y2)]
        xs, ys = zip(*coords)
        return min(xs), min(ys), max(xs), max(ys)

    def rect(self, node):
        if local(node.tag) != "rect":
            raise ValueError(f"Expected a rect at {node.get('id')}")
        x, y, w, h = (number(node, key, presentation=True) for key in ("x", "y", "width", "height"))
        if w < 0 or h < 0:
            raise ValueError("Negative rectangle dimensions")
        return self.bbox(node, (x, y, x + w, y + h))

    def endpoints(self, node):
        if local(node.tag) != "line":
            raise ValueError(f"Expected a line at {node.get('id')}")
        matrix = self.matrix(node)
        return tuple(xy(matrix, number(node, f"x{i}"), number(node, f"y{i}")) for i in (1, 2))


def layout_issues(canvas, issues, warnings):
    root = canvas.root
    width, height = svg_size(root)
    vb = root.get("viewBox", "").replace(",", " ").split()
    vx, vy, vw, vh = [float(value) for value in vb] if len(vb) == 4 else (0, 0, width, height)
    if not all(math.isfinite(n) for n in (vx, vy, vw, vh)) or vw <= 0 or vh <= 0:
        raise ValueError("Invalid SVG viewBox")
    texts = []
    for i, node in enumerate(root.iter()):
        if local(node.tag) != "text" or not canvas.visible(node):
            continue
        value = norm_space(text_content(node))
        if not value:
            continue
        key = node.get("id") or f"text-{i}"
        if len(value) > 120:
            issues.append({"code": "prose_wall_on_canvas", "id": key, "length": len(value)})
        if any(child.get("x") is not None or child.get("y") is not None or child.get("dy") is not None
               or local(child.tag) == "textPath" for child in node.iter() if child is not node):
            warnings.append({"code": "positioned_spans_require_visual_review", "id": key})
            continue
        size = float(canvas.inherited(node, "font-size", "16").removesuffix("px"))
        if size <= 0 or not math.isfinite(size):
            issues.append({"code": "invalid_font_size", "id": key})
            continue
        if size < 9:
            warnings.append({"code": "small_text", "id": key, "size": size})
        try:
            box = estimate_text_bbox(value, number(node, "x"), number(node, "y"), size,
                                     canvas.inherited(node, "text-anchor", "start"))
            box = canvas.bbox(node, box)
        except ValueError:
            warnings.append({"code": "complex_text_geometry_requires_visual_review", "id": key})
            continue
        if box[0] < vx - 2 or box[1] < vy - 2 or box[2] > vx + vw + 2 or box[3] > vy + vh + 2:
            issues.append({"code": "viewbox_clipping", "id": key})
        texts.append((key, box))
    if not texts and not warnings:
        issues.append({"code": "no_editable_text"})
    ordered = sorted(texts, key=lambda pair: pair[1][0])
    for i, (left_id, left) in enumerate(ordered):
        for j in range(i + 1, len(ordered)):
            right_id, right = ordered[j]
            if right[0] >= left[2]:
                break
            if boxes_overlap(left, right, pad=2.0):
                issues.append({"code": "text_overlap", "ids": [left_id, right_id]})


def close(a, b, tol=1e-4):
    try:
        return math.isclose(float(a), float(b), rel_tol=1e-7, abs_tol=tol)
    except (TypeError, ValueError):
        return a == b


def contains(outer, inner, tol=1):
    return (outer[0] - tol <= inner[0] < inner[2] <= outer[2] + tol
            and outer[1] - tol <= inner[1] < inner[3] <= outer[3] + tol)


def audit_figure(canvas, result, issues, warnings):
    spec = result.get("figure_spec")
    if not isinstance(spec, dict):
        issues.append({"code": "missing_figure_spec"})
        return [], []
    managed = result.get("managed_layout") is True
    bindings = result.get("bindings", {})
    if not isinstance(bindings, dict) or not all(isinstance(v, str) for v in bindings.values()):
        raise ValueError("Invalid SVG bindings")
    expected_root, summary = build_ga_svg(spec, canvas.root.get("font-family", "sans-serif"))
    expected = Canvas(expected_root)
    actual = canvas.ids

    def node(identifier):
        return actual.get(identifier if managed else bindings.get(identifier, identifier))

    def missing(identifier, code):
        issues.append({"code": code, "id": identifier})

    def rendered_text(target):
        return norm_space(" ".join(text_content(item) for item in target.iter()
                                   if local(item.tag) == "text" and canvas.visible(item)
                                   and (canvas.paint(item, "fill") not in {"none", "transparent"}
                                        or canvas.paint(item, "stroke") not in {"none", "transparent"})))

    def check_text(identifier, value, *, within=None):
        target = node(identifier)
        if (target is None or rendered_text(target).replace(" ", "") != value.replace(" ", "")
                or within is not None and within not in canvas.chain(target)):
            missing(identifier, "figure_text_mismatch")

    def arrow(identifier):
        edge = node(identifier)
        if edge is None:
            missing(identifier, "missing_directional_link")
            return None
        marker = re.fullmatch(r"url\(\s*#([^ )]+)\s*\)", attr(edge, "marker-end", ""))
        definition = actual.get(marker[1]) if marker else None
        if (not canvas.visible(edge) or canvas.paint(edge, "stroke") in {"none", "transparent"}
                or definition is None or local(definition.tag) != "marker"
                or attr(definition, "orient") not in {"auto", "auto-start-reverse"}
                or min(number(definition, "markerWidth", 3), number(definition, "markerHeight", 3)) <= 0
                or not any(local(child.tag) in MARKS and attr(child, "display") != "none"
                           and canvas.paint(child, "fill") not in {"none", "transparent"}
                           for child in definition.iter())):
            missing(identifier, "invalid_directional_link")
            return None
        return canvas.endpoints(edge)

    def check_legend(swatch_id, visual_id, label_id, expected_label, paint_key="fill"):
        swatch, visual, legend_label = node(swatch_id), node(visual_id), node(label_id)
        if (swatch is None or visual is None or legend_label is None or not canvas.visible(swatch)
                or local(swatch.tag) not in MARKS or not canvas.visible(legend_label)
                or rendered_text(legend_label).replace(" ", "") != expected_label.replace(" ", "")
                or canvas.paint(swatch, "fill") != canvas.paint(visual, paint_key)):
            missing(swatch_id, "legend_parity_mismatch")

    for identifier, exp in (expected.ids.items() if managed else ()):
        tag = local(exp.tag)
        if tag in {"metadata", "defs"}:
            continue
        found = node(identifier)
        if found is None:
            missing(identifier, "missing_figure_element")
            continue
        inside_defs = any(local(parent.tag) in NON_RENDERING for parent in expected.chain(exp))
        if tag != local(found.tag):
            missing(identifier, "figure_element_type_mismatch")
        if not inside_defs and not canvas.visible(found):
            missing(identifier, "hidden_figure_element")
        if tag == "text":
            if norm_space(text_content(found)) != norm_space(text_content(exp)):
                missing(identifier, "figure_text_mismatch")
            if canvas.paint(found, "fill") in {"none", "transparent"} and canvas.paint(found, "stroke") in {"none", "transparent"}:
                missing(identifier, "invisible_figure_text")
        if tag in MARKS and (
            canvas.paint(found, "fill") in {"none", "transparent"} and canvas.paint(found, "stroke") in {"none", "transparent"}
            or tag == "line" and canvas.paint(found, "stroke") in {"none", "transparent"}
        ):
            missing(identifier, "invisible_visual_mark")
        if managed:
            keys = GEOMETRY | {name for name in exp.attrib if name.startswith("data-")}
            changed = [key for key in sorted(keys) if not close(attr(exp, key), attr(found, key))]
            if changed:
                issues.append({"code": "figure_geometry_mismatch", "id": identifier, "attributes": changed})
            intended_parent = expected.parents.get(exp)
            actual_parent = canvas.parents.get(found)
            if intended_parent is not None and intended_parent.get("id") and (
                actual_parent is None or actual_parent.get("id") != intended_parent.get("id")
            ):
                missing(identifier, "figure_layer_mismatch")

    stages = {}
    for row in summary["panel_mapping"]:
        stage = row["stage"]
        name = f"panel-{stage}"
        panel, frame = node(name), node(f"rect-panel-{stage}")
        if panel is None or frame is None or managed and panel.get("data-stage") != stage:
            issues.append({"code": "missing_stage_panel", "stage": stage})
            continue
        stage_box = canvas.rect(frame)
        check_text(f"title-panel-{stage}", row["heading"], within=panel)
        if stage_box[0] >= stage_box[2] or stage_box[1] >= stage_box[3]:
            issues.append({"code": "invalid_stage_frame", "stage": stage})
        content = [node(key) for kind in ("point_ids", "entity_ids", "metric_ids") for key in row[kind]]
        if not any(group is not None and panel in canvas.chain(group) and any(
            local(item.tag) == "text" and norm_space(text_content(item)) and canvas.visible(item) for item in group.iter()
        ) for group in content):
            issues.append({"code": "missing_stage_content", "stage": stage})
        else:
            stages[stage] = stage_box
        for group in content:
            if group is None:
                continue
            if panel not in canvas.chain(group):
                missing(group.get("id"), "stage_content_misplaced")
            for item in group.iter():
                if local(item.tag) == "rect" and not contains(stage_box, canvas.rect(item)) and number(item, "width") > 0:
                    missing(item.get("id"), "stage_content_outside_frame")
        if not managed:
            for identifier in row["point_ids"] + row["entity_ids"]:
                item = summary["inventory"][identifier]
                check_text(identifier, item["text"], within=panel)
        check_legend(f"legend-stage-{stage}", f"hdr-panel-{stage}", f"legend-lbl-{stage}", row["heading"])

    for i, (left, right) in enumerate(zip(GA_STAGES, GA_STAGES[1:]), 1):
        if left not in stages or right not in stages:
            continue
        if stages[left][2] >= stages[right][0]:
            issues.append({"code": "reading_order_inverted", "left": left, "right": right})
        if points := arrow(f"flow-arrow-{i}"):
            a, b = points
            if not (stages[left][2] <= a[0] < b[0] <= stages[right][0]
                    and stages[left][1] <= a[1] <= stages[left][3]
                    and stages[right][1] <= b[1] <= stages[right][3]):
                missing(f"flow-arrow-{i}", "reading_link_direction_mismatch")

    normalized_scales, zero_positions = {}, {}
    for identifier, item in summary["inventory"].items():
        if identifier == "ga-conditions" and not managed:
            check_text(identifier, f"Conditions: {item['text']}")
        if item["kind"] != "metric":
            continue
        bar, baseline, badge = (node(f"{identifier}-{suffix}") for suffix in ("bar", "zero", "badge"))
        if bar is None or baseline is None or badge is None:
            missing(identifier, "missing_metric_encoding")
            continue
        bar_box = canvas.rect(bar)
        (zero, _), (zero_bottom, _) = canvas.endpoints(baseline)
        value = decimal_value(item["value"])
        width = number(bar, "width", presentation=True) * math.hypot(*canvas.matrix(bar)[:2])
        starts_at_zero = close(bar_box[0] if value >= 0 else bar_box[2], zero)
        if not close(zero, zero_bottom) or not starts_at_zero or value == 0 and width != 0 or value != 0 and width <= 0:
            missing(identifier, "invalid_signed_bar")
        scale_id = (item["stage"], item["unit"], item["scale"])
        if not close(zero, zero_positions.setdefault(scale_id, zero)):
            missing(identifier, "inconsistent_zero_baseline")
        if value:
            observed = width / abs(float(value))
            previous = normalized_scales.setdefault(scale_id, observed)
            if not close(observed, previous, tol=1e-6):
                missing(identifier, "inconsistent_metric_scale")
            if width < 1:
                warnings.append({"code": "subpixel_metric_bar", "id": identifier,
                                 "message": "Exact value remains visible in the metric label"})
        badge_box = canvas.rect(badge)
        cond = node(f"{identifier}-condition")
        if cond is None or not canvas.visible(badge) or not (badge_box[0] < badge_box[2] and badge_box[1] < badge_box[3]):
            missing(identifier, "missing_condition_badge")
        if not managed:
            container = node(identifier)
            check_text(f"{identifier}-label", item["label"], within=container)
            check_text(f"{identifier}-value", f"{item['value_label']} {item['unit']}", within=container)
            check_text(f"{identifier}-condition", item["condition"], within=container)
            if item["scale"] != "default":
                check_text(f"{identifier}-scale", f"Scale: {item['scale']}", within=container)
    if not managed and normalized_scales:
        check_text("legend-metric", "Bar length and direction from zero share a scale within each panel, unit and named scale.")

    for identifier, relation in summary["relations"].items():
        source, target = (node(f"{identifier}-{side}-shape") for side in ("from", "to"))
        if source is None or target is None:
            missing(identifier, "missing_relation_endpoints")
            continue
        a, b = canvas.rect(source), canvas.rect(target)
        kind = relation["kind"]
        if not managed:
            check_text(f"{identifier}-label", relation["text"])
            check_text(f"{identifier}-from-name", relation["from_label"])
            check_text(f"{identifier}-to-name", relation["to_label"])
        if kind in {"causal", "sequence"}:
            points = arrow(f"{identifier}-link")
            if points and not (a[2] <= points[0][0] < points[1][0] <= b[0]
                               and a[1] <= points[0][1] <= a[3] and b[1] <= points[1][1] <= b[3]):
                missing(identifier, "causal_link_direction_mismatch")
            check_legend(f"legend-relation-{kind}", f"{identifier}-link", f"legend-relation-label-{kind}",
                         RELATIONS[kind], "stroke")
        elif (kind == "contains" and not (contains(a, b, tol=-.1))
              or kind == "above" and not (a[3] < b[1] and a[0] < b[2] and b[0] < a[2])
              or kind == "adjacent" and not (a[2] < b[0] and a[1] < b[3] and b[1] < a[3])):
            missing(identifier, "spatial_relation_mismatch")
        check_legend(f"legend-relation-{kind}", f"{identifier}-from-shape", f"legend-relation-label-{kind}",
                     RELATIONS[kind], "stroke")
    if not summary["relations"]:
        warnings.append({"code": "no_scientific_relationships_encoded"})
    mapped = result.get("panel_mapping")
    if mapped != summary["panel_mapping"]:
        issues.append({"code": "panel_mapping_mismatch"})
    if managed:
        embedded = node("ga-spec")
        if embedded is None or json.loads(embedded.text) != spec:
            issues.append({"code": "embedded_spec_mismatch"})
        for key in ("width", "height", "viewBox"):
            if not close(expected_root.get(key), canvas.root.get(key)):
                missing(key, "canvas_geometry_mismatch")
    return list(stages), summary["provenance_records"]


def audit_ga(input_dir: Path, svg_path: Path, result_path: Path) -> dict:
    issues, warnings = [], []
    stages, checked = [], 0
    info = discover_inputs(input_dir)
    try:
        result = read_json(result_path)
    except (OSError, ValueError) as exc:
        return {"status": "failed", "issues": [{"code": "invalid_result", "message": str(exc)}], "warnings": []}
    if info["case_error"]:
        issues.append({"code": "invalid_case", "message": info["case_error"]})
    issues.extend(validate_output_contract(result, info["case"], result_path.parent))
    prov = result.get("provenance_records")
    if not isinstance(prov, list):
        issues.append({"code": "invalid_provenance_records"})
        prov = []
    checked = len(prov)
    issues.extend(evidence_issues(prov, input_dir))
    if prov and source_versions(prov, input_dir) != result.get("source_versions"):
        issues.append({"code": "source_version_mismatch"})
    if not svg_path.is_file():
        issues.append({"code": "missing_svg"})
    else:
        try:
            raw = svg_path.read_bytes()
            canvas = Canvas(parse_svg(raw))
            if any(local(item.tag) == "style" for item in canvas.root.iter()):
                warnings.append({"code": "external_css_requires_visual_review"})
            layout_issues(canvas, issues, warnings)
            stages, required_provenance = audit_figure(canvas, result, issues, warnings)
            for record in required_provenance:
                if record not in prov:
                    issues.append({"code": "figure_provenance_mismatch", "element_id": record.get("element_id")})
            edit = result.get("edit_diff")
            if edit is not None and (
                not isinstance(edit, dict) or edit.get("after_sha256") != sha256(raw)
                or not isinstance(edit.get("changes"), list) or edit.get("change_count") != len(edit["changes"])
                or not edit["changes"] or any(not isinstance(step, dict) for step in edit["changes"])
                or any(left.get("after_tree_sha256") != right.get("before_tree_sha256")
                       for left, right in zip(edit["changes"], edit["changes"][1:]))
            ):
                issues.append({"code": "edit_version_mismatch"})
            export_issues, export_warnings = audit_exports(canvas.root, svg_path, result, result_path.parent)
            issues.extend(export_issues)
            warnings.extend(export_warnings)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, ET.ParseError) as exc:
            issues.append({"code": "invalid_figure", "message": str(exc)})
    return {"status": "failed" if issues else "passed", "stages_present": stages,
            "provenance_checked": checked, "issues": issues, "warnings": warnings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--svg", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = audit_ga(args.input_dir, args.svg, args.result)
    if args.report:
        write_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
