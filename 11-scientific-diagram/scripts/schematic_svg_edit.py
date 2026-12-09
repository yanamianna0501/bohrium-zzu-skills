"""Targeted SVG edits and element-level semantic snapshots."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from svg_schematic_common import SVG_NS, load_svg, local_name, norm_space, visible_text

INKSCAPE = "{http://www.inkscape.org/namespaces/inkscape}"

STYLE_KEYS = {"fill", "stroke", "stroke-width", "stroke-dasharray", "marker-start", "marker-mid", "marker-end",
              "font-family", "font-size", "font-weight", "opacity", "fill-opacity", "stroke-opacity", "color", "display", "visibility"}
EDGE_STYLE = ("stroke", "stroke-dasharray", "marker-start", "marker-mid", "marker-end")
ENTITY_KINDS = {"node": "data-entity-id", "edge": "data-edge-id", "container": "data-container-id", "annotation": "data-annotation-id"}


def svg_el(tag: str, attrs: dict | None = None, text: str | None = None) -> ET.Element:
    element = ET.Element(f"{{{SVG_NS}}}{tag}", {k: str(v) for k, v in (attrs or {}).items() if v is not None})
    element.text = text
    return element


def legend_id(category: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_.-]+", category):
        return category
    return "category-" + hashlib.sha256(category.encode("utf-8")).hexdigest()[:16]



def index_svg(root: ET.Element) -> tuple[dict[str, ET.Element], dict[ET.Element, ET.Element]]:
    ids = {}
    parents = {child: parent for parent in root.iter() for child in parent}
    for element in root.iter():
        element_id = element.get("id")
        if element_id:
            if any(char.isspace() for char in element_id):
                raise ValueError(f"SVG id contains whitespace: {element_id!r}")
            if element_id in ids:
                raise ValueError(f"Duplicate SVG id {element_id!r}")
            ids[element_id] = element
    return ids, parents


def labels(element: ET.Element) -> list[ET.Element]:
    return [child for child in element.iter() if local_name(child) == "text"]


def svg_style(element: ET.Element, key: str) -> str:
    inline = dict(pair.split(":", 1) for pair in element.get("style", "").split(";") if ":" in pair)
    return next((value.strip().removesuffix("!important").strip() for name, value in inline.items() if name.strip() == key), element.get(key, ""))


def edge_shape(element: ET.Element) -> ET.Element | None:
    return next((child for child in element.iter() if local_name(child) in {"line", "path", "polyline"}), None)


def node_shape(element: ET.Element) -> ET.Element | None:
    return next((child for child in element.iter() if local_name(child) in {"rect", "ellipse", "circle", "path", "polygon"}), None)


def _multiply(left: tuple, right: tuple) -> tuple:
    a, b, c, d, e, f = left
    g, h, i, j, k, l = right
    return a*g + c*h, b*g + d*h, a*i + c*j, b*i + d*j, a*k + c*l + e, b*k + d*l + f


def _world_matrix(element: ET.Element, parents: dict) -> tuple[float, float, float, float, float, float]:
    chain = []
    while element is not None:
        if element.get("transform"):
            chain.append(element.get("transform"))
        element = parents.get(element)
    matrix = 1., 0., 0., 1., 0., 0.
    for transform in reversed(chain):
        for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", transform):
            values = [float(v) for v in re.findall(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", args)]
            if name == "matrix" and len(values) == 6:
                next_matrix = values
            elif name == "translate" and len(values) in (1, 2):
                next_matrix = 1, 0, 0, 1, values[0], values[1] if len(values) == 2 else 0
            elif name == "scale" and len(values) in (1, 2):
                next_matrix = values[0], 0, 0, values[-1], 0, 0
            else:
                raise ValueError(f"Unsupported SVG transform for structural relinking: {name}")
            matrix = _multiply(matrix, next_matrix)
    return matrix


def _point(matrix: tuple, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = matrix
    return a*x + c*y + e, b*x + d*y + f


def _inverse(matrix: tuple) -> tuple:
    a, b, c, d, e, f = matrix
    det = a*d - b*c
    if not det:
        raise ValueError("Edge has a non-invertible transform")
    return d/det, -b/det, -c/det, a/det, (c*f-d*e)/det, (b*e-a*f)/det


def node_bounds(node: ET.Element, parents: dict) -> dict:
    shape = node_shape(node)
    tag = local_name(shape) if shape is not None else ""
    if tag == "rect":
        x, y, w, h = (float(shape.get(key, 0)) for key in ("x", "y", "width", "height"))
    elif tag in {"ellipse", "circle"}:
        rx = float(shape.get("rx", shape.get("r", 0)))
        ry = float(shape.get("ry", shape.get("r", 0)))
        x, y, w, h = float(shape.get("cx", 0)) - rx, float(shape.get("cy", 0)) - ry, 2*rx, 2*ry
    else:
        raise ValueError("Automatic relinking needs rect, circle or ellipse endpoints")
    matrix = _world_matrix(shape, parents)
    corners = [_point(matrix, a, b) for a in (x, x+w) for b in (y, y+h)]
    xs, ys = zip(*corners)
    return {"x": min(xs), "y": min(ys), "width": max(xs)-min(xs), "height": max(ys)-min(ys)}


def edge_anchors(src: dict, dst: dict) -> tuple[float, float, float, float]:
    sx, sy = src["x"] + src["width"] / 2, src["y"] + src["height"] / 2
    dx, dy = dst["x"] + dst["width"] / 2, dst["y"] + dst["height"] / 2
    if abs(dx - sx) >= abs(dy - sy):
        if dx >= sx:
            return src["x"] + src["width"], sy, dst["x"], dy
        return src["x"], sy, dst["x"] + dst["width"], dy
    if dy >= sy:
        return sx, src["y"] + src["height"], dx, dst["y"]
    return sx, src["y"], dx, dst["y"] + dst["height"]


def _edge_geometry(shape: ET.Element, parents: dict) -> dict:
    attrs = {"line": ("x1", "y1", "x2", "y2"), "path": ("d",), "polyline": ("points",)}
    geometry = {key: shape.get(key) for key in attrs[local_name(shape)]}
    transform = []
    current = shape
    while current is not None:
        if current.get("transform"):
            transform.append(current.get("transform"))
        current = parents.get(current)
    return {"shape": local_name(shape), "coordinates": geometry, "transforms": transform}


def marker_signature(marker: ET.Element) -> dict:
    return {"tag": local_name(marker), "attributes": dict(marker.attrib), "children": [
        marker_signature(child) for child in marker if local_name(child)
    ]}


def semantic_snapshot(root: ET.Element) -> list[dict]:
    ids, parents = index_svg(root)
    records = []
    for kind, attr in ENTITY_KINDS.items():
        for element in ids.values():
            entity_id = element.get(attr)
            if entity_id is None:
                continue
            record = {"kind": kind, "id": entity_id, "svg_id": element.get("id"),
                      "label": norm_space(" ".join(visible_text(t) for t in labels(element)))}
            if kind == "node":
                record["category"] = element.get("data-category")
                shape = node_shape(element)
                if shape is not None:
                    record["style"] = {key: svg_style(shape, key) for key in ("fill", "stroke")}
            if kind == "edge":
                record.update(source=element.get("data-source"), target=element.get("data-target"), relation=element.get("data-relation"))
                shape = edge_shape(element)
                if shape is not None:
                    record["geometry"] = _edge_geometry(shape, parents)
                    record["style"] = {key: svg_style(shape, key) for key in EDGE_STYLE}
                    marker_ids = [value[5:-1] for key, value in record["style"].items() if key.startswith("marker") and value.startswith("url(#") and value.endswith(")")]
                    record["markers"] = {key: marker_signature(ids[key]) if key in ids else None for key in marker_ids}
            records.append(record)
    for element_id, element in ids.items():
        if element_id.startswith(("legend-cat-label-", "legend-rel-label-")):
            records.append({"kind": "legend", "id": element_id, "svg_id": element_id, "label": norm_space(visible_text(element))})
    return records


def _target(ids: dict, name: str, kind: str | None = None) -> ET.Element:
    if name in ids:
        return ids[name]
    if kind == "node":
        matches = [element for element in ids.values() if element.get("data-entity-id") == name and name is not None]
        if len(matches) == 1:
            return matches[0]
    if kind in {"node", "edge"} and f"{kind}-{name}" in ids:
        return ids[f"{kind}-{name}"]
    raise ValueError(f"SVG target not found: {name}")


def _layer(root: ET.Element, ids: dict, op: dict, default: str) -> ET.Element:
    layer_id = op.get("parent_id", default)
    if layer_id in ids:
        return ids[layer_id]
    if "parent_id" in op:
        raise ValueError(f"SVG parent not found: {layer_id}")
    layer = svg_el("g", {"id": layer_id})
    root.append(layer)
    return layer


def _edit_attrs(el: ET.Element, attrs: dict) -> None:
    for key, value in attrs.items():
        if value is None:
            el.attrib.pop(key, None)
        else:
            el.set(key, str(value))


def _set_style(el: ET.Element, attrs: dict) -> None:
    if attrs.keys() - STYLE_KEYS:
        raise ValueError(f"Unsupported SVG style attributes: {sorted(attrs.keys() - STYLE_KEYS)}")
    inline = dict(part.split(":", 1) for part in el.get("style", "").split(";") if ":" in part)
    for key in list(inline):
        if key.strip() in attrs:
            del inline[key]
    if inline:
        el.set("style", ";".join(f"{key}:{value}" for key, value in inline.items()))
    else:
        el.attrib.pop("style", None)
    _edit_attrs(el, attrs)


def _write_route(shape: ET.Element, coordinates: tuple[float, ...]) -> None:
    x1, y1, x2, y2 = (round(value, 3) for value in coordinates)
    if local_name(shape) == "line":
        _edit_attrs(shape, dict(zip(("x1", "y1", "x2", "y2"), (x1, y1, x2, y2))))
    elif local_name(shape) == "path":
        shape.set("d", f"M {x1},{y1} L {x2},{y2}")
    else:
        shape.set("points", f"{x1},{y1} {x2},{y2}")


def _connect(edge: ET.Element, op: dict, ids: dict, parents: dict, styles: dict) -> None:
    shape = edge_shape(edge)
    if shape is None:
        raise ValueError("SVG edge must contain a line, path or polyline")
    source = _target(ids, op.get("source", edge.get("data-source")), "node")
    target = _target(ids, op.get("target", edge.get("data-target")), "node")
    for key, node in (("source", source), ("target", target)):
        if not node.get("data-entity-id"):
            node.set("data-entity-id", node.get("id"))
        edge.set(f"data-{key}", node.get("data-entity-id"))
    if source is target:
        raise ValueError("Automatic SVG routing requires distinct endpoints")
    coords = edge_anchors(node_bounds(source, parents), node_bounds(target, parents))
    for name, node in (("connection-start", source), ("connection-end", target)):
        key = INKSCAPE + name
        for element in {edge, shape}:
            if key in element.attrib:
                element.set(key, f"#{node_shape(node).get('id') or node.get('id')}")
    untransform = _inverse(_world_matrix(shape, parents))
    _write_route(shape, (*_point(untransform, *coords[:2]), *_point(untransform, *coords[2:])))
    if "relation" in op:
        relation = op["relation"]
        style = styles[relation]
        edge.set("data-relation", relation)
        _set_style(shape, {"stroke": style["stroke"], "stroke-dasharray": style["dash"] or None,
                           "marker-end": style["marker_end"] or None, "marker-start": style["marker_start"] or None, "marker-mid": None})
    for label in labels(edge):
        x, y = _point(_inverse(_world_matrix(label, parents)), (coords[0]+coords[2])/2, (coords[1]+coords[3])/2 - 8)
        _edit_attrs(label, {"x": round(x, 3), "y": round(y, 3)})


def _relation_markers(relation: str, styles: dict) -> set[str]:
    return {styles[relation][key][5:-1] for key in ("marker_start", "marker_end") if styles[relation][key]}


def _move_node(node: ET.Element, destination: ET.Element, parents: dict) -> None:
    if node_shape(node) is None or local_name(destination) not in {"g", "svg", "a"}:
        raise ValueError("relink_node requires a node and a destination SVG group")
    if destination in node.iter() or node not in parents:
        raise ValueError("Cannot reparent an SVG node into itself or move the root")
    if parents[node] is destination:
        return
    relative = _multiply(_inverse(_world_matrix(destination, parents)), _world_matrix(node, parents))
    parents[node].remove(node)
    destination.append(node)
    if relative == (1, 0, 0, 1, 0, 0):
        node.attrib.pop("transform", None)
    else:
        node.set("transform", "matrix(" + " ".join(f"{value:.9g}" for value in relative) + ")")


def apply_svg_edits(source: Path, edits: dict, font_family: str, relation_styles: dict, add_defs) -> tuple[ET.Element, dict]:
    root = load_svg(source)
    changes = []
    operations = edits.get("operations", [])
    for op in operations:
        ids, parents = index_svg(root)
        kind = op["op"]
        if kind in {"add_node", "add_edge"}:
            entity_id = op["id"]
            prefix = kind.removeprefix("add_")
            svg_id = f"{prefix}-{entity_id}"
            if svg_id in ids:
                raise ValueError(f"SVG id already exists: {svg_id}")
            layer = _layer(root, ids, op, f"layer-{prefix}s")
            element = svg_el("g", {"id": svg_id, ENTITY_KINDS[prefix]: entity_id})
            layer.append(element)
            if kind == "add_node":
                x, y, w, h = (float(op.get(key, default)) for key, default in (("x", 0), ("y", 0), ("width", 160), ("height", 56)))
                if not all(map(math.isfinite, (x, y, w, h))) or min(w, h) <= 0:
                    raise ValueError("SVG node geometry must be finite with positive width and height")
                element.set("data-category", op.get("category", ""))
                element.append(svg_el("rect", {"id": f"rect-{entity_id}", "x": x, "y": y, "width": w, "height": h, "rx": 8,
                                               "fill": op.get("fill", "#e8f1fa"), "stroke": op.get("stroke", "#1d4ed8"), "stroke-width": 2}))
                element.append(svg_el("text", {"id": f"label-{entity_id}-l0", "x": x+w/2, "y": y+h/2+4,
                                               "text-anchor": "middle", "font-size": 12, "font-family": font_family}, op["label"]))
            else:
                element.append(svg_el("line", {"id": f"line-{entity_id}", "stroke-width": 2}))
                if op.get("label"):
                    element.append(svg_el("text", {"id": f"label-edge-{entity_id}", "text-anchor": "middle",
                                                   "font-size": 11, "font-family": font_family}, op["label"]))
                edge_op = {"relation": "causal", **op}
                add_defs(root, _relation_markers(edge_op["relation"], relation_styles))
                ids, parents = index_svg(root)
                _connect(element, edge_op, ids, parents, relation_styles)
            changes.append({"op": kind, "id": svg_id, "label": op.get("label")})
            continue

        name = op.get("target_id")
        if name is None and kind == "update_text" and op.get("old_text"):
            matches = [el for el in labels(root) if norm_space(visible_text(el)) == norm_space(op["old_text"])]
            if len(matches) != 1:
                raise ValueError("old_text must match exactly one SVG label")
            element = matches[0]
        else:
            element = _target(ids, name, op.get("kind") or {"remove_node": "node", "remove_edge": "edge", "relink_edge": "edge", "relink_node": "node"}.get(kind))
        target_id = element.get("id")
        change = {"op": kind, "id": target_id}
        if kind in {"update_text", "update_label"}:
            text_nodes = labels(element)
            if not text_nodes:
                raise ValueError("Label update target must contain editable SVG text")
            change["old"] = norm_space(" ".join(visible_text(text) for text in text_nodes))
            change["new"] = op["new_text"] if kind == "update_text" else op["label"]
            text = text_nodes[0]
            spans = [child for child in text if local_name(child) == "tspan"]
            if len(spans) == 1 and not (text.text or "").strip() and not (spans[0].tail or "").strip():
                for child in list(spans[0]):
                    spans[0].remove(child)
                spans[0].text = change["new"]
            else:
                for child in list(text):
                    if local_name(child) in {"tspan", "textPath", "a"}:
                        text.remove(child)
                text.text = change["new"]
            for extra in text_nodes[1:]:
                parents[extra].remove(extra)
        elif kind == "update_attr":
            attrs = op["attrs"]
            change["old"] = {key: element.get(key) for key in attrs}
            change["new"] = attrs
            _edit_attrs(element, attrs)
        elif kind == "update_style":
            change["old"] = {key: svg_style(element, key) for key in op["style"]}
            change["new"] = op["style"]
            _set_style(element, op["style"])
        elif kind == "relink_node":
            destination = _target(ids, op["parent_id"])
            change.update(old=parents[element].get("id"), new=destination.get("id"))
            _move_node(element, destination, parents)
        elif kind == "relink_edge":
            if not (op.get("source") or op.get("target") or op.get("relation")):
                raise ValueError("relink_edge requires a source, target or relation")
            if "relation" in op:
                add_defs(root, _relation_markers(op["relation"], relation_styles))
            edge_id = element.get("data-edge-id", target_id)
            element.set("data-edge-id", edge_id)
            change["old"] = {key: element.get(f"data-{key}") for key in ("source", "target", "relation")}
            _connect(element, op, ids, parents, relation_styles)
            change["new"] = {key: element.get(f"data-{key}") for key in change["old"]}
        elif kind in {"remove_element", "remove_node", "remove_edge"}:
            if kind == "remove_node" and node_shape(element) is None or kind == "remove_edge" and edge_shape(element) is None:
                raise ValueError(f"SVG target {target_id} has the wrong shape for {kind}")
            entity_id = element.get("data-entity-id", target_id)
            removed_ids = {f"#{child.get('id')}" for child in element.iter() if child.get("id")}
            references = {candidate for candidate in ids.values() if
                          entity_id in (candidate.get("data-source"), candidate.get("data-target"))}
            for candidate in root.iter():
                if removed_ids & {candidate.get(INKSCAPE + key) for key in ("connection-start", "connection-end")}:
                    while candidate in parents and parents[candidate].get("data-edge-id"):
                        candidate = parents[candidate]
                    references.add(candidate)
            references = sorted(references, key=lambda row: row.get("id", ""))
            if references and not op.get("cascade"):
                raise ValueError(f"SVG node {target_id} has connected edges; relink or remove them, or set cascade")
            for referenced in references:
                parents[referenced].remove(referenced)
            parents[element].remove(element)
            change["removed_edges"] = [edge.get("id") for edge in references]
        else:
            raise ValueError(f"Unsupported SVG edit: {kind}")
        for attr, key in (("data-source-id", "source_file"), ("data-quote", "quote")):
            value = op.get(key) or (op.get("source_ref") if key == "source_file" else None)
            if value:
                element.set(attr, value)
        changes.append(change)

    ids, _ = index_svg(root)
    entity_ids = {element.get("data-entity-id") for element in ids.values()} - {None}
    for element in ids.values():
        if element.get("data-edge-id") and not {element.get("data-source"), element.get("data-target")} <= entity_ids:
            raise ValueError(f"SVG edge {element.get('id')} has a dangling endpoint")
    return root, {"before_sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "change_count": len(changes), "changes": changes}


def geometric_direction(element: ET.Element, source: ET.Element, target: ET.Element, parents: dict) -> bool | None:
    """Determine whether the shape's endpoints are closer to the named terminals in reverse."""
    shape = edge_shape(element)
    if shape is None:
        return None
    try:
        tag = local_name(shape)
        if tag == "line":
            points = [float(shape.get(key, "0")) for key in ("x1", "y1", "x2", "y2")]
        else:
            data = shape.get("points" if tag == "polyline" else "d", "")
            if tag == "path" and not re.fullmatch(r"\s*M[-+\d.,eE\s]+[LCQS][-+\d.,eELCQS\s]+", data):
                return None
            numbers = [float(number) for number in re.findall(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", data)]
            if len(numbers) < 4 or len(numbers) % 2:
                return None
            points = numbers[:2] + numbers[-2:]
        matrix = _world_matrix(shape, parents)
        start, end = _point(matrix, *points[:2]), _point(matrix, *points[-2:])
        src, dst = node_bounds(source, parents), node_bounds(target, parents)
    except ValueError:
        return None

    def distance(point: tuple, box: dict) -> float:
        x, y = point
        return math.hypot(max(box["x"] - x, 0, x - box["x"] - box["width"]),
                          max(box["y"] - y, 0, y - box["y"] - box["height"]))

    forward = distance(start, src) + distance(end, dst)
    reverse = distance(start, dst) + distance(end, src)
    return forward <= reverse + 1.0
