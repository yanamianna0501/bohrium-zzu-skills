#!/usr/bin/env python3
"""Build or edit source-bound Graphical Abstracts and publish runtime artifacts."""

from __future__ import annotations

import argparse
from copy import deepcopy
import io
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

from ga_common import (SVG_NS, discover_inputs, element_index, local, parse_svg, read_json,
                       sha256, write_bytes, write_json)
from ga_contract import validate_output_contract
from ga_exports import probe_environment, render_svg
from ga_layout import LayoutError, build_ga_svg, entry, label, records
from ga_sources import evidence_issues, source_versions


SEMANTIC_OPS = {"update_metric", "update_condition", "update_stage_points", "reorder_points", "restyle_stage"}
STYLE_KEYS = {"fill", "stroke", "opacity", "stroke-width", "stroke-dasharray", "font-family", "font-size",
              "font-weight", "color", "rx", "ry", "class"}
GEOMETRY_KEYS = {"transform", "x", "y", "width", "height", "cx", "cy", "r", "d", "x1", "x2", "y1", "y2"}


def checkpoint(case, env, status, reasons, handover, values=None):
    case = case or {}
    return {
        "case_id": case.get("case_id"), "output_contract": case.get("output_contract"),
        "editable_sources": [], "exports": {}, "panel_mapping": [], "provenance_records": [],
        "conditions_and_limits": [], "uncertainties": [], "environment_probe": env, **(values or {}),
        "run_status": {"status": status, "reasons": reasons, "handover": handover},
    }


def cmd_probe(args):
    info = discover_inputs(args.input_dir)
    env = probe_environment(args.input_dir, args.resources)
    if args.probe_out:
        write_json(args.probe_out, {"inputs": info, "environment": env})
    status = "indeterminate" if info["case_error"] else "partial"
    result = checkpoint(info["case"], env, status, [info["case_error"] or "Source files discovered"],
                        "Read actual attachments, author a figure spec, and run build or edit")
    write_json(args.output, result)
    print(json.dumps({"status": status, "case_id": result["case_id"]}, ensure_ascii=False))
    return 0


def semantic_edit(spec, op):
    kind = op["op"]
    target = op.get("target_id")
    if kind == "update_text" and target in {"ga-title", "ga-subtitle"}:
        spec[target.removeprefix("ga-")] = label(op.get("new_text"), "new_text")
        return
    if kind == "update_condition" and target == "ga-conditions":
        spec["conditions_summary"] = label(op.get("condition"), "condition")
        if "evidence" in op:
            spec["conditions_evidence"] = entry(op["evidence"], "condition evidence")
        else:
            spec.pop("conditions_evidence", None)
        return
    if kind in {"update_stage_points", "reorder_points", "restyle_stage"}:
        stage = op.get("stage") or (target or "").removeprefix("panel-")
        panel = next((row for row in spec["panels"] if row.get("stage") == stage), None)
        if panel is None:
            raise ValueError(f"Unknown stage: {stage}")
        if kind == "restyle_stage":
            panel.setdefault("style", {}).update(entry(op.get("attrs"), "attrs"))
        elif kind == "update_stage_points":
            if not isinstance(op.get("points"), list):
                raise ValueError("update_stage_points requires a points array")
            panel["points"] = op["points"]
        else:
            points = records(panel, "points")
            identifiers = [item.get("id", f"{stage}-{idx}") if isinstance(item, dict) else f"{stage}-{idx}"
                           for idx, item in enumerate(points)]
            order = op.get("order")
            if not isinstance(order, list) or len(order) != len(identifiers) or set(order) != set(identifiers):
                raise ValueError("Point order must list every point ID exactly once")
            by_id = {uid: {**(item if isinstance(item, dict) else {"text": item}), "id": uid}
                     for uid, item in zip(identifiers, points)}
            panel["points"] = [by_id[uid] for uid in order]
        return
    if kind in {"update_metric", "update_condition"}:
        for panel in spec["panels"]:
            stage = panel["stage"]
            start = len(records(panel, "metrics"))
            groups = [(records(panel, "metrics"), 0)]
            if stage == "results":
                groups.append((records(spec, "metrics"), start))
            for metrics, offset in groups:
                for index, item in enumerate(metrics, offset):
                    if f"metric-{item.get('id', f'{stage}-{index}')}" != target:
                        continue
                    if kind == "update_metric":
                        changes = entry(op.get("changes"), "metric changes")
                        allowed = {"value", "unit", "label", "condition", "scale", "source_file", "source_ref",
                                   "quote", "page", "lines", "condition_quote", "condition_evidence",
                                   "table_column", "unit_column"}
                        if not changes or changes.keys() - allowed:
                            raise ValueError("Metric changes include unsupported or missing keys")
                        item.update(changes)
                    else:
                        item["condition"] = label(op.get("condition"), "condition")
                        for key in ("condition_quote", "condition_evidence"):
                            item.pop(key, None)
                            if key in op:
                                item[key] = op[key]
                    return
        raise ValueError(f"No managed metric or condition target: {target}")
    raise ValueError(f"Unsupported semantic operation: {kind}")


def merge_generated(actual, old, new):
    """Apply generated changes by ID, preserving custom siblings and attributes."""
    if old.text != new.text:
        actual.text = new.text
    for key in old.attrib.keys() | new.attrib.keys():
        if old.get(key) != new.get(key):
            if key in new.attrib:
                actual.set(key, new.get(key))
            else:
                actual.attrib.pop(key, None)
    before = {node.get("id"): node for node in old}
    current = {node.get("id"): node for node in actual if node.get("id")}
    after = {node.get("id"): node for node in new}
    for key in before.keys() - after.keys():
        if key in current:
            actual.remove(current[key])
    for pos, (key, node) in enumerate(after.items()):
        if key not in current:
            actual.insert(pos, deepcopy(node))
        elif key in before:
            merge_generated(current[key], before[key], node)
    if list(before) != list(after):
        children = list(actual)
        slots = [i for i, node in enumerate(children) if node.get("id") in after]
        by_id = {children[i].get("id"): children[i] for i in slots}
        for slot, key in zip(slots, after):
            children[slot] = by_id[key]
        actual[:] = children


def edit_external_metric(op, index):
    changes = entry(op.get("changes"), "metric changes")
    from ga_sources import decimal_value

    label_id = op.get("label_id", op.get("target_id"))
    value = decimal_value(changes.get("value"))
    unit = label(changes.get("unit"), "unit")
    name = label(changes.get("label"), "metric label")
    if value_id := op.get("value_id"):
        update_text(index[label_id], name, replace_inline=op.get("replace_inline", False))
        update_text(index[value_id], f"{value} {unit}", replace_inline=op.get("replace_inline", False))
    else:
        update_text(index[label_id], f"{name}: {value} {unit}", replace_inline=op.get("replace_inline", False))
    if "condition" in changes:
        update_text(index[op["condition_id"]], label(changes["condition"], "condition"),
                    replace_inline=op.get("replace_inline", False))
    if "bar_id" in op:
        bar = index[op["bar_id"]]
        if local(bar.tag) != "rect":
            raise ValueError("External metric bar must be a rect")
        zero, scale = (decimal_value(op[key]) for key in ("zero_x", "pixels_per_unit"))
        if scale <= 0:
            raise ValueError("pixels_per_unit must be positive")
        end = zero + scale * value
        bar.attrib.update(x=str(min(zero, end)), width=str(abs(end - zero)))


def update_text(node, new_text, *, replace_inline=False):
    if local(node.tag) not in {"text", "tspan", "textPath"}:
        raise ValueError("Text operation requires a text, tspan or textPath target")
    children = [child for child in node if local(child.tag) in {"tspan", "textPath", "a"}]
    if children and not replace_inline:
        raise ValueError("Target the tspan or explicitly set replace_inline for styled text")
    for child in children:
        node.remove(child)
    node.text = new_text


def direct_edit(root, op):
    kind, target_id = op.get("op"), op.get("target_id")
    index = element_index(root)
    if kind == "update_metric":
        edit_external_metric(op, index)
        return
    if kind == "update_stage_points":
        point_ids, points = op.get("text_ids"), op.get("points")
        if not isinstance(point_ids, list) or not isinstance(points, list) or len(point_ids) != len(points):
            raise ValueError("External stage edit needs one text_id per point; use replace_block to add or remove points")
        for identifier, item in zip(point_ids, points):
            update_text(index[identifier], label(item.get("text") if isinstance(item, dict) else item, "stage point"))
        return
    target = index.get(target_id)
    if kind == "reorder_blocks":
        parent = root if target_id is None else target
        order = op.get("order")
        by_id = {node.get("id"): node for node in parent if node.get("id")} if parent is not None else {}
        if (not isinstance(order, list) or not order or len(set(order)) != len(order)
                or any(identifier not in by_id for identifier in order)):
            raise ValueError("Reorder requires unique direct-child IDs under the selected parent")
        slots = [i for i, child in enumerate(parent) if child.get("id") in order]
        children = list(parent)
        for slot, identifier in zip(slots, order):
            children[slot] = by_id[identifier]
        parent[:] = children
        return
    if target is None:
        raise ValueError(f"Edit target missing: {target_id!r}")
    if kind in {"update_text", "update_condition"}:
        key = "condition" if kind == "update_condition" else "new_text"
        update_text(target, label(op.get(key), key), replace_inline=op.get("replace_inline", False))
    elif kind in {"restyle_block", "restyle_stage", "move_block", "update_attributes"}:
        attrs = entry(op.get("attrs"), "attrs")
        allowed = STYLE_KEYS if kind.startswith("restyle") else GEOMETRY_KEYS if kind == "move_block" else STYLE_KEYS | GEOMETRY_KEYS
        if not attrs or attrs.keys() - allowed or any(not isinstance(value, (str, int, float)) for value in attrs.values()):
            raise ValueError("Unsupported or empty SVG attribute edit")
        target.attrib.update({key: str(value) for key, value in attrs.items()})
    elif kind == "replace_block":
        wrapper = parse_svg(f'<svg xmlns="{SVG_NS}">{op["svg"]}</svg>'.encode("utf-8"))
        if len(wrapper) != 1 or wrapper[0].get("id") != target_id:
            raise ValueError("Replacement must contain a single SVG element retaining the target ID")
        parent = next((node for node in root.iter() if target in node), None)
        if parent is None:
            raise ValueError("Cannot replace the SVG root")
        replacement = wrapper[0]
        replacement.tail = target.tail
        parent[list(parent).index(target)] = replacement
        element_index(root)
    else:
        raise ValueError(f"Unknown edit operation: {kind!r}")


def edit_svg(source, edits, font):
    root = parse_svg(source)
    # Register original namespace prefixes so authored SVG editor layers stay addressable.
    for _, (prefix, uri) in ET.iterparse(io.BytesIO(source), events=("start-ns",)):
        if prefix and not re.fullmatch(r"ns\d+", prefix):
            ET.register_namespace(prefix, uri)
    index = element_index(root)
    embedded = index.get("ga-spec")
    model = json.loads(embedded.text) if embedded is not None else None
    font = root.get("font-family", font)
    report = []
    operations = records(edits, "operations")
    if not operations:
        raise ValueError("Edit requires at least one operation")
    for raw in operations:
        op = entry(raw, "operation")
        before = ET.tostring(root)
        kind, target = op.get("op"), op.get("target_id")
        if model is not None and (kind in SEMANTIC_OPS or kind == "update_text" and target in {"ga-title", "ga-subtitle"}):
            previous, _ = build_ga_svg(model, font)
            semantic_edit(model, op)
            next_root, _ = build_ga_svg(model, font)
            merge_generated(root, previous, next_root)
        elif model is not None and kind == "update_text" and target in element_index(build_ga_svg(model, font)[0]):
            raise ValueError("Edit managed content with update_stage_points, update_metric or update_condition")
        else:
            direct_edit(root, op)
        if ET.tostring(root) == before:
            raise ValueError(f"No SVG change for {kind!r} targeting {target!r}")
        report.append({"op": kind, "target_id": target, "stage": op.get("stage"),
                       "before_tree_sha256": sha256(before), "after_tree_sha256": sha256(ET.tostring(root))})
    summary = None
    figure_spec = model if model is not None else edits.get("figure_spec")
    if figure_spec is not None:
        if not isinstance(figure_spec, dict):
            raise ValueError("figure_spec must be an object")
        _, summary = build_ga_svg(figure_spec, font)
    return root, summary, figure_spec, model is not None, report


def finish(args, payload, result_path, code=0):
    write_json(result_path, payload)
    print(json.dumps({"status": payload["run_status"]["status"], "exports": payload["exports"],
                      "reasons": payload["run_status"]["reasons"]}, ensure_ascii=False))
    return code


def cmd_build_or_edit(args):
    info = discover_inputs(args.input_dir)
    case = info["case"]
    env = probe_environment(args.input_dir, args.resources)
    font = env["recommended_font_family"]
    out_dir = args.out_dir or args.svg.parent
    result_path = args.result or out_dir / "result.json"
    report = None
    spec = {}
    model = None
    summary = None
    managed = args.mode == "build"
    try:
        if managed:
            if args.spec is None or not args.spec.is_file():
                raise LayoutError("missing_spec", "No figure spec file was supplied or the file is missing", empty=True)
            spec = read_json(args.spec)
            model = spec
            root, summary = build_ga_svg(spec, font)
        else:
            spec = read_json(args.edits)
            before = args.source_svg.read_bytes()
            root, summary, model, managed, report = edit_svg(before, spec, font)
        element_index(root)
        for key in ("conditions_and_limits", "uncertainties", "provenance_records"):
            records(spec, key)
            if model is not None:
                records(model, key)
        fields = entry(spec.get("contract_fields", (model or {}).get("contract_fields", {})), "contract_fields")
        bindings = entry(spec.get("bindings", {}), "bindings")
        if any(not isinstance(value, str) for value in bindings.values()) or len(set(bindings.values())) != len(bindings):
            raise ValueError("bindings must map figure IDs to unique SVG IDs")
        for path in (args.svg, out_dir / f"{args.svg.stem}.png", out_dir / f"{args.svg.stem}.pdf"):
            if not path.resolve().is_relative_to(result_path.parent.resolve()):
                raise ValueError("SVG/PNG/PDF must be under the result.json directory")
            if path.resolve() == result_path.resolve():
                raise ValueError("result.json and artwork must be different files")
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, KeyError, ET.ParseError) as exc:
        status = "indeterminate" if info["case_error"] or getattr(exc, "empty", False) else "partial"
        issues = [{"code": getattr(exc, "code", "invalid_figure_input"), "message": str(exc)}]
        partial = {key: value for key, value in spec.get("contract_fields", {}).items()
                   if key not in {"case_id", "output_contract", "exports", "editable_sources", "run_status",
                                  "panel_mapping", "provenance_records", "environment_probe"} } if isinstance(spec.get("contract_fields"), dict) else {}
        payload = checkpoint(case, env, status, [issue["message"] for issue in issues],
                             "Resolve input and layout issues before generating or editing the figure",
                             {**partial, "layout_issues": issues})
        return finish(args, payload, result_path, 1)

    raw = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    write_bytes(args.svg, raw)
    render = (render_svg(args.svg, out_dir / f"{args.svg.stem}.png", out_dir / f"{args.svg.stem}.pdf", args.dpi)
              if args.render else {"requested": False, "artifacts": {}, "errors": []})
    render["svg_sha256"] = sha256(raw)
    paths = {"svg": args.svg, **{fmt: out_dir / f"{args.svg.stem}.{fmt}" for fmt in render["artifacts"]}}
    exports = {fmt: path.resolve().relative_to(result_path.parent.resolve()).as_posix() for fmt, path in paths.items()}
    provenance = summary["provenance_records"] if summary else records(spec, "provenance_records")
    checks = evidence_issues(provenance, args.input_dir)
    conditions = spec.get("conditions_and_limits", (model or {}).get("conditions_and_limits", []))
    uncertainties = spec.get("uncertainties", (model or {}).get("uncertainties", []))
    reasons = ([info["case_error"]] if info["case_error"] else []) + render["errors"]
    if not args.render:
        reasons.append("PNG/PDF previews were not requested")
    if not managed and summary is None:
        reasons.append("External figure needs a figure_spec and explicit SVG bindings for audit")
    if checks:
        reasons.append(f"{len(checks)} source evidence check(s) need review")
    if summary and any(item.get("condition") == "Condition unreported" for item in summary["inventory"].values()):
        reasons.append("One or more metrics lack a reported experimental condition")
    if uncertainties:
        reasons.append(f"{len(uncertainties)} unresolved uncertainty item(s)")
    if render.get("svg_pdf_text", {}).get("status") == "unverified":
        reasons.append("SVG/PDF text parity requires manual review")
    if any(not font["embedded"] for font in render.get("pdf_fonts", {}).get("fonts", [])):
        reasons.append("One or more PDF fonts are unembedded")
    if args.render and model and model.get("font_family") and render.get("pdf_fonts", {}).get("status") != "checked":
        reasons.append("Requested PDF font match and embedding require review")
    elif render.get("pdf_fonts", {}).get("fallbacks"):
        reasons.append("PDF substituted one or more SVG fonts")
    identity = {"case_id", "output_contract", "run_status", "environment_probe"}
    values = {
        **{key: value for key, value in fields.items() if key not in identity},
        "editable_sources": [exports["svg"]], "exports": exports, "render_report": render,
        "figure_spec": model, "managed_layout": managed, "bindings": bindings,
        "layout_summary": {key: summary[key] for key in ("stages", "width", "height")} if summary else {},
        "panel_mapping": summary["panel_mapping"] if summary else records(spec, "panel_mapping"),
        "provenance_records": provenance, "evidence_issues": checks, "conditions_and_limits": conditions,
        "uncertainties": uncertainties,
        "edit_diff": {"before_sha256": sha256(before), "after_sha256": sha256(raw),
                      "change_count": len(report), "changes": report} if report is not None else None,
    }
    if summary:
        from ga_audit import Canvas, audit_figure, layout_issues

        geometry_checks, geometry_warnings = [], []
        canvas = Canvas(root)
        try:
            layout_issues(canvas, geometry_checks, geometry_warnings)
            audit_figure(canvas, values, geometry_checks, geometry_warnings)
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            geometry_checks.append({"code": "invalid_figure", "message": str(exc)})
        values["layout_audit"] = {"issues": geometry_checks, "warnings": geometry_warnings}
        if geometry_checks:
            reasons.append(f"{len(geometry_checks)} layout check(s) need review")
    values["source_versions"] = source_versions(provenance, args.input_dir)
    if args.render and not managed and render.get("artifacts"):
        reasons.append("External SVG/PDF scientific marks require visual review")
    status = "indeterminate" if info["case_error"] else "partial" if reasons else "success"
    payload = checkpoint(case, env, status, reasons or ["SVG and verified previews generated"],
                         "Resolve reported limits and inspect the rendered figure" if reasons else None, values)
    # Revalidate after setting the final status because some contracts restrict its type or value.
    payload["contract_issues"] = validate_output_contract(payload, case, result_path.parent)
    if payload["contract_issues"]:
        payload["run_status"].update(status="partial" if status == "success" else status,
                                     reasons=[*reasons, "The result has unresolved Harbor contract checks"],
                                     handover="Review contract_issues")
        payload["contract_issues"] = validate_output_contract(payload, case, result_path.parent)
    return finish(args, payload, result_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("probe", "build", "edit"):
        cmd = modes.add_parser(mode)
        cmd.add_argument("--input-dir", required=True, type=Path)
        cmd.add_argument("--resources", type=Path)
        if mode == "probe":
            cmd.add_argument("--output", required=True, type=Path)
            cmd.add_argument("--probe-out", type=Path)
            continue
        if mode == "build":
            cmd.add_argument("--spec", type=Path)
        else:
            cmd.add_argument("--source-svg", required=True, type=Path)
            cmd.add_argument("--edits", required=True, type=Path)
        cmd.add_argument("--svg", required=True, type=Path)
        cmd.add_argument("--render", action="store_true")
        cmd.add_argument("--dpi", type=int, default=300)
        cmd.add_argument("--out-dir", type=Path)
        cmd.add_argument("--result", type=Path)
    args = parser.parse_args()
    return cmd_probe(args) if args.mode == "probe" else cmd_build_or_edit(args)


if __name__ == "__main__":
    raise SystemExit(main())
