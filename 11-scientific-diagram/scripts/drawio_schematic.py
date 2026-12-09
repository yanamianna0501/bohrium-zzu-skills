"""Surgical edits for diagrams.net mxGraph XML, including compressed pages."""

from __future__ import annotations

import base64
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote
import xml.etree.ElementTree as ET
import zlib

from schematic_exports import sha256
from svg_schematic_common import local_name

MAX_PAGE_BYTES = 32 * 1024 * 1024


def _parse(data: str) -> ET.Element:
    return ET.fromstring(data, parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True)))


def _decode(page: ET.Element) -> ET.Element:
    data = base64.b64decode("".join((page.text or "").split()), validate=True)
    decoder = zlib.decompressobj(-15)
    expanded = decoder.decompress(data, MAX_PAGE_BYTES + 1)
    if not decoder.eof or decoder.unused_data or len(expanded) > MAX_PAGE_BYTES:
        raise ValueError("Invalid or oversized compressed draw.io page")
    return _parse(unquote(expanded.decode("utf-8"), errors="strict"))


def _encode(model: ET.Element) -> str:
    compressor = zlib.compressobj(wbits=-15)
    xml = quote(ET.tostring(model, encoding="unicode"), safe="~!*'()").encode("utf-8")
    return base64.b64encode(compressor.compress(xml) + compressor.flush()).decode("ascii")


def load_drawio(path: Path, page_id: str | None = None) -> tuple[ET.Element, ET.Element | None, ET.Element, bool]:
    document = _parse(path.read_text(encoding="utf-8-sig"))
    if local_name(document) == "mxGraphModel":
        if page_id is not None:
            raise ValueError("Standalone mxGraphModel has no page ID")
        return document, None, document, False
    if local_name(document) != "mxfile":
        raise ValueError("Expected mxfile or mxGraphModel root")
    pages = document.findall("diagram")
    matches = [page for page in pages if page_id is None or page_id in (page.get("id"), page.get("name"))]
    if len(matches) != 1:
        raise ValueError("Choose an unambiguous draw.io page by id or name")
    page = matches[0]
    model = page.find("mxGraphModel")
    compressed = model is None and bool((page.text or "").strip()) and not page.text.lstrip().startswith("<")
    if compressed:
        model = _decode(page)
    elif model is None:
        model = _parse(page.text or "")
    if local_name(model) != "mxGraphModel":
        raise ValueError("Page is missing its mxGraphModel")
    return document, page, model, compressed


def _cells(model: ET.Element) -> dict[str, tuple[ET.Element, ET.Element]]:
    root = model.find("root")
    if root is None:
        raise ValueError("mxGraphModel is missing its root cell list")
    cells = {}
    for wrapper in root:
        cell = wrapper if local_name(wrapper) == "mxCell" else wrapper.find("mxCell")
        if cell is None:
            continue
        cell_id = wrapper.get("id") or cell.get("id")
        if not cell_id or cell_id in cells:
            raise ValueError(f"Missing or duplicated mxCell id: {cell_id}")
        cells[cell_id] = (wrapper, cell)
    return cells


def _label_target(wrapper: ET.Element, cell: ET.Element) -> tuple[ET.Element, str]:
    if wrapper is not cell and (wrapper.get("label") is not None or cell.get("value") is None):
        return wrapper, "label"
    return cell, "value"


class _LabelText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in {"br", "div", "p", "li"}:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"div", "p", "li"}:
            self.parts.append(" ")


def _html_label(cell: ET.Element) -> bool:
    return "html=1" in cell.get("style", "").split(";")


def _record(wrapper: ET.Element, cell: ET.Element) -> dict:
    label_el, attr = _label_target(wrapper, cell)
    raw = label_el.get(attr, "")
    text = raw
    if _html_label(cell):
        parser = _LabelText()
        parser.feed(raw)
        parser.close()
        text = "".join(parser.parts)
    return {key: cell.get(key) for key in ("vertex", "edge", "source", "target", "parent", "style")} | {
        "label": text, "raw_label": raw,
    }


def _validate_cells(cells: dict) -> None:
    for cell_id, (_, cell) in cells.items():
        ref_names = ["parent"]
        if cell.get("edge") == "1":
            ref_names.extend(("source", "target"))
        for name in ref_names:
            ref = cell.get(name)
            if ref is not None and ref not in cells:
                raise ValueError(f"mxCell {cell_id} has a dangling {name}: {ref}")
        seen = {cell_id}
        parent = cell.get("parent")
        while parent is not None:
            if parent in seen or parent not in cells:
                raise ValueError(f"mxCell {cell_id} has invalid parent ancestry")
            seen.add(parent)
            parent = cells[parent][1].get("parent")


def _update_style(cell: ET.Element, update: object) -> None:
    if isinstance(update, str):
        cell.set("style", update)
        return
    if not isinstance(update, dict):
        raise ValueError("draw.io style must be a string or an object")
    current = dict(item.split("=", 1) if "=" in item else (item, None) for item in cell.get("style", "").split(";") if item)
    for key, value in update.items():
        if value is None:
            current.pop(key, None)
        else:
            current[key] = str(value)
    cell.set("style", "".join((key if value is None else f"{key}={value}") + ";" for key, value in current.items()))


def _remove(root: ET.Element, cells: dict, cell_id: str, cascade: bool) -> list[str]:
    removed = {cell_id}
    while True:
        dependent = {name for name, (_, cell) in cells.items()
                     if any(cell.get(key) in removed for key in ("parent", "source", "target"))} - removed
        if not dependent:
            break
        if not cascade:
            raise ValueError(f"mxCell {cell_id} is referenced by {sorted(dependent)}; set cascade or remove references first")
        removed.update(dependent)
    for name in removed:
        root.remove(cells[name][0])
    return sorted(removed)


def _parent_origin(cell_id: str | None, cells: dict) -> tuple[float, float]:
    x = y = 0.
    seen = set()
    while cell_id is not None:
        if cell_id in seen or cell_id not in cells:
            raise ValueError(f"Invalid draw.io parent ancestry at {cell_id}")
        seen.add(cell_id)
        cell = cells[cell_id][1]
        geometry = cell.find("mxGeometry")
        if geometry is not None:
            if geometry.get("relative") == "1":
                raise ValueError("Reparenting a draw.io node requires absolute parent geometry")
            x += float(geometry.get("x", 0))
            y += float(geometry.get("y", 0))
        cell_id = cell.get("parent")
    return x, y


def _move_node(cell: ET.Element, destination: str, cells: dict) -> None:
    if cell.get("vertex") != "1" or destination not in cells or cells[destination][1].get("edge") == "1":
        raise ValueError("relink_node requires a draw.io vertex and a destination group or layer")
    geometry = cell.find("mxGeometry")
    if geometry is not None:
        if geometry.get("relative") == "1":
            raise ValueError("Reparenting a draw.io node requires absolute geometry")
        old_x, old_y = _parent_origin(cell.get("parent"), cells)
        new_x, new_y = _parent_origin(destination, cells)
        for axis, delta in (("x", old_x-new_x), ("y", old_y-new_y)):
            geometry.set(axis, f"{float(geometry.get(axis, 0)) + delta:.9g}")
    cell.set("parent", destination)


def apply_drawio_edits(source: Path, edits: dict, output: Path) -> tuple[dict, dict]:
    before = sha256(source)
    document, page, model, compressed = load_drawio(source, edits.get("page"))
    root = model.find("root")
    changes = []
    for op in edits.get("operations", []):
        cells = _cells(model)
        kind = op["op"]
        cell_id = op["id"] if kind in {"add_node", "add_edge"} else op["target_id"]
        if kind in {"add_node", "add_edge"}:
            if cell_id in cells:
                raise ValueError(f"mxCell id already exists: {cell_id}")
            is_edge = kind == "add_edge"
            attrs = {"id": cell_id, "parent": op.get("parent_id", "1"), "value": op.get("label", "")}
            if is_edge:
                attrs.update(edge="1", source=op["source"], target=op["target"])
            else:
                attrs["vertex"] = "1"
            cell = ET.SubElement(root, "mxCell", attrs)
            geometry = {"relative": "1"} if is_edge else {
                key: str(op.get(key, default)) for key, default in (("x", 0), ("y", 0), ("width", 160), ("height", 56))
            }
            ET.SubElement(cell, "mxGeometry", {**geometry, "as": "geometry"})
            if "style" in op:
                _update_style(cell, op["style"])
            if _html_label(cell):
                cell.set("value", escape(cell.get("value"), quote=False).replace("\n", "<br>"))
            changes.append({"op": kind, "id": cell_id, "after": _record(cell, cell)})
            continue
        if cell_id not in cells:
            raise ValueError(f"mxCell target not found: {cell_id}")
        wrapper, cell = cells[cell_id]
        if kind in {"remove_node", "remove_edge"} and cell.get("vertex" if kind == "remove_node" else "edge") != "1":
            raise ValueError(f"mxCell {cell_id} has the wrong kind for {kind}")
        if kind in {"remove_node", "remove_edge", "remove_element"}:
            if cell.get("parent") in (None, "0"):
                raise ValueError("Use node/edge edit operations within an existing draw.io layer")
            changes.append({"op": kind, "id": cell_id, "removed": _remove(root, cells, cell_id, op.get("cascade", False))})
            continue

        old = _record(wrapper, cell)
        if kind in {"update_label", "update_text"}:
            label, attr = _label_target(wrapper, cell)
            text = op["new_text"] if kind == "update_text" else op["label"]
            label.set(attr, escape(text, quote=False).replace("\n", "<br>") if _html_label(cell) else text)
        elif kind == "update_style":
            _update_style(cell, op["style"])
        elif kind == "relink_node":
            _move_node(cell, op["parent_id"], cells)
        elif kind == "relink_edge":
            if cell.get("edge") != "1" or not ({"source", "target"} & op.keys()):
                raise ValueError("relink_edge requires an edge and a new source or target")
            for key in ("source", "target"):
                if key in op:
                    cell.set(key, op[key])
            geometry = cell.find("mxGeometry")
            if geometry is not None and not op.get("keep_route", False):
                for route in list(geometry):
                    if route.get("as") in {"points", "sourcePoint", "targetPoint"}:
                        geometry.remove(route)
        else:
            raise ValueError(f"Unsupported draw.io edit: {kind}")
        changes.append({"op": kind, "id": cell_id, "before": old, "after": _record(wrapper, cell)})

    cells = _cells(model)
    _validate_cells(cells)
    if page is not None:
        if compressed:
            page.text = _encode(model)
        elif len(page) == 0:
            page.append(model)
            page.text = None
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(ET.tostring(document, encoding="utf-8", xml_declaration=True))
    expected = {name: _record(wrapper, cell) for name, (wrapper, cell) in cells.items() if cell.get("vertex") == "1" or cell.get("edge") == "1"}
    return {"before_sha256": before, "after_sha256": sha256(output), "change_count": len(changes), "changes": changes}, expected


def drawio_snapshot(path: Path, page_id: str | None) -> dict:
    _, _, model, _ = load_drawio(path, page_id)
    cells = _cells(model)
    _validate_cells(cells)
    return {name: _record(wrapper, cell) for name, (wrapper, cell) in cells.items() if cell.get("vertex") == "1" or cell.get("edge") == "1"}
