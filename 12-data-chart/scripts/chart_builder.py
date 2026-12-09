#!/usr/bin/env python3
"""Profile source tables, build data charts, or edit and rebind an existing SVG."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

from chart_common import (
    JOURNAL_PRESETS, discover_inputs, load_table, probe_environment, profile_tables,
    read_json, scoped_path, sha256_file, to_float, validate_output_contract, write_json,
)
from chart_exports import export_previews
from chart_svg import STYLE_KEYS, apply_svg_edits, edit_bindings, managed_layer, read_svg, render_svg

CHART_TYPES = {"bar", "grouped_bar", "stacked_bar", "line", "scatter", "heatmap"}


def _preset(spec):
    name = spec.get("preset", "nature_single")
    if name not in JOURNAL_PRESETS:
        raise ValueError(f"Unknown journal preset: {name!r}")
    return {**JOURNAL_PRESETS[name], "name": name, **(spec.get("style_overrides") or {})}


def _build_provenance(spec, input_dir, preset):
    path = scoped_path(input_dir, spec["data_file"])
    source_file = path.relative_to(input_dir.resolve()).as_posix()
    source_hash = sha256_file(path)
    cols, rows = load_table(path)
    if source_hash != sha256_file(path):
        raise ValueError(f"Source changed while it was being read: {source_file}")
    chart_type = spec.get("chart_type", "grouped_bar")
    if chart_type not in CHART_TYPES:
        raise ValueError(f"Unsupported chart_type: {chart_type!r}")
    x_col, y_cols = spec["x_col"], spec["y_cols"]
    err_cols = spec.get("err_cols") or []
    if not rows or not y_cols or len(set(y_cols)) != len(y_cols):
        raise ValueError("A chart requires source rows and distinct y_cols.")
    if len(err_cols) > len(y_cols) or chart_type == "heatmap" and any(err_cols):
        raise ValueError("Match error columns to series. Heatmap error bars are unsupported.")
    missing_cols = set([x_col, *y_cols, *(col for col in err_cols if col)]) - set(cols)
    if missing_cols:
        raise ValueError(f"Missing source column(s) in {source_file}: {sorted(missing_cols)}")

    values = [row.get(x_col, "") for row in rows]
    numbers = [to_float(v) for v in values]
    requested_scale = spec.get("x_scale", "auto")
    if requested_scale not in {"auto", "numeric", "categorical"}:
        raise ValueError("x_scale must be auto, numeric, or categorical.")
    numeric = chart_type == "scatter" or chart_type == "line" and (
        requested_scale == "numeric" or requested_scale == "auto" and any(n is not None for n in numbers)
    )
    elements, series, missing_rows, missing_errors = [], [], [], []
    colors = spec.get("series_colors") or {}
    labels = spec.get("series_labels") or {}
    palette = preset["palette"]
    for index, yc in enumerate(y_cols):
        ec = err_cols[index] if index < len(err_cols) else None
        color = colors.get(yc) or palette[index % len(palette)]
        label = str(labels.get(yc, yc))
        start = len(elements)
        for row_index, (row, x_raw, x_number) in enumerate(zip(rows, values, numbers)):
            y = to_float(row.get(yc))
            error = to_float(row.get(ec)) if ec else None
            element_id = f"s{index}_r{row_index}"
            locator = {
                "source_file": source_file, "row_index": row_index, "x_col": x_col, "x_value": x_raw, "y_col": yc,
            }
            invalid_x = numeric and x_number is None
            if invalid_x or y is None:
                masked = chart_type == "heatmap"
                missing_rows.append({
                    **locator, "masked": masked,
                    "reason": "invalid_x" if invalid_x else "missing_or_non_numeric",
                    "disposition": "masked" if masked else "excluded",
                })
                if not masked:
                    continue
            if ec and (error is None or error < 0):
                missing_errors.append({
                    **locator, "element_id": element_id, "err_col": ec,
                    "reason": "negative_error" if error is not None else "missing_or_non_numeric_error",
                })
                error = None
            elements.append({
                **locator, "element_id": element_id, "series": yc, "label": label, "color": color,
                "plot_x": x_number if numeric else row_index,
                "y_value": y, "masked": y is None, "err_col": ec, "err_value": error,
                "unit": spec.get("y_unit", ""),
            })
        series.append({
            "source_file": source_file, "series": yc, "label": label, "color": color,
            "err_col": ec, "point_count": len(elements) - start,
        })
    return {
        "data_file": source_file, "data_sha256": source_hash, "row_count": len(rows),
        "sources": {source_file: {"sha256": source_hash, "row_count": len(rows)}},
        "chart_type": chart_type, "x_scale": "numeric" if numeric else "categorical", "x_values": values,
        "x_col": x_col, "x_label": spec.get("x_label", x_col), "x_unit": spec.get("x_unit", ""),
        "y_label": spec.get("y_label", ""), "y_unit": spec.get("y_unit", ""),
        "error_semantics": spec.get("error_semantics", "unspecified"),
        "sample_size": spec.get("sample_size", "unspecified"), "preset": preset["name"],
        "series": series, "elements": elements, "missing_rows": missing_rows, "missing_errors": missing_errors,
        "annotations": spec.get("significance", []),
    }


def _environment(args):
    return probe_environment(args.input_dir, args.resources)


def _case_payload(info):
    case = info["case"] or {}
    return {"case_id": case.get("case_id"), "output_contract": case.get("output_contract")}


def cmd_inspect(args):
    info = discover_inputs(args.input_dir)
    env = _environment(args)
    tables = profile_tables(args.input_dir)
    if args.profile_out:
        write_json(args.profile_out, {"inputs": info, "environment": env, "tables": tables})
    status = "indeterminate" if info["case_error"] else "partial"
    write_json(args.output, {
        **_case_payload(info), "editable_sources": [], "exports": {}, "provenance_map": None,
        "data_tables": tables, "environment_probe": env,
        "run_status": {"status": status, "reasons": [info["case_error"] or "Chart generation pending."]},
    })
    print(json.dumps({"status": status, "tables": len(tables), "matplotlib": env["matplotlib"]}, ensure_ascii=False))
    return 0


def _updated_spec(spec, args):
    if args.restyle is None:
        return dict(spec), {}
    edits = read_json(args.restyle)
    updated = {**spec, **{key: edits[key] for key in STYLE_KEYS if key in edits}}
    for key in ("series_colors", "series_labels", "style_overrides"):
        if key in edits:
            updated[key] = {**(spec.get(key) or {}), **edits[key]}
    return updated, edits


def _write_replay(path, spec, args, source_name, svg_edits=None):
    """Write a Python entrypoint with the effective spec and an optional SVG snapshot."""
    statements = [
        "#!/usr/bin/env python3",
        '"""Reproduce this chart by supplying the Skill script, original input directory, and a new output directory."""',
        "import argparse",
        "import json",
        "from pathlib import Path",
        "import subprocess",
        "import sys",
        "import tempfile",
        "",
        f"SPEC = {spec!r}",
        "cli = argparse.ArgumentParser(description=__doc__)",
        'cli.add_argument("--builder", required=True, type=Path)',
        'cli.add_argument("--input-dir", required=True, type=Path)',
        'cli.add_argument("--out-dir", required=True, type=Path)',
        "args = cli.parse_args()",
        'with tempfile.TemporaryDirectory(prefix="chart-replay-") as tmp:',
        '    spec = Path(tmp) / "spec.json"',
        '    spec.write_text(json.dumps(SPEC, ensure_ascii=False), encoding="utf-8")',
    ]
    if source_name:
        statements.extend([
            f"    source = Path(__file__).with_name({source_name!r})",
            '    command = ["restyle", "--source-svg", str(source)]',
        ])
    else:
        statements.append('    command = ["build"]')
    if svg_edits:
        statements.extend([
            '    edit_path = Path(tmp) / "restyle.json"',
            f"    edit_path.write_text(json.dumps({{'svg_edits': {svg_edits!r}}}, ensure_ascii=False), encoding='utf-8')",
            '    command.extend(["--restyle", str(edit_path)])',
        ])
    if args.svg_only:
        statements.append('    command.append("--svg-only")')
    statements.extend([
        '    raise SystemExit(subprocess.call([sys.executable, str(args.builder), *command,',
        '                                     "--spec", str(spec), "--input-dir", str(args.input_dir),',
        '                                     "--out-dir", str(args.out_dir)]))',
    ])
    path.write_text("\n".join(statements) + "\n", encoding="utf-8")


def cmd_build_or_restyle(args):
    info = discover_inputs(args.input_dir)
    base_spec = read_json(args.spec)
    stem = base_spec.get("output_stem", "figure")
    if not isinstance(stem, str) or not stem or stem in {".", ".."} or Path(stem).name != stem:
        raise ValueError("output_stem must be a simple filename stem.")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    result_path = args.result or args.out_dir / "result.json"
    svg_path = args.out_dir / f"{stem}.svg"
    source = args.source_svg
    if source is None and args.mode != "build" and svg_path.is_file():
        source = svg_path
    if args.mode == "rebind" and source is None:
        raise ValueError("Rebind requires an existing chart SVG via --source-svg or in --out-dir.")

    previous_svg_hash = sha256_file(source) if source is not None else None
    root = read_svg(source) if source is not None else None
    layer = managed_layer(root) if root is not None else None
    previous_sha = layer.get("data-source-sha256") if layer is not None else None
    previous_binding = layer.get("data-chart-binding") if layer is not None else None
    previous_style = dict(base_spec)
    if layer is not None:
        recorded_style = json.loads(layer.get("data-chart-style", "{}"))
        previous_style = {**{key: value for key, value in base_spec.items() if key not in STYLE_KEYS}, **recorded_style}
    spec, edits = _updated_spec(previous_style, args)
    if args.data_file:
        spec["data_file"] = args.data_file

    env = _environment(args)
    preset = _preset(spec)
    prov = _build_provenance(spec, args.input_dir, preset)
    foreign_source = source is not None and layer is None
    if foreign_source and args.mode == "rebind":
        raise ValueError("Cannot rebind an SVG without a chart binding layer.")
    if foreign_source and not edits.get("svg_edits"):
        raise ValueError("Use svg_edits with existing IDs to restyle an external SVG.")
    if layer is not None:
        if args.mode == "restyle" and previous_sha != prov["data_sha256"]:
            raise ValueError("Source table content changed. Use rebind to update the SVG geometry.")
        if args.mode == "restyle" and previous_binding != _binding_key(prov):
            raise ValueError("Source column mapping changed. Use rebind to update the SVG geometry.")
        viewport = tuple(float(item) for item in root.get("viewBox").replace(",", " ").split())
        fresh = render_svg(spec, prov, preset, env["font_stack"], viewport)
        old_preset = _preset(previous_style)
        old_root = None
        if args.mode == "restyle":
            old_prov = _build_provenance(previous_style, args.input_dir, old_preset)
            if old_prov["data_sha256"] != prov["data_sha256"]:
                raise ValueError("The input changed during the edit.")
            old_root = render_svg(previous_style, old_prov, old_preset, env["font_stack"], viewport)
        edit_bindings(root, fresh, before_root=old_root, rebind=args.mode == "rebind")
        if any(preset[key] != old_preset[key] for key in ("width_in", "height_in")):
            for key in ("width", "height"):
                root.set(key, fresh.get(key))
    elif root is None:
        root = render_svg(spec, prov, preset, env["font_stack"])
    apply_svg_edits(root, edits.get("svg_edits", {}))

    layer = managed_layer(root)
    if layer is not None:
        layer.set("data-chart-binding", _binding_key(prov))
        layer.set("data-chart-style", json.dumps(
            {key: spec[key] for key in STYLE_KEYS if key in spec}, ensure_ascii=False, sort_keys=True
        ))
    unbound = [
        {"prior_binding": element.get("data-unbound-annotation"), "text": "".join(element.itertext())}
        for element in root.iter() if "data-unbound-annotation" in element.attrib
    ]
    prov["mapping_status"] = "unverified_external_svg" if foreign_source else "bound"
    prov["change_record"] = {
        "operation": args.mode, "source_svg_sha256": previous_svg_hash,
        "previous_data_sha256": previous_sha, "current_data_sha256": prov["data_sha256"],
        "previous_data_file": json.loads(previous_binding)[0] if previous_binding else None,
        "current_data_file": prov["data_file"], "unbound_annotations": unbound,
        "preserved_existing_svg": source is not None, "edited_svg_ids": list(edits.get("svg_edits", {})),
    }
    style_diff = {
        "before_preset": _preset(previous_style)["name"], "after_preset": preset["name"],
        "before": {key: previous_style.get(key) for key in STYLE_KEYS},
        "after": {key: spec.get(key) for key in STYLE_KEYS},
    } if args.mode != "build" else None

    with tempfile.TemporaryDirectory(prefix=".chart-", dir=args.out_dir) as staging:
        stage = Path(staging)
        staged_svg = stage / svg_path.name
        ET.ElementTree(root).write(staged_svg, encoding="utf-8", xml_declaration=True)
        exports = {"svg": svg_path.name}
        preview_exports, render_report = export_previews(staged_svg, preset, env, svg_only=args.svg_only)
        exports.update(preview_exports)
        provenance_name = "provenance_map.json"
        write_json(stage / provenance_name, prov)
        write_json(stage / "style_spec.json", preset)
        script = f"plot_{stem}.py"
        # The retained SVG is also the replay input for source edits, so annotations are reproducible.
        _write_replay(stage / script, spec, args, svg_path.name if source is not None else None,
                      edits.get("svg_edits") if foreign_source else None)
        manifest = {
            "source_svg_sha256": sha256_file(staged_svg), "provenance_sha256": sha256_file(stage / provenance_name),
            "source_data_sha256": prov["data_sha256"], "dpi": int(preset["dpi"]),
            "files": {kind: {"path": name, "sha256": sha256_file(stage / name)} for kind, name in exports.items()},
            "render": render_report,
        }
        prefix = os.path.relpath(args.out_dir, result_path.parent)
        for record in manifest["files"].values():
            record["path"] = (Path(prefix) / record["path"]).as_posix()
        _retire_previous_exports(result_path, args.out_dir, stem, exports)
        for file in stage.iterdir():
            os.replace(file, args.out_dir / file.name)

    reasons = [info["case_error"]] if info["case_error"] else []
    if not preview_exports:
        reasons.append(render_report["reason"])
    elif render_report["checks"]["unverified"]:
        reasons.extend(render_report["checks"]["unverified"])
    if prov["elements"] and all(point["masked"] for point in prov["elements"]):
        reasons.append("All heatmap cells are masked.")
    if any(point["err_value"] is not None for point in prov["elements"]) and str(prov["error_semantics"]).lower() in {"", "unspecified", "unknown"}:
        reasons.append("Error bar meaning requires source confirmation.")
    if unbound:
        reasons.append("Some mark-local annotations need a manual binding after the source update.")
    if foreign_source:
        reasons.append("ID-targeted SVG edits applied. The external SVG needs manual source-to-mark verification.")
    if not prov["elements"]:
        reasons.append("No rows have valid plot coordinates and values.")
    payload = {
        **(spec.get("contract_fields") or {}), **_case_payload(info),
        "editable_sources": [exports["svg"]],
        "exports": exports, "export_manifest": manifest,
        "reproducible_script": script,
        "provenance_map": os.path.relpath(args.out_dir / provenance_name, result_path.parent),
        "style_spec": preset, "style_diff": style_diff,
        "environment_probe": env,
        "uncertainty": {"missing_rows": prov["missing_rows"], "missing_errors": prov["missing_errors"],
                        "unbound_annotations": unbound},
        "run_status": {"status": "partial", "reasons": reasons},
    }
    for field in ("exports", "editable_sources", "reproducible_script"):
        if args.out_dir.resolve() != result_path.parent.resolve():
            value = payload[field]
            prefix = os.path.relpath(args.out_dir, result_path.parent)
            if isinstance(value, dict):
                payload[field] = {key: str(Path(prefix) / name) for key, name in value.items()}
            elif isinstance(value, list):
                payload[field] = [str(Path(prefix) / name) for name in value]
            else:
                payload[field] = str(Path(prefix) / value)
    contract_issues = validate_output_contract(payload, info["case"], result_path.parent)
    if contract_issues:
        reasons.append("Output contract needs attention. See contract_issues.")
        payload["contract_issues"] = contract_issues
    status = "indeterminate" if info["case_error"] else "partial" if reasons else "success"
    payload["run_status"]["status"] = status
    write_json(result_path, payload)
    print(json.dumps({"status": status, "exports": payload["exports"], "elements": len(prov["elements"])}, ensure_ascii=False))
    return 0


def _binding_key(prov):
    return json.dumps(
        [prov["data_file"], prov["chart_type"], prov["x_col"], prov["x_scale"],
         [[series["series"], series["err_col"]] for series in prov["series"]], prov["annotations"]],
        ensure_ascii=False,
    )


def _retire_previous_exports(result_path, out_dir, stem, exports):
    if not result_path.is_file():
        return
    try:
        previous = read_json(result_path)
    except (OSError, ValueError):
        return
    for kind in {"png", "pdf"} - exports.keys():
        file = out_dir / f"{stem}.{kind}"
        info = previous.get("export_manifest", {}).get("files", {}).get(kind, {})
        if info.get("path") == os.path.relpath(file, result_path.parent) and file.is_file() and sha256_file(file) == info.get("sha256"):
            file.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("inspect", "build", "restyle", "rebind"):
        cli = sub.add_parser(mode)
        cli.add_argument("--input-dir", required=True, type=Path)
        cli.add_argument("--resources", type=Path, help="Override the environment/resources.yaml location")
        if mode == "inspect":
            cli.add_argument("--output", required=True, type=Path)
            cli.add_argument("--profile-out", type=Path)
            continue
        cli.add_argument("--spec", required=True, type=Path)
        cli.add_argument("--out-dir", required=True, type=Path)
        cli.add_argument("--result", type=Path)
        cli.add_argument("--work-dir", type=Path, help="Accepted for compatibility. Artifacts go to --out-dir.")
        cli.add_argument("--svg-only", action="store_true")
        cli.add_argument("--restyle", type=Path)
        cli.add_argument("--source-svg", type=Path)
        cli.add_argument("--data-file", help="Replacement input-relative table path for rebind")
    args = parser.parse_args()
    if args.mode not in {"inspect", "rebind"} and args.data_file:
        parser.error("--data-file is only supported for rebind")
    if args.mode == "build" and (args.source_svg or args.restyle):
        parser.error("Use restyle or rebind with --source-svg or --restyle")
    with tempfile.TemporaryDirectory(prefix="chart-mpl-") as cache:
        os.environ.setdefault("MPLCONFIGDIR", cache)
        try:
            return cmd_inspect(args) if args.mode == "inspect" else cmd_build_or_restyle(args)
        except (OSError, ValueError, KeyError, TypeError, ET.ParseError, AttributeError) as exc:
            print(f"{args.mode}: {exc}", file=sys.stderr)
            if args.mode == "build":
                result = args.result or args.out_dir / "result.json"
                try:
                    existing = read_json(result) if result.is_file() else {}
                except (OSError, ValueError):
                    existing = {}
                if not existing.get("exports"):
                    write_json(result, {
                        **_case_payload(discover_inputs(args.input_dir)), "editable_sources": [], "exports": {},
                        "run_status": {"status": "indeterminate", "reasons": [str(exc)]},
                    })
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
