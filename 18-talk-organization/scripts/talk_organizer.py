#!/usr/bin/env python3
"""Build or adapt an editable, timed talk with physical Q&A and backup slides."""

from __future__ import annotations

import argparse
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import sys
import tempfile
from zipfile import ZipFile

sys.dont_write_bytecode = True

from talk_common import (
    AUDIENCE_PROFILES, DIVIDER_TITLE, as_minutes, case_asset, discover_inputs, frozen_constraints,
    norm_space, optional_module, probe_environment, read_json, read_source, scoped_path, write_json,
)
from talk_physical import TAG, recommended_fonts
from talk_render import render_pptx


def open_presentation(pptx, path: Path):
    if path.suffix.lower() == ".pptx":
        return pptx.Presentation(path)
    if path.suffix.lower() != ".potx":
        raise ValueError("Expected a .pptx deck or .potx template")
    stream = BytesIO()
    with ZipFile(path) as original, ZipFile(stream, "w") as converted:
        types = original.read("[Content_Types].xml")
        mime = b"application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"
        if mime not in types:
            raise ValueError("Invalid .potx template content type")
        for entry in original.infolist():
            data = (types.replace(mime, b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml")
                    if entry.filename == "[Content_Types].xml" else original.read(entry))
            converted.writestr(entry, data)
    stream.seek(0)
    return pptx.Presentation(stream)


def import_template_masters(prs, template):
    """Copy the target master graph with its original relationship IDs and distinct part names."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.opc.package import _Relationship
    from pptx.opc.packuri import PackURI

    if (prs.slide_width, prs.slide_height) != (template.slide_width, template.slide_height):
        raise ValueError("Starting deck and separate template must have equal slide dimensions")
    package = prs.part.package
    names = {part.partname for part in package.iter_parts()}
    cloned = {}

    def clone(part):
        if part in cloned:
            return cloned[part]
        original = PurePosixPath(part.partname)
        name = original
        index = 0
        while str(name) in names:
            index += 1
            name = original.with_name(f"talkTemplate{index}_{original.name}")
        names.add(str(name))
        copied = type(part).load(PackURI(str(name)), part.content_type, package, part.blob)
        cloned[part] = copied
        for rel in part.rels.values():
            target = rel.target_ref if rel.is_external else clone(rel.target_part)
            copied.rels._rels[rel.rId] = _Relationship(copied.partname.baseURI, rel.rId, rel.reltype,
                                                       "External" if rel.is_external else "Internal", target)
        return copied

    entries = prs._element.get_or_add_sldMasterIdLst()
    master_id = max((int(entry.get("id", "2147483647")) for entry in entries), default=2147483647)
    first_imported = len(prs.slide_masters)
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.oxml.ns import qn

    layout_id = max((int(entry.get("id")) for master in prs.slide_masters
                     for entry in master._element.findall(".//" + qn("p:sldLayoutId"))), default=0)
    for master in template.slide_masters:
        part = clone(master.part)
        for layout_entry in part._element.findall(".//" + qn("p:sldLayoutId")):
            layout_id += 1
            layout_entry.set("id", str(layout_id))
        master_id += 1
        entry = OxmlElement("p:sldMasterId")
        entry.set("id", str(master_id))
        entry.set(qn("r:id"), prs.part.relate_to(part, RT.SLIDE_MASTER))
        entries.append(entry)
    return list(prs.slide_masters)[first_imported:]


def select_layout(masters, spec: dict, role: str):
    from pptx.enum.shapes import PP_PLACEHOLDER as PH

    layouts = [layout for master in masters for layout in master.slide_layouts]
    if not layouts:
        raise ValueError("Template has no slide layouts")
    requested = spec.get("layout") or spec.get("layout_name")
    if requested:
        matches = [layout for layout in layouts if layout.name.casefold() == requested.casefold()]
        if len(matches) != 1:
            raise ValueError(f"Unknown or ambiguous layout: {requested}")
        return matches[0]

    def score(layout):
        name = layout.name.casefold()
        placeholders = {ph.placeholder_format.type for ph in layout.placeholders}
        has_title = bool(placeholders & {PH.TITLE, PH.CENTER_TITLE})
        has_body = bool(placeholders & {PH.BODY, PH.OBJECT, PH.SUBTITLE})
        if role == "divider":
            return (4 * any(term in name for term in ("section", "divider", "章节", "分隔"))
                    + 2 * (has_title and not has_body) + has_title)
        if role == "cover":
            return 5 * (PH.CENTER_TITLE in placeholders) + 2 * ("title slide" in name) + has_title + has_body
        return (5 * (has_title and has_body) + 2 * any(term in name for term in ("content", "内容"))
                + has_title - 3 * (PH.CENTER_TITLE in placeholders)
                - 2 * any(term in name for term in ("section", "divider", "章节", "分隔")))

    return max(layouts, key=score)


def write_text(frame, lines, fonts, size, *, bold=False):
    from pptx.enum.text import MSO_AUTO_SIZE
    from pptx.oxml.ns import qn
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Pt

    frame.clear()
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    for i, line in enumerate(lines):
        paragraph = frame.paragraphs[0] if not i else frame.add_paragraph()
        paragraph.space_before = Pt(0)
        paragraph.space_after = Pt(3 if len(lines) > 1 else 0)
        prop = paragraph._p.get_or_add_pPr()
        prop.append(OxmlElement("a:buNone"))
        run = paragraph.add_run()
        run.text = str(line)
        run.font.name = fonts[0]
        run.font.size = Pt(size)
        run.font.bold = bold
        properties = run._r.get_or_add_rPr()
        ea = properties.find(qn("a:ea"))
        if ea is None:
            ea = OxmlElement("a:ea")
            properties.append(ea)
        ea.set("typeface", fonts[1])


def media_specs(spec, single, plural):
    values = spec.get(plural, [])
    if not isinstance(values, list):
        raise ValueError(f"{plural} must be a list")
    return [*([spec[single]] if single in spec else []), *values]


def place_media(slide, figures, tables, input_dir, box, fonts):
    from pptx.parts.image import Image
    from pptx.util import Inches

    left, top, width, height = box
    tiles = len(figures) + len(tables)
    cols = min(tiles, 2)
    rows = (tiles + cols - 1) // cols
    cell_w, cell_h = width / cols, height / rows
    for i, item in enumerate(figures + tables):
        if not isinstance(item, dict):
            raise ValueError("Figure and table specs must be objects")
        x, y = left + i % cols * cell_w, top + i // cols * cell_h
        w, h = cell_w - .13, cell_h - .10
        caption = item.get("caption")
        if caption:
            h -= .36
            label = slide.shapes.add_textbox(Inches(x), Inches(y + h), Inches(w), Inches(.36))
            write_text(label.text_frame, [caption], fonts, 12)
        if i < len(figures):
            path = scoped_path(input_dir, item.get("file") or item.get("path"))
            px_w, px_h = Image.from_file(str(path)).size
            scale = min(w / px_w, h / px_h)
            image_w, image_h = px_w * scale, px_h * scale
            picture = slide.shapes.add_picture(str(path), Inches(x + (w - image_w) / 2),
                                               Inches(y + (h - image_h) / 2),
                                               Inches(image_w), Inches(image_h))
            picture._element.nvPicPr.cNvPr.set("descr", str(caption or path.name))
        else:
            data = item.get("rows")
            if item.get("headers"):
                data = [item["headers"], *(data or [])]
            if (not isinstance(data, list) or not data or not isinstance(data[0], list) or not data[0]
                    or any(not isinstance(row, list) or len(row) != len(data[0]) for row in data)):
                raise ValueError("A native table requires rectangular, nonempty rows")
            table = slide.shapes.add_table(len(data), len(data[0]), Inches(x), Inches(y),
                                           Inches(w), Inches(min(h, .5 * len(data)))).table
            for row, values in enumerate(data):
                for col, value in enumerate(values):
                    write_text(table.cell(row, col).text_frame, [value], fonts, 12, bold=row == 0)


def populate_slide(prs, slide, spec, role, input_dir, fonts):
    from pptx.enum.shapes import PP_PLACEHOLDER as PH
    from pptx.util import Inches

    sw, sh = prs.slide_width / 914400, prs.slide_height / 914400
    title = slide.shapes.title
    if title is None:
        title = slide.shapes.add_textbox(Inches(.55), Inches(.36), Inches(sw - 1.1), Inches(.86))
    # Preserve the template's title position while allowing a title to wrap in its own box.
    write_text(title.text_frame, [spec["claim"]], fonts, 26 if role in {"cover", "divider"} else 24,
               bold=True)
    figures = media_specs(spec, "figure", "figures")
    tables = media_specs(spec, "table", "tables")
    bullets = [str(bullet) for bullet in spec.get("bullets", [])]
    if spec.get("conditions"):
        bullets.append("Scope: " + spec["conditions"])
    body = next((ph for ph in slide.placeholders if ph.placeholder_format.type in
                 {PH.BODY, PH.OBJECT, PH.SUBTITLE} and ph.has_text_frame), None)
    upper = max(1.45, (title.top + title.height) / 914400 + .16)
    if bullets:
        if figures or tables:
            body = slide.shapes.add_textbox(Inches(.55), Inches(upper), Inches(sw * .37),
                                            Inches(sh - upper - .45))
        elif role == "qa":
            body = slide.shapes.add_textbox(Inches(.55), Inches(upper), Inches(sw - 1.1),
                                            Inches(sh - upper - .8))
        elif body is None or body.top < title.top + title.height:
            body = slide.shapes.add_textbox(Inches(.55), Inches(upper), Inches(sw - 1.1),
                                            Inches(sh - upper - .45))
        write_text(body.text_frame, bullets, fonts, 17)
    if figures or tables:
        x = sw * .42 if bullets else .55
        place_media(slide, figures, tables, input_dir, (x, upper, sw - x - .55, sh - upper - .5), fonts)


def asset_path(input_dir, case, plan, key, *aliases):
    frozen = case_asset(case, key, *aliases)
    supplied = plan.get(key)
    if frozen and supplied and scoped_path(input_dir, frozen) != scoped_path(input_dir, supplied):
        raise ValueError(f"{key} differs from case.json")
    return scoped_path(input_dir, frozen or supplied) if frozen or supplied else None


def plan_rows(plan: dict, constraints: dict) -> tuple[list, list]:
    main = plan.get("main_slides")
    backup = plan.get("backup_slides", [])
    if not isinstance(main, list) or not main or not isinstance(backup, list):
        raise ValueError("Provide a nonempty main_slides list and an optional backup_slides list")
    for row in main + backup:
        if not isinstance(row, dict) or not isinstance(row.get("claim"), str) or not row["claim"].strip():
            raise ValueError("Each content slide requires a claim")
    if len(main) > constraints["max_slides"]:
        raise ValueError("Main slides exceed case.json max_slides")
    minutes = [as_minutes(row.get("time_min")) for row in main]
    if any(value <= 0 for value in minutes):
        raise ValueError("Every main slide needs a positive time_min")
    if sum(minutes) > as_minutes(constraints["duration_min"]):
        raise ValueError("Main times exceed case.json duration_min")
    if any(as_minutes(row.get("time_min", 0)) != 0 for row in backup):
        raise ValueError("Backup slides must have zero main-talk time")
    notes = [norm_space(row["speaker_notes"]).casefold() if isinstance(row.get("speaker_notes"), str)
             else "" for row in main]
    if not all(notes) or len(notes) != len(set(notes)):
        raise ValueError("Every main slide needs distinct, nonempty speaker notes")
    return main, backup


def build_talk_deck(input_dir: Path, plan: dict, out_pptx: Path, env: dict | None = None) -> dict:
    pptx = optional_module("pptx")
    if not pptx:
        raise ValueError("python-pptx is required to build or adapt the editable deck")
    case = read_json(input_dir / "case.json")
    constraints, problems = frozen_constraints(case)
    if problems:
        raise ValueError("Missing, invalid, or conflicting frozen constraints: " +
                         ", ".join(problem["field"] for problem in problems))
    for key, value in constraints.items():
        for alias in (key, "goal") if key == "report_goal" else (key,):
            if alias in plan and plan[alias] != value:
                raise ValueError(f"Plan {alias} differs from case.json")
    main, backup = plan_rows(plan, constraints)
    template = asset_path(input_dir, case, plan, "template_file", "template", "template_path")
    start = asset_path(input_dir, case, plan, "starting_deck", "starting_deck_file", "starting_pptx")
    if start and start.suffix.lower() != ".pptx":
        raise ValueError("The starting deck must be a .pptx")
    if out_pptx.resolve() in {start, template} or out_pptx.resolve().is_relative_to(input_dir.resolve()):
        raise ValueError("Write the output deck outside the frozen input directory")
    prs = open_presentation(pptx, start or template) if start or template else pptx.Presentation()
    if not start and not template:
        from pptx.util import Inches
        prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    masters = (import_template_masters(prs, open_presentation(pptx, template))
               if start and template and start != template else list(prs.slide_masters))
    seed_entries = list(prs.slides._sldIdLst)
    seed_slides = list(prs.slides)
    kept = set()
    ordering = []
    ordered_slides = []
    manifest = []
    changes = []
    latin, cjk = recommended_fonts()
    env = env or {}
    fonts = (plan.get("latin_font") or env.get("recommended_latin_font") or latin,
             plan.get("cjk_font") or env.get("recommended_cjk_font") or cjk)
    qa = plan.get("qa_preparation")
    if not isinstance(qa, list) or not qa:
        raise ValueError("Provide at least one structured qa_preparation item")

    def add_slide(spec, tier, role, position=None, question_index=None):
        claim = spec["claim"]
        source_index = spec.get("source_slide")
        figures = media_specs(spec, "figure", "figures")
        tables = media_specs(spec, "table", "tables")
        if source_index is not None:
            if not start or type(source_index) is not int or not 1 <= source_index <= len(seed_slides) or source_index in kept:
                raise ValueError(f"Invalid or reused starting-deck source_slide: {source_index!r}")
            kept.add(source_index)
            slide, entry = seed_slides[source_index - 1], seed_entries[source_index - 1]
            title = slide.shapes.title
            existing_claim = title.text if title is not None else next(
                (shape.text for shape in slide.shapes if shape.has_text_frame and shape.text.strip()), "")
            if norm_space(existing_claim) != norm_space(claim):
                raise ValueError(f"Claim must match the retained slide title (source_slide={source_index})")
            if figures or tables or spec.get("layout") or spec.get("layout_name"):
                raise ValueError("Use a new slide for replacement layout or media")
            changes.append({"action": "retain", "source_slide": source_index, "slide_index": len(manifest) + 1,
                            "reason": spec.get("disposition_reason", "Selected in the supplied main/backup plan")})
        else:
            layout = select_layout(masters, spec, role)
            slide = prs.slides.add_slide(layout)
            entry = prs.slides._sldIdLst[-1]
            populate_slide(prs, slide, spec, role, input_dir, fonts)
            changes.append({"action": "add", "slide_index": len(manifest) + 1, "role": role})
        time = spec.get("time_min", 0)
        slide._element.cSld.set("name", f"{TAG}:{role}:{as_minutes(time)}")
        slide._element.attrib.pop("show", None)
        notes = spec.get("speaker_notes", "")
        if notes:
            notes_frame = slide.notes_slide.notes_text_frame
            if notes_frame is None:
                raise ValueError("This slide's notes part has no editable body")
            notes_frame.text = notes
        elif slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text
        ordering.append(entry)
        ordered_slides.append(slide)
        manifest.append({"slide_index": len(manifest) + 1, "slide_id": slide.slide_id,
                         "deck_tier": tier, "role": role, "claim": claim, "time_min": time,
                         "bullets": spec.get("bullets", []), "conditions": spec.get("conditions", ""),
                         "evidence_strength": spec.get("evidence_strength", "unspecified"),
                         "speaker_notes": notes, "source_anchors": spec.get("source_anchors", []),
                         "figures": figures, "tables": tables, "layout": slide.slide_layout.name,
                         "source_slide": source_index, "qa_index": question_index,
                         "plan_position": position})

    for i, spec in enumerate(main, 1):
        add_slide(spec, "main", "cover" if i == 1 else "main", position=i)
    add_slide({"claim": DIVIDER_TITLE}, "backup", "divider")
    for i, spec in enumerate(backup, len(main) + 1):
        add_slide(spec, "backup", "backup", position=i)
    index_map = {row["plan_position"]: row["slide_index"] for row in manifest if row["plan_position"]}
    questions = []
    from pptx.util import Inches

    for i, item in enumerate(qa, 1):
        if not isinstance(item, dict) or not isinstance(item.get("question"), str) or not item["question"].strip():
            raise ValueError("Each Q&A item requires a question")
        link = item.get("supporting_slide")
        answers = item.get("answer_points")
        if type(link) is not int or link not in index_map or not isinstance(answers, list) or not answers or any(
            not isinstance(answer, str) or not answer.strip() for answer in answers
        ):
            raise ValueError("Each Q&A item requires supporting_slide and nonempty answer_points")
        physical_link = index_map[link]
        question = {"claim": item["question"], "bullets": answers,
                    "speaker_notes": item.get("speaker_notes", ""),
                    "source_anchors": item.get("source_anchors", []),
                    "evidence_strength": item.get("evidence_strength", "moderate_conditional")}
        add_slide(question, "backup", "qa", question_index=i)
        qa_slide = ordered_slides[-1]
        link_box = qa_slide.shapes.add_textbox(Inches(.55), prs.slide_height - Inches(.62),
                                                Inches(3), Inches(.4))
        write_text(link_box.text_frame, [f"Supporting slide {physical_link}"], fonts, 13, bold=True)
        link_box.click_action.target_slide = ordered_slides[physical_link - 1]
        questions.append({**item, "supporting_slide": physical_link, "qa_slide": manifest[-1]["slide_index"]})

    # Move slide ID elements, preserving retained slide parts, masters, artwork, and notes.
    slides_list = prs.slides._sldIdLst
    pruned = {slide.part for i, slide in enumerate(seed_slides, 1) if i not in kept}
    from pptx.oxml.ns import qn
    for i, entry in enumerate(seed_entries, 1):
        if i in kept:
            part = seed_slides[i - 1].part
            for rel in list(part.rels.values()):
                if not rel.is_external and rel.target_part in pruned:
                    for element in list(part._element.iter()):
                        if element.get(qn("r:id")) == rel.rId:
                            element.getparent().remove(element)
                    part.drop_rel(rel.rId)
            continue
        prs.part.drop_rel(entry.rId)
        slides_list.remove(entry)
        if start:
            changes.append({"action": "prune", "source_slide": i, "reason": "Outside the supplied main/backup plan"})
    for entry in ordering:
        slides_list.append(entry)

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out_pptx.parent) as directory:
        temporary = Path(directory) / out_pptx.name
        prs.save(temporary)
        os.replace(temporary, out_pptx)
    return {"slides_manifest": manifest, "qa_preparation": questions, "change_record": changes,
            "template_record": {"template_file": template.relative_to(input_dir.resolve()).as_posix() if template else None,
                                "starting_deck": start.relative_to(input_dir.resolve()).as_posix() if start else None,
                                "master_count": len(prs.slide_masters), "latin_font": fonts[0], "cjk_font": fonts[1]},
            "talk_constraints": {**constraints, "goal": constraints["report_goal"],
                                 "main_slide_count": len(main), "backup_slide_count": len(prs.slides) - len(main),
                                 "total_allocated_min": float(sum(as_minutes(row["time_min"]) for row in main))}}


def checkpoint(info, env):
    case = info["case"] or {}
    constraints, problems = frozen_constraints(case)
    reasons = [info["case_error"]] if info["case_error"] else [
        f"Invalid frozen constraint: {problem['field']}" for problem in problems]
    if not info["case_error"] and (not isinstance(case.get("case_id"), str) or not case["case_id"].strip()):
        reasons.append("case.json requires a nonempty case_id")
    return {"case_id": case.get("case_id"), "output_contract": case.get("output_contract"),
            "editable_sources": [], "exports": {}, "talk_constraints": constraints, "slides_manifest": [],
            "qa_preparation": [], "deferred_items": [], "environment_probe": env,
            "run_status": {"status": "indeterminate" if reasons else "partial",
                           "reasons": reasons or ["Input probe complete. Build and audit are pending."]}}


def cmd_probe(args):
    info = discover_inputs(args.input_dir)
    env = probe_environment()
    targets = [args.output, *([args.probe_out] if args.probe_out else [])]
    if any(path.resolve().is_relative_to(args.input_dir.resolve()) for path in targets):
        print("Write probe outputs outside the frozen input directory.", file=sys.stderr)
        return 1
    payload = checkpoint(info, env)
    write_json(args.output, payload)
    if args.probe_out:
        pdf_sources = {}
        for entry in info["files"]:
            name = entry["path"]
            if Path(name).suffix.lower() == ".pdf":
                try:
                    pages, method = read_source(args.input_dir, name)
                    pdf_sources[name] = {"pages": pages, "method": method,
                                         "textless_pages": [i for i, page in enumerate(pages, 1) if not page.strip()]}
                except (OSError, ValueError) as exc:
                    pdf_sources[name] = {"error": str(exc)}
        write_json(args.probe_out, {**info, "environment": env, "audience_profiles": AUDIENCE_PROFILES,
                                    "pdf_sources": pdf_sources})
    print(json.dumps({"status": payload["run_status"]["status"]}, ensure_ascii=False))
    return 0


def cmd_build(args):
    from talk_audit import audit_talk

    info = discover_inputs(args.input_dir)
    case = info["case"] or {}
    env = probe_environment()
    out_dir = args.out_dir or args.pptx.parent
    result_path = args.result or (out_dir / "result.json")
    payload = checkpoint(info, env)
    protected = {args.plan.resolve(), args.pptx.resolve()}
    if (result_path.resolve() in protected or result_path.resolve().is_relative_to(args.input_dir.resolve())
            or args.pptx.suffix.lower() != ".pptx"
            or not args.pptx.resolve().is_relative_to(result_path.parent.resolve())
            or not out_dir.resolve().is_relative_to(result_path.parent.resolve())
            or out_dir.resolve().is_relative_to(args.input_dir.resolve())):
        print("Keep result.json and its PPTX/PDF/PNG outputs together, outside the frozen input directory.",
              file=sys.stderr)
        return 1
    try:
        if info["case_error"]:
            raise ValueError(info["case_error"])
        if not isinstance(case.get("case_id"), str) or not case["case_id"].strip():
            raise ValueError("case.json requires a nonempty case_id")
        plan = read_json(args.plan)
        custom = plan.get("contract_fields", {})
        if not isinstance(custom, dict):
            raise ValueError("contract_fields must be an object")
        payload = {**custom, **payload}
        meta = build_talk_deck(args.input_dir, plan, args.pptx, env)
    except Exception as exc:
        payload["run_status"] = {"status": "indeterminate", "reasons": [str(exc)]}
        write_json(result_path, payload)
        print(json.dumps(payload["run_status"], ensure_ascii=False))
        return 1

    def relative(path):
        return Path(path).resolve().relative_to(result_path.parent.resolve()).as_posix()

    deck_rel = relative(args.pptx)
    payload.update({**meta, "editable_sources": [deck_rel], "exports": {"pptx": deck_rel},
                    "deferred_items": plan.get("deferred_items", []), "uncertainties": plan.get("uncertainties", []),
                    "run_status": {"status": "partial", "reasons": ["Preview and audit pending"]}})
    write_json(result_path, payload)
    render = render_pptx(args.pptx, out_dir) if args.render else {
        "pdf": None, "pngs": [], "renderer": None, "errors": ["PDF/PNG export was not requested"]}
    if render["pdf"]:
        payload["exports"]["pdf"] = relative(render["pdf"])
    if render["pngs"]:
        payload["exports"]["pngs"] = [relative(png) for png in render["pngs"]]
    payload["render_report"] = {"renderer": render["renderer"], "errors": render["errors"]}
    write_json(result_path, payload)
    audit = audit_talk(args.input_dir, args.pptx, result_path,
                       excluded_sources={args.plan.resolve()})
    reasons = [*render["errors"], *(issue["code"] for issue in audit["issues"])]
    reasons.extend(item["code"] for item in audit["unavailable"])
    payload["run_status"] = {"status": "partial" if reasons else "success", "reasons": list(dict.fromkeys(reasons))}
    write_json(result_path, payload)
    print(json.dumps({"status": payload["run_status"]["status"],
                      "main_slides": meta["talk_constraints"]["main_slide_count"],
                      "backup_slides": meta["talk_constraints"]["backup_slide_count"],
                      "reasons": payload["run_status"]["reasons"]}, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    probe = sub.add_parser("probe")
    probe.add_argument("--input-dir", required=True, type=Path)
    probe.add_argument("--output", required=True, type=Path)
    probe.add_argument("--probe-out", type=Path)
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
