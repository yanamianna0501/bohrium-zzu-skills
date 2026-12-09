"""Shared input, case-contract, optional dependency and preview utilities."""

from __future__ import annotations

from functools import lru_cache
import importlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
import xml.etree.ElementTree as ET

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
TEMPLATE_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"
PRESENTATION_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
TOOLS = ("soffice", "libreoffice", "pdftoppm", "pdftotext", "pdfinfo", "pdfimages", "pdffonts", "fc-list")


@lru_cache(maxsize=None)
def optional(name):
    try:
        return importlib.import_module(name)
    except (ImportError, OSError):
        return None


def executable(name):
    found = shutil.which(name)
    if found:
        return found
    # A Poppler installation may expose only some of its tools through PATH.
    if name in {"pdfinfo", "pdftoppm", "pdftotext", "pdfimages", "pdffonts", "fc-list"}:
        for neighbor in ("pdftotext", "pdftoppm", "pdfinfo"):
            if location := shutil.which(neighbor):
                found = shutil.which(str(Path(location).resolve().with_name(name)))
                if found:
                    return found
    return None


def run_tool(name, *args, timeout=60):
    tool = executable(name)
    if not tool:
        raise OSError(f"{name} is unavailable")
    with tempfile.TemporaryDirectory(prefix="paper-ppt-tool-") as cache:
        try:
            result = subprocess.run(
                [tool, *args], capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout, env={**os.environ, "XDG_CACHE_HOME": cache},
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise OSError(f"{name} exceeded the {timeout}s time limit") from exc
    if result.returncode:
        raise OSError(f"{name} exited {result.returncode}: {(result.stderr or result.stdout).strip()[:600]}")
    return result.stdout


def read_json(path: Path) -> dict:
    def reject_dups(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError(f"Duplicate JSON key: {key}")
            out[key] = value
        return out

    def reject_constant(value):
        raise ValueError(f"Invalid JSON number: {value}")

    def finite_float(value):
        converted = float(value)
        if not math.isfinite(converted):
            raise ValueError(f"JSON number out of range: {value}")
        return converted

    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=reject_dups,
                      parse_constant=reject_constant, parse_float=finite_float)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        os.replace(filename, path)
    finally:
        Path(filename).unlink(missing_ok=True)


def input_file(directory, name):
    """Resolve an existing input or artifact without escaping its root."""
    if not isinstance(name, str) or not name.strip() or Path(name).is_absolute() or ".." in Path(name).parts:
        return None
    path = directory / name
    try:
        return path if path.resolve().is_relative_to(directory.resolve()) and path.is_file() else None
    except (OSError, RuntimeError, ValueError):
        return None


def norm_space(text):
    return " ".join(unicodedata.normalize("NFKC", str(text)).replace("\u00ad", "").split())


def number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def discover_inputs(input_dir: Path) -> dict:
    info = {"input_dir": str(input_dir), "case": None, "case_error": None, "task_md": None, "files": []}
    try:
        info["case"] = read_json(input_dir / "case.json")
    except (OSError, ValueError) as exc:
        info["case_error"] = f"Missing or invalid case.json: {exc}"
    task = input_dir / "task.md"
    if task.is_file():
        info["task_md"] = task.read_text(encoding="utf-8", errors="replace")
    for path in sorted(input_dir.rglob("*")):
        rel = path.relative_to(input_dir).as_posix()
        if input_file(input_dir, rel):
            info["files"].append({"path": rel, "size": path.stat().st_size, "ext": path.suffix.lower()})
    return info


def extract_paper_inventory(input_dir, media_dir=None):
    from paper_sources import extract_paper_inventory as extract
    return extract(input_dir, media_dir)


def installed_fonts():
    output = run_tool("fc-list", ":", "family", timeout=15)
    return sorted({family.strip() for line in output.splitlines() for family in line.split(",") if family.strip()})


def probe_environment() -> dict:
    try:
        fonts = installed_fonts()
    except OSError:
        fonts = []
    cjk_candidates = ("Noto Sans CJK SC", "Source Han Sans SC", "PingFang SC", "Microsoft YaHei", "WenQuanYi Zen Hei")
    cjk = [f for f in cjk_candidates if f in fonts]
    latin = next((f for f in ("Arial", "Liberation Sans", "DejaVu Sans") if f in fonts), "Arial")
    return {
        "python": sys.version.split()[0],
        "commands": {name: bool(executable(name)) for name in TOOLS},
        "python_modules": {name: optional(name) is not None for name in ("pptx", "PIL", "pypdf")},
        "cjk_fonts": cjk,
        "recommended_latin_font": latin,
        "recommended_cjk_font": cjk[0] if cjk else "Noto Sans CJK SC",
    }


def case_sections(case):
    case = case or {}
    return [case, *(case[key] for key in ("constraints", "requirements", "presentation", "presentation_constraints", "inputs")
                    if isinstance(case.get(key), dict))]


def case_template(case):
    for section in case_sections(case):
        for key in ("template_file", "template_path", "template_pptx", "template"):
            value = section.get(key)
            if isinstance(value, dict):
                value = value.get("path", value.get("file"))
            if isinstance(value, str) and value.strip():
                return value
    return None


def template_selection(case, plan, available):
    required = case_template(case)
    requested = plan.get("template_file")
    issues = []
    if required and requested is not None and requested != required:
        issues.append({"code": "template_request_mismatch", "expected": required, "actual": requested})
    if required or requested is not None:
        return required or requested, issues
    if len(available) == 1:
        return available[0], issues
    if len(available) > 1:
        issues.append({"code": "template_fallback", "message": "Multiple templates are available and no template was selected."})
    return None, issues


def validate_case_constraints(case, declaration, slides, actual_count):
    """Compare case values to separately supplied plan or completed-deck observations."""
    checks = {
        "slide_count": ("slide_count", "required_slide_count", "exact_slides"),
        "min_slide_count": ("min_slide_count", "min_slides"),
        "max_slide_count": ("max_slide_count", "max_slides"),
        "duration_min": ("duration_min", "duration_minutes", "max_duration_min"),
        "audience": ("audience", "target_audience"),
    }
    issues = []
    seen = set()
    for section in case_sections(case):
        for field, aliases in checks.items():
            for key in aliases:
                if key not in section:
                    continue
                expected = section[key]
                marker = field, repr(expected)
                if marker in seen:
                    continue
                seen.add(marker)
                code = f"{field}_mismatch"
                actual = actual_count
                if field == "audience":
                    actual = declaration.get("audience")
                    valid = isinstance(expected, str) and bool(expected.strip())
                    matches = isinstance(actual, str) and norm_space(expected).casefold() == norm_space(actual).casefold()
                elif field == "duration_min":
                    valid = number(expected) and expected > 0
                    declared = declaration.get("duration_min")
                    seconds = [slide.get("duration_seconds") for slide in slides]
                    has_budget = bool(seconds) and all(number(value) and value > 0 for value in seconds)
                    actual = {"duration_min": declared, "allocated_seconds": sum(seconds) if has_budget else None}
                    matches = (valid and (declared is None or (number(declared) and declared == expected))
                               and has_budget and sum(seconds) <= expected * 60 + 1e-6)
                    code = "duration_budget_exceeded" if valid and has_budget and sum(seconds) > expected * 60 + 1e-6 else code
                else:
                    valid = type(expected) is int and expected > 0
                    matches = valid and actual is not None and {
                        "slide_count": lambda: actual == expected,
                        "min_slide_count": lambda: actual >= expected,
                        "max_slide_count": lambda: actual <= expected,
                    }[field]()
                if not valid or not matches:
                    issues.append({"code": code if valid else "invalid_case_constraint",
                                   "field": key, "expected": expected, "actual": actual})
    return issues


def case_duration(case):
    for section in case_sections(case):
        for key in ("duration_min", "duration_minutes", "max_duration_min"):
            if key in section:
                return section[key]
    return None


def load_template(pptx, path):
    """Open PPTX masters or convert only POTX's main content type in a temporary copy."""
    if path.suffix.lower() == ".pptx":
        return pptx.Presentation(path)
    if path.suffix.lower() != ".potx":
        raise ValueError("expected a .pptx or .potx template")
    with tempfile.TemporaryDirectory(prefix="paper-potx-") as tmp:
        patched = Path(tmp) / "template.pptx"
        with zipfile.ZipFile(path) as original, zipfile.ZipFile(patched, "w", zipfile.ZIP_DEFLATED) as archive:
            content = ET.fromstring(original.read("[Content_Types].xml"))
            main = next((item for item in content if item.get("PartName") == "/ppt/presentation.xml"), None)
            if main is None or main.get("ContentType") not in {TEMPLATE_TYPE, PRESENTATION_TYPE}:
                raise ValueError("POTX lacks a recognized presentation main part")
            main.set("ContentType", PRESENTATION_TYPE)
            for item in original.infolist():
                data = ET.tostring(content, encoding="utf-8") if item.filename == "[Content_Types].xml" else original.read(item)
                archive.writestr(item.filename, data)
        return pptx.Presentation(patched)


def inspect_template(path):
    from pptx_structure import inspect_template_package
    return inspect_template_package(path)


def patch_run_cjk_font(run, latin_font, cjk_font):
    from pptx.oxml.ns import qn
    from pptx.oxml.xmlchemy import OxmlElement

    run.font.name = latin_font
    properties = run._r.get_or_add_rPr()
    ea = properties.find(qn("a:ea"))
    if ea is None:
        ea = OxmlElement("a:ea")
        properties.insert(properties.index(properties.find(qn("a:latin"))) + 1, ea)
    ea.set("typeface", cjk_font)


def table_data(value):
    if not isinstance(value, dict):
        raise ValueError("table must be an object with headers and rows")
    rows = value.get("rows")
    headers = value.get("headers")
    if not isinstance(rows, list) or (headers is not None and not isinstance(headers, list)):
        raise ValueError("table rows and optional headers must be arrays")
    all_rows = ([headers] if headers is not None else []) + rows
    if (not all_rows or not isinstance(all_rows[0], list) or not all_rows[0]
            or any(not isinstance(row, list) or len(row) != len(all_rows[0]) for row in all_rows)
            or any(isinstance(cell, (dict, list)) for row in all_rows for cell in row)):
        raise ValueError("table must contain rectangular rows of scalar cells")
    return [[str(cell) if cell is not None else "" for cell in row] for row in all_rows]


def add_picture_fit(slide, img_path, left_in, top_in, max_w_in, max_h_in):
    from pptx.parts.image import Image
    from pptx.util import Inches

    width, height = Image.from_file(str(img_path)).size
    w = min(max_w_in, max_h_in * width / height)
    h = w * height / width
    x = left_in + (max_w_in - w) / 2
    y = top_in + (max_h_in - h) / 2
    slide.shapes.add_picture(str(img_path), Inches(x), Inches(y), width=Inches(w), height=Inches(h))
    return {"left_in": round(x, 3), "top_in": round(y, 3), "width_in": round(w, 3),
            "height_in": round(h, 3), "aspect": width / height, "pixels": [width, height]}


def png_size(path):
    try:
        with path.open("rb") as stream:
            header = stream.read(24)
        if header[:16] == b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" and len(header) == 24:
            return struct.unpack(">II", header[16:])
    except OSError:
        pass
    return None


def rasterize(pdf, prefix, dpi=150):
    run_tool("pdftoppm", "-png", "-r", str(dpi), str(pdf.resolve()), str(prefix), timeout=120)
    return sorted(prefix.parent.glob(f"{prefix.name}-*.png"), key=lambda path: int(path.stem.rsplit("-", 1)[1]))


def render_pptx(pptx_path, out_dir):
    """Publish only artifacts generated by this conversion, using an isolated office profile."""
    report = {"pptx": str(pptx_path), "pdf": None, "pngs": [], "renderer_available": False, "errors": []}
    renderer = next((name for name in ("soffice", "libreoffice") if executable(name)), None)
    if not renderer:
        report["errors"].append("LibreOffice (soffice) is unavailable")
        return report
    report.update(renderer_available=True, renderer=renderer, dpi=150)
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".paper-render-", dir=out_dir) as tmp:
        directory = Path(tmp).resolve()
        try:
            report["renderer_version"] = run_tool(renderer, "--version", timeout=15).strip()
            run_tool(renderer, f"-env:UserInstallation={(directory / 'profile').as_uri()}", "--headless",
                     "--convert-to", "pdf", "--outdir", str(directory), str(pptx_path.resolve()), timeout=120)
            pdf = directory / f"{pptx_path.stem}.pdf"
            with pdf.open("rb") as stream:
                if stream.read(5) != b"%PDF-":
                    raise ValueError("LibreOffice output has an invalid PDF header")
            report["pdf"] = str(out_dir / pdf.name)
            os.replace(pdf, out_dir / pdf.name)
            pngs = rasterize(out_dir / pdf.name, directory / f"{pptx_path.stem}_slide", report["dpi"])
            if not pngs or not all(png_size(png) for png in pngs):
                raise ValueError("pdftoppm did not produce valid PNG pages")
            for png in pngs:
                os.replace(png, out_dir / png.name)
                report["pngs"].append(str(out_dir / png.name))
        except (OSError, ValueError) as exc:
            report["errors"].append(str(exc))
    return report


def inspect_pptx_slides(pptx_path):
    from pptx_structure import inspect_presentation
    return inspect_presentation(pptx_path)["slides"]


JSON_TYPES = {
    "string": lambda v: isinstance(v, str), "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list), "boolean": lambda v: type(v) is bool,
    "integer": lambda v: type(v) is int, "number": number, "null": lambda v: v is None,
}
ALIASES = {"str": "string", "dict": "object", "list": "array", "int": "integer",
           "float": "number", "bool": "boolean"}
SCHEMA_KEYS = {"type", "properties", "required", "items", "prefixItems", "enum", "const", "$ref",
               "anyOf", "oneOf", "allOf", "additionalProperties", "required_fields", "fields",
               "minItems", "maxItems", "minLength", "minimum", "maximum", "$defs", "definitions",
               "$schema", "title", "description", "required_files", "files", "artifacts",
               "pattern", "maxLength", "uniqueItems"}


def validate_output_contract(result: dict, case: dict | None, result_dir: Path | None = None) -> list[dict]:
    if case is None:
        return []
    issues = []

    def report(code, field, **detail):
        issues.append({"code": code, "field": field, **detail})

    case_id = case.get("case_id")
    if not case_id or type(result.get("case_id")) is not type(case_id) or result["case_id"] != case_id:
        report("case_id_mismatch", "case_id", expected=case_id)
    contract = case.get("output_contract")
    if contract is None:
        return issues
    if result.get("output_contract") != contract:
        report("output_contract_mutated", "output_contract")

    def joined(path, key):
        return f"{path}.{key}" if path else key

    def require(data, names, path):
        for key in names:
            if not isinstance(key, str):
                continue
            value = data
            parts = [key] if key in data else key.split(".")
            for part in parts:
                if not isinstance(value, dict) or part not in value:
                    report("missing_contract_field", joined(path, key))
                    break
                value = value[part]

    def check(value, rule, path, root, depth=0):
        if depth > 100:
            report("invalid_contract_schema", path, message="Contract nesting exceeded 100")
            return
        if isinstance(rule, str):
            type_name = ALIASES.get(rule, rule)
            if type_name in JSON_TYPES and not JSON_TYPES[type_name](value):
                report("contract_type_mismatch", path, expected=type_name, actual=type(value).__name__)
            return
        if rule is False:
            report("contract_value_mismatch", path)
            return
        if isinstance(rule, list):
            if isinstance(value, dict) and all(isinstance(item, str) for item in rule):
                require(value, rule, path)
            elif isinstance(value, list) and len(rule) == 1:
                for i, item in enumerate(value):
                    check(item, rule[0], f"{path}[{i}]", root, depth + 1)
            elif rule:
                report("contract_type_mismatch", path, expected="array", actual=type(value).__name__)
            return
        if not isinstance(rule, dict):
            return
        reference = rule.get("$ref")
        if reference:
            try:
                if reference == "#":
                    target = root
                elif reference.startswith("#/"):
                    target = root
                    for key in reference[2:].split("/"):
                        target = target[key.replace("~1", "/").replace("~0", "~")]
                else:
                    raise KeyError(reference)
                check(value, target, path, root, depth + 1)
            except (AttributeError, KeyError, TypeError):
                report("invalid_contract_schema", path, reference=reference)
        declared = rule.get("type")
        types = declared if isinstance(declared, list) else [declared]
        if declared is not None:
            types = [ALIASES.get(t, t) for t in types if isinstance(t, str)]
            if not any(t in JSON_TYPES and JSON_TYPES[t](value) for t in types):
                report("contract_type_mismatch", path, expected=declared, actual=type(value).__name__)
                return
        for mode in ("allOf", "anyOf", "oneOf"):
            branches = rule.get(mode)
            if not isinstance(branches, list):
                continue
            matched = 0
            for branch in branches:
                before = len(issues)
                check(value, branch, path, root, depth + 1)
                matched += len(issues) == before
                if mode != "allOf":
                    del issues[before:]
            if (mode == "anyOf" and not matched) or (mode == "oneOf" and matched != 1):
                report("contract_value_mismatch", path, constraint=mode)
        if ("const" in rule and value != rule["const"]) or ("enum" in rule and value not in rule["enum"]):
            report("contract_value_mismatch", path, constraint="const/enum")
        properties = rule.get("properties")
        field_map = rule.get("fields")
        shorthand = {k: v for k, v in rule.items() if k not in SCHEMA_KEYS}
        for typed_fields in (field_map, rule.get("required_fields")):
            if isinstance(typed_fields, dict):
                shorthand.update(typed_fields)
            elif isinstance(typed_fields, list):
                for field in typed_fields:
                    if isinstance(field, dict) and isinstance(field.get("name"), str):
                        shorthand[field["name"]] = {k: v for k, v in field.items() if k != "name"}
        if isinstance(value, dict):
            for names in (rule.get("required"), rule.get("required_fields"), field_map if isinstance(field_map, list) else None):
                if isinstance(names, list):
                    require(value, names, path)
            require(value, [k for k, v in shorthand.items() if not isinstance(v, dict) or v.get("required") is not False], path)
            properties = {**shorthand, **(properties if isinstance(properties, dict) else {})}
            for key, item in value.items():
                if key in properties:
                    check(item, properties[key], joined(path, key), root, depth + 1)
                elif rule.get("additionalProperties") is False:
                    report("unexpected_contract_field", joined(path, key))
                elif isinstance(rule.get("additionalProperties"), dict):
                    check(item, rule["additionalProperties"], joined(path, key), root, depth + 1)
        elif declared is None and (properties is not None or shorthand or isinstance(rule.get("required"), list)):
            report("contract_type_mismatch", path, expected="object", actual=type(value).__name__)
        if isinstance(value, list):
            prefix = rule.get("prefixItems") or []
            for i, item in enumerate(value):
                child = prefix[i] if i < len(prefix) else rule.get("items")
                check(item, child, f"{path}[{i}]", root, depth + 1)
            for key, op in (("minItems", lambda limit: len(value) < limit), ("maxItems", lambda limit: len(value) > limit)):
                if key in rule and op(rule[key]):
                    report("contract_value_mismatch", path, constraint=key)
            if rule.get("uniqueItems") and len({json.dumps(item, sort_keys=True) for item in value}) != len(value):
                report("contract_value_mismatch", path, constraint="uniqueItems")
        if isinstance(value, str):
            for key, op in (("minLength", lambda n: len(value) < n), ("maxLength", lambda n: len(value) > n),
                            ("pattern", lambda pattern: re.search(pattern, value) is None)):
                if key in rule and op(rule[key]):
                    report("contract_value_mismatch", path, constraint=key)
        if number(value):
            if ("minimum" in rule and value < rule["minimum"]) or ("maximum" in rule and value > rule["maximum"]):
                report("contract_value_mismatch", path, constraint="minimum/maximum")

    try:
        schema = contract
        if isinstance(contract, dict):
            schema = contract.get("schema", contract.get("json_schema", contract))
            if schema is not contract:
                outer = {k: contract[k] for k in ("required_fields", "required", "fields") if k in contract}
                check(result, outer, "", outer)
        check(result, schema, "", schema)
        if result_dir:
            for layer in (contract,) if schema is contract else (contract, schema):
                if not isinstance(layer, dict):
                    continue
                for key in ("required_files", "files", "artifacts"):
                    for item in layer.get(key, []) if isinstance(layer.get(key), list) else []:
                        rel = item if isinstance(item, str) else item.get("path") if isinstance(item, dict) and item.get("required", True) else None
                        if rel is not None and input_file(result_dir, rel) is None:
                            report("missing_contract_file", key, file=rel)
    except (TypeError, ValueError, re.error) as exc:
        report("invalid_contract_schema", "output_contract", message=str(exc))
    return issues
