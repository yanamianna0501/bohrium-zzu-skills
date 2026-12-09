"""Shared input, contract, and optional dependency helpers."""

from __future__ import annotations

from contextlib import contextmanager
from importlib import import_module
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata

from pptx_package import convert_template, inspect_pptx_slides

sys.dont_write_bytecode = True


def read_json(path: Path) -> dict:
    def reject_dups(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError(f"Duplicate JSON key: {key}")
            out[key] = value
        return out

    def reject_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=reject_dups,
                      parse_constant=reject_constant)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


@contextmanager
def staging_path(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ppt-stage-", dir=path.parent) as stage:
        tmp = Path(stage) / path.name
        yield tmp
        os.replace(tmp, path)


def write_json(path: Path, data: object) -> None:
    with staging_path(path) as tmp:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def norm_space(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(text)).split())


def safe_path(root: Path, name: str) -> Path:
    if not isinstance(name, str) or not name.strip() or Path(name).is_absolute():
        raise ValueError(f"Expected a relative file path: {name!r}")
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"File path escapes its root: {name!r}")
    return path


def discover_inputs(input_dir: Path) -> dict:
    info = {"input_dir": str(input_dir), "case": None, "case_error": None, "task_md": None, "files": []}
    cp = input_dir / "case.json"
    try:
        info["case"] = read_json(cp)
    except (OSError, ValueError) as exc:
        info["case_error"] = f"Invalid or missing case.json: {exc}"
    tp = input_dir / "task.md"
    if tp.is_file():
        info["task_md"] = tp.read_text(encoding="utf-8")
    for p in sorted(input_dir.rglob("*")):
        if p.is_file():
            info["files"].append({"path": p.relative_to(input_dir).as_posix(), "size": p.stat().st_size, "ext": p.suffix.lower()})
    return info


def optional_module(name):
    try:
        return import_module(name)
    except (ImportError, OSError):
        return None


def find_command(name):
    direct = shutil.which(name)
    if direct:
        return direct
    # Poppler/fontconfig binaries can be installed beside a PATH symlink.
    for example in ("pdftoppm", "pdftotext"):
        sibling = shutil.which(example)
        if sibling and (adjacent := Path(sibling).resolve().with_name(name)).is_file() and os.access(adjacent, os.X_OK):
            return str(adjacent)
    return None


def pdf_text_pages(path: Path) -> list[str]:
    failures = []
    reader = optional_module("pypdf")
    if reader is not None:
        try:
            with path.open("rb") as stream:
                pages = [page.extract_text() or "" for page in reader.PdfReader(stream).pages]
            if any(p.strip() for p in pages):
                return pages
        except Exception as exc:
            failures.append(f"pypdf: {exc}")
    if cmd := find_command("pdftotext"):
        try:
            run = subprocess.run([cmd, "-layout", "-enc", "UTF-8", str(path), "-"], capture_output=True,
                                 text=True, encoding="utf-8", timeout=45, check=True)
            pages = run.stdout.split("\f")
            if pages and not pages[-1].strip():
                pages.pop()
            if any(p.strip() for p in pages):
                return pages
        except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
            failures.append(f"pdftotext: {exc}")
    detail = "; ".join(failures) or "PDF text extraction requires pypdf or pdftotext and a readable text layer"
    raise ValueError(detail)


def read_source_pages(root, name):
    path = safe_path(root, name)
    if path.suffix.lower() == ".pdf":
        return pdf_text_pages(path)
    if path.suffix.lower() in {".md", ".txt", ".json", ".csv", ".tsv", ".tex"}:
        return [path.read_text(encoding="utf-8")]
    raise ValueError(f"Unsupported text evidence source: {name!r}")


def probe_environment() -> dict:
    cmds = {c: bool(find_command(c)) for c in (
        "soffice", "libreoffice", "pdftoppm", "pdftotext", "pdfinfo", "pdffonts", "fc-list")}
    mods = {m: optional_module(m) is not None for m in ("pptx", "PIL", "pypdf")}
    cjk_fonts = []
    if cmds["fc-list"]:
        try:
            res = subprocess.run([find_command("fc-list"), ":", "family"], capture_output=True,
                                 text=True, timeout=8, check=True)
            cjk_fonts = list(dict.fromkeys(
                f.strip() for ln in res.stdout.splitlines() for f in ln.split(",")
                if any(k in f.lower() for k in ("noto sans cjk", "source han", "wenquanyi", "yahei", "pingfang", "simhei"))
            ))[:12]
        except (OSError, subprocess.SubprocessError):
            pass
    return {
        "python": sys.version.split()[0], "commands": cmds, "python_modules": mods,
        "cjk_fonts": cjk_fonts, "recommended_latin_font": "Arial",
        "recommended_cjk_font": cjk_fonts[0] if cjk_fonts else "Noto Sans CJK SC",
    }


def open_deck(path=None):
    module = optional_module("pptx")
    if module is None:
        raise RuntimeError("python-pptx is required for build/edit; probe and audit can run without it.")
    if path is None:
        return module.Presentation()
    if not path.is_file():
        raise ValueError(f"Presentation or template is missing: {path}")
    if path.suffix.lower() == ".potx":
        with tempfile.TemporaryDirectory(prefix="potx-") as tmp:
            converted = Path(tmp) / "template.pptx"
            convert_template(path, converted)
            return module.Presentation(str(converted))
    return module.Presentation(str(path))


def patch_run_cjk_font(run, latin_font: str, cjk_font: str) -> None:
    from pptx.oxml.ns import qn
    from pptx.oxml.xmlchemy import OxmlElement

    run.font.name = latin_font
    rpr = run._r.get_or_add_rPr()
    ea = rpr.find(qn("a:ea"))
    if ea is None:
        ea = OxmlElement("a:ea")
        rpr.insert_element_before(ea, "a:cs", "a:sym", "a:hlinkClick", "a:hlinkMouseOver", "a:extLst")
    ea.set("typeface", cjk_font)


def add_picture_fit(slide, img_path: Path, left_in: float, top_in: float, max_w_in: float, max_h_in: float) -> dict:
    from pptx.parts.image import Image
    from pptx.util import Inches

    iw, ih = Image.from_file(str(img_path)).size
    aspect = iw / ih
    w = min(max_w_in, max_h_in * aspect)
    h = w / aspect
    x = left_in + (max_w_in - w) / 2
    y = top_in + (max_h_in - h) / 2
    slide.shapes.add_picture(str(img_path), Inches(x), Inches(y), width=Inches(w), height=Inches(h))
    return {"left_in": round(x, 2), "top_in": round(y, 2), "width_in": round(w, 2),
            "height_in": round(h, 2), "aspect": round(aspect, 3)}


JSON_TYPES = {
    "object": (dict,), "array": (list,), "string": (str,), "integer": (int,),
    "number": (int, float), "boolean": (bool,), "null": (type(None),),
}


def same_json(left, right):
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def has_field(value, field):
    parts = re.sub(r"\[(\d+|\*)\]", r".\1", field).split(".")

    def walk(current, remaining):
        if not remaining:
            return True
        key, *rest = remaining
        if isinstance(current, dict):
            joined = ".".join(remaining)
            return joined in current or (key in current and walk(current[key], rest))
        if isinstance(current, list):
            if key.isdecimal():
                idx = int(key)
                return idx < len(current) and walk(current[idx], rest)
            tail = rest if key in {"*", ""} else remaining
            return bool(current) and all(walk(item, tail) for item in current)
        return False

    return walk(value, parts)


def validate_output_contract(result: dict, case: dict | None, result_dir: Path | None = None) -> list[dict]:
    issues = []
    if case is None:
        return issues
    case_id = case.get("case_id")
    if type(case_id) not in (str, int) or (isinstance(case_id, str) and not case_id.strip()):
        issues.append({"code": "missing_case_id"})
    elif not same_json(result.get("case_id"), case_id):
        issues.append({"code": "case_id_mismatch", "expected": case_id})
    contract = case.get("output_contract")
    if contract is None:
        return issues
    if not same_json(result.get("output_contract"), contract):
        issues.append({"code": "output_contract_mutated"})

    def validate(value, spec, path=""):
        if isinstance(spec, list):
            required_fields(value, spec, path)
            return
        if not isinstance(spec, dict):
            return
        for key in ("required_fields", "required", "fields"):
            if isinstance(spec.get(key), list):
                required_fields(value, spec[key], path)
        if "schema" in spec:
            validate(value, spec["schema"], path)
        types = spec.get("type", [])
        types = [types] if isinstance(types, str) else types if isinstance(types, list) else []
        allowed = {t for kind in types if isinstance(kind, str) for t in JSON_TYPES.get(kind, ())}
        if allowed and type(value) not in allowed:
            issues.append({"code": "invalid_contract_type", "field": path or "$", "expected": types})
            return
        if ("const" in spec and not same_json(value, spec["const"])) or (
            isinstance(spec.get("enum"), list) and not any(same_json(value, item) for item in spec["enum"])
        ):
            issues.append({"code": "invalid_contract_value", "field": path or "$"})
        properties = spec.get("properties", {})
        field_specs = spec.get("fields")
        if isinstance(field_specs, dict):
            required_fields(value, list(field_specs), path)
            properties = {**(properties if isinstance(properties, dict) else {}), **field_specs}
        if isinstance(value, dict) and isinstance(properties, dict):
            for key, child in properties.items():
                if key in value:
                    validate(value[key], child, f"{path}.{key}" if path else key)
            if spec.get("additionalProperties") is False:
                for key in value.keys() - properties.keys():
                    issues.append({"code": "unexpected_contract_field", "field": f"{path}.{key}" if path else key})
        if isinstance(value, list):
            if isinstance(spec.get("items"), dict):
                for i, item in enumerate(value):
                    validate(item, spec["items"], f"{path}[{i}]")
            prefix = spec.get("prefixItems", [])
            if isinstance(prefix, list):
                for i, child in enumerate(prefix[:len(value)]):
                    validate(value[i], child, f"{path}[{i}]")
        for key, target, extent in (
            ("minItems", list, len), ("maxItems", list, len), ("minLength", str, len),
            ("maxLength", str, len), ("minProperties", dict, len), ("maxProperties", dict, len),
            ("minimum", (int, float), lambda x: x), ("maximum", (int, float), lambda x: x),
        ):
            limit = spec.get(key)
            if type(limit) in (int, float) and isinstance(value, target):
                length = extent(value)
                if (length < limit if key.startswith("min") else length > limit):
                    issues.append({"code": "invalid_contract_value", "field": path or "$", "constraint": key})
        if isinstance(value, str) and isinstance(spec.get("pattern"), str) and not re.search(spec["pattern"], value):
            issues.append({"code": "invalid_contract_value", "field": path or "$", "constraint": "pattern"})

    def required_fields(value, fields, path):
        for field in dict.fromkeys(f for f in fields if isinstance(f, str)):
            if not has_field(value, field):
                issues.append({"code": "missing_contract_field", "field": f"{path}.{field}" if path else field})

    validate(result, contract)
    if result_dir is not None and isinstance(contract, dict):
        for key in ("required_files", "files", "artifacts"):
            entries = contract.get(key, [])
            if not isinstance(entries, list):
                continue
            for item in entries:
                if isinstance(item, dict) and item.get("required", True) is False:
                    continue
                rel = item.get("path") if isinstance(item, dict) else item
                if not isinstance(rel, str):
                    continue
                try:
                    artifact = safe_path(result_dir, rel)
                    valid = artifact.is_file() and artifact.stat().st_size > 0
                except (OSError, ValueError):
                    valid = False
                if not valid:
                    issues.append({"code": "missing_contract_file", "file": rel})
    return issues
