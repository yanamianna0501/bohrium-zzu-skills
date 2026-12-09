#!/usr/bin/env python3
"""Build, edit, probe, and render compartment-layered biological pathway SVGs."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import os
import tempfile
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pathway_common import (  # noqa: E402
    BIO_RELATION_STYLES,
    COMPARTMENT_ORDER,
    COMPARTMENT_STYLE,
    ENTITY_STYLE,
    FOLD_CHANGE_STYLES,
    SVG_NS,
    discover_inputs,
    finite_number,
    fold_change_bucket,
    normalize_entity,
    read_json,
    write_json,
)

from pathway_contract import validate_output_contract
from pathway_evidence import check_evidence
from pathway_exports import digest, probe_environment, render_svg, svg_size_from_root
from pathway_geometry import (
    CONNECTORS, SHAPES, bounds, center, child_geometry, connector, index, inverse, local,
    move_group, numbers, parent_map, parse_svg, point, route_points, shape, world, write_route,
)
from pathway_svg_data import manifests, semantic, stamp, text_element, text_value


def _el(tag: str, attrib: dict | None = None, text: str | None = None) -> ET.Element:
    e = ET.Element(f"{{{SVG_NS}}}{tag}", {k: str(v) for k, v in (attrib or {}).items() if v is not None})
    if text is not None:
        e.text = text
    return e


def _add_bio_defs(root: ET.Element) -> None:
    defs = _el("defs")
    arrow_specs = [
        ("bio-activate", "#15803d"),
        ("bio-mod", "#0369a1"),
        ("bio-trans", "#0f766e"),
        ("bio-transc", "#1d4ed8"),
        ("bio-unknown", "#d97706"),
    ]
    for mid, col in arrow_specs:
        m = _el("marker", {"id": mid, "markerWidth": 10, "markerHeight": 7, "refX": 9, "refY": 3.5, "orient": "auto", "markerUnits": "strokeWidth"})
        m.append(_el("path", {"d": "M0,0 L9,3.5 L0,7 Z", "fill": col}))
        defs.append(m)

    m_inh = _el("marker", {"id": "bio-inhibit", "markerWidth": 10, "markerHeight": 10, "refX": 4, "refY": 5, "orient": "auto", "markerUnits": "strokeWidth"})
    m_inh.append(_el("line", {"x1": 4, "y1": 1, "x2": 4, "y2": 9, "stroke": "#b91c1c", "stroke-width": 2.6}))
    defs.append(m_inh)

    m_bind = _el("marker", {"id": "bio-bind", "markerWidth": 8, "markerHeight": 8, "refX": 4, "refY": 4, "orient": "auto", "markerUnits": "strokeWidth"})
    m_bind.append(_el("circle", {"cx": 4, "cy": 4, "r": 3, "fill": "#6d28d9"}))
    defs.append(m_bind)
    root.append(defs)


def _fold_change_color(fc: float | None, default_fill: str) -> str:
    return default_fill if fc is None else FOLD_CHANGE_STYLES[fold_change_bucket(fc)][0]


def _node(ent, font_family):
    eid = ent["id"]
    kind, comp = ent["kind"], ent["compartment"]
    style = ENTITY_STYLE[kind]
    x, y, w, h = (round(finite_number(ent[k]), 3) for k in ("x", "y", "width", "height"))
    if min(w, h) <= 0:
        raise ValueError(f"Nonpositive node dimensions: {eid}")
    fc = ent.get("fold_change")
    fill = ent.get("fill") or _fold_change_color(finite_number(fc) if fc is not None else None, style["fill"])
    group = _el("g", {"id": f"entity-{eid}", "data-entity-id": eid, "data-kind": kind,
                      "data-compartment": comp})
    stamp(group, ent)
    group.append(_el("rect", {"id": f"rect-{eid}", "x": x, "y": y, "width": w, "height": h,
                              "rx": style["rx"], "fill": fill, "stroke": ent.get("stroke") or style["stroke"],
                              "stroke-width": 2}))
    group.append(_el("text", {"id": f"label-{eid}", "x": x+w/2, "y": y+h/2+4, "text-anchor": "middle",
                              "font-size": 12, "fill": "#0f172a", "font-family": font_family,
                              "font-style": "italic" if style["italic"] else None}, str(ent.get("label") or eid)))
    if fc is not None:
        _node_quantity(group, "fc", f"FC={fc}", font_family)
    if ent.get("quantitative_label") is not None:
        _node_quantity(group, "quant", ent["quantitative_label"], font_family)
    return group


def _node_quantity(group, prefix, value, font_family):
    key = group.get("data-entity-id")
    element = text_element(group, f"data-{prefix}-id", f"{prefix}-{key}")
    if prefix == "fc":
        element = text_element(group, "data-fold-change-id", f"fc-{key}")
    if element is None:
        rect = child_geometry(group, SHAPES)
        x, _, right, bottom = shape(rect)
        if rect not in list(group) or rect.get("transform"):
            raise ValueError("New quantitative label needs a label target on transformed geometry")
        attrs = {"id": f"{prefix}-{key}", "x": (x+right)/2,
                 "y": bottom+(25 if prefix == "quant" and group.get("data-fold-change") else 13),
                 "text-anchor": "middle", "font-size": 9.5, "fill": "#475569", "font-family": font_family}
        element = _el("text", attrs)
        group.append(element)
    element.text = str(value)
    for child in list(element):
        element.remove(child)


def _apply_relation(line, relation):
    style = BIO_RELATION_STYLES[relation]
    overrides = {"stroke": style["stroke"], "stroke-dasharray": style["dash"],
                 "marker-end": style["marker_end"], "marker-start": style["marker_start"], "marker-mid": ""}
    kept = [d.strip() for d in line.get("style", "").split(";")
            if d.strip() and d.partition(":")[0].strip() not in overrides]
    if kept:
        line.set("style", "; ".join(kept))
    else:
        line.attrib.pop("style", None)
    for attr, val in overrides.items():
        if val:
            line.set(attr, val)
        else:
            line.attrib.pop(attr, None)


def _compartment(comp, box, font_family):
    x, y, w, h = box
    style = COMPARTMENT_STYLE[comp]
    group = _el("g", {"id": f"compartment-{comp}", "data-compartment": comp})
    group.append(_el("rect", {"id": f"rect-comp-{comp}", "x": x, "y": y, "width": w, "height": h,
                              "rx": 8, "fill": style["fill"], "stroke": style["stroke"], "stroke-width": 1.6,
                              "stroke-dasharray": "6,3" if comp != "plasma_membrane" else None}))
    group.append(_el("text", {"id": f"label-comp-{comp}", "x": x+12, "y": y+18, "font-size": 11,
                              "font-weight": "bold", "fill": "#334155", "font-family": font_family}, style["label"]))
    return group


def _unique_rows(rows, name):
    seen = set()
    for row in rows:
        key = row.get("id")
        if not isinstance(key, str) or not key.strip() or key in seen:
            raise ValueError(f"Missing or duplicate {name} id: {key!r}")
        seen.add(key)


def build_pathway_svg(spec: dict, font_family: str) -> tuple[ET.Element, dict]:
    entities = [normalize_entity(e)[0] for e in spec.get("entities", [])]
    edges = [dict(e, id=e.get("id") or f"bio-e{idx + 1}") for idx, e in enumerate(spec.get("edges", []))]
    _unique_rows(entities, "entity")
    _unique_rows(edges, "edge")

    by_comp: dict[str, list[dict]] = defaultdict(list)
    for ent in entities:
        by_comp[ent["compartment"]].append(ent)

    present_comps = [c for c in COMPARTMENT_ORDER if c in by_comp]
    if not present_comps:
        present_comps = ["unspecified"]

    max_per_row = max((len(by_comp[c]) for c in present_comps), default=1)
    canvas_w = max(int(spec.get("width", 1080)), 220 + max_per_row * 210 + 220)
    comp_x, comp_w = 36.0, float(canvas_w - 270)
    cur_y = 84.0
    comp_boxes: dict[str, dict] = {}
    placed: dict[str, dict] = {}

    for comp in present_comps:
        row_ents = by_comp[comp]
        band_h = max(84.0 if comp == "plasma_membrane" else 112.0,
                     max((finite_number(e.get("height", 52))+58 for e in row_ents), default=0))
        comp_boxes[comp] = {"x": comp_x, "y": cur_y, "width": comp_w, "height": band_h}
        step_x = comp_w / max(1, len(row_ents) + 1)
        for idx, ent in enumerate(row_ents):
            nw, nh = float(ent.get("width", 164)), float(ent.get("height", 52))
            nx = float(ent["x"]) if "x" in ent else (comp_x + (idx + 1) * step_x - nw / 2.0)
            ny = float(ent["y"]) if "y" in ent else (cur_y + (band_h - nh) / 2.0 + 8.0)
            placed[ent["id"]] = {**ent, "x": nx, "y": ny, "width": nw, "height": nh}
        cur_y += band_h + 18.0

    canvas_h = max(int(spec.get("height", 0)), int(cur_y + 70), 460)
    root = _el("svg", {"width": canvas_w, "height": canvas_h, "viewBox": f"0 0 {canvas_w} {canvas_h}"})
    _add_bio_defs(root)

    # Background + Title
    g_bg = _el("g", {"id": "layer-background"})
    g_bg.append(_el("rect", {"x": 0, "y": 0, "width": canvas_w, "height": canvas_h, "fill": "#ffffff"}))
    g_bg.append(_el("text", {"id": "pathway-title", "x": 36, "y": 36, "font-size": 18, "font-weight": "bold", "fill": "#0f172a", "font-family": font_family}, spec.get("title") or "Biological Mechanism & Pathway"))
    if spec.get("subtitle"):
        g_bg.append(_el("text", {"id": "pathway-subtitle", "x": 36, "y": 58, "font-size": 12, "fill": "#475569", "font-family": font_family}, str(spec["subtitle"])))
    root.append(g_bg)

    # Compartments
    g_comp = _el("g", {"id": "layer-compartments"})
    for comp, cb in comp_boxes.items():
        g_comp.append(_compartment(comp, tuple(cb[k] for k in ("x", "y", "width", "height")), font_family))
    root.append(g_comp)

    g_edges = _el("g", {"id": "layer-edges"})
    g_nodes = _el("g", {"id": "layer-entities"})
    root.extend((g_edges, g_nodes))
    used_kinds = {}
    used_rels = []
    node_shapes = {}
    for ent in placed.values():
        node = _node(ent, font_family)
        g_nodes.append(node)
        node_shapes[ent["id"]] = child_geometry(node, SHAPES)
        style = ENTITY_STYLE[ent["kind"]]
        used_kinds[ent["kind"]] = (style["fill"], style["stroke"])
    parents = parent_map(root)
    for edge in edges:
        eid = edge["id"]
        s_id, t_id = edge.get("source"), edge.get("target")
        if s_id not in placed or t_id not in placed:
            raise ValueError(f"Edge {eid} refers to a missing endpoint")
        relation = edge.get("relation")
        if not isinstance(relation, str) or relation not in BIO_RELATION_STYLES:
            relation = "unknown"
        if relation not in used_rels:
            used_rels.append(relation)
        group = _el("g", {"id": f"edge-{eid}", "data-edge-id": eid, "data-relation": relation,
                          "data-source": s_id, "data-target": t_id})
        stamp(group, edge)
        route = route_points(node_shapes[s_id], node_shapes[t_id], parents)
        tag = "line" if len(route) == 2 else "polyline"
        line = _el(tag, {"id": f"line-{eid}", "stroke-width": 2.6 if edge.get("confidence", "high") == "high" else 1.6,
                         "fill": "none"})
        _apply_relation(line, relation)
        group.append(line)
        g_edges.append(group)
        parents[group], parents[line] = g_edges, group
        write_route(line, parents, route)
        parts = [str(edge[k]) for k in ("modification", "label", "quantitative_label") if edge.get(k)]
        if edge.get("fold_change") is not None:
            parts.append(f"FC={edge['fold_change']}")
        if relation == "unknown" and not any("?" in part for part in parts):
            parts.insert(0, "?")
        if parts:
            (x1, y1), (x2, y2) = route[:2]
            offset = -11 if x2 < x1 and abs(x2-x1) > abs(y2-y1) else 10
            group.append(_el("text", {"id": f"label-edge-{eid}", "x": (x1+x2)/2+offset,
                                      "y": (y1+y2)/2-4, "font-size": 10.5, "font-weight": "bold",
                                      "fill": BIO_RELATION_STYLES[relation]["stroke"], "font-family": font_family},
                             " ".join(parts)))

    # Legend synced to kinds + bio relations + quant scale
    has_fc = any(e.get("fold_change") is not None for e in placed.values())
    legend = _legend(canvas_w - 210, 84, used_kinds, used_rels, has_fc, font_family)
    if 84 + float(legend[0].get("height")) + 20 > canvas_h:
        canvas_h = int(104 + float(legend[0].get("height")))
        root.set("height", str(canvas_h))
        root.set("viewBox", f"0 0 {canvas_w} {canvas_h}")
        g_bg[0].set("height", str(canvas_h))
    root.append(legend)
    index(root)
    return root, {"compartments": present_comps, "entities": len(placed), "edges": len(edges), "relations": used_rels}


def _legend(lx, ly, used_kinds, used_rels, has_fc, font_family):
    g_leg = _el("g", {"id": "layer-legend"})
    lh = max(72, 36 + (len(used_kinds) + len(used_rels) + (3 if has_fc else 0)) * 23)
    g_leg.append(_el("rect", {"id": "legend-box", "x": round(lx, 1), "y": round(ly, 1), "width": 190, "height": lh, "rx": 6, "fill": "#f8fafc", "stroke": "#cbd5e1", "stroke-width": 1.2}))
    g_leg.append(_el("text", {"id": "legend-title", "x": round(lx + 12, 1), "y": round(ly + 20, 1), "font-size": 12, "font-weight": "bold", "fill": "#0f172a", "font-family": font_family}, "Pathway Legend"))
    cy = ly + 40.0
    for kind, (fc, sc) in used_kinds.items():
        g_leg.append(_el("rect", {"id": f"legend-kind-{kind}", "x": round(lx + 12, 1), "y": round(cy - 10, 1), "width": 18, "height": 12, "rx": 3, "fill": fc, "stroke": sc, "stroke-width": 1.5}))
        g_leg.append(_el("text", {"id": f"legend-kind-lbl-{kind}", "x": round(lx + 38, 1), "y": round(cy, 1), "font-size": 11, "fill": "#1e293b", "font-family": font_family}, kind))
        cy += 23.0
    for rel in used_rels:
        st = BIO_RELATION_STYLES[rel]
        la = {"id": f"legend-rel-{rel}", "x1": round(lx + 10, 1), "y1": round(cy - 4, 1), "x2": round(lx + 32, 1), "y2": round(cy - 4, 1), "stroke": st["stroke"], "stroke-width": 2.0, "marker-end": st["marker_end"]}
        line = _el("line", la)
        _apply_relation(line, rel)
        g_leg.append(line)
        g_leg.append(_el("text", {"id": f"legend-rel-lbl-{rel}", "x": round(lx + 38, 1), "y": round(cy, 1), "font-size": 11, "fill": "#1e293b", "font-family": font_family}, st["desc"]))
        cy += 23.0
    if has_fc:
        for tag, (col, lbl) in FOLD_CHANGE_STYLES.items():
            g_leg.append(_el("rect", {"id": f"legend-fc-{tag}", "x": round(lx + 12, 1), "y": round(cy - 10, 1), "width": 18, "height": 12, "rx": 2, "fill": col, "stroke": "#64748b", "stroke-width": 1.0}))
            g_leg.append(_el("text", {"id": f"legend-fc-lbl-{tag}", "x": round(lx + 38, 1), "y": round(cy, 1), "font-size": 10.5, "fill": "#1e293b", "font-family": font_family}, lbl))
            cy += 23.0
    return g_leg


def _set_text(el, value):
    el.text = str(value)
    for child in list(el):
        el.remove(child)


def _layer(root, key):
    return next((el for el in root.iter() if el.get("id") == f"layer-{key}"
                 or el.get("data-pathway-layer") == key), None)


def _ensure_unspecified_band(root, compartments, name, font):
    if name != "unspecified" or name in compartments:
        return
    layer = _layer(root, "compartments")
    if layer is None:
        layer = _el("g", {"id": "layer-compartments"})
        first_foreground = next((el for el in root if el.get("data-pathway-layer") in {"edges", "entities"}
                                 or el.get("id") in {"layer-edges", "layer-entities"}), None)
        root.insert(list(root).index(first_foreground) if first_foreground is not None else 0, layer)
    page_width, page_height = svg_size_from_root(root)
    vb = numbers(root.get("viewBox", "")) or [0, 0, page_width, page_height]
    x, y, w, h = vb
    box = _compartment("unspecified", (x+16, y+h+16, w-32, 112), font)
    m = inverse(world(layer, parent_map(root)))
    box.set("transform", "matrix(" + " ".join(f"{v:.10g}" for v in m) + ")")
    layer.append(box)
    compartments[name] = box
    root.set("viewBox", f"{x} {y} {w} {h+144}")
    scale = page_height/h
    root.set("height", str(page_height+144*scale))


def _layout_slot(compartments, comp, root, nodes, w, h):
    parents = parent_map(root)
    if comp not in compartments:
        raise ValueError(f"SVG needs an annotated destination compartment: {comp}")
    band = bounds(child_geometry(compartments[comp], SHAPES), parents)
    occupied = [bounds(child_geometry(node, SHAPES), parents) for node in nodes]
    x = band[0] + 16
    y = (band[1] + band[3] - h) / 2 + 8
    for box in sorted(occupied):
        if box[0] < x+w+12 and box[2]+12 > x and box[1] < y+h+8 and box[3]+8 > y:
            x = box[2]+16
    if w+32 > band[2]-band[0] or h+28 > band[3]-band[1] or x+w+12 > band[2]:
        raise ValueError(f"No free place for node in {comp}; supply explicit coordinates")
    return x, y


def _reroute(root, edges, nodes, moved):
    parents = parent_map(root)
    for key, group in edges.items():
        src, dst = group.get("data-source"), group.get("data-target")
        if moved not in (src, dst):
            continue
        line = child_geometry(group, CONNECTORS)
        old = connector(line, parents)
        old_mid = center((*old[0][0], *old[-1][-1]))
        route = route_points(child_geometry(nodes[src], SHAPES), child_geometry(nodes[dst], SHAPES), parents)
        write_route(line, parents, route)
        label = text_element(group, "data-label-id", f"label-edge-{key}")
        if label is not None:
            new_mid = center((*route[0], *route[-1]))
            m = inverse(world(label, parents))
            a, b = point(m, old_mid), point(m, new_mid)
            label.set("x", str(finite_number(label.get("x", 0)) + b[0] - a[0]))
            label.set("y", str(finite_number(label.get("y", 0)) + b[1] - a[1]))


def _update_node(group, row, changes):
    key = row["id"]
    allowed = {"kind", "compartment", "label", "source_file", "source_ref", "quote", "page"}
    if set(changes) - allowed:
        raise ValueError(f"Unsupported node fields: {sorted(set(changes)-allowed)}")
    group.set("data-kind", row["kind"])
    group.set("data-compartment", row["compartment"])
    if "kind" in changes or "label" in changes:
        label = text_element(group, "data-label-id", f"label-{key}", primary=True)
        if label is None:
            raise ValueError(f"Node {key} has no editable label")
        if "label" in changes:
            _set_text(label, row["label"])
        if "kind" in changes:
            style = ENTITY_STYLE[row["kind"]]
            if style["italic"]:
                label.set("font-style", "italic")
            else:
                label.attrib.pop("font-style", None)
            el = child_geometry(group, SHAPES)
            fill = _fold_change_color(row.get("fold_change"), style["fill"])
            el.attrib.update(fill=fill, stroke=style["stroke"])
    stamp(group, row)


def _edit_quantity(group, key, row, operation, font):
    is_node = group.get("data-entity-id") is not None
    field = operation.get("field", "quantitative_label")
    if field not in {"fold_change", "quantitative_label"}:
        raise ValueError(f"Unsupported quantitative field: {field}")
    value = operation["value"]
    if field == "fold_change" and value is not None:
        value = finite_number(value)
    if field == "quantitative_label" and value is not None and not isinstance(value, str):
        raise ValueError("Expected quantitative_label text or null")
    old = row.get(field)
    row[field] = value
    stamp(group, row)
    if is_node:
        prefix, attr_id = ("fc", "data-fold-change-id") if field == "fold_change" else ("quant", "data-quant-id")
        existing = text_element(group, attr_id, f"{prefix}-{key}")
        if value is None and existing is not None:
            parent_map(group)[existing].remove(existing)
        elif value is not None:
            _node_quantity(group, prefix, f"FC={value}" if prefix == "fc" else value, font)
        if field == "fold_change":
            geometry = child_geometry(group, SHAPES)
            geometry.set("fill", _fold_change_color(value, ENTITY_STYLE[row["kind"]]["fill"]))
        return

    label = text_element(group, "data-label-id", f"label-edge-{key}")
    if field == "fold_change":
        old = f"FC={old}" if old is not None else None
        value = f"FC={value}" if value is not None else None
    old_text = text_value(label) or ""
    if old:
        old_text = old_text.replace(old, "", 1).strip()
    new_text = " ".join(filter(None, (old_text, value)))
    if label is None:
        line = child_geometry(group, CONNECTORS)
        segments = connector(line, parent_map(group))
        x, y = center((*segments[0][0], *segments[-1][-1]))
        label = _el("text", {"id": f"label-edge-{key}", "x": x+8, "y": y-4,
                             "font-family": font, "font-size": 10.5})
        group.append(label)
    _set_text(label, new_text)


def _ensure_marker(root, relation):
    current = index(root)
    style = BIO_RELATION_STYLES[relation]
    marker_id = style["marker_end"][5:-1]
    if marker_id in current:
        return
    scratch = _el("svg")
    _add_bio_defs(scratch)
    marker = index(scratch)[marker_id]
    defs = next((el for el in root if local(el) == "defs"), None)
    if defs is None:
        defs = _el("defs")
        root.insert(0, defs)
    defs.append(marker)


def _sync_legend(root, font):
    nodes, edges = manifests(root)
    layer = _layer(root, "legend")
    if layer is None:
        return
    legend_box = index(root).get("legend-box")
    if legend_box is None or legend_box not in list(layer):
        return
    kinds = {row["kind"]: (ENTITY_STYLE[row["kind"]]["fill"], ENTITY_STYLE[row["kind"]]["stroke"])
             for row in nodes.values() if row["kind"] in ENTITY_STYLE}
    relations = list(dict.fromkeys(row["relation"] for row in edges.values()))
    has_fc = any("fold_change" in row for row in nodes.values())
    generated = _legend(float(legend_box.get("x")), float(legend_box.get("y")), kinds, relations, has_fc, font)
    ids = index(root)
    old_bottom = float(legend_box.get("y")) + float(legend_box.get("height"))
    existing_text = [float(el.get("y")) for el in layer if local(el) == "text" and el.get("y")]
    extra_offset = max(existing_text, default=float(legend_box.get("y"))+17) + 23
    new_rows = {}
    for el in list(generated)[2:]:
        eid = el.get("id")
        if eid in ids:
            continue
        key = eid.replace("-lbl-", "-")
        if key not in new_rows:
            new_rows[key] = extra_offset
            extra_offset += 23
        y = new_rows[key]
        if local(el) == "rect":
            el.set("y", str(y-10))
        elif local(el) == "line":
            el.set("y1", str(y-4))
            el.set("y2", str(y-4))
        else:
            el.set("y", str(y))
        layer.append(el)
    if new_rows and old_bottom < max(new_rows.values())+13:
        legend_box.set("height", str(max(new_rows.values())+13-float(legend_box.get("y"))))


def _changes_snapshot(root):
    parents = parent_map(root)
    return {key: {"tag": el.tag, "attributes": dict(el.attrib), "text": el.text,
                  "parent": parents[el].get("id") if el in parents else None}
            for key, el in index(root).items()}


def edit_pathway_svg(root, operations, font):
    before = _changes_snapshot(root)
    layers = {el.get("id"): ET.tostring(el) for el in root if el.get("id")}
    uncertainties = []
    for operation in operations:
        entities, edges, comps = semantic(root)
        node_rows, edge_rows = manifests(root)
        op = operation["op"]
        key = operation.get("id", operation.get("target_id"))
        parents = parent_map(root)
        if op in {"update_text", "update_attr"}:
            element = index(root).get(key)
            if element is None:
                raise ValueError(f"Edit target missing: {key}")
            if op == "update_text":
                if local(element) != "text":
                    raise ValueError(f"{key} is not editable text")
                _set_text(element, operation["new_text"])
            else:
                if "id" in operation["attrs"]:
                    raise ValueError("Use stable SVG IDs for surgical edits")
                element.attrib.update({attr: str(value) for attr, value in operation["attrs"].items()})
            continue
        if op == "add_node":
            node = operation["node"]
            key = node["id"]
            _unique_rows([node], "entity")
            if key in entities:
                raise ValueError(f"Entity already exists: {key}")
            node, flags = normalize_entity(node)
            uncertainties.extend(flags)
            layer = _layer(root, "entities")
            if layer is None:
                raise ValueError("Missing editable entities layer")
            w, h = finite_number(node.get("width", 164)), finite_number(node.get("height", 52))
            _ensure_unspecified_band(root, comps, node["compartment"], font)
            parents = parent_map(root)
            if "x" in node and "y" in node:
                x, y = node["x"], node["y"]
            else:
                x, y = _layout_slot(comps, node["compartment"], root, entities.values(), w, h)
                x, y = point(inverse(world(layer, parents)), (x, y))
            layer.append(_node({**node, "x": x, "y": y, "width": w, "height": h}, font))
            continue
        if op == "remove_node":
            group = entities[key]
            for edge in edges.values():
                if key in (edge.get("data-source"), edge.get("data-target")):
                    parents[edge].remove(edge)
            parents[group].remove(group)
            continue

        edge_edit = op == "flip_edge_polarity" or op == "edit_quantitative_label" and operation.get("target") == "edge"
        row = dict((edge_rows if edge_edit else node_rows)[key])
        group = (edges if edge_edit else entities)[key]
        evidence = operation.get("evidence", {})
        if set(evidence) - {"source_file", "source_ref", "quote", "page"}:
            raise ValueError("Unsupported evidence field")
        if "source_ref" in evidence and "source_file" not in evidence:
            row.pop("source_file", None)
        if "source_file" in evidence and "source_ref" not in evidence:
            row.pop("source_ref", None)
        row.update(evidence)
        if op in {"update_node", "move_compartment"}:
            changes = dict(operation.get("fields", {}))
            if op == "move_compartment":
                changes["compartment"] = operation["compartment"]
            row.update(changes)
            row, flags = normalize_entity(row)
            uncertainties.extend(flags)
            if row["compartment"] != node_rows[key]["compartment"] or "x" in operation or "y" in operation:
                _ensure_unspecified_band(root, comps, row["compartment"], font)
                parents = parent_map(root)
                rect = child_geometry(group, SHAPES)
                x0, y0, right, bottom = bounds(rect, parents)
                if "x" in operation and "y" in operation:
                    x, y = (finite_number(operation[k]) for k in ("x", "y"))
                else:
                    x, y = _layout_slot(comps, row["compartment"], root,
                                        [n for n in entities.values() if n is not group], right-x0, bottom-y0)
                move_group(group, parents, x-x0, y-y0)
                _reroute(root, edges, entities, key)
            _update_node(group, row, changes)
        elif op == "flip_edge_polarity":
            original = row["relation"]
            if original not in {"activation", "inhibition"}:
                raise ValueError(f"Cannot flip polarity of {original}")
            relation = "inhibition" if original == "activation" else "activation"
            group.set("data-relation", relation)
            stamp(group, row)
            _ensure_marker(root, relation)
            _apply_relation(child_geometry(group, CONNECTORS), relation)
            existing = text_element(group, "data-label-id", f"label-edge-{key}")
            if existing is not None:
                if row.get("quantitative_label") and "new_text" not in operation:
                    raise ValueError("Provide new_text for an edge label with a quantitative annotation")
                _set_text(existing, operation.get("new_text", "inhibits" if relation == "inhibition" else "activates"))
                existing.set("fill", BIO_RELATION_STYLES[relation]["stroke"])
        elif op == "edit_quantitative_label":
            _edit_quantity(group, key, row, operation, font)
        else:
            raise ValueError(f"Unknown edit operation: {op}")

    if any(op["op"] in {"add_node", "update_node", "flip_edge_polarity", "edit_quantitative_label"} for op in operations):
        _sync_legend(root, font)
    after = _changes_snapshot(root)
    changes = [{"id": key, "old": before.get(key), "new": after.get(key)}
               for key in sorted(before.keys() | after.keys()) if before.get(key) != after.get(key)]
    untouched = [el.get("id") for el in root if el.get("id") in layers
                 and ET.tostring(el) == layers[el.get("id")]]
    return {"change_count": len(changes), "changes": changes, "untouched_layers": untouched}, uncertainties


def cmd_probe(args: argparse.Namespace) -> int:
    info = discover_inputs(args.input_dir)
    env = probe_environment(args.input_dir, args.resources)
    if args.probe_out:
        write_json(args.probe_out, {"inputs": info, "environment": env})
    case = info["case"]
    status = "indeterminate" if info["case_error"] else "partial"
    reasons = [info["case_error"]] if info["case_error"] else ["Initial biological pathway probe checkpoint saved."]
    ckpt = {
        "case_id": case.get("case_id") if case else None,
        "output_contract": case.get("output_contract") if case else None,
        "editable_sources": [],
        "exports": {},
        "entity_manifest": [],
        "edge_manifest": [],
        "uncertainties": [],
        "environment_probe": env,
        "run_status": {"status": status, "reasons": reasons, "handover": "Author pathway_spec.json and run build + audit."},
    }
    write_json(args.output, ckpt)
    print(json.dumps({"status": status, "case_id": ckpt["case_id"]}, ensure_ascii=False))
    return 0


def cmd_build_or_edit(args: argparse.Namespace) -> int:
    info = discover_inputs(args.input_dir)
    env = probe_environment(args.input_dir, args.resources)
    case = info["case"]
    font_family = env["recommended_font_family"]
    edit_diff = None

    if args.mode == "build":
        spec = read_json(args.spec)
        root, summary = build_pathway_svg(spec, font_family)
        uncertainties = list(spec.get("uncertainties", []))
        for row in spec.get("entities", []):
            uncertainties.extend(normalize_entity(row)[1])
        contract_fields = spec.get("contract_fields", {})
    else:
        before_hash = digest(args.source_svg)
        root = parse_svg(args.source_svg)
        edits = read_json(args.edits)
        edit_diff, edit_flags = edit_pathway_svg(root, edits.get("operations", []), font_family)
        edit_diff["before_sha256"] = before_hash
        uncertainties = list(edits.get("uncertainties", [])) + edit_flags
        contract_fields = edits.get("contract_fields", {})
        summary = {"mode": "edit"}

    entities, edges = manifests(root)
    for row in entities.values():
        uncertainties.extend(normalize_entity(row)[1])
    final_flags = {}
    for item in uncertainties:
        key, field = item.get("id"), item.get("field")
        if key and key not in entities and key not in edges:
            continue
        if item.get("code", "").startswith("unspecified_") and field and entities.get(key, {}).get(field) != "unspecified":
            continue
        flag_key = (key, field, item.get("reason"))
        if flag_key not in final_flags or "input_value" in item:
            final_flags[flag_key] = item
    uncertainties = list(final_flags.values())
    for row in edges.values():
        if row["relation"] == "unknown":
            uncertainties.append({"id": row["id"], "code": "unspecified_relation",
                                  "reason": "Uncertain interaction direction/mechanism marked with dashed ?."})

    out_dir = args.out_dir or args.svg.parent
    if not 1 <= args.dpi <= 2400:
        raise ValueError("DPI must be between 1 and 2400")
    args.svg.parent.mkdir(parents=True, exist_ok=True)
    if args.mode == "build":
        ET.indent(root, space="  ")
    with tempfile.NamedTemporaryFile(dir=args.svg.parent, prefix=".pathway-", delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            temp.write(ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n")
            temp.close()
            os.replace(temp_path, args.svg)
        finally:
            temp_path.unlink(missing_ok=True)
    if edit_diff is not None:
        edit_diff["after_sha256"] = digest(args.svg)
    render_rep = {"svg": str(args.svg), "png": None, "pdf": None, "backends_used": [], "errors": [],
                  "source_sha256": digest(args.svg), "dpi": args.dpi}
    if args.render:
        render_rep = render_svg(args.svg, png_path=out_dir / f"{args.svg.stem}.png",
                                pdf_path=out_dir / f"{args.svg.stem}.pdf", dpi=args.dpi, env=env)

    evidence_issues = []
    source_locations = check_evidence(args.input_dir, entities, edges, evidence_issues)
    reasons = []
    if evidence_issues:
        reasons.append(f"{len(evidence_issues)} source evidence checks require review.")
    if not args.render:
        reasons.append("PNG/PDF previews were not requested.")
    elif not render_rep["png"] or not render_rep["pdf"]:
        reasons.extend(render_rep["errors"])
    if uncertainties:
        reasons.append(f"Uncertainties recorded: {len(uncertainties)}.")
    status = "partial" if reasons else "success"
    if info["case_error"]:
        reasons.insert(0, info["case_error"])
        status = "indeterminate"

    res_path = args.result or (out_dir / "result.json")
    rel_svg = os.path.relpath(args.svg.resolve(), res_path.parent.resolve())
    exports = {"svg": rel_svg}
    for k in ("png", "pdf"):
        if render_rep.get(k):
            p = Path(render_rep[k])
            exports[k] = os.path.relpath(p.resolve(), res_path.parent.resolve())

    payload: dict = {"case_id": case.get("case_id") if case else None, "output_contract": case.get("output_contract") if case else None}
    for k, v in contract_fields.items():
        if k not in {"case_id", "output_contract"}:
            payload[k] = v
    payload.update({
        "editable_sources": [rel_svg],
        "exports": exports,
        "render_report": render_rep,
        "layout_summary": summary,
        "edit_diff": edit_diff,
        "entity_manifest": list(entities.values()),
        "edge_manifest": list(edges.values()),
        "uncertainties": uncertainties,
        "source_evidence": source_locations,
        "source_evidence_issues": evidence_issues,
        "environment_probe": env,
        "run_status": {"status": status, "reasons": reasons, "handover": None if status == "success" else "Check uncertainties or render_report."},
    })
    contract_issues = validate_output_contract(payload, case, res_path.parent)
    if contract_issues:
        payload["contract_issues"] = contract_issues
        if status != "indeterminate":
            status = "partial"
        payload["run_status"].update(status=status, reasons=reasons + ["Output contract has unresolved fields or files."])
    write_json(res_path, payload)
    print(json.dumps({"status": status, "exports": exports}, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Build or edit compartment-layered biological pathway SVGs.")
    sub = parser.add_subparsers(dest="mode", required=True)
    pp = sub.add_parser("probe")
    pp.add_argument("--input-dir", required=True, type=Path)
    pp.add_argument("--resources", type=Path)
    pp.add_argument("--output", required=True, type=Path)
    pp.add_argument("--probe-out", type=Path)

    for m in ("build", "edit"):
        pm = sub.add_parser(m)
        pm.add_argument("--input-dir", required=True, type=Path)
        if m == "build":
            pm.add_argument("--spec", required=True, type=Path)
        else:
            pm.add_argument("--source-svg", required=True, type=Path)
            pm.add_argument("--edits", required=True, type=Path)
        pm.add_argument("--resources", type=Path)
        pm.add_argument("--svg", required=True, type=Path)
        pm.add_argument("--render", action="store_true")
        pm.add_argument("--dpi", type=int, default=300)
        pm.add_argument("--out-dir", type=Path)
        pm.add_argument("--result", type=Path)

    args = parser.parse_args()
    try:
        return cmd_probe(args) if args.mode == "probe" else cmd_build_or_edit(args)
    except (ValueError, TypeError, KeyError, OSError, ET.ParseError) as exc:
        print(f"pathway_builder: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
