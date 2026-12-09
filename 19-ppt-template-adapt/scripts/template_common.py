"""Shared, standard-library-first I/O, contract validation and tool probing."""

import hashlib
import importlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unicodedata


class InputError(ValueError):
    """An invalid input or unavailable capability with a user-facing explanation."""


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".writing-", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_hash(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def under(root, relative):
    root = Path(root).resolve()
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise InputError(f"expected a relative path inside {root}: {relative}")
    path = (root / candidate).resolve()
    if not path.is_relative_to(root):
        raise InputError(f"path escapes {root}: {relative}")
    return path


def optional(module):
    try:
        return importlib.import_module(module)
    except (ImportError, OSError):
        return None


TOOLS = {
    "soffice": ("soffice", "libreoffice"),
    "pdftoppm": ("pdftoppm",),
    "pdffonts": ("pdffonts",),
    "fc-list": ("fc-list",),
    "pdftotext": ("pdftotext",),
    "pdfinfo": ("pdfinfo",),
    "pdftocairo": ("pdftocairo",),
}
PACKAGES = {"python-pptx": "pptx", "Pillow": "PIL.Image", "pypdf": "pypdf"}


def executable(name):
    direct = next((path for alias in TOOLS[name] if (path := shutil.which(alias))), None)
    if direct or name in {"soffice", "pdftoppm", "pdftotext"}:
        return direct
    # Command shims sometimes expose Poppler without putting its sibling tools on PATH.
    for directory in os.get_exec_path():
        anchor = (shutil.which("pdftoppm", path=directory) or
                  shutil.which("pdftotext", path=directory))
        if anchor:
            siblings = str(Path(anchor).resolve().parent)
            for alias in TOOLS[name]:
                if path := shutil.which(alias, path=siblings):
                    return path
    return None


def run_tool(argv, timeout=45, env=None):
    try:
        completed = subprocess.run(argv, env=env, capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InputError(f"{Path(argv[0]).name}: {exc}") from exc
    if completed.returncode:
        detail = (completed.stderr or completed.stdout).strip()[-1200:]
        raise InputError(f"{Path(argv[0]).name} exited {completed.returncode}: {detail}")
    return completed.stdout


def environment(resources=None):
    candidates = [Path(resources)] if resources else [
        Path("environment/resources.yaml"), Path("/input/environment/resources.yaml"),
        Path("/app/environment/resources.yaml"),
        Path(__file__).resolve().parents[1] / "environment/resources.yaml",
    ]
    declaration = next((path for path in candidates if path.is_file()), None)
    resource_report = {"status": "missing"}
    if declaration:
        try:
            data = declaration.read_bytes()
            raw = data.decode("utf-8-sig")
            resource_report = {"status": "read", "file": str(declaration), "sha256": sha(data),
                               "mentioned_tools": [name for name in (*TOOLS, *PACKAGES)
                                                   if name.casefold() in raw.casefold()]}
        except (OSError, UnicodeError) as exc:
            resource_report = {"status": "unreadable", "detail": str(exc)}
    packages = {}
    for name, module in PACKAGES.items():
        version = None
        if optional(module) is not None:
            try:
                version = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                version = "unknown"
        packages[name] = {"available": version is not None, "version": version}
    tools = {}
    for name in TOOLS:
        path = executable(name)
        report = {"available": bool(path), "command": Path(path).name if path else None}
        if path:
            flag = "--version" if name in {"soffice", "fc-list"} else "-v"
            try:
                result = subprocess.run([path, flag], capture_output=True, text=True, encoding="utf-8",
                                        errors="replace", timeout=8, check=False)
                lines = (result.stdout or result.stderr).splitlines()
                report.update(version=lines[0] if lines else None, probe_exit=result.returncode)
            except (OSError, subprocess.TimeoutExpired) as exc:
                report.update(available=False, probe_error=str(exc))
        tools[name] = report
    return {"resources": resource_report, "packages": packages, "tools": tools}


def text_pages(path):
    path = Path(path)
    suffix = path.suffix.casefold()
    if suffix in {".md", ".txt", ".json"}:
        return [path.read_text(encoding="utf-8-sig")], "utf-8"
    if suffix != ".pdf":
        raise InputError(f"unsupported textual source: {path.name}")
    pdf = optional("pypdf")
    failures = []
    if pdf:
        try:
            pages = [page.extract_text() or "" for page in pdf.PdfReader(path).pages]
            if any(page.strip() for page in pages):
                return pages, "pypdf"
            failures.append("pypdf extracted no text")
        except Exception as exc:
            failures.append(f"pypdf: {exc}")
    binary = executable("pdftotext")
    if binary:
        try:
            content = run_tool([binary, "-layout", str(path), "-"])
            pages = content.split("\f")
            if pages[-1] == "":
                pages.pop()
            if any(page.strip() for page in pages):
                return pages, "pdftotext"
            failures.append("pdftotext extracted no text")
        except InputError as exc:
            failures.append(str(exc))
    raise InputError(f"PDF text unavailable for {path.name}: " +
                     ("; ".join(failures) or "install pypdf or pdftotext"))


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).replace("\u00ad", "").split()).casefold()


def pdf_pages(path):
    binary = executable("pdfinfo")
    if binary:
        try:
            info = run_tool([binary, str(path)])
            if match := re.search(r"^Pages:\s+(\d+)\s*$", info, re.MULTILINE):
                return int(match[1]), "pdfinfo"
        except InputError:
            pass
    pdf = optional("pypdf")
    if pdf:
        try:
            return len(pdf.PdfReader(path).pages), "pypdf"
        except pdf.errors.PyPdfError as exc:
            raise InputError(f"could not count PDF pages: {exc}") from exc
    raise InputError("PDF page count unavailable: install pdfinfo or pypdf")


def deck_constraints(case):
    aliases = {
        "exact_slides": ("slide_count", "required_slide_count", "exact_slides"),
        "max_slides": ("max_slides", "max_slide_count"),
        "min_slides": ("min_slides", "min_slide_count"),
        "duration_min": ("duration_min", "duration_minutes", "max_duration_min"),
        "audience": ("audience", "target_audience"),
    }
    sections = [case] + [case[key] for key in ("constraints", "requirements", "presentation")
                         if isinstance(case.get(key), dict)]
    constraints = {}
    for field, keys in aliases.items():
        for section in sections:
            match = next((section[key] for key in keys if key in section), None)
            if field.endswith("slides") and type(match) is int and match > 0:
                constraints[field] = match
                break
            if field == "duration_min" and type(match) in (int, float) and match > 0:
                constraints[field] = match
                break
            if field == "audience" and isinstance(match, str) and match.strip():
                constraints[field] = match
                break
    return constraints


JSON_TYPES = {"object": dict, "array": list, "string": str, "integer": int,
              "number": (int, float), "boolean": bool, "null": type(None)}
SCHEMA_KEYS = {"properties", "required", "type", "items", "enum", "const", "minItems",
               "maxItems", "minLength", "additionalProperties", "oneOf", "anyOf", "allOf",
               "required_fields", "required_files", "minimum", "maximum", "pattern", "title",
               "description", "schema", "json_schema", "$schema", "$id", "$ref", "$defs",
               "examples", "default"}


def update_run_status(result, status, reasons):
    current = result.get("run_status")
    if isinstance(current, dict):
        result["run_status"] = current | {"status": status, "reasons": reasons}
    else:
        result["run_status"] = status
    result["uncertainties"] = reasons


def result_fields(case, result):
    """Project onto the project's closed root schema, when a case declares one."""
    schema = case.get("output_contract")
    while isinstance(schema, dict):
        if schema.get("additionalProperties") is False:
            return {name: value for name, value in result.items() if name in schema.get("properties", {})}
        schema = schema.get("schema", schema.get("json_schema"))
    return result


def publish_result(case, path, result):
    payload = result_fields(case, result)
    if "adaptation" not in payload:
        write_json(Path(path).with_name("adaptation_manifest.json"),
                   {"case_id": result.get("case_id"), "adaptation": result["adaptation"]})
    write_json(path, payload)


def contract_errors(case, result, output):
    """Validate path lists, nested field maps and common JSON Schema constraints."""
    errors = []
    if not isinstance(result, dict) or not isinstance(case, dict):
        return ["case and result must be JSON objects"]
    if not isinstance(case.get("case_id"), str) or not case["case_id"].strip():
        errors.append("case.case_id is required")
    elif result.get("case_id") != case["case_id"]:
        errors.append("$.case_id does not match input")
    contract = case.get("output_contract")
    if contract is None:
        return errors
    if "output_contract" in result and result["output_contract"] != contract:
        errors.append("$.output_contract does not match input")

    def path_present(value, key, location, problems):
        fragments = re.sub(r"\[(\d*)\]", lambda match: "." + (match[1] or "*"), key)
        fragments = fragments.removeprefix("$.").lstrip(".").split(".")
        frontier = [(value, location)]
        for fragment in fragments:
            following = []
            for current, prefix in frontier:
                if fragment == "*" and isinstance(current, list) and current:
                    following.extend((item, f"{prefix}[{i}]") for i, item in enumerate(current))
                elif isinstance(current, list) and fragment.isdecimal() and int(fragment) < len(current):
                    following.append((current[int(fragment)], f"{prefix}[{fragment}]"))
                elif isinstance(current, dict) and fragment in current:
                    following.append((current[fragment], f"{prefix}.{fragment}"))
                else:
                    problems.append(f"{prefix}.{fragment} is required")
            frontier = following

    def validate(specification, value, location, problems):
        if isinstance(specification, list):
            for key in specification:
                if isinstance(key, str):
                    path_present(value, key, location, problems)
            return
        if not isinstance(specification, dict):
            if isinstance(specification, str) and specification in JSON_TYPES:
                validate({"type": specification}, value, location, problems)
            return
        union = specification.get("type", [])
        union = [union] if isinstance(union, str) else union
        allowed = tuple(JSON_TYPES[key] for key in union if key in JSON_TYPES)
        if allowed and not any(type(value) in (item if isinstance(item, tuple) else (item,))
                               for item in allowed):
            problems.append(f"{location} has the wrong JSON type (expected {union})")
            return
        for key, checker in (("const", lambda actual, expected: actual == expected),
                             ("enum", lambda actual, expected: actual in expected)):
            if key in specification and not checker(value, specification[key]):
                problems.append(f"{location} violates {key}")
        for operator in ("allOf", "anyOf", "oneOf"):
            if operator not in specification:
                continue
            branches = []
            for branch in specification[operator]:
                branch_errors = []
                validate(branch, value, location, branch_errors)
                branches.append(branch_errors)
            matches = sum(not branch for branch in branches)
            if operator == "allOf":
                problems.extend(error for branch in branches for error in branch)
            elif (operator == "anyOf" and matches == 0) or (operator == "oneOf" and matches != 1):
                problems.append(f"{location} violates {operator} ({matches} matching branches)")
                if matches == 0 and branches:
                    problems.extend(min(branches, key=len))
        for key in ("required", "required_fields"):
            fields = specification.get(key, [])
            if isinstance(fields, list):
                validate(fields, value, location, problems)
            elif isinstance(fields, dict):
                validate(fields, value, location, problems)
        properties = specification.get("properties", {})
        if isinstance(value, dict):
            for key, rule in properties.items():
                if key in value:
                    validate(rule, value[key], f"{location}.{key}", problems)
            if specification.get("additionalProperties") is False:
                problems.extend(f"{location}.{key} is an extra property" for key in value.keys() - properties.keys())
        if isinstance(value, list):
            for i, item in enumerate(value):
                validate(specification.get("items"), item, f"{location}[{i}]", problems)
        for key, condition in (
            ("minItems", isinstance(value, list) and len(value) < specification.get("minItems", 0)),
            ("maxItems", isinstance(value, list) and len(value) > specification.get("maxItems", float("inf"))),
            ("minLength", isinstance(value, str) and len(value) < specification.get("minLength", 0)),
            ("minimum", type(value) in (int, float) and value < specification.get("minimum", -float("inf"))),
            ("maximum", type(value) in (int, float) and value > specification.get("maximum", float("inf"))),
            ("pattern", isinstance(value, str) and not re.search(specification.get("pattern", ""), value)),
        ):
            if condition:
                problems.append(f"{location} violates {key}")
        for key in ("schema", "json_schema"):
            if key in specification:
                validate(specification[key], value, location, problems)
        if isinstance(specification.get("required_files"), list):
            for name in specification["required_files"]:
                try:
                    path = under(output, name)
                    if not path.is_file() or not path.stat().st_size:
                        problems.append(f"required file is missing or empty: {name}")
                except (InputError, TypeError):
                    problems.append(f"invalid required file path: {name!r}")
        for key in (name for name in specification if name not in SCHEMA_KEYS):
            if not isinstance(value, dict) or key not in value:
                problems.append(f"{location}.{key} is required")
            else:
                validate(specification[key], value[key], f"{location}.{key}", problems)

    validate(contract, result, "$", errors)
    return list(dict.fromkeys(errors))
