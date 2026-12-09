#!/usr/bin/env python3
"""Independently audit slide identity, fidelity, evidence, contracts and previews."""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sys
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ppt_edit_common import (
    discover_inputs, inspect_pptx_slides, norm_space, read_json, read_source_pages, safe_path,
    validate_output_contract, write_json,
)
from ppt_preview import file_sha256, verify_previews


NUMBER = re.compile(r"(?<![\w.+-])[+-]?(?:\d{1,3}(?:,\d{3})+|\d+|(?=\.\d))(?:\.\d+)?(?:[eE][+-]?\d+)?(?!\d|\.\d|[eE][+-]?\d)")
DECK_ERRORS = (OSError, BadZipFile, ValueError, TypeError, KeyError, AttributeError, ParseError, RecursionError)


def numbers(text):
    return {Decimal(m.group().replace(",", "")) for m in NUMBER.finditer(text.replace("−", "-"))
            if m.group() not in {"", "+", "-"}}


def data_tokens(value):
    if isinstance(value, dict):
        return [token for child in value.values() for token in data_tokens(child)]
    if isinstance(value, list):
        return [token for child in value for token in data_tokens(child)]
    return [value]


def value_in_source(value, source):
    if type(value) not in (int, float, str):
        return False
    text = norm_space(value).replace("−", "-")
    if not text:
        return False
    if NUMBER.fullmatch(text):
        try:
            return Decimal(text.replace(",", "")) in numbers(source)
        except InvalidOperation:
            return False
    return bool(re.search(r"(?<!\w)" + re.escape(text) + r"(?!\w)", source))


def verify_evidence(input_dir, result, slides):
    issues = []
    rows = result.get("slides_manifest")
    if not isinstance(rows, list):
        return [{"code": "missing_slides_manifest"}]
    if len(rows) != len(slides):
        issues.append({"code": "manifest_slide_count_mismatch", "expected": len(slides), "actual": len(rows)})
    sources = {}

    def get_source(name):
        if name not in sources:
            try:
                sources[name] = [norm_space(p).replace("−", "-") for p in read_source_pages(input_dir, name)]
            except (OSError, UnicodeError, ValueError):
                sources[name] = []
        return sources[name]

    for i, (row, slide) in enumerate(zip(rows, slides), 1):
        def add(code, **details):
            issues.append({"code": code, "slide_index": i, **details})

        if not isinstance(row, dict) or type(row.get("slide_index")) is not int or row["slide_index"] != i:
            add("manifest_slide_index_mismatch")
            continue
        if "slide_id" in row and row["slide_id"] != slide["slide_id"]:
            add("manifest_slide_id_mismatch", expected=slide["slide_id"])
        if "speaker_notes" in row and norm_space(row["speaker_notes"]) != norm_space(slide["speaker_notes"]):
            add("manifest_notes_mismatch")
        anchors = row.get("source_anchors")
        if not isinstance(anchors, list) or not anchors:
            add("missing_source_anchors")
            continue
        if any(anchor not in anchors for anchor in slide["source_anchors"]):
            add("embedded_source_anchors_lost")
        anchored_sources = set()
        for anchor in anchors:
            if not isinstance(anchor, dict):
                add("incomplete_anchor")
                continue
            name = anchor.get("source_file", anchor.get("source_ref"))
            if not isinstance(name, str) or not name.strip() or any(
                key in anchor and anchor[key] != name for key in ("source_file", "source_ref")
            ):
                add("incomplete_anchor")
                continue
            pages = get_source(name)
            if not pages:
                add("source_file_unavailable", source_file=name)
                continue
            anchored_sources.add(name)
            locator = anchor.get("locator", {})
            page = anchor.get("page", locator.get("page") if isinstance(locator, dict) else None)
            if page is not None and (type(page) is not int or not 1 <= page <= len(pages)):
                add("invalid_source_page", source_file=name, page=page)
                continue
            targets = pages if page is None else [pages[page - 1]]
            quote = anchor.get("quote")
            values = [token for key in ("data", "data_values", "values") if key in anchor
                      for token in data_tokens(anchor[key])]
            if (quote is None and not values) or (quote is not None and
                    (not isinstance(quote, str) or not norm_space(quote))):
                add("incomplete_anchor", source_file=name)
            elif quote is not None and not any(norm_space(quote).replace("−", "-") in t for t in targets):
                add("quote_not_in_source", source_file=name, quote=quote)
            missing = [value for value in values if not any(value_in_source(value, t) for t in targets)]
            if missing:
                add("data_not_in_source", source_file=name, values=missing)
        refs = row.get("native_objects", [])
        if not isinstance(refs, list):
            add("invalid_native_objects")
            continue
        for ref in refs:
            if not isinstance(ref, dict) or type(ref.get("shape_id")) is not int or ref["shape_id"] not in slide["native_objects"]:
                add("missing_native_object")
                continue
            native = slide["native_objects"][ref["shape_id"]]
            values = ({Decimal(value) for value in native["values"]} if native["kind"] == "chart" else
                      set().union(*(numbers(norm_space(cell)) for cell in native["cells"])))
            if not values:
                continue
            name = ref.get("source_file")
            if name is None and len(anchored_sources) == 1:
                name = next(iter(anchored_sources))
            if not isinstance(name, str) or name not in anchored_sources:
                add("native_data_source_required", shape_id=ref["shape_id"])
                continue
            source_values = set().union(*(numbers(t) for t in get_source(name)))
            missing = sorted(str(v) for v in values - source_values)
            if missing:
                add("native_data_not_in_source", source_file=name, shape_id=ref["shape_id"], values=missing)
    return issues


def verify_diff(source, pptx, before, after, diff, edit_plan=None):
    if not isinstance(diff, dict):
        return [{"code": "missing_deck_diff"}]
    issues = []
    operations = diff.get("operations")
    if not isinstance(operations, list):
        return [{"code": "invalid_edit_operations"}]
    before_ids = [s["slide_id"] for s in before]
    after_ids = [s["slide_id"] for s in after]
    edits = set()
    planned_count = len(before)
    signatures = []
    for op in operations:
        if not isinstance(op, dict) or not isinstance(op.get("op"), str) or type(op.get("slide_index")) is not int:
            issues.append({"code": "invalid_edit_operations"})
            continue
        kind, index = op["op"], op["slide_index"]
        signatures.append((kind, index))
        if kind == "add_slide":
            planned_count += 1
            if index != planned_count:
                issues.append({"code": "invalid_added_slide_index", "slide_index": index})
        elif kind not in {"replace_text", "update_title", "update_bullets", "update_notes", "add_image", "add_table", "add_chart"}:
            issues.append({"code": "invalid_edit_operations", "op": kind})
        if not 1 <= index <= planned_count:
            issues.append({"code": "invalid_edit_slide_index", "slide_index": index})
        if 1 <= index <= len(after_ids) and op.get("slide_id", after_ids[index - 1]) != after_ids[index - 1]:
            issues.append({"code": "edit_slide_id_mismatch", "slide_index": index})
        edits.add(index)
    if edit_plan is not None:
        expected = []
        count = len(before)
        for op in edit_plan["operations"]:
            if op["op"] == "add_slide":
                count += 1
            expected.append((op["op"], count if op["op"] == "add_slide" else op["slide_index"]))
        if signatures != expected:
            issues.append({"code": "edit_plan_mismatch"})
        planned_count = count
        edits = {i for _, i in expected}
    if len(after) != planned_count:
        issues.append({"code": "unexpected_slide_count", "expected": planned_count, "actual": len(after)})
    if after_ids[:len(before_ids)] != before_ids:
        issues.append({"code": "slide_id_alignment_mismatch", "source": before_ids, "output": after_ids})
    untouched = [i for i in range(1, len(before_ids) + 1) if i not in edits]
    for key, expected in (("changed_slides", sorted(edits)), ("untouched_slides", untouched),
                          ("before_slide_ids", before_ids), ("after_slide_ids", after_ids)):
        if (key in diff or key in {"changed_slides", "untouched_slides"}) and diff.get(key) != expected:
            issues.append({"code": "deck_diff_mismatch", "field": key, "expected": expected})
    for key, path in (("before_sha256", source), ("after_sha256", pptx)):
        if key in diff and diff[key] != file_sha256(path):
            issues.append({"code": "deck_diff_sha256_mismatch", "field": key})
    for i, (old, new) in enumerate(zip(before, after), 1):
        changes = [key for key, value in old["fidelity"].items() if value != new["fidelity"][key]]
        if i in untouched and changes:
            issues.append({"code": "untouched_slide_mutated", "slide_index": i, "components": changes})
        elif i in edits and any(key in changes for key in ("master", "layout", "canvas", "master_part", "layout_part", "presentation_style")):
            issues.append({"code": "edit_layout_mutated", "slide_index": i, "components": changes})
    return issues


def audit_deck_edit(input_dir, pptx_path, result_path, source_pptx=None, *, edit_plan=None):
    issues, warnings, fonts = [], [], []
    info = discover_inputs(input_dir)
    if info["case_error"]:
        issues.append({"code": "case_invalid", "message": info["case_error"]})
    try:
        result = read_json(result_path)
    except (OSError, ValueError) as exc:
        return {"status": "failed", "issues": [{"code": "invalid_result_json", "message": str(exc)}], "warnings": []}
    issues.extend(validate_output_contract(result, info["case"], result_path.parent))
    try:
        slides = inspect_pptx_slides(pptx_path)
    except DECK_ERRORS as exc:
        issues.append({"code": "invalid_pptx" if pptx_path.exists() else "missing_pptx", "message": str(exc)})
        return {"status": "failed", "issues": issues, "warnings": warnings}
    if "slide_count" in result and result["slide_count"] != len(slides):
        issues.append({"code": "result_slide_count_mismatch"})
    diff = result.get("deck_diff")
    if source_pptx is not None:
        try:
            before = inspect_pptx_slides(source_pptx)
            issues.extend(verify_diff(source_pptx, pptx_path, before, slides, diff, edit_plan))
            original = {slide["slide_id"]: slide["source_anchors"] for slide in before}
            rows = result.get("slides_manifest")
            if isinstance(rows, list):
                for row, slide in zip(rows, slides):
                    inherited = original.get(slide["slide_id"], [])
                    anchors = row.get("source_anchors") if isinstance(row, dict) else None
                    if inherited and (not isinstance(anchors, list) or any(a not in anchors for a in inherited)):
                        issues.append({"code": "edit_source_anchors_lost", "slide_index": slide["slide_index"]})
        except DECK_ERRORS as exc:
            issues.append({"code": "invalid_source_deck_or_plan", "message": str(exc)})
    elif diff is not None or edit_plan is not None:
        issues.append({"code": "source_deck_required"})

    for slide in slides:
        idx = slide["slide_index"]
        for code, key in (("shape_out_of_bounds", "oob_shapes"), ("text_box_overflow", "overflow_warnings")):
            if slide[key]:
                issues.append({"code": code, "slide_index": idx, "details": slide[key]})
        if slide["min_font_pt"] is not None and slide["min_font_pt"] < 10:
            issues.append({"code": "tiny_slide_font", "slide_index": idx, "min_font_pt": slide["min_font_pt"]})
        if not norm_space(slide["speaker_notes"]):
            issues.append({"code": "missing_speaker_notes", "slide_index": idx})
        elif idx > 1 and norm_space(slide["speaker_notes"]) == norm_space(slide["slide_text"]):
            issues.append({"code": "notes_verbatim_duplicate", "slide_index": idx})
    issues.extend(verify_evidence(input_dir, result, slides))

    exports = result.get("exports", {})
    try:
        declared = safe_path(result_path.parent, exports.get("pptx")) if isinstance(exports, dict) else None
        if declared != pptx_path.resolve():
            issues.append({"code": "export_pptx_mismatch"})
    except ValueError:
        issues.append({"code": "export_pptx_mismatch"})
    preview_issues, fonts = verify_previews(pptx_path, result_path.parent, exports, slides, result.get("render_report"))
    issues.extend(preview_issues)
    for page in fonts:
        warnings.extend({"code": "preview_font_metric_substitution", "slide_index": page["slide_index"], **entry}
                        for entry in page["font_substitutions"])
    return {"status": "passed" if not issues else "failed", "slides_checked": len(slides),
            "issues": issues, "warnings": warnings, "preview_fonts": fonts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--pptx", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--source-pptx", type=Path)
    parser.add_argument("--edit-plan", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    plan = read_json(args.edit_plan) if args.edit_plan else None
    report = audit_deck_edit(args.input_dir, args.pptx, args.result, args.source_pptx, edit_plan=plan)
    if args.report:
        write_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
