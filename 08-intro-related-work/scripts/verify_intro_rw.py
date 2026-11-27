"""Audit the draft, citation coverage, and claim-to-source alignment."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import sys
import unicodedata

sys.dont_write_bytecode = True
from lit_matrix_builder import CITE_KEY, FACT_KINDS, clean, read_json, write_json


CLICHE = re.compile(
    r"(?:(?:近年来|近些年|随着.{0,24}(?:发展|进步)).{0,96}"
    r"(?:广泛关注|蓬勃发展|迅猛发展|快速发展|日益受到关注)"
    r"|(?:in recent years|over the past few years).{0,160}"
    r"(?:rapidly|rapid (?:growth|development)|increasing attention|widespread attention|"
    r"growing attention|significant attention))",
    re.I | re.S,
)
COMPARISON = re.compile(
    r"相比|相较|对比|区别|不同于|优于|相同|同样|均|都|共同|而|但|分别|一致|差异"
    r"|\b(?:unlike|whereas|while|both|compared (?:with|to)|in contrast|"
    r"however|similarly|shared|differ(?:s|ed)?|respectively|versus|lower|higher)\b",
    re.I,
)
QUALIFICATION = re.compile(
    r"推测|假设|拟检验|尚待验证|可能|我们认为"
    r"|\b(?:hypothes(?:is|ize|ise)|conjecture|may|might|we suspect|we posit|"
    r"we propose to test|open question)\b",
    re.I,
)
PLANNED_CONTRIBUTION = re.compile(
    r"^(?:we\s+(?:plan to|intend to|will (?:test|evaluate|collect|conduct|run|train))\b"
    r"|(?:我们|本文|本研究)(?:计划|拟|将(?:开展|进行|测试|评估|收集)))"
    r"|\b(?:results? (?:are|is) (?:pending|expected)|has not yet been (?:tested|evaluated))\b",
    re.I,
)
YEAR = r"(?:1[89]\d{2}|20\d{2}|2100)[a-z]?"
STATUS = {"success", "partial", "indeterminate"}
SCHEMA_TYPES = {
    "array": (list,), "boolean": (bool,), "integer": (int,), "null": (type(None),),
    "number": (int, float), "object": (dict,), "string": (str,),
}


def same_json(first, second):
    return json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def schema_errors(value, schema, label):
    errors = []
    if isinstance(schema, str) and schema in SCHEMA_TYPES:
        schema = {"type": schema}
    if not isinstance(schema, dict):
        return errors
    expected = schema.get("type")
    expected = expected if isinstance(expected, list) else [expected]
    types = [kind for name in expected if isinstance(name, str) for kind in SCHEMA_TYPES.get(name, ())]
    if types and type(value) not in types:
        return [f"{label}: expected {' or '.join(name for name in expected if isinstance(name, str))}"]
    if "const" in schema and not same_json(value, schema["const"]):
        errors.append(f"{label}: does not match const")
    choices = schema.get("enum")
    if isinstance(choices, list) and not any(same_json(value, item) for item in choices):
        errors.append(f"{label}: outside enum")
    if isinstance(value, dict):
        required = schema.get("required", [])
        if isinstance(required, list):
            errors.extend(f"{label}.{key}: missing" for key in required
                          if isinstance(key, str) and key not in value)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for key in properties.keys() & value.keys():
                errors.extend(schema_errors(value[key], properties[key], f"{label}.{key}"))
    if isinstance(value, list) and "items" in schema:
        for position, item in enumerate(value):
            errors.extend(schema_errors(item, schema["items"], f"{label}[{position}]"))
    return errors


def contract_errors(result, case, index):
    errors = []
    for field in ("case_id", "output_contract"):
        if field not in result or not same_json(result[field], case.get(field)):
            errors.append(f"{field}: must match case.json exactly")
        if field not in index or not same_json(index[field], case.get(field)):
            errors.append(f"{field}: index and case.json disagree")
    contract = case.get("output_contract")
    if result.get("status") == "success" and (
        not case.get("case_id") or not isinstance(contract, (list, dict))
    ):
        errors.append("success requires a case_id and a valid output_contract")
    if isinstance(contract, list):
        contract = {"required": contract}
    if not isinstance(contract, dict):
        return errors
    schema = dict(contract)
    required = list(contract["required"]) if isinstance(contract.get("required"), list) else []
    if isinstance(contract.get("required_fields"), list):
        required.extend(contract["required_fields"])
    fields = contract.get("fields")
    if isinstance(fields, list):
        required.extend(item for item in fields if isinstance(item, str))
        fields = {item["name"]: item for item in fields
                  if isinstance(item, dict) and clean(item.get("name"))}
    properties = contract.get("properties")
    properties = dict(properties) if isinstance(properties, dict) else {}
    if isinstance(fields, dict):
        properties.update(fields)
        required.extend(key for key, spec in fields.items()
                        if not isinstance(spec, dict) or spec.get("required") is not False)
    if not (set(contract) & {"required", "required_fields", "fields", "properties", "type"}):
        for key, spec in contract.items():
            if (isinstance(spec, str) and spec in SCHEMA_TYPES) or (
                isinstance(spec, dict) and set(spec) & {"type", "items", "enum", "const", "properties"}
            ):
                properties[key] = spec
                if not isinstance(spec, dict) or spec.get("required") is not False:
                    required.append(key)
    schema.update(required=required, properties=properties)
    return errors + schema_errors(result, schema, "result")


def author_form(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"\bet\s+al\b\.?\s*", " et al ", text)
    text = re.sub(r"\s*(?:&|\band\b|和|与|、)\s*", " & ", text)
    return " ".join(text.strip(" ,，").split())


def has_authors(authors):
    return isinstance(authors, list) and bool(authors) and all(clean(author) for author in authors)


def author_aliases(library):
    aliases = defaultdict(set)
    for key, paper in library.items():
        if not isinstance(paper, dict):
            continue
        authors, year = paper.get("authors"), clean(paper.get("year"))
        if not has_authors(authors) or not re.fullmatch(YEAR, year):
            continue
        surnames = [author.split(",", 1)[0].strip() if "," in author else author.split()[-1]
                    for author in authors]
        forms = {" & ".join(surnames), " & ".join(authors)}
        if len(authors) >= 2:
            forms.update({f"{surnames[0]} et al", f"{surnames[0]}等"})
        for form in forms:
            aliases[author_form(form), year].add(key)
    return aliases


KEY_MARKER = re.compile(rf"(?<![\w.@/])@({CITE_KEY})(?<![.:?])")
TEX_MARKER = re.compile(r"\\([a-zA-Z]*cite[a-zA-Z]*|bibentry)\*?")
TEX_GROUP = re.compile(r"\s*(?:(?:\[[^\[\]]*\])\s*){0,2}\{([^{}]*)\}")
NUM_MARKER = re.compile(r"[\[［【](\s*\d{1,3}(?:\s*[,，、;；–—-]\s*\d{1,3})*\s*)[\]］】]")
AUTHOR_CONTEXT = (
    r"(?:[A-ZÀ-ÖØ-Þ][\w’'\-]*|[\u3400-\u9fff]{1,8})(?:\s+(?:et\s+al\.?)|等)?"
)
NARRATIVE_AUTHOR = re.compile(rf"({AUTHOR_CONTEXT}(?:\s*(?:&|\band\b|和|与|、)\s*{AUTHOR_CONTEXT})*)\s*$")
AUTHOR_DATE = re.compile(rf"^(.+?)[,，\s]+({YEAR})(?=$|[,，\s])")
NARRATIVE_DATE = re.compile(rf"^({YEAR}(?:\s*[,，]\s*{YEAR})*)(?:$|[,，])")
YEAR_SUFFIX = re.compile(rf"(?:\s*[,，]\s*{YEAR}(?=$|[,，\s]))+")


def numeric_keys(marker, order):
    for part in re.split(r"[,，、;；]", marker):
        bounds = [int(item) for item in re.split(r"\s*[–—-]\s*", part.strip())]
        if len(bounds) > 2 or not (1 <= bounds[0] <= bounds[-1] <= len(order)):
            yield f"[{part.strip()}]", None
            continue
        for number in range(bounds[0], bounds[-1] + 1):
            yield f"[{number}]", order[number - 1]


def citation_mentions(text, order, aliases):
    """Yield the spelling of each supported citation and its candidate keys."""
    for match in KEY_MARKER.finditer(text):
        yield match[0], {match[1]}
    masked = []
    position = 0
    for match in TEX_MARKER.finditer(text):
        if match.start() < position:
            continue
        arguments = TEX_GROUP.match(text, match.end())
        if arguments is None:
            yield match[0], set()
            continue
        masked.append(text[position:match.start()])
        while arguments:
            for piece in arguments[1].split(","):
                key = piece.strip()
                yield key or match[0], {key}
            position = arguments.end()
            arguments = TEX_GROUP.match(text, position) if match[1].endswith("cites") else None
        masked.append(" " * (position - match.start()))
    masked.append(text[position:])
    without_tex = "".join(masked)
    # Strip TeX optional arguments before looking for bracketed reference numbers.
    for match in NUM_MARKER.finditer(without_tex):
        for spelling, key in numeric_keys(match[1], order):
            yield spelling, {key} if isinstance(key, str) else set()
    for match in re.finditer(r"[（(]([^（）()\n]+)[）)]", without_tex):
        body = match[1].strip()
        if dates := NARRATIVE_DATE.match(body):
            line_start = without_tex.rfind("\n", 0, match.start()) + 1
            previous = NARRATIVE_AUTHOR.search(without_tex[line_start:match.start()].rstrip())
            if previous:
                for year in re.findall(YEAR, dates[1]):
                    yield f"{previous[1]} {year}", aliases.get((author_form(previous[1]), year), set())
            continue
        for part in re.split(r"[;；]", body):
            part = re.sub(r"^(?:e\.g\.,?|see\b|cf\.|例如|参见)\s*", "", part.strip(), flags=re.I)
            citation = AUTHOR_DATE.match(part)
            if citation and re.search(r"[^\W\d_]", citation[1]):
                author, year = citation.groups()
                suffix = YEAR_SUFFIX.match(part, citation.end())
                years = [year, *re.findall(YEAR, suffix[0] if suffix else "")]
                for item in years:
                    yield f"{author} {item}", aliases.get((author_form(author), item), set())


def check_citations(text, order, aliases, library):
    keys = set()
    problems = []
    for spelling, candidates in citation_mentions(text, order, aliases):
        if len(candidates) != 1:
            problems.append(f"unmatched or ambiguous citation {spelling!r}")
            continue
        key = next(iter(candidates))
        if key not in library:
            problems.append(f"citation {spelling!r} maps to unavailable key {key!r}")
            continue
        paper = library[key]
        if not (isinstance(paper, dict) and has_authors(paper.get("authors"))
                and clean(paper.get("year")) and clean(paper.get("source"))):
            problems.append(f"{key}: incomplete author/year/source metadata")
        keys.add(key)
    return keys, list(dict.fromkeys(problems))


def list_field(obj, name, errors):
    value = obj.get(name)
    if not isinstance(value, list):
        errors.append(f"{name}: expected an array")
        return []
    return value


def text_field(obj, name, errors):
    value = clean(obj.get(name))
    if not isinstance(obj.get(name), str):
        errors.append(f"{name}: expected text")
    return value


def exact_in(text, span):
    if not span:
        return False
    pattern = re.escape(" ".join(span.split()))
    if re.match(r"[A-Za-z0-9_]", span):
        pattern = r"(?<![A-Za-z0-9_])" + pattern
    if re.search(r"[A-Za-z0-9_]$", span):
        pattern += r"(?![A-Za-z0-9_])"
    return any(re.search(pattern, " ".join(block.split()))
               for block in re.split(r"\n\s*\n", text))


def matches_anchor(item, entry, fields):
    return isinstance(entry, dict) and all(
        clean(entry.get(field)) and item.get(field) == entry[field] for field in fields
    )


def rows_by_id(rows, field, errors):
    accepted = {}
    for row in rows:
        identifier = clean(row.get(field)) if isinstance(row, dict) else ""
        if not identifier or identifier in accepted:
            errors.append(f"{field}: missing or duplicate row ID {identifier!r}")
        else:
            accepted[identifier] = row
    return accepted


def coverage_keys(row, field):
    value = row.get(field)
    if not isinstance(value, list) or not all(clean(item) for item in value):
        return set()
    keys = set(value)
    return keys if len(keys) == len(value) else set()


def check_comparisons(rows, draft, groups, citations, required):
    errors = []
    valid = 0
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            errors.append(f"comparison {number}: expected an object")
            continue
        claim = clean(row.get("claim"))
        keys = coverage_keys(row, "cite_keys")
        group_ids = coverage_keys(row, "group_ids")
        if not group_ids or not group_ids <= groups.keys():
            errors.append(f"comparison {number}: missing or unknown matrix group")
            continue
        members = set().union(*(groups[identifier] for identifier in group_ids))
        if (len(keys) < 2 or not keys <= members or keys != citations(claim)
                or any(not keys & groups[identifier] for identifier in group_ids)):
            errors.append(f"comparison {number}: needs two cited works in its matrix groups")
        elif not exact_in(draft, claim) or not COMPARISON.search(claim):
            errors.append(f"comparison {number}: comparative sentence absent from the draft")
        else:
            valid += 1
    if required and not valid:
        errors.append("related work has no verified thematic comparison (possible chronological summaries)")
    return errors


def check_gaps(rows, introduction, related_work, library, citations):
    errors = []
    paragraphs = re.split(r"\n\s*\n", introduction + "\n\n" + related_work)
    statements = set()
    for identifier, row in rows_by_id(rows, "gap_id", errors).items():
        claim = clean(row.get("claim"))
        normalized_claim = " ".join(claim.split())
        if normalized_claim in statements:
            errors.append(f"{identifier}: duplicate gap claim")
        statements.add(normalized_claim)
        contexts = [paragraph for paragraph in paragraphs if exact_in(paragraph, claim)]
        if not contexts or not clean(row.get("reasoning")):
            errors.append(f"{identifier}: gap claim or reasoning is missing from the evidence chain")
        classification = row.get("classification")
        support = list_field(row, "support", errors)
        if classification == "evidence_backed" and not support:
            errors.append(f"{identifier}: evidence_backed gap requires located literature support")
        elif classification == "author_judgment":
            qualifier = clean(row.get("qualification"))
            if not exact_in(claim, qualifier) or not QUALIFICATION.search(qualifier):
                errors.append(f"{identifier}: author_judgment requires visible qualification in the claim")
        elif classification != "evidence_backed":
            errors.append(f"{identifier}: unknown gap classification")
        context_keys = set.intersection(*(citations(paragraph) for paragraph in contexts)) if contexts else set()
        seen = set()
        for item in support:
            if not isinstance(item, dict):
                errors.append(f"{identifier}: invalid limitation support")
                continue
            key, limitation_id = clean(item.get("cite_key")), clean(item.get("limitation_id"))
            matches = [entry for entry in library.get(key, {}).get("limitations", [])
                       if isinstance(entry, dict) and entry.get("id") == limitation_id]
            if not (
                key and limitation_id and key in context_keys and len(matches) == 1
                and matches_anchor(item, matches[0], ("locator", "excerpt"))
            ):
                errors.append(f"{identifier}: unverified limitation {key}/{limitation_id} or citation absent from gap paragraph")
            if (key, limitation_id) in seen:
                errors.append(f"{identifier}: duplicate limitation {key}/{limitation_id}")
            seen.add((key, limitation_id))
    return errors


def check_contributions(contributions, alignments, draft, evidence):
    errors = []
    claims = rows_by_id(contributions, "contribution_id", errors)
    rows = rows_by_id(alignments, "contribution_id", errors)
    if claims.keys() != rows.keys():
        errors.append("one alignment row is required per contribution, with no orphan rows")
    statements = Counter(" ".join(clean(row.get("claim")).split()) for row in claims.values())
    for identifier, row in claims.items():
        claim = clean(row.get("claim"))
        if not exact_in(draft, claim) or statements[" ".join(claim.split())] != 1:
            errors.append(f"{identifier}: contribution statement missing from introduction or duplicated")
        if PLANNED_CONTRIBUTION.search(claim):
            errors.append(f"{identifier}: a planned contribution cannot be reported as completed")
        claim_type = row.get("claim_type")
        if claim_type not in ("method", "empirical"):
            errors.append(f"{identifier}: claim_type must be method or empirical")
        if identifier not in rows:
            continue
        alignment = rows[identifier]
        if not clean(alignment.get("scope")):
            errors.append(f"{identifier}: missing contribution scope")
        anchors = list_field(alignment, "evidence", errors)
        kinds = set()
        used_ids = set()
        for anchor in anchors:
            anchor = anchor if isinstance(anchor, dict) else {}
            fact_id = clean(anchor.get("evidence_id"))
            fact = evidence.get(fact_id)
            if not (
                fact_id and matches_anchor(anchor, fact, ("source", "locator", "excerpt"))
                and fact.get("id") == fact_id and clean(fact.get("kind")) in FACT_KINDS
            ):
                errors.append(f"{identifier}: unverified manuscript anchor {fact_id!r}")
                continue
            if fact_id in used_ids:
                errors.append(f"{identifier}: duplicate manuscript anchor {fact_id!r}")
            used_ids.add(fact_id)
            kinds.add(fact["kind"])
        if not kinds:
            errors.append(f"{identifier}: no verified manuscript evidence")
        if claim_type == "method" and "method" not in kinds:
            errors.append(f"{identifier}: requires a method anchor")
        if claim_type == "empirical" and not kinds & {"method", "experiment"}:
            errors.append(f"{identifier}: empirical contribution requires a method or experiment anchor")
        if claim_type == "empirical" and not kinds & {"result", "figure", "table"}:
            errors.append(f"{identifier}: empirical contribution requires a result, figure or table anchor")
    return errors


def audit(case, index, result):
    library = index["literature"]
    groups = {group["id"]: set(group["cite_keys"]) for group in index["groups"]}
    evidence = index["evidence"]
    status = result.get("status")
    successful = status == "success"
    contract = contract_errors(result, case, index)
    introduction = text_field(result, "introduction", contract)
    related_work = text_field(result, "related_work", contract)
    order = result.get("reference_order", [])
    if not isinstance(order, list) or not all(isinstance(key, str) for key in order):
        contract.append("reference_order: expected an array of cite_key strings")
        order = []
    if len(order) != len(set(order)) or not set(order) <= library.keys():
        contract.append("reference_order: duplicate or unknown cite_key")
    limitations = list_field(result, "limitations", contract)
    if any(not clean(item) for item in limitations):
        contract.append("limitations: entries must be nonempty text")
    if not isinstance(status, str) or status not in STATUS:
        contract.append("status must be success, partial or indeterminate")
    if not successful and not (clean(result.get("status_reason")) and clean(result.get("handoff"))):
        contract.append("partial and indeterminate require status_reason and handoff")
    if not successful and not limitations:
        contract.append("partial and indeterminate require at least one limitation")
    if successful and (index.get("status") != "success" or index.get("issues") != []):
        contract.append("success requires an index without unresolved input issues")
    if successful and (not introduction or not related_work or not library or not evidence):
        contract.append("success requires both sections, usable literature and manuscript evidence")

    aliases = author_aliases(library)

    def cited_in(text):
        return check_citations(text, order, aliases, library)[0]

    cited, citations = check_citations(introduction + "\n\n" + related_work, order, aliases, library)
    if related_work and not cited_in(related_work):
        citations.append("related work requires a citation to the supplied literature")
    if not (library or evidence) and (introduction or related_work):
        contract.append("sections must be empty when no source material is available")
    opening = re.sub(r"(?m)^#{1,6}\s+[^\n]+\n?", "", introduction).lstrip()
    opening = re.split(r"\n\s*\n", opening, maxsplit=1)[0][:450]
    background = ["generic opening in introduction"] if CLICHE.search(opening) else []
    comparisons = check_comparisons(
        list_field(result, "comparisons", contract), related_work, groups, cited_in, successful,
    )
    gaps = list_field(result, "research_gaps", contract)
    contributions = list_field(result, "contributions", contract)
    alignments = list_field(result, "contribution_alignment", contract)
    alignment = check_gaps(gaps, introduction, related_work, library, cited_in)
    alignment.extend(check_contributions(contributions, alignments, introduction, evidence))
    if successful and not any(
        isinstance(row, dict) and row.get("classification") == "evidence_backed" for row in gaps
    ):
        alignment.append("success requires an evidence_backed gap")
    if successful and not contributions:
        alignment.append("success requires an aligned contribution")
    gates = {
        "background": background,
        "comparisons": comparisons,
        "citations": citations,
        "evidence_and_contract": alignment + contract,
    }
    return {
        "status": status,
        "passed": not any(gates.values()),
        "gates": gates,
        "cited_keys": sorted(cited),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("case", "index", "result"):
        parser.add_argument(f"--{field}", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        case, index, result = (read_json(path) for path in (args.case, args.index, args.result))
        if not all(isinstance(item, dict) for item in (case, index, result)):
            raise ValueError("case, index and result must be JSON objects")
        report = audit(case, index, result)
    except (OSError, ValueError, KeyError, TypeError) as error:
        detail = type(error).__name__ if isinstance(error, OSError) else str(error)
        report = {"passed": False, "status": "indeterminate", "input_error": detail}
    write_json(args.output, report)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
