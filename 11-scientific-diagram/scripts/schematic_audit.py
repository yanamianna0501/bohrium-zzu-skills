#!/usr/bin/env python3
"""Audit diagram semantics, source evidence, editability, and delivered previews."""

from __future__ import annotations

import argparse
from itertools import combinations
import json
import math
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from drawio_schematic import drawio_snapshot
from schematic_exports import probe_environment, sha256, svg_dimensions, verify_exports, viewbox
from schematic_sources import read_source
from schematic_svg_edit import EDGE_STYLE, edge_shape, geometric_direction, index_svg, labels, legend_id, node_shape, semantic_snapshot, svg_style
from svg_schematic_common import (
    boxes_overlap, confined_file, discover_inputs, estimate_text_bbox, load_svg, local_name,
    norm_space, read_json, validate_output_contract, visible_text, write_json,
)

MEASUREMENT = re.compile(
    r"(?<![\w.])([−+-]?\d+(?:[.,]\d+)?(?:[eE][+-]?\d+)?)\s*"
    r"(mg/mL|g/L|µg/mL|μg/mL|µM|μM|uM|mM|nM|mL|µL|μL|nm|µm|μm|um|mm|cm|ms|min|s|h|°\s*C|K|kPa|MPa|%|Hz)(?!\w)"
)
POLARITY = {
    "causal": ("", "url(#arrow-causal)"), "activation": ("", "url(#arrow-activate)"),
    "sequential": ("", "url(#arrow-causal)"), "inhibition": ("", "url(#arrow-inhibit)"),
    "bidirectional": ("url(#arrow-bidir-start)", "url(#arrow-bidir-end)"),
    "binding": ("url(#marker-bind)", "url(#marker-bind)"), "parallel": ("", ""),
    "containment": ("", ""), "uncertain": ("", "url(#arrow-uncertain)"),
}


def finding(items: list, code: str, message: str, **details) -> None:
    items.append({"code": code, "message": message, **details})


def _visible(element: ET.Element, parents: dict) -> bool:
    while element is not None:
        if local_name(element) in {"defs", "symbol", "marker", "clipPath", "mask", "pattern"}:
            return False
        if svg_style(element, "display") == "none" or svg_style(element, "visibility") in {"hidden", "collapse"} or svg_style(element, "opacity") in {"0", "0.0"}:
            return False
        element = parents.get(element)
    return True


def _inherited(element: ET.Element, attr: str, parents: dict) -> str:
    while element is not None:
        value = svg_style(element, attr)
        if value and value != "inherit":
            return value
        element = parents.get(element)
    return ""


def _layout(root: ET.Element, parents: dict, result: dict, env: dict, issues: list, warnings: list, degradations: list) -> int:
    try:
        vb_x, vb_y, vb_w, vb_h = viewbox(root)
        physical_width = svg_dimensions(root)[0][0]
    except ValueError as exc:
        finding(issues, "missing_viewbox", str(exc))
        return 0

    profile = result.get("journal") or {}
    required_font = profile.get("font_family") if isinstance(profile, dict) else None
    required_font = required_font.casefold() if isinstance(required_font, str) else None
    known_fonts = {font.casefold() for font in env["fonts"]}
    stacks = set()
    text_boxes = []
    estimated = 0
    for element in labels(root):
        txt = norm_space(visible_text(element))
        if not txt or not _visible(element, parents):
            continue
        estimated += 1
        element_id = element.get("id", f"text@{estimated}")
        stack = tuple(font.strip(" \"'").casefold() for font in _inherited(element, "font-family", parents).split(",") if font.strip())
        if stack:
            stacks.add(stack)
        if required_font and required_font not in stack:
            finding(issues, "journal_font_not_used", f"Text must declare journal font {required_font}", id=element_id)
        if not {"x", "y"} <= element.attrib.keys() or any(local_name(child) == "textPath" for child in element):
            continue
        ancestor = element
        while ancestor is not None and not ancestor.get("transform"):
            ancestor = parents.get(ancestor)
        if ancestor is not None:
            warnings.append({"code": "transformed_text_geometry", "id": element_id, "message": "Review transformed text placement in the rendered preview"})
            continue
        try:
            size_token = _inherited(element, "font-size", parents) or "16"
            size = float(size_token.removesuffix("px").removesuffix("pt"))
            if size_token.endswith("pt"):
                size *= 96 / 72
            x, y = (float(re.split(r"[,\s]+", element.get(attr).strip())[0]) for attr in ("x", "y"))
            if not all(map(math.isfinite, (size, x, y))) or size <= 0:
                raise ValueError("Nonfinite or nonpositive text geometry")
        except ValueError:
            finding(warnings, "text_geometry_unverified", "Review this text position in the rendered preview", id=element_id)
            continue
        bbox = estimate_text_bbox(txt, x, y, size, _inherited(element, "text-anchor", parents))
        text_boxes.append((element_id, txt, bbox))
        points = size * physical_width * 72 / vb_w
        if points < 8:
            finding(warnings, "tiny_font", f"Estimated physical font size is {points:.1f} pt", id=element_id)
        if bbox[0] < vb_x - 2 or bbox[1] < vb_y - 2 or bbox[2] > vb_x + vb_w + 2 or bbox[3] > vb_y + vb_h + 2:
            finding(issues, "viewbox_clipping", f"Text {txt!r} exceeds viewBox bounds", id=element_id, bbox=[round(v, 1) for v in bbox])

    for (id_a, txt_a, box_a), (id_b, txt_b, box_b) in combinations(text_boxes, 2):
        if boxes_overlap(box_a, box_b, pad=1.5):
            finding(issues, "text_overlap", f"Estimated text collision between {txt_a!r} and {txt_b!r}", ids=[id_a, id_b])
    if not estimated:
        finding(issues, "no_editable_text", "SVG contains no visible editable <text> labels")
    if env["font_probe_error"]:
        finding(degradations, "fonts_unverified", env["font_probe_error"])
    else:
        generic = {"serif", "sans-serif", "monospace", "system-ui", "cursive", "fantasy"}
        for stack in sorted(stacks):
            named = set(stack) - generic
            if named and not named & known_fonts:
                finding(degradations, "font_unavailable", f"No named fallback installed for {', '.join(stack)}")
        if required_font and required_font not in known_fonts:
            finding(issues, "journal_font_unavailable", f"Journal font {required_font} is not installed")
    return estimated


def _legend(ids: dict, snapshot: list[dict], issues: list, warnings: list) -> None:
    nodes, edges, legend = (ids.get(f"layer-{name}") for name in ("nodes", "edges", "legend"))
    if nodes is None and edges is None:
        return
    fill_styles = lambda element: tuple(svg_style(element, key).lower() for key in ("fill", "stroke"))
    edge_styles = lambda element: tuple(svg_style(element, key).lower() for key in EDGE_STYLE)
    available_fills = {fill_styles(el) for el in nodes.iter() if local_name(el) == "rect"} if nodes is not None else set()
    available_edges = {edge_styles(el) for el in edges.iter() if local_name(el) in {"line", "path", "polyline"}} if edges is not None else set()
    if legend is None:
        if available_fills or available_edges:
            finding(issues, "missing_legend_layer", "Encoded layers have no corresponding legend layer")
        return

    legend_fills = {fill_styles(el) for el in legend.iter() if local_name(el) == "rect" and el.get("id") != "legend-box"}
    legend_edges = {edge_styles(el) for el in legend.iter() if local_name(el) in {"line", "path", "polyline"}}
    for style in sorted(available_fills - legend_fills):
        finding(issues, "legend_fill_mismatch", f"Canvas node style {style} does not occur in the legend")
    for style in sorted(available_edges - legend_edges):
        finding(issues, "legend_edge_mismatch", f"Canvas edge style {style} does not occur in the legend")
    for style in sorted(legend_fills - available_fills):
        finding(warnings, "unused_legend_fill", f"Legend style {style} does not occur on the canvas")
    for record in snapshot:
        element = ids[record["svg_id"]]
        if record["kind"] == "node" and record.get("category"):
            swatch = ids.get(f"legend-cat-{legend_id(record['category'])}")
            shape = node_shape(element)
            if swatch is not None and (shape is None or fill_styles(shape) != fill_styles(swatch)):
                finding(issues, "legend_category_mismatch", "Node style differs from the swatch for its category", id=record["id"])
        if record["kind"] == "edge" and record.get("relation"):
            swatch = ids.get(f"legend-rel-{record['relation']}")
            shape = edge_shape(element)
            if swatch is not None and (shape is None or edge_styles(shape) != edge_styles(swatch)):
                finding(issues, "legend_relation_mismatch", "Edge style differs from the swatch for its relation", id=record["id"])


def _compare_svg(root: ET.Element, ids: dict, parents: dict, result: dict, issues: list, warnings: list) -> dict:
    snapshot = semantic_snapshot(root)
    by_id = {record["svg_id"]: record for record in snapshot}
    expected = result.get("expected_svg", [])
    if not isinstance(expected, list):
        finding(issues, "invalid_semantic_record", "expected_svg must be an array")
        expected = []
    for record in expected:
        if not isinstance(record, dict) or "svg_id" not in record:
            finding(issues, "invalid_semantic_record", "Expected SVG identifier is missing")
            continue
        current = by_id.get(record["svg_id"])
        if current is None:
            finding(issues, "missing_semantic_element", "Expected element is missing or has lost its identifier", id=record["svg_id"])
            continue
        for keys, code, message in (
            (("id", "kind"), "semantic_id_mismatch", "Element's semantic identifier changed"),
            (("label",), "semantic_label_mismatch", "Editable label diverges from the expected label"),
            (("source", "target", "geometry"), "edge_direction_mismatch", "Edge endpoints or directed geometry changed"),
            (("relation", "markers"), "edge_polarity_mismatch", "Relation type or marker shape changed"),
            (("style", "category"), "semantic_style_mismatch", "Element style or category changed"),
        ):
            if any(key in record and record[key] != current.get(key) for key in keys):
                finding(issues, code, message, id=record["svg_id"])
    if expected:
        expected_ids = {record.get("svg_id") for record in expected if isinstance(record, dict)}
        for svg_id in sorted(by_id.keys() - expected_ids):
            finding(issues, "unexpected_semantic_element", "Element is absent from the expected diagram", id=svg_id)
    nodes = {record["id"]: ids[record["svg_id"]] for record in snapshot if record["kind"] == "node"}
    semantic_keys = set()
    for rec in snapshot:
        key = (rec["kind"], rec["id"])
        if key in semantic_keys:
            finding(issues, "duplicate_semantic_id", "Repeated semantic identifier", id=rec["id"], kind=rec["kind"])
        semantic_keys.add(key)
        element = ids[rec["svg_id"]]
        if rec.get("label") and not any(_visible(label, parents) and norm_space(visible_text(label)) for label in labels(element)):
            finding(issues, "missing_editable_label", "Element label must be visible editable text", id=rec["id"])
        if rec["kind"] == "edge":
            source, target = nodes.get(rec.get("source")), nodes.get(rec.get("target"))
            if source is None or target is None or edge_shape(element) is None:
                finding(issues, "edge_endpoint_missing", "Edge references a missing node or has no route", id=rec["id"])
            elif geometric_direction(element, source, target, parents) is False:
                finding(issues, "edge_direction_mismatch", "Rendered route ends near the opposite terminals", id=rec["id"])
            markers = rec.get("markers", {})
            if any(marker is None for marker in markers.values()):
                finding(issues, "edge_marker_missing", "Edge references an undefined SVG marker", id=rec["id"])
            style = rec.get("style", {})
            arrows = style.get("marker-start", ""), style.get("marker-end", "")
            relation = rec.get("relation")
            if relation in POLARITY and arrows != POLARITY[relation]:
                declared_markers = {marker for pair in POLARITY.values() for marker in pair}
                if set(arrows) <= declared_markers or not all(arrows[i] or not marker for i, marker in enumerate(POLARITY[relation])):
                    finding(issues, "edge_polarity_mismatch", "Start/end markers contradict the declared relation", id=rec["id"])
                else:
                    finding(warnings, "custom_edge_marker", "Confirm the imported marker polarity in the preview", id=rec["id"])
    _legend(ids, snapshot, issues, warnings)
    return {(rec["kind"], rec["id"]): ids[rec["svg_id"]] for rec in snapshot}


def _measurement_tokens(text: str) -> set[tuple[str, str]]:
    return {(number, re.sub(r"\s+", "", unit)) for number, unit in MEASUREMENT.findall(norm_space(text))}


def _check_evidence(input_dir: Path, provenance: object, elements: dict, ids: dict, parents: dict,
                    is_drawio: bool, issues: list, warnings: list, degradations: list) -> int:
    if not isinstance(provenance, list) or not provenance:
        finding(issues, "missing_provenance", "result.json must contain nonempty provenance_records")
        return 0
    sources = {}
    anchored = set()
    for rec in provenance:
        if not isinstance(rec, dict):
            finding(issues, "invalid_provenance", "Each provenance record must be an object")
            continue
        element_id = rec.get("id")
        kind = rec.get("kind")
        if not isinstance(element_id, str) or not isinstance(kind, str):
            finding(issues, "invalid_provenance", "Provenance requires string id and kind")
            continue
        key = (kind, element_id)
        src = rec.get("source_file", rec.get("source_ref"))
        quote = rec.get("quote")
        if not isinstance(src, str) or not src.strip() or not isinstance(quote, str) or not norm_space(quote):
            finding(issues, "unanchored_provenance", "Provenance requires source_file and a nonempty quote", id=element_id)
            continue
        if src not in sources:
            try:
                sources[src] = [norm_space(page) for page in read_source(input_dir, src)]
            except FileNotFoundError as exc:
                sources[src] = exc
            except (ValueError, OSError) as exc:
                sources[src] = exc
        pages = sources[src]
        if isinstance(pages, FileNotFoundError):
            finding(issues, "source_file_missing", str(pages), id=element_id, source_file=src)
            continue
        if isinstance(pages, Exception):
            finding(degradations, "source_unreadable", str(pages), id=element_id, source_file=src)
            continue
        page = rec.get("page")
        if page is not None:
            if type(page) is not int or not 1 <= page <= len(pages):
                finding(issues, "source_page_invalid", "Declared source page is out of range", id=element_id, source_file=src)
                continue
            pages = [pages[page - 1]]
            if not pages[0] and Path(src).suffix.lower() == ".pdf":
                finding(degradations, "source_unreadable", "Declared PDF page has no extractable text", id=element_id, source_file=src)
                continue
        if not any(norm_space(quote) in text for text in pages):
            finding(issues, "quote_not_in_source", f"Quote is absent from declared source {src}", id=element_id, source_file=src)
        else:
            anchored.add(key)

        element = elements.get(key)
        identifier = rec.get("label_id", rec.get("svg_id"))
        if identifier is not None:
            if not isinstance(identifier, str):
                finding(issues, "invalid_provenance", "svg_id and label_id must be strings", id=element_id)
                continue
            element = ids.get(identifier)
        elif element is None and not is_drawio:
            prefix = {"node": "node", "container": "container", "edge": "edge", "annotation": "ann"}.get(rec.get("kind"))
            element = ids.get(f"{prefix}-{element_id}", ids.get(element_id))
        if isinstance(element, ET.Element):
            actual = norm_space(" ".join(visible_text(label) for label in labels(element) if _visible(label, parents)))
        elif isinstance(element, dict):
            actual = norm_space(element["label"])
        elif isinstance(rec.get("label"), str) and rec["label"]:
            finding(issues, "missing_semantic_element", "Provenance target is absent from the diagram", id=element_id)
            continue
        else:
            continue

        if "label" in rec and isinstance(rec["label"], str) and actual != norm_space(rec["label"]):
            finding(issues, "semantic_label_mismatch", f"Expected element label {rec['label']!r}, found {actual!r}", id=element_id)
        if rec.get("kind") == "edge":
            values = element if isinstance(element, dict) else {key: element.get(f"data-{key}") for key in ("source", "target", "relation")}
            for field in ("source", "target", "relation"):
                if field in rec and rec[field] != values.get(field):
                    finding(issues, "edge_polarity_mismatch" if field == "relation" else "edge_direction_mismatch",
                            f"Edge {field} diverges from the source record", id=element_id)
        tokens = _measurement_tokens(actual)
        source_tokens = set().union(*(_measurement_tokens(text) for text in pages))
        for number, unit in sorted(tokens - source_tokens):
            finding(issues, "untraced_measurement", f"{number} {unit} is absent from the declared source {src}", id=element_id)
        if rec.get("unit") and rec.get("value") is not None:
            expression = rf"(?<![\w.]){re.escape(norm_space(rec['value']))}\s*{re.escape(norm_space(rec['unit']))}(?!\w)"
            if not re.search(expression, actual):
                finding(issues, "missing_measurement", "Declared value and unit do not both appear on the element", id=element_id)
            if not any(re.search(expression, text) for text in pages):
                finding(issues, "untraced_measurement", "Declared value and unit are absent from the declared source", id=element_id)
    for key, element in elements.items():
        if key[0] == "legend" or key in anchored:
            continue
        text = element["label"] if isinstance(element, dict) else " ".join(visible_text(t) for t in labels(element))
        if _measurement_tokens(text):
            finding(degradations, "measurement_source_unverified", "Measurement has no verified element-specific source", id=key[1])
    return len(provenance)


def audit_svg_and_result(input_dir: Path, svg_path: Path | None, result_path: Path, *, resources: Path | None = None) -> dict:
    issues, warnings, degradations = [], [], []
    info = discover_inputs(input_dir)
    if info["case_error"]:
        finding(issues, "case_invalid", info["case_error"])
    try:
        result = read_json(result_path)
    except (OSError, ValueError) as exc:
        finding(issues, "invalid_result", str(exc))
        return {"status": "failed", "issues": issues, "warnings": warnings, "degradations": degradations}
    issues.extend(validate_output_contract(result, info["case"], result_path.parent))

    env = probe_environment(input_dir, resources)
    exports = result.get("exports")
    exports = exports if isinstance(exports, dict) else {}
    drawio = exports.get("drawio")
    native_source = confined_file(result_path.parent, drawio) if isinstance(drawio, str) else None
    if svg_path is None and isinstance(exports.get("svg"), str):
        svg_path = confined_file(result_path.parent, exports["svg"])
    if not isinstance(drawio, str) and svg_path is None:
        finding(issues, "missing_svg", "Supply an SVG or declare a native draw.io source")

    svg_elements, editable_text, paths, ids, parents = {}, 0, 0, {}, {}
    if svg_path is not None:
        try:
            root = load_svg(svg_path)
            ids, parents = index_svg(root)
        except (OSError, ValueError, ET.ParseError) as exc:
            finding(issues, "invalid_svg_xml", str(exc))
            svg_path = None
        else:
            editable_text = _layout(root, parents, result, env, issues, warnings, degradations)
            paths = sum(local_name(el) == "path" for el in root.iter())
            svg_elements = _compare_svg(root, ids, parents, result, issues, warnings)

    if isinstance(drawio, str):
        if native_source is None:
            finding(issues, "missing_drawio", "Declared native draw.io source is missing")
        else:
            try:
                page = (result.get("layout_summary") or {}).get("page")
                cells = drawio_snapshot(native_source, page)
                if "expected_drawio" in result and cells != result["expected_drawio"]:
                    finding(issues, "drawio_semantics_mismatch", "Native draw.io labels, style or endpoints differ from the edited graph")
                svg_elements = {(("edge" if cell["edge"] == "1" else "node"), cell_id): cell for cell_id, cell in cells.items()}
                if not any(cell["label"].strip() for cell in cells.values()):
                    finding(issues, "no_editable_labels_drawio", "Native draw.io graph has no editable labels")
            except (OSError, ValueError, AttributeError, ET.ParseError) as exc:
                finding(issues, "invalid_drawio_xml", str(exc))
        if svg_path is None:
            finding(degradations, "missing_svg_preview", "Native draw.io is retained with no SVG preview")

    diff = result.get("edit_diff")
    edited_path = native_source or svg_path
    if isinstance(diff, dict) and edited_path is not None and diff.get("after_sha256") != sha256(edited_path):
        finding(issues, "edit_receipt_mismatch", "Edited file does not match the recorded version")
    provenance_checked = _check_evidence(input_dir, result.get("provenance_records"), svg_elements, ids, parents,
                                         isinstance(drawio, str), issues, warnings, degradations)
    artifact_checks = verify_exports(svg_path, native_source, result, result_path.parent, env, issues, degradations)
    return {
        "status": "failed" if issues else "partial" if degradations else "passed",
        "text_elements": editable_text, "path_elements": paths, "provenance_checked": provenance_checked,
        "cjk_fonts_detected": len(env["cjk_fonts"]), "artifact_checks": artifact_checks,
        "issues": issues, "warnings": warnings, "degradations": degradations,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit scientific schematic sources, result contract and rendered previews.")
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--svg", type=Path, help="SVG to audit (default: read the SVG path from exports)")
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--resources", type=Path)
    args = parser.parse_args()

    report = audit_svg_and_result(args.input_dir, args.svg, args.result, resources=args.resources)
    if args.report:
        write_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["status"] == "failed" else 2 if report["status"] == "partial" else 0


if __name__ == "__main__":
    raise SystemExit(main())
