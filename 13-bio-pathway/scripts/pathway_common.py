"""Shared compartment order, biological nomenclature, rendering, and contract helpers."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys
import unicodedata
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)

COMPARTMENT_ORDER = ["extracellular", "plasma_membrane", "cytoplasm", "mitochondria", "nucleus", "unspecified"]

COMPARTMENT_STYLE = {
    "unspecified": {"label": "Compartment unspecified", "fill": "#f8fafc", "stroke": "#64748b"},
    "extracellular": {"label": "Extracellular Space", "fill": "#f8fafc", "stroke": "#cbd5e1"},
    "plasma_membrane": {"label": "Plasma Membrane", "fill": "#fef3c7", "stroke": "#d97706"},
    "cytoplasm": {"label": "Cytoplasm", "fill": "#f0fdf4", "stroke": "#86efac"},
    "mitochondria": {"label": "Mitochondria", "fill": "#fff1f2", "stroke": "#fda4af"},
    "nucleus": {"label": "Nucleus", "fill": "#eff6ff", "stroke": "#93c5fd"},
}

ENTITY_STYLE = {
    "unspecified": {"fill": "#f8fafc", "stroke": "#64748b", "rx": 8, "italic": False},
    "ligand": {"fill": "#e0f2fe", "stroke": "#0284c7", "rx": 18, "italic": False},
    "receptor": {"fill": "#fef3c7", "stroke": "#b45309", "rx": 6, "italic": False},
    "protein": {"fill": "#dcfce7", "stroke": "#15803d", "rx": 10, "italic": False},
    "complex": {"fill": "#ede9fe", "stroke": "#6d28d9", "rx": 4, "italic": False},
    "gene": {"fill": "#dbeafe", "stroke": "#1d4ed8", "rx": 4, "italic": True},
    "metabolite": {"fill": "#fce7f3", "stroke": "#be185d", "rx": 22, "italic": False},
    "process": {"fill": "#f1f5f9", "stroke": "#475569", "rx": 8, "italic": False},
}

FOLD_CHANGE_STYLES = {
    "up": ("#fecaca", "Up (FC ≥ 1.5)"),
    "down": ("#bfdbfe", "Down (0<FC≤.67 or ≤−1.5)"),
    "mid": ("#fef9c3", "Intermediate FC"),
}


def fold_change_bucket(value: float) -> str:
    if value >= 1.5:
        return "up"
    if value <= -1.5 or 0 < value <= 0.67:
        return "down"
    return "mid"


BIO_RELATION_STYLES = {
    "activation": {"stroke": "#15803d", "dash": "", "marker_end": "url(#bio-activate)", "marker_start": "", "desc": "Activation"},
    "inhibition": {"stroke": "#b91c1c", "dash": "", "marker_end": "url(#bio-inhibit)", "marker_start": "", "desc": "Inhibition (-|)"},
    "binding": {"stroke": "#6d28d9", "dash": "", "marker_end": "url(#bio-bind)", "marker_start": "url(#bio-bind)", "desc": "Binding / Complex"},
    "modification": {"stroke": "#0369a1", "dash": "", "marker_end": "url(#bio-mod)", "marker_start": "", "desc": "Modification (+P/+Ub)"},
    "translocation": {"stroke": "#0f766e", "dash": "6,3", "marker_end": "url(#bio-trans)", "marker_start": "", "desc": "Translocation"},
    "transcription": {"stroke": "#1d4ed8", "dash": "3,3", "marker_end": "url(#bio-transc)", "marker_start": "", "desc": "Transcription"},
    "unknown": {"stroke": "#d97706", "dash": "5,4", "marker_end": "url(#bio-unknown)", "marker_start": "", "desc": "Uncertain (?)"},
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
        raise ValueError(f"Invalid JSON constant: {value}")

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=reject_dups,
                      parse_constant=reject_constant)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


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


def normalize_entity(row: dict) -> tuple[dict, list[dict]]:
    result = dict(row)
    uncertainty = []
    for key, allowed in (("compartment", COMPARTMENT_STYLE), ("kind", ENTITY_STYLE)):
        original = result.get(key)
        if not isinstance(original, str) or original not in allowed or original == "unspecified":
            result[key] = "unspecified"
            detail = {"id": row["id"], "field": key, "code": f"unspecified_{key}",
                      "reason": f"Entity {key} is unspecified; confirm against source evidence."}
            if original not in (None, "", "unspecified"):
                detail["input_value"] = original
            uncertainty.append(detail)
    return result, uncertainty


def finite_number(value) -> float:
    if isinstance(value, bool):
        raise ValueError("Boolean is not a number")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("Non-finite number")
    return value


def confined_file(directory: Path, name: str) -> Path | None:
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        return None
    target = (directory / name).resolve()
    return target if target.is_relative_to(directory.resolve()) and target.is_file() else None


def strict_equal(left, right) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(strict_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(strict_equal(a, b) for a, b in zip(left, right))
    return left == right


def estimate_text_bbox(text: str, x: float, y: float, fs: float, anchor: str = "start") -> tuple[float, float, float, float]:
    w = max(fs * 0.5, sum(fs * (0.98 if ord(c) > 127 else 0.64 if c.isupper() else 0.52) for c in text))
    x0 = x - w / 2.0 if anchor == "middle" else (x - w if anchor == "end" else x)
    return (x0, y - fs * 0.85, x0 + w, y + fs * 0.25)


def boxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 1.0) -> bool:
    return not (a[2] - pad <= b[0] or b[2] - pad <= a[0] or a[3] - pad <= b[1] or b[3] - pad <= a[1])


