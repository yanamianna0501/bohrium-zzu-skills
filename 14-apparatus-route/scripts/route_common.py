"""Shared SVG, input, and Harbor output contract helpers."""

from __future__ import annotations

import hashlib
import json
from math import isfinite
from pathlib import Path
import os
import re
from tempfile import NamedTemporaryFile
import unicodedata
import xml.etree.ElementTree as ET

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)

STREAM_STYLES = {
    "feed": {"stroke": "#1d4ed8", "dash": "", "marker": "url(#stream-feed)", "desc": "Material Feed"},
    "recycle": {"stroke": "#0f766e", "dash": "6,3", "marker": "url(#stream-recycle)", "desc": "Recycle / Feedback"},
    "waste": {"stroke": "#b91c1c", "dash": "4,3", "marker": "url(#stream-waste)", "desc": "Waste / Exhaust"},
    "energy": {"stroke": "#a04d08", "dash": "", "marker": "url(#stream-energy)", "desc": "Energy / Heat"},
    "signal": {"stroke": "#7c3aed", "dash": "2,3", "marker": "url(#stream-signal)", "desc": "Control / Signal"},
    "step": {"stroke": "#0f172a", "dash": "", "marker": "url(#stream-step)", "desc": "Sequential Step"},
    "branch": {"stroke": "#0369a1", "dash": "6,3", "marker": "url(#stream-branch)", "desc": "Parallel Branch"},
    "unknown": {"stroke": "#8b6010", "dash": "5,4", "marker": "url(#stream-unknown)", "desc": "Uncertain Flow (?)"},
    "unspecified": {"stroke": "#64748b", "dash": "2,4", "marker": "url(#stream-unspecified)", "desc": "Unspecified Stream"},
}


def read_json(path: Path) -> dict:
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys, parse_constant=reject_constant)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(value)
            stream.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def write_json(path: Path, data: object) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def norm_space(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(text)).split())


def confined_path(directory: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative.strip() or Path(relative).is_absolute():
        raise ValueError(f"Expected a relative path: {relative!r}")
    base = directory.resolve()
    path = (base / relative).resolve()
    if path == base or not path.is_relative_to(base):
        raise ValueError(f"Path is outside its directory: {relative!r}")
    return path


def discover_inputs(input_dir: Path) -> dict:
    info = {"input_dir": str(input_dir), "case": None, "case_error": None, "task_md": None, "files": []}
    try:
        info["case"] = read_json(input_dir / "case.json")
        if info["case"].get("case_id") is None or info["case"]["case_id"] == "":
            info["case_error"] = "case.json is missing case_id"
    except (OSError, ValueError) as exc:
        info["case_error"] = f"Cannot read case.json: {exc}"
    task = input_dir / "task.md"
    if task.is_file():
        info["task_md"] = task.read_text(encoding="utf-8", errors="replace")
    for path in sorted(input_dir.rglob("*")):
        if path.is_file() and path.resolve().is_relative_to(input_dir.resolve()):
            info["files"].append({"path": path.relative_to(input_dir).as_posix(), "size": path.stat().st_size})
    return info


def element(tag: str, attrs: dict | None = None, text: str | None = None) -> ET.Element:
    node = ET.Element(f"{{{SVG_NS}}}{tag}", {key: str(value) for key, value in (attrs or {}).items() if value is not None})
    node.text = text
    return node


def local_name(el: ET.Element) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def parse_svg(path: Path) -> ET.Element:
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    root = ET.parse(path, parser=parser).getroot()
    if local_name(root) != "svg":
        raise ValueError("Expected an SVG document")
    return root


def indexed_ids(root: ET.Element) -> dict[str, ET.Element]:
    index = {}
    for node in root.iter():
        eid = node.get("id")
        if eid:
            if eid in index:
                raise ValueError(f"Duplicate SVG id: {eid}")
            index[eid] = node
    return index


def estimate_text_bbox(text: str, x: float, y: float, fs: float, anchor: str = "start") -> tuple:
    w = max(fs * 0.5, sum(fs * (0.98 if ord(c) > 127 else 0.64 if c.isupper() else 0.52) for c in text))
    x0 = x - w / 2 if anchor == "middle" else (x - w if anchor == "end" else x)
    return x0, y - fs * 0.85, x0 + w, y + fs * 0.25


def boxes_overlap(a: tuple, b: tuple, pad: float = 1.0) -> bool:
    return not (a[2] - pad <= b[0] or b[2] - pad <= a[0] or a[3] - pad <= b[1] or b[3] - pad <= a[1])


def json_equal(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return type(left) in (int, float) and type(right) in (int, float) and left == right
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right))
    return left == right


JSON_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: type(v) is int,
    "number": lambda v: type(v) is int or (type(v) is float and isfinite(v)),
    "boolean": lambda v: type(v) is bool,
    "null": lambda v: v is None,
}
FIELD_KEYS = ("required_fields", "fields", "required_keys")
FILE_KEYS = ("required_files", "files", "artifacts")
SCHEMA_KEYS = set(FIELD_KEYS) | set("""
    type schema properties required items prefixItems additionalProperties nullable enum const
    allOf anyOf oneOf minItems maxItems minLength maxLength minimum maximum
    pattern uniqueItems minProperties maxProperties
    $id $schema $ref $defs definitions description title examples default format
""".split())


def _field_specs(fields: object) -> dict:
    if isinstance(fields, dict):
        return fields.copy()
    specs = {}
    if isinstance(fields, list):
        for field in fields:
            if isinstance(field, str):
                specs[field] = {}
            elif isinstance(field, dict):
                name = field.get("name") or field.get("field") or field.get("key")
                if name:
                    specs[name] = {k: v for k, v in field.items() if k not in ("name", "field", "key")}
                else:
                    specs.update(field)
    return specs


def _check_schema(value, schema, field, issues, definitions, depth=0):
    def add(code, **details):
        issues.append({"code": code, "field": field or "$", **details})

    def check(child, rule, name=field, output=issues):
        _check_schema(child, rule, name, output, definitions, depth + 1)

    if depth > 100:
        add("contract_schema_error", message="Schema nesting or reference cycle exceeds 100 levels")
        return
    if schema is False:
        add("contract_schema_error", message="Value forbidden by schema")
        return
    if isinstance(schema, str):
        schema = {"type": schema} if schema in JSON_TYPES else {}
    if isinstance(schema, list):
        array_item = len(schema) == 1 and (isinstance(schema[0], dict) or isinstance(schema[0], str) and schema[0] in JSON_TYPES)
        schema = {"items": schema[0]} if array_item else {"fields": schema}
    if not isinstance(schema, dict):
        return
    if "$ref" in schema:
        target = definitions
        ref = schema["$ref"]
        try:
            if not isinstance(ref, str) or (ref != "#" and not ref.startswith("#/")):
                raise KeyError(ref)
            for key in ref.split("/")[1:]:
                target = target[key.replace("~1", "/").replace("~0", "~")]
            check(value, target)
        except (KeyError, TypeError):
            add("contract_schema_error", message=f"Unsupported or unresolved schema reference {ref!r}")
    fields = {key: val for key, val in schema.items() if key not in SCHEMA_KEYS and (field or key not in FILE_KEYS)}
    required = {key for key, val in fields.items() if not isinstance(val, dict) or val.get("required") is not False}
    for key in (*FIELD_KEYS, "required"):
        for name, spec in _field_specs(schema.get(key)).items():
            if not isinstance(spec, dict) or spec.get("required") is not False:
                required.add(name)
            if spec or name not in fields:
                fields[name] = spec
    properties = schema.get("properties")
    if isinstance(properties, dict):
        fields.update(properties)
    inferred = "object" if fields or "properties" in schema else "array" if "items" in schema or "prefixItems" in schema else None
    types = schema.get("type", inferred)
    if value is None and schema.get("nullable") is True:
        return
    if types is not None:
        types = types if isinstance(types, list) else [types]
        if not types or any(not isinstance(t, str) or t not in JSON_TYPES for t in types):
            add("contract_schema_error", message=f"Unsupported type declaration {types!r}")
            return
        if not any(JSON_TYPES[t](value) for t in types):
            add("contract_type_error", expected=types, actual=type(value).__name__)
            return
    if "const" in schema and not json_equal(value, schema["const"]):
        add("contract_value_error", expected=schema["const"])
    if isinstance(schema.get("enum"), list) and not any(json_equal(value, option) for option in schema["enum"]):
        add("contract_value_error", expected=schema["enum"])
    if isinstance(schema.get("schema"), (dict, bool)):
        check(value, schema["schema"])
    for key in ("allOf", "anyOf", "oneOf"):
        if isinstance(schema.get(key), list):
            matches = 0
            for alternative in schema[key]:
                problems = []
                check(value, alternative, output=problems)
                matches += not problems
                if key == "allOf":
                    issues.extend(problems)
            if (key == "anyOf" and not matches) or (key == "oneOf" and matches != 1):
                add("contract_schema_error", message=f"Does not satisfy {key}")
    if isinstance(value, dict):
        for key in sorted(required - value.keys()):
            issues.append({"code": "missing_contract_field", "field": f"{field}.{key}" if field else key})
        for key, child in value.items():
            check(child, fields.get(key, schema.get("additionalProperties")), f"{field}.{key}" if field else key)
    elif isinstance(value, list):
        prefix = schema.get("prefixItems", [])
        items = schema.get("items")
        if isinstance(items, list):
            prefix, items = items, None
        for i, child in enumerate(value):
            check(child, prefix[i] if isinstance(prefix, list) and i < len(prefix) else items, f"{field}[{i}]")
        if schema.get("uniqueItems") is True and any(json_equal(child, other) for i, child in enumerate(value) for other in value[:i]):
            add("contract_value_error", message="Array items must be unique")
    if isinstance(value, str) and "pattern" in schema and re.search(schema["pattern"], value) is None:
        add("contract_value_error", message="String does not match the declared pattern")
    for low, high, actual in (
        ("minItems", "maxItems", len(value) if isinstance(value, list) else None),
        ("minProperties", "maxProperties", len(value) if isinstance(value, dict) else None),
        ("minLength", "maxLength", len(value) if isinstance(value, str) else None),
        ("minimum", "maximum", value if type(value) in (int, float) else None),
    ):
        if actual is not None and ((low in schema and actual < schema[low]) or (high in schema and actual > schema[high])):
            add("contract_value_error", actual=actual, minimum=schema.get(low), maximum=schema.get(high))


def validate_output_contract(result: dict, case: dict | None, result_dir: Path | None = None, *, pending_file: Path | None = None) -> list[dict]:
    issues = []
    if case is None:
        return issues
    if case.get("case_id") is None or not json_equal(result.get("case_id"), case["case_id"]):
        issues.append({"code": "case_id_mismatch", "expected": case.get("case_id")})
    if "output_contract" not in case:
        return issues
    contract = case["output_contract"]
    if "output_contract" not in result or not json_equal(result["output_contract"], contract):
        issues.append({"code": "output_contract_mutated"})
    if isinstance(contract, list):
        _check_schema(result, {"fields": contract}, "", issues, {})
    elif isinstance(contract, dict):
        definitions = contract["schema"] if isinstance(contract.get("schema"), dict) else contract
        try:
            _check_schema(result, contract, "", issues, definitions)
        except (TypeError, ValueError, re.error) as exc:
            issues.append({"code": "contract_schema_error", "message": str(exc)})
        if result_dir is not None:
            for key in FILE_KEYS:
                entries = contract.get(key, [])
                if isinstance(entries, dict):
                    entries = [{"path": name, **(detail if isinstance(detail, dict) else {})} for name, detail in entries.items()]
                for item in entries if isinstance(entries, list) else []:
                    rel = item if isinstance(item, str) else item.get("path") if isinstance(item, dict) and item.get("required", True) else None
                    if rel is not None:
                        try:
                            path = confined_path(result_dir, rel)
                            if path == pending_file or path.is_file():
                                continue
                        except (OSError, ValueError):
                            pass
                        issues.append({"code": "missing_contract_file", "file": rel})
    elif contract is not None:
        issues.append({"code": "contract_schema_error", "message": "Expected an output_contract object or list"})
    return issues


def viewbox(root: ET.Element) -> tuple:
    raw = root.get("viewBox")
    if raw:
        box = tuple(float(v) for v in re.split(r"[\s,]+", raw.strip()))
    else:
        box = (0.0, 0.0, float(root.get("width", "0").removesuffix("px")), float(root.get("height", "0").removesuffix("px")))
    if len(box) != 4 or not all(map(isfinite, box)) or min(box[2:]) <= 0:
        raise ValueError("SVG requires a positive, finite viewBox or pixel dimensions")
    return box
