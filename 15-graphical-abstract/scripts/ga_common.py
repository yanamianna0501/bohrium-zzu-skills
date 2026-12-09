"""Shared stage colors, rendering, geometry, and contract checks for sci-graphical-abstract."""

from __future__ import annotations

import hashlib
import re
import tempfile
import json
import os
from pathlib import Path
import sys
import unicodedata
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)

GA_STAGES = ["problem", "method", "results", "conclusion"]

# Colorblind-safe & grayscale-distinguishable panel styling
STAGE_THEME = {
    "problem": {"title": "1. Problem", "fill": "#f8fafc", "header_fill": "#334155", "stroke": "#475569"},
    "method": {"title": "2. Method", "fill": "#eff6ff", "header_fill": "#0072B2", "stroke": "#0072B2"},
    "results": {"title": "3. Key Results", "fill": "#ecfdf5", "header_fill": "#007257", "stroke": "#007257"},
    "conclusion": {"title": "4. Conclusion", "fill": "#fffbeb", "header_fill": "#a74600", "stroke": "#a74600"},
}


def read_json(path: Path) -> dict:
    def reject_dups(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"Duplicate JSON key: {k}")
            out[k] = v
        return out

    def reject_constant(value):
        raise ValueError(f"Non-finite JSON value: {value}")

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=reject_dups, parse_constant=reject_constant)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def write_json(path: Path, data: object) -> None:
    write_bytes(path, (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8"))


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def confined_file(root: Path, name: object) -> Path | None:
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        return None
    path = (root / name).resolve()
    return path if path.is_relative_to(root.resolve()) and path.is_file() else None


def local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def parse_svg(raw: bytes) -> ET.Element:
    text = raw.decode("utf-8-sig")
    if re.search(r"<!\s*(DOCTYPE|ENTITY)\b", text, re.I):
        raise ValueError("SVG DTDs and entity declarations are unsupported")
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    root = ET.fromstring(text, parser=parser)
    if root.tag not in ("svg", f"{{{SVG_NS}}}svg"):
        raise ValueError("Expected an SVG document")
    element_index(root)
    return root


def element_index(root: ET.Element) -> dict[str, ET.Element]:
    index = {}
    for el in root.iter():
        if identifier := el.get("id"):
            if identifier in index:
                raise ValueError(f"Duplicate SVG ID: {identifier}")
            index[identifier] = el
    return index


def text_content(el: ET.Element) -> str:
    if not isinstance(el.tag, str):
        return ""
    if local(el.tag) in {"desc", "title", "metadata"}:
        return ""
    return (el.text or "") + "".join(text_content(child) + (child.tail or "") for child in el)


def norm_space(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(text)).split())


def discover_inputs(input_dir: Path) -> dict:
    info: dict = {"input_dir": str(input_dir), "case": None, "case_error": None, "task_md": None, "files": []}
    if not input_dir.exists():
        info["case_error"] = f"Input directory missing: {input_dir}"
        return info
    cp = input_dir / "case.json"
    if cp.exists():
        try:
            info["case"] = read_json(cp)
        except Exception as exc:
            info["case_error"] = f"Invalid case.json: {exc}"
    else:
        info["case_error"] = "Missing case.json"
    tp = input_dir / "task.md"
    if tp.exists():
        info["task_md"] = tp.read_text(encoding="utf-8", errors="replace")
    for p in sorted(input_dir.rglob("*")):
        if p.is_file():
            info["files"].append({"path": p.relative_to(input_dir).as_posix(), "size": p.stat().st_size})
    return info


def estimate_text_bbox(text: str, x: float, y: float, fs: float, anchor: str = "start") -> tuple[float, float, float, float]:
    w = max(fs * 0.5, sum(fs * (1.0 if ord(c) > 127 else 0.74 if c in "mwMW@" else 0.66 if c.isupper() else 0.55) for c in text))
    x0 = x - w / 2.0 if anchor == "middle" else (x - w if anchor == "end" else x)
    return (x0, y - fs * 0.85, x0 + w, y + fs * 0.25)


def boxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 1.0) -> bool:
    return not (a[2] - pad <= b[0] or b[2] - pad <= a[0] or a[3] - pad <= b[1] or b[3] - pad <= a[1])
