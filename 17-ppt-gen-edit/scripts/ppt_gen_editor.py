#!/usr/bin/env python3
"""Generate or edit academic PPTX decks and record evidence and version history."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ppt_edit_common import (
    add_picture_fit, discover_inputs, inspect_pptx_slides, open_deck, patch_run_cjk_font,
    pdf_text_pages, probe_environment, read_json, safe_path, staging_path, write_json,
)
from ppt_preview import file_sha256, render_pptx
from pptx_package import ANCHOR_NS, ANCHOR_TAG, ANCHOR_URI, qualified


def _set_text_frame(tf, lines, font_pt, fonts, bold=False):
    from pptx.util import Pt

    tf.clear()
    tf.word_wrap = True
    for index, text in enumerate(lines):
        p = tf.paragraphs[0] if index == 0 else tf.add_paragraph()
        r = p.add_run()
        r.text = str(text)
        if font_pt is not None:
            r.font.size = Pt(font_pt)
        if bold:
            r.font.bold = True
        if fonts:
            patch_run_cjk_font(r, *fonts)


def font_options(spec, env):
    return (spec.get("latin_font") or env["recommended_latin_font"],
            spec.get("cjk_font") or env["recommended_cjk_font"])


def body_placeholder(slide):
    from pptx.enum.shapes import PP_PLACEHOLDER

    return next((p for p in slide.placeholders if p.has_text_frame and
                 p.placeholder_format.type in {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.SUBTITLE}), None)


def select_layout(prs, spec, index):
    master_idx = spec.get("master_index", 0)
    if type(master_idx) is not int or not 0 <= master_idx < len(prs.slide_masters):
        raise ValueError(f"Unknown master_index: {master_idx}")
    layouts = prs.slide_masters[master_idx].slide_layouts
    if "layout_name" in spec:
        matches = [layout for layout in layouts if layout.name == spec["layout_name"]]
        if len(matches) != 1:
            raise ValueError(f"Layout name must identify one layout: {spec['layout_name']!r}")
        return matches[0]
    layout_idx = spec.get("layout_index", 0 if index == 1 else min(1, len(layouts) - 1))
    if type(layout_idx) is not int or not 0 <= layout_idx < len(layouts):
        raise ValueError(f"Unknown layout_index: {layout_idx}")
    return layouts[layout_idx]


def store_anchors(slide, anchors):
    from lxml import etree
    from pptx.oxml.xmlchemy import OxmlElement

    root = slide._element
    extensions = root.find(qualified("p", "extLst"))
    if extensions is None:
        extensions = OxmlElement("p:extLst")
        root.append(extensions)
    extension = next((item for item in extensions if item.get("uri") == ANCHOR_URI), None)
    if extension is None:
        extension = OxmlElement("p:ext")
        extension.set("uri", ANCHOR_URI)
        extensions.append(extension)
    data = extension.find(ANCHOR_TAG)
    if data is None:
        data = etree.SubElement(extension, ANCHOR_TAG, nsmap={"evidence": ANCHOR_NS})
    data.text = json.dumps(anchors, ensure_ascii=False, sort_keys=True)


def merge_anchors(*groups):
    anchors = []
    for group in groups:
        if not isinstance(group, list) or any(not isinstance(item, dict) for item in group):
            raise ValueError("source_anchors must be a list of objects")
        for anchor in group:
            if anchor not in anchors:
                anchors.append(anchor)
    return anchors


def native_asset(slide, kind, spec, default_box, fonts):
    from pptx.chart.data import CategoryChartData, XyChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    dimensions = zip(("left_in", "top_in", "width_in", "height_in"), default_box)
    box = [float(spec.get(key, fallback)) for key, fallback in dimensions]
    if not all(math.isfinite(value) for value in box) or min(box[2:]) <= 0:
        raise ValueError("Table/chart dimensions must be finite and positive")
    geom = [Inches(value) for value in box]
    if kind == "table":
        rows = spec["rows"]
        if (not isinstance(rows, list) or not rows or not isinstance(rows[0], list) or not rows[0] or
                any(not isinstance(row, list) or len(row) != len(rows[0]) for row in rows)):
            raise ValueError("Table rows must form a nonempty rectangle")
        shape = slide.shapes.add_table(len(rows), len(rows[0]), *geom)
        for ri, row in enumerate(rows):
            for ci, value in enumerate(row):
                if value is not None and type(value) not in (str, int, float, bool):
                    raise ValueError("Table cells must be scalar")
                _set_text_frame(shape.table.cell(ri, ci).text_frame, ["" if value is None else value],
                                float(spec.get("font_pt", 12)), fonts, bold=ri == 0)
    else:
        chart_type = spec.get("chart_type", spec.get("type"))
        chart_types = {"bar": XL_CHART_TYPE.BAR_CLUSTERED, "line": XL_CHART_TYPE.LINE_MARKERS,
                       "scatter": XL_CHART_TYPE.XY_SCATTER}
        if chart_type not in chart_types:
            raise ValueError("chart_type must be bar, line or scatter")
        categories, series = spec["categories"], spec["series"]
        if not isinstance(categories, list) or not categories or not isinstance(series, list) or not series:
            raise ValueError("Charts require nonempty categories and series lists")
        category_data = CategoryChartData()
        category_data.categories = categories
        for entry in series:
            values = entry["values"]
            if (not isinstance(values, list) or len(values) != len(categories) or
                    any(v is not None and (type(v) not in (float, int) or not math.isfinite(v)) for v in values)):
                raise ValueError("Chart series must have one finite numeric value or null per category")
            category_data.add_series(str(entry["name"]), values)
        data = category_data
        if chart_type == "scatter":
            if any(type(x) not in (int, float) or not math.isfinite(x) for x in categories):
                raise ValueError("Scatter categories must be finite numeric X coordinates")
            # PowerPoint XY charts require an XY workbook and numeric xVal/yVal caches.
            data = XyChartData()
            for entry in category_data:
                xy = data.add_series(entry.name)
                for x, y in zip(categories, entry.values):
                    if y is not None:
                        xy.add_data_point(x, y)
        shape = slide.shapes.add_chart(chart_types[chart_type], *geom, data)
        if "title" in spec:
            shape.chart.has_title = True
            shape.chart.chart_title.text_frame.text = str(spec["title"])
        shape.chart.has_legend = len(series) > 1
    if "shape_name" in spec:
        shape.name = str(spec["shape_name"])
    return shape


def fill_slide(prs, slide, spec, index, input_dir, fonts, *, inherit_template=False):
    from pptx.util import Inches

    sw, sh = prs.slide_width / 914400, prs.slide_height / 914400
    claim = str(spec.get("claim") or spec.get("title") or "").strip()
    if not claim:
        raise ValueError(f"Slide {index} requires a claim or title")
    title = slide.shapes.title
    if title is None:
        title = slide.shapes.add_textbox(Inches(sw * 0.05), Inches(0.25), Inches(sw * 0.90), Inches(0.75))
        title.name = "Academic slide title"
    inherit_title = inherit_template and title.is_placeholder
    _set_text_frame(title.text_frame, [claim], None if inherit_title else (24 if index == 1 else 20),
                    None if inherit_title else fonts, bold=not inherit_title)
    bullets = spec.get("bullets", [])
    assets = [(kind, asset) for kind in ("table", "chart")
              for asset in ([spec[kind]] if kind in spec else []) + spec.get(f"{kind}s", [])]
    if image := spec.get("image_file"):
        assets.insert(0, ("image", {"image_file": image}))
    left = sw * (0.54 if bullets else 0.08)
    width = sw * (0.41 if bullets else 0.84)
    top = min(1.65, sh * 0.3)
    height = (sh - top - 0.65) / max(1, len(assets))
    if bullets:
        body = body_placeholder(slide)
        if body is None:
            body = slide.shapes.add_textbox(Inches(sw * 0.05), Inches(top), Inches(sw * 0.90), Inches(sh - top - 0.65))
        if assets:
            body_left, body_top, body_height = body.left, body.top, body.height
            body.left, body.top, body.height = body_left, body_top, body_height
            body.width = Inches(max(sw * 0.12, left - body_left / 914400 - 0.2))
        inherit_body = inherit_template and body.is_placeholder
        lines = [b if index == 1 or inherit_body else f"• {b}" for b in bullets]
        _set_text_frame(body.text_frame, lines, None if inherit_body else 15, None if inherit_body else fonts)
    asset_refs = []
    for i, (kind, asset) in enumerate(assets):
        box = (left, top + i * height, width, height - 0.1)
        if kind == "image":
            add_picture_fit(slide, safe_path(input_dir, asset["image_file"]), *box)
        else:
            shape = native_asset(slide, kind, asset, box, fonts)
            asset_refs.append({"shape_id": shape.shape_id, "source_file": asset.get("source_file")})
    if notes := spec.get("speaker_notes"):
        slide.notes_slide.notes_text_frame.text = str(notes)
    return {"claim": claim, "bullets": bullets, "native_objects": asset_refs}


def save_deck(prs, path):
    with staging_path(path) as staged:
        prs.save(str(staged))
        slides = inspect_pptx_slides(staged)
    return slides


def slide_manifest(actual, evidence):
    return [
        {**evidence.get(s["slide_index"], {}), "slide_index": s["slide_index"], "slide_id": s["slide_id"],
         "claim": s["title"] or evidence.get(s["slide_index"], {}).get("claim", ""),
         "speaker_notes": s["speaker_notes"],
         "source_anchors": merge_anchors(s["source_anchors"],
                                         evidence.get(s["slide_index"], {}).get("source_anchors", []))}
        for s in actual
    ]


def build_new_deck(input_dir: Path, spec: dict, out_pptx: Path, env: dict) -> dict:
    from_file = safe_path(input_dir, spec["template_file"]) if spec.get("template_file") else None
    prs = open_deck(from_file)
    from pptx.util import Inches

    if from_file:
        for item in list(prs.slides._sldIdLst):
            prs.part.drop_rel(item.rId)
            prs.slides._sldIdLst.remove(item)
    else:
        prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    fonts = font_options(spec, env)
    evidence = {}
    for i, row in enumerate(spec["slides"], 1):
        slide = prs.slides.add_slide(select_layout(prs, row, i))
        anchors = merge_anchors(row.get("source_anchors", []))
        inherit_template = bool(from_file and not (spec.get("latin_font") or spec.get("cjk_font")))
        evidence[i] = fill_slide(prs, slide, row, i, input_dir, fonts, inherit_template=inherit_template)
        evidence[i]["source_anchors"] = anchors
        store_anchors(slide, anchors)
    actual = save_deck(prs, out_pptx)
    return {"slides_manifest": slide_manifest(actual, evidence), "slide_count": len(actual)}


def text_shapes(shapes):
    for shape in shapes:
        if hasattr(shape, "shapes"):
            yield from text_shapes(shape.shapes)
        if shape.has_text_frame:
            yield shape, [shape.text_frame]
        if shape.has_table:
            yield shape, [cell.text_frame for cell in shape.table.iter_cells() if not cell.is_spanned]


def paragraph_runs(paragraph):
    """Group adjacent runs so searches cannot cross a soft break or a field."""
    runs = {run._r: run for run in paragraph.runs}
    group = []
    for child in paragraph._p:
        if child in runs:
            group.append(runs[child])
        elif group:
            yield group
            group = []
    if group:
        yield group


def replace_text(slide, op):
    old, new = op["old_text"], op["new_text"]
    if not isinstance(old, str) or not old or not isinstance(new, str) or any(c in old + new for c in "\n\r\v"):
        raise ValueError("replace_text requires a nonempty old_text and single-line strings")
    occurrence = op.get("occurrence", "all")
    if occurrence != "all" and (type(occurrence) is not int or occurrence < 1):
        raise ValueError("occurrence must be a 1-based integer or 'all'")
    targets = [(shape, frames) for shape, frames in text_shapes(slide.shapes)
               if ("shape_id" not in op or shape.shape_id == op["shape_id"])
               and ("shape_name" not in op or shape.name == op["shape_name"])]
    if ("shape_id" in op or "shape_name" in op) and len(targets) != 1:
        raise ValueError("shape_name/shape_id must identify exactly one editable shape")
    matches = []
    for shape, frames in targets:
        for tf in frames:
            for paragraph in tf.paragraphs:
                for runs in paragraph_runs(paragraph):
                    offsets = []
                    end = 0
                    for run in runs:
                        start, end = end, end + len(run.text)
                        offsets.append((run, start, end))
                    for match in re.finditer(re.escape(old), "".join(run.text for run in runs)):
                        segments = [(run, max(match.start() - start, 0), min(match.end(), end) - start)
                                    for run, start, end in offsets if start < end and start < match.end() and end > match.start()]
                        matches.append((shape.shape_id, segments))
    if occurrence != "all":
        matches = matches[occurrence - 1:occurrence]
    if not matches:
        raise ValueError(f"Text {old!r} occurrence {occurrence!r} was not found in the target")
    for _, segments in reversed(matches):
        remaining = new
        for i, (run, start, end) in enumerate(segments):
            amount = end - start if i < len(segments) - 1 else len(remaining)
            run.text = run.text[:start] + remaining[:amount] + run.text[end:]
            remaining = remaining[amount:]
    return {"old": old, "new": new, "occurrence": occurrence, "replacement_count": len(matches),
            "shape_ids": sorted({shape_id for shape_id, _ in matches})}


def update_lines(frame, lines, fonts, bold=False):
    """Reuse paragraphs and run styling for title/list edits."""
    paragraphs = list(frame.paragraphs)
    if not lines:
        lines = [""]
    for i, value in enumerate(lines):
        paragraph = paragraphs[i] if i < len(paragraphs) else frame.add_paragraph()
        if i >= len(paragraphs):
            clone = deepcopy(paragraphs[-1]._p)
            paragraph._p.getparent().replace(paragraph._p, clone)
            paragraph = frame.paragraphs[-1]
        runs = paragraph.runs
        for child in list(paragraph._p):
            if child.tag in {qualified("a", "br"), qualified("a", "fld")}:
                paragraph._p.remove(child)
        if not runs:
            run = paragraph.add_run()
            run.text = str(value)
            if bold:
                run.font.bold = True
            patch_run_cjk_font(run, *fonts)
            continue
        remaining = str(value)
        for run in runs[:-1]:
            length = len(run.text)
            run.text, remaining = remaining[:length], remaining[length:]
        runs[-1].text = remaining
    for paragraph in paragraphs[len(lines):]:
        frame._txBody.remove(paragraph._p)


def load_manifest(rows):
    if not isinstance(rows, list):
        raise ValueError("slides_manifest must be a list")
    evidence = {}
    for row in rows:
        index = row.get("slide_index")
        if type(index) is not int or index < 1 or index in evidence:
            raise ValueError(f"Invalid or duplicate manifest slide_index: {index}")
        evidence[index] = row
    return evidence


def edit_existing_deck(input_dir: Path, source_pptx: Path, edits_spec: dict, out_pptx: Path,
                       backup_pptx: Path | None, env: dict) -> dict:
    if source_pptx.resolve() == out_pptx.resolve() or (backup_pptx and backup_pptx.resolve() in {
        source_pptx.resolve(), out_pptx.resolve(),
    }):
        raise ValueError("Source, output and optional rollback paths must be distinct")
    prs = open_deck(source_pptx)
    before_sha = file_sha256(source_pptx)
    before_slides = inspect_pptx_slides(source_pptx)
    if backup_pptx:
        with staging_path(backup_pptx) as staged:
            shutil.copy2(source_pptx, staged)
    prior = load_manifest(edits_spec.get("base_slides_manifest", []))
    supplied = load_manifest(edits_spec.get("slides_manifest", []))
    base_evidence = {}
    for s in before_slides:
        idx = s["slide_index"]
        existing = prior.get(idx, {})
        if existing.get("slide_id", s["slide_id"]) != s["slide_id"]:
            raise ValueError(f"Base manifest slide ID mismatch on slide {idx}")
        base_evidence[idx] = {**existing, "source_anchors": merge_anchors(s["source_anchors"], existing.get("source_anchors", []))}
    if set(prior) - base_evidence.keys():
        raise ValueError("Base manifest references nonexistent source slides")
    fonts = font_options(edits_spec, env)
    sw, sh = prs.slide_width / 914400, prs.slide_height / 914400
    changed, operations = set(), []
    for op in edits_spec["operations"]:
        kind = op["op"]
        if kind == "add_slide":
            idx = len(prs.slides) + 1
            slide = prs.slides.add_slide(select_layout(prs, op, idx))
            base_evidence[idx] = fill_slide(prs, slide, op, idx, input_dir, fonts)
            details = {"title": base_evidence[idx]["claim"]}
        else:
            idx = op["slide_index"]
            if type(idx) is not int or not 1 <= idx <= len(prs.slides):
                raise ValueError(f"Slide index is out of range: {idx}")
            slide = prs.slides[idx - 1]
            if kind == "replace_text":
                details = replace_text(slide, op)
            elif kind in {"update_title", "update_bullets"}:
                title = slide.shapes.title
                shape = title if kind == "update_title" else body_placeholder(slide)
                if shape is None and kind == "update_bullets":
                    shape = next((s for s in slide.shapes if s.has_text_frame and s != title), None)
                if shape is None:
                    raise ValueError(f"No target text shape for {kind} on slide {idx}")
                if kind == "update_title":
                    lines = [op["new_title"]]
                else:
                    base_evidence[idx]["bullets"] = op["new_bullets"]
                    bullet = "• " if any(line.lstrip().startswith("• ") for line in shape.text_frame.text.splitlines()) else ""
                    lines = [bullet + str(b) for b in op["new_bullets"]]
                details = {"old": shape.text_frame.text, "new": "\n".join(lines), "shape_id": shape.shape_id}
                update_lines(shape.text_frame, lines, fonts, bold=kind == "update_title")
            elif kind == "update_notes":
                frame = slide.notes_slide.notes_text_frame
                details = {"old": frame.text, "new": op["new_notes"]}
                frame.text = op["new_notes"]
            elif kind == "add_image":
                fit = add_picture_fit(slide, safe_path(input_dir, op["image_file"]), float(op.get("left_in", sw * 0.55)),
                                      float(op.get("top_in", 1.6)), float(op.get("max_w_in", sw * 0.38)),
                                      float(op.get("max_h_in", sh - 2.3)))
                details = {"image_file": op["image_file"], "fit": fit}
            elif kind in {"add_table", "add_chart"}:
                asset_kind = kind.removeprefix("add_")
                asset = {**op, **op.get(asset_kind, {})}
                shape = native_asset(slide, asset_kind, asset, (sw * 0.53, 1.6, sw * 0.41, sh - 2.3), fonts)
                details = {"shape_id": shape.shape_id}
                base_evidence[idx].setdefault("native_objects", []).append({
                    "shape_id": shape.shape_id, "source_file": asset.get("source_file")})
            else:
                raise ValueError(f"Unsupported edit op: {kind}")
        base_evidence[idx]["source_anchors"] = merge_anchors(
            base_evidence[idx].get("source_anchors", []), op.get("source_anchors", []))
        changed.add(idx)
        operations.append({"op": kind, "slide_index": idx, "slide_id": slide.slide_id, **details})

    if set(supplied) - base_evidence.keys():
        raise ValueError("Manifest references nonexistent output slides")
    for idx, row in base_evidence.items():
        extra = supplied.get(idx, {})
        slide = prs.slides[idx - 1]
        if extra.get("slide_id", slide.slide_id) != slide.slide_id:
            raise ValueError(f"Manifest slide ID mismatch on slide {idx}")
        base_evidence[idx] = {**extra, **row, "source_anchors": merge_anchors(
            row.get("source_anchors", []), extra.get("source_anchors", []))}
        if idx in changed and base_evidence[idx]["source_anchors"]:
            store_anchors(slide, base_evidence[idx]["source_anchors"])
    if file_sha256(source_pptx) != before_sha:
        raise ValueError("Source PPTX changed during editing")
    actual = save_deck(prs, out_pptx)
    deck_diff = {
        "before_sha256": before_sha, "after_sha256": file_sha256(out_pptx),
        "rollback_snapshot": str(backup_pptx) if backup_pptx else None,
        "before_slide_ids": [s["slide_id"] for s in before_slides],
        "after_slide_ids": [s["slide_id"] for s in actual],
        "changed_slides": sorted(changed),
        "untouched_slides": [s["slide_index"] for s in before_slides if s["slide_index"] not in changed],
        "operations": operations,
    }
    return {"slides_manifest": slide_manifest(actual, base_evidence), "deck_diff": deck_diff, "slide_count": len(actual)}


def cmd_probe(args):
    info, env = discover_inputs(args.input_dir), probe_environment()
    decks, pdfs = [], []
    for file in info["files"]:
        name = file["path"]
        path = safe_path(args.input_dir, name)
        if file["ext"] in {".pptx", ".potx"}:
            try:
                decks.append({"file": name, "slides": inspect_pptx_slides(path)})
            except (OSError, ValueError, LookupError, BadZipFile) as exc:
                decks.append({"file": name, "error": str(exc)})
        if file["ext"] == ".pdf":
            try:
                pages = pdf_text_pages(path)
                pdfs.append({"file": name, "pages": len(pages), "has_text": [bool(p.strip()) for p in pages]})
            except (OSError, ValueError) as exc:
                pdfs.append({"file": name, "error": str(exc)})
    if args.inventory_out:
        write_json(args.inventory_out, {"inputs": info, "environment": env, "decks": decks, "pdf_sources": pdfs})
    case = info["case"] or {}
    status = "indeterminate" if info["case_error"] else "partial"
    checkpoint = {
        "case_id": case.get("case_id"), "output_contract": case.get("output_contract"),
        "editable_sources": [], "exports": {}, "slides_manifest": [], "deck_diff": None, "environment_probe": env,
        "run_status": {"status": status, "reasons": [info["case_error"] or "Presentation inventory saved."],
                       "handover": "Author deck_spec.json or edit_plan.json and run build/edit."},
    }
    write_json(args.output, checkpoint)
    print(json.dumps({"status": status, "decks_found": len(decks), "pptx_lib": env["python_modules"]["pptx"]}))
    return 0


def cmd_build_or_edit(args):
    from ppt_edit_audit import audit_deck_edit

    info, env = discover_inputs(args.input_dir), probe_environment()
    case = info["case"] or {}
    out_dir = args.out_dir or args.pptx.parent
    res_path = args.result or (out_dir / "result.json")
    source = args.source_pptx if args.mode == "edit" else None
    spec = read_json(args.edits if source else args.spec)
    payload = dict(spec.get("contract_fields", {}))
    payload.update({
        "case_id": case.get("case_id"), "output_contract": case.get("output_contract"),
        "editable_sources": [], "exports": {}, "slides_manifest": [], "deck_diff": None, "environment_probe": env,
    })
    if not env["python_modules"]["pptx"]:
        reason = "python-pptx unavailable; build/edit cannot create an editable PPTX."
        payload["run_status"] = {"status": "indeterminate", "reasons": [reason]}
        write_json(res_path, payload)
        print(json.dumps({"status": "indeterminate", "message": reason}))
        return 2
    if source:
        meta = edit_existing_deck(args.input_dir, source, spec, args.pptx, args.backup_pptx, env)
    else:
        meta = build_new_deck(args.input_dir, spec, args.pptx, env)

    def relative(path):
        return os.path.relpath(path, res_path.parent)

    pptx = relative(args.pptx)
    exports = {"pptx": pptx}
    payload.update(meta, editable_sources=[pptx], exports=exports)
    render_rep = render_pptx(args.pptx, out_dir) if args.render else {"errors": ["PDF/PNG render not requested."]}
    if render_rep.get("pdf"):
        exports["pdf"] = relative(render_rep["pdf"])
    if render_rep.get("pngs"):
        exports["pngs"] = [relative(p) for p in render_rep["pngs"]]
    payload["render_report"] = render_rep
    reasons = [info["case_error"]] if info["case_error"] else list(render_rep["errors"])
    status = "indeterminate" if info["case_error"] else "partial" if reasons else "success"
    payload["run_status"] = {"status": status, "reasons": reasons}
    write_json(res_path, payload)
    audit = audit_deck_edit(args.input_dir, args.pptx, res_path, source, edit_plan=spec if source else None)
    if audit["issues"]:
        if status == "success":
            status = "partial"
        reasons.extend(f"{item['code']}: {item.get('field') or item.get('message') or item.get('slide_index') or ''}".rstrip(": ")
                       for item in audit["issues"])
    payload["run_status"] = {"status": status, "reasons": list(dict.fromkeys(reasons))}
    write_json(res_path, payload)
    print(json.dumps({"status": status, "slide_count": meta["slide_count"], "exports": exports}, ensure_ascii=False))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    probe = sub.add_parser("probe")
    probe.add_argument("--input-dir", required=True, type=Path)
    probe.add_argument("--output", required=True, type=Path)
    probe.add_argument("--inventory-out", type=Path)
    for mode in ("build", "edit"):
        p = sub.add_parser(mode)
        p.add_argument("--input-dir", required=True, type=Path)
        if mode == "build":
            p.add_argument("--spec", required=True, type=Path)
        else:
            p.add_argument("--source-pptx", required=True, type=Path)
            p.add_argument("--edits", required=True, type=Path)
            p.add_argument("--backup-pptx", type=Path)
        p.add_argument("--pptx", required=True, type=Path)
        p.add_argument("--render", action="store_true")
        p.add_argument("--out-dir", type=Path)
        p.add_argument("--result", type=Path)
    args = parser.parse_args()
    try:
        return cmd_probe(args) if args.mode == "probe" else cmd_build_or_edit(args)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, BadZipFile, ParseError) as exc:
        print(f"{args.mode}: {exc}", file=sys.stderr)
        if args.mode != "probe":
            res_path = args.result or ((args.out_dir or args.pptx.parent) / "result.json")
            try:
                case = read_json(args.input_dir / "case.json")
                write_json(res_path, {
                    "case_id": case.get("case_id"), "output_contract": case.get("output_contract"),
                    "editable_sources": [], "exports": {}, "slides_manifest": [], "deck_diff": None,
                    "run_status": {"status": "indeterminate", "reasons": [str(exc)]},
                })
            except (OSError, ValueError):
                pass
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
