"""Normalize route records and draw stable SVG unit, port and flow elements."""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from math import hypot, isfinite
import re

from route_common import STREAM_STYLES, boxes_overlap, element, estimate_text_bbox

PORTS = {
    "inlet": ("circle", "#1d4ed8"),
    "outlet": ("rect", "#1d4ed8"),
    "recycle": ("polygon", "#0f766e"),
    "signal": ("polygon", "#7c3aed"),
    "purge": ("polygon", "#b91c1c"),
}
SIDES = {"top": (0, -1), "right": (1, 0), "bottom": (0, 1), "left": (-1, 0)}
FORWARD_STREAMS = {"feed", "step", "branch", "waste"}


def identifier(value, what):
    if not isinstance(value, str) or not re.fullmatch(r"[^\s:#/]+", value):
        raise ValueError(f"{what} has invalid id {value!r}")
    return value


def records_by_id(records, what):
    if not isinstance(records, list):
        raise ValueError(f"{what} must be an array")
    index = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError(f"{what} entries must be objects")
        key = identifier(record.get("id"), what)
        if key in index:
            raise ValueError(f"Duplicate {what} id: {key}")
        index[key] = record
    return index


def params_text(params):
    if isinstance(params, list):
        if not all(isinstance(param, dict) and isinstance(param.get("text"), str) and param["text"].strip() for param in params):
            raise ValueError("Each params entry requires nonempty text")
        return ", ".join(param["text"] for param in params)
    if params is None or isinstance(params, str):
        return params or ""
    raise ValueError("params must be a string or an array of parameter evidence objects")


def unit_label(unit):
    prefix = f"[{unit['step_num']}] " if unit.get("step_num") is not None else ""
    quantity = f" x{unit['quantity']}" if unit.get("quantity") else ""
    return f"{prefix}{unit.get('label', unit['id'])}{quantity}"


def condition_text(record, key="condition"):
    value = record.get(key)
    if isinstance(value, dict):
        value = value.get("text")
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ValueError(f"{key} must be nonempty text")
    return value or ""


def flow_label(flow):
    base = flow.get("label") or ""
    condition = condition_text(flow)
    return f"{base} ({condition})" if base and condition else base or condition


def evidence_file(record):
    return record.get("source_file") or record.get("source_ref")


def port_kinds(stream):
    if stream in {"recycle", "signal"}:
        return stream, stream
    return ("purge" if stream == "waste" else "outlet"), "inlet"


def flow_ports(flow, units):
    nodes = []
    for endpoint, port_field, direction, kind in zip(("source", "target"), ("port_from", "port_to"), ("out", "in"), port_kinds(flow["stream_type"])):
        uid = flow.get(endpoint)
        if uid not in units:
            raise ValueError(f"unresolved_flow_endpoint: flow {flow['id']!r} has unknown {endpoint} {uid!r}")
        pid = flow.get(port_field)
        ports = records_by_id(units[uid].get("ports", []), f"ports of {uid}")
        if pid not in ports:
            raise ValueError(f"unresolved_flow_port: flow {flow['id']!r} has unknown {endpoint} port {uid}:{pid}")
        port = ports[pid]
        if port["direction"] != direction or port["kind"] != kind:
            raise ValueError(f"incompatible_flow_port: flow {flow['id']!r} requires {direction} {kind} at {uid}:{pid}")
        nodes.append(port)
    return nodes


def normalize_graph(raw_units, raw_flows, *, infer_ports=False):
    units = records_by_id(deepcopy(raw_units), "unit")
    flows = deepcopy(raw_flows)
    if not isinstance(flows, list) or not all(isinstance(flow, dict) for flow in flows):
        raise ValueError("flows must be an array of objects")
    for index, flow in enumerate(flows, 1):
        flow.setdefault("id", f"flow-{index}")
    flows = records_by_id(flows, "flow")
    uncertainties = []
    for uid, unit in units.items():
        number = unit.get("step_num")
        if number is not None and (type(number) is not int or number < 1):
            raise ValueError(f"Unit {uid!r} requires a positive integer step_num")
        if unit.get("step_role", "main") not in ("main", "branch"):
            raise ValueError(f"Unit {uid!r} has an invalid step_role")
        if "terminal" in unit and type(unit["terminal"]) is not bool:
            raise ValueError(f"Unit {uid!r} terminal must be boolean")
        condition_text(unit, "termination_condition")
        params_text(unit.get("params"))
        unit.setdefault("ports", [])
        for pid, port in records_by_id(unit["ports"], f"ports of {uid}").items():
            kind = port.get("kind", port.get("type"))
            if kind not in PORTS:
                raise ValueError(f"Invalid port kind at {uid}:{pid}: {kind!r}")
            port["kind"] = kind
            default_direction = "in" if kind == "inlet" else "out" if kind in ("outlet", "purge") else None
            direction = port.setdefault("direction", default_direction)
            if direction not in {"in", "out"} or (default_direction and direction != default_direction):
                raise ValueError(f"Invalid port direction at {uid}:{pid}")
            port.setdefault("side", "left" if direction == "in" else "right")
            if port["side"] not in SIDES:
                raise ValueError(f"Invalid port side at {uid}:{pid}")
            if "offset" in port and (type(port["offset"]) not in (int, float) or not 0 < port["offset"] < 1):
                raise ValueError(f"Port {uid}:{pid} offset must be between 0 and 1")
    for fid, flow in flows.items():
        src, dst = flow.get("source"), flow.get("target")
        for endpoint, uid in (("source", src), ("target", dst)):
            if not isinstance(uid, str) or uid not in units:
                raise ValueError(f"unresolved_flow_endpoint: flow {fid!r} has unknown {endpoint} {uid!r}")
        stream = flow.get("stream_type")
        if stream is None or (isinstance(stream, str) and not stream.strip()):
            flow["stream_type"] = stream = "unspecified"
        if not isinstance(stream, str) or stream not in STREAM_STYLES:
            raise ValueError(f"Flow {fid!r} has invalid stream_type {stream!r}; use 'unknown' for a documented ambiguity")
        if stream in {"unspecified", "unknown"}:
            uncertainties.append({"code": f"stream_type_{stream}", "flow": fid, "message": "Stream class requires source confirmation"})
        condition_text(flow)
        if infer_ports:
            source, target = units[src], units[dst]
            dx = target["x"] + target["width"] / 2 - source["x"] - source["width"] / 2
            dy = target["y"] + target["height"] / 2 - source["y"] - source["height"] / 2
            if stream == "recycle":
                sides = ("left", "right") if dx < -10 else ("right", "left") if dx > 10 else ("right", "right")
            elif abs(dx) >= abs(dy):
                sides = ("right", "left") if dx >= 0 else ("left", "right")
            else:
                sides = ("bottom", "top") if dy >= 0 else ("top", "bottom")
            for field, unit, side, direction, kind in zip(("port_from", "port_to"), (source, target), sides, ("out", "in"), port_kinds(stream)):
                if field in flow:
                    continue
                compatible = [p for p in unit["ports"] if (p["kind"], p["direction"]) == (kind, direction)]
                explicit = [p for p in compatible if not p.get("diagrammatic")]
                same_side = [p for p in compatible if p["side"] == side]
                if len(explicit) > 1 or len(same_side) > 1:
                    raise ValueError(f"Flow {fid!r} must choose {field} on unit {unit['id']!r}")
                if explicit or same_side:
                    port = (explicit or same_side)[0]
                else:
                    pid = f"{kind}-{direction}-{side}"
                    if any(p["id"] == pid for p in unit["ports"]):
                        raise ValueError(f"Implicit port ID collides at {unit['id']}:{pid}")
                    port = {"id": pid, "kind": kind, "direction": direction, "side": side, "diagrammatic": True}
                    unit["ports"].append(port)
                flow[field] = port["id"]
        flow_ports(flow, units)
    return units, flows, uncertainties


def source_attrs(record):
    return {
        "data-source-file": evidence_file(record),
        "data-source-id": evidence_file(record),
        "data-source-page": record.get("source_page"),
        "data-quote": record.get("quote"),
    }


def port_positions(unit):
    for key in ("x", "y", "width", "height"):
        if not isfinite(unit[key]) or (key in ("width", "height") and unit[key] <= 0):
            raise ValueError(f"Invalid unit {unit['id']} geometry: {key}")
    grouped = defaultdict(list)
    for port in unit["ports"]:
        grouped[port["side"]].append(port)
    used = set()
    for side, ports in grouped.items():
        offsets = {port["offset"] for port in ports if "offset" in port}
        free = (i / (len(ports) + 1) for i in range(1, len(ports) + 1) if i / (len(ports) + 1) not in offsets)
        for port in ports:
            value = port["offset"] if "offset" in port else next(free)
            x, y = unit["x"], unit["y"]
            if side in ("top", "bottom"):
                x += value * unit["width"]
                y += unit["height"] if side == "bottom" else 0
            else:
                x += unit["width"] if side == "right" else 0
                y += value * unit["height"]
            point = round(x, 2), round(y, 2)
            if point in used:
                raise ValueError(f"Overlapping port anchors on unit {unit['id']!r}")
            used.add(point)
            port["x"], port["y"] = point


def port_element(uid, port):
    x, y = port["x"], port["y"]
    kind = port["kind"]
    tag, color = PORTS[kind]
    attrs = {"id": f"port-{uid}:{port['id']}", "data-port-id": port["id"], "data-port-kind": kind,
             "data-port-direction": port["direction"], "data-port-side": port["side"], "data-port-x": x,
             "data-port-y": y, "data-port-label": port.get("label"), "fill": "#ffffff",
             "stroke": color, "stroke-width": 1.5}
    if kind == "inlet":
        attrs.update(cx=x, cy=y, r=4)
    elif kind == "outlet":
        attrs.update(x=x-4, y=y-4, width=8, height=8, rx=0.5)
    else:
        offsets = {"recycle": ((0, -5), (5, 0), (0, 5), (-5, 0)),
                   "signal": ((0, -5), (5, 4), (-5, 4)),
                   "purge": ((-4, -5), (4, -5), (6, 0), (0, 5), (-6, 0))}
        attrs["points"] = " ".join(f"{x+dx:.2f},{y+dy:.2f}" for dx, dy in offsets[kind])
    node = element(tag, attrs)
    node.append(element("title", text=port.get("label") or f"{kind} ({port['direction']})"))
    return node


def unit_attrs(unit):
    return {"data-unit-id": unit["id"], "data-step-num": unit.get("step_num"), "data-step-role": unit.get("step_role", "main"),
            "data-terminal": "true" if unit.get("terminal") else None,
            "data-termination-condition": condition_text(unit, "termination_condition") or None, **source_attrs(unit)}


def parameter_element(unit, font_family):
    return element("text", {"id": f"param-unit-{unit['id']}", "data-role": "params", "x": unit["x"] + unit["width"] / 2,
                            "y": unit["y"] + 46, "text-anchor": "middle", "font-size": 10.5,
                            "fill": "#475569", "font-family": font_family}, params_text(unit.get("params")))


def terminal_label(unit, font_family):
    return element("text", {"id": f"terminal-unit-{unit['id']}", "data-role": "termination", "x": unit["x"] + unit["width"] / 2,
                            "y": unit["y"] + (65 if unit.get("params") else 46), "text-anchor": "middle", "font-size": 10,
                            "fill": "#475569", "font-family": font_family}, condition_text(unit, "termination_condition") or "End")


def unit_element(unit, font_family):
    uid = unit["id"]
    port_positions(unit)
    node = element("g", {"id": f"unit-{uid}", **unit_attrs(unit)})
    node.append(element("rect", {"id": f"rect-unit-{uid}", "data-role": "body", **{attr: unit[attr] for attr in ("x", "y", "width", "height")},
                                 "rx": 8, "fill": "#ffffff", "stroke": "#1e3a8a", "stroke-width": 3 if unit.get("terminal") else 1.8}))
    node.append(element("text", {"id": f"label-unit-{uid}", "data-role": "label", "x": unit["x"] + unit["width"] / 2,
                                 "y": unit["y"] + 26, "text-anchor": "middle", "font-size": 12, "font-weight": "bold",
                                 "fill": "#0f172a", "font-family": font_family}, unit_label(unit)))
    if unit.get("params"):
        node.append(parameter_element(unit, font_family))
    if unit.get("terminal"):
        node.append(terminal_label(unit, font_family))
    node.extend(port_element(uid, port) for port in unit["ports"])
    return node


def flow_attrs(flow):
    return {"data-flow-id": flow["id"], "data-stream": flow["stream_type"], "data-source": flow["source"], "data-target": flow["target"],
            "data-port-from": flow["port_from"], "data-port-to": flow["port_to"],
            "data-condition": condition_text(flow) or None, **source_attrs(flow)}


def style_attrs(stream):
    style = STREAM_STYLES[stream]
    return {"stroke": style["stroke"], "stroke-width": 2, "stroke-dasharray": style["dash"] or None, "marker-end": style["marker"]}


def flow_element(flow, units, font_family, *, lane_y=None, occupied=()):
    fid = flow["id"]
    source, target = flow_ports(flow, units)
    start, end = (source["x"], source["y"]), (target["x"], target["y"])

    def stub(port):
        dx, dy = SIDES[port["side"]]
        return port["x"] + 14*dx, port["y"] + 14*dy

    src_stub, dst_stub = stub(source), stub(target)
    middle = [src_stub, dst_stub]
    if lane_y is not None and abs(src_stub[0] - dst_stub[0]) > 0.1:
        middle = [src_stub, (src_stub[0], lane_y), (dst_stub[0], lane_y), dst_stub]
    points = [start, *middle, end]
    group = element("g", {"id": f"flow-{fid}", **flow_attrs(flow)})
    group.append(element("polyline", {"id": f"line-{fid}", "data-role": "line",
                                      "points": " ".join(f"{x:.2f},{y:.2f}" for x, y in points),
                                      "fill": "none", **style_attrs(flow["stream_type"])}))
    label = flow_label(flow)
    if label:
        a, b = (middle[1], middle[2]) if len(middle) == 4 else middle
        x, y = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2 - 8
        dx, dy = b[0] - a[0], b[1] - a[1]
        if not dx:
            x += 44
        elif dy:
            length = hypot(dx, dy)
            nx, ny = (dy / length, -dx / length) if dx > 0 else (-dy / length, dx / length)
            left, _, right, _ = estimate_text_bbox(label, x, y, 10.5, "middle")
            clearance = abs(nx)*(right-left)/2 + abs(ny)*5.5 + 5
            x += nx*clearance
            y += ny*clearance + 10
        for _ in range(12):
            bbox = estimate_text_bbox(label, x, y, 10.5, "middle")
            if not any(boxes_overlap(bbox, box, pad=2) for box in occupied):
                break
            y += 13
        if isinstance(occupied, list):
            occupied.append(bbox)
        group.append(element("text", {"id": f"label-flow-{fid}", "data-role": "label", "x": x, "y": y, "text-anchor": "middle",
                                      "font-size": 10.5, "fill": STREAM_STYLES[flow["stream_type"]]["stroke"], "font-family": font_family}, label))
    return group


def add_stream_defs(root):
    defs = element("defs")
    for stream, style in STREAM_STYLES.items():
        marker = element("marker", {"id": f"stream-{stream}", "markerWidth": 7, "markerHeight": 6,
                                    "refX": 6, "refY": 3, "orient": "auto", "markerUnits": "strokeWidth"})
        marker.append(element("path", {"d": "M0,0 L6,3 L0,6 Z", "fill": style["stroke"]}))
        defs.append(marker)
    root.append(defs)


def legend_layer(streams, x, y, font):
    legend = element("g", {"id": "layer-legend"})
    legend.append(element("rect", {"id": "legend-box", "x": x, "y": y, "width": 185,
                                   "height": 45 + len(streams)*24, "rx": 6, "fill": "#f8fafc",
                                   "stroke": "#cbd5e1"}))
    legend.append(element("text", {"id": "legend-title", "x": x+12, "y": y+20, "font-size": 12,
                                   "font-weight": "bold", "fill": "#0f172a", "font-family": font}, "Flow Legend"))
    for i, stream in enumerate(streams):
        line_y = y + 39 + i*24
        legend.append(element("line", {"id": f"legend-stream-{stream}", "data-legend-stream": stream,
                                       "x1": x+10, "y1": line_y, "x2": x+32, "y2": line_y, **style_attrs(stream)}))
        legend.append(element("text", {"id": f"legend-lbl-{stream}", "x": x+41, "y": line_y+4, "font-size": 11,
                                       "fill": "#1e293b", "font-family": font}, STREAM_STYLES[stream]["desc"]))
    return legend


def main_sequence(units):
    return [u["id"] for u in sorted(units.values(), key=lambda item: item.get("step_num") or 0)
            if u.get("step_num") is not None and u.get("step_role", "main") == "main"]
