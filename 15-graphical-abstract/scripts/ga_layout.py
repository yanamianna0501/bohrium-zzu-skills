"""Deterministic editable canvas and source-bound element inventory."""

from __future__ import annotations

from copy import deepcopy
import json
import re
import xml.etree.ElementTree as ET

from ga_common import GA_STAGES, STAGE_THEME, SVG_NS, estimate_text_bbox, norm_space
from ga_sources import decimal_value

RELATIONS = {
    "causal": "Causal direction",
    "sequence": "Sequence",
    "adjacent": "Adjacent",
    "contains": "Contains",
    "above": "Above",
}
RELATION_COLORS = {
    "causal": "#a34622", "sequence": "#334155", "adjacent": "#006b98",
    "contains": "#62479e", "above": "#006c58",
}
METRIC_COLOR = "#0072b2"
INK = "#0f172a"
POINT_SIZE = 13
LINE = 19
MAX_HEIGHT = 1600
ID = re.compile(r"[A-Za-z][\w.-]*", re.ASCII)


class LayoutError(ValueError):
    def __init__(self, code: str, detail: str, *, empty: bool = False):
        super().__init__(detail)
        self.code = code
        self.empty = empty


def el(tag, attrs=None, text=None):
    node = ET.Element(f"{{{SVG_NS}}}{tag}", {k: str(v) for k, v in (attrs or {}).items() if v is not None})
    node.text = text
    return node


def add(parent, tag, identifier, text=None, **attrs):
    node = el(tag, {"id": identifier, **{key.replace("_", "-"): value for key, value in attrs.items()}}, text)
    parent.append(node)
    return node


def records(data, key):
    value = data.get(key, [])
    if not isinstance(value, list):
        raise ValueError(f"{key} must be an array")
    return value


def label(value, field):
    if not isinstance(value, str) or not norm_space(value):
        raise ValueError(f"{field} requires nonempty text")
    return norm_space(value)


def entry(value, field):
    if not isinstance(value, dict):
        raise ValueError(f"{field} entries must be objects")
    return value


def token(value, field):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError(f"{field} needs a letter followed by letters, digits, _, . or -")
    return value


def dimension(value, *, key, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{key} must be an integer from {minimum} to {maximum} SVG pixels")
    return value


def wrap(text, width, size):
    """Wrap all characters, including scripts without inter-word whitespace."""
    def fits(value):
        return estimate_text_bbox(value, 0, 0, size)[2] <= width

    lines = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}" if current else word
        if fits(candidate):
            current = candidate
            continue
        if current:
            lines.append(current)
        current = ""
        for char in word:
            if current and not fits(current + char):
                lines.append(current)
                current = ""
            current += char
    if current:
        lines.append(current)
    return lines


def compile_spec(spec):
    panels = {}
    inventory = {}
    evidence = {}
    entities = {}
    theme = deepcopy(STAGE_THEME)
    conditions = spec.get("conditions_summary")
    if conditions:
        conditions = label(conditions, "conditions_summary")
        condition_source = entry(spec.get("conditions_evidence", {}), "conditions_evidence")
        inventory["ga-conditions"] = {"kind": "condition", "text": conditions}
        evidence["ga-conditions"] = {**condition_source, **inventory["ga-conditions"], "element_id": "ga-conditions"}
    for raw in records(spec, "panels"):
        panel = deepcopy(entry(raw, "panels"))
        stage = panel.get("stage")
        if stage not in GA_STAGES or stage in panels:
            raise ValueError(f"Unknown or duplicate stage: {stage!r}")
        panel["heading"] = label(panel.get("heading", theme[stage]["title"]), "heading")
        inventory[f"title-panel-{stage}"] = {"kind": "heading", "stage": stage, "text": panel["heading"]}
        style = entry(panel.get("style", {}), "style")
        for key, color in style.items():
            if key not in {"fill", "header_fill", "stroke"} or not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise ValueError(f"Unsupported color style {key}={color!r}; use #RRGGBB")
            theme[stage][key] = color.casefold()
        points, metrics, nodes = [], [], []
        items = records(panel, "metrics") + (records(spec, "metrics") if stage == "results" else [])
        for kind, values, target in (("point", records(panel, "points"), points),
                                     ("metric", items, metrics), ("entity", records(panel, "entities"), nodes)):
            stem = {"point": "pt", "metric": "metric", "entity": "entity"}[kind]
            for index, raw_item in enumerate(values):
                item = {"text": raw_item} if kind == "point" and isinstance(raw_item, str) else entry(raw_item, kind)
                uid = token(item.get("id", f"{stage}-{index}"), kind)
                identifier = f"{stem}-{uid}"
                if identifier in inventory:
                    raise ValueError(f"Duplicate figure element ID: {identifier}")
                data = {"stage": stage, "kind": kind}
                if kind == "metric":
                    number = decimal_value(item.get("value"))
                    data.update(label=label(item.get("label"), "metric label"), value=item["value"],
                                value_label=str(number), unit=label(item.get("unit"), "metric unit"),
                                condition=label(item.get("condition", conditions or "Condition unreported"), "metric condition"),
                                condition_origin="metric" if "condition" in item else "figure" if conditions else "unreported",
                                scale=label(item.get("scale", "default"), "metric scale"))
                else:
                    data["text"] = label(item.get("text", item.get("label")), kind)
                inventory[identifier] = data
                evidence[identifier] = {**item, **data, "element_id": identifier}
                target.append(identifier)
                if kind == "entity":
                    entities[uid] = data["text"]
        panel.update(point_ids=points, metric_ids=metrics, entity_ids=nodes)
        panels[stage] = panel
    if records(spec, "metrics") and "results" not in panels:
        raise LayoutError("missing_stage_content", "Top-level metrics require a results panel")
    missing = [stage for stage in GA_STAGES if stage not in panels or not any(
        panels[stage][key] for key in ("point_ids", "metric_ids", "entity_ids")
    )]
    if missing:
        raise LayoutError("missing_stage_content", "Missing content for stages: " + ", ".join(missing),
                          empty=len(missing) == len(GA_STAGES))
    relations = {}
    for raw in records(spec, "relations"):
        relation = entry(raw, "relations")
        relation_id = "relation-" + token(relation.get("id"), "relation")
        kind, source, target = (relation.get(key) for key in ("kind", "from", "to"))
        if kind not in RELATIONS or source not in entities or target not in entities or source == target:
            raise ValueError(f"{relation_id} needs a supported kind and two distinct entity IDs")
        if relation_id in relations:
            raise ValueError(f"Duplicate relation ID: {relation_id}")
        data = {"kind": kind, "from": source, "to": target, "from_label": entities[source],
                "to_label": entities[target], "text": label(relation.get("label", RELATIONS[kind]), "relation label")}
        relations[relation_id] = data
        evidence[relation_id] = {**relation, **data, "element_id": relation_id}
    extras = [entry(rec, "provenance_records") for rec in records(spec, "provenance_records")]
    for extra in extras:
        if extra.get("element_id") in evidence:
            identifier = extra["element_id"]
            evidence[identifier].update({k: extra[k] for k in ("source_file", "source_ref", "page", "lines", "quote", "condition_quote") if k in extra})
    provenance = list(evidence.values()) + [rec for rec in extras if rec.get("element_id") not in evidence]
    return panels, inventory, relations, provenance, theme


def scale_domains(inventory):
    domains = {}
    for item in inventory.values():
        if item["kind"] != "metric":
            continue
        key = (item["stage"], item["unit"], item["scale"])
        value = decimal_value(item["value"])
        low, high = domains.get(key, (0, 0))
        domains[key] = min(low, value), max(high, value)
    return domains


def flow_markers(root):
    defs = add(root, "defs", "ga-defs")
    for name, color in (("ga-flow", "#475569"), ("ga-causal", RELATION_COLORS["causal"]),
                        ("ga-sequence", RELATION_COLORS["sequence"])):
        mark = add(defs, "marker", name, markerWidth=9, markerHeight=8, refX=8, refY=4, orient="auto",
                   markerUnits="userSpaceOnUse")
        add(mark, "path", f"{name}-tip", d="M0,0 L8,4 L0,8 Z", fill=color)


def build_ga_svg(spec: dict, font_family: str) -> tuple[ET.Element, dict]:
    panels, inventory, relations, provenance, theme = compile_spec(spec)
    font_family = label(spec.get("font_family", font_family), "font_family")
    w = dimension(spec.get("width", 1200), key="width", minimum=760, maximum=2400)
    margin, gap = 30, 27
    col = (w - 2 * margin - 3 * gap) / 4
    root = el("svg", {"font-family": font_family})
    flow_markers(root)
    background = add(root, "g", "layer-background")
    bg = add(background, "rect", "ga-background", x=0, y=0, width=w, fill="#ffffff")

    def write_lines(parent, identifier, content, x, y, width, *, size=POINT_SIZE, fill=INK, bold=False):
        lines = wrap(content, width, size)
        group = add(parent, "g", identifier, data_kind="label")
        for i, line in enumerate(lines):
            add(group, "text", f"{identifier}-line-{i}", line, x=x, y=y, font_size=size,
                fill=fill, font_family=font_family, font_weight="bold" if bold else "normal")
            y += max(LINE, size + 5)
        return y

    # Keep the original title and subtitle IDs on native text for direct editing.
    y = 36
    for key, default, size in (("title", "Graphical Abstract", 22), ("subtitle", None, 13)):
        value = spec.get(key, default)
        if value is not None:
            lines = wrap(label(value, key), w - 2 * margin, size)
            for i, line in enumerate(lines):
                identifier = f"ga-{key}" if i == 0 else f"ga-{key}-line-{i}"
                add(background, "text", identifier, line, x=margin, y=y, font_size=size,
                    fill=INK, font_family=font_family, font_weight="bold" if key == "title" else "normal")
                y += max(LINE, size + 6)

    panel_y = y + 4
    stage_layer = add(root, "g", "layer-panels")
    flows = add(root, "g", "layer-reading-flow")
    legend = add(root, "g", "layer-legend")
    legend_row = add(legend, "g", "legend-stages")
    domains = scale_domains(inventory)
    frames = []
    for index, stage in enumerate(GA_STAGES):
        panel = panels[stage]
        x = margin + index * (col + gap)
        pg = add(stage_layer, "g", f"panel-{stage}", data_stage=stage, data_order=index + 1)
        frame = add(pg, "rect", f"rect-panel-{stage}", x=x, y=panel_y, width=col, rx=10,
                    fill=theme[stage]["fill"], stroke=theme[stage]["stroke"], stroke_width=1.5)
        head = add(pg, "rect", f"hdr-panel-{stage}", x=x, y=panel_y, width=col, rx=8,
                   fill=theme[stage]["header_fill"])
        heading = panel["heading"]
        cy = write_lines(pg, f"title-panel-{stage}", heading, x + 12, panel_y + 19, col - 24,
                         size=12, fill="#ffffff", bold=True)
        head.set("height", str(cy - panel_y - 8))
        cy += 11

        for identifier in panel["entity_ids"] + panel["point_ids"]:
            item = inventory[identifier]
            card = add(pg, "g", identifier, data_kind=item["kind"], data_stage=stage)
            if item["kind"] == "entity":
                chip = add(card, "rect", f"{identifier}-shape", x=x + 11, y=cy - 14, width=col - 22,
                           rx=6, fill="#ffffff", stroke=theme[stage]["stroke"])
                end = write_lines(card, f"{identifier}-text", item["text"], x + 19, cy, col - 38)
                chip.set("height", str(end - cy + 1))
            else:
                add(card, "circle", f"{identifier}-bullet", cx=x + 15, cy=cy - 4, r=2.4,
                    fill=theme[stage]["stroke"])
                end = write_lines(card, f"{identifier}-text", item["text"], x + 24, cy, col - 36)
            cy = end + 8

        for identifier in panel["metric_ids"]:
            item = inventory[identifier]
            card = add(pg, "g", identifier, data_kind="metric", data_stage=stage, data_unit=item["unit"],
                       data_value=item["value_label"], data_scale=item["scale"])
            box = add(card, "rect", f"{identifier}-card", x=x + 10, y=cy - 15, width=col - 20,
                      rx=7, fill="#ffffff", stroke="#a5bac8")
            start = cy
            cy = write_lines(card, f"{identifier}-label", item["label"], x + 18, cy, col - 36, bold=True)
            cy = write_lines(card, f"{identifier}-value", f"{item['value_label']} {item['unit']}", x + 18, cy, col - 36)
            if item["scale"] != "default":
                cy = write_lines(card, f"{identifier}-scale", f"Scale: {item['scale']}", x + 18, cy, col - 36, size=11)
            badge = add(card, "rect", f"{identifier}-badge", x=x + 16, y=cy - 14, width=col - 32,
                        rx=5, fill="#edf2f6")
            end = write_lines(card, f"{identifier}-condition", item["condition"], x + 22, cy, col - 44, size=11)
            badge.set("height", str(end - cy + 2))
            cy = end + 1
            low, high = domains[(stage, item["unit"], item["scale"])]
            extent = col - 40
            value = decimal_value(item["value"])
            span = high - low
            zero = x + 20 + (float(-low / span) * extent if span else extent / 2)
            length = float(value / span) * extent if span else 0
            if value and not length:
                raise LayoutError("metric_scale_underflow", f"{identifier} cannot be shown on this scale. "
                                  "Provide a source-justified scale group for this metric.")
            add(card, "line", f"{identifier}-track", x1=x + 20, x2=x + col - 20, y1=cy, y2=cy,
                stroke="#b8c7d2")
            add(card, "rect", f"{identifier}-bar", x=zero + min(length, 0), y=cy - 4,
                width=abs(length), height=8, fill=METRIC_COLOR)
            add(card, "line", f"{identifier}-zero", x1=zero, x2=zero, y1=cy - 7, y2=cy + 7,
                stroke=INK, stroke_width=1.5)
            cy += 33
            box.set("height", str(cy - start - 4))

        frames.append((frame, cy))
        key_x = margin + index * (col + gap)
        add(legend_row, "rect", f"legend-stage-{stage}", x=key_x, y=-11, width=14, height=12, rx=2,
            fill=theme[stage]["header_fill"])
        write_lines(legend_row, f"legend-lbl-{stage}", heading, key_x + 20, 0, col - 24, size=11)

    bottom = max(end for _, end in frames) + 3
    for frame, _ in frames:
        frame.set("height", str(bottom - panel_y))
    y_flow = panel_y + (bottom - panel_y) / 2
    for i, (source, target) in enumerate(zip(GA_STAGES, GA_STAGES[1:])):
        right = margin + i * (col + gap) + col
        add(flows, "line", f"flow-arrow-{i + 1}", x1=right + 4, x2=right + gap - 4,
            y1=y_flow, y2=y_flow, stroke="#475569", stroke_width=2, marker_end="url(#ga-flow)",
            data_from=source, data_to=target, data_kind="reading-order")

    y = bottom + 28
    if relations:
        layer = add(root, "g", "layer-relations")
        for identifier, relation in relations.items():
            y = draw_relation(layer, identifier, relation, margin, y, w - 2 * margin, write_lines)

    legend_y = y
    for stage in GA_STAGES:
        for text in legend_row.find(f"*[@id='legend-lbl-{stage}']"):
            legend_y = max(legend_y, y + float(text.get("y")))
    legend_row.set("transform", f"translate(0 {y})")
    y = legend_y + 23
    if domains:
        y = write_lines(legend, "legend-metric", "Bar length and direction from zero share a scale within each panel, unit and named scale.",
                        margin, y, w - 2 * margin, size=11)
    for kind in dict.fromkeys(rel["kind"] for rel in relations.values()):
        add(legend, "rect", f"legend-relation-{kind}", x=margin, y=y - 11, width=14, height=12, rx=2,
            fill=RELATION_COLORS[kind])
        y = write_lines(legend, f"legend-relation-label-{kind}", RELATIONS[kind], margin + 20, y,
                        w - 2 * margin - 20, size=11)
    if item := inventory.get("ga-conditions"):
        y = write_lines(legend, "ga-conditions", f"Conditions: {item['text']}", margin, y, w - 2 * margin, size=11)

    needed = int(y + 6)
    h = dimension(spec.get("height", max(460, min(MAX_HEIGHT, needed))), key="height", minimum=240, maximum=MAX_HEIGHT)
    if needed > h:
        raise LayoutError("canvas_overflow", f"Figure needs {needed} px of height; available {h} px. Widen or increase the canvas, "
                          "or explicitly move details to the caption and record the change.")
    bg.set("height", str(h))
    root.attrib.update(width=str(w), height=str(h), viewBox=f"0 0 {w} {h}")
    add(root, "metadata", "ga-spec", json.dumps(spec, ensure_ascii=False, sort_keys=True, allow_nan=False))
    panel_mapping = []
    for stage, panel in panels.items():
        panel_mapping.append({"stage": stage, "heading": panel["heading"], "element_id": f"panel-{stage}",
                              "points": panel.get("points", []), "point_ids": panel["point_ids"],
                              "metric_ids": panel["metric_ids"], "entity_ids": panel["entity_ids"]})
    panel_mapping.sort(key=lambda row: GA_STAGES.index(row["stage"]))
    return root, {"stages": GA_STAGES, "width": w, "height": h, "panel_mapping": panel_mapping,
                  "inventory": inventory, "relations": relations, "provenance_records": provenance}


def draw_relation(layer, identifier, relation, x, y, width, write_lines):
    kind = relation["kind"]
    color = RELATION_COLORS[kind]
    group = add(layer, "g", identifier, data_kind=kind, data_from=relation["from"], data_to=relation["to"])
    y = write_lines(group, f"{identifier}-label", relation["text"], x, y, width, bold=True, fill=color)

    def node(role, content, x0, cy, node_width, *, fill="#ffffff"):
        item = add(group, "g", f"{identifier}-{role}", data_entity=relation[role])
        box = add(item, "rect", f"{identifier}-{role}-shape", x=x0, y=cy - 13, width=node_width,
                  rx=6, fill=fill, stroke=color, stroke_width=1.5)
        end = write_lines(item, f"{identifier}-{role}-name", content, x0 + 10, cy + 2, node_width - 20)
        box.set("height", str(end - cy + 15))
        return end + 6

    if kind == "contains":
        outer = node("from", relation["from_label"], x, y, width, fill="#f3f0f8")
        end = node("to", relation["to_label"], x + 16, outer + 6, width - 32)
        box = group.find(f".//*[@id='{identifier}-from-shape']")
        box.set("height", str(end - y + 16))
        return end + 29
    if kind == "above":
        outer = node("from", relation["from_label"], x, y, width / 2)
        end = node("to", relation["to_label"], x, outer + 12, width / 2)
        return end + 25

    half = (width - 54) / 2
    left = node("from", relation["from_label"], x, y, half)
    right = node("to", relation["to_label"], x + half + 54, y, half)
    if kind in {"causal", "sequence"}:
        add(group, "line", f"{identifier}-link", x1=x + half + 4, x2=x + half + 50, y1=y, y2=y,
            stroke=color, stroke_width=2, marker_end=f"url(#ga-{kind})")
    return max(left, right) + 25
