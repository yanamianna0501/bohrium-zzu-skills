"""Read physical slides, notes and timing from Open XML and check their geometry."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import hashlib
from pathlib import Path
import math
import posixpath
import re
import shutil
import subprocess
import sys
import unicodedata
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from talk_common import optional_module

NS = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
TAG = "talk-organizer"
EMU_PER_POINT = 12700


def text_body(node) -> str:
    return "\n".join(
        "".join("\n" if entry.tag == f'{{{NS["a"]}}}br' else
                "".join(t.text or "" for t in entry.findall("a:t", NS))
                for entry in p)
        for p in node.findall("a:p", NS)
    ).strip()


def package_relations(package: ZipFile, part: str) -> dict:
    directory, filename = posixpath.split(part)
    name = f"{directory}/_rels/{filename}.rels"
    if name not in package.namelist():
        return {}
    rels = {}
    for rel in ET.fromstring(package.read(name)):
        if rel.get("TargetMode") == "External":
            continue
        target = rel.attrib["Target"]
        target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(
            posixpath.join(directory, target))
        rels[rel.attrib["Id"]] = (rel.attrib["Type"].rsplit("/", 1)[-1], target)
    return rels


def inspect_pptx_slides(path: Path) -> list[dict]:
    """Follow the presentation's slide relationships in order, including hidden slides."""
    with ZipFile(path) as package:
        main = "ppt/presentation.xml"
        presentation = ET.fromstring(package.read(main))
        relations = package_relations(package, main)
        slides = []
        seen_parts = set()
        for i, entry in enumerate(presentation.findall("./p:sldIdLst/p:sldId", NS), 1):
            kind, part = relations[entry.attrib[f'{{{NS["r"]}}}id']]
            if kind != "slide" or part in seen_parts:
                raise ValueError(f"Invalid or duplicate physical slide part: {part}")
            seen_parts.add(part)
            slide = ET.fromstring(package.read(part))
            content = slide.find("./p:cSld", NS)
            if content is None:
                raise ValueError(f"Missing content for slide {i}")
            marker = content.get("name", "").split(":")
            role = None
            time = None
            if len(marker) == 3 and marker[0] == TAG:
                role = marker[1]
                try:
                    value = Decimal(marker[2])
                    time = value if value.is_finite() else None
                except InvalidOperation:
                    pass
            texts, titles = [], []
            for shape in content.findall(".//p:sp", NS):
                body = shape.find("p:txBody", NS)
                if body is None:
                    continue
                text = text_body(body)
                if text:
                    texts.append(text)
                    placeholder = shape.find("./p:nvSpPr/p:nvPr/p:ph", NS)
                    if placeholder is not None and placeholder.get("type") in {"title", "ctrTitle"}:
                        titles.append(text)
            notes = ""
            slide_rels = package_relations(package, part)
            layout_name = None
            for rel_type, target in slide_rels.values():
                if rel_type == "notesSlide":
                    note_slide = ET.fromstring(package.read(target))
                    for shape in note_slide.findall(".//p:sp", NS):
                        ph = shape.find("./p:nvSpPr/p:nvPr/p:ph", NS)
                        body = shape.find("p:txBody", NS)
                        if ph is not None and ph.get("type") == "body" and body is not None:
                            notes = text_body(body)
                elif rel_type == "slideLayout":
                    layout = ET.fromstring(package.read(target)).find("p:cSld", NS)
                    layout_name = layout.get("name", "") if layout is not None else ""
            link_targets = set()
            for link in content.findall(".//a:hlinkClick", NS):
                relation = slide_rels.get(link.get(f'{{{NS["r"]}}}id'))
                if relation and relation[0] == "slide":
                    link_targets.add(relation[1])
            table_texts = [text_body(body) for body in content.findall(".//a:tc/a:txBody", NS)]
            slides.append({"slide_index": i, "slide_id": int(entry.attrib["id"]),
                           "layout": layout_name, "role": role, "time": time, "titles": titles or texts[:1],
                           "texts": texts, "table_texts": table_texts, "notes": notes,
                           "hidden": slide.get("show") in {"0", "false"},
                           "pictures": len(content.findall(".//p:pic", NS)),
                           "tables": len(content.findall(".//a:tbl", NS)),
                           "graphics": len(content.findall(".//p:graphicFrame", NS)),
                           "part_name": part, "link_targets": link_targets})
    pages = {slide.pop("part_name"): slide["slide_index"] for slide in slides}
    for slide in slides:
        slide["internal_links"] = sorted(pages[target] for target in slide.pop("link_targets") if target in pages)
    return slides


def master_signatures(path: Path) -> list[str]:
    """Identify master XML with its layouts and theme, ignoring remapped numeric layout IDs."""
    with ZipFile(path) as package:
        main = "ppt/presentation.xml"
        presentation = ET.fromstring(package.read(main))
        relations = package_relations(package, main)
        signatures = []
        for entry in presentation.findall("p:sldMasterIdLst/p:sldMasterId", NS):
            kind, part = relations[entry.attrib[f'{{{NS["r"]}}}id']]
            if kind != "slideMaster":
                raise ValueError(f"Unexpected master relationship: {kind}")
            master = ET.fromstring(package.read(part))
            for layout in master.findall(".//p:sldLayoutId", NS):
                layout.attrib.pop("id", None)
            digest = hashlib.sha256(ET.canonicalize(ET.tostring(master)).encode("utf-8"))
            for rel_id, (kind, target) in sorted(package_relations(package, part).items()):
                if kind in {"slideLayout", "theme"}:
                    xml = ET.canonicalize(package.read(target))
                    digest.update(rel_id.encode("utf-8"))
                    digest.update(xml.encode("utf-8"))
            signatures.append(digest.hexdigest())
    return signatures


def font_families() -> set[str]:
    if executable := shutil.which("fc-list"):
        try:
            result = subprocess.run([executable, ":", "family"], capture_output=True,
                                    text=True, check=True, timeout=10)
            return {font.strip().casefold() for line in result.stdout.splitlines()
                    for font in line.split(",") if font.strip()}
        except (OSError, subprocess.SubprocessError):
            pass
    if sys.platform == "darwin":
        roots = (Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library/Fonts")
        return {p.stem.casefold() for root in roots for p in root.rglob("*")
                if p.suffix.lower() in {".ttc", ".otf", ".ttf", ".dfont"}}
    return set()


def recommended_fonts() -> tuple[str, str]:
    installed = font_families()
    latin = next((name for name in ("Arial", "Liberation Sans", "DejaVu Sans")
                  if name.casefold() in installed), "Arial")
    cjk = next((name for name in ("Noto Sans CJK SC", "Source Han Sans SC", "PingFang SC",
                                 "Songti", "WenQuanYi Zen Hei") if name.casefold() in installed),
               "Noto Sans CJK SC")
    return latin, cjk


def character_width(text: str) -> float:
    return sum(1 if unicodedata.east_asian_width(char) in {"W", "F"} else
               .27 if char.isspace() else .52 for char in text)


def inspect_geometry(path: Path) -> tuple[list[dict], list[dict]]:
    pptx = optional_module("pptx")
    if not pptx:
        return [], [{"code": "geometry_unavailable", "dependency": "python-pptx"}]
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from pptx.oxml.ns import qn

    def style_font_sizes(slide, shape, level):
        level_style = f"a:lvl{level + 1}pPr"
        frame = shape.text_frame
        sources = [(frame._txBody, f"a:lstStyle/{level_style}/a:defRPr")]
        if shape.is_placeholder:
            ph = shape.placeholder_format
            layout_ph = slide.slide_layout.placeholders.get(idx=ph.idx)
            if layout_ph is not None and layout_ph.has_text_frame:
                body = layout_ph.text_frame._txBody
                sources.extend([(body, f"a:lstStyle/{level_style}/a:defRPr"),
                                (body, "a:p/a:pPr/a:defRPr")])
            from pptx.enum.shapes import PP_PLACEHOLDER as PH
            style = ("titleStyle" if ph.type in {PH.TITLE, PH.CENTER_TITLE} else
                     "bodyStyle" if ph.type in {PH.BODY, PH.OBJECT, PH.SUBTITLE} else "otherStyle")
            sources.append((slide.slide_layout.slide_master._element,
                            f"p:txStyles/p:{style}/{level_style}/a:defRPr"))
        for node, query in sources:
            props = node.find(query, NS)
            if props is not None and props.get("sz"):
                yield int(props.get("sz")) / 100

    prs = pptx.Presentation(path)
    installed = font_families()
    failures = []
    warnings = [] if installed else [{"code": "font_inventory_unavailable"}]
    for idx, slide in enumerate(prs.slides, 1):
        def flag(code, **details):
            event = {"code": code, "slide_index": idx, **details}
            if event not in failures:
                failures.append(event)

        def check_text(frame, width, height, name, *, shape=None, wraps=None):
            if not frame.text.strip():
                return
            available_w = max(0, (width - frame.margin_left - frame.margin_right) / EMU_PER_POINT)
            available_h = max(0, (height - frame.margin_top - frame.margin_bottom) / EMU_PER_POINT)
            wraps = wraps if wraps is not None else frame.word_wrap is not False
            total_height = 0.0
            for paragraph in frame.paragraphs:
                if not paragraph.text.strip():
                    continue
                inherited_size = next(style_font_sizes(slide, shape, paragraph.level), 16) if shape else 12
                pts = []
                for run in paragraph.runs:
                    if not run.text.strip():
                        continue
                    size = run.font.size or paragraph.font.size
                    pt = size.pt if size else inherited_size
                    pts.append(pt)
                    if pt < 12:
                        flag("font_too_small", shape=name, points=pt)
                    settings = run._r.find(qn("a:rPr"))
                    ea = settings.find(qn("a:ea")) if settings is not None else None
                    cjk = bool(re.search(r"[\u2e80-\u9fff\uf900-\ufaff]", run.text))
                    explicit = ((ea.get("typeface") if ea is not None else None) if cjk
                                else run.font.name or paragraph.font.name)
                    if explicit and not explicit.startswith("+") and installed and explicit.casefold() not in installed:
                        if sys.platform == "darwin" and not shutil.which("fc-list"):
                            event = {"code": "font_availability_unverified", "font": explicit}
                            if event not in warnings:
                                warnings.append(event)
                        else:
                            flag("font_unavailable", shape=name, font=explicit)
                pt = max(pts, default=inherited_size)
                for line in paragraph.text.split("\v"):
                    width_pt = character_width(line) * pt
                    if width_pt > available_w * 1.06 and not wraps:
                        flag("text_box_overflow", shape=name)
                    if wraps and max((character_width(w) * pt for w in line.split()
                                      if not re.search(r"[\u2e80-\u9fff]", w)), default=0) > available_w * 1.06:
                        flag("text_box_overflow", shape=name)
                    total_height += pt * 1.10 * (max(1, math.ceil(width_pt / max(1, available_w)))
                                                if wraps else 1)
                total_height += sum(getattr(paragraph, attr).pt for attr in ("space_after", "space_before")
                                    if getattr(paragraph, attr) is not None)
            if total_height > available_h * 1.08:
                flag("text_box_overflow", shape=name)

        def check_shapes(shapes, offset_x=0, offset_y=0, scale_x=1, scale_y=1):
            for shape in shapes:
                left, top = offset_x + shape.left * scale_x, offset_y + shape.top * scale_y
                width, height = shape.width * scale_x, shape.height * scale_y
                if shape.has_text_frame and not shape.text.strip() and shape.is_placeholder:
                    continue
                radians = math.radians(shape.rotation or 0)
                half_w = (abs(width * math.cos(radians)) + abs(height * math.sin(radians))) / 2
                half_h = (abs(width * math.sin(radians)) + abs(height * math.cos(radians))) / 2
                center_x, center_y = left + width / 2, top + height / 2
                margin = EMU_PER_POINT * 5
                if (center_x - half_w < -margin or center_y - half_h < -margin
                        or center_x + half_w > prs.slide_width + margin
                        or center_y + half_h > prs.slide_height + margin):
                    flag("shape_out_of_bounds", shape=shape.name)
                if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                    xfrm = shape._element.grpSpPr.xfrm
                    if xfrm.chExt.cx and xfrm.chExt.cy:
                        child_x, child_y = width / xfrm.chExt.cx, height / xfrm.chExt.cy
                        check_shapes(shape.shapes, left - xfrm.chOff.x * child_x,
                                     top - xfrm.chOff.y * child_y, child_x, child_y)
                if shape.has_text_frame:
                    check_text(shape.text_frame, shape.width, shape.height, shape.name, shape=shape)
                if shape.has_table:
                    table = shape.table
                    for row, column in ((r, c) for r in range(len(table.rows))
                                        for c in range(len(table.columns))):
                        cell = table.cell(row, column)
                        if cell.is_spanned:
                            continue
                        width = sum(table.columns[c].width for c in range(column, column + cell.span_width))
                        height = sum(table.rows[r].height for r in range(row, row + cell.span_height))
                        # Table margins live on the cell, not on its text frame.
                        frame = cell.text_frame
                        check_text(frame, width - cell.margin_left - cell.margin_right + frame.margin_left + frame.margin_right,
                                   height - cell.margin_top - cell.margin_bottom + frame.margin_top + frame.margin_bottom,
                                   f"{shape.name}[{row + 1},{column + 1}]", wraps=True)

        check_shapes(slide.shapes)
    return failures, warnings
