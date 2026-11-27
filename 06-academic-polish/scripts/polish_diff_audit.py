#!/usr/bin/env python3
"""Inspect a manuscript or audit a completed academic language edit."""

import argparse
import bisect
import codecs
import difflib
import json
import math
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path


H = r"[^\S\r\n]"
NUMBER = r"[+＋−－-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:[.．]\d+)?|[.．]\d+)(?:(?:[eE]|\^)[+＋−－-]?\d+)?"
RANGE = rf"{NUMBER}(?:{H}*(?:[–—~～±×]|-(?=\d)|(?i:to)\b){H}*{NUMBER})?"
UNIT_SYMBOLS = (
    "m km cm mm µm μm um nm pm g kg mg µg μg ug ng pg t s ms µs μs ns min h hr d Hz kHz MHz GHz "
    "K mol mmol µmol μmol nmol M mM µM μM nM L l mL ml µL μL uL nL Pa kPa MPa GPa bar atm "
    "V mV A mA W kW J kJ eV N F Ω S Bq Gy Sv dB bp kb rpm ppm ppb px cells copies CFU wt vol "
    "°C °F % ％ ‰ ° ℃ ℉ 小时 分钟 毫秒 微秒 纳秒 秒钟 秒 天 千克 毫克 微克 克 千米 厘米 毫米 "
    "微米 纳米 米 毫升 微升 升 摄氏度 分贝 キログラム ミリ秒 ミリメートル"
).split()
UNIT_NAMES = (
    r"(?i:seconds?|minutes?|hours?|days?|weeks?|months?|years?|kilograms?|grams?|milligrams?|"
    r"kilometers?|kilometres?|meters?|metres?|centimeters?|centimetres?|millimeters?|millimetres?|"
    r"liters?|litres?|milliliters?|millilitres?|bytes?|bits?|pixels?|percent)"
)
UNIT_BASE = "|".join(map(re.escape, sorted(UNIT_SYMBOLS, key=len, reverse=True)))
UNIT = rf"(?:{UNIT_BASE}|{UNIT_NAMES})(?:\^[+−-]?\d+|[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+|[−-]\d+|[23])?(?![A-Za-z0-9µμΩ°])"
UNIT_EXPRESSION = rf"{H}*{UNIT}(?:(?:{H}*[/·⋅]{H}*|{H}+(?=\w+[-−⁻^])){UNIT})*"
UNIT_FOLLOWING = re.compile(UNIT_EXPRESSION)
MEASURED_RANGE_TAIL = re.compile(rf"{H}*(?:[–—~～±×-]|(?i:to)\b){H}*{NUMBER}{UNIT_EXPRESSION}")
WORD_OR_UNIT = re.compile(r"[\wµμ]+|[^\w\s]", re.UNICODE)

ENV = r"(?:equation|align|alignat|gather|multline|split|eqnarray|displaymath|math)\*?"
BRACED_KEY = r"\{(?:[^{}]|\{[^{}]*\})+\}"
MATH = (
    r"(?<!\\)\$\$(?:(?!\$\$)[\s\S])+?\$\$"
    r"|(?<![\\$])\$(?!\$)(?:\\.|[^$\\\r\n])+\$(?![$\d])"
    r"|\\\((?:(?!\\\))[\s\S])*\\\)|\\\[(?:(?!\\\])[\s\S])*\\\]"
    rf"|\\begin\{{(?P<math_env>{ENV})\}}(?:(?!\\end\{{(?P=math_env)\}})[\s\S])*\\end\{{(?P=math_env)\}}"
    rf"|\\ensuremath{H}*{BRACED_KEY}"
)
CITATION_NUMBER = r"\d+[a-zA-Z]?"
CITATION = (
    rf"\\(?:[A-Za-z]*[Cc]ite[A-Za-z]*|nocite)\*?{H}*(?:\[[^\]\r\n]*\]{H}*){{0,2}}{BRACED_KEY}"
    rf"|[\[［【]{H}*{CITATION_NUMBER}(?:{H}*[,，;；–—-]{H}*{CITATION_NUMBER})*{H}*[\]］】]"
    r"|[⁰¹²³⁴⁵⁶⁷⁸⁹]+(?:[⁻,–][⁰¹²³⁴⁵⁶⁷⁸⁹]+)*"
    r"|\((?:[A-ZÀ-ÖØ-Þ][\w’'-]+(?:[^()\r\n;]{0,70})?,\s*(?:18|19|20)\d{2}[a-z]?)(?:;[^()\r\n]*?)*\)"
    r"|(?<!\w)[A-ZÀ-ÖØ-Þ][\w’'-]+(?: +et al\.)? +\((?:18|19|20)\d{2}[a-z]?\)"
)
REF_NUMBER = r"(?:[A-Za-z]?\d+(?:\.\d+)*(?:\([A-Za-z](?:[–-][A-Za-z])?\)|[A-Za-z])?|[IVXLCDM]+|[一二三四五六七八九十]+)(?![A-Za-z0-9_])"
REF_ID = rf"(?:\({REF_NUMBER}\)|{REF_NUMBER})"
REFERENCE = (
    rf"\\(?:[Cc]ref|[Aa]utoref|eqref|ref|pageref|label)\*?{H}*{BRACED_KEY}"
    rf"|(?:(?<![A-Za-z0-9_])(?:(?i:figs?|eqs?)\.{H}*|(?i:figures?|figs?|tables?|eqs?|equations?){H}+)|[图圖表図]{H}*)"
    rf"{REF_ID}(?:{H}*(?:[,，–—~-]|(?i:and|to)\b|和|、){H}*{REF_ID})*"
    rf"|第{H}*{REF_NUMBER}{H}*[图圖表図]"
)
STATISTIC = (
    rf"(?<![A-Za-z0-9_])(?:[Aa]djusted{H}+)?(?:[pPqQ](?:[- ]?[Vv]alue)?|[nNtFrRzZdD]|OR|HR|RR|χ[²2]|R[²2]|β|α|η[²2])"
    rf"(?:\({H}*{NUMBER}(?:{H}*,{H}*{NUMBER})?{H}*\))?{H}*(?:<=|>=|==|[<>=≤≥≈≃≠]){H}*{RANGE}"
    rf"|(?<![A-Za-z0-9_]){NUMBER}{H}*[%％]{H}*(?:CI|CrI|confidence interval|置信区间){H}*[:：]?{H}*"
    rf"(?:[\[(]{H}*{NUMBER}{H}*[,，–—]{H}*{NUMBER}{H}*[\])]|{RANGE})"
)
ENTITY = re.compile(
    rf"(?P<formula>{MATH})|(?P<citation>{CITATION})|(?P<reference>{REFERENCE})"
    rf"|(?P<statistic>{STATISTIC})|(?P<number>(?:(?:<=|>=|[<>=≤≥≈≃≠]){H}*)?{RANGE})"
)
ABBREVIATION = re.compile(
    r"(?i)(?:\b(?:e\.g|i\.e|a\.m|p\.m|et al|etc|vs|cf|figs?|eqs?|no|nos|dr|prof|mr|mrs|ms|st)\."
    r"|(?<!\w)[a-z]\.(?= +[A-ZÀ-Ö])|(?:\b[a-z]\.){2,})"
)
SENTENCE_END = re.compile(r"[.!?。！？]+[\"'”’）)\]」』】]*(?=\s|$)|[。！？]+[\"'”’）)\]」』】]*|\r?\n[ \t]*(?:\r?\n)+")
NEGATION = re.compile(
    r"(?i)\b(?:not(?!\s+only\b)|never|no(?!\.\s*\d)|without|neither|nor|cannot|none|lack(?:s|ed|ing)?)\b"
    r"|\w+n['’]t\b|不(?!仅|但)|未(?!来)|非(?!常)|無い|無|ない|なかった|ません|ずに"
)
QUALIFIER = re.compile(
    r"(?i)\b(?:may|might|could|can|potential(?:ly)?|possibl[ey]|suggest(?:s|ed|ing)?|likely|unlikely|probably|"
    r"approximately|about|roughly|nearly|almost|at (?:most|least)|up to|(?:more|less|greater|fewer) than|"
    r"all|some|any|only|every|trend(?:s)?|"
    r"prov(?:e|es|ed|ing|en)|demonstrat(?:e|es|ed|ing)|always|significan(?:tly|t)|guarantee(?:s|d)?|certain(?:ly)?)\b"
    r"|可能性|可能|或许|或許|提示|表明|证[明实]|證[明實]|一定|总是|總是|显著|顯著|大约|约为|近似|至少|至多|おそらく|示唆|有意|約"
)
RELATION = re.compile(
    r"(?i)\b(?:caus(?:e|es|ed|ing|al|ality)|lead(?:s|ing)? to|led to|result(?:s|ed|ing)? (?:in|from)|"
    r"due to|because(?: of)?|induc(?:e|es|ed|ing)|associat(?:e|es|ed|ion|ions)|"
    r"correlat(?:e|es|ed|ion|ions)|link(?:ed|s)? (?:to|with)|predict(?:s|ed|ive)?)\b"
    r"|因果|导致|引起|由此|源于|相关|关联|相関|引き起こす|原因"
)
CLAUSE_BREAK = re.compile(r"(?i)\b(?:but|whereas|although|while|however|or|nor|because)\b|[;；]|但是|然而|而非|或者|にもかかわらず|しかし")
MARKERS = ((NEGATION, "negation_drift"), (QUALIFIER, "qualifier_drift"), (RELATION, "relation_drift"))
MOJIBAKE = re.compile(r"\ufffd|[\ud800-\udfff]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]|Ã[\u0080-\u00bf]|Â[\u0080-\u00bf]|â[€™œž]")
MARKDOWN_BLOCK = re.compile(r"(?m)^(?:[ \t]{0,3}#{1,6}[ \t]+[^\r\n]*|[ \t]*(?:[-*+]|\d+[.)])[ \t]+[^\r\n]*)")
PARAGRAPH_BREAK = re.compile(r"\r?\n(?:[ \t]*\r?\n)+")


class InputError(ValueError):
    """An input cannot be read without guessing or dropping characters."""


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    kind: str
    text: str


def issue(code, message, severity="error", **details):
    return {"code": code, "severity": severity, "message": message, **details}


def valid_text(value):
    return isinstance(value, str) and bool(value.strip()) and not MOJIBAKE.search(value)


def read_text(path):
    data = Path(path).read_bytes()
    encoding = "utf-8"
    for bom, name in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                      (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"),
                      (codecs.BOM_UTF8, "utf-8-sig")):
        if data.startswith(bom):
            encoding = name
            break
    try:
        return data.decode(encoding, errors="strict"), encoding
    except UnicodeDecodeError as error:
        raise InputError(f"Cannot decode {Path(path).name} as {encoding} at byte {error.start}.") from error


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"Repeated JSON key {key!r}. Use glossary rows to represent multiple entries.")
        result[key] = value
    return result


def read_json(path):
    text, _ = read_text(path)

    def reject_constant(value):
        raise InputError(f"Nonstandard JSON constant {value}.")

    def finite_float(value):
        parsed = float(value)
        if not math.isfinite(parsed):
            raise InputError(f"JSON number out of range: {value}.")
        return parsed

    return json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant, parse_float=finite_float)


def entities(text, literals=()):
    spans = []
    cursor = 0
    while match := ENTITY.search(text, cursor):
        start, end = match.span()
        kind = match.lastgroup
        if kind in ("number", "statistic") and (unit := UNIT_FOLLOWING.match(text, end)):
            end = unit.end()
            if kind == "number":
                kind = "quantity"
            if tail := MEASURED_RANGE_TAIL.match(text, end):
                end = tail.end()
        spans.append(Span(start, end, kind, text[start:end]))
        cursor = end
    for literal in literals:
        for match in re.finditer(rf"(?={re.escape(literal)})", text):
            spans.append(Span(match.start(), match.start() + len(literal), "protected_span", literal))
    return sorted(spans, key=lambda span: (span.start, span.end, span.kind))


def masked(text, spans, fill="\x00"):
    pieces = []
    cursor = 0
    for span in sorted(spans, key=lambda item: item.start):
        if span.end <= cursor:
            continue
        start = max(cursor, span.start)
        pieces.extend((text[cursor:start], fill * (span.end - start)))
        cursor = span.end
    pieces.append(text[cursor:])
    return "".join(pieces)


def sentences(text, protected):
    visible = masked(text, protected)
    abbreviations = [Span(m.start(), m.end(), "", "") for m in ABBREVIATION.finditer(visible)]
    visible = masked(visible, abbreviations)
    boundaries = {0, len(text)}
    boundaries.update(match.end() for match in SENTENCE_END.finditer(visible))
    for match in MARKDOWN_BLOCK.finditer(text):
        if visible[match.start()] != "\x00" or re.match(r"[ \t]*\d+[.)][ \t]+", match.group()):
            boundaries.update((match.start(), match.end()))
    boundaries = sorted(boundaries)
    spans = []
    for start, end in zip(boundaries, boundaries[1:]):
        fragment = text[start:end]
        left = start + len(fragment) - len(fragment.lstrip())
        right = start + len(fragment.rstrip())
        if left < right:
            spans.append(Span(left, right, "sentence", text[left:right]))
    return spans


def languages(text):
    counts = {
        "latin": len(re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ]", text)),
        "han": len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003134f]", text)),
        "kana": len(re.findall(r"[\u3041-\u309f\u30a1-\u30fa\uff66-\uff9f]", text)),
    }
    candidates = []
    if counts["latin"]:
        candidates.append("en_candidate")
    if counts["han"]:
        candidates.append("han_zh_or_ja")
    if counts["kana"]:
        candidates.append("ja_candidate")
    return {"characters": counts, "candidates": candidates, "mixed_script": bool(counts["latin"] and (counts["han"] or counts["kana"]))}


def glossary_rows(raw):
    if isinstance(raw, dict):
        return [{"source": source, "target": target} for source, target in raw.items()]
    if isinstance(raw, list):
        return raw
    raise InputError("Glossary must be a source-to-target object or a list of source/target rows.")


def glossary_index(rows, issues, conflicts):
    targets_by_source = {}
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not all(valid_text(row.get(field)) for field in ("source", "target")):
            issues.append(issue("glossary_row", "Expected readable source and target strings.", row=index))
            continue
        source, target = row["source"].strip(), row["target"].strip()
        targets_by_source.setdefault(source.casefold(), set()).add(target)
    for source, targets in targets_by_source.items():
        indirect = {mapped for target in targets for mapped in targets_by_source.get(target.casefold(), ()) if mapped != target}
        if len(targets) > 1 or indirect:
            conflicts[source] = sorted(targets | indirect)
    index = {source: next(iter(targets)) for source, targets in targets_by_source.items() if source not in conflicts}
    for target in list(index.values()):
        index.setdefault(target.casefold(), target)
    return index


def term_pattern(index):
    options = []
    for term in sorted(index, key=lambda value: (-len(value), value)):
        left = r"(?<![A-Za-z0-9_À-ÖØ-öø-ÿ])" if re.match(r"[A-Za-z0-9_À-ÖØ-öø-ÿ]", term) else ""
        right = r"(?![A-Za-z0-9_À-ÖØ-öø-ÿ])" if re.match(r"[A-Za-z0-9_À-ÖØ-öø-ÿ]", term[-1]) else ""
        options.append(left + re.escape(term) + right)
    return re.compile("|".join(options), re.IGNORECASE) if options else None


def term_counts(text, pattern, index, approved_only=False):
    counts = Counter()
    residual = Counter()
    first_word = len(text) - len(text.lstrip(' \t\r\n\x00"\'“‘（([{'))
    if pattern:
        for match in pattern.finditer(text):
            spelling = match.group()
            target = index.get(spelling.casefold())
            if target is None:
                continue
            # Allow sentence-initial capitalization for a lowercase glossary target.
            title = target[:1].upper() + target[1:]
            at_start = match.start() == first_word
            if approved_only and spelling != target and not (at_start and spelling == title):
                residual[(spelling, target)] += 1
            counts[target] += 1
    return counts, residual


def source_problems(source):
    if not isinstance(source, str) or not source.strip():
        return [issue("empty_source", "No readable manuscript text was supplied.")]
    if not valid_text(source):
        return [issue("garbled_source", "Source contains replacement characters, controls or likely mojibake.")]
    return []


def protected_literals(case, source, issues):
    literals = case.get("protected_spans", [])
    if not isinstance(literals, list) or not all(valid_text(item) for item in literals):
        issues.append(issue("protected_spans", "protected_spans must be a list of nonempty readable strings."))
        return []
    for item in literals:
        if item not in source:
            issues.append(issue("protected_span_missing", "A declared protected span was not found in the source.", text=item))
    return list(dict.fromkeys(literals))


def inspect_source(source, rows, case):
    issues = source_problems(source)
    if issues:
        return {"status": "unable_to_audit", "issues": issues}
    conflicts = {}
    glossary_index(rows, issues, conflicts)
    protected = entities(source, protected_literals(case, source, issues))
    visible = masked(source, protected)
    source_sentences = sentences(source, protected)
    report_conflicts(visible, source_sentences, conflicts, issues, "error")
    check_math_delimiters(visible, issues)
    return {
        "status": "failed" if any(item["severity"] == "error" for item in issues) else "passed",
        "issues": issues,
        "language_profile": languages(visible),
        "sentence_count": len(source_sentences),
        "protected_entities": [vars(span) for span in protected],
    }


def compare_entities(before, after, issues, **location):
    changed = False
    for kind in sorted({span.kind for span in before + after}):
        original = [span.text for span in before if span.kind == kind]
        revised = [span.text for span in after if span.kind == kind]
        if original != revised:
            changed = True
            issues.append(issue("protected_entity_drift", "Protected literal sequence changed.", entity_type=kind, original=original, revised=revised, **location))
    if not changed and [(span.kind, span.text) for span in before] != [(span.kind, span.text) for span in after]:
        issues.append(issue("protected_entity_order", "Protected literals of different types changed order.", **location))


def report_conflicts(visible, spans, conflicts, issues, severity):
    locked = set()
    for key, targets in conflicts.items():
        pattern = term_pattern([key])
        locations = [number for number, span in enumerate(spans, 1)
                     if pattern.search(visible, span.start, span.end)]
        locked.update(locations)
        issues.append(issue("glossary_conflict", "Glossary has competing targets or a target that is remapped.",
                            severity, source=key, targets=targets, original_sentences=locations))
    return locked


def check_math_delimiters(visible, issues):
    if re.search(rf"(?<!\\)\$(?:\$|(?=[^\d \t]))|\\[\[\]()]|\\(?:begin|end)\{{{ENV}\}}", visible):
        issues.append(issue("math_delimiter", "Review an unmatched or unsupported math delimiter before editing.", "warning"))


def compare_markers(before, after, issues, location):
    before_breaks, after_breaks = [list(CLAUSE_BREAK.finditer(text)) for text in (before, after)]
    same_breaks = [m.group().casefold() for m in before_breaks] == [m.group().casefold() for m in after_breaks]
    before_offsets, after_offsets = [[m.start() for m in matches] for matches in (before_breaks, after_breaks)]
    review = []
    for pattern, code in MARKERS:
        original_matches, revised_matches = [list(pattern.finditer(text)) for text in (before, after)]
        original = [m.group().casefold() for m in original_matches]
        revised = [m.group().casefold() for m in revised_matches]
        if original or revised:
            review.append(code.removesuffix("_drift"))
        if original != revised:
            issues.append(issue(code, "Meaning-bearing markers changed. Verify scope and restore the original strength or relation.", original=original, revised=revised, **location))
        elif original and same_breaks and before_breaks:
            original_clauses = [bisect.bisect_left(before_offsets, marker.start()) for marker in original_matches]
            revised_clauses = [bisect.bisect_left(after_offsets, marker.start()) for marker in revised_matches]
            if original_clauses != revised_clauses:
                issues.append(issue("marker_scope_drift", "A meaning-bearing marker moved across a retained clause boundary.", marker_type=code, original_clauses=original_clauses, revised_clauses=revised_clauses, **location))
    return review


def line_location(text):
    starts = [0] + [match.end() for match in re.finditer("\n", text)]

    def locate(offset):
        line = bisect.bisect_right(starts, offset)
        return {"line": line, "column": offset - starts[line - 1] + 1}

    return locate


def evidence_locations(visible, spans, aligned):
    if not aligned:
        return []
    boundaries = [match.end() for match in PARAGRAPH_BREAK.finditer(visible) if match.start() >= spans[0].start]
    paragraph_at = [bisect.bisect_right(boundaries, span.start) for span in spans]
    first_in_paragraph = {}
    for number, paragraph in enumerate(paragraph_at, 1):
        first_in_paragraph.setdefault(paragraph, number)
    locations = []
    for _, _, item in aligned:
        first, last = item["original_sentences"]
        paragraph = paragraph_at[first - 1]
        local = first - first_in_paragraph[paragraph] + 1
        label = (f"sentence {local}" if first == last else f"sentences {local}-{local + last - first}")
        locations.append(f"paragraph {paragraph + 1}, {label}")
    return locations


def sentence_changes(before, after):
    matcher = difflib.SequenceMatcher(None, [span.text for span in before], [span.text for span in after])
    return [
        {"operation": tag, "original_sentences": [i + 1, j] if i < j else None,
         "revised_sentences": [k + 1, l] if k < l else None}
        for tag, i, j, k, l in matcher.get_opcodes() if tag != "equal"
    ][:12]


def replay(source, revised, before_sentences, after_sentences, edits, issues, literals=()):
    """Align explicit edits at sentence boundaries and keep all intervening bytes as text."""
    source_start = {span.start: index for index, span in enumerate(before_sentences, 1)}
    source_end = {span.end: index for index, span in enumerate(before_sentences, 1)}
    revised_start = {span.start: index for index, span in enumerate(after_sentences, 1)}
    revised_end = {span.end: index for index, span in enumerate(after_sentences, 1)}
    locate = line_location(source)
    source_cursor = revised_cursor = 0
    aligned = []
    for index, edit in enumerate(edits, 1):
        if not isinstance(edit, dict) or not all(valid_text(edit.get(key)) for key in ("original", "revised", "edit_type", "rationale")):
            issues.append(issue("edit_fields", "Each edit needs readable original, revised, edit_type and rationale strings.", edit=index))
            continue
        original, replacement = edit["original"], edit["revised"]
        if original == replacement:
            issues.append(issue("edit_unchanged", "An edit row has identical original and revised text.", edit=index))
            continue
        matched = False
        start = source.find(original, source_cursor)
        while start >= 0:
            finish = start + len(original)
            new_start = revised_cursor + start - source_cursor
            new_finish = new_start + len(replacement)
            if (start in source_start and finish in source_end and new_start in revised_start
                    and new_finish in revised_end and revised.startswith(replacement, new_start)):
                if source[source_cursor:start] != revised[revised_cursor:new_start]:
                    break
                location = {"edit": index, "original_sentences": [source_start[start], source_end[finish]],
                            "revised_sentences": [revised_start[new_start], revised_end[new_finish]], **locate(start)}
                if source_start[start] != source_end[finish] and revised_start[new_start] != revised_end[new_finish]:
                    issues.append(issue("edit_group_too_broad", "Use one row per changed sentence. Group only a genuine split or merge.", **location))
                if PARAGRAPH_BREAK.search(original) or PARAGRAPH_BREAK.search(replacement):
                    # Paragraph-looking blank lines inside protected math are part of the literal.
                    if any(PARAGRAPH_BREAK.search(masked(text, entities(text, literals))) for text in (original, replacement)):
                        issues.append(issue("edit_paragraph_boundary", "A sentence edit cannot cross or introduce a paragraph boundary.", **location))
                aligned.append((original, replacement, location))
                source_cursor, revised_cursor = finish, new_finish
                matched = True
                break
            start = source.find(original, start + 1)
        if not matched:
            issues.append(issue("edit_alignment", "Edit does not match the next full sentence(s) in both texts with an unchanged intervening gap.", edit=index))
    if source[source_cursor:] != revised[revised_cursor:]:
        issues.append(issue("unlogged_change", "The edit rows do not replay all changes in the full text.", changed_blocks=sentence_changes(before_sentences, after_sentences)))
    return aligned


def pointer(document, field):
    if not field.startswith("/"):
        return document.get(field)
    for key in field[1:].split("/"):
        key = key.replace("~1", "/").replace("~0", "~")
        if isinstance(document, dict) and key in document:
            document = document[key]
        elif (isinstance(document, list) and re.fullmatch(r"0|[1-9][0-9]*", key)
              and len(key) <= len(str(len(document))) and int(key) < len(document)):
            document = document[int(key)]
        else:
            return None
    return document


JSON_TYPES = {"object": (dict,), "array": (list,), "string": (str,), "boolean": (bool,),
              "integer": (int,), "number": (int, float), "null": (type(None),)}
SCHEMA_KEYS = {"$schema", "$id", "title", "description", "default", "examples", "type", "required",
               "properties", "items", "enum", "const", "additionalProperties", "minLength", "minItems"}


def same_json(left, right):
    return json.dumps(left, sort_keys=True, ensure_ascii=True) == json.dumps(right, sort_keys=True, ensure_ascii=True)


ABSENT = object()


def schema_check(value, schema, path, issues):
    if not isinstance(schema, dict):
        issues.append(issue("contract_schema", "Expected an object describing the field.", path=path))
        return
    unknown = sorted(set(schema) - SCHEMA_KEYS)
    if unknown:
        issues.append(issue("contract_unsupported", "Contract includes constraints this auditor cannot verify.", path=path, keywords=unknown))
    types = schema.get("type", list(JSON_TYPES))
    types = [types] if isinstance(types, str) else types
    if not isinstance(types, list) or not types or not all(isinstance(item, str) and item in JSON_TYPES for item in types):
        issues.append(issue("contract_schema", "Invalid contract field type.", path=path))
    elif value is not ABSENT and not any(type(value) in JSON_TYPES[item] for item in types):
        issues.append(issue("contract_type", "Field has the wrong JSON type.", path=path, expected=types))
    if value is not ABSENT and "const" in schema and not same_json(value, schema["const"]):
        issues.append(issue("contract_const", "Field does not match the declared constant.", path=path))
    if "enum" in schema:
        options = schema["enum"]
        if not isinstance(options, list) or not options or (value is not ABSENT and not any(same_json(value, option) for option in options)):
            issues.append(issue("contract_enum", "Field is outside the declared enum.", path=path))
    for key, expected in (("minLength", str), ("minItems", list)):
        if key in schema:
            minimum = schema[key]
            if type(minimum) is not int or minimum < 0:
                issues.append(issue("contract_schema", "Invalid minimum constraint.", path=path, keyword=key))
            elif isinstance(value, expected) and len(value) < minimum:
                issues.append(issue("contract_minimum", "Field is below the declared minimum.", path=path, keyword=key))
    if "items" in schema:
        if isinstance(value, list) and value:
            for index, element in enumerate(value):
                schema_check(element, schema["items"], f"{path}/{index}", issues)
        else:
            schema_check(ABSENT, schema["items"], f"{path}/*", issues)
    required = schema.get("required", [])
    if not isinstance(required, list) or not all(isinstance(key, str) for key in required):
        issues.append(issue("contract_schema", "required must be a list of field names.", path=path))
    elif isinstance(value, dict):
        for key in sorted(set(required) - value.keys()):
            issues.append(issue("contract_required", "Required result field is missing.", path=f"{path}/{key}"))
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        issues.append(issue("contract_schema", "properties must be an object.", path=path))
        return
    additional = schema.get("additionalProperties", True)
    if not isinstance(additional, (bool, dict)):
        issues.append(issue("contract_schema", "additionalProperties must be a boolean or an object.", path=path))
    fields = value if isinstance(value, dict) else {}
    for key, spec in properties.items():
        schema_check(fields.get(key, ABSENT), spec, f"{path}/{key}", issues)
    extra_keys = fields.keys() - properties.keys()
    if additional is False:
        for key in sorted(extra_keys):
            issues.append(issue("contract_extra", "Result field is not declared by this contract.", path=f"{path}/{key}"))
    elif isinstance(additional, dict):
        for key in sorted(extra_keys) or ["*"]:
            schema_check(fields[key] if extra_keys else ABSENT, additional, f"{path}/{key}", issues)


def check_contract(case, result, issues):
    case_id = case.get("case_id")
    if (not (valid_text(case_id) or type(case_id) is int)
            or "case_id" not in result or not same_json(result["case_id"], case_id)):
        issues.append(issue("case_id", "Result case_id must equal the nonempty case case_id with the same JSON type."))
    if "output_contract" not in case:
        return {}
    contract = case["output_contract"]
    if isinstance(contract, dict) and set(contract) in ({"result.json"}, {"result_json"}):
        contract = next(iter(contract.values()))
    if isinstance(contract, list):
        schema = {"required": contract}
    elif isinstance(contract, dict) and ("required_fields" in contract or "fields" in contract):
        extra = set(contract) - {"required_fields", "fields"}
        if extra:
            issues.append(issue("contract_unsupported", "Extra contract directives require manual verification.", keywords=sorted(extra)))
        fields = contract.get("fields", [])
        schema = {"required": contract.get("required_fields", list(fields) if isinstance(fields, dict) else fields)}
        if isinstance(fields, dict):
            schema["properties"] = {key: field_schema(spec) for key, spec in fields.items()}
    elif isinstance(contract, dict) and set(contract) & SCHEMA_KEYS:
        schema = contract
    elif isinstance(contract, dict) and contract:
        schema = {"required": list(contract), "properties": {key: field_schema(spec) for key, spec in contract.items()}}
    else:
        issues.append(issue("contract_schema", "Unsupported output_contract representation."))
        return {}
    schema_check(result, schema, "", issues)
    return schema


def field_schema(spec):
    if isinstance(spec, str) and spec in JSON_TYPES:
        return {"type": spec}
    if isinstance(spec, str):
        return {"description": spec}
    return spec


def field_contract(schema, field, result):
    keys = field[1:].split("/") if field.startswith("/") else [field]
    for key in keys:
        key = key.replace("~1", "/").replace("~0", "~") if field.startswith("/") else key
        if not isinstance(schema, dict):
            return {}
        if isinstance(result, list):
            schema = schema.get("items", {})
        else:
            properties = schema.get("properties", {})
            schema = properties.get(key, schema.get("additionalProperties", {})) if isinstance(properties, dict) else {}
        result = pointer(result, "/" + key.replace("~", "~0").replace("/", "~1"))
    return schema if isinstance(schema, dict) else {}


def audit(source, result, case, rows, text_field="polished_text", edits_field="edits",
          evidence_field="evidence_and_limits", status_field="status", reason_field="status_reason"):
    issues = source_problems(source)
    unreadable = bool(issues)
    if not isinstance(result, dict):
        return {"status": "unable_to_audit", "issues": issues + [issue("result_type", "result.json must contain an object.")]}
    schema = check_contract(case, result, issues)
    revised, edits = pointer(result, text_field), pointer(result, edits_field)
    status = pointer(result, status_field)
    status_schema = field_contract(schema, status_field, result)
    if not valid_text(status) or (not {"enum", "const"} & status_schema.keys() and status not in ("success", "partial", "unable", "refused")):
        issues.append(issue("result_status", "A readable result status is required. Use a contract-defined status or a default status."))
    if not valid_text(pointer(result, reason_field)):
        issues.append(issue("status_reason", "A readable result status reason is required."))
    limits = pointer(result, evidence_field)
    if not (valid_text(limits) or isinstance(limits, (dict, list)) and limits):
        issues.append(issue("result_evidence", "Evidence and limits must contain a readable record."))
    if unreadable:
        if status in ("success", "partial", "refused") or revised not in ("", None) or edits not in ([], None):
            issues.append(issue("source_unavailable_claim", "An unreadable source cannot support a polished manuscript or edits."))
        return {"status": "unable_to_audit", "issues": issues}
    allow_rewrite = case.get("allow_rewrite", True)
    if type(allow_rewrite) is not bool:
        issues.append(issue("rewrite_scope", "allow_rewrite must be a boolean."))
    elif not allow_rewrite:
        if (revised != source and revised not in ("", None)) or edits not in ([], None):
            issues.append(issue("rewrite_scope", "This request permits no changes to the manuscript."))
        if revised != source or edits != []:
            for field, value, default in ((text_field, revised, source), (edits_field, edits, [])):
                spec = field_contract(schema, field, result)
                if value != default and not ("type" in spec or "enum" in spec or "const" in spec):
                    issues.append(issue("result_content", "The default layout requires the unchanged manuscript and an empty edit array.", field=field))
        return {"status": "failed" if issues else "passed", "issues": issues, "edits_aligned": 0}
    if not valid_text(revised) or not isinstance(edits, list):
        issues.append(issue("result_content", "Result needs readable full revised text and an array of edit rows."))
        return {"status": "unable_to_audit", "issues": issues}

    literals = protected_literals(case, source, issues)
    before_entities = entities(source, literals)
    after_entities = entities(revised, literals)
    before_visible = masked(source, before_entities)
    after_visible = masked(revised, after_entities)
    check_math_delimiters(before_visible, issues)
    if before_visible != after_visible:
        check_math_delimiters(after_visible, issues)
    compare_entities(before_entities, after_entities, issues)
    before_sentences = sentences(source, before_entities)
    after_sentences = sentences(revised, after_entities)
    aligned = replay(source, revised, before_sentences, after_sentences, edits, issues, literals)
    expected_locations = evidence_locations(before_visible, before_sentences, aligned)
    limit_schema = field_contract(schema, evidence_field, result)
    location_properties = limit_schema.get("properties", {})
    locations_allowed = (limit_schema.get("additionalProperties") is not False
                         or isinstance(location_properties, dict) and "sentence_locations" in location_properties)
    required_locations = bool(edits and evidence_field == "evidence_and_limits" and locations_allowed)
    if isinstance(limits, dict) and (required_locations or "sentence_locations" in limits):
        if limits.get("sentence_locations") != expected_locations:
            issues.append(issue("evidence_locations", "Sentence locations must match the source anchors of the edit rows.",
                                expected=expected_locations))
    conflicts = {}
    index = glossary_index(rows, issues, conflicts)
    locked_sentences = report_conflicts(before_visible, before_sentences, conflicts, issues, "warning")
    unprocessed = limits.get("unprocessed_sentences", []) if isinstance(limits, dict) else []
    if not isinstance(unprocessed, list) or not all(type(number) is int and 1 <= number <= len(before_sentences)
                                                    for number in unprocessed):
        issues.append(issue("unprocessed_sentences", "Unprocessed sentence numbers must refer to the original manuscript."))
        unprocessed = []
    unprocessed = set(unprocessed)
    if status in ("success", "partial", "unable", "refused"):
        if conflicts and status != "partial":
            issues.append(issue("glossary_conflict_status", "Glossary conflicts require a partial result."))
        if unprocessed and status != "partial":
            issues.append(issue("unprocessed_status", "An explicitly unprocessed range requires a partial result."))
        if status == "partial" and not (conflicts or unprocessed):
            issues.append(issue("partial_scope", "A partial result needs an unresolved glossary conflict or unprocessed sentence locations."))
    if status in ("unable", "refused") and (revised != source or edits):
        issues.append(issue("status_content", "An unable or refused result cannot include manuscript edits."))
    pattern = term_pattern(index)
    evidence = []
    for original, replacement, location in aligned:
        first, last = location["original_sentences"]
        if any(number in locked_sentences for number in range(first, last + 1)):
            issues.append(issue("glossary_conflict_edit", "A sentence with an unresolved glossary conflict was edited.", **location))
        if any(number in unprocessed for number in range(first, last + 1)):
            issues.append(issue("unprocessed_edit", "An edit overlaps a sentence declared unprocessed.", **location))
        local_before, local_after = entities(original, literals), entities(replacement, literals)
        compare_entities(local_before, local_after, issues, **location)
        before = masked(original, local_before)
        after = masked(replacement, local_after)
        semantic_review = compare_markers(before, after, issues, location)
        expected, _ = term_counts(before, pattern, index)
        observed, _ = term_counts(after, pattern, index)
        if expected != observed:
            issues.append(issue("term_coverage", "Glossary concept occurrence counts changed in this edit.", original=dict(expected), revised=dict(observed), **location))
        matcher = difflib.SequenceMatcher(None, WORD_OR_UNIT.findall(original), WORD_OR_UNIT.findall(replacement))
        changed_blocks = [tag for tag, *_ in matcher.get_opcodes() if tag != "equal"]
        evidence.append({**location, "token_change_blocks": dict(Counter(changed_blocks)), "semantic_review": semantic_review})
    residual = Counter()
    # Unchanged deferred sentences may also contain otherwise normal glossary terms.
    locked_texts = Counter(before_sentences[number - 1].text for number in locked_sentences | unprocessed)
    for span in after_sentences:
        if locked_texts[span.text]:
            locked_texts[span.text] -= 1
            continue
        _, found = term_counts(after_visible[span.start:span.end], pattern, index, approved_only=True)
        residual.update(found)
    for (spelling, target), count in sorted(residual.items()):
        issues.append(issue("term_inconsistent", "Glossary spelling remains inconsistent in the full revised text.", observed=spelling, expected=target, count=count))

    return {
        "status": "failed" if any(item["severity"] == "error" for item in issues) else "passed",
        "issues": issues,
        "language_profile": languages(before_visible),
        "original_sentence_count": len(before_sentences),
        "revised_sentence_count": len(after_sentences),
        "protected_entity_count": len(before_entities),
        "edits_aligned": len(aligned),
        "sentence_locations": expected_locations,
        "edit_evidence": evidence,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("inspect", "audit"):
        sub = commands.add_parser(command)
        sub.add_argument("--source", required=True, help="Original manuscript text file")
        sub.add_argument("--case", required=command == "audit", help="Case metadata JSON")
        sub.add_argument("--glossary", help="Additional glossary JSON, merged with inline case entries")
        sub.add_argument("--report", help="Write the diagnostic JSON to this path instead of stdout")
        if command == "audit":
            sub.add_argument("--result", required=True, help="Completed result JSON")
            sub.add_argument("--text-field", default="polished_text", help="Field name or JSON Pointer to the full text")
            sub.add_argument("--edits-field", default="edits", help="Field name or JSON Pointer to the edit list")
            sub.add_argument("--evidence-field", default="evidence_and_limits", help="Field name or JSON Pointer to evidence and limits")
            sub.add_argument("--status-field", default="status", help="Field name or JSON Pointer to the result status")
            sub.add_argument("--reason-field", default="status_reason", help="Field name or JSON Pointer to the status reason")
    args = parser.parse_args(argv)
    input_paths = [path for path in (args.source, args.case, args.glossary, getattr(args, "result", None)) if path]
    try:
        case = read_json(args.case) if args.case else {}
        if not isinstance(case, dict):
            raise InputError("Case JSON must contain an object.")
        case_dir = Path(args.case).parent if args.case else Path()
        attachment = case.get("source")
        declared_source = (case_dir / attachment
                           if isinstance(attachment, str) and Path(attachment).suffix.lower() in (".txt", ".md") else None)
        inline = case.get("glossary", [])
        declared_glossary = case_dir / inline if isinstance(inline, str) else None
        input_paths.extend(path for path in (declared_source, declared_glossary) if path is not None)
        source, encoding = read_text(args.source)
        if declared_source is not None:
            original, _ = read_text(declared_source)
            if original != source:
                raise InputError("Source snapshot differs from the plaintext manuscript declared by the case.")
        if inline is None:
            inline = []
        if declared_glossary is not None:
            inline = read_json(declared_glossary)
            if args.glossary and not same_json(inline, read_json(args.glossary)):
                raise InputError("Explicit glossary differs from the glossary attachment declared by the case.")
            args.glossary = None
        rows = glossary_rows(inline)
        if args.glossary:
            rows += glossary_rows(read_json(args.glossary))
        if args.command == "inspect":
            report = inspect_source(source, rows, case)
        else:
            report = audit(source, read_json(args.result), case, rows, args.text_field, args.edits_field,
                           args.evidence_field, args.status_field, args.reason_field)
        report["source_encoding"] = encoding
    except (ValueError, OSError, RecursionError) as error:
        report = {"status": "unable_to_audit", "issues": [issue("input_error", str(error))]}
    exit_code = {"passed": 0, "failed": 1, "unable_to_audit": 2}[report["status"]]
    try:
        if args.report:
            destination = Path(args.report)
            for item in map(Path, input_paths):
                if destination.resolve() == item.resolve() or (destination.exists() and item.exists() and destination.samefile(item)):
                    raise InputError("Audit report must use a separate path from all inputs.")
            destination.write_text(json.dumps(report, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
        else:
            print(json.dumps(report, ensure_ascii=True, indent=2))
    except (InputError, OSError, UnicodeError, RuntimeError) as error:
        print(f"Unable to write audit report: {error}", file=sys.stderr)
        return 2
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
