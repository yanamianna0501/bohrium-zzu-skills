#!/usr/bin/env python3
"""Build, surgically edit, probe, and render editable scientific schematic SVGs."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import os
import sys
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from svg_schematic_common import (  # noqa: E402
    discover_inputs,
    read_json,
    validate_output_contract,
    write_json,
)

from drawio_schematic import apply_drawio_edits
from schematic_exports import command, journal_profile, probe_environment, render_svg, sha256, svg_dimensions
from schematic_svg_edit import apply_svg_edits as edit_svg_tree, edge_anchors as _edge_anchors, index_svg, legend_id, semantic_snapshot, svg_el as _svg_el
from svg_schematic_common import load_svg, norm_space


DEFAULT_PALETTE = [
    ("#e8f1fa", "#1d4ed8"),
    ("#ecfdf5", "#047857"),
    ("#fef3c7", "#b45309"),
    ("#fce7f3", "#be185d"),
    ("#ede9fe", "#6d28d9"),
    ("#f1f5f9", "#334155"),
]

RELATION_STYLES = {
    "causal": {"stroke": "#1e3a8a", "dash": "", "marker_end": "url(#arrow-causal)", "marker_start": "", "desc": "Causal / Activation"},
    "activation": {"stroke": "#047857", "dash": "", "marker_end": "url(#arrow-activate)", "marker_start": "", "desc": "Activation"},
    "inhibition": {"stroke": "#b91c1c", "dash": "", "marker_end": "url(#arrow-inhibit)", "marker_start": "", "desc": "Inhibition"},
    "sequential": {"stroke": "#334155", "dash": "", "marker_end": "url(#arrow-causal)", "marker_start": "", "desc": "Sequential Step"},
    "bidirectional": {"stroke": "#0f766e", "dash": "", "marker_end": "url(#arrow-bidir-end)", "marker_start": "url(#arrow-bidir-start)", "desc": "Bidirectional"},
    "binding": {"stroke": "#6d28d9", "dash": "", "marker_end": "url(#marker-bind)", "marker_start": "url(#marker-bind)", "desc": "Binding / Complex"},
    "parallel": {"stroke": "#475569", "dash": "6,3", "marker_end": "", "marker_start": "", "desc": "Parallel / Association"},
    "containment": {"stroke": "#64748b", "dash": "4,3", "marker_end": "", "marker_start": "", "desc": "Containment / Hierarchy"},
    "uncertain": {"stroke": "#d97706", "dash": "5,4", "marker_end": "url(#arrow-uncertain)", "marker_start": "", "desc": "Uncertain / Pending"},
}


def _add_defs(root: ET.Element, marker_ids: set[str] | None = None) -> None:
    defs = _svg_el("defs")
    markers = [
        ("arrow-causal", "#1e3a8a", "M0,0 L9,3.5 L0,7 Z", 9, 3.5, 10, 7),
        ("arrow-activate", "#047857", "M0,0 L9,3.5 L0,7 Z", 9, 3.5, 10, 7),
        ("arrow-uncertain", "#d97706", "M0,0 L9,3.5 L0,7 Z", 9, 3.5, 10, 7),
        ("arrow-bidir-end", "#0f766e", "M0,0 L9,3.5 L0,7 Z", 9, 3.5, 10, 7),
    ]
    for mid, color, path_d, refx, refy, mw, mh in markers:
        m = _svg_el("marker", {"id": mid, "markerWidth": mw, "markerHeight": mh, "refX": refx, "refY": refy, "orient": "auto", "markerUnits": "strokeWidth"})
        m.append(_svg_el("path", {"d": path_d, "fill": color}))
        defs.append(m)

    m_start = _svg_el("marker", {"id": "arrow-bidir-start", "markerWidth": 10, "markerHeight": 7, "refX": 1, "refY": 3.5, "orient": "auto", "markerUnits": "strokeWidth"})
    m_start.append(_svg_el("path", {"d": "M9,0 L0,3.5 L9,7 Z", "fill": "#0f766e"}))
    defs.append(m_start)

    m_inh = _svg_el("marker", {"id": "arrow-inhibit", "markerWidth": 10, "markerHeight": 10, "refX": 4, "refY": 5, "orient": "auto", "markerUnits": "strokeWidth"})
    m_inh.append(_svg_el("line", {"x1": 4, "y1": 1, "x2": 4, "y2": 9, "stroke": "#b91c1c", "stroke-width": 2.4}))
    defs.append(m_inh)

    m_bind = _svg_el("marker", {"id": "marker-bind", "markerWidth": 8, "markerHeight": 8, "refX": 4, "refY": 4, "orient": "auto", "markerUnits": "strokeWidth"})
    m_bind.append(_svg_el("circle", {"cx": 4, "cy": 4, "r": 3, "fill": "#6d28d9"}))
    defs.append(m_bind)

    ids, _ = index_svg(root)
    missing = [marker for marker in defs if marker.get("id") not in ids and
               (marker_ids is None or marker.get("id") in marker_ids)]
    if missing:
        existing = root.find(defs.tag)
        if existing is None:
            existing = _svg_el("defs")
            root.insert(0, existing)
        existing.extend(missing)


def _auto_layout_nodes(spec: dict) -> tuple[dict[str, dict], dict[str, dict], int, int]:
    """Assign collision-free coordinates for nodes and containers when omitted."""
    nodes = [dict(n) for n in spec.get("nodes", [])]
    containers = [dict(c) for c in spec.get("containers", [])]
    for group in (nodes, containers):
        identifiers = [item["id"] for item in group]
        if any(not isinstance(item, str) or not item or any(char.isspace() for char in item) for item in identifiers):
            raise ValueError("Node and container identifiers must be nonempty strings without whitespace")
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("Node and container identifiers must be unique within their collection")
    edges = spec.get("edges", [])
    width = int(spec.get("width", 1040))
    margin_x, margin_y = 60, 88

    # Category -> palette assignment
    categories: list[str] = []
    for n in nodes:
        cat = str(n.get("category") or n.get("group") or "default")
        if cat not in categories:
            categories.append(cat)
    cat_style = {cat: DEFAULT_PALETTE[idx % len(DEFAULT_PALETTE)] for idx, cat in enumerate(categories)}

    # Topological level assignment for layout when x/y absent
    children: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = {n["id"]: 0 for n in nodes}
    for e in edges:
        src, dst = e.get("source"), e.get("target")
        if src in indeg and dst in indeg and src != dst:
            children[src].append(dst)
            indeg[dst] += 1

    levels: dict[str, int] = {}
    queue = [nid for nid, deg in indeg.items() if deg == 0]
    for nid in queue:
        levels[nid] = 0
    visited = set()
    while queue:
        cur = queue.pop(0)
        if cur in visited:
            continue
        visited.add(cur)
        for nxt in children[cur]:
            levels[nxt] = max(levels.get(nxt, 0), levels[cur] + 1)
            queue.append(nxt)
    for idx, n in enumerate(nodes):
        levels.setdefault(n["id"], idx % 3)

    by_level: dict[int, list[dict]] = defaultdict(list)
    for n in nodes:
        by_level[levels[n["id"]]].append(n)

    max_cols = max(1, len(by_level))
    max_rows = max((len(v) for v in by_level.values()), default=1)
    node_w_default, node_h_default = 180, 62
    col_step = max(230, (width - 2 * margin_x - 240) // max(1, max_cols))
    row_step = 112

    placed: dict[str, dict] = {}
    for col_idx, lvl in enumerate(sorted(by_level.keys())):
        col_nodes = by_level[lvl]
        for row_idx, n in enumerate(col_nodes):
            cat = str(n.get("category") or n.get("group") or "default")
            fill_default, stroke_default = cat_style[cat]
            nw = float(n.get("width", node_w_default))
            nh = float(n.get("height", node_h_default))
            nx = float(n["x"]) if "x" in n else float(margin_x + col_idx * col_step)
            ny = float(n["y"]) if "y" in n else float(margin_y + 24 + row_idx * row_step)
            placed[n["id"]] = {
                **n,
                "x": nx,
                "y": ny,
                "width": nw,
                "height": nh,
                "fill": n.get("fill") or fill_default,
                "stroke": n.get("stroke") or stroke_default,
                "category": cat,
            }

    placed_containers: dict[str, dict] = {}
    for c in containers:
        child_ids = [cid for cid in c.get("children", []) if cid in placed]
        if all(k in c for k in ("x", "y", "width", "height")):
            box = {"x": float(c["x"]), "y": float(c["y"]), "width": float(c["width"]), "height": float(c["height"])}
        elif child_ids:
            xs = [placed[cid]["x"] for cid in child_ids]
            ys = [placed[cid]["y"] for cid in child_ids]
            x1s = [placed[cid]["x"] + placed[cid]["width"] for cid in child_ids]
            y1s = [placed[cid]["y"] + placed[cid]["height"] for cid in child_ids]
            pad_x, pad_top, pad_bot = 22.0, 34.0, 18.0
            box = {
                "x": min(xs) - pad_x,
                "y": min(ys) - pad_top,
                "width": max(x1s) - min(xs) + 2 * pad_x,
                "height": max(y1s) - min(ys) + pad_top + pad_bot,
            }
        else:
            box = {"x": 40.0, "y": 70.0, "width": 260.0, "height": 140.0}
        placed_containers[c["id"]] = {
            **c,
            **box,
            "fill": c.get("fill") or "#f8fafc",
            "stroke": c.get("stroke") or "#94a3b8",
        }

    # Ensure height accommodates nodes + legend
    max_y = max([p["y"] + p["height"] for p in placed.values()] + [p["y"] + p["height"] for p in placed_containers.values()] + [340.0])
    max_x = max([p["x"] + p["width"] for p in placed.values()] + [p["x"] + p["width"] for p in placed_containers.values()] + [float(width - 240)])
    final_w = max(width, int(max_x + 250))
    final_h = max(int(spec.get("height", 0)), int(max_y + 70), margin_y + max_rows * row_step + 80)
    return placed, placed_containers, final_w, final_h


def _wrap_lines(label: str, max_chars: int = 20) -> list[str]:
    lines: list[str] = []
    for word in label.split():
        if lines and len(lines[-1]) + 1 + len(word) <= max_chars:
            lines[-1] += " " + word
        else:
            lines.append(word)
    return lines or [""]


def _item_label(item: dict, default: str = "") -> str:
    label = str(item.get("label", item.get("text", default)))
    if item.get("unit") and item.get("value") is not None:
        measurement = f"{item['value']} {item['unit']}"
        if norm_space(measurement) not in norm_space(label):
            label = f"{label} ({measurement})" if label else measurement
    return label


def build_svg_from_spec(spec: dict, font_family: str) -> tuple[ET.Element, dict]:
    """Generate a layered editable SVG element tree and provenance summary."""
    placed_nodes, placed_containers, width, height = _auto_layout_nodes(spec)
    root = _svg_el("svg", {"width": width, "height": height, "viewBox": f"0 0 {width} {height}"})
    _add_defs(root)

    # Background + Title layer
    g_bg = _svg_el("g", {"id": "layer-background"})
    g_bg.append(_svg_el("rect", {"id": "canvas-bg", "x": 0, "y": 0, "width": width, "height": height, "fill": "#ffffff"}))
    title = spec.get("title") or "Scientific Schematic"
    g_bg.append(_svg_el("text", {"id": "diagram-title", "x": 40, "y": 36, "font-size": 18, "font-weight": "bold", "fill": "#0f172a", "font-family": font_family}, title))
    if spec.get("subtitle"):
        g_bg.append(_svg_el("text", {"id": "diagram-subtitle", "x": 40, "y": 58, "font-size": 12, "fill": "#475569", "font-family": font_family}, str(spec["subtitle"])))
    root.append(g_bg)

    # Containers layer
    g_cont = _svg_el("g", {"id": "layer-containers"})
    for cid, c in placed_containers.items():
        grp = _svg_el("g", {"id": f"container-{cid}", "data-container-id": cid, "data-source-id": c.get("source_file", c.get("source_ref", ""))})
        grp.append(_svg_el("rect", {"id": f"rect-cont-{cid}", "x": round(c["x"], 1), "y": round(c["y"], 1), "width": round(c["width"], 1), "height": round(c["height"], 1), "rx": 10, "fill": c["fill"], "stroke": c["stroke"], "stroke-width": 1.6, "stroke-dasharray": "6,3"}))
        grp.append(_svg_el("text", {"id": f"label-cont-{cid}", "x": round(c["x"] + 12, 1), "y": round(c["y"] + 20, 1), "font-size": 12, "font-weight": "bold", "fill": "#334155", "font-family": font_family}, _item_label(c, cid)))
        g_cont.append(grp)
    root.append(g_cont)

    # Edges layer
    g_edges = _svg_el("g", {"id": "layer-edges"})
    used_relations: list[str] = []
    for idx, edge in enumerate(spec.get("edges", [])):
        eid = edge.get("id") or f"edge-{idx + 1}"
        src_id, dst_id = edge.get("source"), edge.get("target")
        if src_id not in placed_nodes or dst_id not in placed_nodes:
            raise ValueError(f"Edge {eid} references an unknown source or target")
        rel = str(edge.get("relation") or "causal")
        if rel not in RELATION_STYLES:
            raise ValueError(f"Edge {eid} has an unknown relation {rel!r}")
        if rel not in used_relations:
            used_relations.append(rel)
        st = RELATION_STYLES[rel]
        x1, y1, x2, y2 = _edge_anchors(placed_nodes[src_id], placed_nodes[dst_id])
        eg = _svg_el("g", {
            "id": f"edge-{eid}",
            "data-edge-id": eid,
            "data-relation": rel,
            "data-source": src_id,
            "data-target": dst_id,
            "data-source-id": edge.get("source_file", edge.get("source_ref", "")),
            "data-quote": edge.get("quote", ""),
        })
        line_attrs = {"id": f"line-{eid}", "x1": round(x1, 1), "y1": round(y1, 1), "x2": round(x2, 1), "y2": round(y2, 1), "stroke": st["stroke"], "stroke-width": 2.0}
        if st["dash"]:
            line_attrs["stroke-dasharray"] = st["dash"]
        if st["marker_end"]:
            line_attrs["marker-end"] = st["marker_end"]
        if st["marker_start"]:
            line_attrs["marker-start"] = st["marker_start"]
        eg.append(_svg_el("line", line_attrs))
        if _item_label(edge):
            mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0 - 8.0
            eg.append(_svg_el("text", {"id": f"label-edge-{eid}", "x": round(mx, 1), "y": round(my, 1), "text-anchor": "middle", "font-size": 11, "fill": st["stroke"], "font-family": font_family}, _item_label(edge)))
        g_edges.append(eg)
    root.append(g_edges)

    # Nodes layer
    g_nodes = _svg_el("g", {"id": "layer-nodes"})
    used_categories: dict[str, tuple[str, str]] = {}
    for nid, n in placed_nodes.items():
        used_categories[n["category"]] = (n["fill"], n["stroke"])
        ng = _svg_el("g", {
            "id": f"node-{nid}",
            "data-entity-id": nid,
            "data-category": n["category"],
            "data-source-id": n.get("source_file", n.get("source_ref", "")),
            "data-quote": n.get("quote", ""),
        })
        ng.append(_svg_el("rect", {"id": f"rect-{nid}", "x": round(n["x"], 1), "y": round(n["y"], 1), "width": round(n["width"], 1), "height": round(n["height"], 1), "rx": 8, "fill": n["fill"], "stroke": n["stroke"], "stroke-width": 2.0}))
        lines = _wrap_lines(_item_label(n, nid), max_chars=20)
        cx = n["x"] + n["width"] / 2.0
        base_y = n["y"] + n["height"] / 2.0 - (len(lines) - 1) * 7.5 + 4.0
        for li, line_txt in enumerate(lines):
            ng.append(_svg_el("text", {"id": f"label-{nid}-l{li}", "x": round(cx, 1), "y": round(base_y + li * 15.0, 1), "text-anchor": "middle", "font-size": 12, "fill": "#0f172a", "font-family": font_family}, line_txt))
        g_nodes.append(ng)
    root.append(g_nodes)

    # Annotations layer (quantitative badges / units anchored to source)
    g_ann = _svg_el("g", {"id": "layer-annotations"})
    for idx, ann in enumerate(spec.get("annotations", [])):
        aid = ann.get("id") or f"ann-{idx + 1}"
        text_val = _item_label(ann)
        ax = float(ann.get("x", 40))
        ay = float(ann.get("y", height - 28 - idx * 20))
        g_ann.append(_svg_el("text", {
            "id": f"ann-{aid}",
            "data-annotation-id": aid,
            "x": round(ax, 1),
            "y": round(ay, 1),
            "font-size": 11,
            "fill": "#334155",
            "font-family": font_family,
            "data-source-id": ann.get("source_file", n.get("source_ref", "")),
            "data-quote": ann.get("quote", ""),
        }, text_val))
    root.append(g_ann)

    # Legend layer synced 1-to-1 with used categories and relations
    g_leg = _svg_el("g", {"id": "layer-legend"})
    leg_x = float(width - 215)
    leg_y = 76.0
    custom_labels = spec.get("legend_labels", {})
    leg_items = len(used_categories) + len(used_relations)
    leg_h = max(64, 34 + leg_items * 24)
    g_leg.append(_svg_el("rect", {"id": "legend-box", "x": round(leg_x, 1), "y": round(leg_y, 1), "width": 195, "height": leg_h, "rx": 6, "fill": "#f8fafc", "stroke": "#cbd5e1", "stroke-width": 1.2}))
    g_leg.append(_svg_el("text", {"id": "legend-title", "x": round(leg_x + 12, 1), "y": round(leg_y + 20, 1), "font-size": 12, "font-weight": "bold", "fill": "#0f172a", "font-family": font_family}, "Legend"))
    cur_y = leg_y + 40.0
    for cat, (fill_c, stroke_c) in used_categories.items():
        category_id = legend_id(cat)
        g_leg.append(_svg_el("rect", {"id": f"legend-cat-{category_id}", "x": round(leg_x + 12, 1), "y": round(cur_y - 10, 1), "width": 18, "height": 12, "rx": 3, "fill": fill_c, "stroke": stroke_c, "stroke-width": 1.5}))
        g_leg.append(_svg_el("text", {"id": f"legend-cat-label-{category_id}", "x": round(leg_x + 38, 1), "y": round(cur_y, 1), "font-size": 11, "fill": "#1e293b", "font-family": font_family}, str(custom_labels.get(cat, cat))))
        cur_y += 24.0
    for rel in used_relations:
        st = RELATION_STYLES[rel]
        attrs = {"id": f"legend-rel-{rel}", "x1": round(leg_x + 10, 1), "y1": round(cur_y - 4, 1), "x2": round(leg_x + 32, 1), "y2": round(cur_y - 4, 1), "stroke": st["stroke"], "stroke-width": 2.0}
        if st["dash"]:
            attrs["stroke-dasharray"] = st["dash"]
        if st["marker_end"]:
            attrs["marker-end"] = st["marker_end"]
        if st["marker_start"]:
            attrs["marker-start"] = st["marker_start"]
        g_leg.append(_svg_el("line", attrs))
        g_leg.append(_svg_el("text", {"id": f"legend-rel-label-{rel}", "x": round(leg_x + 38, 1), "y": round(cur_y, 1), "font-size": 11, "fill": "#1e293b", "font-family": font_family}, str(custom_labels.get(rel, st["desc"]))))
        cur_y += 24.0
    root.append(g_leg)

    summary = {
        "width": width,
        "height": height,
        "node_count": len(placed_nodes),
        "container_count": len(placed_containers),
        "edge_count": len(spec.get("edges", [])),
        "used_categories": list(used_categories.keys()),
        "used_relations": used_relations,
    }
    return root, summary


def apply_svg_edits(source_svg: Path, edits_spec: dict, font_family: str) -> tuple[ET.Element, dict]:
    return edit_svg_tree(source_svg, edits_spec, font_family, RELATION_STYLES, _add_defs)


def _write_svg(root: ET.Element, out_svg: Path, *, pretty: bool = False) -> None:
    out_svg.parent.mkdir(parents=True, exist_ok=True)
    if pretty:
        ET.indent(root, space="  ")
    out_svg.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n")


def _merge_generated(supplied: dict, generated: dict) -> dict:
    payload = dict(supplied)
    for key, value in generated.items():
        previous = payload.get(key)
        payload[key] = _merge_generated(previous, value) if isinstance(previous, dict) and isinstance(value, dict) else value
    return payload


def _build_result_payload(case: dict | None, base: dict, contract_fields: dict | None = None) -> dict:
    payload = _merge_generated(contract_fields or {}, base)
    payload.update(case_id=case.get("case_id") if case else None,
                   output_contract=case.get("output_contract") if case else None)
    return payload


def _merged_fields(data: dict, path: Path | None) -> dict:
    fields = data.get("contract_fields", {})
    if not isinstance(fields, dict):
        raise ValueError("contract_fields must be a JSON object")
    return _merge_generated(fields, read_json(path)) if path else fields


def cmd_probe(args: argparse.Namespace) -> int:
    info = discover_inputs(args.input_dir)
    env = probe_environment(args.input_dir, args.resources)
    if args.probe_out:
        write_json(args.probe_out, {"inputs": info, "environment": env})

    status = "indeterminate" if info["case_error"] else "partial"
    result = _build_result_payload(info["case"], {
        "editable_sources": [], "exports": {}, "provenance_records": [], "uncertainties": [],
        "environment_probe": env,
        "run_status": {"status": status, "reasons": [info["case_error"] or "Diagram generation pending."]},
    }, _merged_fields({}, args.contract_fields))
    write_json(args.output, result)
    print(json.dumps({"status": status, "case_id": result["case_id"], "render_backends": env["render_backends"]}, ensure_ascii=False))
    return 0


def _build_provenance(spec: dict) -> list[dict]:
    collections = (("containers", "container", None), ("nodes", "node", None),
                   ("edges", "edge", "edge"), ("annotations", "annotation", "ann"))
    records = []
    for collection, kind, default_prefix in collections:
        for index, item in enumerate(spec.get(collection, []), 1):
            item_id = item.get("id") or f"{default_prefix}-{index}"
            record = {key: item[key] for key in ("source_file", "source_ref", "page", "locator", "quote", "value", "unit",
                                                  "source", "target", "relation", "category") if key in item}
            record.update(kind=kind, id=item_id, label=_item_label(item, item_id if kind in {"node", "container"} else ""))
            records.append(record)
    return records


def _set_physical_size(root: ET.Element, journal: dict) -> None:
    if not ({"width_mm", "height_mm"} & journal.keys()):
        return
    (w, h), _ = svg_dimensions(root)
    width = journal.get("width_mm", journal["height_mm"] * w / h if "height_mm" in journal else w * 25.4)
    height = journal.get("height_mm", width * h / w)
    root.set("width", f"{width:.6f}mm")
    root.set("height", f"{height:.6f}mm")


def _drawio_svg(source: Path, output: Path, page: str | None, journal: dict) -> None:
    from drawio_schematic import load_drawio

    doc, selected, _, _ = load_drawio(source, page)
    page_index = doc.findall("diagram").index(selected) if selected is not None else 0
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".drawio-", dir=output.parent) as work:
        temporary = Path(work) / "preview.svg"
        command(["drawio", "--export", "--format", "svg", "--page-index", str(page_index), "--output", str(temporary), str(source)])
        root = load_svg(temporary)
        _set_physical_size(root, journal)
        _write_svg(root, output)


def cmd_build_or_edit(args: argparse.Namespace) -> int:
    info = discover_inputs(args.input_dir)
    case = info["case"]
    env = probe_environment(args.input_dir, args.resources)
    data = read_json(args.spec if args.mode == "build" else args.edits)
    case_journal = case.get("journal", {}) if case else {}
    supplied_journal = data.get("journal", {})
    profile = journal_profile(supplied_journal | case_journal, args.dpi)
    font_family = profile.get("font_family", env["recommended_font_family"])
    editable = args.source if args.mode == "edit" else None
    is_drawio = editable is not None and editable.suffix.lower() == ".drawio"
    native_output = args.drawio if is_drawio else args.svg
    if native_output is None or (is_drawio and native_output.suffix.lower() != ".drawio"):
        raise ValueError("Use --drawio for a draw.io source or --svg for an SVG build/edit")
    if editable is not None and editable.suffix.lower() not in {".svg", ".drawio"}:
        raise ValueError("Edit source must be an .svg or .drawio file")
    if editable is not None and (editable.resolve() == native_output.resolve() or (args.svg and editable.resolve() == args.svg.resolve())):
        raise ValueError("Choose output paths distinct from the original edit source")
    if args.svg and args.svg.suffix.lower() != ".svg":
        raise ValueError("--svg must use an .svg output filename")
    out_dir = args.out_dir or native_output.parent
    result_path = args.result or (out_dir / "result.json")
    targets = [native_output, result_path]
    if is_drawio and args.svg:
        targets.append(args.svg)
    if args.render and args.svg:
        targets.extend(out_dir / f"{args.svg.stem}.{fmt}" for fmt in ("png", "pdf"))
    if len({path.resolve() for path in targets}) != len(targets):
        raise ValueError("Result, native source and preview outputs must use distinct paths")
    explicit_inputs = [editable, args.spec if args.mode == "build" else args.edits, args.contract_fields, args.resources]
    inputs = {path.resolve() for path in explicit_inputs if path is not None}
    inputs.update((args.input_dir / name).resolve() for name in ("case.json", "task.md"))
    if any(path.resolve() in inputs for path in targets):
        raise ValueError("Choose output paths distinct from the original inputs")

    def result_rel(path: Path) -> str:
        return Path(os.path.relpath(path.resolve(), result_path.parent.resolve())).as_posix()

    reasons = [info["case_error"]] if info["case_error"] else []
    edit_diff = None
    svg_path = args.svg
    expected_drawio = None
    expected_svg = []
    if is_drawio:
        edit_diff, expected_drawio = apply_drawio_edits(editable, data, native_output)
        summary = {"mode": "surgical_edit", "source": str(editable), "page": data.get("page")}
        if svg_path is not None:
            try:
                _drawio_svg(native_output, svg_path, data.get("page"), profile)
            except (OSError, ValueError, ET.ParseError, subprocess.SubprocessError) as exc:
                reasons.append(f"draw.io SVG preview unavailable: {exc}")
                svg_path = None
        else:
            reasons.append("draw.io SVG preview was not requested or no output path was supplied.")
    else:
        if args.mode == "build":
            root, summary = build_svg_from_spec(data, font_family)
        else:
            root, edit_diff = apply_svg_edits(editable, data, font_family)
            summary = {"mode": "surgical_edit", "source": str(editable)}
        _set_physical_size(root, profile)
        _write_svg(root, svg_path, pretty=args.mode == "build")
        expected_svg = semantic_snapshot(root)
        if edit_diff:
            edit_diff["after_sha256"] = sha256(svg_path)

    provenance = _build_provenance(data) if args.mode == "build" else data.get("provenance_records", [])
    uncertainties = data.get("uncertainties", [])
    if uncertainties:
        reasons.append(f"{len(uncertainties)} unresolved uncertainty item(s) retained.")
    exports = {"drawio": result_rel(native_output)} if is_drawio else {}
    if svg_path:
        exports["svg"] = result_rel(svg_path)
    render_report = {"png": None, "pdf": None, "backends_used": [], "errors": [], "receipts": {}}
    if svg_path and args.render:
        try:
            render_report = render_svg(svg_path, out_dir / f"{svg_path.stem}.png", out_dir / f"{svg_path.stem}.pdf",
                                       dpi=profile["dpi"], environment=env, native_source=native_output)
        except (OSError, ValueError) as exc:
            render_report["errors"].append(str(exc))
        for fmt in ("png", "pdf"):
            if render_report[fmt]:
                exports[fmt] = result_rel(Path(render_report[fmt]))
        if not {"png", "pdf"} <= exports.keys():
            reasons.extend(render_report["errors"])
    if not args.render:
        reasons.append("PNG and PDF previews were not requested.")

    payload = _build_result_payload(case, {
        "editable_sources": [result_rel(native_output)],
        "exports": exports, "render_report": render_report, "journal": profile,
        "layout_summary": summary, "edit_diff": edit_diff, "expected_svg": expected_svg,
        "provenance_records": provenance, "uncertainties": uncertainties, "environment_probe": env,
        "run_status": {"status": ("indeterminate" if info["case_error"] else "partial" if reasons else "success"),
                       "reasons": reasons or ["Editable source and previews generated."], "handover": None},
    }, _merged_fields(data, args.contract_fields))
    if expected_drawio is not None:
        payload["expected_drawio"] = expected_drawio
    write_json(result_path, payload)

    # Keep the editable artifact and checkpoint even if a verification step fails.
    from schematic_audit import audit_svg_and_result

    audit = audit_svg_and_result(args.input_dir, svg_path, result_path, resources=args.resources)
    reasons.extend(f"{item['code']}: {item.get('message', '')}" for item in audit["issues"] + audit.get("degradations", []))
    status = "indeterminate" if info["case_error"] else "partial" if reasons else "success"
    payload["audit_status"] = audit["status"]
    payload["run_status"].update(status=status, reasons=list(dict.fromkeys(reasons)) or ["Editable source and previews verified."],
                                 handover="Review audit findings and resolve missing inputs or tools." if reasons else None)
    if status == "success":
        status_issues = validate_output_contract(payload, case, result_path.parent)
        if status_issues:
            status = "partial"
            payload["run_status"]["status"] = status
            payload["run_status"]["reasons"] = [item["message"] for item in status_issues]
    write_json(result_path, payload)
    print(json.dumps({"status": status, "exports": exports}, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Build or surgically edit scientific SVG and draw.io diagrams.")
    sub = parser.add_subparsers(dest="mode", required=True)

    p_probe = sub.add_parser("probe")
    p_probe.add_argument("--input-dir", required=True, type=Path)
    p_probe.add_argument("--output", required=True, type=Path)
    p_probe.add_argument("--probe-out", type=Path)

    for mode in ("build", "edit"):
        command_parser = sub.add_parser(mode)
        command_parser.add_argument("--input-dir", required=True, type=Path)
        if mode == "build":
            command_parser.add_argument("--spec", required=True, type=Path)
        else:
            command_parser.add_argument("--source", "--source-svg", dest="source", required=True, type=Path)
            command_parser.add_argument("--edits", required=True, type=Path)
            command_parser.add_argument("--drawio", type=Path)
        command_parser.add_argument("--svg", required=mode == "build", type=Path)
        command_parser.add_argument("--render", action="store_true")
        command_parser.add_argument("--dpi", type=int, default=300)
        command_parser.add_argument("--out-dir", type=Path)
        command_parser.add_argument("--result", type=Path)

    for command_parser in sub.choices.values():
        command_parser.add_argument("--resources", type=Path)
        command_parser.add_argument("--contract-fields", type=Path)

    args = parser.parse_args()
    try:
        return cmd_probe(args) if args.mode == "probe" else cmd_build_or_edit(args)
    except (ValueError, TypeError, OSError, KeyError, ET.ParseError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
