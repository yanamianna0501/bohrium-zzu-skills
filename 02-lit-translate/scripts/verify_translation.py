"""Audit a bilingual result against its original paragraph manifest and case."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

# Keep the skill directory free of bytecode when invoked from the CLI.
sys.dont_write_bytecode = True
from segment_and_glossary import (
    MARKDOWN_HEADING, PLACEHOLDER, SETEXT, normalized_quantity, protect, protected_spans, write_json,
)


ID = re.compile(r"S\d+_P\d{2,}")
CUES = {
    "negation": (
        r"\b(?:no|not|never|neither|nor|without|cannot)\b|n['’]t\b",
        r"未(?!来)|没有|并非|并不|不曾|不宜|不应|不可能|不可|无法|从不|不能|无(?:变化|显著|证据|统计)",
    ),
    "hedge": (
        r"\b(?:may|might|could|probably|possibly|perhaps|potential(?:ly)?|suggest\w*|"
        r"appear\w*|seem\w*|indicative|likely|unlikely)\b",
        r"可能|或许|也许|提示|似乎|潜在|倾向于|推测|有望|初步",
    ),
    "absolute": (
        r"\b(?:always|certainly|inevitably|definitively|guarantee\w*|prove[sd]?)\b",
        r"始终|总是|一定|必然|必定|毫无疑问|确凿|保证|证明",
    ),
    "causal": (
        r"\b(?:because|therefore|thus|hence|consequently|result(?:s|ed|ing)? in|"
        r"due to|lead(?:s|ing)? to|led to|caus(?:e|es|ed|ing))\b",
        r"因为|由于|因此|所以|从而|由此|进而|导致|致使|归因于|造成",
    ),
    "contrast": (
        r"\b(?:but|however|whereas|although|though|despite|nevertheless|in contrast)\b",
        r"然而|但是|但|尽管|不过|相反|不同于|虽然|却|而",
    ),
}
CUES = {key: tuple(re.compile(pattern, re.I) for pattern in patterns) for key, patterns in CUES.items()}
JSON_TYPES = {
    "object": (dict,), "array": (list,), "string": (str,), "integer": (int,),
    "number": (int, float), "boolean": (bool,), "null": (type(None),),
}


def identical(left, right):
    return (json.dumps(left, ensure_ascii=False, sort_keys=True)
            == json.dumps(right, ensure_ascii=False, sort_keys=True))


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def contract_fields(contract):
    if isinstance(contract, list):
        return [field for field in contract if nonempty(field)]
    if not isinstance(contract, dict):
        return []
    names = []
    for key in ("required", "required_fields"):
        fields = contract.get(key)
        if isinstance(fields, list):
            names.extend(field for field in fields if nonempty(field))
    fields = contract.get("fields")
    if isinstance(fields, dict):
        names.extend(name for name, spec in fields.items()
                     if not (isinstance(spec, dict) and spec.get("required") is False))
    elif isinstance(fields, list):
        for spec in fields:
            if nonempty(spec):
                names.append(spec)
            elif isinstance(spec, dict) and spec.get("required") is not False and nonempty(spec.get("name")):
                names.append(spec["name"])
    return list(dict.fromkeys(names))


def check_schema(value, schema, path, add):
    if isinstance(schema, str) and schema in JSON_TYPES:
        schema = {"type": schema}
    if not isinstance(schema, dict):
        return
    types = schema.get("type", [])
    types = [types] if isinstance(types, str) else types
    if isinstance(types, list):
        known = [name for name in types if isinstance(name, str) and name in JSON_TYPES]
        if known and not any(type(value) in JSON_TYPES[name] for name in known):
            add("contract_field_type", path=path, expected=known)
            return
    if "const" in schema and not identical(value, schema["const"]):
        add("contract_field_value", path=path, expected=schema["const"])
    allowed = schema.get("enum")
    if isinstance(allowed, list) and not any(identical(value, candidate) for candidate in allowed):
        add("contract_field_enum", path=path, expected=allowed)
    if isinstance(value, dict):
        for name in contract_fields(schema):
            if name not in value:
                add("contract_field_missing", path=f"{path}.{name}")
        for key in ("properties", "fields"):
            properties = schema.get(key)
            if isinstance(properties, dict):
                for name, subschema in properties.items():
                    if name in value:
                        check_schema(value[name], subschema, f"{path}.{name}", add)
        fields = schema.get("fields")
        if isinstance(fields, list):
            for spec in fields:
                if isinstance(spec, dict) and nonempty(spec.get("name")) and spec["name"] in value:
                    check_schema(value[spec["name"]], spec, f"{path}.{spec['name']}", add)
    elif isinstance(value, list) and isinstance(schema.get("items"), (dict, str)):
        for index, item in enumerate(value):
            check_schema(item, schema["items"], f"{path}[{index}]", add)


def check_contract(case, result, add):
    if not nonempty(case.get("case_id")):
        add("case_id_unavailable")
    if "case_id" not in result or not identical(result["case_id"], case.get("case_id")):
        add("case_id_mismatch")
    if case.get("output_contract") is None:
        add("output_contract_unavailable")
    elif not isinstance(case["output_contract"], (dict, list)):
        add("invalid_output_contract")
    if ("output_contract" not in result
            or not identical(result["output_contract"], case.get("output_contract"))):
        add("output_contract_mismatch")
    contract = case.get("output_contract")
    if isinstance(contract, list):
        check_schema(result, {"required": contract}, "$", add)
    else:
        check_schema(result, contract, "$", add)
        if isinstance(contract, dict):
            check_schema(result, contract.get("schema"), "$", add)
            check_schema(result, contract.get("result_schema"), "$", add)


def literal_pattern(value, ignore_case=True):
    pieces = re.split(r"\s+", value.strip())
    body = r"\s+".join(re.escape(piece) for piece in pieces)
    if re.match(r"[A-Za-z0-9_]", value[0]):
        body = r"(?<![A-Za-z0-9_])" + body
    if re.match(r"[A-Za-z0-9_]", value[-1]):
        body += r"(?![A-Za-z0-9_])"
    return re.compile(body, re.I if ignore_case else 0)


def check_official_content(result, official, field_map, add):
    for field in ("paragraphs", "glossary", "limitations", "status"):
        name = field_map.get(field, field)
        if name not in official:
            if field == "paragraphs" or field in field_map:
                add("official_field_missing", field=field, path=f"$.{name}")
        elif field not in result or not identical(official[name], result[field]):
            add("official_content_mismatch", field=field, path=f"$.{name}")
        if name != field and field in official and (
                field not in result or not identical(official[field], result[field])):
            add("official_content_mismatch", field=field, path=f"$.{field}")


def glossary_rules(case, glossary, paragraph_ids, add):
    rules = {}
    owners = {}
    if not isinstance(glossary, list):
        add("invalid_glossary")
        return rules
    for row in glossary:
        if not isinstance(row, dict) or not nonempty(row.get("source")) or not nonempty(row.get("target")):
            add("invalid_glossary_entry")
            continue
        source, target = row["source"].strip(), row["target"].strip()
        if "first_id" in row and (not nonempty(row["first_id"]) or row["first_id"] not in paragraph_ids):
            add("invalid_glossary_anchor", source=source, first_id=row["first_id"])
        source_key = " ".join(source.casefold().split())
        if source_key in rules:
            code = "conflicting_glossary_term" if rules[source_key]["target"] != target else "duplicate_glossary_term"
            add(code, source=source, expected=rules[source_key]["target"], found=target)
            continue
        aliases = row.get("source_aliases", [])
        if not isinstance(aliases, list) or any(not nonempty(alias) for alias in aliases):
            add("invalid_glossary_alias", source=source)
            aliases = []
        forms = []
        for form in [source] + aliases:
            form = form.strip()
            key = " ".join(form.casefold().split())
            if key in owners and owners[key] != source_key:
                add("conflicting_glossary_alias", source=source, alias=form, other_term=owners[key])
            if key not in owners:
                owners[key] = source_key
                forms.append(literal_pattern(form))
        acronym = row.get("acronym")
        target_acronym = row.get("target_acronym", acronym)
        if (("acronym" in row and not nonempty(acronym))
                or ("target_acronym" in row and not (nonempty(acronym) and nonempty(target_acronym)))):
            add("invalid_glossary_acronym", source=source)
        if nonempty(acronym) and nonempty(target_acronym):
            abbreviation = literal_pattern(acronym.strip(), False), literal_pattern(target_acronym.strip(), False)
        else:
            abbreviation = None
        rules[source_key] = {
            "source": source, "target": target, "forms": forms, "abbreviation": abbreviation,
            "target_pattern": literal_pattern(target),
        }
    constraints = case.get("terminology")
    if isinstance(constraints, dict):
        for source, target in constraints.items():
            if not nonempty(source) or not nonempty(target):
                add("invalid_required_glossary_term", source=source)
                continue
            row = rules.get(" ".join(source.casefold().split()))
            if row is None or row["target"] != target.strip():
                add("required_glossary_term", source=source, expected=target)
    return rules


def check_terms(source, target, rules, add):
    found = []
    for key, rule in rules.items():
        for pattern in rule["forms"]:
            found.extend((match.start(), match.end(), key) for match in pattern.finditer(source))
        if rule["abbreviation"]:
            source_pattern, target_pattern = rule["abbreviation"]
            source_count = len(source_pattern.findall(source))
            target_count = len(target_pattern.findall(target))
            if source_count != target_count:
                add("abbreviation_mismatch", source=rule["source"], expected=source_count, found=target_count)
    counts = Counter()
    cursor = 0
    for start, end, key in sorted(found, key=lambda item: (item[0], -(item[1] - item[0]), item[2])):
        if start >= cursor:
            counts[key] += 1
            cursor = end
    for key, count in counts.items():
        rule = rules[key]
        actual = len(rule["target_pattern"].findall(target))
        if actual < count:
            add("term_drift", source=rule["source"], expected=rule["target"], minimum=count, found=actual)


def masked_text(value, spans):
    parts = []
    cursor = 0
    for span in spans:
        parts.extend((value[cursor:span["start"]], " "))
        cursor = span["end"]
    parts.append(value[cursor:])
    return "".join(parts)


def language_family(value):
    if not nonempty(value):
        return None
    name = value.strip().lower().replace("_", "-")
    if name in {"english", "英文", "英语"} or name.split("-")[0] == "en":
        return 0
    if name in {"中文", "汉语", "简体中文", "繁體中文", "chinese", "mandarin"} or name.split("-")[0] == "zh":
        return 1
    return -1


def check_relations(source, target, family, warn):
    if family == -1:
        return
    if family is None:
        family = int(bool(re.search(r"[\u3400-\u9fff]", target)))
    source_counts = {name: sum(len(regex.findall(source)) for regex in pair) for name, pair in CUES.items()}
    target_counts = {name: len(pair[family].findall(target)) for name, pair in CUES.items()}
    for name in ("negation", "hedge", "causal", "contrast"):
        if source_counts[name] and not target_counts[name]:
            warn("relation_cue_missing", cue=name)
        elif name == "negation" and not source_counts[name] and target_counts[name]:
            warn("added_negation_cue", cue=name)
    if source_counts["hedge"] and target_counts["absolute"] > source_counts["absolute"]:
        warn("potential_overstatement")
    if not source_counts["causal"] and target_counts["causal"]:
        warn("added_causal_cue", cue="causal")


def check_protected(source, target, source_spans, target_spans, add, warn):
    for kind in ("quantity", "citation", "formula"):
        expected = [span["text"] for span in source_spans if span["kind"] == kind]
        found = [span["text"] for span in target_spans if span["kind"] == kind]
        if kind == "quantity":
            expected = [normalized_quantity(value) for value in expected]
            found = [normalized_quantity(value) for value in found]
        missing = Counter(expected) - Counter(found)
        extra = Counter(found) - Counter(expected)
        if missing or extra:
            add(f"{kind}_mismatch", missing=dict(missing), extra=dict(extra))
        elif expected != found:
            warn("protected_order_changed", kind=kind)
    literals = Counter(PLACEHOLDER.findall(source))
    target_literals = Counter(PLACEHOLDER.findall(target))
    remaining = target_literals - literals
    if remaining:
        add("unrestored_placeholder", found=dict(remaining))
    if literals - target_literals:
        add("source_placeholder_missing", missing=dict(literals - target_literals))


def heading_level(value):
    lines = value.splitlines()
    if not lines:
        return None
    if MARKDOWN_HEADING.fullmatch(lines[0]):
        return len(lines[0].lstrip().split(maxsplit=1)[0])
    if len(lines) == 2 and SETEXT.fullmatch(lines[1]):
        return 1 if lines[1].lstrip().startswith("=") else 2
    return None


def positive_integer(value):
    return type(value) is int and value > 0


def locator_bounds(locator, source_file):
    required = {"source", "page_start", "page_end", "line_start", "line_end"}
    if not isinstance(locator, dict) or required - locator.keys() or locator["source"] != source_file:
        return None
    first, last = locator["line_start"], locator["line_end"]
    start, end = locator["page_start"], locator["page_end"]
    if not positive_integer(first) or not positive_integer(last):
        return None
    if start is None and end is None:
        start = end = 0
    elif not positive_integer(start) or not positive_integer(end):
        return None
    if (start, first) > (end, last):
        return None
    return (start, first), (end, last)


def check_manifest(manifest, add):
    source_file = manifest.get("source_file")
    rows, issues = manifest.get("paragraphs"), manifest.get("issues")
    if (not nonempty(source_file) or not isinstance(rows, list) or not isinstance(issues, list)
            or any(not isinstance(item, dict) or not nonempty(item.get("code")) for item in issues)):
        add("invalid_manifest")
        return
    state = ("partial" if issues else "ready") if rows else "undetermined"
    if manifest.get("status") != state or (not rows and not issues):
        add("invalid_manifest_status")
    previous_end = None
    seen = set()
    for index, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or not nonempty(row.get("sec_p_idx"))
                or not ID.fullmatch(row["sec_p_idx"]) or row["sec_p_idx"] in seen
                or not nonempty(row.get("source"))
                or row.get("kind") not in ("heading", "paragraph", "caption", "reference", "formula")):
            add("invalid_manifest_paragraph", index=index)
            continue
        pid = row["sec_p_idx"]
        seen.add(pid)
        bounds = locator_bounds(row.get("locator"), source_file)
        if bounds is None or (previous_end is not None and (
                bounds[0] <= previous_end or bool(bounds[0][0]) != bool(previous_end[0]))):
            add("invalid_manifest_locator", sec_p_idx=pid)
        if bounds is not None:
            previous_end = bounds[1]
        protected, spans = protect(row["source"], pid)
        if row.get("protected_source") != protected or not identical(row.get("protected_spans"), spans):
            add("invalid_manifest_protection", sec_p_idx=pid)


def audit(case, manifest, result, contract_result=None, *, field_map=None, restore=False):
    errors, warnings = [], []

    def add(code, **details):
        errors.append({"code": code, **details})

    def warn(code, **details):
        warnings.append({"code": code, **details})

    check_manifest(manifest, add)
    baseline = manifest.get("paragraphs")
    translated = set()

    def report():
        return {
            "passed": not errors, "case_id": case.get("case_id"),
            "coverage": {"source_paragraphs": len(baseline) if isinstance(baseline, list) else 0,
                         "translated_paragraphs": len(translated)},
            "errors": errors, "warnings": warnings,
        }

    if errors:
        return report()
    if restore:
        restore_draft(manifest, result)
    check_contract(case, result if contract_result is None else contract_result, add)
    if contract_result is not None:
        check_official_content(result, contract_result, field_map or {}, add)
    case_source = case.get("source_file")
    if nonempty(case_source):
        expected_file = re.split(r"[/\\]", case_source)[-1]
        if expected_file != manifest["source_file"]:
            add("case_source_mismatch", expected=expected_file, found=manifest["source_file"])
    expected = {row["sec_p_idx"]: row for row in baseline}
    rules = glossary_rules(case, result.get("glossary"), expected, add)
    rows = result.get("paragraphs")
    if not isinstance(rows, list):
        add("invalid_paragraphs")
        rows = []
    seen, ordered = set(), []
    family = language_family(case.get("target_language"))
    if family == -1:
        warn("relation_cues_require_manual_review", target_language=case["target_language"])
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not nonempty(row.get("sec_p_idx")) or not ID.fullmatch(row["sec_p_idx"]):
            add("invalid_paragraph_id", index=index)
            continue
        pid = row["sec_p_idx"]

        def row_error(code, **details):
            add(code, sec_p_idx=pid, **details)

        def row_warning(code, **details):
            warn(code, sec_p_idx=pid, **details)

        if pid in seen:
            row_error("duplicate_paragraph_id", index=index)
            continue
        seen.add(pid)
        original = expected.get(pid)
        if original is None:
            row_error("extra_paragraph_id", index=index)
            continue
        ordered.append(pid)
        source = original["source"]
        if row.get("source") != source:
            row_error("source_text_mismatch", index=index)
        if not identical(row.get("locator"), original["locator"]):
            row_error("source_locator_mismatch", expected=original["locator"])
        if not nonempty(row.get("notes")):
            row_error("missing_paragraph_notes")
        target = row.get("translation")
        if "translation" not in row or (target is not None and not isinstance(target, str)):
            row_error("invalid_translation")
            continue
        if target is None:
            row_error("missing_translation")
            continue
        if not nonempty(target):
            row_error("invalid_translation")
            continue
        translated.add(pid)
        target_spans = protected_spans(target)
        source_spans = original["protected_spans"]
        check_protected(source, target, source_spans, target_spans, row_error, row_warning)
        if original["kind"] == "reference":
            if " ".join(source.split()) not in " ".join(target.split()):
                row_error("reference_text_mismatch")
        else:
            level = heading_level(source) if original["kind"] == "heading" else None
            if level is not None and heading_level(target) != level:
                row_error("heading_level_mismatch", expected=level)
            cite_or_math = [span for span in source_spans if span["kind"] != "quantity"]
            cite_or_math_target = [span for span in target_spans if span["kind"] != "quantity"]
            check_terms(masked_text(source, cite_or_math), masked_text(target, cite_or_math_target),
                        rules, row_error)
            check_relations(masked_text(source, source_spans), masked_text(target, target_spans),
                            family, row_warning)
    for pid in expected:
        if pid not in seen:
            add("missing_paragraph_id", sec_p_idx=pid)
    baseline_order = [pid for pid in expected if pid in seen]
    for index, (want, got) in enumerate(zip(baseline_order, ordered), 1):
        if want != got:
            add("paragraph_order_mismatch", position=index, expected=want, found=got)
    check_status(result, manifest, translated, errors, add)
    return report()


def check_status(result, manifest, translated, errors, add):
    limitations = result.get("limitations")
    if not isinstance(limitations, list):
        add("invalid_limitations")
        limitations = []
    elif any(not nonempty(item) and not (isinstance(item, dict) and item) for item in limitations):
        add("invalid_limitation_entry")
    for item in manifest["issues"]:
        if not any(identical(item, entry) for entry in limitations):
            add("unreported_source_issue", issue=item)
    state = result.get("status")
    if not isinstance(state, dict) or state.get("state") not in ("success", "partial", "undetermined"):
        add("invalid_status")
        return
    if not nonempty(state.get("reason")):
        add("missing_status_reason")
    if state["state"] != "success" and not nonempty(state.get("handoff")):
        add("missing_handoff")
    if state["state"] == "success" and (errors or manifest["status"] != "ready" or not translated):
        add("status_overclaims_completion")
    elif state["state"] != "success" and state["state"] != ("partial" if translated else "undetermined"):
        add("status_coverage_mismatch")


def restore_draft(manifest, result):
    tokens = {
        row["sec_p_idx"]: {span["placeholder"]: span["text"] for span in row["protected_spans"]}
        for row in manifest["paragraphs"]
    }
    rows = result.get("paragraphs")
    if not isinstance(rows, list):
        return
    for row in rows:
        if not isinstance(row, dict) or not nonempty(row.get("sec_p_idx")) or not nonempty(row.get("translation")):
            continue
        mapping = tokens.get(row["sec_p_idx"], {})
        row["translation"] = PLACEHOLDER.sub(
            lambda match: mapping.get(match.group(), match.group()), row["translation"]
        )


def render_markdown(result, case_id):
    status, paragraphs, glossary = result["status"], result["paragraphs"], result["glossary"]
    title = "# 双语对照（虚构示例）" if result.get("example") is True else "# 双语对照"
    lines = [
        title, "", f"- 案例 ID `{case_id if case_id is not None else '未提供'}`",
        f"- 状态 `{status['state']}` · {status['reason']}", "",
    ]
    if status.get("handoff"):
        lines.extend((f"人工接管 · {status['handoff']}", ""))
    if glossary:
        lines.extend(("## 术语表", ""))
        for row in glossary:
            lines.append(f"- {row['source']} → {row['target']}")
        lines.append("")
    for row in paragraphs:
        where = row["locator"]
        page = f"{where['page_start']}–{where['page_end']}" if where["page_start"] else "未提供"
        lines.extend((
            f"## {row['sec_p_idx']}", "",
            f"来源 · `{where['source']}` · 页 {page} · 行 {where['line_start']}–{where['line_end']}",
            "", "**原文**", "",
        ))
        lines.extend(f"> {line}" for line in row["source"].split("\n"))
        lines.extend(("", "**译文**", ""))
        translation = row["translation"] or "此段译文待补。"
        lines.extend(f"> {line}" for line in translation.split("\n"))
        lines.extend(("", f"术语与取舍 · {row['notes']}", ""))
    if result["limitations"]:
        lines.extend(("## 证据边界", ""))
        for item in result["limitations"]:
            value = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
            lines.append(f"- {value}")
    return "\n".join(lines).rstrip() + "\n"


def load_object(path):
    def reject_constant(value):
        raise ValueError(f"Invalid JSON constant {value}")

    def unique_keys(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return value

    def finite_float(value):
        number = float(value)
        if not float("-inf") < number < float("inf"):
            raise ValueError("JSON number exceeds finite float range")
        return number

    value = json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=reject_constant,
                       parse_float=finite_float, object_pairs_hook=unique_keys)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True, help="bilingual result or draft")
    parser.add_argument("--contract-result", type=Path,
                        help="official result to check when the working bilingual fields differ")
    parser.add_argument("--contract-field", action="append", default=[], metavar="WORKING=OFFICIAL",
                        help="map a renamed top-level paragraphs, glossary, limitations, or status field")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--write-result", type=Path, help="restore draft placeholders and write final JSON")
    parser.add_argument("--markdown", type=Path, help="render Markdown from the same audited JSON")
    args = parser.parse_args()
    field_map = {}
    for mapping in args.contract_field:
        field, _, name = mapping.partition("=")
        if (not args.contract_result or field not in ("paragraphs", "glossary", "limitations", "status")
                or not nonempty(name) or field in field_map or name in field_map.values()):
            parser.error("--contract-field requires --contract-result and unique WORKING=OFFICIAL pairs")
        field_map[field] = name
    inputs = {path.resolve() for path in (args.case, args.manifest, args.result, args.contract_result) if path}
    outputs = [path.resolve() for path in (args.report, args.write_result, args.markdown) if path]
    if len(set(outputs)) != len(outputs) or inputs.intersection(outputs):
        parser.error("input files and output destinations must be distinct")
    case_error = None
    try:
        case = load_object(args.case)
    except (OSError, ValueError, RecursionError) as exc:
        case = {}
        case_error = {"code": "case_input_unreadable", "error": type(exc).__name__}
    try:
        manifest, result = (load_object(path) for path in (args.manifest, args.result))
        contract_result = load_object(args.contract_result) if args.contract_result and not case_error else None
        if case_error:
            # The case controls the output schema. When unreadable, deliver the
            # verifiable working representation with explicitly unknown metadata.
            result.update(case_id=None, output_contract=None)
            limitations = result.get("limitations")
            if isinstance(limitations, list):
                limitations.append(case_error)
            rows = result.get("paragraphs")
            has_translation = isinstance(rows, list) and any(
                isinstance(row, dict) and nonempty(row.get("translation")) for row in rows
            )
            status = result.get("status")
            reason = "案例 JSON 无法读取，无法确认案例 ID 和正式交付契约。"
            handoff = "提供可读取的 case.json，再核验现有译稿及正式生成物。"
            if isinstance(status, dict) and status.get("state") in ("partial", "undetermined"):
                if nonempty(status.get("reason")):
                    reason += " " + status["reason"]
                if nonempty(status.get("handoff")):
                    handoff += " " + status["handoff"]
            result["status"] = {
                "state": "partial" if has_translation else "undetermined",
                "reason": reason, "handoff": handoff,
            }
        report = audit(case, manifest, result, contract_result, field_map=field_map,
                       restore=bool(args.write_result or args.markdown))
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        write_json(args.report, {"passed": False, "errors": [{"code": "audit_input_unreadable",
                                                              "error": type(exc).__name__}],
                                 "warnings": []})
        return 2
    if case_error:
        report["errors"].insert(0, case_error)
    write_json(args.report, report)
    if any(item["code"].startswith("invalid_manifest") for item in report["errors"]):
        return 2
    acknowledged_gaps = {"missing_translation", "case_id_unavailable", "output_contract_unavailable",
                         "invalid_output_contract", "case_input_unreadable"}
    if all(item["code"] in acknowledged_gaps for item in report["errors"]):
        if args.write_result:
            write_json(args.write_result, result if contract_result is None else contract_result)
        if args.markdown:
            args.markdown.write_text(render_markdown(result, report["case_id"]), encoding="utf-8")
    return 2 if case_error else 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
