"""Editable SVG geometry and in-place source editing."""

from __future__ import annotations

import copy
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)

MISSING_COLOR = "#d1d5db"
HEAT_COLORS = ("#440154", "#3b528b", "#21918c", "#5ec962", "#fde725")
STYLE_KEYS = (
    "preset", "title", "x_label", "x_unit", "y_label", "y_unit", "series_colors", "series_labels",
    "panel_label", "style_overrides", "font_family",
)


def node(parent, tag, role, **attrs):
    props = {"data-chart-role": role}
    props.update({key.replace("_", "-"): f"{value:.10g}" if isinstance(value, float) else str(value)
                  for key, value in attrs.items()})
    return ET.SubElement(parent, f"{{{SVG_NS}}}{tag}", props)


def local_name(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def read_svg(path):
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    root = ET.parse(path, parser=parser).getroot()
    if root.tag != f"{{{SVG_NS}}}svg":
        raise ValueError("Expected a namespaced SVG document.")
    return root


def axis_label(label, unit):
    return f"{label} ({unit})" if label and unit else label or unit or ""


def chart_labels(spec, prov):
    return {
        "title": "  ".join(str(spec[key]) for key in ("panel_label", "title") if spec.get(key)),
        "x-label": axis_label(prov["x_label"], prov["x_unit"]),
        "y-label": axis_label(prov["y_label"], prov["y_unit"]),
    }


def text_width(value, font_size):
    return sum(1.0 if unicodedata.east_asian_width(char) in {"F", "W"} else
               0.32 if char in " ilI.,'" else 0.62 for char in value) * font_size


def chart_bounds(values, *, zero=False):
    if zero:
        values = [0.0, *values]
    if not values:
        return 0.0, 1.0
    low, high = min(values), max(values)
    if low == high:
        pad = abs(low) * 0.1 or 1.0
        return low - pad, high + pad
    pad = (high - low) * 0.08
    return low if zero and low == 0 else low - pad, high if zero and high == 0 else high + pad


def render_svg(spec, prov, preset, font_stack, viewbox=None):
    """Render each source row/series as geometry with a stable SVG element ID."""
    width, height = preset["width_in"], preset["height_in"]
    _, _, w, h = viewbox or (0, 0, width * 100, height * 100)
    root = ET.Element(f"{{{SVG_NS}}}svg", {
        "width": f"{width:.8g}in", "height": f"{height:.8g}in", "viewBox": f"0 0 {w:.10g} {h:.10g}",
    })
    layer = node(root, "g", "layer", data_chart_version="1", data_source_sha256=prov["data_sha256"])
    font_scale = min(w / width, h / height) / 72
    font_family = spec.get("font_family") or preset.get("font_family") or ", ".join(font_stack)
    layer.set("font-family", font_family)
    point_size = {name: preset[f"{name}_pt"] * font_scale for name in ("title", "label", "tick", "legend")}
    series = prov["series"]
    elements = prov["elements"]
    labels = prov["x_values"]
    heatmap = prov["chart_type"] == "heatmap"
    stacked = prov["chart_type"] == "stacked_bar"
    bars = prov["chart_type"] in {"bar", "grouped_bar", "stacked_bar"}
    numeric_x = prov["x_scale"] == "numeric"
    legend_text = max((len(sm["label"]) for sm in series), default=0)
    left = 48 if not heatmap else max(48, min(110, 26 + max(map(len, labels), default=0) * point_size["tick"] * 0.52))
    top, bottom = 28, h - 52
    right = w - (76 if heatmap else min(w * 0.39, max(54, 25 + legend_text * point_size["legend"] * 0.55)))
    if left >= right or top >= bottom:
        raise ValueError("Chart canvas is too small for axes and legend.")

    def label(role, value, x, y, size, *, max_width=None, **attrs):
        value = str(value)
        font_size = point_size[size]
        estimated = text_width(value, font_size)
        if max_width and estimated > max_width:
            font_size = max(5, font_size * max_width / estimated)
        node(layer, "text", role, x=x, y=y, font_size=font_size, fill="#0f172a", **attrs).text = value

    def line(role, x1, y1, x2, y2, **attrs):
        node(layer, "line", role, x1=x1, y1=y1, x2=x2, y2=y2, **attrs)

    def rect(role, x, y, width, height, **attrs):
        node(layer, "rect", role, x=x, y=y, width=width, height=height, **attrs)

    rect("background", 0, 0, w, h, fill="#ffffff")
    for role, value in chart_labels(spec, prov).items():
        if role == "title":
            label(role, value, left, 18, "title", max_width=w - left - 7, font_weight="bold")
        elif role == "x-label":
            label(role, value, (left + right) / 2, h - 8, "label", text_anchor="middle")
        else:
            middle = (top + bottom) / 2
            label(role, value, 11, middle, "label", text_anchor="middle", transform=f"rotate(-90 11 {middle:.10g})")

    def x_tick(x, value):
        line("tick", x, bottom, x, bottom + 3, stroke="#334155")
        label("x-tick", value, x, bottom + point_size["tick"] + 4, "tick", text_anchor="middle")

    def y_tick(y, value):
        line("tick", left - 3, y, left, y, stroke="#334155")
        label("y-tick", value, left - 6, y + point_size["tick"] * 0.3, "tick", text_anchor="end")

    def axis_number(value):
        return f"{value:.5g}" if value else "0"

    # Only unique categories can carry mark-local annotations across a row reorder.
    category_counts = defaultdict(int)
    for category in labels:
        category_counts[category] += 1

    def mark_attrs(element):
        x_value = element["x_value"]
        return {
            "id": element["element_id"], "data_series": element["series"],
            **({"data_row_key": json.dumps([element["series"], x_value], ensure_ascii=False)}
               if category_counts[x_value] == 1 else {}),
        }

    if heatmap:
        dx = (right - left) / len(series)
        dy = (bottom - top) / len(labels)
        values = [e["y_value"] for e in elements if not e["masked"]]
        low, high = (min(values), max(values)) if values else (0, 1)
        series_index = {sm["series"]: index for index, sm in enumerate(series)}
        for e in elements:
            value = e["y_value"]
            x = left + series_index[e["series"]] * dx
            y = top + e["row_index"] * dy
            fraction = (value - low) / (high - low) if value is not None and high != low else 0.5
            color = MISSING_COLOR if e["masked"] else HEAT_COLORS[min(len(HEAT_COLORS) - 1, int(fraction * len(HEAT_COLORS)))]
            rect("cell", x, y, dx, dy, fill=color, data_masked=str(e["masked"]).lower(), **mark_attrs(e))
            if e["masked"] and dx >= 16 and dy >= point_size["tick"] + 2:
                label("missing-label", "N/A", x + dx / 2, y + dy / 2 + point_size["tick"] / 3, "tick", text_anchor="middle")
        for i, sm in enumerate(series):
            x = left + (i + 0.5) * dx
            line("tick", x, bottom, x, bottom + 3, stroke="#334155")
            label("heat-series", sm["label"], x, bottom + point_size["tick"] + 4, "tick",
                  text_anchor="middle", data_series=sm["series"])
        for i, value in enumerate(labels):
            y_tick(top + (i + 0.5) * dy, value)
        if values:
            step = min(18, (bottom - top - 28) / len(HEAT_COLORS)) if high != low else 12
            colors = HEAT_COLORS if high != low else (HEAT_COLORS[len(HEAT_COLORS) // 2],)
            label("heat-unit", chart_labels(spec, prov)["y-label"], right + 9, top - 5, "legend", max_width=w - right - 14)
            for i, color in enumerate(reversed(colors)):
                rect("heat-key", right + 10, top + i * step, 9, step, fill=color)
            label("heat-maximum", axis_number(high), right + 22, top + 8, "legend")
            if high != low:
                label("heat-minimum", axis_number(low), right + 22, top + len(colors) * step, "legend")
        if any(e["masked"] for e in elements):
            rect("missing-key", right + 10, bottom - 12, 9, 9, fill=MISSING_COLOR)
            label("missing-key-label", "N/A", right + 22, bottom - 4, "legend")
    else:
        baselines = defaultdict(float)
        cumulative = {}
        limits = []
        for e in elements:
            y = e["y_value"]
            key = (e["row_index"], y >= 0)
            base = baselines[key] if stacked else 0.0
            end = base + y if stacked else y
            if stacked:
                baselines[key] = end
            cumulative[e["element_id"]] = (base, end)
            err = e["err_value"] or 0.0
            limits.extend((end - err, end + err))

        low, high = chart_bounds(limits, zero=bars)
        x_low, x_high = chart_bounds([e["plot_x"] for e in elements]) if numeric_x else (-0.5, len(labels) - 0.5)

        def px(x):
            return left + (x - x_low) * (right - left) / (x_high - x_low)

        def py(y):
            return bottom - (y - low) * (bottom - top) / (high - low)

        for i in range(5):
            value = low + (high - low) * i / 4
            y = py(value)
            line("grid", left, y, right, y, stroke="#e5e7eb")
            y_tick(y, axis_number(value))
        if bars and low < 0 < high:
            line("zero", left, py(0), right, py(0), stroke="#64748b")

        if numeric_x:
            for i in range(5):
                value = x_low + (x_high - x_low) * i / 4
                x_tick(px(value), axis_number(value))
        else:
            for i, value in enumerate(labels):
                x_tick(px(i), value)

        slot = (right - left) / len(labels)
        bar_width = slot * 0.72 / (1 if stacked else len(series))
        by_series = defaultdict(list)
        for e in elements:
            by_series[e["series"]].append(e)
        for index, sm in enumerate(series):
            color = sm["color"]
            attrs = {"data_series": sm["series"]}
            points = by_series[sm["series"]]
            width_px = preset["line_width"] * font_scale
            if prov["chart_type"] == "line":
                segment = []
                previous = -2
                for e in points + [None]:
                    if e is None or e["row_index"] != previous + 1:
                        if len(segment) > 1:
                            node(layer, "polyline", "trajectory", points=" ".join(segment), fill="none",
                                 stroke=color, stroke_width=width_px, **attrs)
                        segment = []
                    if e is not None:
                        segment.append(f"{px(e['plot_x']):.10g},{py(e['y_value']):.10g}")
                        previous = e["row_index"]
            for e in points:
                eid = e["element_id"]
                x = px(e["plot_x"])
                base, end = cumulative[eid]
                if bars:
                    if not stacked:
                        x += (index - (len(series) - 1) / 2) * bar_width
                    rect("bar", x - bar_width * 0.46, min(py(base), py(end)), bar_width * 0.92,
                         abs(py(base) - py(end)), fill=color, **mark_attrs(e))
                else:
                    node(layer, "circle", "point", cx=x, cy=py(end), r=2.8, fill=color, **mark_attrs(e))
                if e["err_value"] is not None:
                    upper, lower = py(end + e["err_value"]), py(end - e["err_value"])
                    for x1, y1, x2, y2 in ((x, upper, x, lower), (x - 3, upper, x + 3, upper), (x - 3, lower, x + 3, lower)):
                        line("error-bar", x1, y1, x2, y2, stroke="#334155", data_element=eid, data_row_key=mark_attrs(e).get("data_row_key", ""))
            legend_y = top + 9 + index * (point_size["legend"] + 5)
            if bars:
                rect("legend-mark", right + 9, legend_y - 7, 10, 7, fill=color, **attrs)
            elif prov["chart_type"] == "scatter":
                node(layer, "circle", "legend-mark", cx=right + 14, cy=legend_y - 3, r=2.8, fill=color, **attrs)
            else:
                line("legend-mark", right + 9, legend_y - 3, right + 19, legend_y - 3, stroke=color, stroke_width=width_px, **attrs)
            label("legend-label", sm["label"], right + 23, legend_y, "legend", max_width=w - right - 27, **attrs)

        for ann in prov["annotations"]:
            label("annotation", ann["text"], px(float(ann["x"])), py(float(ann["y"])), "tick",
                  text_anchor="middle", font_weight="bold")

    line("axis", left, top, left, bottom, stroke="#334155")
    line("axis", left, bottom, right, bottom, stroke="#334155")
    return root


def managed_layer(root):
    return next((child for child in root if child.get("data-chart-role") == "layer"
                 and child.get("data-chart-version") == "1"), None)


def edit_bindings(root, fresh_root, *, before_root=None, rebind=False):
    """Merge owned geometry with an existing SVG while retaining user-authored nodes."""
    owned = managed_layer(root)
    if owned is None:
        raise ValueError("This SVG has no chart binding layer. Use ID-targeted restyle for an external SVG.")
    fresh = managed_layer(fresh_root)
    if rebind:
        owned.set("data-source-sha256", fresh.get("data-source-sha256"))
        fanout = defaultdict(list)
        for item in fresh:
            if item.get("data-row-key"):
                fanout[(item.get("data-chart-role"), item.get("data-row-key"))].append(item)
        tail_nodes = []
        insertion = None
        for child in list(owned):
            if not child.get("data-chart-role"):
                continue
            if insertion is None:
                insertion = list(owned).index(child)
            matches = fanout.get((child.get("data-chart-role"), child.get("data-row-key")))
            target = matches.pop(0) if matches else None
            for inner in child:
                preserved = copy.deepcopy(inner)
                if target is not None and local_name(inner.tag) in {"title", "desc"}:
                    target.append(preserved)
                else:
                    if local_name(inner.tag) in {"title", "desc"}:
                        preserved.set("data-unbound-annotation", child.get("data-row-key", ""))
                    tail_nodes.append(preserved)
            owned.remove(child)
        offset = insertion if insertion is not None else 0
        owned[offset:offset] = [*fresh, *tail_nodes]
        owned.set("font-family", fresh.get("font-family"))
        return

    previous = managed_layer(before_root)
    if previous.get("font-family") != fresh.get("font-family"):
        owned.set("font-family", fresh.get("font-family"))

    def key(el):
        return el.get("data-chart-role"), el.get("data-series")

    desired = {key(el): el for el in fresh}
    before = {key(el): el for el in previous}
    mutable_attributes = ("fill", "stroke", "stroke-width", "font-size", "font-family")
    label_roles = {"title", "x-label", "y-label", "heat-unit", "legend-label", "heat-series"}
    for child in owned:
        role, series = key(child)
        old = before.get((role, series))
        template = desired.get((role, series))
        if old is None or template is None:
            continue
        if role in label_roles and old.text != template.text:
            if any(local_name(inner.tag) == "tspan" for inner in child):
                raise ValueError(f"SVG label {role!r} has custom tspans. Edit the tspan by ID.")
            child.text = template.text
        for attr in mutable_attributes:
            if old.get(attr) != template.get(attr) and template.get(attr) is not None:
                set_presentation(child, attr, template.get(attr))


def presentation(element, key):
    style = element.get("style", "")
    overrides = re.findall(rf"(?:^|;)\s*{re.escape(key)}\s*:\s*([^;]+)", style)
    return overrides[-1].split("!important", 1)[0].strip() if overrides else element.get(key, "")


def set_presentation(element, key, value):
    # Inline CSS wins over presentation attributes. Update any existing declaration.
    style = element.get("style", "")
    updated, count = re.subn(rf"(^|;)\s*{re.escape(key)}\s*:[^;]*", lambda match: f"{match[1]}{key}:{value}", style)
    if count:
        element.set("style", updated)
    element.set(key, value)


def apply_svg_edits(root, edits):
    by_id = defaultdict(list)
    for element in root.iter():
        if element.get("id"):
            by_id[element.get("id")].append(element)
    allowed = {"fill", "stroke", "font-family", "font-size", "font-weight", "text"}
    for element_id, changes in edits.items():
        if len(by_id[element_id]) != 1:
            raise ValueError(f"SVG edit target must have a unique existing id: {element_id!r}")
        element = by_id[element_id][0]
        for key, value in changes.items():
            if key not in allowed or not isinstance(value, (str, int, float)):
                raise ValueError(f"Unsupported SVG edit: {key!r}")
            if key == "text":
                if local_name(element.tag) not in {"text", "tspan"} or any(local_name(child.tag) == "tspan" for child in element):
                    raise ValueError(f"Target a simple text node or individual tspan: {element_id!r}")
                element.text = str(value)
            else:
                set_presentation(element, key, str(value))
