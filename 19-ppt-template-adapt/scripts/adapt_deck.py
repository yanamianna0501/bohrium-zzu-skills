"""Populate a target template with editable slides, then render and record the run."""

import argparse
from copy import deepcopy
from io import BytesIO
import os
from pathlib import Path
import re
import sys
import tempfile
from uuid import NAMESPACE_URL, uuid5
from zipfile import BadZipFile
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
from pptx_structure import EMU_PT, FOOTER_TYPES, Package, TEXT_TYPES, TITLE_TYPES, stage_template, template_inventory
from template_common import (InputError, contract_errors, deck_constraints, environment, executable,
                             file_hash, optional, pdf_pages, publish_result, read_json, result_fields,
                             run_tool, sha, under, update_run_status)

ROLES = {
    "cover": r"title slide|cover|封面|标题幻灯片",
    "outline": r"outline|agenda|contents|提纲|目录",
    "method": r"method|workflow|approach|方法|流程",
    "results": r"result|finding|结果|发现",
    "figure": r"figure|picture|image|图表|插图|图片",
    "comparison": r"comparison|compare|two content|对比|比较|双栏",
    "conclusion": r"conclusion|summary|takeaway|结论|总结",
    "backup": r"backup|appendix|supplement|备份|附录",
}
ROLE_ALIASES = {"methods": "method", "result": "results", "title": "cover",
                "agenda": "outline", "appendix": "backup", "discussion": "results"}
FIGURE_TYPES = {"pic", "chart", "tbl", "obj"}
FOOTER_PROMPTS = {"footer", "date", "date and time", "页脚", "日期和时间", "日期"}
INCLUDE = {"title", "body", "notes", "figures", "tables"}


def trustworthy_boxes(layout, types):
    return [ph for ph in layout["placeholders"] if ph["type"] in types and ph["bounds_emu"]
            and min(ph["bounds_emu"][2:]) > 0]


def choose_layout(inventory, role, requested, body, visual_count):
    options = [(m["index"], layout) for m in inventory["masters"] for layout in m["layouts"]]
    if not options:
        raise InputError("target template has no layouts")
    if requested is not None:
        matches = [(master, layout) for master, layout in options
                   if requested == [master, layout["index"]] or requested == layout["name"]]
        if len(matches) != 1:
            raise InputError(f"layout selector must uniquely identify a target layout: {requested!r}")
        return *matches[0], []

    def rank(option):
        _, layout = option
        title = bool(trustworthy_boxes(layout, TITLE_TYPES))
        text = trustworthy_boxes(layout, TEXT_TYPES)
        visuals = trustworthy_boxes(layout, FIGURE_TYPES)
        preferred = bool(re.search(ROLES[role], layout["name"], re.IGNORECASE))
        score = 8 * title + 4 * (bool(text) if body else 0) + 3 * min(len(visuals), visual_count)
        score += 7 * preferred + 6 * (role == "cover" and layout["type"] == "title")
        score -= 6 * (role == "figure" and layout["type"] == "picTx")
        score += 3 * (role == "comparison" and len(text) >= 2)
        score -= 6 * (role != "cover" and layout["type"] in {"title", "secHead"})
        score -= abs(len(text) - int(body) - visual_count)
        return score

    master, layout = max(options, key=rank)
    deviations = []
    if not re.search(ROLES[role], layout["name"], re.IGNORECASE):
        deviations.append(f"No role-named {role} layout selected; mapped to target layout {layout['name']!r}.")
    return master, layout, deviations


def theme_text(frame, lines, api, language, tier="minor", fallback_size=None):
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Pt

    frame.clear()
    frame.word_wrap = True
    for index, line in enumerate(lines):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        item = line if isinstance(line, dict) else {"text": line}
        paragraph.level = int(item.get("level", 0))
        run = paragraph.add_run()
        run.text = item["text"]
        properties = run._r.get_or_add_rPr()
        properties.set("lang", language)
        if "bold" in item:
            run.font.bold = bool(item["bold"])
        for script, short in (("latin", "lt"), ("ea", "ea"), ("cs", "cs")):
            element = OxmlElement(f"a:{script}")
            element.set("typeface", f"+{'mj' if tier == 'major' else 'mn'}-{short}")
            properties.append(element)
        if fallback_size is not None:
            run.font.size = Pt(fallback_size)
            run.font.color.theme_color = api.MSO_THEME_COLOR.TEXT_1


def safe_box(width, height, top, bottom):
    return [int(width * .075), int(height * top), int(width * .85), int(height * (bottom - top))]


def place_text(slide, target, box, lines, api, language, tier, fallback_size=None):
    if target is None:
        target = slide.shapes.add_textbox(*box)
        if lines:
            target.name = "Body" if tier == "minor" else "Title"
    theme_text(target.text_frame, lines, api, language, tier, fallback_size)
    return target


def bind_visual_placeholder(slide, item, visual_box):
    """Keep the layout placeholder reference on an editable picture or graphic frame."""
    _, meta = visual_box
    if meta is None:
        return None
    original = slide.placeholders[meta["idx"]]
    source = original._element.nvSpPr.nvPr
    attributes = item._element[0].nvPr
    attributes.insert(0, deepcopy(source.ph))
    original._element.getparent().remove(original._element)
    return meta["idx"]


def copy_start(source, number):
    slide = source.slides[number - 1]
    title = slide.shapes.title
    content = {"title": title.text if title is not None else "", "body": [], "figures": [],
               "tables": [], "notes": [], "unsupported": [], "shape_ids": []}
    for shape in slide.shapes:
        if title is not None and shape.shape_id == title.shape_id:
            content["shape_ids"].append(shape.shape_id)
            continue
        if shape.is_placeholder and shape.placeholder_format.type.name in {"FOOTER", "DATE", "SLIDE_NUMBER"}:
            continue
        if shape.shape_type.name == "PICTURE" or shape._element.tag.endswith("}pic"):
            image = shape.image
            content["figures"].append({"source_shape_id": shape.shape_id, "data": image.blob,
                                       "size": image.size, "ext": image.ext,
                                       "was_cropped": any(abs(getattr(shape, f"crop_{edge}", 0)) > .001
                                                          for edge in ("left", "top", "right", "bottom")),
                                       "was_rotated": abs(shape.rotation) > .01})
        elif shape.has_table:
            table = shape.table
            content["tables"].append({"source_shape_id": shape.shape_id,
                                      "rows": [[cell.text for cell in row.cells] for row in table.rows]})
            if any(cell.is_merge_origin for row in table.rows for cell in row.cells):
                content["unsupported"].append(f"table {shape.shape_id}: merged-cell geometry removed")
        elif shape.has_text_frame and shape.text.strip():
            content["body"].extend({"text": p.text, "level": p.level}
                                   for p in shape.text_frame.paragraphs if p.text.strip())
        elif not shape.is_placeholder:
            content["unsupported"].append(f"shape {shape.shape_id}: {shape.shape_type.name}")
        content["shape_ids"].append(shape.shape_id)
    if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
        content["notes"] = [p.text for p in slide.notes_slide.notes_text_frame.paragraphs if p.text.strip()]
    return content


def resolve_visuals(page, previous, root, pptx, deviations, issues):
    figures = []
    old = {fig["source_shape_id"]: fig for fig in previous.get("figures", [])}
    rows = page.get("figures")
    if rows is None:
        rows = [{"source_shape_id": key, "id": None} for key in old]
    for entry in rows:
        try:
            source_shape = entry.get("source_shape_id")
            if "file" in entry:
                image_path = under(root, entry["file"])
                image = pptx.parts.image.Image.from_file(str(image_path))
                visual = {"data": image.blob, "size": image.size, "ext": image.ext}
            elif source_shape in old:
                visual = old[source_shape]
                if visual["was_cropped"]:
                    deviations.append(f"Figure from starting shape {source_shape}: restored the full uncropped asset.")
                if visual["was_rotated"]:
                    deviations.append(f"Figure from starting shape {source_shape}: removed source rotation.")
            else:
                raise InputError("figure needs an input file or a valid source_shape_id")
            figures.append({**entry, **visual})
            if not entry.get("id") or not entry.get("source_file"):
                issues.append(f"Figure {source_shape or entry.get('file')} needs a grounded id and source_file.")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            issues.append(f"Figure {entry.get('id')}: {exc}")
    tables = page.get("tables", previous.get("tables", []))
    valid_tables = []
    for item in tables:
        rows = item.get("rows", [])
        if (not rows or not rows[0] or any(len(row) != len(rows[0]) for row in rows)
                or any(not isinstance(cell, (str, int, float)) for row in rows for cell in row)):
            issues.append("A native table requires a nonempty rectangular scalar cell matrix.")
        else:
            valid_tables.append(item)
    return figures, valid_tables


def crop_box(container, size):
    left, top, width, height = container
    iw, ih = size
    scale = min(width / iw, height / ih)
    new_width, new_height = round(iw * scale), round(ih * scale)
    return [left + (width - new_width) // 2, top + (height - new_height) // 2, new_width, new_height]


def intersects(left, right, clearance=0):
    return (min(left[0] + left[2], right[0] + right[2]) - max(left[0], right[0]) > clearance
            and min(left[1] + left[3], right[1] + right[3]) - max(left[1], right[1]) > clearance)


def distribute(box, count, gap):
    if not count:
        return []
    x, y, width, height = box
    cols = min(2, count)
    nrows = (count + cols - 1) // cols
    tile_w = (width - (cols - 1) * gap) // cols
    tile_h = (height - (nrows - 1) * gap) // nrows
    if min(tile_w, tile_h) <= 0:
        raise InputError("visual containers do not fit this layout")
    return [[x + i % cols * (tile_w + gap), y + i // cols * (tile_h + gap), tile_w, tile_h]
            for i in range(count)]


def add_footers(slide, layout, number, label, seed_text):
    from pptx.oxml.xmlchemy import OxmlElement

    records = {}
    for kind, rule in layout["footer_policy"].items():
        collection = (slide.slide_layout.placeholders if rule["source"] == "layout" else
                      slide.slide_layout.slide_master.placeholders)
        original = next((ph for ph in collection if ph.placeholder_format.idx == rule["idx"]), None)
        if original is None:
            continue
        text = str(number) if kind == "sldNum" else (label if label is not None and kind == "ftr"
                 else seed_text.get(kind, rule["text"]))
        if not text or text.strip().casefold() in FOOTER_PROMPTS:
            continue
        slide.shapes.clone_placeholder(original)
        target = slide.placeholders[rule["idx"]]
        if rule["source"] == "master" and rule["bounds_emu"]:
            target.left, target.top, target.width, target.height = rule["bounds_emu"]
        target.text_frame.clear()
        paragraph = target.text_frame.paragraphs[0]
        if kind == "sldNum":
            field = OxmlElement("a:fld")
            field.set("id", "{" + str(uuid5(NAMESPACE_URL, f"slide-number:{number}")).upper() + "}")
            field.set("type", "slidenum")
            value = OxmlElement("a:t")
            value.text = text
            field.append(value)
            paragraph._p.append(field)
        else:
            paragraph.text = text
        records[kind] = {"placeholder_idx": rule["idx"], "shape_id": target.shape_id, "text": text}
    return records


def compose_slide(presentation, page, earlier, template, state, number):
    from pptx.enum import dml
    from pptx.enum.text import MSO_ANCHOR
    from pptx.util import Pt

    previous = copy_start(earlier, page["source_slide"]) if "source_slide" in page else {}
    role = ROLE_ALIASES.get(page.get("role"), page.get("role"))
    if role not in ROLES:
        raise InputError(f"slide {number}: unknown role {role!r}; use {', '.join(ROLES)}")
    title = page.get("title", previous.get("title", ""))
    body = page.get("body", previous.get("body", []))
    columns = page.get("columns", [])
    notes = page.get("notes", previous.get("notes", []))
    if isinstance(notes, list):
        notes = "\n".join(notes)
    if not isinstance(title, str) or not isinstance(notes, str) or not isinstance(body, list):
        raise InputError(f"slide {number}: title and notes must be text, and body must be an array")
    if columns and (role != "comparison" or len(columns) != 2 or
                    any(not isinstance(items, list) or not items for items in columns) or "body" in page):
        raise InputError(f"slide {number}: comparison columns require two arrays and replace body")
    if columns:
        body = []
    evidence = page.get("evidence", [])
    language = page.get("language", state["language"])
    deviations, issues = [], []
    if not title.strip() or not notes.strip() or not evidence:
        issues.append("Slide needs a title, speaker notes and page-level source evidence.")
    figures, tables = resolve_visuals(page, previous, state["inputs"], sys.modules["pptx"], deviations, issues)
    requested = page.get("layout", state["role_layouts"].get(role))
    master_index, layout, mapping = choose_layout(template, role, requested,
                                                   bool(body or columns), len(figures) + len(tables))
    deviations.extend(mapping)
    slide = presentation.slides.add_slide(presentation.slide_masters[master_index].slide_layouts[layout["index"]])
    width, height = template["dimensions_emu"]
    used = set()
    title_candidates = trustworthy_boxes(layout, TITLE_TYPES)
    title_ph = title_candidates[0] if title_candidates else None
    title_box = title_ph["bounds_emu"] if title_ph else safe_box(width, height, .05, .17)
    if title:
        placeholder = slide.placeholders[title_ph["idx"]] if title_ph else None
        title_shape = place_text(slide, placeholder, title_box, [title], dml, language, "major",
                                 None if title_ph else 28)
        used.add(title_shape.shape_id)
        if not title_ph:
            deviations.append("Target layout has no title placeholder; added a theme-bound editable title box.")
    text_candidates = trustworthy_boxes(layout, TEXT_TYPES)
    body_ph = next((ph for ph in text_candidates if ph["type"] == "subTitle"), None) if role == "cover" else None
    body_ph = body_ph or next(iter(text_candidates), None)
    body_box = body_ph["bounds_emu"] if body_ph else safe_box(width, height, .22, .85)
    if columns and (figures or tables):
        raise InputError(f"slide {number}: use a dedicated figure or table slide beside comparison columns")
    remaining = [ph for ph in trustworthy_boxes(layout, FIGURE_TYPES)
                 if not body or ph != body_ph]
    remaining.sort(key=lambda ph: (ph["type"] == "obj", ph["bounds_emu"][1], ph["bounds_emu"][0]))
    visual_count = len(figures) + len(tables)
    available_placeholders = []
    relevant = [{"pic", "obj"}] * len(figures) + [{"tbl", "obj"}] * len(tables)
    for compatible in relevant:
        fit = next((ph for ph in remaining if ph["type"] in compatible and ph not in available_placeholders
                    and not intersects(ph["bounds_emu"], title_box)
                    and not (body and intersects(ph["bounds_emu"], body_box))
                    and not any(intersects(ph["bounds_emu"], picked["bounds_emu"])
                                for picked in available_placeholders)), None)
        if fit is None:
            break
        available_placeholders.append(fit)
    visual_boxes = [(ph["bounds_emu"], ph) for ph in available_placeholders]
    if visual_count and len(visual_boxes) < visual_count:
        available = body_box if body else (visual_boxes[0][0] if visual_boxes else
                                            safe_box(width, height, .22, .85))
        if body:
            x, y, bw, bh = available
            bw_left, gap = int(bw * .40), int(width * .025)
            body_box = [x, y, bw_left, bh]
            available = [x + bw_left + gap, y, bw - bw_left - gap, bh]
        visual_boxes = [(box, None) for box in distribute(available, visual_count, int(width * .02))]
        deviations.append("Placed visuals in a documented target content-area subdivision; no separate compatible placeholders.")
    if body:
        target = slide.placeholders[body_ph["idx"]] if body_ph else None
        body_shape = place_text(slide, target, body_box, body, dml, language, "minor", None if body_ph else 18)
        if body_ph and body_box != body_ph["bounds_emu"]:
            body_shape.left, body_shape.top, body_shape.width, body_shape.height = body_box
            deviations.append(f"Partitioned inherited body placeholder {body_ph['idx']} to make room for visuals.")
        if not body_ph:
            deviations.append("Target layout has no body placeholder; added a theme-bound editable body box.")
        used.add(body_shape.shape_id)
    if columns:
        candidates = sorted(text_candidates, key=lambda ph: ph["bounds_emu"][0])[:2]
        if len(candidates) == 2 and (intersects(candidates[0]["bounds_emu"], candidates[1]["bounds_emu"]) or
                                     any(intersects(ph["bounds_emu"], title_box) for ph in candidates)):
            candidates = []
        if len(candidates) == 2:
            comparison = [(ph["bounds_emu"], slide.placeholders[ph["idx"]]) for ph in candidates]
        else:
            comparison = [(box, None) for box in distribute(body_box, 2, int(width * .02))]
            deviations.append("Target layout has no two compatible text placeholders; subdivided its content area.")
        for (box, target), lines in zip(comparison, columns):
            shape = place_text(slide, target, box, lines, dml, language, "minor", None if target else 18)
            used.add(shape.shape_id)

    figure_records, table_records = [], []
    for visual, visual_box in zip(figures, visual_boxes):
        box = visual_box[0]
        figure_id = visual.get("id")
        caption = str(figure_id or "Unmapped figure")
        if visual.get("caption"):
            caption += f"  {visual['caption']}"
        caption_height = min(int(box[3] * .24), 29 * EMU_PT)
        image_box = [box[0], box[1], box[2], box[3] - caption_height - 3 * EMU_PT]
        if min(image_box[2:]) <= 0:
            raise InputError(f"slide {number}: figure {figure_id!r} has no usable image area")
        picture = slide.shapes.add_picture(BytesIO(visual["data"]), *crop_box(image_box, visual["size"]))
        picture.name = f"Figure {figure_id or picture.shape_id}"
        picture._element.nvPicPr.cNvPr.set("descr", caption)
        placeholder_idx = bind_visual_placeholder(slide, picture, visual_box)
        used.add(picture.shape_id)
        caption_box = [box[0], box[1] + box[3] - caption_height, box[2], caption_height]
        caption_shape = place_text(slide, None, caption_box, [caption], dml, language, "minor", 11)
        caption_shape.name = "Figure caption"
        figure_records.append({key: visual[key] for key in ("id", "file", "source_file", "locator",
                               "source_shape_id") if key in visual} |
                              {"shape_id": picture.shape_id, "caption_shape_id": caption_shape.shape_id,
                               "placeholder_idx": placeholder_idx,
                               "image_sha256": sha(visual["data"]), "source_pixels": list(visual["size"]),
                               "container_emu": box})
    for item, visual_box in zip(tables, visual_boxes[len(figures):]):
        box = visual_box[0]
        rows = item["rows"]
        graphic = slide.shapes.add_table(len(rows), len(rows[0]), *box)
        placeholder_idx = bind_visual_placeholder(slide, graphic, visual_box)
        used.add(graphic.shape_id)
        table = graphic.table
        for i, values in enumerate(rows):
            for j, value in enumerate(values):
                cell = table.cell(i, j)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                cell.margin_top = cell.margin_bottom = Pt(3)
                roomy = box[2] >= len(rows[0]) * 105 * EMU_PT and box[3] >= len(rows) * 30 * EMU_PT
                theme_text(cell.text_frame, [str(value)], dml, language, fallback_size=16 if roomy else 12)
                if i == 0:
                    cell.text_frame.paragraphs[0].runs[0].font.bold = True
                    cell.text_frame.paragraphs[0].runs[0].font.color.theme_color = dml.MSO_THEME_COLOR.BACKGROUND_1
        table_records.append({"shape_id": graphic.shape_id, "rows": len(rows), "columns": len(rows[0]),
                              "placeholder_idx": placeholder_idx,
                              "source_shape_id": item.get("source_shape_id")})
    for item in list(slide.placeholders):
        if item.shape_id not in used:
            item._element.getparent().remove(item._element)
    if notes:
        slide.notes_slide.notes_text_frame.text = notes
    seed = state["seed_footers"].get((master_index, layout["index"]), {})
    footers = add_footers(slide, layout, template["first_slide_number"] + number - 1,
                          state["footer"], seed)
    if state["footer"] and "ftr" not in footers:
        deviations.append("Requested footer could not be applied under this target layout's footer policy.")
        issues.append("Requested footer is missing.")
    if previous.get("unsupported"):
        issues.extend(f"Starting deck item needs manual review: {item}." for item in previous["unsupported"])
    changes = {key: "revised" if key in page or (key == "body" and columns) else "migrated"
               for key in sorted(INCLUDE)} if previous else {}
    if previous:
        deviations.append("Rebuilt starting-slide content in target styles; original positioning and text styling were replaced.")
    return {"number": number, "role": role, "title": title, "claim": page.get("claim", title),
            "notes": notes, "duration_seconds": page.get("duration_seconds"), "evidence": evidence,
            "source_slide": page.get("source_slide"), "source_shape_ids": previous.get("shape_ids", []),
            "changes": changes, "layout": [master_index, layout["index"]], "layout_name": layout["name"],
            "layout_fingerprint": layout["fingerprint"],
            "master_fingerprint": template["masters"][master_index]["fingerprint"],
            "figures": figure_records, "tables": table_records, "footers": footers,
            "deviations": deviations, "issues": issues}


def seed_footer_values(inventory):
    values = {}
    for sample in inventory["slides"]:
        key = tuple(sample["layout"])
        sample_footers = values.setdefault(key, {})
        for element in sample["elements"]:
            token = element["placeholder"]
            if token and token[1] in FOOTER_TYPES and token[1] != "sldNum":
                text = element["footer_text"]
                if text and text.casefold() not in FOOTER_PROMPTS:
                    sample_footers.setdefault(token[1], text)
    return values


def clear_template_samples(presentation):
    from pptx.oxml.ns import qn

    slide_ids = presentation.slides._sldIdLst
    for node in list(slide_ids):
        presentation.part.drop_rel(node.rId)
        slide_ids.remove(node)
    for element in list(presentation._element):
        if element.tag == qn("p:custShowLst"):
            presentation._element.remove(element)
        elif element.tag == qn("p:extLst"):
            for extension in list(element):
                for child in list(extension):
                    if child.tag.endswith("}sectionLst"):
                        extension.remove(child)
                if not len(extension):
                    element.remove(extension)
            if not len(element):
                presentation._element.remove(element)


def render_previews(deck, output, expected_pages, font_dirs):
    soffice, poppler = executable("soffice"), executable("pdftoppm") or executable("pdftocairo")
    if not soffice or not poppler:
        raise InputError("real preview rendering requires soffice and pdftoppm (or pdftocairo)")
    with tempfile.TemporaryDirectory(prefix=".render-", dir=output) as directory:
        root = Path(directory)
        profile = (root / "office-profile").as_uri()
        font_env = None
        if font_dirs:
            dirs = list(dict.fromkeys(path.resolve(strict=True) for path in font_dirs))
            if any(not path.is_dir() for path in dirs):
                raise InputError("each --font-dir must name a readable directory")
            config = ET.Element("fontconfig")
            base_config = Path(os.environ.get("FONTCONFIG_FILE", "/etc/fonts/fonts.conf"))
            if base_config.is_file():
                ET.SubElement(config, "include", {"ignore_missing": "yes"}).text = str(base_config.resolve())
            for directory in dirs:
                ET.SubElement(config, "dir").text = str(directory)
            cache = root / "font-cache"
            cache.mkdir()
            ET.SubElement(config, "cachedir").text = str(cache)
            fontconfig = root / "fonts.conf"
            xml = ET.tostring(config, encoding="unicode")
            fontconfig.write_text('<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n' + xml,
                                  encoding="utf-8")
            font_env = os.environ | {"FONTCONFIG_FILE": str(fontconfig)}
        render_log = run_tool([soffice, f"-env:UserInstallation={profile}", "--headless",
                               "--convert-to", "pdf:impress_pdf_Export", "--outdir", str(root),
                               str(deck)], timeout=100, env=font_env).strip()
        pdf = root / deck.with_suffix(".pdf").name
        if not pdf.is_file() or not pdf.stat().st_size:
            raise InputError(f"soffice did not create a PDF: {render_log[-500:]}")
        pages, counter = pdf_pages(pdf)
        if pages != expected_pages:
            raise InputError(f"PDF page count {pages} != PPTX slide count {expected_pages}")
        run_tool([poppler, "-r", "115", "-png", str(pdf), str(root / "page")], timeout=100)
        found = [(int(match[1]), path) for path in root.glob("page-*.png")
                 if (match := re.fullmatch(r"page-(\d+)\.png", path.name))]
        if sorted(page for page, _ in found) != list(range(1, pages + 1)):
            raise InputError("PNG page sequence differs from PDF page sequence")
        final = deck.with_suffix(".pdf")
        preview_dir = output / "previews"
        preview_dir.mkdir(exist_ok=True)
        pngs = []
        keep = set()
        for page, path in sorted(found):
            png = preview_dir / f"page-{page:03d}.png"
            path.replace(png)
            keep.add(png)
            pngs.append({"page": page, "file": png.relative_to(output).as_posix(), "sha256": file_hash(png)})
        for stale in preview_dir.glob("page-*.png"):
            if stale not in keep and re.fullmatch(r"page-\d+\.png", stale.name):
                stale.unlink()
        pdf.replace(final)
    return {"status": "rendered", "pdf": final.name, "pdf_sha256": file_hash(final),
            "pngs": pngs, "page_count": pages, "page_counter": counter,
            "tools": [Path(soffice).name, Path(poppler).name], "dpi": 115,
            "additional_font_directories": len(font_dirs),
            "from_deck_sha256": file_hash(deck)}


AUDIT_PENDING = "Independent audit pending."


def status_result(case, draft, report, status, uncertainties, deck_name):
    render = report["render"]
    planned_files = {deck_name: report["deck"], Path(deck_name).with_suffix(".pdf").name: render.get("pdf"),
                     "previews": "previews" if render["pngs"] else None}
    png_files = {row["file"] for row in render["pngs"]}

    def available(value):
        if isinstance(value, dict):
            return {key: available(item) for key, item in value.items()}
        if isinstance(value, list):
            return [available(item) for item in value]
        if isinstance(value, str) and value in planned_files:
            return planned_files[value]
        if isinstance(value, str) and re.fullmatch(r"previews/page-\d+\.png", value):
            return value if value in png_files else None
        return value

    result = available(draft)
    result["case_id"] = case.get("case_id")
    if "output_contract" in case:
        result["output_contract"] = case["output_contract"]
    update_run_status(result, status, uncertainties)
    result["adaptation"] = report | {"status": status, "uncertainties": uncertainties}
    return result


def build(args, case, plan):
    if not isinstance(case.get("case_id"), str) or not case["case_id"].strip():
        raise InputError("case.json requires a nonempty case_id")
    draft = plan.get("result", {})
    if not isinstance(draft, dict):
        raise InputError("plan.result must be an object matching case.output_contract")
    output = args.output.resolve()
    inputs = args.input_root.resolve()
    if output == inputs:
        raise InputError("use separate input and output directories to protect original files")
    output.mkdir(parents=True, exist_ok=True)
    result_path = output / "result.json"
    dependencies = environment(args.resources)
    report = {"environment": dependencies, "target": args.template, "starting_deck": args.starting_deck,
              "sources": [], "slides": [], "deck": None, "render": {"status": "not_run", "pngs": []},
              "constraints": deck_constraints(case), "audience": plan.get("audience")}
    uncertainties = list(plan.get("uncertainties", []))
    report["input_uncertainties"] = uncertainties
    issues = []
    try:
        template_path = under(inputs, args.template)
        report["target_sha256"] = file_hash(template_path)
        with Package(template_path) as package:
            template = template_inventory(package)
        report["template"] = {key: template[key] for key in ("dimensions_emu", "first_slide_number", "masters")}
        source_list = plan.get("sources", [])
        if not isinstance(source_list, list) or len(source_list) != len(set(source_list)):
            raise InputError("plan.sources must be an array of distinct input-relative source paths")
        for name in source_list:
            try:
                report["sources"].append({"file": name, "sha256": file_hash(under(inputs, name))})
            except (OSError, ValueError) as exc:
                issues.append(f"Source {name}: {exc}")
        pptx = optional("pptx")
        if pptx is None:
            raise InputError("python-pptx unavailable; template inventory saved, editable generation unavailable")
        state = {"inputs": inputs, "language": plan.get("language", "en-US"),
                 "role_layouts": plan.get("role_layouts", {}), "footer": plan.get("footer"),
                 "seed_footers": seed_footer_values(template)}
        with tempfile.TemporaryDirectory(prefix=".adapt-", dir=output) as directory:
            presentation = pptx.Presentation(str(stage_template(template_path, directory)))
            clear_template_samples(presentation)
            earlier = None
            if args.starting_deck:
                starting_path = under(inputs, args.starting_deck)
                report["starting_deck_sha256"] = file_hash(starting_path)
                earlier = pptx.Presentation(str(starting_path))
                report["starting_slide_count"] = len(earlier.slides)
            pages = plan.get("slides")
            if not isinstance(pages, list) or not pages:
                raise InputError("plan.slides must contain at least one planned slide")
            migrations = []
            for number, page in enumerate(pages, 1):
                origin = page.get("source_slide")
                if "source_slide" in page:
                    if earlier is None or type(origin) is not int or not 1 <= origin <= len(earlier.slides):
                        raise InputError(f"slide {number}: source_slide must point to a real starting-deck slide")
                    migrations.append(origin)
                record = compose_slide(presentation, page, earlier, template, state, number)
                report["slides"].append(record)
                issues.extend(f"Slide {number}: {issue}" for issue in record["issues"])
            omissions = sorted(set(range(1, len(earlier.slides) + 1)) - set(migrations)) if earlier else []
            if earlier is not None:
                explanations = plan.get("starting_omissions", {})
                report["starting_omissions"] = [{"source_slide": i, "reason": explanations.get(str(i))}
                                                for i in omissions]
                issues.extend(f"Starting slide {i} is omitted without a reason." for i in omissions
                              if not explanations.get(str(i)))
            deck = under(output, args.deck)
            if deck.parent != output or deck.suffix.casefold() != ".pptx":
                raise InputError("editable deck must be a top-level .pptx output")
            if deck in {template_path, under(inputs, args.starting_deck) if args.starting_deck else None}:
                raise InputError("output deck would overwrite an input presentation")
            staged = Path(directory) / "deck.pptx"
            presentation.save(staged)
            staged.replace(deck)
            report["deck"] = deck.name
            report["deck_sha256"] = file_hash(deck)
            report["sample_slides_removed"] = len(template["slides"])
        checkpoint = status_result(case, draft, report, "partial",
                                   uncertainties + issues + ["Rendering pending.", AUDIT_PENDING], args.deck)
        publish_result(case, result_path, checkpoint)
        if args.no_render:
            issues.append("Preview generation was disabled.")
        else:
            try:
                report["render"] = render_previews(deck, output, len(report["slides"]), args.font_dir)
            except (OSError, ValueError) as exc:
                issues.append(f"Preview rendering: {exc}")
                report["render"]["status"] = "failed"
    except (OSError, ValueError, BadZipFile, ET.ParseError, KeyError, AttributeError, TypeError) as exc:
        issues.append(str(exc))

    status = "partial" if report["deck"] else "failed"
    pending = [AUDIT_PENDING] if report["deck"] else []
    report["generation_issues"] = issues.copy()
    result = status_result(case, draft, report, status, uncertainties + issues + pending, args.deck)
    desired = status_result(case, draft, report, "success", uncertainties, args.deck) if not issues else result
    violations = contract_errors(case, result_fields(case, desired), output)
    if violations:
        issues.extend(violations)
        report["generation_issues"] = issues.copy()
        result = status_result(case, draft, report, status, uncertainties + issues + pending, args.deck)
    publish_result(case, result_path, result)
    print(f"adapt: {'generated' if not issues else status} ({len(report['slides'])} slides, {len(issues)} issues)")
    for message in issues:
        print(f"  {message}")
    return int(bool(issues))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--input-root", type=Path)
    parser.add_argument("--template", required=True, help="path relative to --input-root")
    parser.add_argument("--starting-deck", help="path relative to --input-root")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--deck", default="deck.pptx")
    parser.add_argument("--resources", type=Path)
    parser.add_argument("--font-dir", action="append", type=Path, default=[], help="make available fonts visible to Fontconfig")
    parser.add_argument("--no-render", action="store_true")
    args = parser.parse_args()
    args.input_root = args.input_root or args.case.parent
    try:
        return build(args, read_json(args.case), read_json(args.plan))
    except (OSError, ValueError, TypeError) as exc:
        print(f"adapt: input error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
