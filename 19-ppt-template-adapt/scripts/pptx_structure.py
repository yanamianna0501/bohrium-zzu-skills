"""OOXML package inspection and structural fingerprints without python-pptx."""

from collections import Counter
import json
from pathlib import Path
import posixpath
from urllib.parse import unquote
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from template_common import InputError, sha

NS = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
REL_ID = "{" + NS["r"] + "}id"
REL_EMBED = "{" + NS["r"] + "}embed"
MAIN = "application/vnd.openxmlformats-officedocument.presentationml"
EMU_PT = 12700
FOOTER_TYPES = {"ftr", "dt", "sldNum"}
TITLE_TYPES = {"title", "ctrTitle"}
TEXT_TYPES = {"body", "obj", "subTitle"}
SHAPE_TAGS = {"sp", "pic", "graphicFrame", "grpSp", "cxnSp"}


def local(tag):
    return tag.rpartition("}")[2]


def xfind(node, query):
    return node.find(query, NS) if node is not None else None


def shapes(root):
    tree = xfind(root, "p:cSld/p:spTree")
    return [] if tree is None else [element for element in tree if local(element.tag) in SHAPE_TAGS]


def placeholder(element):
    for container in element:
        if local(container.tag).startswith("nv"):
            ph = xfind(container, "p:nvPr/p:ph")
            if ph is not None:
                return int(ph.get("idx", "0")), ph.get("type", "obj")
    return None


def shape_id(element):
    for container in element:
        if local(container.tag).startswith("nv"):
            meta = xfind(container, "p:cNvPr")
            if meta is not None:
                return int(meta.get("id"))
    return None


def blocks(node):
    return ["".join(item.text or "" for item in par.findall(".//a:t", NS))
            for par in node.findall(".//a:p", NS)] if node is not None else []


def bounds(element):
    for query in ("p:spPr/a:xfrm", "p:xfrm", "p:grpSpPr/a:xfrm"):
        transform = xfind(element, query)
        offset, extent = xfind(transform, "a:off"), xfind(transform, "a:ext")
        if offset is not None and extent is not None:
            return [int(offset.get("x")), int(offset.get("y")),
                    int(extent.get("cx")), int(extent.get("cy"))]
    return None


def master_shape(layout_shape, master):
    token = placeholder(layout_shape)
    if token is None:
        return None
    master_type = "title" if token[1] in TITLE_TYPES else token[1]
    if master_type in {"obj", "subTitle", "tbl", "pic", "chart", "media", "clipArt"}:
        master_type = "body"
    return next((s for s in shapes(master) if (ph := placeholder(s)) and ph[1] == master_type), None)


def shell_shape(slide_shape, layout):
    token = placeholder(slide_shape)
    return next((s for s in shapes(layout) if (ph := placeholder(s)) and ph[0] == token[0]),
                None) if token else None


def points(box):
    return [round(x / EMU_PT, 2) for x in box] if box else None


def footer_text(element, kind):
    if element is None:
        return ""
    if kind == "dt" and any(field.get("type", "").casefold().startswith("datetime")
                            for field in element.findall(".//a:fld", NS)):
        return ""
    return "\n".join(blocks(element)).strip()


def footer_policy(layout, master):
    rules = {}
    for kind in sorted(FOOTER_TYPES):
        key = {"sldNum": "sldNum", "ftr": "ftr", "dt": "dt"}[kind]
        flags = [node.get(key) for root in (layout, master)
                 if (node := xfind(root, "p:hf")) is not None and node.get(key) is not None]
        element = next((s for s in shapes(layout) if (ph := placeholder(s)) and ph[1] == kind), None)
        if element is None and flags and flags[0] in {"1", "true"}:
            element = next((s for s in shapes(master) if (ph := placeholder(s)) and ph[1] == kind), None)
            source = "master"
        else:
            source = "layout"
        if element is None or (flags and flags[0] in {"0", "false"}):
            continue
        inherited = master_shape(element, master)
        rules[kind] = {"idx": placeholder(element)[0], "source": source,
                       "bounds_emu": bounds(element) or (bounds(inherited) if inherited is not None else None),
                       "text": footer_text(element, kind)}
        if not rules[kind]["text"] and inherited is not None:
            rules[kind]["text"] = footer_text(inherited, kind)
    return rules


class Package:
    def __init__(self, path):
        self.zip = ZipFile(path)
        self.names = frozenset(self.zip.namelist())
        self.documents = {}
        self.relationships = {}
        self.fingerprints = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.zip.close()

    def xml(self, part):
        if part not in self.documents:
            self.documents[part] = ET.fromstring(self.zip.read(part))
        return self.documents[part]

    def rels(self, part):
        if part not in self.relationships:
            directory, name = posixpath.split(part)
            rels = posixpath.join(directory, "_rels", name + ".rels")
            linked = {}
            if rels in self.names:
                for entry in self.xml(rels):
                    target = entry.get("Target")
                    mode = entry.get("TargetMode", "Internal")
                    if mode != "External":
                        target = unquote(target)
                        target = (target.lstrip("/") if target.startswith("/") else
                                  posixpath.normpath(posixpath.join(directory, target)))
                    linked[entry.get("Id")] = (entry.get("Type").rsplit("/", 1)[-1], target, mode)
            self.relationships[part] = linked
        return self.relationships[part]

    def related(self, part, kind):
        return [target for typ, target, mode in self.rels(part).values()
                if typ == kind and mode == "Internal"]

    def target(self, part, node, kind):
        rel = self.rels(part).get(node.get(REL_ID))
        if not rel or rel[0] != kind or rel[2] != "Internal" or rel[1] not in self.names:
            raise InputError(f"broken {kind} relationship from {part}")
        return rel[1]

    def presentation(self):
        paths = self.related("", "officeDocument")
        if len(paths) != 1:
            raise InputError("expected exactly one officeDocument relationship")
        path = paths[0]
        presentation = self.xml(path)
        if local(presentation.tag) != "presentation":
            raise InputError("officeDocument is not a presentation")
        return path, presentation

    def fingerprint(self, part, lineage=()):
        """Hash XML and related resources independent of part names and relationship IDs."""
        if part in self.fingerprints:
            return self.fingerprints[part]
        if part in lineage:
            return "cycle"
        if not part.endswith(".xml"):
            return sha(self.zip.read(part))
        skipped = {"slideLayout", "slideMaster"}
        relations = {}
        for key, (kind, target, mode) in self.rels(part).items():
            if kind not in skipped:
                relations[key] = (kind, self.fingerprint(target, (*lineage, part))
                                  if mode == "Internal" else target, mode)

        def structure(node):
            attrs = [(key, relations.get(value, "relationship") if key.startswith("{" + NS["r"] + "}")
                      else value) for key, value in sorted(node.attrib.items())]
            text = node.text or ""
            return [node.tag, attrs, text if local(node.tag) == "t" or text.strip() else "",
                    [structure(child) for child in node]]

        data = [structure(self.xml(part)), sorted(relations.values())]
        digest = sha(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
        if not lineage:
            self.fingerprints[part] = digest
        return digest


def theme_metadata(root):
    elements = xfind(root, "a:themeElements")
    elements = root if elements is None else elements
    scheme = xfind(elements, "a:fontScheme")
    fonts = {}
    for tier in ("major", "minor"):
        family = xfind(scheme, f"a:{tier}Font")
        if family is not None:
            fonts[tier] = {key: node.get("typeface", "") if (node := xfind(family, tag)) is not None else ""
                           for key, tag in (("latin", "a:latin"), ("east_asian", "a:ea"),
                                            ("complex_script", "a:cs"))} | {
                           "cjk_by_script": {item.get("script"): item.get("typeface")
                                             for item in family.findall("a:font", NS)
                                             if item.get("script") in {"Hans", "Hant", "Jpan", "Hang"}}}
    scheme = xfind(elements, "a:clrScheme")
    colors = {}
    if scheme is not None:
        for child in scheme:
            if len(child) and local(child.tag) in {"dk1", "lt1", *(f"accent{i}" for i in range(1, 7))}:
                color = child[0]
                colors[local(child.tag)] = color.get("lastClr") or color.get("val")
    return {"name": root.get("name"), "fonts": fonts, "colors": colors}


def template_inventory(package, include_slides=True):
    path, document = package.presentation()
    size = xfind(document, "p:sldSz")
    inventory = {"dimensions_emu": [int(size.get(key)) for key in ("cx", "cy")],
                 "first_slide_number": int(document.get("firstSlideNum", "1")),
                 "masters": [], "slides": []}
    master_paths, layout_paths = {}, {}
    for master_index, entry in enumerate(document.findall("p:sldMasterIdLst/p:sldMasterId", NS)):
        part = package.target(path, entry, "slideMaster")
        master_paths[part] = master_index
        master = package.xml(part)
        themes = package.related(part, "theme")
        master_record = {"index": master_index, "part": part, "name": xfind(master, "p:cSld").get("name", ""),
                         "fingerprint": package.fingerprint(part),
                         "themes": [theme_metadata(package.xml(theme)) for theme in themes], "layouts": []}
        for layout_index, row in enumerate(master.findall("p:sldLayoutIdLst/p:sldLayoutId", NS)):
            layout_part = package.target(part, row, "slideLayout")
            layout_paths[layout_part] = [master_index, layout_index]
            if package.related(layout_part, "slideMaster") != [part]:
                raise InputError(f"layout has an inconsistent master relationship: {layout_part}")
            layout = package.xml(layout_part)
            content = xfind(layout, "p:cSld")
            placeholders = []
            for element in shapes(layout):
                if token := placeholder(element):
                    inherited = master_shape(element, master)
                    box = bounds(element) or (bounds(inherited) if inherited is not None else None)
                    placeholders.append({"idx": token[0], "type": token[1], "bounds_emu": box,
                                         "bounds_pt": points(box)})
            master_record["layouts"].append({
                "index": layout_index, "part": layout_part,
                "name": content.get("name") or layout.get("matchingName") or "",
                "type": layout.get("type", "cust"), "fingerprint": package.fingerprint(layout_part),
                "placeholders": placeholders, "footer_policy": footer_policy(layout, master),
                "theme_overrides": [theme_metadata(package.xml(theme)) for theme in
                                    package.related(layout_part, "themeOverride")],
            })
        inventory["masters"].append(master_record)
    if include_slides:
        for number, node in enumerate(document.findall("p:sldIdLst/p:sldId", NS), 1):
            part = package.target(path, node, "slide")
            layouts = package.related(part, "slideLayout")
            if len(layouts) != 1 or layouts[0] not in layout_paths:
                raise InputError(f"slide {number} does not reference a registered target layout/master")
            slide = package.xml(part)
            notes_parts = package.related(part, "notesSlide")
            notes = [paragraph for note in notes_parts for element in shapes(package.xml(note))
                     if (token := placeholder(element)) and token[1] == "body" for paragraph in blocks(element)]
            elements = [{"id": shape_id(element), "kind": local(element.tag),
                         "placeholder": placeholder(element), "bounds_pt": points(bounds(element)),
                         "text": blocks(element),
                         "footer_text": footer_text(element, token[1]) if
                         (token := placeholder(element)) and token[1] in FOOTER_TYPES else None}
                        for element in shapes(slide)]
            inventory["slides"].append({"number": number, "part": part,
                                        "layout": layout_paths[layouts[0]], "notes": notes,
                                        "elements": elements, "counts": dict(Counter(e["kind"] for e in elements))})
    return inventory


def stage_template(path, directory):
    """Convert only the main content-type override, using a temporary package."""
    path = Path(path)
    if path.suffix.casefold() not in {".pptx", ".potx"}:
        raise InputError(f"expected a .pptx or .potx template: {path.name}")
    with Package(path) as package:
        part, _ = package.presentation()
        types = package.xml("[Content_Types].xml")
        override = next((node for node in types if node.get("PartName") == "/" + part), None)
        if override is None:
            raise InputError("template package lacks its main content-type override")
        kind = override.get("ContentType")
        if kind == f"{MAIN}.presentation.main+xml":
            return path
        if kind != f"{MAIN}.template.main+xml":
            raise InputError(f"unsupported template content type: {kind}")
        override.set("ContentType", f"{MAIN}.presentation.main+xml")
        target = Path(directory) / "converted-template.pptx"
        with ZipFile(target, "w") as output:
            for entry in package.zip.infolist():
                data = (ET.tostring(types, encoding="utf-8", xml_declaration=True)
                        if entry.filename == "[Content_Types].xml" else package.zip.read(entry))
                output.writestr(entry, data)
        return target
