"""Read-only PPTX fidelity and layout checks using the standard library."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
import hashlib
import json
import math
import posixpath
import unicodedata
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZipFile

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
ANCHOR_NS = "urn:academic-ppt-gen-edit:evidence:1"
ANCHOR_URI = "{2CEB41EB-D6BC-43D7-ABB4-C6E4D6428EF3}"
ANCHOR_TAG = f"{{{ANCHOR_NS}}}source_anchors"
CONTENT_TYPES = "[Content_Types].xml"
TEMPLATE_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"
DECK_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"


def qualified(prefix, name):
    return f"{{{NS[prefix]}}}{name}"


def local(tag):
    return tag.rsplit("}", 1)[-1]


def convert_template(source, destination):
    """Convert the OPC main content type while retaining all template resources."""
    with ZipFile(source) as src, ZipFile(destination, "w") as dst:
        content = ET.fromstring(src.read(CONTENT_TYPES))
        main = next((e for e in content if e.get("ContentType") == TEMPLATE_TYPE), None)
        if main is None:
            raise ValueError(f"No POTX presentation part in {source.name}")
        main.set("ContentType", DECK_TYPE)
        for entry in src.infolist():
            data = ET.tostring(content, encoding="utf-8") if entry.filename == CONTENT_TYPES else src.read(entry)
            dst.writestr(entry, data)


def xml_signature(element):
    return (element.tag, sorted(element.attrib.items()), element.text or "",
            [(xml_signature(child), child.tail or "") for child in element])


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def shape_font_properties(properties, text, requested):
    if not text.strip():
        return
    scripts = set()
    if any(unicodedata.east_asian_width(ch) in {"W", "F"} and ch.isalpha() for ch in text):
        scripts.add("ea")
    if any(ch.isascii() and ch.isalnum() or
           unicodedata.name(ch, "").startswith(("LATIN ", "GREEK ", "CYRILLIC ")) for ch in text):
        scripts.add("latin")
    for script in scripts:
        font = properties.find(f"a:{script}", NS)
        if font is not None and (name := font.get("typeface")) and not name.startswith("+"):
            requested.add(name)


def line_width(text, size):
    return sum(size * (1 if unicodedata.east_asian_width(ch) in {"W", "F"} else
                       0.33 if ch.isspace() or ch in "ilI.,:;!|" else
                       0.84 if ch in "mMwW@" else 0.55) for ch in text)


def text_frame_metrics(body, width, height, defaults, label, fonts, sizes, warnings):
    props = body.find("a:bodyPr", NS)
    if props is None:
        props = ET.Element("bodyPr")
    if props.get("vert", "horz") != "horz":
        return
    width -= (int(props.get("lIns", "91440")) + int(props.get("rIns", "91440"))) / 12700
    height -= (int(props.get("tIns", "45720")) + int(props.get("bIns", "45720"))) / 12700
    # Fit-to-shape uses the saved scale where available.
    autofit = props.find("a:normAutofit", NS)
    scale = int(autofit.get("fontScale", "100000")) / 100000 if autofit is not None else 1
    total_height = 0.0
    widest = 0.0
    has_text = False
    wrap = props.get("wrap", "square") != "none"
    for paragraph in body.findall("a:p", NS):
        ppr = paragraph.find("a:pPr", NS)
        level = int(ppr.get("lvl", 0)) if ppr is not None else 0
        inherited = defaults.get(level, {})
        local_default = ppr.find("a:defRPr", NS) if ppr is not None else None
        available = width - (int(ppr.get("marL", "0")) + int(ppr.get("marR", "0"))) / 12700 if ppr is not None else width
        lines = [([], [])]
        for child in paragraph:
            if local(child.tag) == "br":
                lines.append(([], []))
                continue
            value = child.findtext("a:t", "", NS)
            if not value:
                continue
            has_text |= bool(value.strip())
            rpr = child.find("a:rPr", NS)
            size = next((float(node.get("sz")) / 100 for node in (rpr, local_default, inherited.get("font"))
                         if node is not None and node.get("sz")), 14) * scale
            if value.strip():
                sizes.append(size)
                for node in (rpr, local_default, inherited.get("font")):
                    if node is not None:
                        shape_font_properties(node, value, fonts)
                        break
            lines[-1][0].extend(line_width(ch, size) for ch in value)
            lines[-1][1].append(size)
        for widths, line_sizes in lines:
            text_width = sum(widths)
            size = max(line_sizes, default=14 * scale)
            line_height = size * 1.15
            if ppr is not None:
                pct = ppr.find("a:lnSpc/a:spcPct", NS)
                pts = ppr.find("a:lnSpc/a:spcPts", NS)
                if pct is not None:
                    line_height *= int(pct.get("val")) / 100000
                elif pts is not None:
                    line_height = int(pts.get("val")) / 100
            count = max(1, math.ceil(text_width / max(1, available))) if wrap else 1
            total_height += line_height * count
            widest = max(widest, max(widths, default=0) if wrap else text_width)
        if ppr is not None:
            for spacing in ("a:spcBef/a:spcPts", "a:spcAft/a:spcPts"):
                points = ppr.find(spacing, NS)
                if points is not None:
                    total_height += int(points.get("val")) / 100
    if not has_text:
        return
    if (total_height > height * 1.12 + 2 and props.find("a:spAutoFit", NS) is None) or widest > width * 1.08 + 2:
        warnings.append({"shape": label, "estimated_height_pt": round(total_height, 1),
                         "available_height_pt": round(height, 1), "estimated_width_pt": round(widest, 1),
                         "available_width_pt": round(width, 1)})


class PresentationPackage:
    def __init__(self, archive):
        self.archive = archive
        if len(set(archive.namelist())) != len(archive.namelist()):
            raise ValueError("Duplicate PPTX package entries")

    @lru_cache(maxsize=128)
    def xml(self, part):
        return ET.fromstring(self.archive.read(part))

    @lru_cache(maxsize=128)
    def relationships(self, part):
        base, filename = posixpath.split(part)
        rels = posixpath.join(base, "_rels", filename + ".rels")
        if rels not in self.archive.namelist():
            return {}
        return {r.attrib["Id"]: (
            r.attrib["Type"].rsplit("/", 1)[-1],
            r.attrib["Target"] if r.get("TargetMode") == "External" else
            posixpath.normpath(posixpath.join(base, unquote(r.attrib["Target"]))).lstrip("/"),
            r.get("TargetMode") == "External",
        ) for r in self.xml(rels)}

    def related(self, part, kind):
        return next((target for rel, target, ext in self.relationships(part).values()
                     if rel == kind and not ext), None)

    @lru_cache(maxsize=256)
    def signature(self, part):
        raw = self.archive.read(part)
        if not part.endswith((".xml", ".vml")):
            return hashlib.sha256(raw).hexdigest()
        refs = {}
        for key, (kind, target, external) in self.relationships(part).items():
            # Slide hyperlinks and notes/master backlinks refer to other slides/layouts
            # without making their contents part of this slide.
            if external:
                refs[key] = (kind, target)
            elif kind not in {"slide", "slideLayout"}:
                refs[key] = (kind, self.signature(target))
            elif kind == "slide":
                # Slide-hyperlink targets are stable PowerPoint IDs, even if parts are renamed.
                refs[key] = (kind, self.slide_part_ids.get(target))
        return digest((xml_signature(self.xml(part)), sorted(refs.items())))

    @lru_cache(maxsize=128)
    def media_hashes(self, part):
        hashes = Counter()
        for kind, target, external in self.relationships(part).values():
            if external or kind in {"slide", "slideLayout"}:
                continue
            if kind in {"image", "audio", "video", "media", "package", "oleObject"} or "/media/" in target:
                hashes[self.signature(target)] += 1
            elif target.endswith((".xml", ".vml")):
                hashes.update(self.media_hashes(target))
        return hashes

    def slides(self):
        main = self.related("", "officeDocument") or "ppt/presentation.xml"
        root = self.xml(main)
        size = root.find("p:sldSz", NS)
        default_style = root.find("p:defaultTextStyle", NS)
        table_styles = self.related(main, "tableStyles")
        self.presentation_style = digest((
            xml_signature(default_style) if default_style is not None else None,
            self.signature(table_styles) if table_styles else None,
        ))
        canvas = tuple(int(size.attrib[axis]) for axis in ("cx", "cy"))
        slide_parts = [(int(row.attrib["id"]), self.relationships(main)[row.attrib[qualified("r", "id")]][1])
                       for row in root.findall("p:sldIdLst/p:sldId", NS)]
        self.slide_part_ids = {part: slide_id for slide_id, part in slide_parts}
        if len(set(self.slide_part_ids.values())) != len(slide_parts):
            raise ValueError("Duplicate slide IDs or parts")
        if not slide_parts:
            raise ValueError("Presentation has no slides")
        return [self.slide(index, slide_id, part, canvas) for index, (slide_id, part) in enumerate(slide_parts, 1)]

    def slide(self, index, slide_id, part, canvas):
        root = self.xml(part)
        layout = self.related(part, "slideLayout")
        if layout is None or (master := self.related(layout, "slideMaster")) is None:
            raise ValueError(f"Slide {index} has no master or layout")
        notes = self.related(part, "notesSlide")
        if notes:
            notes_root = self.xml(notes)
            speaker_notes = "\n".join(
                "".join(t.text or "" for t in p.findall(".//a:t", NS)) for shape in notes_root.findall(".//p:sp", NS)
                if (ph := shape.find("p:nvSpPr/p:nvPr/p:ph", NS)) is not None and ph.get("type") == "body"
                for p in shape.findall("p:txBody/a:p", NS)
            )
        else:
            speaker_notes = ""
        anchors = root.find(f"p:extLst/p:ext/{ANCHOR_TAG}", NS)
        signature = {
            "slide_xml_and_relationships": self.signature(part), "layout": self.signature(layout),
            "master": self.signature(master), "notes": self.signature(notes) if notes else None,
            "media_sha256": dict(self.media_hashes(part) + self.media_hashes(layout)),
            "canvas": canvas, "layout_part": layout, "master_part": master,
            "presentation_style": self.presentation_style,
        }
        info = self.layout_metrics(root, layout, master, canvas)
        info.update({
            "slide_index": index, "slide_id": slide_id, "layout_name": self.xml(layout).find("p:cSld", NS).get("name", ""),
            "speaker_notes": speaker_notes, "source_anchors": json.loads(anchors.text) if anchors is not None else [],
            "fidelity": signature,
        })
        info["native_objects"] = self.native_objects(root, part)
        return info

    def native_objects(self, root, part):
        from decimal import Decimal, InvalidOperation

        chart_ns = {"c": "http://schemas.openxmlformats.org/drawingml/2006/chart"}
        objects = {}
        for frame in root.findall(".//p:graphicFrame", NS):
            shape_id = int(frame.find("p:nvGraphicFramePr/p:cNvPr", NS).get("id"))
            table = frame.find(".//a:tbl", NS)
            chart = frame.find(".//c:chart", chart_ns)
            if table is not None:
                objects[shape_id] = {"kind": "table", "cells": [
                    "".join(t.text or "" for t in cell.findall(".//a:t", NS))
                    for cell in table.findall(".//a:tc", NS)
                ]}
            if chart is not None:
                rel = chart.get(qualified("r", "id"))
                chart_part = self.relationships(part)[rel][1]
                data = self.xml(chart_part)
                values = []
                for series in data.findall(".//c:ser", chart_ns):
                    for field in ("val", "cat", "xVal", "yVal"):
                        block = series.find(f"c:{field}", chart_ns)
                        if block is None:
                            continue
                        for pt in block.findall(".//c:pt/c:v", chart_ns):
                            try:
                                value = Decimal(pt.text or "")
                            except InvalidOperation:
                                continue
                            if value.is_finite():
                                values.append(str(value))
                objects[shape_id] = {"kind": "chart", "values": list(dict.fromkeys(values))}
        return objects

    def layout_metrics(self, slide, layout, master, canvas):
        shapes = slide.find("p:cSld/p:spTree", NS)
        layout_shapes = self.xml(layout).findall("p:cSld/p:spTree/p:sp", NS)
        master_root = self.xml(master)
        master_shapes = master_root.findall("p:cSld/p:spTree/p:sp", NS)
        texts, sizes, oob, overflow = [], [], [], []
        fonts = set()
        title = ""

        def visit(shape, offset_x=0, offset_y=0, scale_x=1, scale_y=1, grouped=False):
            nonlocal title
            kind = local(shape.tag)
            if kind not in {"sp", "pic", "cxnSp", "graphicFrame", "grpSp"}:
                return
            nv = shape[0]
            name = nv.find("p:cNvPr", NS).get("name", "")
            ph = nv.find("p:nvPr/p:ph", NS)
            ph_type = ph.get("type", "obj") if ph is not None else ""
            inherited, master_shape = None, None
            if ph is not None:
                inherited = next((s for s in layout_shapes
                                  if (p := s.find("p:nvSpPr/p:nvPr/p:ph", NS)) is not None
                                  and p.get("idx", "0") == ph.get("idx", "0")), None)
                layout_ph = inherited.find("p:nvSpPr/p:nvPr/p:ph", NS) if inherited is not None else ph
                master_type = {"ctrTitle": "title", "obj": "body", "subTitle": "body"}.get(
                    layout_ph.get("type", "obj"), layout_ph.get("type", "obj"))
                master_shape = next((s for s in master_shapes
                                     if (p := s.find("p:nvSpPr/p:nvPr/p:ph", NS)) is not None
                                     and p.get("type") == master_type), None)
            candidates = (shape, inherited, master_shape)
            transforms = ("p:grpSpPr/a:xfrm", "p:xfrm") if kind == "grpSp" else ("p:spPr/a:xfrm", "p:xfrm")
            xforms = [t for s in candidates if s is not None for path in transforms
                      if (t := s.find(path, NS)) is not None]
            off = next((node for t in xforms if (node := t.find("a:off", NS)) is not None), None)
            ext = next((node for t in xforms if (node := t.find("a:ext", NS)) is not None), None)
            body = shape.find("p:txBody", NS)
            table = shape.find(".//a:tbl", NS) if kind == "graphicFrame" else None
            text = ""
            if body is not None:
                text = "\n".join("".join(t.text or "" for t in p.findall(".//a:t", NS)) for p in body.findall("a:p", NS))
                if text.strip():
                    texts.append(text)
                if ph_type in {"title", "ctrTitle"} or name == "Academic slide title":
                    title = text
            if table is not None:
                texts.extend("".join(t.text or "" for t in cell.findall(".//a:t", NS)) for cell in table.findall(".//a:tc", NS))
            if off is None or ext is None:
                return
            xf = xforms[0]
            x, y, w, h = (int(off.get("x")), int(off.get("y")), int(ext.get("cx")), int(ext.get("cy")))
            if body is not None or table is not None:
                defaults = {}
                style_name = "titleStyle" if ph_type in {"title", "ctrTitle"} else "bodyStyle" if ph is not None else "otherStyle"
                master_style = master_root.find(f"p:txStyles/p:{style_name}", NS)
                # Text boxes and cell text carry their own defaults. Apply master levels to placeholders.
                styles = [master_style] if ph is not None else []
                styles.extend(s.find("p:txBody/a:lstStyle", NS) for s in reversed(candidates) if s is not None)
                for style in styles:
                    if style is None:
                        continue
                    for level in range(9):
                        font = style.find(f"a:lvl{level + 1}pPr/a:defRPr", NS)
                        if font is not None:
                            defaults[level] = {"font": font}
                if body is not None:
                    text_frame_metrics(body, w / 12700, h / 12700, defaults, name, fonts, sizes, overflow)
                if table is not None:
                    columns = [int(col.get("w")) for col in table.findall("a:tblGrid/a:gridCol", NS)]
                    rows = table.findall("a:tr", NS)
                    for ri, row in enumerate(rows):
                        for ci, cell in enumerate(row.findall("a:tc", NS)):
                            if cell.get("hMerge") == "1" or cell.get("vMerge") == "1":
                                continue
                            cell_w = sum(columns[ci:ci + int(cell.get("gridSpan", 1))])
                            cell_h = sum(int(r.get("h")) for r in rows[ri:ri + int(cell.get("rowSpan", 1))])
                            cell_body = cell.find("a:txBody", NS)
                            if cell_body is not None:
                                text_frame_metrics(cell_body, cell_w / 12700, cell_h / 12700, {},
                                                   f"{name}[{ri + 1},{ci + 1}]", fonts, sizes, overflow)
            if kind == "grpSp":
                child_off, child_ext = xf.find("a:chOff", NS), xf.find("a:chExt", NS)
                # Rotated/flipped group bounds are evaluated on the group frame.
                if child_off is not None and child_ext is not None and not any(xf.get(a) for a in ("rot", "flipH", "flipV")):
                    sx = w / max(1, int(child_ext.get("cx"))) * scale_x
                    sy = h / max(1, int(child_ext.get("cy"))) * scale_y
                    for child in shape:
                        visit(child, offset_x + x * scale_x - int(child_off.get("x")) * sx,
                              offset_y + y * scale_y - int(child_off.get("y")) * sy, sx, sy, True)
            active = body is None or table is not None or bool(text.strip()) or ph is None
            if active:
                theta = int(xf.get("rot", "0")) * math.pi / 10800000
                center_x, center_y = offset_x + (x + w / 2) * scale_x, offset_y + (y + h / 2) * scale_y
                extent_x = (abs(w * math.cos(theta)) + abs(h * math.sin(theta))) * scale_x / 2
                extent_y = (abs(w * math.sin(theta)) + abs(h * math.cos(theta))) * scale_y / 2
                tolerance = 0.08 * 914400
                if (center_x - extent_x < -tolerance or center_y - extent_y < -tolerance or
                        center_x + extent_x > canvas[0] + tolerance or center_y + extent_y > canvas[1] + tolerance):
                    oob.append({"name": name, "grouped": grouped})

        for shape in shapes:
            visit(shape)
        return {"title": title, "slide_text": "\n".join(texts), "min_font_pt": min(sizes) if sizes else None,
                "requested_fonts": sorted(fonts), "oob_shapes": oob, "overflow_warnings": overflow}


def inspect_pptx_slides(path):
    with ZipFile(path) as archive:
        package = PresentationPackage(archive)
        try:
            return package.slides()
        finally:
            # Method caches hold the package, so release them after closing the archive.
            for cached in (package.xml, package.relationships, package.signature, package.media_hashes):
                cached.cache_clear()
