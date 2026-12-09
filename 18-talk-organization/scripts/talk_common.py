"""Shared input, evidence, and contract helpers. No Office dependencies at import time."""

from __future__ import annotations

from decimal import Decimal
import importlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata

AUDIENCE_PROFILES = {
    "lab_meeting": "methods, bottlenecks, and next steps",
    "thesis_defense": "novelty, rigor, ablations, and limitations",
    "grant_review": "significance, feasibility, milestones, and risk mitigation",
    "conference_talk": "core problem, key insight, and headline evidence",
    "peer_seminar": "methodology trade-offs and reproducibility",
}
CONSTRAINT_KEYS = {
    "duration_min": ("duration_min", "duration_minutes", "max_duration_min"),
    "max_slides": ("max_slides", "max_slide_count"),
    "audience": ("audience", "target_audience"),
    "report_goal": ("report_goal", "goal"),
}
HOUSEKEEPING = {"case.json", "task.md", "talk_plan.json", "example_result.json", "result.json"}
OVERCLAIM = re.compile(
    r"\b(?:proves?|conclusively|always|universal(?:ly)?|completely solves|guarantees?|100% general)\b"
    r"|彻底解决|普遍适用|绝对证明", re.I
)
DIVIDER_TITLE = "Q&A / Backup"


def optional_module(name: str):
    try:
        return importlib.import_module(name)
    except (ImportError, OSError):
        return None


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

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=reject_dups,
                      parse_constant=reject_constant)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        temporary.write_text(payload, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def norm_space(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


def number(value) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def as_minutes(value) -> Decimal:
    if not number(value):
        raise ValueError("Expected a finite number of minutes")
    return Decimal(str(value))


def scoped_path(root: Path, name: str, *, absolute: bool = False) -> Path:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Expected a file path")
    raw = Path(name)
    if (raw.is_absolute() and not absolute) or ".." in raw.parts:
        raise ValueError(f"Path outside allowed scope: {name}")
    path = (root / raw).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Path outside allowed scope: {name}")
    return path


def case_sections(case: dict):
    yield case
    for key in ("constraints", "talk_constraints", "requirements", "presentation", "inputs"):
        section = case.get(key)
        if isinstance(section, dict):
            yield section


def case_asset(case: dict, *keys: str) -> str | None:
    for section in case_sections(case):
        for key in keys:
            if key in section:
                value = section[key]
                if isinstance(value, dict):
                    value = value.get("path") or value.get("file")
                if isinstance(value, str) and value.strip():
                    return value
    return None


def frozen_constraints(case: dict) -> tuple[dict, list[dict]]:
    constraints = {}
    issues = []
    for field, aliases in CONSTRAINT_KEYS.items():
        values = [section[key] for section in case_sections(case) for key in aliases if key in section]
        if field == "duration_min":
            valid = lambda value: number(value) and value > 0
        elif field == "max_slides":
            valid = lambda value: type(value) is int and value > 0
        else:
            valid = lambda value: isinstance(value, str) and bool(value.strip())
        if not values or not all(valid(value) and value == values[0] for value in values):
            issues.append({"code": "case_constraint_invalid", "field": field})
        else:
            constraints[field] = values[0]
    return constraints, issues


def discover_inputs(input_dir: Path) -> dict:
    info = {"case": None, "case_error": None, "task_md": None, "files": []}
    try:
        info["case"] = read_json(input_dir / "case.json")
    except (OSError, ValueError) as exc:
        info["case_error"] = f"Could not read case.json: {exc}"
    task = input_dir / "task.md"
    if task.is_file():
        info["task_md"] = task.read_text(encoding="utf-8", errors="replace")
    for path in sorted(input_dir.rglob("*")):
        if path.is_file() and not path.is_symlink():
            info["files"].append({"path": path.relative_to(input_dir).as_posix(),
                                  "size": path.stat().st_size})
    return info


def pdf_text_pages(path: Path) -> tuple[list[str], str]:
    failures = []
    extracted = None
    pdf = optional_module("pypdf")
    if pdf:
        try:
            extracted = [page.extract_text() or "" for page in pdf.PdfReader(path).pages]
            if extracted and all(page.strip() for page in extracted):
                return extracted, "pypdf"
        except Exception as exc:  # encrypted, malformed, or unsupported PDFs
            failures.append(str(exc))
    executable = shutil.which("pdftotext")
    if executable:
        try:
            result = subprocess.run([executable, "-enc", "UTF-8", "-layout", str(path.resolve()), "-"],
                                    capture_output=True, timeout=45, check=True)
            pages = result.stdout.decode("utf-8").split("\f")
            if pages[-1] == "":
                pages.pop()
            if extracted and len(extracted) == len(pages) and any(
                pypdf.strip() and not poppler.strip() for pypdf, poppler in zip(extracted, pages)
            ):
                return [poppler if poppler.strip() else pypdf for pypdf, poppler in zip(extracted, pages)], \
                    "pdftotext + pypdf"
            if pages:
                return pages, "pdftotext"
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            failures.append(str(exc))
    if extracted:
        return extracted, "pypdf"
    raise ValueError("PDF text unavailable: " + ("; ".join(failures) or "install pypdf or pdftotext"))


def read_source(input_dir: Path, name: str) -> tuple[list[str], str]:
    path = scoped_path(input_dir, name)
    if path.name in HOUSEKEEPING:
        raise ValueError("Task, plan, and result files cannot be cited as research material")
    if path.suffix.lower() == ".pdf":
        return pdf_text_pages(path)
    if path.suffix.lower() in {".md", ".txt", ".json", ".csv", ".tsv", ".tex"}:
        return [path.read_text(encoding="utf-8")], "text"
    raise ValueError(f"Unsupported evidence format: {path.suffix}")


def probe_environment() -> dict:
    commands = {cmd: bool(shutil.which(cmd)) for cmd in
                ("soffice", "libreoffice", "pdftoppm", "pdftotext", "fc-list")}
    modules = {name: optional_module(name) is not None for name in ("pptx", "PIL.Image", "pypdf")}
    return {"python": sys.version.split()[0], "commands": commands, "python_modules": modules}


def validate_output_contract(result: dict, case: dict, result_dir: Path | None = None) -> list[dict]:
    issues = []
    identity = case.get("case_id")
    if not isinstance(identity, str) or not identity.strip():
        issues.append({"code": "case_id_invalid"})
    elif result.get("case_id") != identity:
        issues.append({"code": "case_id_mismatch", "expected": identity})
    if "output_contract" not in case:
        return issues
    contract = case["output_contract"]
    if not isinstance(contract, (list, dict)):
        issues.append({"code": "case_contract_invalid"})
        return issues
    if "output_contract" not in result or result["output_contract"] != contract:
        issues.append({"code": "output_contract_mutated"})

    def require(value, field, location):
        field = re.sub(r"\[(\d*|\*)\]", lambda m: "." + (m[1] or "*"), field)
        parts = field.removeprefix("$.").split(".")
        frontier = [(value, location)]
        for key in parts:
            following = []
            for current, prefix in frontier:
                if isinstance(current, dict) and key in current:
                    following.append((current[key], f"{prefix}.{key}"))
                elif isinstance(current, list) and key.isdecimal() and int(key) < len(current):
                    following.append((current[int(key)], f"{prefix}[{key}]"))
                elif isinstance(current, list) and key == "*" and current:
                    following.extend((item, f"{prefix}[{i}]") for i, item in enumerate(current))
                else:
                    issues.append({"code": "missing_contract_field", "field": f"{prefix}.{key}"})
            frontier = following

    def check_files(entries):
        if result_dir is None:
            return
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and not entry.get("required", True):
                continue
            name = entry.get("path") if isinstance(entry, dict) else entry
            try:
                path = scoped_path(result_dir, name)
                if not path.is_file() or not path.stat().st_size:
                    raise ValueError("missing or empty")
            except (OSError, ValueError):
                issues.append({"code": "missing_contract_file", "file": name})

    types = {"object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list),
             "string": lambda v: isinstance(v, str), "integer": lambda v: type(v) is int,
             "number": number, "boolean": lambda v: type(v) is bool, "null": lambda v: v is None}
    rule_keys = {
        "type", "required", "required_fields", "fields", "properties", "items", "schema", "json_schema",
        "required_files", "files", "artifacts", "enum", "const", "minItems", "maxItems", "minLength",
        "maxLength", "minimum", "maximum", "pattern", "additionalProperties", "oneOf", "anyOf", "allOf",
        "description", "title", "default", "examples", "$schema", "$ref", "$defs", "definitions", "$id",
    }

    def walk(rule, value, location, refs=(), schema_root=None):
        if isinstance(rule, str) and rule in types:
            rule = {"type": rule}
        if isinstance(rule, list):
            for field in rule:
                if isinstance(field, str):
                    require(value, field, location)
            return
        if not isinstance(rule, dict):
            return
        if schema_root is None:
            schema_root = contract
        ref = rule.get("$ref")
        if isinstance(ref, str):
            target = schema_root
            try:
                if not ref.startswith("#/") or (ref, location) in refs:
                    raise KeyError(ref)
                for token in ref[2:].split("/"):
                    target = target[token.replace("~1", "/").replace("~0", "~")]
                walk(target, value, location, (*refs, (ref, location)), schema_root)
            except (KeyError, TypeError):
                issues.append({"code": "unsupported_contract_ref", "field": location, "ref": ref})
        declared = rule.get("type", [])
        declared = [declared] if isinstance(declared, str) else declared
        if declared and not any(kind in types and types[kind](value) for kind in declared):
            issues.append({"code": "contract_type_mismatch", "field": location, "expected": declared})
            return
        for key in ("const", "enum"):
            if key in rule and (value != rule[key] if key == "const" else value not in rule[key]):
                issues.append({"code": "contract_value_mismatch", "field": location, "rule": key})
        for key, bound in (("minItems", len(value) if isinstance(value, list) else None),
                           ("maxItems", len(value) if isinstance(value, list) else None),
                           ("minLength", len(value) if isinstance(value, str) else None),
                           ("maxLength", len(value) if isinstance(value, str) else None),
                           ("minimum", value if number(value) else None),
                           ("maximum", value if number(value) else None)):
            if key in rule and bound is not None:
                below = key.startswith("min")
                if (below and bound < rule[key]) or (not below and bound > rule[key]):
                    issues.append({"code": "contract_value_mismatch", "field": location, "rule": key})
        if "pattern" in rule and isinstance(value, str) and not re.search(rule["pattern"], value):
            issues.append({"code": "contract_value_mismatch", "field": location, "rule": "pattern"})
        for key in ("required", "required_fields", "fields", "schema", "json_schema"):
            child = rule.get(key)
            root = child if key in {"schema", "json_schema"} and isinstance(child, dict) else schema_root
            walk(child, value, location, refs, root)
        for key in ("required_files", "files", "artifacts"):
            check_files(rule.get(key))
        if isinstance(value, list) and "items" in rule:
            for i, item in enumerate(value):
                walk(rule["items"], item, f"{location}[{i}]", refs, schema_root)
        properties = rule.get("properties", {})
        for key, child in properties.items():
            if isinstance(value, dict) and key in value:
                walk(child, value[key], f"{location}.{key}", refs, schema_root)
        fields = rule.keys() - rule_keys
        for key in sorted(fields):
            if not isinstance(value, dict) or key not in value:
                require(value, key, location)
            else:
                walk(rule[key], value[key], f"{location}.{key}", refs, schema_root)
        if isinstance(value, dict) and rule.get("additionalProperties") is False:
            for key in sorted(value.keys() - properties.keys() - fields):
                issues.append({"code": "unexpected_contract_field", "field": f"{location}.{key}"})
        for key in ("allOf", "anyOf", "oneOf"):
            if key not in rule:
                continue
            outcomes = []
            for branch in rule[key]:
                offset = len(issues)
                walk(branch, value, location, refs, schema_root)
                outcomes.append(issues[offset:])
                if key != "allOf":
                    del issues[offset:]
            matches = outcomes.count([])
            if (key == "anyOf" and not matches) or (key == "oneOf" and matches != 1):
                issues.append({"code": "contract_branches_mismatch", "field": location, "rule": key})

    walk(contract, result, "$")
    return issues
