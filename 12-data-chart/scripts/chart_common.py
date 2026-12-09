"""Shared data profiling, journal presets, font discovery, and contract checks for sci-data-figure."""

from __future__ import annotations

import csv
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata

sys.dont_write_bytecode = True

# Colorblind-safe Okabe-Ito palette
OKABE_ITO = [
    "#0072B2",
    "#D55E00",
    "#009E73",
    "#CC79A7",
    "#E69F00",
    "#56B4E9",
    "#000000",
]

JOURNAL_PRESETS = {
    "nature_single": {"width_in": 3.50, "height_in": 2.65, "dpi": 300, "title_pt": 9.0, "label_pt": 8.0, "tick_pt": 7.0, "legend_pt": 7.0, "line_width": 1.2, "palette": OKABE_ITO},
    "nature_double": {"width_in": 7.20, "height_in": 3.40, "dpi": 300, "title_pt": 10.0, "label_pt": 9.0, "tick_pt": 8.0, "legend_pt": 8.0, "line_width": 1.4, "palette": OKABE_ITO},
    "science": {"width_in": 4.72, "height_in": 3.20, "dpi": 300, "title_pt": 9.5, "label_pt": 8.5, "tick_pt": 7.5, "legend_pt": 7.5, "line_width": 1.3, "palette": OKABE_ITO},
    "cell": {"width_in": 3.35, "height_in": 2.60, "dpi": 300, "title_pt": 9.0, "label_pt": 8.0, "tick_pt": 7.0, "legend_pt": 7.0, "line_width": 1.2, "palette": OKABE_ITO},
    "ieee": {"width_in": 3.50, "height_in": 2.50, "dpi": 300, "title_pt": 9.0, "label_pt": 8.0, "tick_pt": 7.5, "legend_pt": 7.5, "line_width": 1.2, "palette": OKABE_ITO},
    "gb_academic": {"width_in": 5.50, "height_in": 3.80, "dpi": 300, "title_pt": 11.0, "label_pt": 10.0, "tick_pt": 9.0, "legend_pt": 9.0, "line_width": 1.5, "palette": OKABE_ITO},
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
        raise ValueError(f"Non-JSON numeric constant: {value}")

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=reject_dups, parse_constant=reject_constant)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        try:
            handle.write(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
            handle.close()
            os.replace(handle.name, path)
        finally:
            Path(handle.name).unlink(missing_ok=True)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def norm_space(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(text)).split())


def discover_inputs(input_dir: Path) -> dict:
    info: dict = {"input_dir": str(input_dir), "case": None, "case_error": None, "task_md": None, "files": []}
    if not input_dir.exists():
        info["case_error"] = f"Input directory missing: {input_dir}"
        return info
    case_path = input_dir / "case.json"
    if case_path.exists():
        try:
            info["case"] = read_json(case_path)
            if not isinstance(info["case"].get("case_id"), str) or not info["case"]["case_id"].strip():
                info["case_error"] = "case.json must contain a nonempty string case_id"
        except Exception as exc:
            info["case_error"] = f"Invalid case.json: {exc}"
    else:
        info["case_error"] = "Missing case.json"
    task_path = input_dir / "task.md"
    if task_path.exists():
        info["task_md"] = task_path.read_text(encoding="utf-8", errors="replace")
    for p in sorted(input_dir.rglob("*")):
        if p.is_file():
            info["files"].append({"path": p.relative_to(input_dir).as_posix(), "size": p.stat().st_size, "ext": p.suffix.lower()})
    return info


def load_table(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """Load CSV, TSV, or JSON list-of-dicts without external deps."""
    ext = path.suffix.lower()
    if ext in {".csv", ".tsv"}:
        delim = "\t" if ext == ".tsv" else ","
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, delimiter=delim)
            cols = list(reader.fieldnames or [])
            rows = [{k: (v if v is not None else "") for k, v in r.items()} for r in reader]
        return cols, rows
    if ext == ".json":
        obj = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(obj, dict) and isinstance(obj.get("rows"), list):
            rows = obj["rows"]
        elif isinstance(obj, list):
            rows = obj
        else:
            raise ValueError(f"Unsupported JSON table layout in {path}")
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError(f"Expected a JSON object at every source row in {path}")
        cols = list(dict.fromkeys(key for row in rows for key in row))
        return cols, [{key: "" if value is None else str(value) for key, value in row.items()} for row in rows]
    raise ValueError(f"Unsupported table format: {path.suffix}")


def to_float(raw: object) -> float | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if s == "" or s.lower() in {"na", "nan", "null", "none", "nd", "n/a"}:
        return None
    try:
        v = float(s)
        return None if math.isnan(v) or math.isinf(v) else v
    except ValueError:
        return None


def profile_tables(input_dir: Path) -> list[dict]:
    profiles: list[dict] = []
    if not input_dir.exists():
        return profiles
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in {".csv", ".tsv", ".json"} or p.name == "case.json":
            continue
        try:
            cols, rows = load_table(p)
        except Exception:
            continue
        col_stats = {}
        for c in cols:
            nums = [to_float(r.get(c)) for r in rows]
            valid_nums = [x for x in nums if x is not None]
            missing = sum(1 for r in rows if str(r.get(c, "")).strip().lower() in {"", "na", "nan", "null", "n/a"})
            if valid_nums and len(valid_nums) >= max(1, len(rows) - missing):
                col_stats[c] = {"type": "numeric", "count": len(valid_nums), "missing": missing, "min": min(valid_nums), "max": max(valid_nums)}
            else:
                col_stats[c] = {"type": "categorical", "count": len(rows) - missing, "missing": missing, "samples": [r.get(c, "") for r in rows[:4]]}
        profiles.append({
            "file": p.relative_to(input_dir).as_posix(),
            "sha256": sha256_file(p),
            "row_count": len(rows),
            "columns": cols,
            "column_stats": col_stats,
        })
    return profiles


def scoped_path(root: Path, rel: str) -> Path:
    if not isinstance(rel, str) or not rel or Path(rel).is_absolute():
        raise ValueError(f"Expected a relative file path, got {rel!r}")
    path = (root / rel).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise ValueError(f"Path escapes its directory: {rel!r}")
    return path


def probe_environment(input_dir: Path | None = None, resources: Path | None = None) -> dict:
    candidates = [
        input_dir / "environment/resources.yaml" if input_dir else None,
        input_dir.with_name("environment") / "resources.yaml" if input_dir and input_dir.name else None,
        Path.cwd() / "environment/resources.yaml",
        Path("/app/environment/resources.yaml"),
        Path("/environment/resources.yaml"),
    ]
    manifest = resources if resources is not None else next(
        (path for path in candidates if path is not None and path.is_file()), None
    )
    resource_probe = {"status": "missing", "path": str(manifest) if manifest else None}
    if manifest is not None:
        try:
            content = manifest.read_text(encoding="utf-8")
            resource_probe.update(status="read", sha256=sha256_file(manifest), text=content)
        except (OSError, UnicodeError) as exc:
            resource_probe.update(status="unreadable", error=str(exc))

    modules = {}
    for name, module in (
        ("matplotlib", "matplotlib.backends.backend_agg"), ("pillow", "PIL.Image"),
        ("pymupdf", "fitz"), ("cairosvg", "cairosvg"),
    ):
        try:
            imported = importlib.import_module(module)
            modules[name] = {"available": True, "version": getattr(imported, "__version__", None)
                             or getattr(importlib.import_module(module.split(".")[0]), "__version__", None)}
        except Exception as exc:
            modules[name] = {"available": False, "error": f"{type(exc).__name__}: {exc}"}

    tools = {}
    for name in ("inkscape", "rsvg-convert", "soffice", "libreoffice", "pdftoppm", "pdfinfo", "fc-list"):
        executable = shutil.which(name)
        if not executable:
            tools[name] = {"available": False}
            continue
        version_flag = "-v" if name in {"pdftoppm", "pdfinfo"} else "--version"
        try:
            result = subprocess.run([executable, version_flag], capture_output=True, text=True, timeout=5)
            output = (result.stdout or result.stderr).strip().splitlines()
            tools[name] = {"available": result.returncode == 0, "version": output[0] if output else None}
        except (OSError, subprocess.TimeoutExpired) as exc:
            tools[name] = {"available": False, "error": str(exc)}

    fonts = []
    if modules["matplotlib"]["available"]:
        try:
            from matplotlib import font_manager
            fonts = sorted({font.name for font in font_manager.fontManager.ttflist})
        except Exception:
            pass
    if tools["fc-list"]["available"]:
        try:
            result = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True, timeout=8)
            if result.returncode == 0:
                fonts = sorted(set(fonts) | {part.strip() for line in result.stdout.splitlines() for part in line.split(",")})
        except (OSError, subprocess.TimeoutExpired):
            pass
    cjk = [font for font in fonts if any(
        key in font.lower() for key in ("cjk", "source han", "yahei", "simhei", "simsun", "pingfang", "wenquanyi", "song", "kaiti")
    )]
    return {
        "python": sys.version.split()[0],
        **{name: info["available"] for name, info in modules.items()},
        "modules": modules,
        "renderers": tools,
        "resources_manifest": resource_probe,
        "cjk_fonts": cjk[:15],
        "font_stack": cjk[:2] + ["DejaVu Sans", "Arial", "Liberation Sans", "sans-serif"],
    }


def validate_output_contract(result: dict, case: dict | None, result_dir: Path | None = None) -> list[dict]:
    if case is None:
        return []
    issues: list[dict] = []

    def issue(code, field, message):
        issues.append({"code": code, "field": field, "message": message})

    case_id = case.get("case_id")
    if not isinstance(case_id, str) or not case_id.strip() or result.get("case_id") != case_id:
        issue("case_id_mismatch", "case_id", f"Expected source case_id {case_id!r}")
    contract = case.get("output_contract")
    if contract is None:
        return issues
    if json.dumps(result.get("output_contract"), sort_keys=True) != json.dumps(contract, sort_keys=True):
        issue("output_contract_mutated", "output_contract", "Preserve the original output_contract")

    def is_type(value, kind):
        types = {
            "string": (str,), "number": (int, float), "integer": (int,), "boolean": (bool,),
            "array": (list,), "object": (dict,), "null": (type(None),),
        }
        return type(value) in types.get(kind, ())

    def check(value, schema, path):
        if isinstance(schema, str):
            schema = {"type": schema}
        if not isinstance(schema, dict):
            return
        kind = schema.get("type")
        kinds = kind if isinstance(kind, list) else [kind] if kind else []
        if kinds and not any(is_type(value, item) for item in kinds):
            issue("contract_type_error", path or "$", f"Expected {kind!r}, got {type(value).__name__}")
            return
        if isinstance(value, dict):
            fields = schema.get("fields", {})
            properties = dict(fields) if isinstance(fields, dict) else {}
            properties.update(schema.get("properties", {}))
            required = set()
            for key in ("required", "required_fields", "fields"):
                names = schema.get(key, [])
                if isinstance(names, list):
                    required.update(name for name in names if isinstance(name, str))
            if isinstance(fields, dict):
                required.update(name for name, rule in fields.items() if not isinstance(rule, dict) or rule.get("required") is not False)
            for field in sorted(required - value.keys()):
                field_path = f"{path}.{field}" if path else field
                issue("missing_contract_field", field_path, f"Missing field: {field_path}")
            for field in sorted(properties.keys() & value.keys()):
                check(value[field], properties[field], f"{path}.{field}" if path else field)
        if isinstance(value, list) and "items" in schema:
            for index, child in enumerate(value):
                check(child, schema["items"], f"{path}[{index}]")

    if isinstance(contract, list):
        check(result, {"required": contract}, "")
    elif isinstance(contract, dict):
        check(result, contract, "")
        if isinstance(contract.get("schema"), dict):
            check(result, contract["schema"], "")
        if result_dir is not None:
            for key in ("required_files", "files", "artifacts"):
                entries = contract.get(key, [])
                for entry in entries if isinstance(entries, list) else []:
                    rel = entry if isinstance(entry, str) else (
                        entry.get("path") if isinstance(entry, dict) and entry.get("required", True) else None
                    )
                    if rel is None:
                        continue
                    try:
                        if scoped_path(result_dir, rel).is_file():
                            continue
                    except (OSError, ValueError):
                        pass
                    issues.append({"code": "missing_contract_file", "file": rel, "message": f"Missing required file: {rel}"})
    return issues
