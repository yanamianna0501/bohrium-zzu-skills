"""Shared probing, rendering, geometry, and contract helpers for sci-schematic-diagram."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import unicodedata
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)


def read_json(path: Path) -> dict:
    """Read a UTF-8 JSON object and reject duplicate keys at any depth."""
    def reject_dups(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"Duplicate JSON key: {k}")
            out[k] = v
        return out

    def reject_constant(value):
        raise ValueError(f"Invalid JSON number: {value}")

    text = path.read_text(encoding="utf-8")
    data = json.loads(text, object_pairs_hook=reject_dups, parse_constant=reject_constant)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def write_json(path: Path, data: object) -> None:
    """Atomically write formatted UTF-8 JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def norm_space(text: str) -> str:
    """Normalize NFKC and collapse whitespace for quote matching."""
    return " ".join(unicodedata.normalize("NFKC", str(text)).split())


def discover_inputs(input_dir: Path) -> dict:
    """Inspect case.json, task.md, and material files in input_dir."""
    info: dict = {
        "input_dir": str(input_dir),
        "case": None,
        "case_error": None,
        "task_md": None,
        "files": [],
    }
    if not input_dir.is_dir():
        info["case_error"] = f"Input directory missing: {input_dir}"
        return info

    case_path = input_dir / "case.json"
    if case_path.exists():
        try:
            info["case"] = read_json(case_path)
            if info["case"].get("case_id") in (None, ""):
                info["case_error"] = "case.json is missing a usable case_id"
        except Exception as exc:
            info["case_error"] = f"Invalid case.json: {exc}"
    else:
        info["case_error"] = "Missing case.json"

    task_path = input_dir / "task.md"
    if task_path.exists():
        info["task_md"] = task_path.read_text(encoding="utf-8", errors="replace")

    for p in sorted(input_dir.rglob("*")):
        if p.is_file():
            rel = p.relative_to(input_dir).as_posix()
            info["files"].append({"path": rel, "size": p.stat().st_size, "ext": p.suffix.lower()})
    return info


def confined_file(directory: Path, name: str) -> Path | None:
    """Resolve a declared relative file inside its own input or output directory."""
    candidate = Path(name)
    if candidate.is_absolute():
        return None
    try:
        target = (directory / candidate).resolve()
        return target if target.is_relative_to(directory.resolve()) and target.is_file() else None
    except (OSError, RuntimeError, ValueError):
        return None


def load_svg(path: Path) -> ET.Element:
    """Parse editable SVG and retain internal comments, PIs and named namespaces."""
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    document = ET.iterparse(path, events=("start-ns", "end"), parser=parser)
    for event, item in document:
        if event == "start-ns":
            prefix, uri = item
            if prefix and uri != SVG_NS:
                try:
                    ET.register_namespace(prefix, uri)
                except ValueError:
                    pass
    if document.root.tag != f"{{{SVG_NS}}}svg":
        raise ValueError("Root must be an SVG element in the SVG namespace")
    return document.root


def local_name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def visible_text(element: ET.Element) -> str:
    """Read SVG text and tspans, ignoring descriptions, comments and text metadata."""
    parts = [element.text or ""]
    for child in element:
        if local_name(child) in {"tspan", "textPath", "a"}:
            parts.append(visible_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def estimate_text_bbox(text: str, x: float, y: float, font_size: float, anchor: str = "start") -> tuple[float, float, float, float]:
    """Estimate (x0, y0, x1, y1) bounding box for an SVG <text> element (CJK-aware)."""
    width = 0.0
    for ch in text:
        if ord(ch) > 127:
            width += font_size * 0.98
        elif ch.isupper():
            width += font_size * 0.65
        else:
            width += font_size * 0.52
    width = max(width, font_size * 0.5)
    if anchor == "middle":
        x0 = x - width / 2.0
    elif anchor == "end":
        x0 = x - width
    else:
        x0 = x
    y0 = y - font_size * 0.85
    return (x0, y0, x0 + width, y + font_size * 0.25)


def boxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 1.0) -> bool:
    """Return True if two axis-aligned boxes overlap beyond pad tolerance."""
    return not (a[2] - pad <= b[0] or b[2] - pad <= a[0] or a[3] - pad <= b[1] or b[3] - pad <= a[1])


JSON_TYPES = {
    "string": lambda value: isinstance(value, str),
    "number": lambda value: type(value) in (int, float),
    "integer": lambda value: type(value) is int,
    "boolean": lambda value: type(value) is bool,
    "array": lambda value: isinstance(value, list),
    "object": lambda value: isinstance(value, dict),
    "null": lambda value: value is None,
}
FIELD_KEYS = ("required_fields", "fields")
FILE_KEYS = ("required_files", "files", "artifacts")
SCHEMA_KEYS = {
    "type", "required", "properties", "items", "prefixItems", "enum", "const",
    "allOf", "anyOf", "oneOf", "additionalProperties", "nullable", "$schema",
    "$id", "title", "description", "default", "examples", "format", "pattern",
    "minLength", "maxLength", "minItems", "maxItems", "uniqueItems", "minimum",
    "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "minProperties", "maxProperties", "readOnly", "writeOnly", "deprecated",
    "$ref", "$defs", "definitions", "$comment",
}


def _json_equal(left: object, right: object) -> bool:
    # Python considers True == 1 even inside lists or dictionaries.
    if type(left) is not type(right):
        return type(left) in (int, float) and type(right) in (int, float) and left == right
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_json_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    return left == right


def _named_fields(fields: object) -> dict:
    if isinstance(fields, dict):
        return fields
    named = {}
    if isinstance(fields, list):
        for entry in fields:
            if isinstance(entry, str):
                named[entry] = {}
            elif isinstance(entry, dict):
                name = entry.get("name", entry.get("field", entry.get("key")))
                if isinstance(name, str):
                    named[name] = {k: v for k, v in entry.items() if k not in {"name", "field", "key"}}
                else:
                    named.update(entry)
    return named


def _validate_schema(value: object, schema: object, path: str, issues: list[dict]) -> None:
    def add(code: str, message: str, field: str = path) -> None:
        issues.append({"code": code, "field": field, "message": message})

    def validate_fields(fields: dict, required: set[str]) -> None:
        for name in sorted(required - value.keys()):
            field = f"{path}.{name}" if path else name
            add("missing_contract_field", f"Missing declared contract field: {field}", field)
        for name, child in fields.items():
            if name in value:
                _validate_schema(value[name], child, f"{path}.{name}" if path else name, issues)

    if isinstance(schema, str):
        schema = {"type": schema} if schema in JSON_TYPES else {}
    if isinstance(schema, list):
        schema = ({"items": schema[0], "type": "array"}
                  if len(schema) == 1 and isinstance(schema[0], (dict, str)) and
                  (isinstance(schema[0], dict) or schema[0] in JSON_TYPES) else {"fields": schema})
    if schema is False:
        add("contract_schema_error", f"{path or 'result'} is forbidden by the contract")
    if not isinstance(schema, dict):
        return
    wrapped = schema.get("schema")
    if isinstance(wrapped, (dict, bool)):
        _validate_schema(value, wrapped, path, issues)
    field_map = {name: spec for name, spec in schema.items()
                 if name not in SCHEMA_KEYS | set(FIELD_KEYS + ("schema",))
                 and not (not path and name in FILE_KEYS)}
    types = schema.get("type", [])
    if not types:
        if field_map or set(schema) & {"properties", *FIELD_KEYS} or isinstance(schema.get("required"), list):
            types = ["object"]
        elif set(schema) & {"items", "prefixItems"}:
            types = ["array"]
    types = [types] if isinstance(types, str) else types
    known_types = [item for item in types if isinstance(item, str) and item in JSON_TYPES] if isinstance(types, list) else []
    if value is None and schema.get("nullable") is True:
        return
    if known_types and not any(JSON_TYPES[item](value) for item in known_types):
        add("contract_type_error", f"{path or 'result'} expected {' or '.join(known_types)}, got {type(value).__name__}")
        return
    enum = schema.get("enum")
    if isinstance(enum, list) and not any(_json_equal(value, candidate) for candidate in enum):
        add("contract_enum_error", f"{path or 'result'} must be one of {enum!r}")
    if "const" in schema and not _json_equal(value, schema["const"]):
        add("contract_enum_error", f"{path or 'result'} must equal {schema['const']!r}")

    for keyword in ("allOf", "anyOf", "oneOf"):
        branches = schema.get(keyword)
        if not isinstance(branches, list):
            continue
        matches = 0
        for branch in branches:
            branch_issues = []
            _validate_schema(value, branch, path, branch_issues)
            if keyword == "allOf":
                issues.extend(branch_issues)
            matches += not branch_issues
        if (keyword == "anyOf" and not matches) or (keyword == "oneOf" and matches != 1):
            add("contract_schema_error", f"{path or 'result'} does not satisfy {keyword}")

    if isinstance(value, dict):
        props = schema.get("properties")
        props = props if isinstance(props, dict) else {}
        fields = field_map
        required = {name for name, spec in fields.items() if not isinstance(spec, dict) or spec.get("required") is not False}
        for key in FIELD_KEYS + ("required",):
            declarations = _named_fields(schema.get(key))
            for name, spec in declarations.items():
                if not isinstance(spec, dict) or spec.get("required") is not False:
                    required.add(name)
                if spec or name not in fields:
                    fields[name] = spec
        validate_fields({**fields, **props}, required)
        if "additionalProperties" in schema:
            for name in value.keys() - props.keys() - fields.keys() - required:
                _validate_schema(value[name], schema["additionalProperties"], f"{path}.{name}" if path else name, issues)
    elif isinstance(value, list):
        prefixes = schema.get("prefixItems", schema.get("items"))
        for index, item in enumerate(value):
            child = prefixes[index] if isinstance(prefixes, list) and index < len(prefixes) else schema.get("items")
            if not isinstance(child, list):
                _validate_schema(item, child, f"{path}[{index}]", issues)


def validate_output_contract(result: dict, case: dict | None, result_dir: Path | None = None) -> list[dict]:
    """Check input identity, the original contract, nested result fields and declared files."""
    if case is None:
        return []
    issues = []
    case_id = case.get("case_id")
    if case_id is None or "case_id" not in result or not _json_equal(result["case_id"], case_id):
        issues.append({"code": "case_id_mismatch", "message": f"Expected input case_id {case_id!r}, got {result.get('case_id')!r}"})

    if "output_contract" not in case:
        return issues
    contract = case["output_contract"]
    if "output_contract" not in result or not _json_equal(result["output_contract"], contract):
        issues.append({"code": "output_contract_mutated", "message": "Preserve output_contract from case.json"})
    if isinstance(contract, list):
        _validate_schema(result, {"fields": contract}, "", issues)
    elif isinstance(contract, dict):
        _validate_schema(result, contract, "", issues)
        if result_dir is not None:
            required_files = set()
            for key in FILE_KEYS:
                for entry in contract.get(key, []) if isinstance(contract.get(key), list) else []:
                    if isinstance(entry, str):
                        required_files.add(entry)
                    elif isinstance(entry, dict) and entry.get("required", True) and isinstance(entry.get("path"), str):
                        required_files.add(entry["path"])
            for name in sorted(required_files):
                if not confined_file(result_dir, name):
                    issues.append({"code": "missing_contract_file", "file": name, "message": f"Missing or out-of-directory output file: {name}"})
    return issues
