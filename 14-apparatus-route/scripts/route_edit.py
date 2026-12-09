"""Apply validated operations to existing SVG elements and record preservation evidence."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import xml.etree.ElementTree as ET

from route_common import element, indexed_ids, local_name, parse_svg, sha256_file, viewbox
from route_graph import (add_stream_defs, flow_attrs, flow_element, flow_label, legend_layer, main_sequence,
                         normalize_graph, parameter_element, params_text, records_by_id,
                         terminal_label, unit_attrs, unit_element, unit_label)

EVIDENCE_KEYS = {"source_file", "source_ref", "source_page", "source_locator", "quote"}
LINK_KEYS = {"source", "target", "port_from", "port_to", "stream_type", "condition"}
DEFAULT_LAYERS = {"units": "layer-units", "flows": "layer-flows", "legend": "layer-legend"}


def svg_fingerprints(root):
    def digest(node):
        tail = node.tail
        try:
            node.tail = None
            xml = ET.tostring(node, encoding="unicode")
            return hashlib.sha256(ET.canonicalize(xml, with_comments=True).encode("utf-8")).hexdigest()
        finally:
            node.tail = tail

    return {eid: digest(node) for eid, node in indexed_ids(root).items()}


def compare_elements(before, after):
    common = before.keys() & after.keys()
    return {
        "preserved_elements": {eid: before[eid] for eid in sorted(common) if before[eid] == after[eid]},
        "modified_ids": sorted(eid for eid in common if before[eid] != after[eid]),
        "added_ids": sorted(after.keys() - before.keys()),
        "removed_ids": sorted(before.keys() - after.keys()),
    }


def finish_edit_diff(diff, path):
    diff["after_sha256"] = sha256_file(path)
    actual = svg_fingerprints(parse_svg(path))
    if any(actual.get(eid) != digest for eid, digest in diff["preserved_elements"].items()):
        raise ValueError("SVG serialization changed an untouched element")


def _bound(root, data_key, what):
    result = {}
    for node in root.iter():
        value = node.get(data_key)
        if value:
            if value in result:
                raise ValueError(f"Duplicate SVG {what} binding: {value!r}")
            result[value] = node
    return result


def unit_nodes(root):
    return _bound(root, "data-unit-id", "unit")


def flow_nodes(root):
    return _bound(root, "data-flow-id", "flow")


def _role(node, role, legacy=None):
    found = [child for child in node.iter() if child.get("data-role") == role or (legacy and child.get("id") == legacy)]
    if len(found) > 1:
        raise ValueError(f"Ambiguous {role!r} in SVG group {node.get('id')!r}")
    return found[0] if found else None


def bound_child(node, role, record, default):
    explicit_id = record.get(f"{role}_id")
    if explicit_id:
        match = indexed_ids(node).get(explicit_id)
        if match is None:
            raise ValueError(f"Missing bound {role} SVG id {explicit_id!r} in {record['id']!r}")
        return match
    return _role(node, role, default)


def _set_attrs(node, attrs):
    for key, value in attrs.items():
        if value is None:
            node.attrib.pop(key, None)
        else:
            node.set(key, str(value))


def _set_text(node, value):
    if local_name(node) != "text":
        raise ValueError(f"Edit target {node.get('id')!r} must be SVG text")
    spans = [child for child in node if local_name(child) == "tspan"]
    if not spans:
        node.text = value
    elif len(spans) == 1 and len(spans[0]) == 0 and not (node.text or "").strip() and not (spans[0].tail or "").strip():
        spans[0].text = value
    else:
        raise ValueError(f"Edit the individual tspan in {node.get('id')!r} to preserve rich text structure")


def visible_text(node):
    if node is None:
        return ""
    return "".join(text for child in node.iter() if local_name(child) in {"text", "tspan", "textPath"}
                   for text in [child.text or "", child.tail or "" if child is not node else ""]).strip()


def _remove(root, node):
    parent = next((p for p in root.iter() if node in p), None)
    if parent is None:
        raise ValueError(f"Cannot remove SVG document root {node.get('id')!r}")
    parent.remove(node)


def _geometry(node, unit):
    if node is None or local_name(node) != "rect":
        raise ValueError(f"Unit {unit['id']!r} needs a rectangular body for geometry edits")
    return {key: float(node.get(key, "0")) for key in ("x", "y", "width", "height")}


def _edit_bound_label(root, group, record, role, expected, make_node, *, remove_empty=False):
    node = bound_child(group, role, record, expected)
    desired = make_node()
    if remove_empty and not desired.text:
        if node is not None:
            _remove(root, node)
    elif node is None:
        group.append(desired)
        if record.get(f"{role}_id"):
            desired.set("id", record[f"{role}_id"])
    else:
        _set_text(node, desired.text or "")


def _sync_flow(root, group, flow, units, font, *, relink=False):
    _, top, _, height = viewbox(root)
    lane = None
    if flow["stream_type"] == "recycle":
        y = max(unit["y"]+unit["height"] for unit in units.values()) + 22
        if y+22 > top+height:
            raise ValueError("Recycle relink needs room below the units within the source viewBox")
        lane = y
    if not relink:
        label = bound_child(group, "label", flow, f"label-flow-{flow['id']}")
        if label is not None and flow_label(flow):
            _set_text(label, flow_label(flow))
            _set_attrs(group, flow_attrs(flow))
            return
    generated = flow_element(flow, units, font, lane_y=lane)
    _set_attrs(group, flow_attrs(flow))
    if relink:
        line = bound_child(group, "line", flow, f"line-{flow['id']}")
        if line is None or local_name(line) not in {"line", "polyline", "path"}:
            raise ValueError(f"Flow {flow['id']!r} needs a supported bound line for relinking")
        line.tag = generated[0].tag
        for attr in ("x1", "y1", "x2", "y2", "d", "stroke-dasharray"):
            line.attrib.pop(attr, None)
        line.attrib.update({k: v for k, v in generated[0].attrib.items() if k != "id"})
    label = bound_child(group, "label", flow, f"label-flow-{flow['id']}")
    if len(generated) == 1:
        if label is not None:
            _remove(root, label)
    elif label is None:
        group.append(generated[1])
    else:
        _set_text(label, generated[1].text)
        if relink:
            _set_attrs(label, {k: generated[1].get(k) for k in ("x", "y", "fill")})


def _walked_transform(root, target):
    parents = {child: parent for parent in root.iter() for child in parent}
    while target is not None:
        if target.get("transform") or "transform:" in (target.get("style") or ""):
            return True
        target = parents.get(target)
    return False


def _operation_fields(op, required, optional=()):
    keys = op.keys() - {"op"}
    if required - keys or keys - required - set(optional):
        raise ValueError(f"{op['op']} requires {sorted(required)}; unsupported fields {sorted(keys-required-set(optional))}")


def _check_record_bindings(index, bound, records, kind):
    for uid, record in records.items():
        if uid in bound:
            if record.get("svg_id") and record["svg_id"] != bound[uid].get("id"):
                raise ValueError(f"{kind} {uid!r} has inconsistent SVG binding")
        elif record.get("svg_id") in index:
            node = index[record["svg_id"]]
            key = f"data-{kind}-id"
            if local_name(node) != "g" or node.get(key) not in (None, uid):
                raise ValueError(f"{kind} {uid!r} must bind to its own SVG group")
            node.set(key, uid)
            bound[uid] = node
        else:
            raise ValueError(f"{kind} {uid!r} has no group in source SVG")
    leftover = bound.keys() - records.keys()
    if leftover:
        raise ValueError(f"Source SVG {kind} groups without manifest records: {sorted(leftover)}")


def _edit_legend(root, layers, before_streams, after_streams, font):
    added, removed = after_streams - before_streams, before_streams - after_streams
    if not (added or removed):
        return
    legend = indexed_ids(root).get(layers["legend"])
    x0, y0, width, _ = viewbox(root)
    if added:
        marker_ids = indexed_ids(root)
        if any(f"stream-{stream}" not in marker_ids for stream in added):
            staging = element("svg")
            add_stream_defs(staging)
            defs = element("defs")
            defs.extend(node for node in staging[0] if node.get("id") in {f"stream-{stream}" for stream in added}
                        and node.get("id") not in marker_ids)
            root.insert(0, defs)
    if legend is None and added:
        legend = legend_layer(sorted(after_streams), x0+width-205, y0+20, font)
        legend.set("id", layers["legend"])
        root.append(legend)
    elif legend is not None:
        for node in list(legend):
            if any(node.get("id") in {f"legend-stream-{s}", f"legend-lbl-{s}"} for s in removed):
                legend.remove(node)
        entries = [node for node in legend if node.get("data-legend-stream")]
        existing = {node.get("data-legend-stream") for node in entries}
        remaining = sorted(added - existing)
        if remaining:
            box = next((n for n in legend if local_name(n) == "rect"), None)
            x = float(box.get("x", x0+width-205)) if box is not None else x0+width-205
            y = float(box.get("y", y0+20)) if box is not None else y0+20
            last_y = max((float(node.get("y1", y+15)) for node in entries), default=y+15)
            legend.extend(list(legend_layer(remaining, x, last_y-15, font))[2:])
            if box is not None:
                box.set("height", str(max(float(box.get("height", 0)), last_y-y+24*len(remaining)+12)))


def edit_svg(source_svg, spec, baseline, font):
    root = parse_svg(source_svg)
    before = svg_fingerprints(root)
    original_digest = sha256_file(source_svg)
    index = indexed_ids(root)
    preserve = spec.get("preserve_ids", [])
    if not isinstance(preserve, list) or any(not isinstance(eid, str) or eid not in index for eid in preserve):
        raise ValueError("preserve_ids must name existing SVG elements")
    operations = spec.get("operations")
    if not isinstance(operations, list) or not operations:
        raise ValueError("operations must be a nonempty list")
    layers = {**DEFAULT_LAYERS, **baseline.get("layout_summary", {}).get("layers", {}), **spec.get("layers", {})}
    raw_units = spec.get("unit_manifest", baseline.get("unit_manifest", []))
    raw_flows = spec.get("flow_manifest", baseline.get("flow_manifest", []))
    units, flows, _ = normalize_graph(raw_units, raw_flows)
    unit_svg, flow_svg = unit_nodes(root), flow_nodes(root)
    _check_record_bindings(index, unit_svg, units, "unit")
    _check_record_bindings(index, flow_svg, flows, "flow")
    stream_before = {f["stream_type"] for f in flows.values()}
    changes = []
    for step, op in enumerate(operations, 1):
        try:
            if not isinstance(op, dict):
                raise ValueError("operation must be an object")
            name = op.get("op")
            if name == "update_text":
                _operation_fields(op, {"target_id", "new_text"})
                node = indexed_ids(root).get(op["target_id"])
                if node is None:
                    raise ValueError(f"Edit target missing: {op['target_id']!r}")
                if any(node in group.iter() for group in [*unit_svg.values(), *flow_svg.values()]):
                    raise ValueError("Use a graph edit operation for bound unit or flow labels")
                if not isinstance(op["new_text"], str):
                    raise ValueError("new_text must be a string")
                if local_name(node) == "tspan" and not len(node):
                    node.text = op["new_text"]
                else:
                    _set_text(node, op["new_text"])
            elif name in {"add_unit", "add_step"}:
                _operation_fields(op, {"unit"})
                unit = deepcopy(op["unit"])
                uid = unit["id"]
                if uid in units or (name == "add_step" and unit.get("step_num") is None):
                    raise ValueError(f"Duplicate unit or missing step number: {uid!r}")
                for key in ("x", "y", "width", "height"):
                    unit[key] = float(unit[key])
                normalized, _, _ = normalize_graph([unit], [])
                node = unit_element(normalized[uid], font)
                layer = indexed_ids(root).get(layers["units"])
                if layer is None or _walked_transform(root, layer):
                    raise ValueError("Adding a unit requires an untransformed units layer")
                layer.append(node)
                units[uid], unit_svg[uid] = normalized[uid], node
            elif name in {"remove_unit", "remove_step", "update_params", "update_step", "relabel_port"}:
                required = {"unit_id"}
                required |= {"update_params": {"params"}, "update_step": {"changes"}, "relabel_port": {"port_id", "label"}}.get(name, set())
                _operation_fields(op, required, EVIDENCE_KEYS if name == "update_params" else ())
                uid = op["unit_id"]
                unit, group = units[uid], unit_svg[uid]
                if name in {"remove_unit", "remove_step"}:
                    if name == "remove_step" and unit.get("step_num") is None:
                        raise ValueError(f"{uid!r} is not a numbered step")
                    _remove(root, group)
                    del units[uid], unit_svg[uid]
                elif name == "relabel_port":
                    port = records_by_id(unit["ports"], f"ports of {uid}")[op["port_id"]]
                    glyphs = [n for n in group.iter() if n.get("data-port-id") == port["id"]]
                    if len(glyphs) != 1 or not isinstance(op["label"], str) or not op["label"].strip():
                        raise ValueError("Port relabeling needs one bound glyph and a nonempty label")
                    port["label"] = op["label"]
                    glyph = glyphs[0]
                    glyph.set("data-port-label", port["label"])
                    title = next((n for n in glyph if local_name(n) == "title"), None)
                    if title is None:
                        glyph.insert(0, element("title", text=port["label"]))
                    else:
                        title.text = port["label"]
                    caption = bound_child(group, "label", port, None) if port.get("label_id") else None
                    if caption is not None:
                        _set_text(caption, port["label"])
                else:
                    if name == "update_params":
                        unit.update({key: val for key, val in op.items() if key in EVIDENCE_KEYS | {"params"}})
                        role, make = "params", parameter_element
                        params_text(unit["params"])
                    else:
                        updates = op["changes"]
                        if not isinstance(updates, dict) or not updates or updates.keys() - (EVIDENCE_KEYS | {"label", "step_num", "step_role", "terminal", "termination_condition", "standalone"}):
                            raise ValueError("update_step has missing or unsupported changes")
                        unit.update(updates)
                        label = bound_child(group, "label", unit, f"label-unit-{uid}")
                        if label is None:
                            raise ValueError(f"Missing label binding on {uid!r}")
                        _set_text(label, unit_label(unit))
                        role, make = "termination", terminal_label
                    existing = bound_child(group, role, unit, f"{'param' if role == 'params' else 'terminal'}-unit-{uid}")
                    need_label = bool(unit.get("params" if role == "params" else "terminal"))
                    if need_label or existing is not None:
                        if need_label:
                            body = bound_child(group, "body", unit, f"rect-unit-{uid}")
                            geometry = _geometry(body, unit) if existing is None or any(k not in unit for k in ("x", "y", "width", "height")) else unit
                            desired = make({**unit, **geometry}, font)
                        else:
                            desired = element("text")
                        _edit_bound_label(root, group, unit, role, f"{'param' if role == 'params' else 'terminal'}-unit-{uid}",
                                          lambda: desired, remove_empty=True)
                    if name == "update_params" and unit.get("terminal"):
                        terminal = bound_child(group, "termination", unit, f"terminal-unit-{uid}")
                        params = bound_child(group, "params", unit, f"param-unit-{uid}")
                        if terminal is not None and params is not None and terminal.get("y") == params.get("y"):
                            terminal.set("y", str(float(terminal.get("y"))+19))
                    _set_attrs(group, unit_attrs(unit))
            elif name in {"add_flow", "remove_flow", "relink_flow", "relabel_flow"}:
                if name == "add_flow":
                    _operation_fields(op, {"flow"})
                    flow = deepcopy(op["flow"])
                    fid = flow["id"]
                    if fid in flows:
                        raise ValueError(f"Duplicate flow {fid!r}")
                    layer = indexed_ids(root).get(layers["flows"])
                    if layer is None or _walked_transform(root, layer):
                        raise ValueError("Adding a flow requires an untransformed flows layer")
                    _, one, _ = normalize_graph(list(units.values()), [flow])
                    flow = one[fid]
                    for uid in (flow["source"], flow["target"]):
                        if _walked_transform(root, unit_svg[uid]):
                            raise ValueError("Flow edits need endpoint anchors on the common SVG coordinate system")
                    node = flow_element(flow, units, font)
                    if flow["stream_type"] == "recycle":
                        _sync_flow(root, node, flow, units, font, relink=True)
                    layer.append(node)
                    flows[fid], flow_svg[fid] = flow, node
                else:
                    required = {"flow_id"} | ({"changes"} if name == "relink_flow" else {"label"} if name == "relabel_flow" else set())
                    _operation_fields(op, required, EVIDENCE_KEYS | {"condition"} if name == "relabel_flow" else ())
                    fid = op["flow_id"]
                    flow, group = flows[fid], flow_svg[fid]
                    if name == "remove_flow":
                        _remove(root, group)
                        del flows[fid], flow_svg[fid]
                    elif name == "relabel_flow":
                        if not isinstance(op["label"], str):
                            raise ValueError("Flow label must be a string")
                        flow.update({key: val for key, val in op.items() if key in EVIDENCE_KEYS | {"label", "condition"}})
                        _sync_flow(root, group, flow, units, font)
                    else:
                        updates = op["changes"]
                        if not isinstance(updates, dict) or not (updates.keys() & LINK_KEYS) or updates.keys() - (LINK_KEYS | EVIDENCE_KEYS):
                            raise ValueError("relink_flow needs link changes and accepts source evidence")
                        flow.update(updates)
                        _, one, _ = normalize_graph(list(units.values()), [flow])
                        flow = flows[fid] = one[fid]
                        if any(_walked_transform(root, node) for node in (group, unit_svg[flow["source"]], unit_svg[flow["target"]])):
                            raise ValueError("Flow edits need geometry on the common SVG coordinate system")
                        _sync_flow(root, group, flow, units, font, relink=True)
            else:
                raise ValueError(f"Unsupported edit operation {name!r}")
            indexed_ids(root)
            changes.append(deepcopy(op))
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(f"Edit operation {step}: {exc}") from exc
    units, flows, uncertainties = normalize_graph(list(units.values()), list(flows.values()))
    after_streams = {f["stream_type"] for f in flows.values()}
    _edit_legend(root, layers, stream_before, after_streams, font)
    differences = compare_elements(before, svg_fingerprints(root))
    changed_protected = sorted(set(preserve) - differences["preserved_elements"].keys())
    if changed_protected:
        raise ValueError(f"Edit would change preserve_ids: {changed_protected}")
    diff = {"before_sha256": original_digest, "change_count": len(changes), "changes": changes,
            "preserve_ids": preserve, **differences}
    graph = {"mode": spec.get("diagram_mode", baseline.get("layout_summary", {}).get("mode", "edit")),
             "unit_manifest": list(units.values()), "flow_manifest": list(flows.values()),
             "main_sequence": spec.get("main_sequence", main_sequence(units)), "uncertainties": uncertainties,
             "streams": sorted(after_streams), "units": len(units), "flows": len(flows), "layers": layers}
    return root, graph, diff
