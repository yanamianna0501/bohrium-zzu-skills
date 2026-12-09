"""Inspect physical OPC relationships and editable slide objects using the standard library."""

from __future__ import annotations

from hashlib import sha256
import math
from pathlib import Path
import posixpath
import re
import unicodedata
from urllib.parse import unquote
from xml.etree import ElementTree as ET
import zipfile

from paper_ppt_common import A_NS, CT_NS, PRESENTATION_TYPE, TEMPLATE_TYPE

NS = {"a": A_NS, "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
RID = f"{{{NS['r']}}}id"
EMUS = 914400
ASIAN = re.compile(r"[\u2e80-\u9fff\uac00-\ud7ff\uf900-\ufaff\U00020000-\U0003134f]")


def canonical(node, targets):
    attrs = sorted((key, targets.get(value, value) if key.startswith(f"{{{NS['r']}}}") else value)
                   for key, value in node.attrib.items())
    return node.tag, attrs, node.text if node.tag.endswith("}t") else "", [canonical(child, targets) for child in node]


class Package:
    def __init__(self, archive):
        self.archive = archive
        self.names = set(archive.namelist())
        self._fingerprints = {}

    def xml(self, path):
        return ET.fromstring(self.archive.read(path))

    def links(self, part):
        folder, name = posixpath.split(part)
        rels = posixpath.join(folder, "_rels", name + ".rels")
        if rels not in self.names:
            return {}
        resolved = {}
        for rel in self.xml(rels):
            target = rel.get("Target", "")
            if rel.get("TargetMode") == "External":
                part_name = None
            elif target.startswith("/"):
                part_name = unquote(target.lstrip("/"))
            else:
                part_name = posixpath.normpath(posixpath.join(folder, unquote(target)))
            resolved[rel.get("Id")] = rel.get("Type", "").rsplit("/", 1)[-1], part_name
        return resolved

    def target(self, source, kind):
        paths = [target for rel_kind, target in self.links(source).values() if rel_kind == kind]
        if len(paths) != 1 or paths[0] not in self.names:
            raise ValueError(f"{source}: expected a single internal {kind} relationship")
        return paths[0]

    def ordered_parts(self, part, selector, kind):
        links = self.links(part)
        result = []
        for node in self.xml(part).findall(selector, NS):
            rel_kind, target = links.get(node.get(RID), (None, None))
            if rel_kind != kind or target not in self.names:
                raise ValueError(f"{part}: broken {kind} relationship {node.get(RID)}")
            result.append(target)
        return result

    def fingerprint(self, part):
        if part not in self._fingerprints:
            # Backlinks and layout-ID lists are checked separately. Follow the theme,
            # images and other visual dependencies of masters/layouts.
            ignored = {"slideLayout", "slideMaster"}
            targets = {rid: f"{kind}:{self.fingerprint(target)}" for rid, (kind, target) in self.links(part).items()
                       if kind not in ignored and target in self.names}
            if part.endswith(".xml"):
                xml = self.xml(part)
                layouts = xml.find("p:sldLayoutIdLst", NS)
                if layouts is not None:
                    xml.remove(layouts)
                data = repr((canonical(xml, targets), sorted(targets.values()))).encode()
            else:
                data = self.archive.read(part)
            self._fingerprints[part] = sha256(data).hexdigest()
        return self._fingerprints[part]

    def layout(self, part, master):
        xml = self.xml(part)
        if self.target(part, "slideMaster") != master:
            raise ValueError(f"{part}: layout links to a different master")
        return {"part": part, "master_part": master, "name": xml.find("p:cSld", NS).get("name", ""),
                "fingerprint": self.fingerprint(part), "master_fingerprint": self.fingerprint(master),
                "master_shapes_hidden": xml.get("showMasterSp") in {"0", "false"}}


def placeholder(shape):
    for candidate in shape:
        if candidate.tag.rsplit("}", 1)[-1].startswith("nv"):
            return candidate.find("p:nvPr/p:ph", NS)
    return None


def geometry(node):
    if node is None:
        return None
    offset, extent = node.find("a:off", NS), node.find("a:ext", NS)
    if offset is None or extent is None:
        return None
    return tuple(int(element.get(key, 0)) for element, key in
                 ((offset, "x"), (offset, "y"), (extent, "cx"), (extent, "cy")))


def transform(shape):
    for selector in ("p:spPr/a:xfrm", "p:xfrm", "p:grpSpPr/a:xfrm"):
        node = shape.find(selector, NS)
        if node is not None:
            return node
    return None


def shapes(xml):
    tree = xml.find("p:cSld/p:spTree", NS)
    return list(tree) if tree is not None else []


def inherit_shape(shape, layout_shapes, master_shapes):
    ph = placeholder(shape)
    if ph is None:
        return []
    layout = next((other for other in layout_shapes
                   if (test := placeholder(other)) is not None and test.get("idx", "0") == ph.get("idx", "0")), None)
    source = placeholder(layout) if layout is not None else ph
    kind = source.get("type", "obj")
    mapping = {"ctrTitle": "title", "subTitle": "body", "obj": "body", "pic": "body",
               "tbl": "body", "chart": "body", "dgm": "body", "clipArt": "body", "media": "body"}
    kind = mapping.get(kind, kind)
    master = next((other for other in master_shapes
                   if (test := placeholder(other)) is not None and test.get("type", "obj") == kind), None)
    return [part for part in (layout, master) if part is not None]


def text_body(body):
    return "\n".join("".join(
        "\n" if child.tag == f"{{{A_NS}}}br" else "".join(t.text or "" for t in child.findall("a:t", NS))
        for child in para
    ) for para in body.findall("a:p", NS)).strip()


def typeface(nodes, tag):
    for node in nodes:
        font = node.find(f"a:{tag}", NS)
        if font is not None and font.get("typeface"):
            return font.get("typeface")
    return None


def text_metrics(body, inherited, font_styles, theme, dims):
    body_props = body.find("a:bodyPr", NS)
    inherited_props = [n for parent in inherited if (n := parent.find("p:txBody/a:bodyPr", NS)) is not None]

    def prop(key, fallback):
        return next((n.get(key) for n in (body_props, *inherited_props) if n is not None and key in n.attrib), fallback)

    margins = [int(prop(k, default)) / 12700 for k, default in
               (("lIns", 91440), ("rIns", 91440), ("tIns", 45720), ("bIns", 45720))]
    wrap = prop("wrap", "square") != "none"
    points = []
    fonts = set()
    estimated_height = 0
    too_wide = False
    available_w, available_h = (0, 0) if dims is None else (dims[2] / 12700 - sum(margins[:2]), dims[3] / 12700 - sum(margins[2:]))
    for paragraph in body.findall("a:p", NS):
        line = text_body_for_para(paragraph)
        if not line.strip():
            continue
        paragraph_props = paragraph.find("a:pPr", NS)
        level = int(paragraph_props.get("lvl", 0)) + 1 if paragraph_props is not None else 1
        candidates = [paragraph.find("a:pPr/a:defRPr", NS), body.find(f"a:lstStyle/a:lvl{level}pPr/a:defRPr", NS)]
        for parent in inherited:
            candidates.append(parent.find(f"p:txBody/a:lstStyle/a:lvl{level}pPr/a:defRPr", NS))
            candidates.append(parent.find("p:txBody/a:p/a:pPr/a:defRPr", NS))
        if font_styles is not None:
            candidates.append(font_styles.find(f"a:lvl{level}pPr/a:defRPr", NS))
        defaults = [node for node in candidates if node is not None]
        sizes = []
        for run in paragraph:
            chars = "".join(t.text or "" for t in run.findall("a:t", NS))
            if not chars.strip():
                continue
            direct = run.find("a:rPr", NS)
            settings = ([direct] if direct is not None else []) + defaults
            size = next((int(node.get("sz")) / 100 for node in settings if node.get("sz")), 18)
            sizes.append(size)
            for tag in ("latin", "ea"):
                if tag == "ea" and not ASIAN.search(chars):
                    continue
                if tag == "latin" and not ASIAN.sub("", chars).strip():
                    continue
                family = typeface(settings, tag)
                if family and family.startswith("+"):
                    family = theme.get(family)
                if family:
                    fonts.add(family)
        points.extend(sizes)
        point = max(sizes, default=18)
        indent = int(paragraph_props.get("marL", 0)) / 12700 if paragraph_props is not None else 0
        usable = max(1, available_w - indent)
        for logical_line in line.split("\n"):
            width = point * sum(1 if unicodedata.east_asian_width(char) in {"W", "F"} else
                                (0.28 if char in " .ilI,!:;" else 0.53) for char in logical_line)
            too_wide |= not wrap and width > usable * 1.08
            estimated_height += (max(1, math.ceil(width / usable)) if wrap else 1) * point * 1.18
        spacing = paragraph.find("a:pPr/a:spcAft/a:spcPts", NS)
        if spacing is not None:
            estimated_height += int(spacing.get("val", 0)) / 100
    overflow = dims is not None and (too_wide or estimated_height > max(available_h, 0) * 1.15)
    return points, fonts, ({"estimated_height_pt": round(estimated_height, 1), "available_height_pt": round(available_h, 1),
                            "horizontal": too_wide} if overflow else None)


def text_body_for_para(para):
    return "".join("\n" if node.tag == f"{{{A_NS}}}br" else "".join(t.text or "" for t in node.findall("a:t", NS))
                   for node in para)


def theme_fonts(package, master):
    try:
        theme = package.xml(package.target(master, "theme"))
    except ValueError:
        return {}
    result = {}
    for category, code in (("majorFont", "mj"), ("minorFont", "mn")):
        fonts = theme.find(f".//a:fontScheme/a:{category}", NS)
        if fonts is None:
            continue
        for tag, suffix in (("latin", "lt"), ("ea", "ea")):
            if font := typeface([fonts], tag):
                result[f"+{code}-{suffix}"] = font
    return result


def inspect_slide(package, part, layout, width, height, index):
    xml = package.xml(part)
    master = package.xml(layout["master_part"])
    theme = theme_fonts(package, layout["master_part"])
    layout_xml = package.xml(layout["part"])
    local_shapes, layout_shapes, master_shapes = shapes(xml), shapes(layout_xml), shapes(master)
    links = package.links(part)
    info = {"slide_index": index, "layout_name": layout["name"], "layout": layout, "images": [], "tables": [],
            "oob_shapes": [], "overflow_warnings": [], "structure_issues": [], "shape_count": 0}
    master_hidden = xml.get("showMasterSp") in {"0", "false"} or layout["master_shapes_hidden"]
    if master_hidden:
        info["master_shapes_hidden"] = True
    texts, points, fonts = [], [], set()

    def inspect_shape(shape, parent_box=None):
        kind = shape.tag.rsplit("}", 1)[-1]
        if kind not in {"sp", "pic", "graphicFrame", "grpSp", "cxnSp"}:
            return
        info["shape_count"] += 1
        nv = next((node for node in shape if node.tag.rsplit("}", 1)[-1].startswith("nv")), None)
        name = nv.find("p:cNvPr", NS).get("name", kind) if nv is not None and nv.find("p:cNvPr", NS) is not None else kind
        inherited = inherit_shape(shape, layout_shapes, master_shapes)
        xfrm = transform(shape)
        box = geometry(xfrm)
        if box is None:
            box = next((value for item in inherited if (value := geometry(transform(item))) is not None), None)
        if box and parent_box:
            x, y, sx, sy = parent_box
            l, t, w, h = box
            box = x + l * sx, y + t * sy, w * sx, h * sy
        if box:
            l, t, w, h = box
            if xfrm is not None and (angle := int(xfrm.get("rot", 0))):
                radians = math.radians(angle / 60000)
                ew = abs(w * math.cos(radians)) + abs(h * math.sin(radians))
                eh = abs(w * math.sin(radians)) + abs(h * math.cos(radians))
                bounds = l + (w - ew) / 2, t + (h - eh) / 2, ew, eh
            else:
                bounds = box
            x, y, ed_w, ed_h = bounds
            if min(x, y) < -0.05 * EMUS or x + ed_w > width + 0.08 * EMUS or y + ed_h > height + 0.08 * EMUS:
                info["oob_shapes"].append({"shape": name, "box_in": [round(v / EMUS, 3) for v in bounds]})
        if kind == "grpSp":
            inner_off = xfrm.find("a:chOff", NS) if xfrm is not None else None
            inner_ext = xfrm.find("a:chExt", NS) if xfrm is not None else None
            if box and inner_off is not None and inner_ext is not None:
                sx = box[2] / max(1, int(inner_ext.get("cx", 1)))
                sy = box[3] / max(1, int(inner_ext.get("cy", 1)))
                parent_box = (box[0] - int(inner_off.get("x", 0)) * sx,
                              box[1] - int(inner_off.get("y", 0)) * sy, sx, sy)
            for child in shape:
                inspect_shape(child, parent_box)

        body = shape.find("p:txBody", NS)
        if body is not None and (content := text_body(body)):
            texts.append(content)
            ph = placeholder(shape)
            ph_type = ph.get("type", "obj") if ph is not None else ""
            style_name = "titleStyle" if ph_type in {"title", "ctrTitle"} else "bodyStyle" if ph_type else "otherStyle"
            style = master.find(f"p:txStyles/p:{style_name}", NS)
            sizes, families, overflow = text_metrics(body, inherited, style, theme, box)
            points.extend(sizes)
            fonts.update(families)
            if overflow:
                info["overflow_warnings"].append({"shape": name, **overflow})
        if kind == "pic":
            blip = shape.find("p:blipFill/a:blip", NS)
            embed = blip.get(f"{{{NS['r']}}}embed") if blip is not None else None
            rel_kind, target = links.get(embed, (None, None))
            if rel_kind != "image" or target not in package.names or not package.archive.getinfo(target).file_size:
                info["structure_issues"].append({"code": "unembedded_image", "shape": name})
            else:
                info["images"].append({"shape": name, "sha256": sha256(package.archive.read(target)).hexdigest(),
                                       "box_in": [round(v / EMUS, 4) for v in box] if box else None,
                                       "cropped": shape.find("p:blipFill/a:srcRect", NS) is not None})
        table = shape.find("a:graphic/a:graphicData/a:tbl", NS)
        if table is not None:
            grid = [int(col.get("w", 0)) for col in table.findall("a:tblGrid/a:gridCol", NS)]
            rows = []
            for row in table.findall("a:tr", NS):
                cells = []
                for col, cell in enumerate(row.findall("a:tc", NS)):
                    cell_body = cell.find("a:txBody", NS)
                    content = text_body(cell_body) if cell_body is not None else ""
                    cells.append(content)
                    if not content or col >= len(grid):
                        continue
                    texts.append(content)
                    cell_box = (0, 0, sum(grid[col:col + int(cell.get("gridSpan", 1))]), int(row.get("h", 0)))
                    sizes, families, overflow = text_metrics(cell_body, [], None, theme, cell_box)
                    points.extend(sizes)
                    fonts.update(families)
                    if overflow:
                        info["overflow_warnings"].append({"shape": name, "cell": [len(rows) + 1, col + 1], **overflow})
                rows.append(cells)
            info["tables"].append(rows)

    for shape in local_shapes:
        inspect_shape(shape)
    decoration = layout_shapes if master_hidden else [*layout_shapes, *master_shapes]
    for shape in decoration:
        body = shape.find("p:txBody", NS)
        if placeholder(shape) is None and body is not None and text_body(body):
            _, families, _ = text_metrics(body, [], master.find("p:txStyles/p:otherStyle", NS), theme, None)
            fonts.update(families)
    notes = []
    if any(kind == "notesSlide" for kind, _ in links.values()):
        ns = package.xml(package.target(part, "notesSlide"))
        for shape in shapes(ns):
            ph, body = placeholder(shape), shape.find("p:txBody", NS)
            if ph is not None and ph.get("type") == "body" and body is not None:
                notes.append(text_body(body))
    return {**info, "slide_text": "\n".join(texts), "speaker_notes": "\n".join(notes).strip(),
            "min_font_pt": min(points, default=None), "fonts": sorted(fonts)}


def inspect_presentation(path, include_slides=True):
    with zipfile.ZipFile(path) as zip_file:
        package = Package(zip_file)
        main = package.target("", "officeDocument")
        types = package.xml("[Content_Types].xml")
        kind = next((node.get("ContentType") for node in types.findall(f"{{{CT_NS}}}Override")
                     if node.get("PartName") == f"/{main}"), None)
        allowed = {PRESENTATION_TYPE} if include_slides else {PRESENTATION_TYPE, TEMPLATE_TYPE}
        if kind not in allowed:
            raise ValueError("OPC package has an invalid presentation main content type")
        root = package.xml(main)
        dimensions = root.find("p:sldSz", NS)
        if dimensions is None:
            raise ValueError("Presentation has no slide dimensions")
        width, height = (int(dimensions.get(key, 0)) for key in ("cx", "cy"))
        if min(width, height) <= 0:
            raise ValueError("Presentation has invalid slide dimensions")
        master_parts = package.ordered_parts(main, "p:sldMasterIdLst/p:sldMasterId", "slideMaster")
        layouts = {}
        for master_index, master in enumerate(master_parts):
            parts = package.ordered_parts(master, "p:sldLayoutIdLst/p:sldLayoutId", "slideLayout")
            for layout_index, part in enumerate(parts):
                if part in layouts:
                    raise ValueError(f"{part}: layout belongs to multiple masters")
                layouts[part] = {**package.layout(part, master), "index": layout_index, "master_index": master_index}
                if not include_slides:
                    items = []
                    for shape in shapes(package.xml(part)):
                        ph = placeholder(shape)
                        if ph is not None:
                            box = geometry(transform(shape))
                            if box is None and (inherited := inherit_shape(shape, [], shapes(package.xml(master)))):
                                box = geometry(transform(inherited[0]))
                            items.append({"idx": int(ph.get("idx", 0)), "type": ph.get("type", "obj"),
                                          "box_in": [round(v / EMUS, 3) for v in box] if box else None})
                    layouts[part]["placeholders"] = items
        if not layouts:
            raise ValueError("Presentation has no registered master/layout relationships")
        slide_parts = package.ordered_parts(main, "p:sldIdLst/p:sldId", "slide")
        slides = []
        if include_slides:
            for i, part in enumerate(slide_parts, 1):
                layout_part = package.target(part, "slideLayout")
                if layout_part not in layouts:
                    raise ValueError(f"{part}: layout is outside the registered masters")
                slides.append(inspect_slide(package, part, layouts[layout_part], width, height, i))
        return {"width": width, "height": height, "existing_slides": len(slide_parts),
                "layouts": list(layouts.values()), "slides": slides}


def inspect_template_package(path):
    try:
        value = inspect_presentation(path, include_slides=False)
    except (OSError, ValueError, KeyError, AttributeError, ET.ParseError, zipfile.BadZipFile, RecursionError) as exc:
        return {"path": str(path), "error": str(exc), "layouts": []}
    return {"path": str(path), "slide_width_in": round(value["width"] / EMUS, 3),
            "slide_height_in": round(value["height"] / EMUS, 3),
            "existing_slides": value["existing_slides"], "layouts": value["layouts"]}
