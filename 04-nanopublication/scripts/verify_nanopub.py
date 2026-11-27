"""Verify nanopublication records, source anchors, RDF exports and a Harbor result."""

import argparse
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from nanopub_builder import EXTENSIONS, dataset, format_name
from nanopub_records import (Sources, canonical, check_records, content, parse_json,
                             read_json, require, string_list)
from rdf_profile import verify_export


FORMAT_KEYS = {"format", "formats", "export_format", "export_formats", "output_format", "output_formats",
               "required_formats", "serialization", "serializations"}
SCHEMA_KEYS = {"type", "properties", "required", "items", "enum", "const", "title",
               "description", "additionalProperties", "$schema", "minItems", "maxItems", "minLength"}
JSON_TYPES = {
    "null": lambda value: value is None,
    "boolean": lambda value: type(value) is bool,
    "integer": lambda value: type(value) is int,
    "number": lambda value: type(value) in (int, float),
    "string": lambda value: isinstance(value, str),
    "array": lambda value: isinstance(value, list),
    "object": lambda value: isinstance(value, dict),
}
METADATA_LABELS = {
    "authors": r"\bauthors?\b|作者",
    "year": r"\byear\b|年份|出版年|发表年|發表年",
    "version": r"\bversion\b|版本",
    "data_source": r"\bdata[_ -]sources?\b|数据源|数据来源|資料來源|資料源",
    "paper_identifier": r"\b(?:paper[_ -])?(?:identifiers?|doi|pmid|arxiv)\b|标识符|識別碼|識別符",
}
MISSING = object()


def lookup(value, path, optional=False):
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            require(optional, f"output_contract missing field: {path}")
            return MISSING
        value = value[key]
    return value


def json_equal(left, right):
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(left[key], right[key]) for key in left)
    return left == right


def contract_schema(value, spec, path):
    """Check the structural subset of JSON Schema used for result contracts."""
    if isinstance(spec, str):
        if spec in JSON_TYPES:
            require(JSON_TYPES[spec](value), f"{path} must be {spec}")
        return
    if isinstance(spec, bool):
        require(spec, f"{path} is forbidden by the contract")
        return
    if not isinstance(spec, dict):
        return
    if "type" in spec:
        names = spec["type"] if isinstance(spec["type"], list) else [spec["type"]]
        require(all(isinstance(name, str) and name in JSON_TYPES for name in names),
                f"unknown contract type at {path}")
        require(any(JSON_TYPES[name](value) for name in names), f"{path} must have type {names}")
    if "enum" in spec:
        require(isinstance(spec["enum"], list), f"contract enum at {path} must be an array")
        require(any(json_equal(value, allowed) for allowed in spec["enum"]),
                f"{path} has a value outside the contract enum")
    if "const" in spec:
        require(json_equal(value, spec["const"]), f"{path} differs from the contract constant")
    for key, kind in (("minItems", list), ("maxItems", list), ("minLength", str)):
        if key in spec:
            limit = spec[key]
            require(type(limit) is int and limit >= 0, f"invalid {key} at {path}")
            if isinstance(value, kind):
                require((len(value) <= limit if key == "maxItems" else len(value) >= limit),
                        f"{path} violates {key}: {limit}")
    required = spec.get("required", [])
    string_list(required, f"contract required at {path}")
    properties = spec.get("properties", {})
    require(isinstance(properties, dict), f"contract properties at {path} must be an object")
    if isinstance(value, dict):
        for key in required:
            require(key in value, f"output_contract missing field: {key}")
        if "additionalProperties" in spec:
            extra = spec["additionalProperties"]
            require(isinstance(extra, (bool, dict)), f"invalid additionalProperties at {path}")
            for key in value.keys() - properties.keys():
                contract_schema(value[key], extra, f"{path}.{key}")
        for key, schema in properties.items():
            if key in value:
                contract_schema(value[key], schema, f"{path}.{key}")
    if isinstance(value, list) and "items" in spec:
        for index, item in enumerate(value):
            contract_schema(item, spec["items"], f"{path}[{index}]")


def field_specs(value, specs, path="result"):
    if isinstance(specs, list):
        for field in specs:
            if isinstance(field, dict):
                name = field.get("name", field.get("field"))
                require(content(name), "output_contract field descriptor needs a name")
                required = field.get("required", True)
                require(type(required) is bool, f"invalid required flag at {path}.{name}")
                entry = lookup(value, name, optional=not required)
                if entry is not MISSING:
                    contract_schema(entry, {k: v for k, v in field.items() if k != "required"}, f"{path}.{name}")
            else:
                require(content(field), "output_contract field name must be text")
                lookup(value, field)
        return
    require(isinstance(specs, dict), "output_contract fields must be an array or object")
    for key, definition in specs.items():
        optional = isinstance(definition, dict) and definition.get("required") is False
        entry = lookup(value, key, optional=optional)
        if entry is MISSING:
            continue
        if isinstance(definition, dict) and isinstance(definition.get("required"), bool):
            definition = {name: item for name, item in definition.items() if name != "required"}
        if isinstance(definition, dict) and not (SCHEMA_KEYS & definition.keys()):
            field_specs(entry, definition, f"{path}.{key}")
        else:
            contract_schema(entry, definition, f"{path}.{key}")


def declared_formats(value):
    values = [value] if isinstance(value, str) else value
    require(isinstance(values, list) and all(isinstance(item, str) for item in values),
            "format declaration must be a string or list of strings")
    formats = []
    for item in values:
        for part in item.replace("、", "/").split(","):
            direct = format_name(part)
            candidates = [direct] if direct else [format_name(token) for token in part.split("/")]
            require(all(candidates), f"unknown declared output format {part!r}")
            formats.extend(candidates)
    return set(formats)


def contract_requirements(case, result):
    require(isinstance(case, dict) and content(case.get("case_id")), "case.json requires a text case_id")
    require(result.get("case_id") == case["case_id"], "result case_id differs from case.json")
    require("output_contract" in case, "case.json missing output_contract")
    contract = case["output_contract"]
    formats = set()
    paths = []
    for key in FORMAT_KEYS & case.keys():
        formats.update(declared_formats(case[key]))
    if isinstance(contract, list):
        field_specs(result, contract)
        return formats, paths
    require(isinstance(contract, dict), "output_contract must be a field array or object")
    for key in FORMAT_KEYS & contract.keys():
        formats.update(declared_formats(contract[key]))
    if "schema" in contract:
        contract_schema(result, contract["schema"], "result")
    contract_schema(result, {key: value for key, value in contract.items() if key in SCHEMA_KEYS}, "result")
    for key in ("fields", "required_fields"):
        if key in contract:
            field_specs(result, contract[key])
    if "required_artifacts" in contract:
        artifacts = contract["required_artifacts"]
        require(isinstance(artifacts, list), "required_artifacts must be a path list")
        for artifact in artifacts:
            require(content(artifact), "required_artifacts must be a path list")
            paths.append(artifact)
            suffix = Path(artifact).suffix.lower()
            formats.update(name for name, extension in EXTENSIONS.items() if extension == suffix)
    reserved = FORMAT_KEYS | SCHEMA_KEYS | {"schema", "fields", "required_fields", "required_artifacts"}
    field_specs(result, {key: value for key, value in contract.items() if key not in reserved})
    return formats, paths


def export_path(directory, filename):
    require(content(filename), "artifact path must be nonempty text")
    path = Path(filename)
    require(not path.root and not path.drive and "\\" not in filename
            and ":" not in filename and ".." not in path.parts, f"invalid relative artifact path: {filename}")
    resolved = (directory / path).resolve()
    require(directory.resolve() in resolved.parents, f"artifact escapes result directory: {filename}")
    require(resolved.is_file(), f"missing artifact: {filename}")
    return resolved


def read_exports(args, result, formats, paths, records, warnings):
    explicit = {name: getattr(args, name) for name in ("jsonld", "trig", "turtle") if getattr(args, name)}
    exports = [*explicit.items()]
    if args.result:
        directory = args.result.parent
        for path in explicit.values():
            require(directory.resolve() in path.resolve().parents, f"artifact escapes result directory: {path}")
        mapping = result.get("artifacts", {})
        require(isinstance(mapping, dict), "result.artifacts must map formats to relative filenames")
        for key, filename in mapping.items():
            rdf_format = format_name(key)
            require(rdf_format is not None, f"unknown artifact format {key!r}")
            exports.append((rdf_format, export_path(directory, filename)))
        for filename in paths:
            path = export_path(directory, filename)
            for name, extension in EXTENSIONS.items():
                if Path(filename).suffix.lower() == extension:
                    exports.append((name, path))
    exports = list(dict.fromkeys((name, path.resolve()) for name, path in exports))
    available = {"json"} | {name for name, _ in exports}
    require(formats <= available, f"missing requested export formats: {', '.join(sorted(formats - available))}")
    graphs = dataset(records)
    parser = None
    if args.rdflib and any(name != "json" for name, _ in exports):
        try:
            import rdflib
        except ImportError:
            warnings.append("rdflib unavailable: standard-library checks completed")
        else:
            parser = rdflib
    for name, path in exports:
        text = path.read_text(encoding="utf-8-sig")
        if name == "json":
            if args.result and path == args.result.resolve():
                continue
            require(json_equal(parse_json(text), records), f"structured JSON differs from validated records: {path.name}")
        else:
            verify_export(text, name, graphs)
            if parser is not None:
                graph = parser.Graph() if name == "turtle" else parser.Dataset()
                try:
                    graph.parse(data=text, format="json-ld" if name == "jsonld" else name)
                except Exception as exc:
                    raise ValueError(f"rdflib rejected {path.name}: {exc}") from exc
    return sorted({name for name, _ in exports})


def check_status(result, records, sources):
    status = result.get("status")
    require(status in ("success", "partial", "unable"), "result.status must be success, partial or unable")
    require(bool(records) == (status != "unable"), "result status conflicts with nanopub availability")
    boundaries = result.get("boundaries")
    string_list(boundaries, "result.boundaries")
    if status != "success":
        require(content(result.get("reason")) and bool(boundaries), "incomplete result needs reason and boundaries")
    if sources is not None and sources.status != "readable":
        require(status != "success", f"source is {sources.status}; success would overstate coverage")
    if sources is None and records:
        require(boundaries, "result.boundaries must describe source verification without --source")
    missing = {key for record in records for key, value in record["provenance"].items() if value is None}
    for key in sorted(missing):
        require(any(re.search(METADATA_LABELS[key], boundary, re.I) for boundary in boundaries),
                f"unreported source metadata {key} must be recorded in result.boundaries")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--records", type=Path, help="standalone nanopub JSON")
    inputs.add_argument("--result", type=Path, help="Harbor result.json; requires --case")
    parser.add_argument("--case", type=Path, help="case.json for --result")
    parser.add_argument("--records-field", default="nanopubs", help="dotted record-array path in result.json")
    parser.add_argument("--source", type=Path, help="UTF-8 text or source segment manifest")
    parser.add_argument("--source-id")
    parser.add_argument("--jsonld", type=Path)
    parser.add_argument("--trig", type=Path)
    parser.add_argument("--turtle", type=Path)
    parser.add_argument("--rdflib", action="store_true", help="also parse RDF with rdflib if available")
    args = parser.parse_args()
    try:
        require(bool(args.case) == bool(args.result), "--result and --case must be provided together")
        data = read_json(args.result or args.records)
        sources = Sources(args.source, args.source_id) if args.source else None
        formats, paths = set(), []
        if args.result:
            require(isinstance(data, dict), "result.json must be an object")
            formats, paths = contract_requirements(read_json(args.case), data)
            raw_records = lookup(data, args.records_field)
        else:
            raw_records = data.get("nanopubs") if isinstance(data, dict) else data
        records, warnings, matches = check_records(raw_records, sources)
        if args.result:
            check_status(data, records, sources)
        checked = read_exports(args, data, formats, paths, records, warnings)
        report = {"valid": True, "nanopubs": len(records), "warnings": warnings, "exports_checked": checked,
                  "source_matches": {kind: matches.count(kind) for kind in ("exact", "normalized")}}
        if args.result:
            report.update(case_id=data["case_id"], status=data["status"])
        print(canonical(report))
        return 0
    except (ValueError, TypeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
