#!/usr/bin/env python3
"""Audit source evidence, case constraints, physical PPTX and real rendered previews."""

from __future__ import annotations

import argparse
from difflib import SequenceMatcher
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import tempfile
from xml.etree import ElementTree as ET
import zipfile

sys.dont_write_bytecode = True

from paper_ppt_common import (
    discover_inputs, extract_paper_inventory, input_file, norm_space, optional, png_size,
    read_json, table_data, template_selection, validate_case_constraints, validate_output_contract, write_json,
)
from paper_sources import LABELS, PREFIX, resolve_pdf_figure
from ppt_preview_audit import audit_previews, compact, output_artifact
from pptx_structure import inspect_presentation


def scoped_page(sources, name, page):
    if not isinstance(name, str) or name not in sources:
        return None, "unknown_source_file"
    info = sources[name]
    if info["format"] == "pdf":
        if type(page) is not int or not 1 <= page <= len(info["pages"]):
            return None, "invalid_pdf_source_page"
        return info["pages"][page - 1], None
    if page is not None:
        return None, "page_on_non_pdf_source"
    if len(info["pages"]) != 1:
        return None, "source_text_unavailable"
    return info["pages"][0], None


def audit_anchors(spec, sources, issue):
    anchors = spec.get("source_anchors", [])
    if not isinstance(anchors, list):
        issue("invalid_source_anchors")
        return []
    if not anchors:
        issue("unanchored_slide")
    scopes = []
    for anchor in anchors:
        if not isinstance(anchor, dict):
            issue("incomplete_anchor")
            continue
        name, page, quote = anchor.get("source_file", anchor.get("source_ref")), anchor.get("page"), anchor.get("quote")
        record, error = scoped_page(sources, name, page)
        if error:
            issue(error, source_file=name, page=page)
        elif not isinstance(quote, str) or not norm_space(quote):
            issue("incomplete_anchor", source_file=name, page=page)
        elif norm_space(quote) not in norm_space(record["text"]):
            issue("quote_not_in_source", source_file=name, page=page, quote=quote)
        else:
            scopes.append((name, page, record))
    return scopes


def figure_scope(spec, scopes, sources, issue):
    selector = spec.get("pdf_figure") if isinstance(spec.get("pdf_figure"), dict) else {}
    name = spec.get("figure_source_file") or spec.get("source_file") or selector.get("source_file")
    page = spec.get("figure_page") if spec.get("figure_page") is not None else selector.get("page")
    if selector and (name != selector.get("source_file") or page != selector.get("page")):
        issue("figure_media_source_mismatch", source_file=name, page=page)
    if name is None:
        if page is not None:
            issue("figure_source_file_required", page=page)
            return []
        return scopes
    if page is None and isinstance(name, str) and sources.get(name, {}).get("format") == "pdf":
        candidates = [scope for scope in scopes if scope[0] == name]
        if candidates:
            return candidates
    record, error = scoped_page(sources, name, page)
    if error:
        issue(error, source_file=name, page=page)
        return []
    return [(name, page, record)]


def matching_label(scopes, kind, label):
    return {(name, page) for name, page, record in scopes if compact(label) in {compact(v) for v in record[kind]}}


def audit_labels(spec, actual, scopes, sources, issue):
    figure = spec.get("figure_ref")
    figure_scopes = figure_scope(spec, scopes, sources, issue)
    declared = None
    if figure:
        for kind, pattern in LABELS.items():
            match = pattern.fullmatch(str(figure).strip().strip("()"))
            if match:
                declared = kind, compact(match[1])
                found = matching_label(figure_scopes, kind, f"{PREFIX[kind]} {match[1]}")
                if not found:
                    issue(f"unknown_{kind.removesuffix('s')}_ref", figure_ref=figure)
                elif len(found) > 1:
                    issue("ambiguous_figure_source", figure_ref=figure, matches=sorted(found))
                break
        else:
            issue("invalid_figure_ref", figure_ref=figure)
    texts = [str(spec.get("claim") or ""), *[str(b) for b in spec.get("bullets", []) if b is not None]]
    if actual is not None:
        texts.append(actual["slide_text"])
    for kind, pattern in LABELS.items():
        for label in dict.fromkeys(pattern.findall("\n".join(texts))):
            mention = f"{PREFIX[kind]} {label}"
            if declared == (kind, compact(label)):
                continue
            matches = matching_label(scopes + figure_scopes, kind, mention)
            if not matches:
                issue(f"hallucinated_{kind.removesuffix('s')}_mention", mention=mention)
            elif len(matches) > 1:
                issue("ambiguous_figure_source", mention=mention, matches=sorted(matches))


def note_key(text):
    normalized = norm_space(text).casefold()
    return re.sub(r"[^\w]", "", normalized)


def duplicate_notes(notes, visible):
    note, slide = note_key(notes), note_key(visible)
    if not note or not slide:
        return False
    if note in slide:
        return True
    if slide in note and len(note) < len(slide) * 1.2 + 12:
        return True
    matched = sum(b.size for b in SequenceMatcher(None, note[:4000], slide[:4000]).get_matching_blocks())
    return matched / min(len(note), 4000) >= 0.9 and matched >= 24


def audit_media(input_dir, spec, actual, issue):
    requested = spec.get("pdf_figure") is not None or spec.get("image_file") is not None
    if requested:
        if not actual["images"]:
            issue("missing_media", kind="image")
        try:
            if spec.get("pdf_figure") is not None and spec.get("image_file") is not None:
                raise ValueError("slide requests two incompatible image selectors")
            with tempfile.TemporaryDirectory(prefix="audit-media-") as tmp:
                if spec.get("pdf_figure") is not None:
                    path, backend = resolve_pdf_figure(input_dir, spec["pdf_figure"], Path(tmp))
                    if spec.get("image_backend") not in {None, backend}:
                        issue("image_backend_mismatch", recorded=spec.get("image_backend"), verified=backend)
                else:
                    path = input_file(input_dir, spec.get("image_file"))
                    if path is None:
                        raise ValueError("requested attachment is missing")
                digest = sha256(path.read_bytes()).hexdigest()
                matching = [image for image in actual["images"] if image["sha256"] == digest]
                if not matching and actual["images"]:
                    issue("embedded_image_mismatch", expected_sha256=digest)
                if spec.get("image_sha256") not in {None, digest}:
                    issue("image_manifest_mismatch", expected_sha256=digest)
                size = png_size(path)
                if not size and (pillow := optional("PIL.Image")):
                    with pillow.open(path) as image:
                        size = image.size
                if size and min(size) > 0:
                    for image in matching:
                        box = image["box_in"]
                        if (not box or box[2] <= 0 or box[3] <= 0 or image["cropped"]
                                or abs((box[2] / box[3]) / (size[0] / size[1]) - 1) > 0.02):
                            issue("embedded_image_aspect_mismatch", shape=image["shape"])
                elif matching:
                    issue("image_dimensions_unavailable")
        except Exception as exc:
            issue("missing_media", kind="image", message=str(exc))
    if spec.get("table") is not None:
        try:
            rows = table_data(spec["table"])
            comparable = lambda table: [[norm_space(cell) for cell in row] for row in table]
            if not actual["tables"]:
                issue("missing_media", kind="table")
            elif comparable(rows) not in [comparable(table) for table in actual["tables"]]:
                issue("embedded_table_mismatch")
        except ValueError as exc:
            issue("missing_media", kind="table", message=str(exc))


def audit_physical(input_dir, spec, actual, issue, notes_seen):
    for problem in actual["structure_issues"]:
        issue(problem["code"], shape=problem.get("shape"))
    for key, code in (("oob_shapes", "shape_out_of_bounds"), ("overflow_warnings", "text_box_overflow")):
        if actual[key]:
            issue(code, details=actual[key])
    if actual["min_font_pt"] is not None and actual["min_font_pt"] < 10:
        issue("tiny_slide_font", min_font_pt=actual["min_font_pt"])
    if spec.get("layout_used") and spec["layout_used"] != actual["layout_name"]:
        issue("layout_manifest_mismatch", actual=actual["layout_name"])
    for key, actual_key in (("layout_index", "index"), ("master_index", "master_index")):
        if spec.get(key) is not None and spec[key] != actual["layout"][actual_key]:
            issue("layout_selection_mismatch", field=key, actual=actual["layout"][actual_key])
    for value in [spec.get("claim"), *spec["bullets"]]:
        if value and compact(value) not in compact(actual["slide_text"]):
            issue("pptx_text_missing", text=value)
    notes = actual["speaker_notes"]
    if len(note_key(notes)) < 15:
        issue("missing_speaker_notes", location="pptx")
    if norm_space(spec.get("speaker_notes") or "") != norm_space(notes):
        issue("speaker_notes_manifest_mismatch")
    if duplicate_notes(notes, actual["slide_text"]):
        issue("notes_verbatim_duplicate", location="pptx")
    if notes:
        key = note_key(notes)
        if key in notes_seen:
            issue("speaker_notes_reused", other_slide=notes_seen[key])
        notes_seen[key] = actual["slide_index"]
    audit_media(input_dir, spec, actual, issue)


def audit_template(input_dir, case, result, inventory, deck, issues):
    requested, problems = template_selection(case, {"template_file": result.get("template_requested")}, inventory["templates"])
    issues.extend(problems)
    used = result.get("template_used")
    if requested and used != requested:
        issues.append({"code": "template_fallback", "requested": requested, "used": used})
    if used is None:
        return
    try:
        path = input_file(input_dir, used)
        if path is None:
            raise ValueError("declared template is unavailable")
        expected = inspect_presentation(path, include_slides=False)
        if (expected["width"], expected["height"]) != (deck["width"], deck["height"]):
            issues.append({"code": "template_canvas_mismatch"})
        def signature(layout):
            return layout["master_fingerprint"], layout["fingerprint"]
        original = {signature(layout) for layout in expected["layouts"]}
        preserved = {signature(layout) for layout in deck["layouts"]}
        if original - preserved:
            issues.append({"code": "template_master_layout_mismatch", "missing_layouts": len(original - preserved)})
        for item in deck["slides"]:
            if signature(item["layout"]) not in original:
                issues.append({"code": "template_layout_not_inherited", "slide_index": item["slide_index"]})
            if item.get("master_shapes_hidden"):
                base_hidden = any(signature(layout) == signature(item["layout"]) and layout.get("master_shapes_hidden")
                                  for layout in expected["layouts"])
                if not base_hidden:
                    issues.append({"code": "template_master_shapes_hidden", "slide_index": item["slide_index"]})
    except (ValueError, KeyError, OSError, TypeError, AttributeError, ET.ParseError, zipfile.BadZipFile, RecursionError) as exc:
        issues.append({"code": "invalid_template", "message": str(exc)})


def audit_paper_ppt(input_dir: Path, pptx_path: Path, result_path: Path) -> dict:
    issues, warnings = [], []
    info = discover_inputs(input_dir)
    case = info["case"] or {}
    if info["case_error"]:
        issues.append({"code": "case_invalid", "message": info["case_error"]})
    try:
        result = read_json(result_path)
    except (OSError, ValueError) as exc:
        return {"status": "failed", "slides_checked": 0, "issues": [*issues, {"code": "invalid_result", "message": str(exc)}],
                "warnings": warnings}
    issues.extend(validate_output_contract(result, case, result_dir=result_path.parent))
    _, inventory = extract_paper_inventory(input_dir)
    warnings.extend(inventory["source_issues"])
    for entry in result.get("build_issues", []) if isinstance(result.get("build_issues"), list) else []:
        if isinstance(entry, dict):
            issues.append(entry)
    manifest = result.get("slides_manifest")
    if not isinstance(manifest, list) or not manifest:
        issues.append({"code": "empty_slides_manifest"})
        manifest = []
    if any(not isinstance(slide, dict) for slide in manifest):
        issues.append({"code": "invalid_slides_manifest"})
        manifest = [slide if isinstance(slide, dict) else {} for slide in manifest]
    roles = {str(slide.get("narrative_role") or "").lower() for slide in manifest}
    for role in ("title", "method", "result", "limitation_conclusion"):
        if role not in roles:
            issues.append({"code": "missing_narrative_role", "role": role})
    if "motivation" not in roles:
        warnings.append({"code": "motivation_role_missing"})

    deck = None
    if not pptx_path.is_file():
        issues.append({"code": "missing_pptx", "path": str(pptx_path)})
    else:
        try:
            deck = inspect_presentation(pptx_path)
        except (ValueError, KeyError, OSError, TypeError, AttributeError, ET.ParseError, zipfile.BadZipFile, RecursionError) as exc:
            issues.append({"code": "invalid_pptx", "message": str(exc)})
    actual = deck["slides"] if deck else []
    issues.extend(validate_case_constraints(case, result, manifest, len(actual) if deck else None))
    if deck and (len(actual) != len(manifest) or result.get("slide_count", len(actual)) != len(actual)):
        issues.append({"code": "slide_count_mismatch", "manifest": len(manifest), "pptx": len(actual)})
    if deck:
        audit_template(input_dir, case, result, inventory, deck, issues)

    notes_seen = {}
    for i, spec in enumerate(manifest, 1):
        def issue(code, **fields):
            issues.append({"code": code, "slide_index": i, **fields})

        if spec.get("slide_index") != i:
            issue("slide_index_mismatch", actual=spec.get("slide_index"))
        if not isinstance(spec.get("bullets"), list):
            issue("invalid_slide_bullets")
            spec = {**spec, "bullets": []}
        if len(spec["bullets"]) > 5:
            warnings.append({"code": "dense_slide_bullets", "slide_index": i, "count": len(spec["bullets"])})
        if not isinstance(spec.get("claim"), str) or not spec["claim"].strip():
            issue("missing_slide_claim")
        scopes = audit_anchors(spec, inventory["sources"], issue)
        physical = actual[i - 1] if i <= len(actual) else None
        audit_labels(spec, physical, scopes, inventory["sources"], issue)
        notes = str(spec.get("speaker_notes") or "")
        if len(note_key(notes)) < 15:
            issue("missing_speaker_notes", location="manifest")
        if duplicate_notes(notes, "\n".join(str(value) for value in [spec.get("claim"), *spec["bullets"]])):
            issue("notes_verbatim_duplicate", location="manifest")
        if physical is not None:
            audit_physical(input_dir, spec, physical, issue, notes_seen)

    previews = {}
    exports = result.get("exports")
    if deck:
        if not isinstance(exports, dict) or (export_pptx := output_artifact(result_path.parent, exports.get("pptx"))) is None or export_pptx.resolve() != pptx_path.resolve():
            issues.append({"code": "pptx_export_mismatch"})
        previews, errors = audit_previews(result_path.parent, pptx_path, exports, actual, manifest)
        issues.extend(errors)
    return {"status": "passed" if not issues else "failed", "slides_checked": len(manifest),
            "physical_slides_checked": len(actual), "known_figures": inventory["figures"],
            "known_tables": inventory["tables"], "known_equations": inventory["equations"],
            "physical_slides": actual, "previews": previews, "issues": issues, "warnings": warnings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--pptx", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--update-result", action="store_true")
    args = parser.parse_args()

    rep = audit_paper_ppt(args.input_dir, args.pptx, args.result)
    if args.report:
        write_json(args.report, rep)
    if args.update_result and not any(issue["code"] == "invalid_result" for issue in rep["issues"]):
        result = read_json(args.result)
        status = result.get("run_status") if isinstance(result.get("run_status"), dict) else {}
        status["audit_status"] = rep["status"]
        if rep["status"] == "failed":
            if status.get("status") != "indeterminate":
                status["status"] = "partial"
            status["audit_issues"] = rep["issues"]
        else:
            status.pop("audit_issues", None)
        result["run_status"] = status
        write_json(args.result, result)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
