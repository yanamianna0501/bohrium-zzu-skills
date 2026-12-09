#!/usr/bin/env python3
"""Probe real paper inputs and build a template-based editable presentation."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True

from paper_ppt_common import (
    add_picture_fit, case_duration, discover_inputs, extract_paper_inventory, input_file, inspect_template,
    load_template, optional, patch_run_cjk_font, probe_environment, read_json, render_pptx,
    table_data, template_selection, validate_case_constraints, validate_output_contract, write_json,
)
from paper_sources import resolve_pdf_figure


class BuildBlocked(ValueError):
    def __init__(self, *issues):
        self.issues = list(issues)
        super().__init__(", ".join(issue["code"] for issue in issues))


def pick_layout(prs, spec, index, issues):
    master_idx, idx = spec.get("master_index", 0), spec.get("layout_index")
    if type(master_idx) is not int or not 0 <= master_idx < len(prs.slide_masters):
        issues.append({"code": "layout_fallback", "slide_index": index, "master_index": master_idx})
        master_idx = 0
    layouts = prs.slide_masters[master_idx].slide_layouts
    if type(idx) is int and 0 <= idx < len(layouts):
        return layouts[idx]
    if idx is not None:
        issues.append({"code": "layout_fallback", "slide_index": index, "layout_index": idx})
    if spec.get("narrative_role") == "title":
        return layouts[0]
    return next((layout for layout in layouts if "content" in layout.name.lower()), layouts[min(1, len(layouts) - 1)])


def start_presentation(input_dir, case, plan, pptx):
    from pptx.util import Inches

    available = [p.relative_to(input_dir).as_posix() for p in sorted(input_dir.rglob("*"))
                 if p.suffix.lower() in {".pptx", ".potx"} and input_file(input_dir, p.relative_to(input_dir).as_posix())]
    requested, issues = template_selection(case, plan, available)
    if requested is not None:
        try:
            path = input_file(input_dir, requested)
            if path is None:
                raise ValueError("template file is missing or outside the input directory")
            probe = inspect_template(path)
            if "error" in probe:
                raise ValueError(probe["error"])
            prs = load_template(pptx, path)
            if plan.get("clear_template_slides", True):
                for position in range(len(prs.slides) - 1, -1, -1):
                    slide_id = prs.slides._sldIdLst[position]
                    prs.part.drop_rel(slide_id.rId)
                    prs.slides._sldIdLst.remove(slide_id)
            return prs, requested, requested, issues
        except Exception as exc:
            issues.append({"code": "template_fallback", "template_file": requested, "message": str(exc)})
    prs = pptx.Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    return prs, requested, None, issues


def add_text(frame, lines, size, fonts, bold=False, bullets=False):
    from pptx.util import Pt

    frame.clear()
    frame.word_wrap = True
    for index, line in enumerate(lines):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        run = paragraph.add_run()
        run.text = f"• {line}" if bullets else line
        run.font.size, run.font.bold = Pt(size), bold
        patch_run_cjk_font(run, *fonts)


def place_media(slide, spec, input_dir, sw, sh, fonts, slide_index, issues):
    from pptx.util import Inches

    fit = digest = backend = rows = None
    asked_image = spec.get("image_file") is not None or spec.get("pdf_figure") is not None
    asked_table = spec.get("table") is not None
    x, y, width, height = sw * 0.54, 1.48, sw * 0.41, sh - 2.35
    image_height = height * 0.55 if asked_table else height
    if asked_image:
        try:
            if spec.get("image_file") is not None and spec.get("pdf_figure") is not None:
                raise ValueError("select one of image_file or pdf_figure")
            with tempfile.TemporaryDirectory(prefix="paper-slide-media-") as tmp:
                if spec.get("pdf_figure") is not None:
                    path, backend = resolve_pdf_figure(input_dir, spec["pdf_figure"], Path(tmp))
                else:
                    path, backend = input_file(input_dir, spec.get("image_file")), "attachment"
                    if path is None:
                        raise ValueError("requested image is missing or outside the input directory")
                fit = add_picture_fit(slide, path, x, y, width, image_height)
                digest = sha256(path.read_bytes()).hexdigest()
        except Exception as exc:
            issues.append({"code": "missing_media", "slide_index": slide_index, "kind": "image",
                           "requested": spec.get("image_file", spec.get("pdf_figure")), "message": str(exc)})
            frame = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(width), Inches(0.6)).text_frame
            add_text(frame, ["Requested figure unavailable"], 15, fonts)
    if asked_table:
        try:
            rows = table_data(spec["table"])
            y_table = y + image_height + 0.12 if asked_image else y
            available = height - image_height - 0.12 if asked_image else height
            shape = slide.shapes.add_table(len(rows), len(rows[0]), Inches(x), Inches(y_table),
                                           Inches(width), Inches(available))
            for r, row in enumerate(rows):
                for c, cell in enumerate(row):
                    add_text(shape.table.cell(r, c).text_frame, [cell], 13, fonts,
                             bold=r == 0 and spec["table"].get("headers") is not None)
        except (ValueError, TypeError) as exc:
            issues.append({"code": "missing_media", "slide_index": slide_index, "kind": "table", "message": str(exc)})
            rows = None
    if spec.get("figure_caption") and (fit or rows):
        frame = slide.shapes.add_textbox(Inches(x), Inches(sh - 0.85), Inches(width), Inches(0.5)).text_frame
        add_text(frame, [str(spec["figure_caption"])], 11, fonts)
    return {"image_fit": fit, "image_sha256": digest, "image_backend": backend if fit else None,
            "table_cells": rows}


def slide_manifest(spec, index, claim, layout_name, media, retained=False):
    keys = ("narrative_role", "figure_ref", "figure_source_file", "figure_page", "image_file",
            "pdf_figure", "table", "duration_seconds", "layout_index", "master_index")
    anchors = spec.get("source_anchors", [])
    if isinstance(anchors, list):
        anchors = [{**anchor, "source_file": anchor.get("source_file", anchor.get("source_ref"))}
                   if isinstance(anchor, dict) else anchor for anchor in anchors]
    return {**{key: spec.get(key) for key in keys}, **media, "slide_index": index,
            "claim": claim, "bullets": spec.get("bullets", []), "layout_used": layout_name,
            "speaker_notes": str(spec.get("speaker_notes") or "").strip(),
            "source_anchors": anchors, "retained_template_slide": retained}


def build_deck(input_dir: Path, plan: dict, out_pptx: Path, env: dict, case=None) -> dict:
    if case is None and (input_dir / "case.json").is_file():
        case = read_json(input_dir / "case.json")
    specs, retained = plan.get("slides"), plan.get("retained_slides", [])
    if not isinstance(specs, list) or not isinstance(retained, list) or not all(
        isinstance(spec, dict) and isinstance(spec.get("bullets", []), list) for spec in specs + retained
    ):
        raise BuildBlocked({"code": "invalid_slide_plan", "message": "slides and retained_slides need slide objects with bullet arrays"})
    if not specs and not retained:
        raise BuildBlocked({"code": "empty_slide_plan"})
    issues = validate_case_constraints(case, plan, retained + specs, len(retained) + len(specs))
    if issues:
        raise BuildBlocked(*issues)

    pptx = optional("pptx")
    if not pptx:
        raise BuildBlocked({"code": "missing_dependency", "dependency": "python-pptx",
                            "message": "Install python-pptx and Pillow to build editable PPTX files."})
    from pptx.util import Inches

    prs, requested, template, issues = start_presentation(input_dir, case, plan, pptx)
    if len(prs.slides) != len(retained):
        raise BuildBlocked(*issues, {"code": "retained_slide_count_mismatch", "expected": len(prs.slides),
                                     "actual": len(retained), "message": "Map each retained sample in retained_slides or clear the template."})
    sw, sh = prs.slide_width / 914400, prs.slide_height / 914400
    fonts = (plan.get("latin_font") or env["recommended_latin_font"], plan.get("cjk_font") or env["recommended_cjk_font"])
    manifest = [slide_manifest(spec, i, spec.get("claim") or spec.get("title"), slide.slide_layout.name, {}, retained=True)
                for i, (slide, spec) in enumerate(zip(prs.slides, retained), 1)]
    for i, spec in enumerate(specs, len(retained) + 1):
        layout = pick_layout(prs, spec, i, issues)
        slide = prs.slides.add_slide(layout)
        title = str(spec.get("claim") or spec.get("title") or f"Slide {i}")
        is_title = spec.get("narrative_role") == "title"
        title_shape = slide.shapes.title
        if title_shape is None:
            if template:
                issues.append({"code": "layout_title_placeholder_missing", "slide_index": i, "layout": layout.name})
            title_shape = slide.shapes.add_textbox(Inches(0.6), Inches(0.4), Inches(sw - 1.2), Inches(0.8))
        add_text(title_shape.text_frame, [title], 24 if is_title else 20, fonts, bold=True)

        has_media = any(spec.get(key) is not None for key in ("image_file", "pdf_figure", "table"))
        body = next((shape for shape in slide.placeholders
                     if shape != title_shape and shape.has_text_frame
                     and int(shape.placeholder_format.type) in {2, 4, 7}), None)
        if spec.get("bullets"):
            if body is None:
                if template:
                    issues.append({"code": "layout_body_placeholder_missing", "slide_index": i, "layout": layout.name})
                body = slide.shapes.add_textbox(Inches(0.65), Inches(1.45), Inches(sw - 1.3), Inches(sh - 2.2))
            if has_media:
                body.left, body.top = Inches(0.65), Inches(1.45)
                body.width, body.height = Inches(sw * 0.45), Inches(sh - 2.2)
            add_text(body.text_frame, [str(b) for b in spec["bullets"]], 16 if is_title else 15, fonts, bullets=not is_title)

        media = place_media(slide, spec, input_dir, sw, sh, fonts, i, issues)
        record = slide_manifest(spec, i, title, layout.name, media)
        if record["speaker_notes"]:
            notes_frame = slide.notes_slide.notes_text_frame
            if notes_frame is None:
                issues.append({"code": "notes_placeholder_missing", "slide_index": i})
            else:
                notes_frame.text = record["speaker_notes"]
        manifest.append(record)

    actual_count = len(prs.slides)
    if violations := validate_case_constraints(case, plan, manifest, actual_count):
        raise BuildBlocked(*issues, *violations)
    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".paper-build-", dir=out_pptx.parent) as tmp:
        candidate = Path(tmp) / out_pptx.name
        prs.save(candidate)
        os.replace(candidate, out_pptx)
    return {"slides_manifest": manifest, "slide_count": actual_count, "template_used": template,
            "template_requested": requested, "build_issues": issues}


def base_result(case, inventory, env):
    return {"case_id": case.get("case_id"), "output_contract": case.get("output_contract"),
            "editable_sources": [], "exports": {}, "slides_manifest": [], "paper_inventory": inventory,
            "environment_probe": env}


def cmd_probe(args):
    info = discover_inputs(args.input_dir)
    env = probe_environment()
    _, inventory = extract_paper_inventory(args.input_dir, args.media_dir)
    templates = [inspect_template(args.input_dir / file) for file in inventory["templates"]]
    if args.inventory_out:
        write_json(args.inventory_out, {"inputs": info, "environment": env, "paper_inventory": inventory,
                                        "templates": templates})
    case = info["case"] or {}
    errors = ([{"code": "case_invalid", "message": info["case_error"]}] if info["case_error"] else [])
    errors += inventory["source_issues"]
    errors += [{"code": "invalid_template", "path": item["path"], "message": item["error"]}
               for item in templates if "error" in item]
    status = "indeterminate" if info["case_error"] else "partial"
    checkpoint = base_result(case, inventory, env)
    checkpoint["run_status"] = {"status": status, "reasons": errors, "handover": "Author slide_plan.json and run build and audit."}
    write_json(args.output, checkpoint)
    print(json.dumps({"status": status, "figures": inventory["figures"], "tables": inventory["tables"],
                      "pptx_lib": env["python_modules"]["pptx"], "diagnostics": errors}, ensure_ascii=False))
    return 0


def artifact_path(file, root):
    file, root = Path(file).resolve(), Path(root).resolve()
    return file.relative_to(root).as_posix() if file.is_relative_to(root) else str(file)


def cmd_build(args):
    info = discover_inputs(args.input_dir)
    env = probe_environment()
    case = info["case"] or {}
    _, inventory = extract_paper_inventory(args.input_dir)
    out_dir = args.out_dir or args.pptx.parent
    res_path = args.result or (out_dir / "result.json")
    payload = base_result(case, inventory, env)
    issues = list(inventory["source_issues"])
    try:
        plan = read_json(args.plan)
        extras = plan.get("contract_fields")
        if isinstance(extras, dict):
            payload = {**extras, **payload}
        if info["case_error"] or not case.get("case_id"):
            raise BuildBlocked({"code": "case_invalid", "message": info["case_error"] or "case.json has no case_id"})
        payload.update(audience=plan.get("audience"), duration_min=plan.get("duration_min", case_duration(case)))
        meta = build_deck(args.input_dir, plan, args.pptx, env, case)
    except (BuildBlocked, OSError, ValueError) as exc:
        issues += exc.issues if isinstance(exc, BuildBlocked) else [{"code": "build_failed", "message": str(exc)}]
        payload["run_status"] = {"status": "indeterminate", "reasons": issues}
        write_json(res_path, payload)
        print(json.dumps({"status": "indeterminate", "diagnostics": issues}, ensure_ascii=False))
        return 1

    ref = artifact_path(args.pptx, res_path.parent)
    payload.update(meta, editable_sources=[ref], exports={"pptx": ref},
                   changes=[{"action": "build_editable_deck", "template_used": meta["template_used"]}])
    issues += meta["build_issues"]
    payload["run_status"] = {"status": "partial", "reasons": [*issues, {"code": "preview_pending"}]}
    write_json(res_path, payload)
    if args.render:
        render = render_pptx(args.pptx, out_dir)
        payload["render_report"] = render
        if render["pdf"]:
            payload["exports"]["pdf"] = artifact_path(render["pdf"], res_path.parent)
        if render["pngs"]:
            payload["exports"]["pngs"] = [artifact_path(png, res_path.parent) for png in render["pngs"]]
        issues += [{"code": "preview_render_failed", "message": err} for err in render["errors"]]
        if len(render["pngs"]) != meta["slide_count"]:
            issues.append({"code": "preview_count_mismatch", "expected": meta["slide_count"], "actual": len(render["pngs"])})
    else:
        issues.append({"code": "preview_not_requested", "message": "Use --render to create the required PDF and PNG previews."})
    payload["run_status"] = {"status": "partial" if issues else "success", "reasons": issues}
    contract_issues = validate_output_contract(payload, case, res_path.parent)
    issues.extend(contract_issues)
    payload["run_status"]["status"] = "partial" if issues else "success"
    payload["uncertainties"] = issues
    write_json(res_path, payload)
    print(json.dumps({"status": payload["run_status"]["status"], "slide_count": meta["slide_count"],
                      "exports": payload["exports"], "diagnostics": issues}, ensure_ascii=False))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    probe = sub.add_parser("probe")
    probe.add_argument("--input-dir", required=True, type=Path)
    probe.add_argument("--output", required=True, type=Path)
    probe.add_argument("--inventory-out", type=Path)
    probe.add_argument("--media-dir", type=Path)
    build = sub.add_parser("build")
    build.add_argument("--input-dir", required=True, type=Path)
    build.add_argument("--plan", required=True, type=Path)
    build.add_argument("--pptx", required=True, type=Path)
    build.add_argument("--render", action="store_true")
    build.add_argument("--out-dir", type=Path)
    build.add_argument("--result", type=Path)
    args = parser.parse_args()
    return cmd_probe(args) if args.mode == "probe" else cmd_build(args)


if __name__ == "__main__":
    raise SystemExit(main())
