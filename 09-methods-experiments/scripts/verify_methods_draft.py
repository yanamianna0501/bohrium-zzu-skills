"""Verify a Markdown draft against source lines and the Harbor case contract."""

import argparse
import json
import math
from pathlib import Path
import re
import sys

# Keep the package directory text-only when a script imports its sibling modules.
sys.dont_write_bytecode = True

from experiment_fields import (ALIASES, COMPOUND_NUMBER, NUMBER,
                               UNITS, parameter_key, present, representation, same_value, slug)
from extract_experiment_facts import fact_inventory


HEADINGS = {
    "method": r"方法步骤|方法流程|算法流程|方法实现|method(?:ology| steps| workflow|s)?|approach|procedure",
    "settings": r"实验设置|实验设定|实验条件|训练与评测设置|experimental (?:setup|settings?)|training and evaluation",
    "parameters": r"参数(?:及|与)来源|训练参数|超参数|parameters?(?: and sources)?|hyperparameters?",
    "data": r"数据集(?:与划分)?|数据来源与划分|dataset(?:s| and splits)?|data and splits",
    "controls": r"对照(?:实验)?|基线(?:对照)?|消融(?:实验)?|controls?|comparisons?|baselines?(?: and ablations)?|ablations?",
    "reproducibility": r"复现(?:性)?(?:与(?:限制条件|局限))?|可复现性(?:与(?:限制条件|局限))?|reproducibility(?: and limitations)?",
    "limitations": r"限制条件|局限(?:性)?|适用边界|limitations?|reproducibility and limitations|(?:可)?复现(?:性)?与(?:限制条件|局限)",
    "sources": r"参数来源表|parameter (?:evidence|sources?|provenance)(?: table)?",
    "gaps": r"待作者确认(?:的)?缺口清单|缺失缺口待确认清单|缺口待确认清单|待确认(?:项|清单)|gaps(?: for author confirmation)?|author follow-up",
}
HEADINGS = {name: re.compile(r"^(?:" + pattern + r")$", re.I) for name, pattern in HEADINGS.items()}
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
COLS = {
    "name": {"参数名", "参数", "parameter", "name", "parameter_name"},
    "value": {"参数值", "值", "parameter_value", "value"},
    "unit": {"单位", "unit", "units"},
    "scope": {"作用对象", "范围", "scope", "target", "applies_to"},
    "source": {"来源位置/文件行号", "来源位置/行号", "来源位置", "来源", "文件行号",
               "source", "source_file/line_no", "location", "source_location"},
}
ANCHOR = re.compile(r"^(.+?)(?:#|:)\s*(?:L(?:ine\s*)?)?([1-9]\d{0,7})(?:\s*(?:行|\))\s*)?$", re.I)
INLINE_ANCHOR = re.compile(
    r"(?P<file>[\w./\\-]+\.(?:py|sh|yaml|yml|toml|json|ini|cfg|log|csv|md|txt))"
    r"(?:#|:)L?(?P<line>\d+)", re.I
)
PERCENT = r"%|％|percent\b|百分比"
SCIENTIFIC = rf"(?:{NUMBER})\s*(?:×|\\times)\s*10\s*\^\s*(?:\{{\s*)?[+\-−]?\d+\s*\}}?"
NUMERIC = re.compile(
    rf"(?<![\d.])(?P<value>{SCIENTIFIC}|{COMPOUND_NUMBER}|[−]?{NUMBER})(?!\d)"
    rf"(?:\s*(?P<percent>{PERCENT}))?", re.I
)
ENGLISH = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
           "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
           "eleven": 11, "twelve": 12, "twenty": 20}
CHINESE = dict(zip("零〇一二两三四五六七八九", (0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))
WORD_NUMBER = re.compile(
    r"(?<![a-z])(?:" + "|".join(ENGLISH) + r")(?![a-z])|[零〇一二两三四五六七八九十]+", re.I
)
SPLIT_LABEL = {"训练集": "train", "验证集": "val", "开发集": "val", "测试集": "test",
               "training set": "train", "validation set": "val", "test set": "test"}
QUALIFIER = re.compile(r"默认|配置(?:文件|值)|计划|候选|尚未|待确认|未运行|\b(?:default|configured|planned|candidate|unconfirmed)\b", re.I)
OBSERVED = re.compile(r"实测|实际(?:运行|使用|采用)?|本次运行|日志记录|\b(?:observed|actual(?:ly)?|measured|runtime)\b", re.I)
CLAUSE_END = re.compile(r"[;；!?！？。|]|\.(?=\s)")
RUN_REFERENCE = re.compile(r"\b(?:run[_ -]id\s*[:=]\s*[\w-]+|run_[\w-]+|[Rr]un\s+(?:[A-Z]|\d+))\b")
TEXT_ASSIGNMENT = re.compile(
    r"(?P<label>数据集版本|数据集|dataset[_ -]version|dataset|data[_ -]version)"
    r"\s*(?:[:=：]|为)\s*[`'\"“]?(?P<value>[\w][\w.+-]*[\w+]|[\w])", re.I
)
NO_CONTENT = re.compile(r"^[\s\-*+•—_~\x60]+$|^(?:[-*+•]\s+)?(?:TBD|TODO|N/?A|未填写|待补充)[。.!！]?$", re.I)
NO_GAPS = re.compile(r"^\s*(?:[-*+•]\s*|\d+[.)、]\s*)?(?:无|暂无|none|no gaps)[。.]?\s*$", re.I)
NON_CLAIM = (
    re.compile(r"^\s*(?:[-*+]|\d+[.)、])\s+"),
    re.compile(r"(?:图|表|公式|章节|Fig\.?|Table|Eq\.?|Section)\s*[A-Za-z]?\d+(?:\.\d+)*", re.I),
    re.compile(r"(?<!\S)(?:https?://|doi:)\S+"),
    re.compile(r"[\w./-]+\.(?:py|sh|yaml|yml|toml|json|ini|log|csv|md)(?:[#:]L?\d+)?", re.I),
    re.compile(r"(?<!\w)F1(?!\w)", re.I),
)
STOP_LABELS = {"轮", "重复", "python", "train", "test"}


def clean_cell(value):
    return value.strip().strip("\x60").strip()


def row_cells(line):
    cells = re.split(r"(?<!\\)\|", line.strip().strip("|"))
    return [clean_cell(cell.replace(r"\|", "|")) for cell in cells]


def headings_and_lines(draft):
    sections = {}
    body = []
    active = set()
    draft = re.sub(r"<!--.*?(?:-->|\Z)", lambda match: re.sub(r"[^\n]", " ", match[0]), draft, flags=re.S)
    fence = ""
    for line_no, line in enumerate(draft.splitlines(), 1):
        fence_match = re.match(r"^\s{0,3}(\x60{3,}|~{3,})", line)
        if fence_match:
            marker = fence_match[1]
            if not fence or (marker.startswith(fence) and not line[fence_match.end():].strip()):
                fence = "" if fence else marker
                continue
        heading = HEADING.match(line) if not fence else None
        if heading:
            title = re.sub(r"^\d+(?:\.\d+)*[.)、:]?\s*", "", heading[1])
            title = title.strip(" *")
            active = {name for name, pattern in HEADINGS.items() if pattern.fullmatch(title)}
            for name in active:
                sections.setdefault(name, [])
            continue
        if not line.strip() or NO_CONTENT.fullmatch(line.strip()):
            continue
        for name in active if not fence else active & {"reproducibility"}:
            sections[name].append((line_no, line))
        if not active & {"sources", "gaps"}:
            body.append((line_no, line))
    return sections, body


def matching_unit(source, claimed):
    aliases = {"样本": "samples", "个": "samples", "条": "samples", "轮": "epochs", "步": "steps",
               "次": "runs", "折": "folds", "台": "devices", "块": "devices", "词元": "tokens",
               "无": "—", "无量纲": "—", "-": "—", "n/a": "—", "unitless": "—",
               "％": "%", "percent": "%", "百分比": "%"}
    unit = aliases.get(claimed.casefold(), claimed.casefold())
    if unit == source or (source == "%" and unit == "—"):
        return True
    return source == "—" and unit == "%"


def matching_facts(inventory, name, value, unit, scope, filename, line_no):
    name, parameter_scope = parameter_key(tuple(name.split(".")))
    filename = filename.strip().replace("\\", "/").removeprefix("./")
    value = representation(value, name, unit)
    return [
        fact for fact in inventory["facts"]
        if fact["source_file"] == filename and fact["line_no"] == line_no and fact["name"] == name
        and (not parameter_scope or fact["scope"] == parameter_scope)
        and (not fact["scope"] or parameter_scope or slug(scope) == fact["scope"])
        and matching_unit(fact["unit"], unit)
        and same_value(representation(fact["value"], name, fact["unit"]), value)
    ]


def read_source_table(lines, inventory, errors):
    evidence = []
    columns = {}
    count = 0
    separator_seen = False
    for line_no, text in lines:
        if "|" not in text:
            continue
        cells = row_cells(text)
        if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            if not columns or separator_seen or len(cells) != count:
                errors.append({"code": "source_table_separator", "line_no": line_no})
            separator_seen = True
            continue
        if not columns:
            columns = {field: index for index, cell in enumerate(cells) for field, aliases in COLS.items()
                       if slug(cell) in aliases}
            count = len(cells)
            if columns.keys() != COLS.keys() or count != len(COLS):
                errors.append({"code": "source_columns", "line_no": line_no,
                               "missing": sorted(COLS.keys() - columns.keys())})
                return evidence
            continue
        if not separator_seen:
            errors.append({"code": "source_table_separator", "line_no": line_no})
            separator_seen = True
        if len(cells) != count or any(not cells[index] for index in columns.values()):
            errors.append({"code": "source_row_fields", "line_no": line_no})
            continue
        row = {field: cells[index] for field, index in columns.items()}
        loc = ANCHOR.fullmatch(row["source"])
        matching = matching_facts(inventory, row["name"], row["value"], row["unit"],
                                  row["scope"], loc[1], int(loc[2])) if loc else []
        if matching:
            evidence.extend(matching)
        else:
            errors.append({"code": "source_mismatch", "line_no": line_no, "parameter": row["name"],
                           "source": row["source"]})
    if not columns:
        errors.append({"code": "source_table_missing"})
    elif not separator_seen:
        errors.append({"code": "source_table_separator"})
    return evidence


def aliases_for(evidence):
    labels = {}
    for name in ALIASES.keys() | {fact["name"] for fact in evidence}:
        for label in (name, name.replace("_", " "), *ALIASES.get(name, ())):
            if label in STOP_LABELS:
                continue
            pattern = r"[\s_-]+".join(re.escape(part) for part in re.split(r"[\s_-]+", label))
            left = r"(?<![A-Za-z])" if label[0].isascii() else ""
            right = r"(?![A-Za-z0-9_])" if label[-1].isascii() else ""
            labels[left + pattern + right] = name
    for label, split in SPLIT_LABEL.items():
        labels[re.escape(label)] = f"{split}_size"
    return [(re.compile(pattern, re.I), name) for pattern, name in labels.items()]


def mask_match(match):
    return " " * len(match.group())


def clean_claims(text, identifiers):
    for pattern in NON_CLAIM:
        text = pattern.sub(mask_match, text)
    references = re.compile(r"(?<=[。.!?！？])\s*\[\d+(?:\s*[,;，–-]\s*\d+)*\]")
    text = references.sub(mask_match, text)
    for identifier in identifiers:
        pattern = r"(?<![A-Za-z0-9_.])" + re.escape(identifier) + r"(?![A-Za-z0-9_.])"
        text = re.sub(pattern, mask_match, text)
    return text


def nearby_parameter(text, start, end, labels, percentage):
    # Keep nearby labels local to clauses. Prefer labels that precede a value,
    # unless the following label is adjacent (e.g., "5 folds" or "重复 3 次").
    before = text[:start]
    after = text[end:]
    before = re.split(r"[;；!?！？。|]|\.(?=\s)", before)[-1][-60:]
    after = re.split(r"[;；!?！？。|]|\.(?=\s)", after)[0][:40]
    candidates = []
    for regex, name in labels:
        for match in regex.finditer(before):
            bridge = before[match.end():]
            if bridge.strip() and bridge.strip()[0] in ",，、":
                continue
            distance = len(bridge)
            candidates.append((distance, -len(match.group()), name))
        for match in regex.finditer(after):
            bridge = after[:match.start()]
            if re.fullmatch(r"[\s*_\x60()（）-]*(?:个|条|次|种|份)?[\s*_\x60()（）-]*", bridge):
                candidates.append((len(bridge) + 3, -len(match.group()), name))
    if not candidates:
        return ""
    name = min(candidates)[2]
    if percentage and name in {"train_size", "val_size", "test_size"}:
        name = name.removesuffix("_size") + "_ratio"
    return name


def chinese_number(word):
    if "十" in word:
        left, _, right = word.partition("十")
        if len(left) <= 1 and len(right) <= 1:
            return CHINESE.get(left, 1) * 10 + CHINESE.get(right, 0)
    elif len(word) == 1:
        return CHINESE.get(word)
    return None


def number_claims(body, evidence, inventory, errors, warnings):
    facts_by_name = {}
    for fact in evidence:
        facts_by_name.setdefault(fact["name"], []).append(fact)
    scoped_by_name = {}
    for fact in inventory["facts"]:
        if fact["scope"]:
            scoped_by_name.setdefault(fact["name"], []).append(fact)
    conflicts = {(item["name"], item["scope"]): item["evidence"] for item in inventory["conflicts"]}
    labels = aliases_for(evidence)
    identifiers = sorted({str(fact["value"]) for fact in evidence
                          if isinstance(fact["value"], str) and
                          re.fullmatch(r"[A-Za-z][\w.-]*\d[\w.-]*", fact["value"])},
                         key=lambda text: (-len(text), text))
    for line_no, raw in body:
        for assignment in TEXT_ASSIGNMENT.finditer(raw):
            name, _ = parameter_key((assignment["label"],))
            value = assignment["value"]
            if present(value) and not any(same_value(representation(value, name),
                                                     representation(fact["value"], name, fact["unit"]))
                                          for fact in facts_by_name.get(name, [])):
                errors.append({"code": "unsupported_named_value", "line_no": line_no,
                               "parameter": name, "value": value})
        anchors = []
        for anchor in INLINE_ANCHOR.finditer(raw):
            filename = anchor["file"].replace("\\", "/").removeprefix("./")
            digits = anchor["line"]
            location = int(digits) if len(digits) <= 8 else 0
            if not 1 <= location <= inventory.get("source_line_counts", {}).get(filename, 0):
                errors.append({"code": "inline_source_mismatch", "line_no": line_no, "source": anchor[0]})
            anchors.append((anchor.start(), filename, location))
        text = clean_claims(raw, identifiers)
        # Normalize the Unicode minus before scanning so scientific exponents are covered too.
        text = text.replace("−", "-")
        numbers = [(match.group("value").strip(), match.start(), match.end(), bool(match["percent"]))
                   for match in NUMERIC.finditer(text)]
        for sequence in re.finditer(r"\[\s*" + NUMBER + r"(?:\s*,\s*" + NUMBER + r")*\s*\]", text):
            if nearby_parameter(text, sequence.start(), sequence.end(), labels, False) != "seed":
                continue
            numbers = [item for item in numbers if not sequence.start() <= item[1] < sequence.end()]
            numbers.append((sequence[0], sequence.start(), sequence.end(), False))
        for match in WORD_NUMBER.finditer(text):
            label = nearby_parameter(text, match.start(), match.end(), labels, False)
            if label in UNITS.keys() | {"seed"}:
                preceding = text[max(0, match.start() - 8):match.start()]
                following = text[match.end():match.end() + 8]
                if not re.search(r"(?:重复|第|共|随机种子|种子|运行|[=:])\s*$", preceding) and not re.match(
                    r"\s*(?:次|个样本|轮|折|步|块|runs?\b|epochs?\b|samples?\b|folds?\b|steps?\b|seeds?\b)", following, re.I
                ):
                    continue
                word = match.group().casefold()
                value = ENGLISH.get(word) if word.isascii() else chinese_number(word)
                if value is not None:
                    numbers.append((str(value), match.start(), match.end(), False))
        for raw_value, start, end, has_percent in sorted(numbers, key=lambda item: item[1]):
            name = nearby_parameter(text, start, end, labels, has_percent)
            if raw_value.startswith("["):
                claim = tuple(representation(value, name) for value in raw_value[1:-1].split(","))
            else:
                claim = representation(raw_value, name, "%" if has_percent else "")
            match = []
            candidates = facts_by_name.get(name, []) if name else evidence
            clause_start = max((separator.end() for separator in CLAUSE_END.finditer(text, 0, start)), default=0)
            separator = CLAUSE_END.search(text, end)
            clause_end = separator.start() if separator else len(text)
            local_anchors = {(filename, location) for offset, filename, location in anchors
                             if clause_start <= offset < clause_end}
            if local_anchors:
                candidates = [fact for fact in candidates if (fact["source_file"], fact["line_no"]) in local_anchors]
            clause = text[clause_start:clause_end].casefold()
            scoped_facts = scoped_by_name.get(name, [])
            scopes = {fact["scope"] for fact in scoped_facts}
            mentioned = {scope for scope in scopes
                         if re.search(r"(?<![\w.-])" + re.escape(scope).replace("_", r"[\s_-]+")
                                      + r"(?![\w.-])", clause)}
            if mentioned:
                candidates = [fact for fact in candidates if fact["scope"] in mentioned]
            elif scoped_facts and RUN_REFERENCE.search(text[clause_start:clause_end]):
                candidates = []
            elif len(scopes) > 1 and not local_anchors and len({
                    str(representation(fact["value"], fact["name"], fact["unit"])) for fact in scoped_facts}) > 1:
                errors.append({"code": "ambiguous_run_scope", "line_no": line_no, "parameter": name or None})
            for fact in candidates:
                actual = representation(fact["value"], fact["name"], fact["unit"])
                values = actual if isinstance(actual, tuple) and not isinstance(claim, tuple) else (actual,)
                if any(same_value(claim, candidate) for candidate in values):
                    match.append(fact)
            if not match:
                errors.append({"code": "unsupported_number", "line_no": line_no,
                               "value": raw_value + ("%" if has_percent else ""), "parameter": name or None})
                continue
            if not name:
                warnings.append({"code": "ambiguous_number_context", "line_no": line_no, "value": raw_value,
                                 "candidate_parameters": sorted({fact["name"] for fact in match})})
            window = re.split(r"[,，、]", text[max(clause_start, start - 40):start])[-1]
            if name and not QUALIFIER.search(window):
                suspect = []
                for fact in match:
                    group = conflicts.get((fact["name"], fact["scope"]), [])
                    suspect.append(fact["source_kind"] != "observed" and (
                        OBSERVED.search(window) or (fact["source_kind"] in {"config", "code_default", "code"}
                        and any(item["source_kind"] == "observed" for item in group))))
                if all(suspect):
                    errors.append({"code": "configured_value_claimed_as_observed", "line_no": line_no,
                                   "parameter": name, "value": raw_value})


JSON_TYPES = {"string": str, "object": dict, "array": list, "integer": int,
              "number": (int, float), "boolean": bool, "null": type(None)}


def json_type(value, kind):
    if kind in {"integer", "number"} and isinstance(value, bool):
        return False
    return isinstance(value, JSON_TYPES[kind])


def check_contract(contract, result, errors, prefix=""):
    """Check declared object fields, dotted paths and basic JSON Schema types."""
    field_name = prefix.rstrip(".")

    def unrecognized():
        errors.append({"code": "contract_spec_unrecognized", "field": field_name})

    def check_path(path, spec=None, required=True):
        parts = path.split(".")
        current = result
        for index, part in enumerate(parts):
            remaining = ".".join(parts[index:])
            if isinstance(current, dict) and remaining in current:
                current = current[remaining]
                break
            if not isinstance(current, dict) or part not in current:
                if required:
                    errors.append({"code": "contract_field_missing", "field": prefix + path})
                return
            current = current[part]
        if isinstance(spec, str) and spec in JSON_TYPES:
            spec = {"type": spec}
        if isinstance(spec, dict):
            check_contract(spec, current, errors, prefix + path + ".")

    def check_fields(fields, required=True):
        if isinstance(fields, list):
            for field in fields:
                if isinstance(field, str):
                    check_path(field)
                elif isinstance(field, dict) and isinstance(field.get("name"), str):
                    check_path(field["name"], field, required=field.get("required") is not False)
                else:
                    unrecognized()
        elif isinstance(fields, dict):
            for field, spec in fields.items():
                check_path(field, spec, required)
        else:
            unrecognized()

    if isinstance(contract, (list, str)):
        check_fields([contract] if isinstance(contract, str) else contract)
        return
    if not isinstance(contract, dict):
        unrecognized()
        return
    kind = contract.get("type")
    if "type" in contract:
        kinds = kind if isinstance(kind, list) else [kind]
        if not kinds or any(not isinstance(item, str) or item not in JSON_TYPES for item in kinds):
            unrecognized()
            return
        if not any(json_type(result, item) for item in kinds):
            errors.append({"code": "contract_type", "field": field_name, "expected": kind})
            return
    if "const" in contract and not json_equal(result, contract["const"]):
        errors.append({"code": "contract_const", "field": field_name})
    if "enum" in contract:
        options = contract["enum"]
        if not isinstance(options, list) or not options:
            unrecognized()
        elif not any(json_equal(result, option) for option in options):
            errors.append({"code": "contract_enum", "field": field_name})
    if "items" in contract:
        if not isinstance(contract["items"], dict):
            unrecognized()
        elif isinstance(result, list):
            for index, item in enumerate(result):
                check_contract(contract["items"], item, errors, prefix + str(index) + ".")
    structural = {"required", "required_fields", "fields", "properties"}
    metadata = {"type", "title", "description", "format", "items", "additionalProperties", "enum", "const",
                "default", "name", "schema", "$schema", "$id", "examples", "example", "output_file"}
    for key in sorted((structural - {"properties"}) & contract.keys()):
        fields = contract[key]
        if not isinstance(fields, bool):
            check_fields(fields)
        elif key != "required" or not prefix:
            unrecognized()
    if "properties" in contract:
        if isinstance(contract["properties"], dict):
            if isinstance(result, dict):
                check_fields(contract["properties"], required=False)
        else:
            unrecognized()
    if "schema" in contract:
        check_contract(contract["schema"], result, errors, prefix)
    extra = {key: spec for key, spec in contract.items() if key not in structural | metadata}
    if not set(contract).intersection(structural | metadata):
        check_fields(extra)
    elif extra:
        unrecognized()
    if "additionalProperties" in contract and isinstance(result, dict):
        allowed = contract.get("properties", {})
        if not isinstance(allowed, dict):
            return
        additional = contract["additionalProperties"]
        for key in sorted(result.keys() - allowed.keys()):
            if additional is False:
                errors.append({"code": "contract_additional_field", "field": prefix + key})
            elif isinstance(additional, dict):
                check_contract(additional, result[key], errors, prefix + key + ".")
        if not isinstance(additional, (bool, dict)):
            unrecognized()


def json_equal(left, right):
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right))
    return same_value(left, right)


def check_result_evidence(result, inventory, evidence, gaps, errors):
    status = result.get("status")
    if status not in ("success", "partial", "undetermined"):
        errors.append({"code": "result_status_invalid"})
    reason = result.get("status_reason")
    if not isinstance(reason, str) or not present(reason) or NO_CONTENT.fullmatch(reason.strip()) or NO_GAPS.fullmatch(reason):
        errors.append({"code": "result_status_reason_missing"})
    has_gaps = any(not NO_GAPS.fullmatch(text) for _, text in gaps)
    if status == "success" and (inventory["gaps"] or not inventory["facts"] or has_gaps or result.get("gaps")):
        errors.append({"code": "result_success_with_unresolved_evidence"})
    if status == "partial" and not inventory["facts"] and not any(inventory.get("source_line_counts", {}).values()):
        errors.append({"code": "result_partial_without_materials"})
    rows = result.get("parameter_sources")
    if not isinstance(rows, list):
        return
    if not rows and evidence:
        errors.append({"code": "result_parameter_sources_empty"})
    for index, row in enumerate(rows):
        required = ("name", "unit", "scope", "source_file")
        if (not isinstance(row, dict)
                or any(not isinstance(row.get(key), str) or not row[key].strip() for key in required)
                or type(row.get("line_no")) is not int or not present(row.get("value"))
                or not matching_facts(inventory, row["name"], row["value"], row["unit"],
                                      row["scope"], row["source_file"], row["line_no"])):
            errors.append({"code": "result_source_mismatch", "field": f"parameter_sources.{index}"})


def verify(draft, case, result, inventory):
    errors, warnings = [], []
    sections, body = headings_and_lines(draft)
    for name in ("method", "settings", "parameters", "data", "controls", "reproducibility", "limitations"):
        if not sections.get(name):
            errors.append({"code": "section_missing_or_empty", "section": name})
    gaps = sections.get("gaps", [])
    if not gaps:
        errors.append({"code": "gap_list_missing"})
    elif inventory["gaps"] and any(NO_GAPS.fullmatch(text) for _, text in gaps):
        errors.append({"code": "gap_list_conflicts_with_evidence"})
    if not inventory["facts"]:
        warnings.append({"code": "no_extractable_evidence"})
    evidence = read_source_table(sections.get("sources", []), inventory, errors)
    if not evidence and (inventory["facts"] or not gaps):
        errors.append({"code": "no_verified_source_rows"})
    number_claims(body, evidence, inventory, errors, warnings)
    if not isinstance(case, dict) or not isinstance(result, dict):
        errors.append({"code": "json_objects_required"})
    else:
        if not present(case.get("case_id")) or type(case.get("case_id")) is not type(result.get("case_id")) or case["case_id"] != result["case_id"]:
            errors.append({"code": "case_id_mismatch"})
        if "output_contract" not in case:
            errors.append({"code": "input_output_contract_missing"})
        else:
            check_contract(case["output_contract"], result, errors)
        check_result_evidence(result, inventory, evidence, gaps, errors)
    return {"status": "failed" if errors else "passed", "verified_source_rows": len(evidence),
            "errors": errors, "warnings": warnings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("draft", "case", "result", "input-dir"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--output", type=Path, help="UTF-8 verification JSON (default: stdout)")
    args = parser.parse_args()
    try:
        draft = args.draft.read_text(encoding="utf-8-sig")
        case = load_json(args.case)
        result = load_json(args.result)
        excluded = (args.draft, args.case, args.result, args.output)
        report = verify(draft, case, result, fact_inventory(args.input_dir, excluded))
    except (OSError, ValueError, RecursionError) as exc:
        report = {"status": "failed", "errors": [{"code": "input_unreadable", "reason": type(exc).__name__}],
                  "warnings": [], "verified_source_rows": 0}
    data = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(data, encoding="utf-8")
    else:
        print(data, end="")
    return int(report["status"] != "passed")


def load_json(path):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def finite_float(token):
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("non-finite JSON value")
        return value

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object,
                      parse_float=finite_float, parse_constant=finite_float)


if __name__ == "__main__":
    sys.exit(main())
