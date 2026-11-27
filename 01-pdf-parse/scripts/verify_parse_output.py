#!/usr/bin/env python3
"""Check a result against its case contract and one or more PDF inventories."""

import argparse
from collections import Counter, defaultdict
from html.parser import HTMLParser
from itertools import chain
import json
import math
from pathlib import Path
import re
import sys


ANCHOR = re.compile(r"p([1-9][0-9]*)_b[1-9][0-9]*\Z")
STATUSES = {"success", "partial", "indeterminate", "refused"}
PAGE_STATES = {"readable", "partial", "unreadable", "unprocessed"}
CONTENT_FIELDS = {
    "text", "content", "body", "paragraph", "paragraphs", "transcription", "markdown", "html",
    "quote", "excerpt", "rows", "cells", "blocks", "sections", "tables", "equation", "equations",
    "formula", "formulas", "caption", "captions", "footnote", "footnotes", "references",
    "title", "heading", "section", "section_title", "paragraph_text", "value", "summary",
}
JSON_TYPES = {
    "object": lambda value: isinstance(value, dict),
    "array": lambda value: isinstance(value, list),
    "string": lambda value: isinstance(value, str),
    "integer": lambda value: type(value) is int,
    "number": lambda value: type(value) in (int, float),
    "boolean": lambda value: isinstance(value, bool),
    "null": lambda value: value is None,
}
SCHEMA_KEYS = {
    "$schema", "$id", "$defs", "type", "properties", "required", "description", "title",
    "additionalProperties", "examples",
}
MISSING = object()


def read_json(path, require_object=True):
    def unique_keys(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"duplicate JSON key: {key}")
            obj[key] = value
        return obj

    def reject_constant(value):
        raise ValueError(f"invalid JSON constant: {value}")

    value = json.loads(path.read_text(encoding="utf-8-sig"),
                       object_pairs_hook=unique_keys, parse_constant=reject_constant)
    if require_object and not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def contract_fields(contract):
    if isinstance(contract, list):
        for item in contract:
            if isinstance(item, str) and item:
                yield item, None
            elif isinstance(item, dict) and isinstance(item.get("name", item.get("field")), str):
                yield item.get("name", item.get("field")), item
            else:
                raise ValueError("field list must contain names or name/field descriptors")
        return
    if not isinstance(contract, dict):
        raise ValueError("expected a field list, mapping or JSON Schema object")
    if "properties" in contract or ("required" in contract and set(contract) <= SCHEMA_KEYS):
        props = contract.get("properties", {})
        required = contract.get("required", [])
        if (not isinstance(props, dict) or not isinstance(required, list)
                or not all(isinstance(key, str) and key for key in required)):
            raise ValueError("invalid properties or required field list")
        for key in dict.fromkeys([*props, *required]):
            yield key, props.get(key)
    elif set(contract) in ({"fields"}, {"required_fields"}):
        yield from contract_fields(next(iter(contract.values())))
    else:
        yield from contract.items()


def get_field(data, name):
    if name in data:
        return data[name]
    for component in name.split("."):
        if not isinstance(data, dict) or component not in data:
            return MISSING
        data = data[component]
    return data


def is_int(value):
    return type(value) is int


def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def inline_content(value):
    # Nested objects carry their own evidence. Scalar entries belong to this record.
    if isinstance(value, list):
        return any(inline_content(item) for item in value)
    return nonblank(value) or type(value) in (int, float, bool)


def valid_bbox(value):
    return (isinstance(value, list) and len(value) == 4
            and all(is_int(item) or type(item) is float and math.isfinite(item) for item in value)
            and value[0] <= value[2] and value[1] <= value[3])


def covers_page(value, page):
    return isinstance(value, list) and all(is_int(item) for item in value) and value == [page, page]


def record_anchors(record):
    anchors = [record["block_id"]] if "block_id" in record else []
    if isinstance(record.get("block_ids"), list):
        anchors.extend(record["block_ids"])
    return anchors


def schema_check(value, schema, path, error):
    if isinstance(schema, str) and schema in JSON_TYPES:
        schema = {"type": schema}
    if not isinstance(schema, dict):
        return
    types = schema.get("type")
    if isinstance(types, str):
        types = [types]
    if isinstance(types, list):
        recognized = [JSON_TYPES[item] for item in types if isinstance(item, str) and item in JSON_TYPES]
        if recognized and not any(check(value) for check in recognized):
            error("contract_type_mismatch", path, types)
            return
    if isinstance(value, float) and not math.isfinite(value):
        error("contract_nonfinite_number", path)
    if isinstance(schema.get("enum"), list) and value not in schema["enum"]:
        error("contract_enum_mismatch", path)
    if "const" in schema and value != schema["const"]:
        error("contract_const_mismatch", path)
    if isinstance(value, dict):
        if isinstance(required := schema.get("required"), list):
            for key in required:
                if isinstance(key, str) and key not in value:
                    error("missing_contract_field", f"{path}.{key}")
        if isinstance(properties := schema.get("properties"), dict):
            for key in value.keys() & properties.keys():
                schema_check(value[key], properties[key], f"{path}.{key}", error)
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            schema_check(item, schema["items"], f"{path}[{index}]", error)


def check_table(table, path, error):
    rows = table.get("rows")
    if (not isinstance(rows, list) or not rows or not isinstance(rows[0], list) or not rows[0]
            or any(not isinstance(row, list) or len(row) != len(rows[0])
                   or any(cell is not None and not isinstance(cell, str) for cell in row) for row in rows)):
        error("invalid_table_grid", path)
        return
    width = len(rows[0])
    occupied = set()
    covered = set()
    expected_spans = Counter()

    def position(cell):
        if isinstance(cell, dict):
            row, col = cell.get("row"), cell.get("column")
            if is_int(row) and is_int(col) and 0 <= row < len(rows) and 0 <= col < width:
                return row, col
        return None

    for field in ("merged_cells", "uncertain_cells"):
        if not isinstance(table.get(field), list):
            error("missing_table_cell_metadata", f"{path}.{field}")
            return
    for cell in table["merged_cells"]:
        origin = position(cell)
        rowspan = cell.get("rowspan") if origin is not None else None
        colspan = cell.get("colspan") if origin is not None else None
        if (origin is None or not is_int(rowspan) or not is_int(colspan)
                or not 1 <= rowspan <= len(rows) - origin[0] or not 1 <= colspan <= width - origin[1]
                or (rowspan, colspan) == (1, 1)):
            error("invalid_table_merge", path)
            continue
        row, col = origin
        area = {(r, c) for r in range(row, row + rowspan) for c in range(col, col + colspan)}
        placeholders = area - {origin}
        if occupied & area or any(rows[r][c] is not None for r, c in placeholders):
            error("invalid_table_merge", path)
            continue
        occupied.update(area)
        covered.update(placeholders)
        expected_spans[rowspan, colspan] += 1
    uncertain = set()
    for cell in table["uncertain_cells"]:
        point = position(cell)
        if point is None or point in covered or point in uncertain:
            error("invalid_uncertain_table_cell", path)
        else:
            uncertain.add(point)
    if any(value is None and (r, c) not in covered | uncertain
           for r, row in enumerate(rows) for c, value in enumerate(row)):
        error("unexplained_null_table_cell", path)
    header = table.get("header_row")
    if header is not None and (not is_int(header) or not 0 <= header < len(rows)):
        error("invalid_table_header_row", path)
    markdown = table.get("markdown")
    if not nonblank(markdown):
        error("missing_markdown_table", path)
    else:
        def split_row(line):
            line = line.strip().removeprefix("|")
            if not line.endswith(r"\|"):
                line = line.removesuffix("|")
            return [cell.strip() for cell in re.split(r"(?<!\\)\|", line)]

        lines = [line for line in markdown.splitlines() if line.strip()]
        for index, line in enumerate(lines[1:], start=1):
            fields = split_row(line)
            if len(fields) == width and all(re.fullmatch(r":?-{3,}:?", cell) for cell in fields):
                # A detected header can replace one grid row. Generic column labels add a row.
                allowed_body_rows = {len(rows)} if header is None else {len(rows), len(rows) - 1}
                if (len(lines) - index - 1 in allowed_body_rows
                        and all(len(split_row(row)) == width for row in [lines[index - 1], *lines[index + 1:]])):
                    break
        else:
            error("invalid_markdown_table", path)

    class TableHTML(HTMLParser):
        def __init__(self):
            super().__init__()
            self.tables = 0
            self.cells = 0
            self.rows = 0
            self.spans = Counter()

        def handle_starttag(self, tag, attrs):
            if tag == "table":
                self.tables += 1
            elif tag == "tr":
                self.rows += 1
            elif tag in {"td", "th"}:
                self.cells += 1
                attrs = dict(attrs)
                span = tuple(int(attrs.get(axis, "1")) for axis in ("rowspan", "colspan"))
                if span != (1, 1):
                    self.spans[span] += 1

    html = TableHTML()
    try:
        if nonblank(table.get("html")):
            html.feed(table["html"])
            html.close()
        if (html.tables != 1 or html.rows != len(rows) or html.spans != expected_spans
                or html.cells != width * len(rows) - len(covered)):
            raise ValueError("inconsistent HTML table dimensions or spans")
    except (ValueError, TypeError):
        error("invalid_html_table", path)


def walk(value, path="$", source=None, page=None, skip=()):
    if isinstance(value, dict):
        if "source_id" in value and source is not None and value["source_id"] != source:
            page = None
        source = value.get("source_id", source)
        page = value.get("pdf_page", value.get("page", page))
        yield value, path, source, page
        for key, item in value.items():
            if key not in skip:
                yield from walk(item, f"{path}.{key}", source, page)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from walk(item, f"{path}[{index}]", source, page)
    elif isinstance(value, str):
        yield value, path, source, page


def read_companions(result, audit, output_root, error):
    inventory_path = "$.parse_audit.companions"
    companions = audit.get("companions", [])
    if not isinstance(companions, list):
        error("invalid_companion_list", inventory_path)
        return [], False
    listed = set()
    structured = []
    has_markdown = False
    for name in companions:
        if not nonblank(name) or Path(name).is_absolute():
            error("invalid_companion_path", inventory_path, name)
            continue
        path = (output_root / name).resolve()
        if (not path.is_relative_to(output_root) or path.suffix.lower() not in {".md", ".json"}
                or path in listed or ".." in Path(name).parts or path == output_root / "result.json"):
            error("invalid_companion_path", inventory_path, name)
            continue
        listed.add(path)
        try:
            if path.suffix.lower() == ".json":
                structured.append((read_json(path, require_object=False), name))
            else:
                if not path.read_text(encoding="utf-8").strip():
                    raise ValueError("empty companion")
                has_markdown = True
        except (OSError, ValueError) as exc:
            error("invalid_or_missing_companion", inventory_path, type(exc).__name__)
    for field in ("document_file", "tables_file"):
        name = result.get(field)
        if nonblank(name) and (Path(name).is_absolute() or ".." in Path(name).parts
                               or (output_root / name).resolve() not in listed):
            error("missing_companion_listing", f"$.{field}", name)
    return structured, has_markdown


def verify(result, case, manifests, output_root):
    errors = []
    warnings = []
    metrics = {"contract_fields": 0, "contract_fields_present": 0, "sources": {}}

    def error(code, path, detail=None):
        item = {"code": code, "path": path}
        if detail is not None:
            item["detail"] = detail
        errors.append(item)

    case_id = result.get("case_id")
    fields = {}
    if not (is_int(case_id) or isinstance(case_id, str) and case_id.strip()):
        error("missing_or_invalid_case_id", "$.case_id")
    if case is not None:
        if "case_id" not in case:
            error("case_missing_case_id", "case.json")
        elif type(case_id) is not type(case["case_id"]) or case_id != case["case_id"]:
            error("case_id_mismatch", "$.case_id")
        try:
            fields = dict(contract_fields(case.get("output_contract")))
            metrics["contract_fields"] = len(fields)
            for key, schema in fields.items():
                value = get_field(result, key)
                if value is MISSING:
                    error("missing_contract_field", f"$.{key}")
                else:
                    metrics["contract_fields_present"] += 1
                    schema_check(value, schema, f"$.{key}", error)
        except ValueError as exc:
            error("unsupported_output_contract", "case.json.output_contract", str(exc))

    sources = {}
    pages = {}
    active = {}
    boundaries = {}
    repeated = defaultdict(set)
    for manifest in manifests:
        source = manifest.get("source_id")
        if not nonblank(source) or source in sources:
            error("invalid_or_duplicate_source_id", "layout.source_id")
            continue
        count = manifest.get("page_count")
        if count is not None and (not is_int(count) or count < 0):
            error("invalid_manifest_page_count", "layout.page_count", source)
            continue
        sources[source] = manifest
        for item in manifest["pages"]:
            number = item["page"]
            key = (source, number)
            if not is_int(number) or count is None or not 1 <= number <= count or key in pages:
                error("invalid_or_duplicate_manifest_page", "layout.pages", [source, number])
                continue
            pages[key] = item
            active[key] = {block["block_id"] for block in item["blocks"]}
            boundaries[key] = {
                region["block_id"]: region for region in item.get("unreadable_regions", [])
                if region.get("block_id")
            }
            if (item["status"] not in PAGE_STATES
                    or bool(active[key]) != (item["status"] in {"readable", "partial"})
                    or item["status"] == "readable" and boundaries[key]):
                error("inconsistent_manifest_page_status", "layout.pages", [source, number])
            ids = [block["block_id"] for group in ("blocks", "unreadable_regions", "removed_marginalia")
                   for block in item.get(group, [])]
            if (len(ids) != len(set(ids)) or any(
                    not isinstance(anchor, str) or not (match := ANCHOR.fullmatch(anchor))
                    or match[1] != str(number) for anchor in ids)):
                error("invalid_or_duplicate_manifest_block", "layout.pages", [source, number])
            for block in item.get("removed_marginalia", []):
                if block.get("marginalia_reason") == "repeated_margin_text":
                    normalized = " ".join(block["text"].split()).casefold()
                    repeated[normalized].add(source)

    if case is not None and isinstance(case.get("attachments"), list):
        names = Counter(manifest.get("file_name", source) for source, manifest in sources.items())
        seen = set()
        for attachment in case["attachments"]:
            if isinstance(attachment, dict):
                attachment = attachment.get("path", attachment.get("file_name", attachment.get("name")))
            if isinstance(attachment, str):
                normalized = attachment.replace("\\", "/")
                filename = normalized.rsplit("/", 1)[-1]
                if not filename.lower().endswith(".pdf") or normalized in seen:
                    continue
                seen.add(normalized)
                if names[filename] <= 0:
                    error("missing_attachment_manifest", "case.json.attachments", attachment)
                names[filename] -= 1

    default_source = next(iter(sources)) if len(sources) == 1 else None

    audit = result.get("parse_audit")
    if not isinstance(audit, dict):
        error("invalid_parse_audit", "$.parse_audit")
        audit = {}
    audit_path = "$.parse_audit"
    status = audit.get("status", result.get("status"))
    reason = audit.get("status_reason", result.get("status_reason"))
    handoff = audit.get("handoff", result.get("handoff"))
    if not isinstance(status, str) or status not in STATUSES:
        error("invalid_status", f"{audit_path}.status", sorted(STATUSES))
    top_status = result.get("status")
    if (isinstance(top_status, str) and top_status in STATUSES and top_status != status
            and (case is None or "status" not in fields)):
        error("conflicting_output_status", f"{audit_path}.status")
    if not isinstance(reason, str) or not reason.strip():
        error("missing_status_reason", f"{audit_path}.status_reason")
    if status != "success" and not (
        isinstance(handoff, str) and handoff.strip()
        or isinstance(handoff, list) and any(isinstance(item, str) and item.strip() for item in handoff)
    ):
        error("missing_handoff", f"{audit_path}.handoff")
    if status == "success" and (
        not any(active.values()) or any(
            item.get("status") != "success" or item.get("encrypted") or item.get("limits")
            or not item.get("page_count") or len(item["pages"]) != item["page_count"]
            or any(page["status"] != "readable" or page.get("limits") for page in item["pages"])
            for item in sources.values()
        )
    ):
        error("success_conflicts_with_extraction_limits", f"{audit_path}.status")
    if status == "partial" and not any(active.values()):
        error("partial_without_readable_content", f"{audit_path}.status")

    def resolve_page(source, number, path):
        if source is None:
            source = default_source
        if not isinstance(source, str) or source not in sources:
            error("unknown_or_missing_source_id", path, source)
            return None
        count = sources[source].get("page_count")
        if not is_int(number) or number < 1 or count is None or number > count:
            error("invalid_pdf_page", path, number)
            return None
        return source, number

    def anchor_check(anchor, key, path, content=False):
        match = ANCHOR.fullmatch(anchor) if isinstance(anchor, str) else None
        if not match:
            error("invalid_block_anchor", path, anchor)
            return
        if key is None:
            return
        if str(key[1]) != match[1]:
            error("anchor_page_mismatch", path, anchor)
            return
        if anchor in boundaries.get(key, {}):
            if content:
                error("content_at_unreadable_region", path, anchor)
        elif anchor not in active.get(key, set()):
            error("unknown_or_removed_block_anchor", path, anchor)

    reported = defaultdict(set)
    inventory = audit.get("pages")
    if not isinstance(inventory, list):
        error("missing_page_inventory", f"{audit_path}.pages")
        inventory = []
    for index, item in enumerate(inventory):
        path = f"{audit_path}.pages[{index}]"
        if not isinstance(item, dict):
            error("invalid_page_record", path)
            continue
        if not nonblank(item.get("source_id")):
            error("unknown_or_missing_source_id", path)
            continue
        key = resolve_page(item["source_id"], item.get("page"), path)
        if key is None:
            continue
        source, number = key
        if number in reported[source]:
            error("duplicate_page_record", path, number)
        reported[source].add(number)
        manifest_page = pages.get(key, {})
        state = item.get("status")
        expected = manifest_page.get("status", "unprocessed")
        if not isinstance(state, str) or state not in PAGE_STATES or state != expected:
            error("page_status_mismatch", path, {"expected": expected, "actual": state})
        if "printed_page" not in item or item["printed_page"] != manifest_page.get("printed_page"):
            error("printed_page_mismatch", path, manifest_page.get("printed_page"))
        printed = manifest_page.get("printed_page")
        expected_differs = None if printed is None else printed != str(number)
        if item.get("printed_page_differs", MISSING) is not expected_differs:
            error("printed_page_difference_mismatch", path, expected_differs)
        regions = boundaries.get(key, {})
        if expected != "readable":
            if not nonblank(item.get("reason")):
                error("missing_page_limit_reason", path)
            located = set()
            if isinstance(item.get("regions"), list):
                for region_index, region in enumerate(item["regions"]):
                    region_path = f"{path}.regions[{region_index}]"
                    if not isinstance(region, dict) or not isinstance(region.get("block_id"), str):
                        error("invalid_region_location", region_path)
                        continue
                    anchor = region["block_id"]
                    original = regions.get(anchor)
                    if (original is None or anchor in located
                            or not (valid_bbox(region.get("bbox")) and region["bbox"] == original.get("bbox")
                                    or not valid_bbox(original.get("bbox"))
                                    and covers_page(region.get("page_range"), number))):
                        error("invalid_region_location", region_path, anchor)
                    else:
                        located.add(anchor)
            if regions.keys() - located or not regions and not covers_page(item.get("page_range"), number):
                error("missing_page_limit_range", path)
        anchors = item.get("block_ids")
        if not isinstance(anchors, list):
            error("missing_page_anchor_list", f"{path}.block_ids")
        else:
            valid = {anchor for anchor in anchors if isinstance(anchor, str)}
            if active.get(key) and not active[key] & valid:
                error("page_inventory_lacks_readable_anchor", path)
            if regions.keys() - valid:
                error("missing_region_anchors", path)
            for anchor in anchors:
                anchor_check(anchor, key, f"{path}.block_ids")

    for source, manifest in sources.items():
        count = manifest.get("page_count")
        found = len(reported[source])
        metrics["sources"][source] = {"page_count": count, "reported_pages": found}
        if count is not None and found != count:
            missing = []
            previous = 0
            for number in sorted(reported[source]) + [count + 1]:
                if number > previous + 1:
                    missing.append([previous + 1, number - 1])
                previous = number
            error("incomplete_page_coverage", f"{audit_path}.pages",
                  {"source_id": source, "missing_ranges": missing[:50]})

    sources_path = f"{audit_path}.sources"
    source_records = audit.get("sources", [])
    audited_sources = set()
    if not isinstance(source_records, list):
        error("invalid_source_inventory", sources_path)
        source_records = []
    for index, entry in enumerate(source_records):
        path = f"{sources_path}[{index}]"
        source = entry.get("source_id") if isinstance(entry, dict) else None
        if not nonblank(source) or source not in sources or source in audited_sources:
            error("invalid_or_duplicate_source_record", path)
            continue
        audited_sources.add(source)
        manifest = sources[source]
        count = manifest.get("page_count")
        if (type(entry.get("page_count", MISSING)) is not type(count) or entry["page_count"] != count
                or not nonblank(entry.get("reason"))):
            error("invalid_source_record", path, source)
        if (("probe" in manifest or "probe" in entry)
                and entry.get("probe", MISSING) != manifest.get("probe", MISSING)):
            error("source_probe_mismatch", path, source)
    readable_sources = {source for (source, number), anchors in active.items() if anchors}
    for source, manifest in sources.items():
        if source in audited_sources:
            continue
        if manifest.get("page_count") is None:
            error("missing_unknown_page_count_source_record", sources_path, source)
        elif source not in readable_sources or manifest.get("encrypted"):
            error("missing_unreadable_source_record", sources_path, source)

    warned = set()
    delivered_content = False
    structured_companions, has_markdown = read_companions(result, audit, output_root, error)
    companion_records = (walk(content, f"companion[{name}]") for content, name in structured_companions)
    result_records = walk(result, skip={"parse_audit"})
    for value, path, source, number in chain(result_records, chain.from_iterable(companion_records)):
        if isinstance(value, str):
            normalized = {" ".join(line.split()).casefold() for line in value.splitlines()}
            current_source = source if source is not None else default_source
            matching = {line for line in normalized & repeated.keys()
                        if current_source is None or isinstance(current_source, str) and current_source in repeated[line]}
            if matching and path not in warned and len(warnings) < 30:
                warnings.append({"code": "possible_repeated_marginalia", "path": path, "matches": sorted(matching)})
                warned.add(path)
            continue
        anchors = record_anchors(value)
        if "block_ids" in value and not isinstance(value["block_ids"], list):
            error("invalid_block_anchor_list", path)
        if "source_id" in value and not nonblank(value["source_id"]):
            error("unknown_or_missing_source_id", path)
        has_rows = "rows" in value and value["rows"] not in (None, [])
        has_content = has_rows or any(inline_content(value.get(key)) for key in CONTENT_FIELDS)
        for field in ("sections", "paragraphs"):
            if inline_content(value.get(field)):
                error("page_content_missing_block_anchor", f"{path}.{field}")
        if "pdf_page" in value and "page" in value and (
                not is_int(value["page"]) or not is_int(value["pdf_page"]) or value["page"] != value["pdf_page"]):
            error("conflicting_pdf_pages", path)
        supported_by_anchor = False
        if anchors:
            key = resolve_page(source, number, path)
            for anchor in anchors:
                anchor_check(anchor, key, path, content=has_content)
            if has_content and key is not None and not active.get(key):
                error("unsupported_content_on_unreadable_page", path)
            supported_by_anchor = bool(key and any(isinstance(anchor, str) and anchor in active.get(key, ())
                                                    for anchor in anchors))

        evidence = value.get("evidence", [])
        if not isinstance(evidence, list):
            error("invalid_evidence", f"{path}.evidence")
            evidence = []
        supported_by_evidence = False
        for index, reference in enumerate(evidence):
            reference_path = f"{path}.evidence[{index}]"
            if not isinstance(reference, dict):
                error("invalid_evidence", reference_path)
                continue
            target = reference.get("pdf_page", reference.get("page"))
            if not nonblank(reference.get("source_id")):
                error("unknown_or_missing_source_id", reference_path)
                continue
            key = resolve_page(reference["source_id"], target, reference_path)
            reference_ids = record_anchors(reference)
            if not reference_ids:
                error("page_content_missing_block_anchor", reference_path)
            for anchor in reference_ids:
                anchor_check(anchor, key, reference_path, content=has_content)
            if has_content and key is not None and not active.get(key):
                error("unsupported_content_on_unreadable_page", reference_path)
            supported_by_evidence |= bool(key and any(
                isinstance(anchor, str) and anchor in active.get(key, set()) for anchor in reference_ids))
        if has_content and not anchors and not supported_by_evidence:
            error("page_content_missing_block_anchor", path)
        if has_rows and (re.search(r"\.(?:tables\[\d+\]|table)$", path) or "merged_cells" in value):
            check_table(value, path, error)
        delivered_content |= has_content and (supported_by_anchor or supported_by_evidence)

    if status in ("success", "partial") and not (delivered_content or has_markdown):
        error("status_without_delivered_content", f"{audit_path}.status")
    if status == "indeterminate" and delivered_content:
        error("indeterminate_with_readable_content", f"{audit_path}.status")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "metrics": metrics}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--manifest", required=True, action="append", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    try:
        result = read_json(args.result)
        case = read_json(args.case) if args.case else None
        manifests = [read_json(path) for path in args.manifest]
        report = verify(result, case, manifests, args.result.resolve().parent)
    except (OSError, ValueError, KeyError, TypeError, RecursionError, AttributeError) as exc:
        report = {"ok": False, "errors": [{"code": "input_read_or_structure_error", "detail": str(exc)}],
                  "warnings": [], "metrics": {}}
    encoded = json.dumps(report, ensure_ascii=True, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
