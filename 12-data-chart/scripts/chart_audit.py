#!/usr/bin/env python3
"""Audit source-scoped bindings, SVG editability, export freshness, and result contracts."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

from chart_common import (
    discover_inputs, load_table, norm_space, probe_environment, read_json, scoped_path,
    sha256_file, to_float, validate_output_contract, write_json,
)
from chart_exports import check_previews
from chart_svg import MISSING_COLOR, local_name, managed_layer, presentation, read_svg


def _loc(record, default):
    return record.get("source_file", default), record.get("row_index"), record.get("y_col")


def _audit_sources(prov, input_dir, error):
    default = prov.get("data_file")
    requires_scoped_source = "sources" in prov
    registry = prov.get("sources", {})
    if not isinstance(registry, dict):
        error("invalid_source_registry")
        return
    if default and default not in registry:
        registry = {**registry, default: {"sha256": prov.get("data_sha256"), "row_count": prov.get("row_count")}}
    if not registry:
        error("missing_data_file")
    tables = {}
    for source, metadata in registry.items():
        try:
            path = scoped_path(input_dir, source)
            digest = sha256_file(path)
            cols, rows = load_table(path)
            if digest != sha256_file(path):
                raise ValueError("Source changed while validating")
            tables[source] = cols, rows
        except (OSError, ValueError) as exc:
            error("missing_data_file", source_file=source, message=str(exc))
            continue
        if metadata.get("sha256") != digest or source == default and prov.get("data_sha256") != digest:
            error("data_hash_mismatch", source_file=source, expected=digest, recorded=metadata.get("sha256"))
        if metadata.get("row_count") != len(rows) or source == default and prov.get("row_count") != len(rows):
            error("row_count_mismatch", source_file=source, expected=len(rows))

    eids = Counter(el.get("element_id") for el in prov.get("elements", []))
    for eid, count in eids.items():
        if not eid or count > 1:
            error("duplicate_or_missing_element_id", element=eid, count=count)

    heatmap = prov.get("chart_type") == "heatmap"
    numeric_x = prov.get("chart_type") == "scatter" or prov.get("x_scale") == "numeric"
    series = {}
    for entry in prov.get("series", []):
        key = entry.get("source_file", default), entry.get("series")
        if key in series or requires_scoped_source and not entry.get("source_file"):
            error("invalid_scoped_series", source_file=key[0], series=key[1])
        series[key] = entry
    groups = {
        "elements": defaultdict(list), "missing_rows": defaultdict(list), "missing_errors": defaultdict(list),
    }
    for kind, records in groups.items():
        for record in prov.get(kind, []):
            if requires_scoped_source and not record.get("source_file"):
                error("missing_source_file", record_list=kind, element=record.get("element_id"))
            source, index, yc = loc = _loc(record, default)
            records[loc].append(record)
            if source not in tables:
                error("unregistered_source_file", source_file=source, element=record.get("element_id"))
                continue
            cols, rows = tables[source]
            xc, ec = record.get("x_col"), record.get("err_col")
            if type(index) is not int or not 0 <= index < len(rows):
                error("invalid_row_index", source_file=source, row_index=index)
                continue
            config = series.get((source, yc))
            if xc not in cols or xc != prov.get("x_col") or yc not in cols or not config:
                error("source_column_mismatch", source_file=source, row_index=index, x_col=xc, y_col=yc)
                continue
            row = rows[index]
            x_raw = row.get(xc, "")
            xn, y = to_float(x_raw), to_float(row.get(yc))
            invalid_x = numeric_x and xn is None
            if record.get("x_value") != x_raw:
                error("x_value_mismatch", source_file=source, row_index=index, expected=x_raw)
            if kind == "missing_rows":
                if (not invalid_x and y is not None or record.get("masked") is not heatmap
                        or record.get("disposition") != ("masked" if heatmap else "excluded")
                        or record.get("reason") != ("invalid_x" if invalid_x else "missing_or_non_numeric")):
                    error("invalid_exclusion", source_file=source, row_index=index)
                continue
            if ec != config.get("err_col") or ec and ec not in cols:
                error("error_column_mismatch", source_file=source, row_index=index, err_col=ec)
            source_err = to_float(row.get(ec)) if ec else None
            expected_err = source_err if source_err is not None and source_err >= 0 else None
            if kind == "missing_errors":
                expected_reason = "negative_error" if source_err is not None else "missing_or_non_numeric_error"
                points = groups["elements"].get(loc, [])
                if (not ec or expected_err is not None or record.get("reason") != expected_reason
                        or not any(record.get("element_id") == element.get("element_id") for element in points)):
                    error("invalid_missing_error", source_file=source, row_index=index, err_col=ec)
                continue
            plottable = not invalid_x and (y is not None or heatmap)
            y_value = record.get("y_value")
            plot_x = record.get("plot_x")
            err_value = record.get("err_value")
            if not plottable:
                error("invalid_plotted_row", source_file=source, row_index=index, element=record.get("element_id"))
            if y_value != y or type(y_value) is bool or record.get("masked") is not (heatmap and y is None):
                error("value_mismatch", source_file=source, row_index=index, element=record.get("element_id"), expected=y)
            if plot_x != (xn if numeric_x else index) or type(plot_x) is bool:
                error("plot_x_mismatch", source_file=source, row_index=index, element=record.get("element_id"))
            if err_value != expected_err or type(err_value) is bool:
                error("error_value_mismatch", source_file=source, row_index=index, element=record.get("element_id"))
            if record.get("series") != yc or any(record.get(key) != config.get(key) for key in ("color", "label")):
                error("series_binding_mismatch", source_file=source, row_index=index, element=record.get("element_id"))

    for (source, col), config in series.items():
        if source not in tables:
            error("unregistered_source_file", source_file=source, series=col)
            continue
        cols, rows = tables[source]
        xc, ec = prov.get("x_col"), config.get("err_col")
        if col not in cols or xc not in cols or ec and ec not in cols:
            error("source_column_mismatch", source_file=source, x_col=xc, y_col=col, err_col=ec)
            continue
        plotted = 0
        for i, row in enumerate(rows):
            loc = (source, i, col)
            missing = to_float(row.get(col)) is None or numeric_x and to_float(row.get(xc)) is None
            draw = not missing or heatmap
            plotted += draw
            err = to_float(row.get(ec)) if ec else None
            expectations = {"elements": draw, "missing_rows": missing, "missing_errors": draw and bool(ec) and (err is None or err < 0)}
            for kind, required in expectations.items():
                if len(groups[kind].get(loc, [])) != int(required):
                    error("source_coverage_mismatch", source_file=source, row_index=i, y_col=col, record_list=kind)
        if config.get("point_count") != plotted:
            error("series_count_mismatch", source_file=source, series=col)


def _audit_svg(root, prov, error, warn):
    text_nodes = [norm_space("".join(el.itertext())) for el in root.iter() if local_name(el.tag) == "text"]
    text_nodes = [value for value in text_nodes if value]
    if not text_nodes:
        error("no_editable_text", message="SVG needs native text elements.")
    if prov.get("mapping_status") == "unverified_external_svg":
        warn("unverified_external_svg_mapping", message="Review the source-to-mark mapping of the external SVG manually.")
        return len(text_nodes)

    layer = managed_layer(root)
    if layer is None:
        error("missing_svg_bindings")
    elif layer.get("data-source-sha256") != prov.get("data_sha256"):
        error("stale_svg_source", message="The SVG binding points to a different source table version.")
    by_role = defaultdict(list)
    by_id = defaultdict(list)
    errors = Counter()
    for element in layer if layer is not None else []:
        role = element.get("data-chart-role")
        by_role[role].append(element)
        if element.get("id"):
            by_id[element.get("id")].append(element)
        if role == "error-bar":
            errors[element.get("data-element")] += 1

    def label(role, expected):
        texts = [norm_space("".join(el.itertext())) for el in by_role[role] if local_name(el.tag) == "text"]
        return any(norm_space(expected) in value for value in texts)

    for field, role in (("x_label", "x-label"), ("x_unit", "x-label"), ("y_label", "y-label"), ("y_unit", "y-label")):
        if prov.get(field) and not label(role, prov[field]):
            error(f"missing_{field}", expected=prov[field])

    chart_type = prov.get("chart_type")
    expected_role = {"scatter": "point", "line": "point", "heatmap": "cell"}.get(chart_type, "bar")
    expected_tag = "circle" if expected_role == "point" else "rect"
    expected_elements = {element.get("element_id"): element for element in prov.get("elements", [])}
    for eid, record in expected_elements.items():
        matches = by_id.get(eid, [])
        if (len(matches) != 1 or matches[0].get("data-chart-role") != expected_role
                or local_name(matches[0].tag) != expected_tag):
            error("missing_or_wrong_svg_mark", element=eid)
        else:
            mark = matches[0]
            if expected_role == "cell":
                if record.get("masked"):
                    if mark.get("data-masked") != "true" or presentation(mark, "fill") != MISSING_COLOR:
                        error("missing_heatmap_mask", element=eid)
                elif mark.get("data-masked") != "false" or presentation(mark, "fill") == MISSING_COLOR:
                    error("unexpected_heatmap_mask", element=eid)
            elif mark.get("data-series") != record.get("series") or presentation(mark, "fill").lower() != record.get("color", "").lower():
                error("svg_mark_series_mismatch", element=eid)
        if errors[eid] != (3 if record.get("err_value") is not None else 0):
            error("svg_error_bar_mismatch", element=eid)
    for mark in by_role["point"] + by_role["cell"] + by_role["bar"]:
        if mark.get("id") not in expected_elements:
            error("unbound_svg_mark", element=mark.get("id"))
    if chart_type == "heatmap" and any(e.get("masked") for e in expected_elements.values()):
        if not label("missing-key-label", "N/A"):
            error("missing_heatmap_legend")
    for series in prov.get("series", []):
        name = series["series"]
        role = "heat-series" if chart_type == "heatmap" else "legend-label"
        labels = [norm_space("".join(el.itertext())) for el in by_role[role] if el.get("data-series") == name]
        if norm_space(series["label"]) not in labels:
            error("missing_series_legend_label", series=name, label=series["label"])
        if chart_type != "heatmap":
            colors = {(presentation(el, "fill") or presentation(el, "stroke")).lower() for el in by_role["legend-mark"] if el.get("data-series") == name}
            if series["color"].lower() not in colors:
                error("series_color_mismatch", series=name, expected_color=series["color"])
    return len(text_nodes)


def audit_chart(input_dir: Path, result_path: Path, provenance_path: Path | None = None, resources: Path | None = None) -> dict:
    issues, warnings = [], []

    def error(code, **context):
        issues.append({"code": code, **context})

    def warn(code, **context):
        warnings.append({"code": code, **context})

    report = {"issues": issues, "warnings": warnings, "export_checks": {"visual_parity": "unverified"}}

    def finish():
        return {**report, "status": "failed" if issues else "passed"}

    info = discover_inputs(input_dir)
    if info["case_error"]:
        error("case_invalid", message=info["case_error"])
    try:
        result = read_json(result_path)
    except (OSError, ValueError) as exc:
        error("invalid_result", message=str(exc))
        return finish()
    issues.extend(validate_output_contract(result, info["case"], result_path.parent))
    try:
        declared_provenance = scoped_path(result_path.parent, result.get("provenance_map"))
        if provenance_path is not None and provenance_path.resolve() != declared_provenance:
            error("provenance_path_mismatch")
        provenance_path = provenance_path or declared_provenance
        prov = read_json(provenance_path)
    except (OSError, ValueError) as exc:
        error("missing_provenance", message=str(exc))
        return finish()
    try:
        _audit_sources(prov, input_dir, error)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        error("invalid_provenance", message=str(exc))
        return finish()
    report["elements_verified"] = len(prov.get("elements", []))
    report["mapping_status"] = prov.get("mapping_status")
    report["data_sha256"] = prov.get("data_sha256")
    if any(s.get("err_col") for s in prov.get("series", [])) and str(prov.get("error_semantics", "")).lower() in {"", "unspecified", "unknown"}:
        warn("unspecified_error_semantics", message="Error bar interpretation requires source confirmation.")

    manifest = result.get("export_manifest") or {}
    if manifest.get("provenance_sha256") != sha256_file(provenance_path) or manifest.get("source_data_sha256") != prov.get("data_sha256"):
        error("stale_export_binding", message="The export manifest does not match current provenance or source data.")
    exports = result.get("exports") or {}
    paths = {}
    for kind in ("svg", "pdf", "png"):
        rel = exports.get(kind)
        if not rel:
            continue
        try:
            path = scoped_path(result_path.parent, rel)
            if not path.is_file():
                raise ValueError(f"Missing {kind} file: {rel}")
        except (OSError, ValueError) as exc:
            error(f"invalid_{kind}_export", message=str(exc))
            continue
        recorded = manifest.get("files", {}).get(kind, {})
        claimed_path = recorded.get("path")
        if claimed_path != rel or recorded.get("sha256") != sha256_file(path):
            error("stale_export", format=kind, path=rel)
        paths[kind] = path

    if "svg" not in paths:
        error("missing_svg_export")
        return finish()
    if manifest.get("source_svg_sha256") != sha256_file(paths["svg"]):
        error("stale_svg_export", message="SVG differs from the source used for the preview exports.")
    try:
        root = read_svg(paths["svg"])
    except (OSError, ET.ParseError, ValueError) as exc:
        error("invalid_svg_export", message=str(exc))
        return finish()
    report["svg_text_nodes"] = _audit_svg(root, prov, error, warn)

    if {"pdf", "png"} <= paths.keys():
        dpi = manifest.get("dpi")
        if type(dpi) is not int or dpi <= 0 or dpi != result.get("style_spec", {}).get("dpi"):
            error("invalid_export_dpi")
        else:
            env = probe_environment(input_dir, resources)
            from_pdf = manifest.get("render", {}).get("png_from_pdf")
            exact = from_pdf == "pdftoppm" and env["renderers"]["pdftoppm"]["available"] or (
                from_pdf == "pymupdf" and env["pymupdf"] and not env["renderers"]["pdftoppm"]["available"]
            )
            checks = check_previews(root, paths["pdf"], paths["png"], dpi, env, require_exact=exact)
            report["export_checks"] = checks
            for message in checks["errors"]:
                error("preview_parity_failed", message=message)
            for message in checks["unverified"]:
                warn("preview_check_unverified", message=message)
    elif result.get("run_status", {}).get("status") == "success" or {"pdf", "png"} & paths.keys():
        error("incomplete_preview_pair", message="Both PDF and PNG are required for a complete preview pair.")
    else:
        warn("previews_unavailable", message="The partial result has no PDF/PNG pair to compare.")
    return finish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--provenance", type=Path)
    parser.add_argument("--resources", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = audit_chart(args.input_dir, args.result, args.provenance, args.resources)
    if args.report:
        write_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
