"""Build a deterministic literature matrix and manuscript evidence index."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re


DIMENSIONS = {
    "problem": ("problem", "problem_setting", "研究问题", "问题设定"),
    "method": ("method", "method_route", "approach", "方法", "方法路线"),
    "dataset": ("dataset", "datasets", "数据集"),
    "metric": ("metric", "metrics", "指标", "评价指标"),
}
FACT_KINDS = {"method", "result", "experiment", "figure", "table"}
CITE_KEY = r"[\w][\w.:/+?-]*"


def clean(value):
    return value.strip() if isinstance(value, str) else ""


def values(value):
    items = value if isinstance(value, list) else [value]
    return list(dict.fromkeys(clean(item) for item in items if clean(item)))


def first(record, *names):
    return next((record[name] for name in names if record.get(name)), None)


def read_json(path):
    return parse_json(path.read_text(encoding="utf-8-sig"))


def parse_json(text):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON field {key!r}")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f"invalid JSON constant {value}")

    return json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)


def write_json(path, data):
    content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if path is None:
        print(json.dumps(data, ensure_ascii=True, indent=2))
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def bib_value(text, start):
    """Read one balanced braced, quoted, or bare BibTeX value."""
    opener = text[start]
    if opener not in '{"':
        match = re.match(r"[^\s,#})]+", text[start:])
        if match is None:
            raise ValueError("missing BibTeX field value")
        return match[0], start + len(match[0])
    depth = int(opener == "{")
    escaped = False
    for pos in range(start + 1, len(text)):
        char = text[pos]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if opener == "{" and depth == 0:
                return text[start + 1:pos], pos + 1
        elif char == '"' and opener == '"' and depth == 0:
            return text[start + 1:pos], pos + 1
    raise ValueError("unclosed BibTeX field")


def parse_bibtex(text):
    position = 0
    records = []
    while entry := re.search(r"@(\w+)\s*([({])", text[position:]):
        kind, opener = entry.groups()
        start = position + entry.end()
        closer = "}" if opener == "{" else ")"
        if kind.lower() in {"comment", "preamble", "string"}:
            if opener == "{":
                _, position = bib_value(text, start - 1)
            else:
                end = text.find(")", start)
                if end < 0:
                    raise ValueError("unclosed BibTeX directive")
                position = end + 1
            continue
        key = re.match(rf"\s*({CITE_KEY})\s*,", text[start:])
        if key is None:
            raise ValueError("invalid BibTeX entry key")
        record = {"cite_key": key[1]}
        position = start + key.end()
        while True:
            while position < len(text) and text[position] in " \t\n\r,":
                position += 1
            if position < len(text) and text[position] == closer:
                position += 1
                break
            field = re.match(r"([\w-]+)\s*=\s*", text[position:])
            if field is None or position + field.end() >= len(text):
                raise ValueError(f"invalid BibTeX field in {key[1]}")
            name = field[1].lower()
            position += field.end()
            if name in record:
                raise ValueError(f"duplicate BibTeX field {name} in {key[1]}")
            if text[position] not in '{"' and not re.match(r"\d+(?=\s*[,})])", text[position:]):
                raise ValueError(f"expand BibTeX macros before indexing {key[1]}")
            record[name], position = bib_value(text, position)
            delimiter = re.match(r"\s*", text[position:]).end() + position
            if text[delimiter:delimiter + 1] not in (",", closer):
                raise ValueError(f"unsupported BibTeX field expression in {key[1]}")
        records.append(record)
    return records


def parse_literature_markdown(text):
    records = []
    record = None
    for line in text.splitlines():
        header = re.fullmatch(rf"\s*#{{2,6}}\s+`?({CITE_KEY})`?\s*", line)
        if header:
            record = {"cite_key": header[1], "limitations": []}
            records.append(record)
            continue
        field = re.fullmatch(r"\s*[-*]\s+([^:：]+)[:：]\s*(.+)", line)
        if field is None or record is None:
            continue
        name, content = field.groups()
        if name.strip() in {"limitation", "局限"}:
            parts = [part.strip() for part in content.split("|", 2)]
            if len(parts) == 3:
                record["limitations"].append(dict(zip(("id", "locator", "excerpt"), parts)))
        else:
            name = name.strip()
            if name in record:
                raise ValueError(f"duplicate Markdown field {name} in {record['cite_key']}")
            record[name] = content.strip()
    return records


def unpack(payload, *names):
    if isinstance(payload, dict):
        for name in names:
            if name in payload:
                return payload[name]
        return [payload]
    return payload


def locator_entries(records, kind_field, index_prefix):
    """Keep every located excerpt and reject ambiguous local identifiers."""
    entries = []
    counts = Counter()
    for position, record in enumerate(records, 1):
        if not isinstance(record, dict):
            continue
        identifier = clean(first(record, kind_field or "limitation_id", "id"))
        identifier = identifier or f"{index_prefix}{position}"
        counts[identifier] += 1
        locator = clean(record.get("locator"))
        excerpt = clean(first(record, "excerpt", "quote", "fact"))
        if not locator or not excerpt:
            continue
        kind = clean(record.get("kind")) if kind_field else ""
        if kind_field and kind not in FACT_KINDS:
            continue
        entry = {"id": identifier, "locator": locator, "excerpt": excerpt}
        if kind_field:
            entry["kind"] = kind
        elif topic := clean(record.get("topic")):
            entry["topic"] = topic
        entries.append(entry)
    return [entry for entry in entries if counts[entry["id"]] == 1], counts


def normalize_record(record):
    key = clean(first(record, "cite_key", "key", "id"))
    if not re.fullmatch(CITE_KEY, key):
        raise ValueError("missing or invalid cite_key")
    authors = first(record, "authors", "author")
    if isinstance(authors, str):
        authors = re.split(r"\s+and\s+", authors, flags=re.I)
    year = record.get("year")
    year = str(year) if type(year) is int else clean(year)
    venue = clean(first(record, "venue", "journal", "booktitle", "publisher", "source"))
    normalized = {
        "cite_key": key,
        "title": clean(record.get("title")),
        "authors": values(authors),
        "year": year,
        "venue": venue,
        "source": clean(record.get("source")),
    }
    for dimension, names in DIMENSIONS.items():
        normalized[dimension] = values(first(record, *names))
    limitations = record.get("limitations", [])
    if isinstance(limitations, str):
        limitations = [limitations]
    if not isinstance(limitations, list):
        raise ValueError(f"{key} limitations must be a list or text")
    normalized["limitations"], _ = locator_entries(limitations, None, "L")
    normalized["unlocated_limitations"] = values(limitations)
    normalized["unindexed_limitation_count"] = len(limitations) - len(normalized["limitations"])
    return normalized


def manuscript_markdown(text, source):
    facts = []
    headings = []
    fence = ""
    for lineno, line in enumerate(text.splitlines(), 1):
        content = line.strip()
        if marker := re.match(r"^`{3,}|^~{3,}", content):
            if not fence:
                fence = marker[0]
            elif re.fullmatch(re.escape(fence[0]) + r"{%d,}" % len(fence), content):
                fence = ""
            continue
        if fence:
            continue
        if header := re.match(r"^(#{1,6})\s+(.+)", content):
            depth, heading = len(header[1]), header[2]
            while headings and headings[-1][0] >= depth:
                headings.pop()
            kind = ""
            excluded = re.search(
                r"\b(?:related work|background|future|planned|expected|hypotheses)\b"
                r"|相关工作|研究背景|未来|计划|预期", heading, flags=re.I,
            )
            for pattern, candidate in (
                (r"\b(?:methods?|methodology|approach(?:es)?)\b|方法|算法", "method"),
                (r"\bresults?\b|结果", "result"),
                (r"\b(?:experiments?|evaluation)\b|实验|评估", "experiment"),
            ):
                if re.search(pattern, heading, flags=re.I):
                    kind = candidate
                    break
            inherited = headings[-1][2] if headings else ""
            headings.append((depth, heading, "excluded" if excluded or inherited == "excluded"
                             else kind or inherited))
            continue
        fact_kind = headings[-1][2] if headings else ""
        if fact_kind == "excluded":
            continue
        if re.match(r"^(?:\*\*)?(?:figure|fig\.|图)\s*[\d一二三四]", content, flags=re.I):
            fact_kind = "figure"
        elif re.match(r"^(?:\*\*)?(?:table|表)\s*[\d一二三四]", content, flags=re.I):
            fact_kind = "table"
        if content and fact_kind and re.search(r"[\w]", content):
            heading = " / ".join(item[1] for item in headings)
            facts.append({
                "evidence_id": f"{source}:L{lineno}",
                "kind": fact_kind,
                "locator": f"{heading} · L{lineno}" if heading else f"L{lineno}",
                "excerpt": content,
            })
    return facts


def build_index(case, literature_inputs=(), manuscript_inputs=(), input_issues=()):
    records_by_key = defaultdict(list)
    evidence = {}
    fact_counts = Counter()
    issues = list(input_issues)
    for source, payload in literature_inputs:
        records = unpack(payload, "literature", "records", "references", "papers", "notes")
        if not isinstance(records, list):
            issues.append(f"{source}: literature records must be a list")
            continue
        for position, record in enumerate(records, 1):
            try:
                if not isinstance(record, dict):
                    raise ValueError("expected an object")
                normalized = normalize_record(record)
                key = normalized["cite_key"]
                if normalized["unindexed_limitation_count"]:
                    issues.append(f"{source}: {key} has limitations without unique source anchors")
                records_by_key[key].append({**normalized, "input_file": source})
            except ValueError as error:
                issues.append(f"{source}: literature record {position}: {error}")
    records = {}
    for key, candidates in sorted(records_by_key.items()):
        merged = {}
        for candidate in candidates:
            for name, value in candidate.items():
                if name in {"input_file", "unindexed_limitation_count"}:
                    continue
                if value and name in merged and merged[name] != value:
                    issues.append(f"conflicting {name} for cite_key {key}")
                    break
                if value:
                    merged[name] = value
            else:
                continue
            break
        else:
            records[key] = {**candidates[0], **merged}
            records[key]["input_files"] = list(dict.fromkeys(item["input_file"] for item in candidates))
            records[key]["source"] = records[key]["source"] or records[key]["venue"]
            if not all(records[key][name] for name in ("authors", "year", "source")):
                issues.append(f"{key}: missing author/year/source metadata")
    for source, payload in manuscript_inputs:
        if isinstance(payload, str):
            payload = manuscript_markdown(payload, source)
        facts = unpack(payload, "evidence", "facts", "manuscript_evidence")
        if not isinstance(facts, list):
            issues.append(f"{source}: manuscript facts must be a list")
            continue
        entries, counts = locator_entries(facts, "evidence_id", f"{source}:E")
        fact_counts.update(counts)
        if len(entries) != len(facts) or not entries:
            issues.append(f"{source}: manuscript contains missing, ambiguous or unindexed anchors")
        for entry in entries:
            evidence[entry["id"]] = {**entry, "source": source}
    for identifier, count in fact_counts.items():
        if count > 1:
            evidence.pop(identifier, None)
            issues.append(f"ambiguous evidence_id {identifier}")

    groups = []
    for dimension in (*DIMENSIONS, "limitation"):
        buckets = defaultdict(list)
        for key, record in records.items():
            labels = record.get(dimension, [])
            if dimension == "limitation":
                labels = [entry.get("topic", entry["excerpt"]) for entry in record["limitations"]]
            for label in dict.fromkeys(labels):
                buckets[label].append(key)
        for label, keys in sorted(buckets.items()):
            groups.append({
                "id": f"G{len(groups) + 1}",
                "dimension": dimension,
                "label": label,
                "reason": f"Explicitly supplied {dimension}: {label}",
                "cite_keys": keys,
            })
    if not records:
        issues.append("no usable literature records")
    elif not groups:
        issues.append("literature records contain no grouping dimensions or located limitations")
    if not evidence:
        issues.append("no usable manuscript evidence")
    if not case.get("case_id"):
        issues.append("case_id missing")
    if "output_contract" not in case:
        issues.append("output_contract missing")
    elif not isinstance(case["output_contract"], (dict, list)):
        issues.append("output_contract must be an object or field list")
    return {
        "case_id": case.get("case_id"),
        "output_contract": case.get("output_contract"),
        "status": "indeterminate" if not (records or evidence) else "partial" if issues else "success",
        "issues": list(dict.fromkeys(issues)),
        "literature": records,
        "groups": groups,
        "evidence": evidence,
    }


def load_sources(paths, role, issues, reserved_names=()):
    # Preserve simple filenames except where they would identify multiple inputs.
    paths = list(dict.fromkeys(path.resolve() for path in paths))
    names = Counter(path.name.casefold() for path in paths)
    reserved = {name.casefold() for name in reserved_names}
    taken = set(names) | reserved
    for position, path in enumerate(paths, 1):
        source = path.name
        if names[source.casefold()] > 1 or source.casefold() in reserved:
            source = f"{position}:{source}"
            while source.casefold() in taken:
                source = f"{position}:{source}"
            taken.add(source.casefold())
        try:
            text = path.read_text(encoding="utf-8-sig")
            suffix = path.suffix.lower()
            if suffix == ".json":
                payload = parse_json(text)
            elif role == "manuscript" and suffix in {".md", ".txt"}:
                payload = text
            elif role == "literature" and suffix in {".bib", ".bibtex"}:
                payload = parse_bibtex(text)
            elif role == "literature" and suffix in {".md", ".markdown"}:
                payload = parse_literature_markdown(text)
            else:
                raise ValueError("unsupported input format; provide UTF-8 text or located notes")
            if not payload:
                issues.append(f"{source}: empty or no recognizable {role} records")
            yield source, payload
        except (OSError, ValueError) as error:
            detail = type(error).__name__ if isinstance(error, OSError) else str(error)
            issues.append(f"{source}: {detail}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--literature", type=Path, action="append", default=[])
    parser.add_argument("--manuscript", type=Path, action="append", default=[])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    issues = []
    try:
        case = read_json(args.case)
        if not isinstance(case, dict):
            raise ValueError("case JSON must be an object")
    except (OSError, ValueError) as error:
        issues.append(f"{args.case.name}: {type(error).__name__}")
        case = {}
    literature = list(load_sources(args.literature, "literature", issues, [args.case.name]))
    manuscript = list(load_sources(args.manuscript, "manuscript", issues, [args.case.name]))
    for name in ("literature", "literature_records", "references"):
        if isinstance(case.get(name), (list, dict)):
            literature.append((args.case.name, case[name]))
    for name in ("manuscript", "manuscript_evidence"):
        if isinstance(case.get(name), (list, dict)):
            manuscript.append((args.case.name, case[name]))
    write_json(args.output, build_index(case, literature, manuscript, issues))


if __name__ == "__main__":
    main()
