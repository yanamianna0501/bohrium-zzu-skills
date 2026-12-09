"""Recursive validation of Harbor field maps and JSON-Schema-shaped contracts."""

from __future__ import annotations

import json
from pathlib import Path
import re

from ga_common import confined_file


def strict_equal(left, right):
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


TYPES = {
    "str": str, "string": str, "number": (int, float), "int": int, "integer": int,
    "bool": bool, "boolean": bool, "list": list, "array": list, "dict": dict,
    "object": dict, "null": type(None),
}
METADATA = {"description", "title", "default", "examples", "optional", "$schema", "$id"}
RULES = {"type", "properties", "required", "required_fields", "fields", "items",
         "additionalProperties", "enum", "const", "anyOf", "oneOf", "allOf",
         "minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum", "pattern"}
ARTIFACTS = {"required_files", "files", "artifacts"}


def _matches_type(value, name):
    if name not in TYPES:
        raise ValueError(f"Unsupported contract type {name!r}")
    return isinstance(value, TYPES[name]) and not (isinstance(value, bool) and name in {"int", "integer", "number"})


def _required_keys(value, keys, field, issues):
    if not isinstance(keys, list) or any(not isinstance(k, str) for k in keys):
        raise ValueError(f"{field}: expected a list of required field names")
    for key in keys:
        if key not in value:
            issues.append({"code": "missing_contract_field", "field": f"{field}.{key}"})


def _validate(value, rule, field, issues):
    def report(code, **detail):
        issues.append({"code": code, "field": field, **detail})

    if rule is True:
        return
    if rule is False:
        report("contract_disallowed_value")
        return
    if isinstance(rule, str):
        match = re.fullmatch(r"(?:list|array)\[(.+)\]", rule)
        rule = {"type": "array", "items": match[1]} if match else (
            {"type": rule})
    if isinstance(rule, list):
        if len(rule) != 1:
            raise ValueError(f"{field}: use a single item rule or an explicit enum")
        rule = {"type": "array", "items": rule[0]}
    if not isinstance(rule, dict):
        raise ValueError(f"{field}: invalid contract rule")

    keys = set(rule) - METADATA
    if keys and not (keys & RULES):
        if any(k.startswith("$") for k in keys):
            raise ValueError(f"{field}: unsupported schema keyword(s) {sorted(keys)}")
        rule = {"type": "object", "properties": {k: rule[k] for k in sorted(keys)},
                "required": [k for k in sorted(keys) if not (isinstance(rule[k], dict)
                             and (rule[k].get("optional") is True or rule[k].get("required") is False))]}
    elif keys - RULES:
        raise ValueError(f"{field}: unsupported schema keyword(s) {sorted(keys - RULES)}")

    properties = rule.get("properties", rule.get("fields", {}))
    required = rule.get("required", [])
    if "fields" in rule and "properties" not in rule and isinstance(properties, dict) and "required" not in rule:
        required = [key for key, item in properties.items() if not (
            isinstance(item, dict) and (item.get("required") is False or item.get("optional") is True))]
    if isinstance(properties, list):
        _required_keys(value if isinstance(value, dict) else {}, properties, field, issues)
        properties = {}
    if not isinstance(properties, dict):
        raise ValueError(f"{field}: expected an object of field rules")
    kind = rule.get("type")
    if kind is None and (properties or isinstance(required, list) and required or "additionalProperties" in rule):
        kind = "object"
    if kind is None and "items" in rule:
        kind = "array"
    if kind is not None:
        names = kind if isinstance(kind, list) else [kind]
        matches = [_matches_type(value, name) for name in names]
        if not any(matches):
            report("contract_type_error", expected=kind, actual=type(value).__name__)
            return

    if "enum" in rule and not any(strict_equal(value, candidate) for candidate in rule["enum"]):
        report("contract_enum_error", expected=rule["enum"])
    if "const" in rule and not strict_equal(value, rule["const"]):
        report("contract_const_error", expected=rule["const"])
    for keyword, check in (("anyOf", any), ("oneOf", lambda matches: sum(matches) == 1), ("allOf", all)):
        if keyword in rule:
            matched = []
            for subrule in rule[keyword]:
                branch = []
                _validate(value, subrule, field, branch)
                matched.append(not branch)
            if not check(matched):
                report("contract_composition_error", keyword=keyword)
    if isinstance(value, dict):
        for declared in (required, rule.get("required_fields", [])):
            if not isinstance(declared, bool):
                _required_keys(value, declared, field, issues)
        for key, item_rule in properties.items():
            if key in value:
                _validate(value[key], item_rule, f"{field}.{key}", issues)
        additional = rule.get("additionalProperties", True)
        for key in sorted(value.keys() - properties.keys()):
            if additional is False:
                issues.append({"code": "extra_contract_field", "field": f"{field}.{key}"})
            elif isinstance(additional, dict):
                _validate(value[key], additional, f"{field}.{key}", issues)
    if isinstance(value, list) and "items" in rule:
        for i, item in enumerate(value):
            _validate(item, rule["items"], f"{field}[{i}]", issues)
    for lower, upper, actual in (
        ("minItems", "maxItems", len(value) if isinstance(value, list) else None),
        ("minLength", "maxLength", len(value) if isinstance(value, str) else None),
        ("minimum", "maximum", value if _matches_type(value, "number") else None),
    ):
        if actual is not None and ((lower in rule and actual < rule[lower]) or
                                   (upper in rule and actual > rule[upper])):
            report("contract_range_error", minimum=rule.get(lower), maximum=rule.get(upper))
    if isinstance(value, str) and "pattern" in rule and not re.search(rule["pattern"], value):
        report("contract_pattern_error", pattern=rule["pattern"])


def validate_output_contract(result: dict, case: dict | None, result_dir: Path | None = None) -> list[dict]:
    if case is None:
        return []
    issues = []
    cid = case.get("case_id")
    valid_id = isinstance(cid, str) and bool(cid.strip()) or type(cid) is int
    if not valid_id or not strict_equal(result.get("case_id"), cid):
        issues.append({"code": "case_id_mismatch", "expected": cid, "actual": result.get("case_id")})

    contract = case.get("output_contract")
    if "output_contract" not in result or not strict_equal(result.get("output_contract"), contract):
        issues.append({"code": "output_contract_mutated"})
    try:
        if isinstance(contract, list):
            _required_keys(result, contract, "$", issues)
        elif isinstance(contract, dict):
            schema = {k: v for k, v in contract.items() if k not in ARTIFACTS | {"schema"}}
            required = schema.pop("required_fields", [])
            _required_keys(result, required, "$", issues)
            if schema:
                _validate(result, schema, "$", issues)
            if "schema" in contract:
                _validate(result, contract["schema"], "$", issues)
            for key in sorted(ARTIFACTS & contract.keys()):
                items = contract[key]
                if not isinstance(items, list):
                    raise ValueError(f"{key}: expected a list of output paths")
                for item in items:
                    if isinstance(item, dict) and item.get("required", True) is False:
                        continue
                    name = item.get("path") if isinstance(item, dict) else item
                    if not isinstance(name, str):
                        raise ValueError(f"{key}: invalid output file path")
                    if result_dir is not None and confined_file(result_dir, name) is None:
                        issues.append({"code": "missing_contract_file", "file": name})
        else:
            raise ValueError("case.json lacks a supported output_contract")
    except (ValueError, TypeError, re.error) as exc:
        issues.append({"code": "invalid_output_contract", "message": str(exc)})
    return issues
