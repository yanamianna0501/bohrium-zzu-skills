"""Check case contracts, citation locators, coverage and knowledge-point groups."""

import argparse
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from notes_common import (
    FIELDS, FIGURE, alias_index, figure_id, key, load_json, numbers, source_digest, squash, term_key, write_json,
)


RUN_STATES = {"success", "partial", "unable_to_determine", "refused"}
FIELD_STATES = {"reported", "not_reported", "not_applicable", "uncertain"}
SECTION_STATES = {"covered", "not_applicable", "uncertain"}
JUDGMENTS = {"machine_extracted", "needs_human_confirmation"}
VAGUE = re.compile(
    r"(?:results? (?:are|were|show) (?:good|positive|promising|significant)"
    r"|(?:the )?method (?:works|is effective)|the paper (?:discusses|presents) (?:the )?(?:results|method)"
    r"|more research (?:is needed|should be done)|(?:结果|效果|表现)(?:较好|很好|良好|显著|不错)"
    r"|方法有效|具有重要意义|有一定(?:的)?局限(?:性)?|仍需进一步研究)[。.!！]?", re.I
)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def allowed_state(value, states):
    return isinstance(value, str) and value in states


def valid_page(value):
    return value is None or type(value) is int and value > 0


def json_equal(left, right):
    if type(left) is not type(right):
        return type(left) in (int, float) and type(right) in (int, float) and left == right
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(json_equal(value, right[name]) for name, value in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right))
    return left == right


class Report:
    def __init__(self):
        self.errors = []
        self.coverage = {}

    def error(self, code, location, detail):
        self.errors.append({"code": code, "at": location, "detail": detail})

    def object(self, value, location):
        if isinstance(value, dict):
            return value
        self.error("expected_object", location, "A JSON object is required.")
        return {}

    def array(self, value, location):
        if isinstance(value, list):
            return value
        self.error("expected_array", location, "A JSON array is required.")
        return []

    def unique_index(self, items, name, location):
        indexed = {}
        for index, item in enumerate(self.array(items, location)):
            position = f"{location}[{index}]"
            value = self.object(item, position).get(name)
            if not nonempty(value) or value in indexed:
                self.error("invalid_or_duplicate_id", position, name)
            else:
                indexed[value] = item
        return indexed

    def result(self):
        return {"ok": not self.errors, "errors": self.errors, "coverage": self.coverage}


TYPES = {
    "object": lambda value: isinstance(value, dict),
    "array": lambda value: isinstance(value, list),
    "string": lambda value: isinstance(value, str),
    "boolean": lambda value: isinstance(value, bool),
    "integer": lambda value: type(value) is int,
    "number": lambda value: type(value) in (int, float),
    "null": lambda value: value is None,
}
SCHEMA_KEYWORDS = {
    "type", "required", "properties", "items", "additionalProperties", "enum", "const",
    "minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum", "pattern",
}
SCHEMA_ANNOTATIONS = {"$schema", "$id", "title", "description", "default", "examples"}


def check_schema(schema, path):
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise ValueError(f"{path}: invalid schema declaration")
    unsupported = schema.keys() - SCHEMA_KEYWORDS - SCHEMA_ANNOTATIONS
    if unsupported:
        raise ValueError(f"{path}: unsupported schema keywords {', '.join(sorted(unsupported))}")
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not types or any(not isinstance(name, str) or name not in TYPES for name in types):
            raise ValueError(f"{path}: unknown schema type")
    required = schema.get("required", [])
    properties = schema.get("properties", {})
    if not isinstance(required, list) or not all(nonempty(name) for name in required):
        raise ValueError(f"{path}: required must contain field names")
    if not isinstance(properties, dict):
        raise ValueError(f"{path}: properties must be an object")
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise ValueError(f"{path}: enum must be a nonempty array")
    for name in ("minItems", "maxItems", "minLength", "maxLength"):
        if name in schema and (type(schema[name]) is not int or schema[name] < 0):
            raise ValueError(f"{path}: {name} must be a nonnegative integer")
    for name in ("minimum", "maximum"):
        if name in schema and not TYPES["number"](schema[name]):
            raise ValueError(f"{path}: {name} must be numeric")
    if "pattern" in schema:
        if not isinstance(schema["pattern"], str):
            raise ValueError(f"{path}: pattern must be a string")
        re.compile(schema["pattern"])
    for name, declaration in properties.items():
        check_schema(declaration, f"{path}.{name}")
    for name in ("items", "additionalProperties"):
        if name in schema:
            check_schema(schema[name], f"{path}.{name}")


def schema_errors(value, schema, path):
    if schema is True:
        return []
    if schema is False:
        return [(path, "Value is forbidden by the contract.")]
    errors = []
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(TYPES[name](value) for name in types):
            errors.append((path, f"Expected {' or '.join(types)}."))
    if "enum" in schema:
        if not any(json_equal(value, option) for option in schema["enum"]):
            errors.append((path, "Value is outside the declared enum."))
    if "const" in schema and not json_equal(value, schema["const"]):
        errors.append((path, "Value differs from the declared const."))
    if isinstance(value, dict):
        required = schema.get("required", [])
        properties = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        errors.extend((f"{path}.{name}", "Required field is missing.") for name in required if name not in value)
        for name, item in value.items():
            errors.extend(schema_errors(item, properties.get(name, extra), f"{path}.{name}"))
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            errors.extend(schema_errors(item, schema["items"], f"{path}[{index}]"))
    for low, high, size in (
        ("minItems", "maxItems", len(value) if isinstance(value, list) else None),
        ("minLength", "maxLength", len(value) if isinstance(value, str) else None),
        ("minimum", "maximum", value if type(value) in (int, float) else None),
    ):
        if size is None:
            continue
        if low in schema and size < schema[low] or high in schema and size > schema[high]:
            errors.append((path, f"Value violates {low}/{high}."))
    if isinstance(value, str) and "pattern" in schema and not re.search(schema["pattern"], value):
        errors.append((path, "Value does not match the declared pattern."))
    return errors


def simple_properties(declarations):
    if isinstance(declarations, list):
        if not all(nonempty(name) for name in declarations):
            raise ValueError("Field list must contain nonempty field names.")
        return {"required": declarations}
    if not isinstance(declarations, dict):
        raise ValueError("Expected a list, a field map or a JSON Schema object.")
    required = []
    properties = {}
    for name, declaration in declarations.items():
        if not nonempty(name):
            raise ValueError("Field names must be nonempty strings.")
        if isinstance(declaration, str):
            properties[name] = {"type": declaration} if declaration in TYPES else {}
        elif isinstance(declaration, dict):
            properties[name] = {k: v for k, v in declaration.items()
                                if k != "required" or not isinstance(v, bool)}
        elif declaration is None:
            properties[name] = {}
        else:
            raise ValueError(f"Unsupported declaration for {name}.")
        if not isinstance(declaration, dict) or declaration.get("required") is not False:
            required.append(name)
    return {"required": required, "properties": properties}


def contract_schema(contract):
    if not isinstance(contract, dict):
        return simple_properties(contract)
    wrappers = contract.keys() & {"schema", "json_schema", "fields", "required_fields"}
    if wrappers:
        other = contract.keys() - wrappers - {"description"}
        if len(wrappers) != 1 or other:
            raise ValueError("Unsupported output_contract wrapper.")
        wrapper = next(iter(wrappers))
        return contract[wrapper] if wrapper in {"schema", "json_schema"} else simple_properties(contract[wrapper])
    if (contract.keys() & {"$schema", "properties", "required", "additionalProperties"}
            or contract.get("type") == "object"
            or "type" in contract and contract.keys() <= SCHEMA_KEYWORDS | SCHEMA_ANNOTATIONS):
        return contract
    return simple_properties(contract)


def check_contract(report, case, result):
    case_id = case.get("case_id")
    if (not nonempty(case_id) and type(case_id) is not int):
        report.error("missing_case_id", "case.case_id", "A string or integer identifier is required.")
    elif type(result.get("case_id")) is not type(case_id) or result["case_id"] != case_id:
        report.error("case_id_mismatch", "result.case_id", "Copy case_id unchanged from the case manifest.")
    if "output_contract" not in case:
        report.error("missing_output_contract", "case.output_contract", "Read the case manifest before drafting the result.")
        return
    try:
        schema = contract_schema(case["output_contract"])
        check_schema(schema, "result")
        for location, detail in schema_errors(result, schema, "result"):
            report.error("output_contract_violation", location, detail)
        return schema
    except (ValueError, TypeError, re.error, RecursionError) as error:
        report.error("unsupported_output_contract", "case.output_contract", str(error))


class Evidence:
    def __init__(self, report, source, location):
        self.paper_id = source["paper_id"]
        self.sections = report.unique_index(source.get("sections"), "sec_id", location + ".sections")
        self.paragraphs = {}
        preceding = set()
        for sec_id, section in self.sections.items():
            title, parent_id = section.get("title"), section.get("parent_id")
            if ("title" not in section or title is not None and not nonempty(title)
                    or "parent_id" not in section
                    or parent_id is not None and (not nonempty(parent_id) or parent_id not in preceding)):
                report.error("invalid_source_section", f"{location}.{sec_id}", "Preserve the title and the preceding parent ID.")
            preceding.add(sec_id)
            paragraphs = report.unique_index(section.get("paragraphs"), "para_id", f"{location}.{sec_id}.paragraphs")
            for para_id, paragraph in paragraphs.items():
                if (para_id in self.paragraphs or paragraph.get("sec_id") != sec_id
                        or not nonempty(paragraph.get("text"))
                        or not valid_page(paragraph.get("page"))):
                    report.error("invalid_source_paragraph", f"{location}.{sec_id}", para_id)
                else:
                    self.paragraphs[para_id] = paragraph
        self.figures = report.unique_index(source.get("figures"), "figure_id", location + ".figures")
        self.figure_paragraphs = {}
        for label, figure in self.figures.items():
            at = f"{location}.figures.{label}"
            paragraphs = set()
            for occurrence in report.array(figure.get("occurrences"), at):
                occurrence = report.object(occurrence, at)
                para_id = occurrence.get("para_id")
                paragraph = self.paragraphs.get(para_id) if nonempty(para_id) else None
                if (paragraph is None or not all(json_equal(occurrence.get(k), paragraph.get(k))
                                                  for k in ("sec_id", "page"))
                        or not allowed_state(occurrence.get("kind"), {"caption", "mention"})
                        or not any(figure_id(match) == label
                                   for match in FIGURE.finditer(paragraph["text"]))):
                    report.error("invalid_figure_occurrence", at, "Match the indexed paragraph, section, page and occurrence kind.")
                else:
                    paragraphs.add(para_id)
            self.figure_paragraphs[label] = paragraphs
            if not paragraphs:
                report.error("invalid_figure_occurrence", at, "A figure or table needs an indexed occurrence.")

    def locate(self, anchor):
        if "paper_id" in anchor and anchor["paper_id"] != self.paper_id:
            return [], "The anchor belongs to a different paper."
        identifiers = {name: anchor[name] for name in ("sec_id", "para_id", "page", "figure_id")
                       if anchor.get(name) is not None}
        if not identifiers:
            return [], "Use at least one section, paragraph, page or figure locator."
        for name, value in identifiers.items():
            if name == "page":
                if type(value) is not int or value < 1:
                    return [], "Page must be a positive source page number."
            elif not nonempty(value):
                return [], f"{name} must be a nonempty string."
        quote = anchor.get("quote")
        if not nonempty(quote) or len(quote) > 320 or len(squash(quote)) > 320:
            return [], "Use an exact short quotation of 1–320 characters."
        figure = identifiers.pop("figure_id", None)
        if figure is not None and figure not in self.figures:
            return [], "Figure or table ID does not occur in this paper."
        allowed = None
        if figure is not None:
            allowed = self.figure_paragraphs[figure]
        candidates = [paragraph for paragraph in self.paragraphs.values()
                      if all(paragraph.get(name) == value for name, value in identifiers.items())
                      and (allowed is None or paragraph["para_id"] in allowed)]
        matching = [paragraph for paragraph in candidates if squash(quote) in squash(paragraph["text"])]
        if not matching:
            return [], "Quote and locators do not identify the same source passage."
        if len(matching) > 1:
            return [], "Quote is ambiguous at this scope. Add the paragraph ID."
        return matching, None


def check_note(report, note, evidence, location):
    previous_errors = len(report.errors)
    if "paper_id" in note and note["paper_id"] != evidence.paper_id:
        report.error("note_source_mismatch", location, "The note belongs to a different paper.")
    statement = note.get("statement")
    judgment = note.get("judgment_source")
    if not nonempty(statement) or VAGUE.fullmatch(squash(statement)):
        report.error("unsupported_generic_claim", location, "Supply a specific claim tied to the quoted passage.")
    if not allowed_state(judgment, JUDGMENTS):
        report.error("invalid_judgment_source", location, "Use machine_extracted or needs_human_confirmation.")
    if judgment == "needs_human_confirmation" and not nonempty(note.get("review_reason")):
        report.error("missing_review_reason", location, "Say what a reviewer must confirm.")
    sections = set()
    quoted_numbers = set()
    for index, item in enumerate(report.array(note.get("anchors"), location + ".anchors")):
        at = f"{location}.anchors[{index}]"
        anchor = report.object(item, at)
        matches, error = evidence.locate(anchor)
        if error:
            report.error("invalid_anchor", at, error)
        else:
            paragraph = matches[0]
            sections.add(paragraph["sec_id"])
            quoted_numbers.update(numbers(paragraph["text"], squash(anchor["quote"])))
    if not sections:
        report.error("missing_verified_anchor", location, "Every note needs a resolvable locator and an exact short quotation.")
    if judgment == "machine_extracted" and nonempty(statement):
        for amount, unit in sorted(numbers(statement) - quoted_numbers):
            report.error("unquoted_number", location, f"{amount}{unit} is absent from all verified quotations.")
    return sections if len(report.errors) == previous_errors else set()


def check_refs(report, entry, notes, location, required):
    values = report.array(entry.get("note_ids", []), location + ".note_ids")
    valid = set()
    for value in values:
        if not nonempty(value) or value not in notes or value in valid:
            report.error("invalid_note_reference", location, "Each note ID must be distinct and belong to this card.")
        else:
            valid.add(value)
    if required and not valid:
        report.error("missing_note_reference", location, "Link at least one note with verified evidence.")
    return valid


def check_card(report, card, source):
    paper_id = card["paper_id"]
    location = f"paper_cards.{paper_id}"
    evidence = Evidence(report, source, f"skeleton.{paper_id}")
    if (source.get("status") == "unable_to_determine") == bool(evidence.paragraphs):
        report.error("inconsistent_source_status", f"skeleton.{paper_id}", "Index status must agree with readable text.")
    notes = report.unique_index(card.get("notes"), "note_id", location + ".notes")
    note_sections = {note_id: check_note(report, note, evidence, f"{location}.notes.{note_id}")
                     for note_id, note in notes.items()}
    sections = report.unique_index(card.get("sections"), "sec_id", location + ".sections")
    if list(sections) != list(evidence.sections):
        report.error("section_order_or_scope", location + ".sections",
                     "Include every indexed section ID once, in the source order.")

    aligned = 0
    mapped_notes = set()
    incomplete = source.get("status") != "success"
    for sec_id, section in sections.items():
        at = f"{location}.sections.{sec_id}"
        original = evidence.sections.get(sec_id)
        if original is not None and any(
            name not in section or section[name] != original.get(name) for name in ("title", "parent_id")
        ):
            report.error("section_metadata_mismatch", at, "Preserve the original title and parent ID, including nulls.")
        state = section.get("status")
        if not allowed_state(state, SECTION_STATES):
            report.error("invalid_section_status", at, "Use covered, not_applicable or uncertain.")
        refs = check_refs(report, section, notes, at, state == "covered")
        supported = {note_id for note_id in refs if sec_id in note_sections[note_id]}
        if refs - supported:
            report.error("section_evidence_mismatch", at, "Each linked note needs an anchor in this section.")
        if state == "covered" and supported:
            aligned += 1
        if state != "covered" and not nonempty(section.get("reason")):
            report.error("missing_section_reason", at, "Explain why this source section has no covered summary.")
        if state == "not_applicable" and refs:
            report.error("contradictory_section_status", at, "Use covered or uncertain for a section with linked notes.")
        incomplete |= state == "uncertain"
        mapped_notes.update(supported)
    if notes.keys() - mapped_notes:
        report.error("unmapped_core_notes", location + ".notes", ", ".join(sorted(notes.keys() - mapped_notes)))

    fields = report.object(card.get("comparison_fields"), location + ".comparison_fields")
    reported = 0
    explicit = 0
    for field in FIELDS:
        at = f"{location}.comparison_fields.{field}"
        if field not in fields:
            report.error("missing_comparison_field", at, "Supply the field or explicitly document its absence.")
            continue
        entry = report.object(fields[field], at)
        state = entry.get("status")
        if not allowed_state(state, FIELD_STATES):
            report.error("invalid_field_status", at, "Use reported, not_reported, not_applicable or uncertain.")
        refs = check_refs(report, entry, notes, at, state == "reported")
        if (state == "reported" and refs and all(
                note_sections[note_id] and notes[note_id].get("judgment_source") == "machine_extracted"
                for note_id in refs)):
            reported += 1
            explicit += 1
        if state != "reported":
            if nonempty(entry.get("reason")) and allowed_state(state, FIELD_STATES):
                explicit += 1
            else:
                report.error("missing_field_reason", at, "Describe the reason and scope reviewed.")
        if state == "reported" and any(notes[note_id].get("judgment_source") != "machine_extracted" for note_id in refs):
            report.error("field_claim_needs_review", at, "Use uncertain for unconfirmed claims in the comparison field.")
        if state == "not_reported" and (not evidence.paragraphs or not nonempty(entry.get("reviewed_scope"))):
            report.error("missing_reviewed_scope", at, "Identify the readable source scope checked for this field.")
        if state in ("not_reported", "not_applicable") and refs:
            report.error("contradictory_field_status", at, "Use a status that reflects the linked evidence.")
        incomplete |= state == "uncertain"
    incomplete |= any(note.get("judgment_source") == "needs_human_confirmation" for note in notes.values())
    report.coverage[paper_id] = {
        "source_sections": len(evidence.sections), "sections_with_verified_notes": aligned,
        "section_alignment": aligned / len(evidence.sections) if evidence.sections else None,
        "explicit_fields": explicit, "reported_fields": reported, "expected_fields": len(FIELDS),
        "verified_notes": sum(bool(anchors) for anchors in note_sections.values()), "total_notes": len(notes),
    }
    verified = {note_id: notes[note_id] for note_id, sections in note_sections.items() if sections}
    return verified, incomplete or not verified


def concept_key(concept, aspect, aliases, ambiguous):
    if not nonempty(concept) or not nonempty(aspect):
        return None
    normalized = term_key(concept)
    if not normalized or normalized in ambiguous:
        return None
    return term_key(aliases.get(normalized, normalized)), key(aspect)


def check_groups(report, groups, paper_notes, hints):
    aliases, ambiguous = alias_index(hint for definitions in hints.values() for hint in definitions)
    expected = {}
    for paper_id, notes in paper_notes.items():
        paper_aliases, _ = alias_index(hints.get(paper_id, []))
        for note_id, note in notes.items():
            if "concept" not in note and "aspect" not in note:
                continue
            group_key = concept_key(note.get("concept"), note.get("aspect"), paper_aliases, ambiguous)
            if group_key is None:
                report.error("invalid_note_concept", f"paper_cards.{paper_id}.notes.{note_id}",
                             "Use a clear concept and aspect. Expand an ambiguous abbreviation.")
            else:
                expected[(paper_id, note_id)] = group_key
    used = set()
    group_keys = set()
    for index, item in enumerate(report.array(groups, "knowledge_points")):
        at = f"knowledge_points[{index}]"
        group = report.object(item, at)
        group_key = concept_key(group.get("concept"), group.get("aspect"), aliases, ambiguous)
        if group_key is None:
            report.error("invalid_group_concept", at, "Supply a concept and an aspect. Expand ambiguous abbreviations.")
        elif group_key in group_keys:
            report.error("duplicate_knowledge_group", at, "Combine equivalent aliases for the same comparison aspect.")
        else:
            group_keys.add(group_key)
        members = report.array(group.get("members"), at + ".members")
        member_papers = set()
        if not members:
            report.error("empty_knowledge_group", at, "Link one or more source-specific notes.")
        for item in members:
            member = report.object(item, at + ".members")
            ref = member.get("paper_id"), member.get("note_id")
            if not all(nonempty(value) for value in ref) or ref not in expected or expected[ref] != group_key:
                report.error("invalid_group_member", at, "Member must name a tagged note with the same concept and aspect.")
            elif ref in used:
                report.error("repeated_group_member", at, "Each tagged note belongs to one knowledge-point group.")
            else:
                used.add(ref)
                member_papers.add(member["paper_id"])
        if "synthesis" in group and (not nonempty(group["synthesis"])
                                     or not nonempty(group.get("comparison_basis")) or len(member_papers) < 2):
            report.error("unsupported_synthesis", at, "Name the comparison conditions and link notes from at least two papers.")
    for paper_id, note_id in sorted(expected.keys() - used):
        report.error("ungrouped_tagged_note", f"paper_cards.{paper_id}.notes.{note_id}", "Add the note to its knowledge-point group.")


def check_boundaries(report, boundaries, sources):
    issues = set()
    required = set()
    needs_review = False
    for paper_id, source in sources.items():
        at = f"skeleton.{paper_id}"
        state = source.get("status")
        blocking = False
        for raw in report.array(source.get("issues"), at + ".issues"):
            issue = report.object(raw, at + ".issues")
            code, page, review = issue.get("code"), issue.get("page"), issue.get("requires_review")
            if not nonempty(code) or not valid_page(page) or type(review) is not bool:
                report.error("invalid_source_issue", at, "Supply an issue code, a source page or null, and a review flag.")
                continue
            anchor = paper_id, code, page
            issues.add(anchor)
            blocking |= review
            if review or code in {"no_explicit_headings", "converted_source"}:
                required.add(anchor)
        if (not allowed_state(state, RUN_STATES - {"refused"})
                or blocking != (state != "success")):
            report.error("inconsistent_source_status", at, "Index status must agree with its blocking issues.")
        needs_review |= blocking

    recorded = set()
    for index, item in enumerate(report.array(boundaries, "boundaries")):
        at = f"boundaries[{index}]"
        item = report.object(item, at)
        paper_id, reason = item.get("paper_id"), item.get("reason")
        if not nonempty(paper_id) or paper_id not in sources or not nonempty(reason):
            report.error("invalid_boundary", at, "Identify a paper and describe the evidence boundary.")
            continue
        review = item.get("requires_review", False)
        if type(review) is not bool:
            report.error("invalid_boundary", at, "requires_review must be a boolean.")
        needs_review |= review is True
        page = item.get("page")
        if not valid_page(page):
            report.error("invalid_boundary_page", at, "Use the affected source page or null.")
            continue
        if "source_issue" in item:
            code = item["source_issue"]
            if not nonempty(code) or (paper_id, code, page) not in issues:
                report.error("unknown_source_issue", at, "Match an indexed issue for this paper and page.")
            else:
                recorded.add((paper_id, code, page))
    for paper_id, code, page in sorted(required - recorded, key=lambda item: (item[0], item[1], item[2] or 0)):
        report.error("unreported_source_issue", f"boundaries.{paper_id}", f"{code} (page {page})")
    return needs_review


def check_inventory(report, case, sources, case_folder):
    if "inputs" not in case:
        return
    inputs = report.unique_index(case["inputs"], "paper_id", "case.inputs")
    if inputs.keys() != sources.keys():
        report.error("case_inventory_mismatch", "skeletons",
                     "Supply exactly one index for each paper declared in case.inputs.")
    for paper_id, entry in inputs.items():
        at = f"case.inputs.{paper_id}"
        path = entry.get("path")
        if not nonempty(path) or "\0" in path:
            report.error("invalid_source_path", at, "Supply the declared attachment path.")
        elif case_folder is not None and paper_id in sources:
            source = sources[paper_id]
            actual = source_digest(case_folder / path)
            converted = "original_sha256" in source
            unavailable = source.get("status") == "unable_to_determine"
            declared = source.get("original_sha256" if converted else "source_sha256")
            missing_as_declared = not converted and unavailable and "source_sha256" in source
            if actual != declared or (actual is None and not missing_as_declared):
                report.error("source_digest_mismatch", at, "Index the attachment assigned to this paper ID.")


def verify(case, result, skeletons, notes=None, case_folder=None):
    report = Report()
    case = report.object(case, "case")
    result = report.object(result, "result")
    schema = check_contract(report, case, result)
    data = result if notes is None else report.object(notes, "notes")
    if notes is not None and (type(data.get("case_id")) is not type(case.get("case_id"))
                              or data.get("case_id") != case.get("case_id")):
        report.error("case_id_mismatch", "notes.case_id", "Use the same case ID in the notes and result.")
    sources = report.unique_index(skeletons, "paper_id", "skeletons")
    if not sources:
        report.error("missing_skeleton", "skeletons", "Supply evidence indexes for the input papers, including unavailable ones.")
    check_inventory(report, case, sources, case_folder)
    cards = report.unique_index(data.get("paper_cards"), "paper_id", "paper_cards")
    if sources.keys() != cards.keys():
        report.error("paper_inventory_mismatch", "paper_cards", "Use exactly one card for each supplied skeleton.")
    status = report.object(data.get("run_status"), "run_status")
    state = status.get("status")
    if not allowed_state(state, RUN_STATES) or state != "success" and not (
            nonempty(status.get("reason")) and nonempty(status.get("next_step"))):
        report.error("invalid_run_status", "run_status",
                     "Use a documented status and give a reason and a handoff step for non-success.")
    if notes is not None:
        if "run_status" in result:
            result_status = result["run_status"]
            result_state = result_status.get("status") if isinstance(result_status, dict) else result_status
            if result_state != state:
                report.error("run_status_mismatch", "result.run_status", "Both artifacts must report the same run status.")
        elif schema is not None and any(
                not any(at == "result.run_status" or at.startswith("result.run_status.")
                        for at, _ in schema_errors({"run_status": candidate}, schema, "result"))
                for candidate in (status, state)):
            report.error("missing_result_status", "result.run_status", "Record the run status in result.json when its contract allows it.")

    paper_notes = {}
    any_incomplete = check_boundaries(report, data.get("boundaries"), sources)
    for paper_id, card in cards.items():
        if paper_id in sources:
            paper_notes[paper_id], incomplete = check_card(report, card, sources[paper_id])
            any_incomplete |= incomplete
    has_notes = any(paper_notes.values())
    if state == "success" and (any_incomplete or not has_notes):
        report.error("overstated_run_status", "run_status", "A successful run needs grounded notes and no unresolved coverage gaps.")
    if state in ("unable_to_determine", "refused") and has_notes or state == "partial" and not has_notes:
        report.error("inconsistent_run_status", "run_status",
                     "Use partial for incomplete runs with verified notes and unable_to_determine or a justified refusal for runs without them.")
    if state == "partial" and has_notes and not any_incomplete:
        report.error("inconsistent_run_status", "run_status", "Record the unresolved issue in the notes or boundaries.")
    hints = {}
    for paper_id, source in sources.items():
        at = f"skeleton.{paper_id}.term_hints"
        for item in report.array(source.get("term_hints"), at):
            hint = report.object(item, at)
            if not nonempty(hint.get("canonical")) or not nonempty(hint.get("alias")):
                report.error("invalid_term_hint", at, "Supply the source term and its canonical form.")
            elif hint.get("kind") == "source_definition":
                hints.setdefault(paper_id, []).append(hint)
    check_groups(report, data.get("knowledge_points"), paper_notes, hints)
    return report.result()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--skeleton", required=True, action="append", type=Path)
    parser.add_argument("--notes", type=Path, help="Canonical notes JSON when result.json uses another structure")
    parser.add_argument("-o", "--output", type=Path, help="Write the validation report here instead of stdout")
    args = parser.parse_args()
    try:
        result = verify(load_json(args.case), load_json(args.result),
                        [load_json(path) for path in args.skeleton],
                        load_json(args.notes) if args.notes is not None else None,
                        case_folder=args.case.resolve().parent)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError) as error:
        report = Report()
        report.error("invalid_validation_input", "input", type(error).__name__)
        result = report.result()
    write_json(args.output, result)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
