"""Resolve citation anchors, audit a draft, and synchronize its bibliography."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
import unicodedata

sys.dont_write_bytecode = True
from ref_parser_converter import (
    HAN, YEAR, author_order, bibliography_lines, chinese_record, display_title,
    initials, missing_fields, name_parts, normal_text, normalize_doi, read_text, write_json,
    year_suffixes, paths_overlap, strict_json,
)


STYLES = ("gbt", "gbt-author-year", "apa", "bibtex")
NUMBER = re.compile(r"(?<![!\\])(?P<sup><sup>|\^)?(?P<open>\[|［)"
                    r"(?P<value>[ \t]*\d[\d \t,，、;；\-–—−]*)"
                    r"(?P<close>\]|］)(?P<end></sup>)?(?!\()")
LATEX_HEAD = r"\\(?P<command>cite|citep|citet|autocite|parencite|textcite|supercite)(?![A-Za-z@])\*?"
LATEX_COMMAND = re.compile(LATEX_HEAD)
LATEX = re.compile(LATEX_HEAD +
                   r"(?:\s*\[(?P<first>[^\]\n]*)\])?(?:\s*\[(?P<second>[^\]\n]*)\])?"
                   r"\s*\{(?P<keys>[^{}\n]*)\}")
PARENS = re.compile(r"(?P<open>[(（])(?P<value>[^()（）\r\n]{2,800})[)）]")
DATE_TOKEN = r"(?:[12]\d{3}[a-z]*|n\.d\.(?:-[a-z]+)?)"
AUTHOR_YEAR = re.compile(
    r"(?P<author>[^;；]+?)\s*[,，]\s*(?P<year>" + DATE_TOKEN +
    r")(?P<locator>\s*[,，]\s*.+)?$", re.I)
NARRATIVE_DATE = re.compile(r"(?P<year>" + DATE_TOKEN + r")(?P<locator>\s*[,，]\s*.+)?$", re.I)
BIB_HEADING = re.compile(r"^\s*(?:#{1,6}\s+)?(?:\*\*)?"
                         r"(参考文献|文献目录|references|bibliography|works cited)"
                         r"(?:\*\*)?\s*[:：]?\s*#*\s*$", re.I)
NEXT_SECTION = re.compile(r"^\s*(?:#{1,6}\s+|(?:\*\*)?(?:附录|appendix|appendices|"
                          r"致谢|acknowledg(?:e)?ments?|补充材料|supplement(?:ary)? materials)"
                          r"(?:\b|(?=[：:一二三四五六七八九十A-Z0-9]))|"
                          r"\\(?:sub)*section\*?\{)", re.I)
BIB_ROW = re.compile(r"^\s*(?:[-*+]\s+)?(?:\[([1-9]\d{0,8})\]|［([1-9]\d{0,8})］|"
                     r"([1-9]\d{0,8})[.、．)]|\(([1-9]\d{0,8})\))\s*(?P<entry>.+)$")
BIB_NUMBER_PREFIX = re.compile(r"^(?:[-*+]\s+)?(?:[\[［(]\s*\d|\d+[.、．)]\s)")
DOI_IN_ROW = re.compile(r"(?:https?://(?:dx\.)?doi\.org/|\bDOI:\s*)[^\s<>]*"
                        r"|10\.\d{4,9}/[^\s<>]+", re.I)
PROTECTED = re.compile(
    r"(?ms)^[ \t]*(?P<fence>\x60{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]*(?P=fence)[\x60~]*[ \t]*(?:\r?$)|\Z)"
    r"|<!--.*?(?:-->|\Z)|(?P<tick>\x60+)[^\n]*?(?P=tick)"
    r"|(?<=\])\([^\n)]*\)|https?://[^\s<>]+")
CAPTION = re.compile(r"^\s*(?:[*_]{1,2})?(?:图|表|figure|fig\.?|table)\s*"
                     r"(?:[A-Z]?[0-9一二三四五六七八九十]+|[A-Z][.-]\d+)\b", re.I)
MANUAL_TEX_BIB = re.compile(r"\\begin\{thebibliography\}.*?(?:\\end\{thebibliography\}|\Z)", re.S)
TEX_BIBITEM = re.compile(r"\\bibitem(?:\[[^\]]*\])?\{([^{}]+)\}")
TEX_BIB_RESOURCE = re.compile(
    r"\\(?P<command>bibliography|addbibresource)(?:\[[^\]\r\n]*\])?\s*\{(?P<paths>[^{}\r\n]+)\}"
)
TEX_OPTIONS = re.compile(r"\\[A-Za-z@]+\*?(?:[ \t]*\[[^\]\r\n]*\])+")
LINK_DEF = re.compile(r"(?m)^[ \t]*\[([^\]\r\n]+)\]:[ \t]*\S")
LINK_LABELS = re.compile(r"\[([^\]\r\n]+)\]")
LINK_TAIL = re.compile(r"[ \t]*\[([^\]\r\n]*)\]")
TEX_PROTECTED = re.compile(
    r"(?m)(?<!\\)(?:\\\\)*%[^\r\n]*"
    r"|\\verb\*?(?P<delimiter>[^\s])[^\r\n]*?(?P=delimiter)"
    r"|\\begin\{(?P<env>verbatim\*?|lstlisting|minted)\}"
    r"[\s\S]*?(?:\\end\{(?P=env)\}|\Z)"
)


@dataclass
class Anchor:
    start: int
    end: int
    style: str
    tokens: list
    note: str = ""
    prefix: str = ""
    narrative: str = ""
    wrapper: str = ""
    invalid: str = ""
    latex_text: str = ""


def blank_match(match):
    return blank_match_text(match.group())


def blank_match_text(text):
    return re.sub(r"[^\r\n]", " ", text)


def masked(text, native_tex=False):
    if native_tex:
        return TEX_PROTECTED.sub(blank_match, text)
    visible = PROTECTED.sub(blank_match, text)
    definitions = [m for m in LINK_DEF.finditer(text)
                   if visible[m.start():m.end()].lstrip().startswith("[")]
    names = {" ".join(m[1].casefold().split()) for m in definitions}
    spans = [(m.start(), text.find("\n", m.end())) for m in definitions]
    for match in LINK_LABELS.finditer(visible):
        tail = LINK_TAIL.match(visible, match.end())
        label = " ".join(match[1].casefold().split())
        if tail and " ".join((tail[1] or label).casefold().split()) in names:
            spans.append((match.start(), tail.end()))
        elif label in names or text[match.end():match.end() + 1] == "(":
            spans.append(match.span())
    chars = list(visible)
    for start, end in spans:
        end = len(visible) if end < 0 else end
        chars[start:end] = blank_match_text(visible[start:end])
    return "".join(chars)


def reference_section(text, visible):
    if sum(bool(BIB_HEADING.fullmatch(line)) for line in visible.splitlines()) > 1:
        raise ValueError("multiple bibliography sections need separate review")
    lines = list(re.finditer(r"[^\n]*(?:\n|$)", visible))
    for i, line in enumerate(lines):
        real = text[line.start():line.end()].rstrip("\r\n")
        if not BIB_HEADING.fullmatch(real) or not BIB_HEADING.fullmatch(line.group().rstrip("\r\n")):
            continue
        heading = re.match(r"^\s*(#{1,6})\s", real)
        boundary = len(text)
        for following in lines[i + 1:]:
            literal = following.group().rstrip("\r\n")
            if not NEXT_SECTION.match(literal):
                continue
            child = re.match(r"^\s*(#{1,6})\s", literal)
            if heading and child and len(child[1]) > len(heading[1]):
                continue
            boundary = following.start()
            break
        return line.start(), line.end(), boundary
    return None


def reference_rows(payload):
    rows = []
    continuation = False
    for line in payload.splitlines():
        line = line.strip()
        if not line:
            continuation = False
            continue
        match = BIB_ROW.match(line)
        if match:
            number = next(int(value) for value in match.groups()[:-1] if value)
            rows.append((number, match["entry"]))
        elif BIB_NUMBER_PREFIX.match(line):
            raise ValueError(f"malformed numbered bibliography row: {line[:120]!r}")
        elif continuation and not (YEAR.search(line) or re.search(r"\bn\.d\.", line, re.I)
                                   or re.match(r"^[*+-]\s", line)):
            number, previous = rows[-1]
            rows[-1] = (number, previous + " " + line)
        else:
            rows.append((None, re.sub(r"^[*+-]\s+", "", line)))
        continuation = True
    return rows


def on_line(text, offset):
    number = text.count("\n", 0, offset) + 1
    start = text.rfind("\n", 0, offset) + 1
    return {"line": number, "column": offset - start + 1, "offset": offset}


def range_values(value):
    pieces = re.split(r"[ \t]*[,，、;；][ \t]*", value.strip())
    numbers = []
    for piece in pieces:
        endpoints = re.split(r"[ \t]*[-–—−][ \t]*", piece)
        if any(not re.fullmatch(r"[1-9]\d{0,8}", unicodedata.normalize("NFKC", n)) for n in endpoints):
            raise ValueError("numeric citation has a malformed, zero, leading zero, or oversized label")
        ends = [int(n) for n in endpoints]
        if len(ends) == 1:
            numbers.append(ends[0])
        elif ends[0] <= ends[1] and ends[1] - ends[0] <= 999:
            numbers.extend(range(ends[0], ends[1] + 1))
        else:
            raise ValueError("numeric range is descending or exceeds 1,000 labels")
        if len(numbers) > 10_000:
            raise ValueError("numeric citation exceeds 10,000 labels")
    return numbers


def normalized_label(value):
    value = re.sub(r"\bet\s+al\.?", " 等", unicodedata.normalize("NFKC", value).casefold())
    value = re.sub(r"\s+(?:and|与|和)\s+|[&、]", " ", value)
    return normal_text(value)


def surnames(record):
    return [name_parts(person)[0] for person in record["authors"]]


def short_title(record):
    title = " ".join(display_title(record).split()[:6])
    if record["type"] in {"article", "chapter", "conference"}:
        return "“" + title + "”"
    return "*" + title.replace("*", r"\*") + "*"


def known_labels(record):
    people = surnames(record)
    if not people:
        title = display_title(record).strip()
        return {title, short_title(record), " ".join(title.split()[:6])} if record.get("title") else set()
    labels = {people[0]}
    if len(people) > 1:
        labels.update({people[0] + " et al.", people[0] + "等"})
        for length in range(2, len(people) + 1):
            for joiner in (" & ", " and ", ", ", "、", " 和 ", "和", "与"):
                labels.add(joiner.join(people[:length]))
            if length < len(people):
                labels.add(", ".join(people[:length]) + ", et al.")
    surname, given, _ = name_parts(record["authors"][0])
    if given:
        labels.update({" ".join(initials(given) + [surname]), surname + " " + "".join(initials(given))})
    return labels


def author_year_index(records):
    index, labels = defaultdict(set), set()
    for record in records:
        for value in known_labels(record):
            labels.add(value)
            year = record.get("year", "n.d.")
            index[(normalized_label(value), year)].add(record["key"])
    return index, labels


def dated_tokens(author, year, locator):
    tokens = [(author, year.lower(), "")]
    remaining = (locator or "").lstrip(" ,，")
    while remaining:
        date, separator, tail = re.split(r"([,，])", remaining, maxsplit=1) if re.search(
            r"[,，]", remaining
        ) else (remaining, "", "")
        if not re.fullmatch(DATE_TOKEN, date.strip(), re.I):
            break
        tokens.append((author, date.strip().lower(), ""))
        remaining = tail.strip() if separator else ""
    tokens[-1] = (*tokens[-1][:2], remaining)
    return tokens


def scan_anchors(text, visible, labels, native_tex=False):
    anchors = []
    options = [(m.start(), m.end()) for m in TEX_OPTIONS.finditer(visible)] if native_tex else []
    for match in NUMBER.finditer(visible):
        # Markdown links were masked at their destination, so inspect the
        # original suffix before treating their visible label as a citation.
        tail = text[match.end():match.end() + 800]
        if not native_tex and tail.startswith("("):
            continue
        if any(start <= match.start() < end for start, end in options):
            continue
        wrapper = match["sup"] or ""
        bad_wrapper = bool(match["end"]) != (wrapper == "<sup>")
        try:
            numbers = range_values(match["value"])
            invalid = (
                "unbalanced superscript wrapper" if bad_wrapper else
                "mismatched numeric citation brackets" if (match["open"], match["close"]) not in {
                    ("[", "]"), ("［", "］")
                } else ""
            )
        except ValueError as exc:
            numbers, invalid = [], str(exc)
        anchors.append(Anchor(match.start(), match.end(), "numeric", numbers,
                              wrapper=wrapper, invalid=invalid))
    for command in LATEX_COMMAND.finditer(visible):
        start = command.start()
        preceding = start
        while preceding and visible[preceding - 1] == "\\":
            preceding -= 1
        if (start - preceding) % 2:
            continue
        match = LATEX.match(visible, start)
        if not match:
            anchors.append(Anchor(start, command.end(), "latex", [], invalid="malformed LaTeX citation"))
            continue
        prefix = match["first"] if match["second"] is not None else ""
        note = match["second"] if match["second"] is not None else match["first"]
        keys = [key.strip() for key in match["keys"].split(",")]
        anchors.append(Anchor(match.start(), match.end(), "latex", keys, note or "", prefix or "",
                              text[match.start():match.end()] if match["command"] in {"citet", "textcite"} else "",
                              "<sup>" if match["command"] == "supercite" else "",
                              "empty LaTeX citation key" if not all(keys) else "",
                              text[match.start():match.end()]))
    narrative = None
    if labels:
        escaped = (re.escape(label).replace(r"\ ", r"[ \t]+")
                   for label in sorted(labels, key=lambda label: (-len(label), label)))
        narrative = re.compile(r"(?<![\w])(" + "|".join(escaped) + r")[ \t]*$", re.I)
    normalized_names = {normalized_label(label) for label in labels}
    for match in PARENS.finditer(visible):
        value = match["value"].strip()
        parts = re.split(r"\s*[;；]\s*", value)
        tokens, prefix, invalid = [], "", ""
        for index, part in enumerate(parts):
            lead = re.match(r"(?i)^(see also|see|cf\.|e\.g\.,)\s+", part)
            if lead:
                if index:
                    invalid = "citation prefix applies to a later entry"
                    break
                prefix = lead[1]
            actual = part[lead.end():] if lead else part
            entry = AUTHOR_YEAR.fullmatch(actual)
            if not entry:
                compact = re.fullmatch(r"(?P<author>.+?)\s*(?P<year>" + DATE_TOKEN + r")", actual, re.I)
                if compact and normalized_label(compact["author"]) in normalized_names:
                    tokens.extend(dated_tokens(compact["author"].strip(), compact["year"], ""))
                    continue
            if not entry or not any(char.isalpha() for char in entry["author"]):
                break
            author = entry["author"].strip()
            if normalized_label(author) not in normalized_names and re.match(
                r"(?i)^(?:in|from|since|until|during|as of|between|at|by)\s", author
            ):
                break
            tokens.extend(dated_tokens(author, entry["year"], entry["locator"]))
        else:
            anchors.append(Anchor(match.start(), match.end(), "author_year", tokens, prefix=prefix))
            continue
        if tokens and (invalid or normalized_label(tokens[0][0]) in normalized_names):
            anchors.append(Anchor(match.start(), match.end(), "author_year", [],
                                  invalid=invalid or "malformed author-year citation cluster"))
            continue
        if narrative and (date := NARRATIVE_DATE.fullmatch(value)):
            start = max(text.rfind("\n", 0, match.start()) + 1, match.start() - 500)
            if name := narrative.search(visible[start:match.start()]):
                a = start + name.start(1)
                person = text[a:start + name.end(1)]
                tokens = dated_tokens(person, date["year"], date["locator"])
                anchors.append(Anchor(a, match.end(), "author_year", tokens, narrative=person))
    candidates = sorted(anchors, key=lambda anchor: (anchor.start, -(anchor.end - anchor.start)))
    disjoint = []
    for anchor in candidates:
        if not disjoint or anchor.start >= disjoint[-1].end:
            disjoint.append(anchor)
    return disjoint


def map_reference_rows(rows, records, numeric, explicit):
    existing, unknown, disagreements, numbered, dated = [], [], [], defaultdict(set), []
    for number, row in rows:
        doi_values = {normalize_doi(m.group().rstrip(".。,，")) for m in DOI_IN_ROW.finditer(row)}
        doi_candidates = [r["key"] for r in records if r.get("doi") in doi_values]
        year_values = set(YEAR.findall(row))
        if re.search(r"\bn\.d\.(?:-[a-z]+)?", row, re.I):
            year_values.add("n.d.")
        preview = normal_text(row)
        title_candidates = [r["key"] for r in records if r.get("year", "n.d.") in year_values and any(
            len(t) >= 4 and t in preview for t in (
                normal_text(r.get("title")), normal_text(r.get("alternate_title"))
            ))]
        if len(doi_values) > 1 or "" in doi_values:
            disagreements.append({"number": number, "entry": row, "keys": doi_candidates,
                                  "reason": "conflicting_or_invalid_bibliography_dois"})
        elif doi_values and not doi_candidates:
            disagreements.append({"number": number, "entry": row, "keys": title_candidates,
                                  "reason": "bibliography_doi_absent_from_library"})
        if doi_candidates and title_candidates:
            candidates = set(doi_candidates) & set(title_candidates)
            if not candidates:
                disagreements.append({"number": number, "entry": row,
                                      "keys": sorted(set(doi_candidates + title_candidates))})
        else:
            candidates = set(doi_candidates or title_candidates)
        if number in explicit:
            if candidates and explicit[number] not in candidates:
                disagreements.append({"number": number, "entry": row, "keys": sorted(candidates | {explicit[number]})})
            candidates = {explicit[number]}
        if len(candidates) == 1:
            key = next(iter(candidates))
            existing.append(key)
            if number is not None:
                numbered[number].add(key)
            else:
                dated.append((key, row))
        else:
            unknown.append({"number": number, "entry": row, "candidate_keys": sorted(candidates)})
    numeric.update(numbered)
    return list(dict.fromkeys(existing)), unknown, disagreements, dated


def validated_mappings(plan, aliases):
    if not isinstance(plan, dict):
        raise ValueError("edit plan must be an object")
    mapping, author_year, labels = {}, {}, set()
    for name in ("numbers", "author_year"):
        if not isinstance(plan.get(name, {}), dict):
            raise ValueError(f"{name} must be an object of labels to library keys")
    for label, target in plan.get("numbers", {}).items():
        if not re.fullmatch(r"[1-9]\d{0,8}", label) or not isinstance(target, str) or len(aliases.get(target, ())) != 1:
            raise ValueError(f"invalid or ambiguous number mapping {label!r}")
        mapping[int(label)] = next(iter(aliases[target]))
    for label, target in plan.get("author_year", {}).items():
        match = AUTHOR_YEAR.fullmatch(label)
        if not match or match["locator"] or not isinstance(target, str) or len(aliases.get(target, ())) != 1:
            raise ValueError(f"invalid or ambiguous author-year mapping {label!r}")
        normalized = normalized_label(match["author"]), match["year"].lower()
        key = next(iter(aliases[target]))
        if normalized in author_year and author_year[normalized] != key:
            raise ValueError(f"conflicting normalized author-year mapping {label!r}")
        author_year[normalized] = key
        labels.add(match["author"].strip())
    return mapping, author_year, labels


def apply_edits(text, plan, protected_span=None):
    edits = plan.get("edits", [])
    if not isinstance(edits, list):
        raise ValueError("edits must be an array")
    replacements = []
    for i, edit in enumerate(edits, 1):
        if not isinstance(edit, dict) or not isinstance(edit.get("old"), str) or not isinstance(edit.get("new"), str):
            raise ValueError(f"edit {i} needs old/new strings")
        old, new = edit["old"], edit["new"]
        left = text.find(old)
        if not old or left < 0 or text.find(old, left + 1) >= 0:
            raise ValueError(f"edit {i} must match exactly one original span")
        right = left + len(old)
        if protected_span and left < protected_span[1] and right > protected_span[0]:
            raise ValueError(f"edit {i} overlaps the generated bibliography")
        replacements.append((left, right, i, new))
    changes, result, cursor = [], [], 0
    for left, right, i, new in sorted(replacements):
        if left < cursor:
            raise ValueError(f"edit {i} overlaps another edit")
        result.extend((text[cursor:left], new))
        changes.append({"edit": i, **on_line(text, left), "before": text[left:right], "after": new})
        cursor = right
    return "".join([*result, text[cursor:]]), changes


def position_warnings(text, visible, anchors, section):
    warnings = []
    for anchor in anchors:
        line_start = text.rfind("\n", 0, anchor.start) + 1
        if CAPTION.match(visible[line_start:anchor.start]):
            warnings.append({**on_line(text, anchor.start), "kind": "caption_citation_review",
                             "detail": "Verify credit or a specific caption claim; do not move automatically."})
            continue
        paragraph_start = text.rfind("\n\n", 0, anchor.start) + 2
        if paragraph_start == 1:
            paragraph_start = 0
        if section and paragraph_start < section[2] <= anchor.start:
            paragraph_start = section[2]
        before = visible[paragraph_start:anchor.start].lstrip()
        after = visible[anchor.end:]
        if (re.match(r"[ \t.!?。！？]*(?:\r?\n[ \t]*\r?\n|\Z)", after)
                and not any(paragraph_start <= other.start < anchor.start for other in anchors)
                and len(re.findall(r"[。！？]|[.!?](?=[ \t\r\n]|$)", before.rstrip(".!?。！？ \t"))) >= 2):
            warnings.append({**on_line(text, anchor.start), "kind": "paragraph_tail_review",
                             "detail": "Several preceding sentences have no citation. Verify the exact supported claim."})
    return warnings


def gap_ranges(values):
    ranges, prev = [], 0
    for value in sorted(set(values)):
        if value > prev + 1:
            ranges.append([prev + 1, value - 1])
        prev = value
    return ranges


def date_label(record, style, suffix):
    if record.get("year"):
        return record["year"] + suffix
    if style == "apa":
        return "n.d." + ("-" + suffix if suffix else "")
    return "[缺年份]"


def output_labels(records, style):
    labels = {}
    groups = defaultdict(list)
    for record in records:
        people = surnames(record)
        if not people:
            labels[record["key"]] = short_title(record) if style == "apa" else display_title(record)
        elif len(people) == 1:
            labels[record["key"]] = people[0]
        elif len(people) == 2 and style == "apa":
            labels[record["key"]] = " & ".join(people)
        else:
            labels[record["key"]] = people[0] + ("等" if chinese_record(record) and style != "apa" else " et al.")
        groups[(normal_text(labels[record["key"]]), record.get("year"))].append(record)
    if style == "apa":
        for group in groups.values():
            if len({author_order(record) for record in group}) <= 1:
                continue
            for record in group:
                people, key = surnames(record), record["key"]
                if len(people) >= 3:
                    others = [surnames(other) for other in group if author_order(other) != author_order(record)]
                    length = next((n for n in range(2, len(people) + 1)
                                   if all(people[:n] != other[:n] for other in others)), len(people))
                    labels[key] = ", ".join(people[:length]) + (", et al." if length < len(people) else "")
                elif people:
                    person = record["authors"][0]
                    given = " ".join(initials(name_parts(person)[1]))
                    if given:
                        labels[key] = given + " " + labels[key]
    return labels


def formatted_anchor(anchor, resolved, style, number_for, records, date_suffixes, author_labels):
    keys = list(dict.fromkeys(key for key, _ in resolved))
    if style == "bibtex":
        if anchor.style == "latex":
            return anchor.latex_text.rsplit("{", 1)[0] + "{" + ",".join(keys) + "}"
        locators = [locator for _, locator in resolved]
        if len(set(locators)) > 1:
            return "; ".join("\\cite" + (f"[{locator}]" if locator else "") + "{" + key + "}"
                             for key, locator in dict.fromkeys(resolved))
        locator = locators[0] if locators else ""
        note = f"[{anchor.prefix}][{locator}]" if anchor.prefix else f"[{locator}]" if locator else ""
        if anchor.narrative:
            return anchor.narrative + " \\cite" + note + "{" + ",".join(keys) + "}"
        return "\\cite" + note + "{" + ",".join(keys) + "}"
    if style == "gbt":
        if any(locator for _, locator in resolved):
            number = "; ".join(f"[{number_for[key]}]" + (f" ({locator})" if locator else "")
                               for key, locator in dict.fromkeys(resolved))
        else:
            number = "[" + ",".join(str(n) for n in sorted(number_for[key] for key in keys)) + "]"
        if anchor.wrapper == "<sup>":
            number = "<sup>" + number + "</sup>"
        elif anchor.wrapper == "^":
            number = "^" + number
        if anchor.narrative:
            narrative = (anchor.narrative if anchor.style == "author_year"
                         else ", ".join(author_labels[key] for key in keys))
            number = narrative + " " + number
        return (anchor.prefix + " " if anchor.prefix else "") + number
    separator = "，" if style == "gbt-author-year" and all(chinese_record(records[key]) for key in keys) else ", "
    left, right, cluster_sep = ("（", "）", "；") if separator == "，" else ("(", ")", "; ")
    parts = []
    dated = []
    for key, locator in dict.fromkeys(resolved):
        record = records[key]
        label = author_labels[key]
        date = date_label(record, style, date_suffixes.get(key, ""))
        loc = separator + locator if locator else ""
        dated.append(date + loc)
        parts.append(label + separator + date + loc)
    narrative_labels = {author_labels[key] for key in keys}
    if anchor.narrative and len(narrative_labels) == 1:
        label = next(iter(narrative_labels))
        if style == "apa":
            label = label.replace(" & ", " and ")
        return label + (" " if left == "(" else "") + left + separator.join(dated) + right
    if anchor.prefix:
        parts[0] = anchor.prefix + " " + parts[0]
    return left + cluster_sep.join(parts) + right


def resolve_anchor(anchor, numeric, aliases, dates):
    resolved, unresolved = [], []
    for token in anchor.tokens:
        if anchor.style == "numeric":
            choices, locator = numeric.get(token, set()), ""
        elif anchor.style == "latex":
            choices, locator = aliases.get(token, set()), anchor.note
        else:
            author, year, locator = token
            choices = dates.get((normalized_label(author), year), set())
        if len(choices) == 1:
            resolved.append((next(iter(choices)), locator))
        else:
            unresolved.append({"token": token, "reason": "ambiguous" if choices else "not_found",
                               "candidate_keys": sorted(choices)})
    return resolved, unresolved


def sync(text, library, style="gbt", plan=None, prune_unused=False, audit_only=False, native_tex=False):
    """Apply explicit edits and rewrite only after every reference resolves."""
    if style not in STYLES:
        raise ValueError("unsupported bibliography style")
    plan = {} if plan is None else plan
    references = library.get("merged_records")
    if not isinstance(references, list):
        raise ValueError("normalized library needs merged_records array")
    records, aliases, numeric = {}, defaultdict(set), defaultdict(set)
    for record in references:
        key = record["key"]
        if key in records:
            raise ValueError(f"duplicate canonical key {key!r}")
        records[key] = record
        for alias in [key, *record.get("aliases", [])]:
            aliases[alias].add(key)
        for number in record.get("original_numbers", []):
            numeric[number].add(key)
    original_visible = masked(text, native_tex)
    source_section = reference_section(text, original_visible) if not native_tex else None
    manual_tex = MANUAL_TEX_BIB.search(original_visible) if native_tex else None
    explicit, explicit_dates, explicit_labels = validated_mappings(plan, aliases)
    for number, key in explicit.items():
        numeric[number] = {key}
    rows = reference_rows(text[source_section[1]:source_section[2]]) if source_section else []
    existing, unknown_rows, conflicts, dated = map_reference_rows(rows, references, numeric, explicit)
    if manual_tex:
        for match in TEX_BIBITEM.finditer(manual_tex.group()):
            choices = aliases.get(match[1], set())
            if len(choices) == 1:
                existing.append(next(iter(choices)))
            else:
                unknown_rows.append({"key": match[1], "candidate_keys": sorted(choices)})
        existing = list(dict.fromkeys(existing))
    declared_numbers = [number for number, _ in rows if number is not None]
    number_counts = Counter(declared_numbers)
    duplicates = sorted(number for number, count in number_counts.items() if count > 1)
    protected_span = (source_section[0], source_section[2]) if source_section else (
        manual_tex.span() if manual_tex else None
    )
    changed, changes = apply_edits(text, plan, protected_span)
    visible = masked(changed, native_tex)
    section = reference_section(changed, visible) if not native_tex else None
    if source_section:
        shift = sum(len(edit["after"]) - len(edit["before"]) for edit in changes
                    if edit["offset"] < source_section[0])
        expected_section = tuple(offset + shift for offset in source_section)
    else:
        expected_section = None
    if section != expected_section:
        raise ValueError("edits changed the bibliography heading or section")
    if section:
        start, _, end = section
        visible = visible[:start] + re.sub(r"[^\r\n]", " ", visible[start:end]) + visible[end:]
    elif native_tex:
        changed_manual_tex = list(MANUAL_TEX_BIB.finditer(visible))
        if len(changed_manual_tex) != bool(manual_tex) or (
            manual_tex and changed_manual_tex[0].group() != manual_tex.group()
        ):
            raise ValueError("edits changed the manual TeX bibliography")
        visible = MANUAL_TEX_BIB.sub(blank_match, visible)
    dates, known = author_year_index(references)
    known.update(explicit_labels)
    # Use the draft's labels as evidence for incoming year suffixes.
    for key, row in dated:
        for match in re.finditer(r"(?<![\w])(" + DATE_TOKEN + r")(?![\w])", row, re.I):
            year = match[1].lower()
            base = records[key].get("year", "n.d.")
            if not year.startswith(base) or year == base:
                continue
            for label in known_labels(records[key]):
                dates[(normalized_label(label), year)].add(key)
            break
    for label, key in explicit_dates.items():
        dates[label] = {key}

    anchors = scan_anchors(changed, visible, known, native_tex)
    entries, unresolved, invalid, orphaned, repeated = [], [], [], [], []
    used, substitution = {}, []
    for anchor in anchors:
        evidence = {**on_line(changed, anchor.start), "text": changed[anchor.start:anchor.end],
                    "style": anchor.style}
        if anchor.invalid:
            invalid.append({**evidence, "reason": anchor.invalid})
            continue
        resolved, failures = resolve_anchor(anchor, numeric, aliases, dates)
        for key, _ in resolved:
            used.setdefault(key, len(used) + 1)
        if len({key for key, _ in resolved}) < len(resolved):
            repeated.append(evidence)
        for failure in failures:
            unresolved.append({**evidence, **failure})
        # Entries can resolve from the supplied library yet be absent from the
        # draft's bibliography. They remain eligible for synchronized repair.
        if not native_tex or manual_tex:
            for key in dict.fromkeys(key for key, _ in resolved):
                missing_entry = key not in existing
                mismatched_number = section and anchor.style == "numeric" and any(
                    key in numeric[number] and number not in number_counts for number in anchor.tokens
                )
                if missing_entry or mismatched_number:
                    orphaned.append({**evidence, "key": key})
        entries.append({**evidence, "resolved": [{"key": key, "locator": loc or None}
                                                for key, loc in resolved]})
        if resolved and not failures:
            substitution.append((anchor, resolved, entries[-1]))

    unused = [key for key in existing if key not in used]
    out_keys = list(used)
    if not prune_unused:
        out_keys.extend(unused)
    bibliography = [records[key] for key in out_keys]
    out_style = "gbt" if style == "gbt-author-year" else style
    record_holes = {record["key"]: missing_fields(record, out_style) for record in bibliography}
    record_holes = {key: value for key, value in record_holes.items() if value}
    notes = position_warnings(changed, visible, anchors, section)
    found_numbers = [value for anchor in anchors if anchor.style == "numeric" for value in anchor.tokens]
    positions = {name: gap_ranges(values) for name, values in (
        ("draft_bibliography", declared_numbers), ("draft_citations", found_numbers))}
    numbers = {key: i for i, key in enumerate(out_keys, 1)}
    suffixes = year_suffixes(bibliography, style)
    labels = output_labels(bibliography, style)
    labels_collisions = []
    if style in {"apa", "gbt-author-year"}:
        by_label = defaultdict(list)
        for key in used:
            by_label[(normalized_label(labels[key]), date_label(
                records[key], style, suffixes.get(key, "")))].append(key)
        labels_collisions = [keys for keys in by_label.values() if len(keys) > 1]
    unsupported_tex = bool(native_tex and not audit_only and (style != "bibtex" or manual_tex))
    hard_failure = bool(unresolved or invalid or conflicts or unknown_rows or duplicates or unsupported_tex
                        or labels_collisions or not changed.strip() or not records)
    update = bool(not hard_failure and not audit_only and (anchors or changes or (section and rows)))
    audit_warnings = bool(orphaned or unused or any(positions.values()) or repeated)
    library_warnings = library.get("status", "success") != "success"
    status = "partial" if (
        hard_failure or record_holes or notes or (audit_only and audit_warnings) or library_warnings
    ) else "success"
    if not changed.strip() or not records:
        status = "unable_to_determine"

    report = {
        "status": status,
        "synchronized": update,
        "blockers": sorted(name for name, condition in (
            ("unresolved_citations", unresolved), ("invalid_citations", invalid),
            ("bibliography_mapping_conflicts", conflicts), ("unmapped_bibliography_rows", unknown_rows),
            ("duplicate_reference_numbers", duplicates), ("ambiguous_output_author_year", labels_collisions),
            ("native_tex_requires_external_bibtex", unsupported_tex),
            ("empty_manuscript", not changed.strip()),
            ("empty_library", not records),
        ) if condition),
        "target_style": style,
        "anchors": entries,
        "unresolved_citations": unresolved,
        "orphaned_citations": orphaned,
        "invalid_citations": invalid,
        "repeated_citations_in_cluster": repeated,
        "unused_bibliography_keys": unused,
        "unused_library_keys": [key for key in records if key not in used],
        "unmapped_bibliography_rows": unknown_rows,
        "bibliography_mapping_conflicts": conflicts,
        "duplicate_reference_numbers": duplicates,
        "number_gaps": positions,
        "placement_review": notes,
        "missing_fields": record_holes,
        "library_status": library.get("status"),
        "output_author_year_collisions": labels_collisions,
        "proposed_edits": changes,
        "edits_applied": bool(changes and update),
        "numbering": numbers if style == "gbt" and update else {},
        "original_bibliography_keys": existing,
        "bibliography_keys": out_keys if update else existing,
        "verification_scope": "citation_structure_only; source-to-claim support requires supplied source text",
        "locator_basis": "edited draft before renumbering" if changes else "original draft",
    }
    if not update:
        return text, report

    chunks, cursor = [], 0
    replacements = []
    for anchor, assigned, evidence in substitution:
        replacement = formatted_anchor(anchor, assigned, style, numbers, records, suffixes, labels)
        evidence["output_text"] = replacement
        replacements.append((anchor.start, anchor.end, replacement, evidence))
    newline = "\r\n" if "\r\n" in text else "\n"
    rendered = (newline * 2).join(entry.replace("\n", newline) for entry in bibliography_lines(bibliography, style))
    if section:
        start, header_end, end = section
        heading = changed[start:header_end].rstrip("\r\n")
        replacements.append((start, end, heading + newline * 2 + rendered.rstrip() + newline * 2, None))
    output_length = 0
    for start, end, replacement, evidence in sorted(replacements, key=lambda item: item[0]):
        unchanged = changed[cursor:start]
        if evidence is not None:
            evidence["output_offset"] = output_length + len(unchanged)
        chunks.extend((unchanged, replacement))
        output_length += len(unchanged) + len(replacement)
        cursor = end
    output = "".join([*chunks, changed[cursor:]])
    if not native_tex and section is None and rendered:
        output = output.rstrip() + newline * 2 + "## 参考文献" + newline * 2 + rendered + newline
    return output, report


TYPE_NAMES = {"object", "array", "string", "boolean", "integer", "number", "null"}
VALIDATION_KEYS = {"type", "required", "properties", "items", "enum", "const",
                   "additionalProperties", "minLength", "minItems"}
ANNOTATION_KEYS = {"description", "title", "examples", "$schema", "default"}
SCHEMA_KEYS = VALIDATION_KEYS | {"$schema", "$ref", "$defs", "definitions", "allOf", "anyOf",
                                "oneOf", "not", "if", "then", "else", "patternProperties",
                                "dependentRequired", "dependentSchemas", "propertyNames",
                                "format", "pattern", "uniqueItems", "contains", "prefixItems",
                                "maxItems", "maxLength", "minimum", "maximum", "multipleOf",
                                "exclusiveMinimum", "exclusiveMaximum", "minProperties",
                                "maxProperties", "unevaluatedItems", "unevaluatedProperties"}


def inspect_schema(schema, where, errors, unsupported):
    if not isinstance(schema, dict):
        errors.append(f"{where}: malformed schema")
        return
    unsupported.extend(f"{where}: {name}" for name in schema if name not in VALIDATION_KEYS | ANNOTATION_KEYS)
    if "type" in schema:
        kind = schema["type"]
        kinds = kind if isinstance(kind, list) else [kind]
        if not kinds or any(not isinstance(k, str) or k not in TYPE_NAMES for k in kinds):
            errors.append(f"{where}: invalid schema type {kind!r}")
    required = schema.get("required", [])
    if not isinstance(required, list) or any(not isinstance(name, str) for name in required):
        errors.append(f"{where}: malformed required fields")
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        errors.append(f"{where}: malformed enum")
    for name in ("minItems", "minLength"):
        if name in schema and (type(schema[name]) is not int or schema[name] < 0):
            errors.append(f"{where}: malformed {name}")
    props = schema.get("properties", {})
    if not isinstance(props, dict):
        errors.append(f"{where}: malformed properties")
    else:
        for name, child in props.items():
            inspect_schema(child, f"{where}.{name}", errors, unsupported)
    additional = schema.get("additionalProperties", True)
    if not isinstance(additional, bool):
        inspect_schema(additional, f"{where}.*", errors, unsupported)
    if "items" in schema:
        if isinstance(schema["items"], dict):
            inspect_schema(schema["items"], f"{where}[]", errors, unsupported)
        else:
            unsupported.append(f"{where}: unsupported items schema")


def contract_checks(result, schema, where, errors):
    """Check an instance against the supported structural subset."""
    validators = {
        "object": lambda value: isinstance(value, dict),
        "array": lambda value: isinstance(value, list),
        "string": lambda value: isinstance(value, str),
        "boolean": lambda value: isinstance(value, bool),
        "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
        "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
        "null": lambda value: value is None,
    }
    kind = schema.get("type")
    if kind is not None:
        kinds = kind if isinstance(kind, list) else [kind]
        if not any(validators[k](result) for k in kinds):
            errors.append(f"{where}: expected type {kind!r}")
    if "const" in schema and not same_json(result, schema["const"]):
        errors.append(f"{where}: does not equal const")
    if "enum" in schema and not any(
        same_json(result, option) for option in schema["enum"]
    ):
        errors.append(f"{where}: expected one of enum")
    if isinstance(result, dict):
        required = schema.get("required", [])
        props = schema.get("properties", {})
        errors.extend(f"{where}.{name}: required field missing" for name in required if name not in result)
        for name, value in result.items():
            location = f"{where}.{name}"
            if name in props:
                contract_checks(value, props[name], location, errors)
            elif schema.get("additionalProperties") is False:
                errors.append(f"{location}: additional field disallowed")
            elif isinstance(schema.get("additionalProperties"), dict):
                contract_checks(value, schema["additionalProperties"], location, errors)
    if isinstance(result, list):
        if isinstance(schema.get("minItems"), int) and len(result) < schema["minItems"]:
            errors.append(f"{where}: below minItems")
        if isinstance(schema.get("items"), dict):
            for index, item in enumerate(result):
                contract_checks(item, schema["items"], f"{where}[{index}]", errors)
    if isinstance(result, str) and isinstance(schema.get("minLength"), int) and len(result) < schema["minLength"]:
        errors.append(f"{where}: below minLength")


def same_json(left, right):
    return json.dumps(left, sort_keys=True, ensure_ascii=False) == json.dumps(right, sort_keys=True, ensure_ascii=False)


def contract_schema(contract):
    if isinstance(contract, list) and contract and all(isinstance(item, str) for item in contract):
        return {"type": "object", "required": contract}
    if isinstance(contract, dict):
        if not contract:
            raise ValueError("output_contract is empty")
        if SCHEMA_KEYS & contract.keys():
            return contract
        properties = {}
        for name, field in contract.items():
            if isinstance(field, dict):
                properties[name] = field
            elif isinstance(field, str) and field in TYPE_NAMES:
                properties[name] = {"type": field}
            else:
                raise ValueError(f"unsupported field contract for {name!r}")
        return {"type": "object", "required": list(contract), "properties": properties}
    raise ValueError("output_contract must be a field list, field map, or JSON Schema object")


def validate_contract(case, result):
    errors, unsupported = [], []
    if not isinstance(case, dict) or not isinstance(result, dict):
        return {"valid": False, "status": "unable_to_determine",
                "errors": ["case and result must both be objects"], "unverified_keywords": []}
    if "case_id" not in case or case["case_id"] in (None, ""):
        errors.append("case.case_id: required source identifier missing")
    elif "case_id" not in result or not same_json(result["case_id"], case["case_id"]):
        errors.append("result.case_id: missing or different from case.case_id")
    if "output_contract" in case:
        try:
            schema = contract_schema(case["output_contract"])
        except ValueError as exc:
            errors.append(str(exc))
        else:
            schema_errors = []
            inspect_schema(schema, "result", schema_errors, unsupported)
            errors.extend(schema_errors)
            if not schema_errors:
                contract_checks(result, schema, "result", errors)
    else:
        errors.append("case.output_contract: missing")
    return {"valid": not (errors or unsupported),
            "status": "partial" if errors or unsupported else "success",
            "errors": list(dict.fromkeys(errors)), "unverified_keywords": list(dict.fromkeys(unsupported)),
            "verification_scope": "contract_structure_only"}


def read_json(path):
    return strict_json(read_text(path)[0])


def native_resource_matches(text, manuscript, bibliography):
    if not bibliography or bibliography.suffix.lower() != ".bib":
        return False
    resources = set()
    for match in TEX_BIB_RESOURCE.finditer(masked(text, native_tex=True)):
        for value in match["paths"].split(","):
            resource = Path(value.strip())
            if not value.strip() or "\\" in value:
                return False
            if match["command"] == "bibliography" and not resource.suffix:
                resource = resource.with_suffix(".bib")
            resources.add((manuscript.parent / resource).resolve())
    return resources == {bibliography.resolve()}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_subparsers(dest="mode", required=True)
    synchronizer = modes.add_parser("sync")
    synchronizer.add_argument("manuscript", type=Path)
    synchronizer.add_argument("--library", required=True, type=Path)
    synchronizer.add_argument("--plan", type=Path)
    synchronizer.add_argument("--output", type=Path)
    synchronizer.add_argument("--audit", required=True, type=Path)
    synchronizer.add_argument("--bibliography", type=Path, help="optional bibliography matching the revised draft")
    synchronizer.add_argument("--style", choices=STYLES, default="gbt")
    synchronizer.add_argument("--prune-unused", action="store_true")
    synchronizer.add_argument("--audit-only", action="store_true")
    contract = modes.add_parser("contract")
    contract.add_argument("case", type=Path)
    contract.add_argument("result", type=Path)
    contract.add_argument("--output", type=Path)
    args = cli.parse_args(argv)
    if args.mode == "contract":
        if args.output and paths_overlap([args.output], [args.case, args.result]):
            cli.error("use a separate path for the contract report")
        try:
            report = validate_contract(read_json(args.case), read_json(args.result))
        except (OSError, ValueError) as exc:
            detail = exc.strerror if isinstance(exc, OSError) else str(exc)
            report = {"valid": False, "status": "unable_to_determine", "errors": [detail]}
        if args.output:
            write_json(args.output, report)
        else:
            # ASCII escapes keep this usable on non-UTF-8 terminals.
            print(json.dumps(report, indent=2))
        return 0 if report["valid"] else 2
    if not args.audit_only and not args.output:
        cli.error("sync requires --output unless --audit-only is used")
    inputs = [p for p in (args.manuscript, args.library, args.plan) if p]
    outputs = [p for p in (args.audit, args.output, args.bibliography) if p]
    if paths_overlap(outputs, inputs):
        cli.error("use separate output paths to preserve inputs and audit")
    text = None
    try:
        if args.manuscript.suffix.lower() not in {".md", ".txt", ".tex"}:
            raise ValueError("unsupported manuscript; use a text projection and review native structure separately")
        text = read_text(args.manuscript)[0]
        library = read_json(args.library)
        updated, report = sync(text, library, args.style,
                               read_json(args.plan) if args.plan else None,
                               args.prune_unused, args.audit_only, args.manuscript.suffix.lower() == ".tex")
        if args.manuscript.suffix.lower() == ".tex" and report["synchronized"] and not native_resource_matches(
            updated, args.output, args.bibliography
        ):
            updated = text
            report.update(status="partial", synchronized=False, edits_applied=False,
                          bibliography_keys=report["original_bibliography_keys"])
            for anchor in report["anchors"]:
                anchor.pop("output_text", None)
                anchor.pop("output_offset", None)
            report["blockers"].append("native_tex_bibliography_resource_mismatch")
            report["errors"] = ["Generated .bib must match the draft's single literal bibliography resource."]
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        detail = exc.strerror if isinstance(exc, OSError) else str(exc)
        updated = text
        report = {"status": "unable_to_determine", "synchronized": False, "errors": [detail]}
    try:
        if args.output and not args.audit_only and updated is not None:
            args.output.write_text(updated, encoding="utf-8", newline="")
        if args.bibliography and report["synchronized"]:
            refs = {record["key"]: record for record in library["merged_records"]}
            entries = bibliography_lines([refs[key] for key in report["bibliography_keys"]], args.style)
            args.bibliography.write_text("\n\n".join(entries) + "\n", encoding="utf-8")
    except OSError as exc:
        report.update(status="partial", synchronized=False, edits_applied=False)
        report.setdefault("blockers", []).append("output_write_failed")
        report.setdefault("errors", []).append(exc.strerror)
    try:
        write_json(args.audit, report)
    except OSError as exc:
        cli.exit(2, f"{cli.prog}: cannot write audit: {exc.strerror}\n")
    return 2 if report.get("blockers") or report["status"] == "unable_to_determine" else 0


if __name__ == "__main__":
    sys.exit(main())
