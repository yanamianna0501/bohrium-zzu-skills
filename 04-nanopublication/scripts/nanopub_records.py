"""Structured nanopublication records and source checks."""

import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path


RELATIONS = {
    "increases": ("increase", "increases", "increased", "raises", "raised", "higher", "improved", "提高", "增加", "上升"),
    "decreases": ("decrease", "decreases", "decreased", "reduces", "reduced", "lower", "降低", "减少", "下降"),
    "no_significant_difference": ("no significant difference", "did not differ significantly", "无显著差异", "差异不显著"),
    "associated_with": ("associated with", "association", "correlated with", "correlation", "相关"),
    "causes": ("cause", "causes", "caused", "导致", "引起"),
    "outperforms": ("outperform", "outperforms", "outperformed", "exceeds", "优于"),
    "has_value": ("has value", "measured", "was", "reached", "为", "测得"),
    "has_property": ("has property", "exhibits", "具有"),
    "uses": ("use", "uses", "used", "采用", "使用"),
    "predicts": ("predict", "predicts", "predicted", "预测"),
    "inhibits": ("inhibit", "inhibits", "inhibited", "suppresses", "抑制"),
    "activates": ("activate", "activates", "activated", "激活"),
    "compares": ("compares", "compared with", "versus", "比较"),
    "reports": ("report", "reports", "reported", "observed", "报告", "观察到"),
    "is_a": ("is a", "classified as", "属于"),
    "part_of": ("part of", "is part of", "组成部分"),
}
ALIASES = {alias.casefold(): relation for relation, aliases in RELATIONS.items() for alias in aliases}
ALIASES.update({relation: relation for relation in RELATIONS})
EVIDENCE_TYPES = {"direct_evidence", "indirect_inference"}
ANCHORS = {"page", "section", "paragraph", "figure", "table", "equation", "row",
           "column", "panel", "line_start", "line_end", "char_start", "char_end"}
LOCATORS = {"page", "paragraph", "figure", "table", "equation", "line_start", "char_start"}
NP_BASE = "urn:nanopub:sha256:"
NUMBER = re.compile(r"(?<![A-Za-z0-9_])[+−-]?(?:\d+(?:[.,]\d+)?|\.\d+)(?:[eE][+−-]?\d+)?(?:\s*[%‰])?(?![A-Za-z0-9_])")
CLAUSE_BREAK = re.compile(r"(?<=[.!?])\s+|[。！？；;]|\b(?:but|whereas|while)\b|但(?:是)?|然而", re.I)
NEGATED_RELATION = (
    r"(?:\b(?:did|does|do|was|were|is|are)\s+not\s+|\b(?:failed to|didn't|doesn't|never)\s+"
    r"|\bno\s+|并未|没有|未能|未见|未|不)(?:(?:significantly|statistically)\s+|显著)*"
)


class Invalid(ValueError):
    """A record, source or export failed validation."""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Invalid(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def reject_constant(value):
    raise Invalid(f"invalid JSON constant {value}")


def finite_float(value):
    number = float(value)
    require(math.isfinite(number), f"JSON number is outside the supported finite range: {value}")
    return number


def parse_json(text):
    return json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant, parse_float=finite_float)


def read_json(path):
    return parse_json(Path(path).read_text(encoding="utf-8-sig"))


def dump_json(data):
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def require(condition, message):
    if not condition:
        raise Invalid(message)


def fields(value, name, required, optional=()):
    require(isinstance(value, dict), f"{name} must be an object")
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    require(not missing, f"{name} missing fields: {', '.join(sorted(missing))}")
    require(not extra, f"{name} unknown fields: {', '.join(sorted(extra))}")


def content(value):
    return isinstance(value, str) and bool(value.strip())


def text_field(value, name):
    require(content(value), f"{name} must be nonempty text")
    require(not re.search(r"[\ud800-\udfff]", value), f"{name} contains an invalid Unicode surrogate")


def string_list(value, name, nonempty=False):
    require(isinstance(value, list) and (value or not nonempty), f"{name} must be a text list")
    for item in value:
        text_field(item, name)


def normalize(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def term_pattern(term):
    term = normalize(term).casefold()
    left = r"(?<![a-z0-9_])" if term[0].isascii() and term[0].isalnum() else ""
    if term[0].isdigit():
        left += r"(?<!\d[.,])"
    right = r"(?![a-z0-9_])" if term[-1].isascii() and term[-1].isalnum() else ""
    return left + re.escape(term) + right


def contains_term(text, term):
    return bool(re.search(term_pattern(term), normalize(text).casefold()))


def excerpt_pattern(snippet):
    core = snippet.strip()
    start = r"(?<![A-Za-z0-9_])" if re.match(r"[A-Za-z0-9_]", core) else ""
    end = r"(?![A-Za-z0-9_])" if re.search(r"[A-Za-z0-9_]\Z", core) else ""
    if re.search(r"\d\Z", core):
        end += r"(?![.,]\d|\s*[%‰])"
    if re.match(r"\d", core):
        start += r"(?<![+−.-])(?<!\d,)"
    elif re.match(r"[+−.-](?:\d|\.\d)", core):
        start += r"(?<![A-Za-z0-9_+−.-])"
    leading = snippet[:len(snippet) - len(snippet.lstrip())]
    trailing = snippet[len(snippet.rstrip()):]
    return re.compile(re.escape(leading) + start + re.escape(core) + end + re.escape(trailing))


def quantities(text):
    return {re.sub(r"\s+", "", number).replace("−", "-").casefold() for number in NUMBER.findall(text)}


def atom_warnings(assertion):
    statement = " ".join(assertion[key] for key in ("subject", "relation", "object"))
    notes = []
    if len(statement.split()) > 32 or len(statement) > 150:
        notes.append("overbroad assertion: review length and keep one independently testable claim")
    if re.search(r"\b(?:and|or|but|whereas|while|as well as|also)\b|[；;]|并且|以及|同时|但是|而且|(?:[。！？]).+",
                 statement, re.I):
        notes.append("possible compound assertion: review conjunctions and split independent claims")
    return notes


def validate_location(location):
    fields(location, "evidence_location", {"source_id"}, ANCHORS)
    text_field(location["source_id"], "evidence_location.source_id")
    require(LOCATORS & location.keys(), "evidence_location needs a page, paragraph, figure, table, equation, line or offset")
    for key in location.keys() - {"source_id"}:
        value = location[key]
        if key.startswith(("line_", "char_")):
            require(type(value) is int and value >= int(key.startswith("line_")), f"invalid {key}")
        elif isinstance(value, str):
            text_field(value, f"evidence_location.{key}")
            if key == "page" and re.fullmatch(r"[+-]?[0-9]+", value.strip()):
                require(int(value) > 0, "invalid locator page")
        else:
            require(type(value) is int and value > 0, f"invalid locator {key}")
    for unit in ("line", "char"):
        start, end = location.get(unit + "_start"), location.get(unit + "_end")
        require((start is None) == (end is None), f"{unit} range needs both endpoints")
        if start is not None:
            require(end >= start + int(unit == "char"), f"invalid {unit} range")


def evidence_entries(record):
    yield {"evidence_snippet": record["evidence_snippet"], "evidence_location": record["evidence_location"]}
    yield from record.get("additional_evidence", [])


def check_evidence(entry):
    fields(entry, "evidence", {"evidence_snippet", "evidence_location"})
    text_field(entry["evidence_snippet"], "evidence_snippet")
    validate_location(entry["evidence_location"])


def check_provenance(provenance):
    required = {"paper", "authors", "year", "version", "data_source", "paper_identifier"}
    fields(provenance, "provenance", required)
    text_field(provenance["paper"], "provenance.paper")
    for key in ("paper_identifier", "version", "data_source"):
        if provenance[key] is not None:
            text_field(provenance[key], f"provenance.{key}")
    if provenance["authors"] is not None:
        string_list(provenance["authors"], "provenance.authors", nonempty=True)
    year = provenance["year"]
    require(year is None or (type(year) is int and 1 <= year <= 9999), "invalid provenance.year")


def identifier(record):
    payload = {key: value for key, value in record.items() if key != "identifier"}
    return NP_BASE + hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()


def check_record(record, building=False):
    required = {"assertion", "evidence_snippet", "evidence_location", "evidence_type", "provenance", "confidence_basis"}
    optional = {"additional_evidence", "inference_basis"}
    fields(record, "nanopub", required if building else required | {"identifier"}, optional | {"identifier"})
    assertion = record["assertion"]
    fields(assertion, "assertion", {"subject", "relation", "object", "qualifiers"}, {"polarity", "evidence_terms"})
    for key in ("subject", "relation", "object"):
        text_field(assertion[key], f"assertion.{key}")
    relation = ALIASES.get(normalize(assertion["relation"]).casefold()) if building else assertion["relation"]
    require(relation in RELATIONS, f"uncontrolled relation {assertion['relation']!r}")
    string_list(assertion["qualifiers"], "assertion.qualifiers")
    polarity = assertion.get("polarity", "affirmed")
    require(polarity in ("affirmed", "negated"), "assertion.polarity must be affirmed or negated")
    if "evidence_terms" in assertion:
        terms = assertion["evidence_terms"]
        fields(terms, "assertion.evidence_terms", (), {"subject", "object", "relation"})
        for key, value in terms.items():
            text_field(value, f"assertion.evidence_terms.{key}")
    require(isinstance(record["evidence_type"], str) and record["evidence_type"] in EVIDENCE_TYPES,
            "invalid evidence_type")
    if building:
        record = dict(record, assertion=dict(assertion, relation=relation, polarity=polarity))
    extra = record.get("additional_evidence", [])
    require(isinstance(extra, list), "additional_evidence must be a list")
    seen_evidence = set()
    for entry in evidence_entries(record):
        check_evidence(entry)
        evidence_key = (canonical(entry["evidence_location"]), normalize(entry["evidence_snippet"]))
        require(evidence_key not in seen_evidence, "duplicate evidence at the same source location")
        seen_evidence.add(evidence_key)
    check_provenance(record["provenance"])
    text_field(record["confidence_basis"], "confidence_basis")
    if record["evidence_type"] == "indirect_inference":
        text_field(record.get("inference_basis"), "inference_basis")
    elif "inference_basis" in record:
        raise Invalid("inference_basis requires indirect_inference")
    expected = identifier(record)
    if "identifier" in record:
        require(record["identifier"] == expected, "identifier digest does not match the normalized record")
    return dict(record, identifier=expected)


class Sources:
    """Match evidence within the identified source segment."""

    def __init__(self, path, source_id=None):
        path = Path(path)
        self.segments = []
        self.plain_text = None
        self.source_id = source_id
        self.status = "readable"
        self.reason = None
        if path.suffix.lower() == ".json":
            manifest = read_json(path)
            fields(manifest, "source manifest", {"status", "segments"}, {"reason"})
            self.status, self.segments = manifest["status"], manifest["segments"]
            self.reason = manifest.get("reason")
            require(self.status in ("readable", "partial", "unreadable"), "invalid source status")
            require(isinstance(self.segments, list), "source segments must be a list")
            require(bool(self.segments) == (self.status != "unreadable"), "source status conflicts with segment availability")
            if self.status != "readable":
                text_field(self.reason, "source reason")
            for segment in self.segments:
                fields(segment, "source segment", {"location", "text"})
                validate_location(segment["location"])
                require("char_start" not in segment["location"], "segment offsets belong only on evidence locations")
                text_field(segment["text"], "source segment text")
        else:
            self.source_id = source_id or path.name
            self.plain_text = path.read_bytes().decode("utf-8-sig")
            if not self.plain_text.strip():
                self.status = "unreadable"
                self.reason = "source text is empty or has no readable text layer"

    def candidates(self, location):
        if self.plain_text is not None and location["source_id"] == self.source_id:
            keys = location.keys() - {"source_id", "char_start", "char_end"}
            if keys == {"line_start", "line_end"}:
                lines = self.plain_text.splitlines(keepends=True)
                if location["line_end"] <= len(lines):
                    yield "".join(lines[location["line_start"] - 1:location["line_end"]])
            elif not keys:
                yield self.plain_text
        for segment in self.segments:
            if all(segment["location"].get(key) == value for key, value in location.items()
                   if key not in {"char_start", "char_end"}):
                yield segment["text"]

    def match(self, entry):
        snippet = entry["evidence_snippet"]
        location = entry["evidence_location"]
        require(self.status != "unreadable", self.reason or "source unreadable")
        candidates = list(self.candidates(location))
        require(candidates, f"source location not found: {location}")
        matched_segments = []
        for candidate in candidates:
            if "char_start" in location:
                if location["char_end"] > len(candidate):
                    continue
                start, end = location["char_start"], location["char_end"]
                excerpt = candidate[start:end]
                exact = int(snippet == excerpt)
                normalized = int(normalize(snippet) == normalize(excerpt))
                if not (exact or normalized) or not excerpt_pattern(excerpt).match(candidate, start):
                    continue
            else:
                exact = sum(1 for _ in excerpt_pattern(snippet).finditer(candidate))
                normalized = sum(1 for _ in excerpt_pattern(normalize(snippet)).finditer(normalize(candidate)))
            if normalized or exact:
                matched_segments.extend(["exact" if exact else "normalized"] * max(exact, normalized))
        require(matched_segments, f"evidence snippet does not match source at {location}")
        require(len(matched_segments) == 1, f"ambiguous source location: {location}")
        return matched_segments[0]


def evidence_checks(record):
    """Reject direct claims with observable conflicts. Surface uncertain readings for review."""
    assertion = record["assertion"]
    warnings = atom_warnings(assertion)
    if record["evidence_type"] != "direct_evidence":
        return warnings
    excerpts = [entry["evidence_snippet"] for entry in evidence_entries(record)]
    terms = assertion.get("evidence_terms", {})
    for key in ("subject", "object"):
        term = terms.get(key, assertion[key])
        require(any(contains_term(excerpt, term) for excerpt in excerpts),
                f"direct evidence lacks assertion {key} term {term!r}")
    # Compare lexical quantities, including signs and percent. Review units and aggregation in context.
    claim_values = " ".join([assertion["subject"], assertion["object"], *assertion["qualifiers"]])
    require(quantities(claim_values) <= set().union(*(quantities(excerpt) for excerpt in excerpts)),
            "assertion quantities conflict with direct evidence")
    for qualifier in assertion["qualifiers"]:
        if not any(contains_term(excerpt, qualifier) for excerpt in excerpts):
            warnings.append(f"qualifier needs contextual review: {qualifier}")

    warnings.extend(relation_checks(assertion, terms, excerpts))
    return warnings


def relation_checks(assertion, terms, excerpts):
    relation = assertion["relation"]
    subject, obj = (terms.get(key, assertion[key]) for key in ("subject", "object"))
    clauses = [clause for excerpt in excerpts for clause in CLAUSE_BREAK.split(excerpt) if clause.strip()]
    object_clauses = [clause for clause in clauses if contains_term(clause, obj)]
    both_terms = [clause for clause in object_clauses if contains_term(clause, subject)]
    context = both_terms or object_clauses
    opposites = {"increases": {"decreases", "no_significant_difference"},
                 "decreases": {"increases", "no_significant_difference"},
                 "activates": {"inhibits"}, "inhibits": {"activates"},
                 "causes": {"associated_with"}}
    opposing = [cue for key in sorted(opposites.get(relation, ())) for cue in RELATIONS[key]]
    cues = RELATIONS[relation]
    if "relation" in terms:
        custom_cue = terms["relation"]
        require(not any(contains_term(custom_cue, cue) for cue in opposing),
                f"assertion relation conflicts with direct evidence term: {relation}")
        require(any(contains_term(excerpt, custom_cue) for excerpt in excerpts),
                "direct evidence lacks the specified relation term")
        cues = (*cues, custom_cue)
    matching = [(clause, cue) for clause in context for cue in cues if contains_term(clause, cue)]
    local_negations = [bool(re.search(NEGATED_RELATION + term_pattern(cue), normalize(clause).casefold()))
                       for clause, cue in matching]
    if assertion.get("polarity", "affirmed") == "affirmed":
        if relation in {"increases", "decreases"}:
            require(not any(contains_term(clause, cue) for clause in context
                            for cue in ("unchanged", "remained constant", "保持不变", "无变化")),
                    f"assertion relation conflicts with direct evidence: {relation}")
        conflict = any(contains_term(clause, cue) for clause in context for cue in opposing)
        require(matching or not conflict, f"assertion relation conflicts with direct evidence: {relation}")
        if relation != "no_significant_difference" and local_negations:
            require(not all(local_negations),
                    f"assertion polarity conflicts with direct evidence: {relation}")
        if relation == "causes" and not matching:
            no_cause = (r"\b(?:did not establish|does not establish|cannot establish|could not establish|"
                        r"no evidence of|no evidence for)\b[^.;。；]*\b(?:caus\w+|effect)\b|"
                        r"(?:无法|未能|不能)(?:证明|建立|确定)[^。；]*因果")
            require(not any(re.search(no_cause, clause, re.I) for clause in clauses),
                    "assertion causal relation conflicts with direct evidence")
        if relation == "outperforms" and both_terms:
            directed_subject, directed_object = term_pattern(subject), term_pattern(obj)
            reversed_passive = directed_subject + r"\s+(?:is|was|are|were)\s+outperformed\s+by\s+" + directed_object
            for clause, cue in matching:
                reversed_active = directed_object + r"\s+" + term_pattern(cue) + r"\s+" + directed_subject
                require(not re.search(f"(?:{reversed_active}|{reversed_passive})", normalize(clause).casefold()),
                        "assertion comparison direction conflicts with direct evidence")
        if conflict or (relation != "no_significant_difference" and any(local_negations)):
            return [f"review competing relation cues in direct evidence: {relation}"]
    elif matching:
        require(any(local_negations), "negated assertion lacks a direct negation cue")
        if not all(local_negations):
            return [f"review competing relation cues in direct evidence: {relation}"]
    return [] if matching else [f"review direct relation support in context: {relation}"]


def check_records(records, sources=None, building=False):
    require(isinstance(records, list), "nanopubs must be an array")
    normalized, warnings, matches, errors = [], [], [], []
    seen = set()
    for index, record in enumerate(records, 1):
        try:
            record = check_record(record, building)
            key = record["identifier"]
            require(key not in seen, "duplicate nanopublication identifier")
            if sources is not None:
                matches.extend(sources.match(entry) for entry in evidence_entries(record))
            warnings.extend(f"record {index}: {note}" for note in evidence_checks(record))
            normalized.append(record)
            seen.add(key)
        except Invalid as exc:
            errors.append(f"record {index}: {exc}")
    require(not errors, "\n".join(errors))
    if sources is None and normalized:
        warnings.append("source text absent: evidence locations and snippets were not independently matched")
    return normalized, warnings, matches
