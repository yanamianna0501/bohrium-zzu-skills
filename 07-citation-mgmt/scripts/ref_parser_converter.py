"""Parse, compare and render bibliographic records using only the standard library."""

import argparse
from collections import defaultdict
from difflib import SequenceMatcher
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import unquote, urlsplit


HAN = re.compile(r"[\u3400-\u9fff]")
YEAR = re.compile(r"(?<!\d)([12]\d{3})(?!\d)")
DOI = re.compile(r"10\.\d{4,9}/[^\s<>\"{}]+", re.I)
KEY = re.compile(r"[\w:.+/\-]+")
TYPE_ALIASES = {
    "article": "article", "article journal": "article", "journal": "article", "jour": "article",
    "j": "article", "journal article": "article", "期刊": "article", "期刊论文": "article",
    "journalarticle": "article", "electronic article": "article",
    "inproceedings": "conference", "conference": "conference", "conf": "proceedings",
    "cpaper": "conference", "conference paper": "conference", "c": "conference",
    "会议论文": "conference", "会议": "conference", "proceedings": "proceedings",
    "conference proceedings": "proceedings", "conferencepaper": "conference",
    "paper conference": "conference",
    "会议录": "proceedings", "book": "book", "m": "book", "图书": "book",
    "inbook": "chapter", "incollection": "chapter", "chapter": "chapter",
    "book section": "chapter", "chap": "chapter", "book chapter": "chapter",
    "thesis": "thesis", "phdthesis": "thesis", "mastersthesis": "thesis",
    "doctoral dissertation": "thesis", "master's thesis": "thesis", "硕士论文": "thesis", "博士论文": "thesis",
    "dissertation": "thesis", "d": "thesis", "学位论文": "thesis", "学位": "thesis",
    "web": "web", "web page": "web", "webpage": "web", "website": "web", "electronic source": "web",
    "elec": "web", "online": "web", "eb/ol": "web", "网页": "web",
    "preprint": "preprint", "unpublished": "preprint", "unpb": "preprint",
    "预印本": "preprint", "report": "report", "rprt": "report",
    "techreport": "report", "r": "report", "报告": "report",
}
FIELD_ALIASES = {
    "key": ("key", "citation_key", "id", "label"),
    "title": ("title", "题名", "标题", "篇名"),
    "alternate_title": ("alternate_title", "translated_title", "英文题名"),
    "authors": ("authors", "author", "作者", "责任者"),
    "editors": ("editors", "editor", "编者"),
    "year": ("year", "date", "publication_year", "年份", "年"),
    "journal": ("journal", "journal_title", "journaltitle", "期刊", "刊名"),
    "booktitle": ("booktitle", "proceedings_title", "conference", "会议名称"),
    "venue": ("venue", "container-title", "source", "来源"),
    "volume": ("volume", "卷", "卷号"), "issue": ("issue", "number", "期", "期号"),
    "pages": ("pages", "page", "页码"), "article_number": ("article_number", "eid"),
    "doi": ("doi",), "issn": ("issn",), "isbn": ("isbn",), "url": ("url", "网址"),
    "publisher": ("publisher", "出版社", "出版者"),
    "institution": ("institution", "school", "授予单位", "学位授予单位"),
    "place": ("place", "address", "location", "publisher-place", "出版地"),
    "edition": ("edition", "版本"), "access_date": ("access_date", "urldate", "访问日期"),
    "language": ("language", "langid", "语种", "语言"),
    "version": ("version", "版本类型"), "type": ("type", "reference_type", "文献类型", "类型"),
    "thesis_kind": ("thesis_kind", "thesis_type", "学位类别"),
    "original_number": ("original_number", "ref_number", "编号"),
}
MISSING = {
    "authors": "作者", "title": "题名", "year": "年份", "type": "文献类型",
    "journal": "刊名", "booktitle": "论文集", "publisher": "出版者",
    "institution": "学位授予单位", "place": "出版地", "url": "网址",
    "access_date": "访问日期",
}


def clean(value):
    return " ".join(str(value or "").split())


def strict_json(content):
    def unique_fields(pairs):
        fields = {}
        for name, value in pairs:
            if name in fields:
                raise ValueError(f"duplicate JSON field {name!r}")
            fields[name] = value
        return fields

    def invalid_constant(value):
        raise ValueError(f"invalid JSON constant {value!r}")

    def finite_number(value):
        number = float(value)
        if not math.isfinite(number):
            return invalid_constant(value)
        return number

    data = json.loads(content, object_pairs_hook=unique_fields, parse_constant=invalid_constant,
                      parse_float=finite_number)
    # JSON escape syntax can otherwise admit lone surrogates that cannot be written as UTF-8.
    json.dumps(data, ensure_ascii=False).encode("utf-8")
    return data


def paths_overlap(outputs, inputs):
    seen = list(inputs)
    for target in outputs:
        for source in seen:
            if target.resolve() == source.resolve():
                return True
            try:
                if target.samefile(source):
                    return True
            except FileNotFoundError:
                pass
        seen.append(target)
    return False


def normal_text(value):
    return "".join(c for c in unicodedata.normalize("NFKC", clean(value)).casefold()
                   if c.isalnum())


def normalize_doi(value):
    value = clean(value)
    if re.match(r"https?://(?:dx\.)?doi\.org/", value, flags=re.I):
        value = urlsplit(value).path.lstrip("/")
    else:
        value = re.sub(r"^doi\s*:\s*", "", value, flags=re.I)
    value = unquote(value).casefold()
    return value if DOI.fullmatch(value) else ""


def normalize_issn(value):
    value = re.sub(r"[\s-]", "", clean(value)).upper()
    if re.fullmatch(r"\d{7}[\dX]", value):
        digits = [int(c) if c != "X" else 10 for c in value]
        if sum(d * w for d, w in zip(digits, range(8, 0, -1))) % 11 == 0:
            return value[:4] + "-" + value[4:]
    return ""


def split_outer(value, delimiter):
    """Split a BibTeX value at top-level separators, including ' and '."""
    parts, start, depth, cursor = [], 0, 0, 0
    while cursor < len(value):
        char = value[cursor]
        if char == "\\":
            cursor += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        elif depth == 0 and value[cursor:cursor + len(delimiter)].lower() == delimiter:
            parts.append(value[start:cursor])
            cursor += len(delimiter)
            start = cursor
            continue
        cursor += 1
    return [*parts, value[start:]]


def author_values(value):
    if isinstance(value, list):
        people = []
        for item in value:
            if isinstance(item, dict):
                if any(item.get(field) is not None and not isinstance(item[field], str)
                       for field in ("literal", "name", "family", "given")):
                    raise ValueError("author name fields must be strings")
                literal = clean(item.get("literal") or item.get("name"))
                person = "{" + literal + "}" if literal else ", ".join(
                    part for part in (clean(item.get("family")), clean(item.get("given"))) if part
                )
            elif isinstance(item, str):
                person = clean(item)
            else:
                raise ValueError("authors and editors must contain names or CSL person objects")
            if person:
                people.append(person)
        return people
    value = clean(value)
    if not value:
        return []
    people = split_outer(value, " and ")
    if len(people) == 1 and not (value.startswith("{") and value.endswith("}")):
        people = re.split(r"[;；、]", value)
        if len(people) == 1 and HAN.search(value):
            people = re.split(r"[,，]", value)
    return [clean(person) for person in people if clean(person)]


def name_parts(person, language=""):
    """Return surname, given names and suffix, or a literal name."""
    if person.startswith("{") and person.endswith("}"):
        return person[1:-1], "", ""
    fields = [part.strip() for part in person.split(",")]
    if len(fields) == 3:
        return fields[0], fields[2], fields[1]
    if len(fields) == 2:
        return fields[0], fields[1], ""
    words = person.split()
    if len(words) < 2 or HAN.search(person):
        return person, "", ""
    if language == "gb" and re.fullmatch(r"[A-Z]+(?: [A-Z]+)*", " ".join(words[1:])):
        return words[0], " ".join(words[1:]), ""
    surname_start = len(words) - 1
    while surname_start > 1 and words[surname_start - 1][:1].islower():
        surname_start -= 1
    return " ".join(words[surname_start:]), " ".join(words[:surname_start]), ""


def initials(given):
    parts = re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", given, flags=re.UNICODE)
    return ["-".join(word[0].upper() + "." for word in part.split("-")) for part in parts]


def person_identity(person):
    surname, given, suffix = name_parts(person)
    return normal_text(surname), normal_text(given), normal_text(suffix)


def people_compatible(left, right):
    for a, b in zip(left, right):
        a_family, a_given, a_suffix = person_identity(a)
        b_family, b_given, b_suffix = person_identity(b)
        if a_family != b_family or (a_suffix and b_suffix and a_suffix != b_suffix):
            return False
        if a_given and b_given and a_given != b_given:
            a_initials = normal_text("".join(initials(name_parts(a)[1])))
            b_initials = normal_text("".join(initials(name_parts(b)[1])))
            if not ((a_given == a_initials or b_given == b_initials) and a_initials == b_initials):
                return False
    return True


def normalized_type(value):
    raw = clean(value).casefold().replace("_", " ").replace("-", " ")
    return TYPE_ALIASES.get(raw, "unknown")


def make_record(raw, source, index):
    lower = {str(key).lower(): value for key, value in raw.items()}
    if len(lower) != len(raw):
        raise ValueError("duplicate case-insensitive bibliographic field")
    values = {field: next((lower[a] for a in aliases if lower.get(a)), "")
              for field, aliases in FIELD_ALIASES.items()}
    # CSL-style issued dates coexist with simpler flat JSON exports.
    issued = lower.get("issued")
    if not values["year"] and isinstance(issued, dict):
        date_parts = issued.get("date-parts")
        if isinstance(date_parts, list) and date_parts and isinstance(date_parts[0], list) and date_parts[0]:
            values["year"] = date_parts[0][0]
    for name, value in values.items():
        if name in {"authors", "editors"}:
            if not isinstance(value, (str, list)):
                raise ValueError(f"{name} must be text or an array of names")
        elif not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise ValueError(f"{name} must be scalar text or a number")
    properties = {f: clean(v) for f, v in values.items() if f not in
                  {"authors", "editors", "key", "original_number", "type"} and clean(v)}
    key = clean(values["key"])
    aliases = [key] if key else []
    if isinstance(raw.get("aliases"), list):
        aliases.extend(clean(a) for a in raw["aliases"] if isinstance(a, str) and clean(a))
    numbers = [int(v) for v in [values["original_number"], *(
        raw.get("original_numbers", []) if isinstance(raw.get("original_numbers"), list) else []
    )] if re.fullmatch(r"[1-9]\d{0,8}", clean(v))]
    authors = author_values(values["authors"])
    editors = author_values(values["editors"])
    issues = {}
    year = YEAR.search(properties.get("year", ""))
    if year:
        properties["year"] = year.group(1)
    elif "year" in properties:
        issues["invalid_year"] = properties.pop("year")
    if "doi" in properties:
        doi = normalize_doi(properties["doi"])
        if doi:
            properties["doi"] = doi
        else:
            issues["invalid_doi"] = properties.pop("doi")
    url_doi = normalize_doi(properties.get("url", ""))
    if url_doi:
        if properties.get("doi") and properties["doi"] != url_doi:
            issues["doi_url_conflict"] = [properties["doi"], url_doi]
        else:
            properties["doi"] = url_doi
    if "issn" in properties:
        issn = normalize_issn(properties["issn"])
        if issn:
            properties["issn"] = issn
        else:
            issues["invalid_issn"] = properties.pop("issn")
    if "pages" in properties:
        properties["pages"] = re.sub(r"\s*[-–—~]+\s*", "-", properties["pages"])
    kind = normalized_type(values["type"])
    if kind == "unknown" and clean(values["type"]).lower() == "misc":
        kind = normalized_type(lower.get("entrysubtype"))
    if kind == "thesis" and not properties.get("thesis_kind"):
        raw_type = clean(values["type"]).lower()
        if raw_type in {"mastersthesis", "master's thesis", "硕士论文"}:
            properties["thesis_kind"] = "master"
        elif raw_type in {"phdthesis", "doctoral dissertation", "博士论文"}:
            properties["thesis_kind"] = "doctoral"
    if kind == "unknown" and not values["type"]:
        if properties.get("journal"):
            kind = "article"
        elif properties.get("institution"):
            kind = "thesis"
        elif properties.get("booktitle"):
            kind = "conference"
    if kind == "unknown" and values["type"]:
        issues["unknown_type"] = clean(values["type"])
    if kind == "article" and "venue" in properties:
        properties.setdefault("journal", properties["venue"])
    if kind in {"chapter", "conference"} and "venue" in properties:
        properties.setdefault("booktitle", properties["venue"])
    return {**properties, "type": kind, "key": key, "authors": authors, "editors": editors,
            "aliases": list(dict.fromkeys(aliases)), "original_numbers": sorted(set(numbers)),
            "sources": [{"file": source, "record": index, "input_key": key or None,
                         "notes": issues}]}


class BibReader:
    """Read balanced BibTeX fields, concatenation, strings and cross-references."""

    months = dict(zip(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep",
                       "oct", "nov", "dec"), range(1, 13)))
    entry = re.compile(r"(?m)^[ \t]*@(\w+)\s*([({])")

    def __init__(self, content):
        self.text = content
        self.pos = 0
        self.strings = {key: str(value) for key, value in self.months.items()}
        self.warnings = []

    def skip(self):
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char.isspace():
                self.pos += 1
            elif char == "%":
                end = self.text.find("\n", self.pos)
                self.pos = len(self.text) if end < 0 else end + 1
            else:
                break

    def group(self, outer):
        start = self.pos
        depth = 0
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == "\\":
                self.pos += 2
                continue
            if char == outer and depth == 0:
                value = self.text[start:self.pos]
                self.pos += 1
                return value
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
            self.pos += 1
        raise ValueError("unterminated BibTeX value")

    def token(self, pattern):
        self.skip()
        match = re.compile(pattern).match(self.text, self.pos)
        if not match:
            raise ValueError("expected BibTeX token")
        self.pos = match.end()
        return match.group()

    def value(self):
        chunks = []
        while True:
            self.skip()
            lead = self.text[self.pos:self.pos + 1]
            if lead in ("{", '"'):
                self.pos += 1
                chunks.append(self.group("}" if lead == "{" else '"'))
            else:
                term = self.token(r"[\w.\-:+/]+")
                if term.lower() in self.strings:
                    chunks.append(self.strings[term.lower()])
                elif term.isdigit():
                    chunks.append(term)
                else:
                    self.warnings.append(f"unresolved BibTeX string macro {term!r}")
                    return_value = f"[缺字符串:{term}]"
                    chunks.append(return_value)
            self.skip()
            if self.text[self.pos:self.pos + 1] != "#":
                return "".join(chunks)
            self.pos += 1

    def fields(self, closer):
        fields = {}
        while True:
            self.skip()
            if self.text[self.pos:self.pos + 1] == closer:
                self.pos += 1
                return fields
            key = self.token(r"[\w\-]+").lower()
            self.token("=")
            value = self.value()
            if key in fields:
                self.warnings.append(f"duplicate BibTeX field {key!r}; first value retained")
            fields.setdefault(key, value)
            char = self.text[self.pos:self.pos + 1]
            if char == ",":
                self.pos += 1
            elif char != closer:
                raise ValueError("expected comma or closing delimiter")

    def read(self):
        records = []
        while match := self.entry.search(self.text, self.pos):
            kind, opener = match.groups()
            kind = kind.lower()
            closer = "}" if opener == "{" else ")"
            self.pos = match.end()
            try:
                if kind in {"comment", "preamble"}:
                    if opener == "(" and kind == "preamble":
                        self.value()
                        self.token(r"\)")
                    else:
                        self.group(closer)
                elif kind == "string":
                    self.strings.update(self.fields(closer))
                else:
                    key = self.token(r"[^\s,{}()]+")
                    self.token(",")
                    fields = self.fields(closer)
                    fields.update(key=key, type=kind)
                    records.append(fields)
            except ValueError as exc:
                line = self.text.count("\n", 0, match.start()) + 1
                self.warnings.append(f"line {line}: {exc}")
                self.pos = match.end()

        keys = defaultdict(list)
        for item in records:
            keys[item["key"]].append(item)
        for item in records:
            parent_key = item.get("crossref")
            if not parent_key:
                continue
            parents = keys[parent_key]
            if len(parents) != 1 or parents[0] is item or parents[0].get("crossref"):
                self.warnings.append(f"unresolved BibTeX crossref {parent_key!r}")
                continue
            parent = parents[0]
            for name in ("year", "publisher", "address", "editor"):
                if name in parent:
                    item.setdefault(name, parent[name])
            if item["type"] in {"inproceedings", "incollection", "inbook"} and parent.get("title"):
                item.setdefault("booktitle", parent["title"])
        return records, self.warnings


RIS_TAGS = {
    "TY": "type", "RT": "type", "ID": "key", "LB": "key",
    "AU": "authors", "A1": "authors", "ED": "editors", "A2": "editors",
    "TI": "title", "T1": "title", "CT": "title", "ST": "alternate_title",
    "PY": "year", "Y1": "year", "YR": "year", "DA": "year",
    "JO": "journal", "JF": "journal", "JA": "journal_abbreviation",
    "T2": "venue", "BT": "booktitle", "VL": "volume", "IS": "issue",
    "SP": "start", "EP": "end", "PG": "pages", "DO": "doi",
    "SN": "serial", "UR": "url", "PB": "publisher", "CY": "place", "PP": "place",
    "LA": "language", "Y2": "access_date", "VO": "volume", "OP": "issue",
    "UL": "url", "LK": "url",
}
ENW_TAGS = {
    "0": "type", "A": "authors", "E": "editors", "T": "title", "Q": "alternate_title",
    "D": "year", "J": "journal", "B": "venue", "V": "volume", "N": "issue",
    "P": "pages", "R": "doi", "@": "serial", "U": "url", "I": "publisher",
    "C": "place", "F": "key", "G": "language", "7": "edition",
}
CNKI_TAGS = {alias: field for field, aliases in FIELD_ALIASES.items() for alias in aliases}
CNKI_TAGS.update({"reference type": "type", "translated title": "alternate_title",
                  "secondary title": "venue", "label": "key", "place published": "place",
                  "文献来源": "venue", "出版物": "venue", "刊名": "journal",
                  "出版年": "year", "发表时间": "year", "出版日期": "year", "年卷期": "year",
                  "学位授予机构": "institution", "起止页码": "pages"})


def tagged(content, pattern, tags, starter, terminator=None, blank_ends=False):
    items, warnings, item, previous = [], [], {}, None

    def finish():
        nonlocal item, previous
        if item and any(item.get(field) for field in ("title", "authors", "doi", "key")):
            if not item.get("pages") and item.get("start"):
                item["pages"] = "-".join(dict.fromkeys(filter(None, (item["start"], item.get("end")))))
            if item.get("serial"):
                serial = item["serial"]
                if re.fullmatch(r"\d{4}-?\d{3}[\dXx]", serial):
                    item["issn"] = serial
                elif re.fullmatch(r"[\d\s-]+[\dXx]", serial):
                    item["isbn"] = serial
            if normalized_type(item.get("type")) == "thesis" and item.get("publisher"):
                item.setdefault("institution", item["publisher"])
            items.append(item)
        elif item:
            warnings.append("tagged record lacks title, author, DOI and key")
        item, previous = {}, None

    for line in content.splitlines():
        match = pattern.match(line)
        if not match:
            if not line.strip() and blank_ends:
                finish()
            elif line[:1].isspace() and line.strip() and previous:
                if isinstance(item[previous], list):
                    item[previous][-1] += " " + line.strip()
                else:
                    item[previous] += " " + line.strip()
            else:
                previous = None
            continue
        tag, value = match.groups()
        tag, value = tag.strip(), value.strip()
        if tag == terminator:
            finish()
            continue
        field = tags.get(tag, tags.get(tag.lower()))
        if tag.casefold() in starter and item:
            finish()
        previous = None
        if not field or not value:
            continue
        if field in {"authors", "editors"}:
            people = author_values(value)
            if not people:
                continue
            item.setdefault(field, []).extend(people)
        elif field not in item:
            item[field] = value
        elif item[field] != value:
            warnings.append(f"conflicting {field} tag {value!r}; retained {item[field]!r}")
            continue
        previous = field
    finish()
    return items, warnings


RIS_LINE = re.compile(r"^\s*([A-Z][A-Z0-9])\s+-\s*(.*)$")
REFWORKS_LINE = re.compile(r"^\s*([A-Z][A-Z0-9])(?:\s+|:\s*)(.*)$")
ENW_LINE = re.compile(r"^\s*%([\w@])\s*(.*)$")
CNKI_LINE = re.compile(r"^\s*\{?([^{}:=：]{1,40})\}?\s*[:=：]\s*(.*)$")
CNKI_NUMBER = re.compile(r"^\s*\[([1-9]\d{0,8})\]\s*")
CNKI_BIB = re.compile(
    r"^(?P<authors>.+?)[.．。]\s*(?P<title>.+?)\s*"
    r"\[(?P<type>J|C|M|D|EB/OL|R)\][.．。]?\s*(?P<rest>.+)$", re.I)


def cnki_byline(byline):
    if HAN.search(byline):
        return author_values(byline)
    byline = re.sub(r"\s*[,;]\s*et al\.?$", "", byline, flags=re.I)
    pieces = [item.strip() for item in byline.split(",")]
    people, cursor = [], 0
    while cursor < len(pieces):
        person = pieces[cursor]
        if cursor + 1 < len(pieces) and re.fullmatch(r"(?:[A-Z]\.\s*)+", pieces[cursor + 1]):
            person += ", " + pieces[cursor + 1]
            cursor += 1
        surname, given, suffix = name_parts(person, "gb")
        if "," not in person and given.isascii() and given.isupper() and len(given) <= 3:
            given = " ".join(char + "." for char in given if char.isalpha())
        people.append(", ".join(filter(None, (surname, suffix, given))))
        cursor += 1
    return people


def cnki_bibliography(content):
    items, warnings = [], []
    for index, line in enumerate(content.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if number := CNKI_NUMBER.match(line):
            line = line[number.end():]
        if not (match := CNKI_BIB.match(line)):
            warnings.append(f"line {index}: unrecognized CNKI citation text")
            continue
        item = match.groupdict()
        # Periods in initials ("Smith, J. P., Jones, Z.") and "et al."
        # belong to the byline when they precede its terminal separator.
        byline = item["authors"]
        title = item["title"]
        while re.search(r"(?:\b[A-Z]|\bet al)$", byline) and (
            following := re.match(r"^\s*((?:[A-Z]\.\s*)*(?:,\s*[^.]+)?|et al\.)", title)
        ) and following.group().strip():
            new_match = re.match(r"^(.+?)[.．。]\s*(.+)$", title)
            if not new_match:
                break
            byline += ". " + new_match[1]
            title = new_match[2]
        if re.match(r"^(?:et al\.|等[.．。])\s*", title, re.I):
            title = re.sub(r"^(?:et al\.|等[.．。])\s*", "", title, count=1, flags=re.I)
        item["authors"], item["title"] = cnki_byline(byline), title
        rest = item.pop("rest").rstrip(".。")
        if year := YEAR.search(rest):
            item["year"] = year.group()
            before = rest[:year.start()].strip(" ,，.。")
            after = rest[year.end():]
            if item["type"].upper() == "J":
                item["journal"] = before
                if loc := re.match(r"[,，]?\s*(\d*)\s*(?:[（(]([^）)]+)[）)])?"
                                   r"(?:\s*[:：]\s*([\w–—-]+))?", after):
                    item.update(zip(("volume", "issue", "pages"), loc.groups()))
            elif item["type"].upper() in {"M", "D", "C", "R"}:
                place, sep, publisher = re.split(r"([:：])", before, maxsplit=1) if re.search(
                    r"[:：]", before) else ("", "", before)
                item.update(place=place, publisher=publisher)
                if item["type"].upper() == "D":
                    item["institution"] = publisher
        if doi := re.search(r"10\.\d{4,9}/[^\s<>\"{}]+", rest, re.I):
            item["doi"] = doi.group().rstrip(".。")
        if url := re.search(r"https?://[^\s]+", rest):
            item["url"] = url.group().rstrip(".。")
        if number:
            item["original_number"] = number.group(1)
        items.append(item)
    return items, warnings


def read_text(path, allow_gb18030=False):
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")) and allow_gb18030:
        content, encoding = data.decode("utf-16"), "UTF-16"
    else:
        try:
            content, encoding = data.decode("utf-8-sig"), "UTF-8"
        except UnicodeDecodeError:
            if not allow_gb18030:
                raise
            content, encoding = data.decode("gb18030"), "GB18030"
    if "\x00" in content:
        raise ValueError("binary or unsupported text encoding (NUL)")
    return content, encoding


def read_library(path):
    path = Path(path)
    suffix = path.suffix.lower()
    formats = {".bib", ".ris", ".enw", ".endnote", ".ciw", ".cnki", ".txt", ".json",
               ".net", ".refworks"}
    if suffix not in formats:
        raise ValueError(f"unsupported library format {suffix!r}")
    content, encoding = read_text(path, allow_gb18030=suffix != ".json")
    if suffix == ".json":
        data = strict_json(content)
        if isinstance(data, dict):
            data = next((data[k] for k in ("records", "merged_records", "references", "items")
                         if k in data), [data] if ("title" in data or "题名" in data) else None)
        if not isinstance(data, list):
            raise ValueError("JSON library must contain a record array")
        items, warnings = data, []
    elif suffix == ".bib" or BibReader.entry.match(content.lstrip()):
        items, warnings = BibReader(content).read()
    elif suffix == ".ris" or re.search(r"(?m)^\s*(?:TY|RT)\s+-", content):
        items, warnings = tagged(content, RIS_LINE, RIS_TAGS, {"ty", "rt"}, "ER")
    elif suffix in {".enw", ".endnote"} or re.search(r"(?m)^\s*%0\s", content):
        items, warnings = tagged(content, ENW_LINE, ENW_TAGS, {"0"})
    elif suffix in {".ciw", ".refworks"} or re.search(r"(?m)^\s*RT\s+\S", content):
        items, warnings = tagged(content, REFWORKS_LINE, RIS_TAGS, {"rt", "ty"}, "ER", True)
    else:
        items, warnings = tagged(content, CNKI_LINE, CNKI_TAGS,
                                 {"reference type", "reference_type", "文献类型", "类型"}, blank_ends=True)
        if not items:
            items, warnings = cnki_bibliography(content)
    records = []
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            warnings.append(f"record {index}: expected an object")
            continue
        try:
            record = make_record(item, path.name, index)
        except (TypeError, ValueError) as exc:
            warnings.append(f"record {index}: invalid fields ({exc})")
            continue
        if not any(record.get(field) for field in ("title", "authors", "doi", "key")):
            warnings.append(f"record {index}: no identifiable metadata")
            continue
        records.append(record)
    if not records:
        warnings.append("no bibliographic records recognized")
    return records, {"file": path.name, "encoding": encoding, "records": len(records),
                     "warnings": warnings}


def titles(record):
    return {normal_text(record.get(field)) for field in ("title", "alternate_title")} - {""}


def is_preprint(record):
    version = clean(record.get("version")).lower()
    venue = clean(record.get("venue") or record.get("journal")).lower()
    return (record["type"] == "preprint" or version in {"preprint", "预印本"}
            or venue in {"arxiv", "biorxiv", "medrxiv", "ssrn", "chemrxiv"}
            or record.get("doi", "").startswith("10.48550/arxiv."))


def fingerprints(record):
    authors = record["authors"]
    if not authors or not all(record.get(f) for f in ("issn", "pages", "year")):
        return set()
    return {(record["issn"], record["pages"], record["year"], person_identity(authors[0])[0], title)
            for title in titles(record)}


def merge_relation(a, b):
    same_doi = bool(a.get("doi") and a.get("doi") == b.get("doi"))
    same_fingerprint = bool(fingerprints(a) & fingerprints(b))
    if not (same_doi or same_fingerprint):
        return None
    conflicts = []
    for field in ("doi", "issn", "year", "pages", "volume", "issue", "article_number",
                  "version", "thesis_kind", "edition", "isbn", "booktitle", "institution"):
        if a.get(field) and b.get(field) and normal_text(a[field]) != normal_text(b[field]):
            conflicts.append(field)
    if is_preprint(a) != is_preprint(b):
        conflicts.append("publication_version")
    if a["type"] != b["type"] and "unknown" not in (a["type"], b["type"]):
        conflicts.append("type")
    if not people_compatible(a["authors"], b["authors"]):
        conflicts.append("authors")
    if a["authors"] and b["authors"] and len(a["authors"]) != len(b["authors"]):
        conflicts.append("author_count")
    if any("doi_url_conflict" in source["notes"] for item in (a, b) for source in item["sources"]):
        conflicts.append("doi_url_conflict")
    if a.get("journal") and b.get("journal"):
        if bool(HAN.search(a["journal"])) == bool(HAN.search(b["journal"])):
            if normal_text(a["journal"]) != normal_text(b["journal"]) and (
                not a.get("issn") or a.get("issn") != b.get("issn")
            ):
                conflicts.append("journal")
    # A differing same-language title needs review even when the exported DOI agrees.
    if same_doi and titles(a) and titles(b) and not (titles(a) & titles(b)):
        at, bt = a.get("title", ""), b.get("title", "")
        if at and bt and bool(HAN.search(at)) == bool(HAN.search(bt)):
            conflicts.append("title")
        elif not (a["authors"] and b["authors"] and a.get("year") == b.get("year") and a.get("year")):
            conflicts.append("unconfirmed_translated_title")
    basis = "normalized_doi" if same_doi else "issn_pages_year_first_author_title"
    return basis, conflicts


def missing_fields(record, style="gbt"):
    required = ["authors", "title", "year", "type"]
    kind = record["type"]
    if kind == "article":
        required.append("journal")
    elif kind in {"conference", "chapter"}:
        required.extend(("booktitle", "publisher"))
    elif kind in {"book", "proceedings", "report"}:
        required.append("publisher")
    elif kind == "thesis":
        required.append("institution")
    elif kind in {"web", "preprint"} and not record.get("doi"):
        required.append("url")
    if style == "gbt" and kind in {"conference", "chapter", "book", "proceedings", "report", "thesis"}:
        required.append("place")
    if style == "gbt" and kind in {"web", "preprint"}:
        required.append("access_date")
    return [f for f in required if not record.get(f) or record[f] == "unknown"]


def summarize_group(group, reasons, used_keys, claimed_keys):
    def priority(record):
        return (sum(f in record for f in ("doi", "year", "title", "journal", "pages",
                                           "volume", "issue", "publisher", "institution")),
                len(record["authors"]), sum(map(len, record["authors"])))

    preferred = sorted(group, key=priority, reverse=True)
    main = dict(preferred[0])
    variants = defaultdict(set)
    for record in preferred:
        for field, value in record.items():
            if field in {"sources", "aliases", "original_numbers", "key"} or not value:
                continue
            if not main.get(field) or (field == "type" and main[field] == "unknown"):
                main[field] = value
            elif value != main[field] and value != "unknown":
                variants[field].add(json.dumps(value, ensure_ascii=False))
    if normal_text(main.get("alternate_title")) == normal_text(main.get("title")):
        main.pop("alternate_title", None)
    if not main.get("alternate_title"):
        for raw_title in sorted(variants["title"]):
            alternate = json.loads(raw_title)
            if bool(HAN.search(alternate)) != bool(HAN.search(main.get("title", ""))):
                main["alternate_title"] = alternate
                break
    main["aliases"] = list(dict.fromkeys(alias for item in group for alias in item["aliases"]))
    main["original_numbers"] = sorted({n for item in group for n in item["original_numbers"]})
    main["sources"] = [source for item in group for source in item["sources"]]
    key = next((a for a in main["aliases"] if KEY.fullmatch(a) and a not in used_keys
                and claimed_keys[a] == 1), "")
    if not key:
        identity = json.dumps([main.get(f) for f in ("doi", "title", "year", "authors", "sources")],
                              ensure_ascii=False, sort_keys=True)
        key = "ref-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
        while key in used_keys or key in claimed_keys:
            key += "x"
    main["key"] = key
    used_keys.add(key)
    main["merge_reasons"] = reasons
    main["field_variants"] = {f: [json.loads(value) for value in sorted(values)]
                              for f, values in variants.items() if values}
    main["missing_fields"] = missing_fields(main)
    main["unreported_fields"] = [f for f in ("doi", "volume", "issue", "pages", "issn")
                                  if not main.get(f) and (f == "doi" or main["type"] == "article")]
    return main


def deduplicate(records):
    groups, reasons, pair_candidates = [], [], []
    grouped_by_doi, grouped_by_fingerprint = defaultdict(set), defaultdict(set)
    for record in records:
        candidates = set(grouped_by_doi.get(record.get("doi"), ()))
        for signature in fingerprints(record):
            candidates.update(grouped_by_fingerprint.get(signature, ()))
        eligible, evidence = [], {}
        for idx in sorted(candidates):
            relations = [merge_relation(record, member) for member in groups[idx]]
            if all(relation and not relation[1] for relation in relations):
                eligible.append(idx)
                evidence[idx] = sorted({relation[0] for relation in relations})
            else:
                conflicts = {field for rel in relations if rel for field in rel[1]}
                if any(rel is None for rel in relations):
                    conflicts.add("no_shared_identity_with_all_members")
                pair_candidates.append((record, idx, "identity_conflict", sorted(conflicts)))
        if len(eligible) == 1:
            destination = eligible[0]
            groups[destination].append(record)
            reasons[destination].append({
                "basis": evidence[destination], "added_sources": record["sources"],
                "matched_sources": groups[destination][0]["sources"],
            })
        else:
            destination = len(groups)
            groups.append([record])
            reasons.append([])
            for idx in eligible:
                pair_candidates.append((record, idx, "multiple_possible_groups", []))
        if record.get("doi"):
            grouped_by_doi[record["doi"]].add(destination)
        for signature in fingerprints(record):
            grouped_by_fingerprint[signature].add(destination)

    used_keys, source_to_group = set(), {}
    claimed_keys = defaultdict(int)
    for group in groups:
        for alias in {a for record in group for a in record["aliases"]}:
            claimed_keys[alias] += 1
    merged = []
    for idx, group in enumerate(groups):
        merged.append(summarize_group(group, reasons[idx], used_keys, claimed_keys))
        for record in group:
            source_to_group[id(record)] = idx
    ambiguous = {}

    def pair(a, b, reason, conflicts):
        if a == b:
            return
        keys = tuple(sorted((merged[a]["key"], merged[b]["key"])))
        entry = ambiguous.setdefault(keys, {"keys": list(keys), "reasons": [], "conflicting_fields": []})
        if reason not in entry["reasons"]:
            entry["reasons"].append(reason)
        entry["conflicting_fields"] = sorted(set(entry["conflicting_fields"]) | set(conflicts))

    for record, idx, reason, conflicts in pair_candidates:
        pair(source_to_group[id(record)], idx, reason, conflicts)
    by_title, by_author, by_alias = defaultdict(list), defaultdict(list), defaultdict(list)
    for idx, record in enumerate(merged):
        for alias in record["aliases"]:
            for other in by_alias[alias]:
                pair(other, idx, "shared_input_key", ["key"])
            by_alias[alias].append(idx)
        related = set()
        for title in titles(record):
            related.update(by_title[title])
            by_title[title].append(idx)
        authors = record["authors"]
        if authors:
            surname = person_identity(authors[0])[0]
            for other in by_author[surname]:
                previous = merged[other]
                previous_authors = previous["authors"]
                exact_person = person_identity(authors[0]) == person_identity(previous_authors[0])
                close_title = any(SequenceMatcher(None, a, b).ratio() >= 0.78
                                  for a in titles(record) for b in titles(previous) if max(len(a), len(b)) >= 8)
                if close_title or (exact_person and (
                    record.get("year") != previous.get("year") or record.get("type") != previous.get("type")
                    or record.get("journal") != previous.get("journal")
                )):
                    related.add(other)
            by_author[surname].append(idx)
        for other in sorted(related):
            previous = merged[other]
            different = [f for f in ("doi", "year", "type", "journal", "issn", "pages")
                         if record.get(f) and previous.get(f) and record[f] != previous[f]]
            if is_preprint(record) != is_preprint(previous):
                reason = "possible_preprint_publication_pair"
            elif titles(record) & titles(previous):
                reason = "shared_title_without_verified_identity"
            else:
                reason = "similar_title_or_homonymous_author"
            pair(other, idx, reason, different)
    return merged, list(ambiguous.values())


def read_and_merge(paths):
    records, inputs, errors = [], [], []
    for path in paths:
        try:
            parsed, info = read_library(path)
            # Distinguish equally named library files without persisting host paths.
            source_number = len(inputs) + 1
            info["input"] = source_number
            for record in parsed:
                record["sources"][0]["input"] = source_number
            records.extend(parsed)
            inputs.append(info)
        except (OSError, ValueError, UnicodeError) as exc:
            detail = exc.strerror if isinstance(exc, OSError) else str(exc)
            errors.append({"file": Path(path).name, "error": detail})
    merged, ambiguous = deduplicate(records)
    problems = bool(errors or ambiguous or any(item["warnings"] for item in inputs) or any(
        item["missing_fields"] or any(source["notes"] for source in item["sources"])
        for item in merged
    ))
    status = "unable_to_determine" if not merged else "partial" if problems else "success"
    return {"status": status, "input_files": inputs, "errors": errors, "input_record_count": len(records),
            "merged_records": merged, "ambiguous_candidates": ambiguous,
            "verification_scope": "exported_metadata_only"}


def field(record, name):
    value = record.get(name)
    return value or "[缺" + MISSING.get(name, name) + "]"


def display_title(record):
    return re.sub(r"(?<!\\)[{}]", "", field(record, "title"))


def sentence(value):
    return value if value.endswith((".", "。", "!", "！", "?", "？")) else value + "."


def chinese_record(record):
    lang = record.get("language", "").lower()
    if lang:
        return lang.startswith("zh") or lang in {"chinese", "中文", "汉语"}
    return bool(HAN.search(record.get("title", "")))


def gbt_name(person):
    surname, given, suffix = name_parts(person)
    if HAN.search(surname) or (person.startswith("{") and person.endswith("}")):
        return surname
    return " ".join(filter(None, [surname.upper(), "".join(initials(given)).replace(".", ""), suffix]))


def render_gbt(record, date_suffix="", author_year=False):
    kind = record["type"]
    markers = {"article": "J", "conference": "C", "proceedings": "C", "book": "M",
               "chapter": "M", "thesis": "D", "web": "EB/OL", "preprint": "EB/OL", "report": "R"}
    authors = [gbt_name(person) for person in record["authors"][:3]]
    if len(record["authors"]) > 3:
        authors.append("等" if chinese_record(record) else "et al.")
    byline = ", ".join(authors) or field(record, "authors")
    year = field(record, "year") + date_suffix
    title = display_title(record) + "[" + markers.get(kind, "缺文献类型") + "]"
    lead = sentence(byline + ", " + year if author_year else byline) + " "
    pages = record.get("pages") or record.get("article_number")
    if kind == "article":
        date_and_volume = "" if author_year else year
        if record.get("volume"):
            date_and_volume += (", " if date_and_volume else "") + record["volume"]
        if record.get("issue"):
            date_and_volume += "(" + record["issue"] + ")"
        source = field(record, "journal")
        if date_and_volume:
            source += ", " + date_and_volume
        core = sentence(title) + " " + source + (": " + pages if pages else "")
    elif kind in {"book", "chapter", "proceedings", "conference", "thesis", "report"}:
        if kind in {"chapter", "conference"}:
            editors = ", ".join(gbt_name(person) for person in record["editors"])
            title += "//" + (sentence(editors) + " " if editors else "") + field(record, "booktitle")
        if record.get("edition"):
            title = sentence(title) + " " + record["edition"]
        publisher = field(record, "institution" if kind == "thesis" else "publisher")
        source = field(record, "place") + ": " + publisher
        if not author_year:
            source += ", " + year
        core = sentence(title) + " " + source + (": " + pages if pages else "")
    elif kind in {"web", "preprint"}:
        when = "" if author_year else "(" + year + ")"
        access = record.get("access_date")
        return lead + sentence(title + when + ("[" + access + "]" if access else
                                                "[" + field(record, "access_date")[1:-1] + "]")) + " " + (
            record.get("url") or ("https://doi.org/" + record["doi"] if record.get("doi") else field(record, "url"))
        )
    else:
        core = title + ("" if author_year else ". " + year)
    if record.get("doi"):
        return lead + sentence(core) + " DOI:" + record["doi"]
    return lead + sentence(core) + (" " + record["url"] if record.get("url") else "")


def apa_name(person):
    surname, given, suffix = name_parts(person)
    if not given:
        return surname
    return surname + ", " + " ".join(initials(given)) + (", " + suffix if suffix else "")


def apa_names(people):
    names = [apa_name(person) for person in people]
    if len(names) > 20:
        return ", ".join(names[:19]) + ", … " + names[-1]
    return ", ".join(names[:-1]) + ", & " + names[-1] if len(names) > 1 else next(iter(names), "")


def italic(value):
    return "*" + value.replace("*", r"\*") + "*"


def render_apa(record, date_suffix=""):
    title = display_title(record)
    author = apa_names(record["authors"])
    year = record.get("year")
    date = "(" + (year + date_suffix if year else "n.d." + ("-" + date_suffix if date_suffix else "")) + ")."
    kind = record["type"]
    pages = (record.get("pages") or "").replace("-", "–")
    article_number = record.get("article_number")
    if kind == "article":
        source = italic(field(record, "journal"))
        if record.get("volume"):
            source += ", " + italic(record["volume"])
        if record.get("issue"):
            source += "(" + record["issue"] + ")"
        if pages or article_number:
            source += ", " + (pages or "Article " + article_number)
        work = sentence(title) + " " + sentence(source)
    elif kind in {"chapter", "conference"}:
        editors = apa_names(record["editors"])
        marker = " (Ed.), " if len(record["editors"]) == 1 else " (Eds.), "
        source = "In " + (editors + marker if editors else "") + italic(field(record, "booktitle"))
        if pages:
            source += " (pp. " + pages + ")"
        work = sentence(title) + " " + sentence(source) + " " + sentence(field(record, "publisher"))
    elif kind == "thesis":
        degree = {"master": "Master's thesis", "doctoral": "Doctoral dissertation"}.get(
            record.get("thesis_kind"), "Thesis"
        )
        work = sentence(italic(title) + " [" + degree + ", " + field(record, "institution") + "]")
        if record.get("venue"):
            work += " " + sentence(record["venue"])
    elif kind in {"web", "preprint"}:
        work = sentence(italic(title) + (" [Preprint]" if kind == "preprint" else ""))
        site = record.get("venue") or record.get("publisher")
        if site and normal_text(site) not in {normal_text(person) for person in record["authors"]}:
            work += " " + sentence(site)
        if not (record.get("doi") or record.get("url")):
            work += " " + field(record, "url")
    else:
        work = italic(title)
        if record.get("edition"):
            work += " (" + record["edition"] + ")"
        work = sentence(work)
        if kind != "unknown":
            work += " " + sentence(field(record, "publisher"))
        else:
            work += " [缺文献类型]"
    # APA moves the title into author position when there is no author.
    if author:
        rendered = sentence(author) + " " + date + " " + work
    else:
        head, tail = work.split(". ", 1) if ". " in work else (work, "")
        rendered = " ".join(filter(None, (sentence(head), date, tail)))
    link = "https://doi.org/" + record["doi"] if record.get("doi") else record.get("url")
    return rendered + (" " + link if link else "")


BIB_TYPES = {"article": "article", "conference": "inproceedings", "proceedings": "proceedings",
             "book": "book", "chapter": "incollection", "report": "techreport"}
BIB_FIELDS = {
    "journal": "journal", "booktitle": "booktitle", "year": "year", "volume": "volume",
    "issue": "number", "pages": "pages", "article_number": "eid", "publisher": "publisher",
    "institution": "school", "place": "address", "edition": "edition", "doi": "doi",
    "url": "url", "issn": "issn", "isbn": "isbn", "alternate_title": "translated_title",
    "language": "language", "access_date": "urldate", "version": "version",
}


def bib_value(value):
    # Keep balanced protective braces and LaTeX accents. Handle literal braces
    # from tagged exports without emitting an unterminated BibTeX field.
    depth = 0
    for char in re.sub(r"\\.", "", value):
        depth += (char == "{") - (char == "}")
        if depth < 0:
            break
    if depth:
        value = re.sub(r"(?<!\\)([{}])", r"\\\1", value)
    return "{" + value + "}"


def render_bibtex(record):
    kind = record["type"]
    bib_type = BIB_TYPES.get(kind, "misc")
    entries = {}
    if kind == "thesis":
        bib_type = {"master": "mastersthesis", "doctoral": "phdthesis"}.get(record.get("thesis_kind"), "misc")
    if bib_type == "misc" and kind != "unknown":
        entries["entrysubtype"] = kind
    for source, target in (("authors", "author"), ("editors", "editor")):
        if record[source]:
            entries[target] = " and ".join(record[source])
    if record.get("title"):
        entries["title"] = record["title"]
    for source, target in BIB_FIELDS.items():
        value = record.get(source)
        if value:
            entries[target] = value.replace("-", "--") if source == "pages" else value
    holes = missing_fields(record, "bibtex")
    if holes:
        entries["note"] = " ".join("[缺" + MISSING.get(f, f) + "]" for f in holes)
    rows = [f"@{bib_type}{{{record['key']},"]
    rows.extend(f"  {name} = {bib_value(value)}," for name, value in entries.items())
    return "\n".join([*rows, "}"])


def author_order(record):
    people = tuple(person_identity(person) for person in record["authors"])
    return people or ((normal_text(record.get("title")), "", ""),)


def bibliography_order(records, style):
    if style in {"apa", "gbt-author-year"}:
        return sorted(records, key=lambda ref: (
            (0 if chinese_record(ref) else 1) if style == "gbt-author-year" else 0,
            author_order(ref), ref.get("year", ""), normal_text(ref.get("title")), ref["key"]
        ))
    return list(records)


def year_suffixes(records, style):
    groups = defaultdict(list)
    for record in bibliography_order(records, style):
        if record["authors"] or style == "apa":
            groups[(author_order(record), record.get("year"))].append(record["key"])
    suffixes = {}
    for keys in groups.values():
        if len(keys) <= 1:
            continue
        for position, key in enumerate(keys, 1):
            suffix = ""
            while position:
                position, digit = divmod(position - 1, 26)
                suffix = chr(ord("a") + digit) + suffix
            suffixes[key] = suffix
    return suffixes


def bibliography_lines(records, style):
    ordered = bibliography_order(records, style)
    suffixes = year_suffixes(ordered, style) if style in {"apa", "gbt-author-year"} else {}
    for number, record in enumerate(ordered, 1):
        suffix = suffixes.get(record["key"], "")
        if style == "bibtex":
            yield render_bibtex(record)
        elif style == "apa":
            yield render_apa(record, suffix)
        elif style == "gbt-author-year":
            yield render_gbt(record, suffix, author_year=True)
        else:
            yield f"[{number}] " + render_gbt(record)


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inputs", nargs="+", type=Path)
    cli.add_argument("--output", required=True, type=Path, help="normalized library and evidence JSON")
    cli.add_argument("--export", type=Path, help="optional rendered bibliography")
    cli.add_argument("--style", default="gbt", choices=("gbt", "gbt-author-year", "apa", "bibtex"))
    args = cli.parse_args(argv)
    targets = [path for path in (args.output, args.export) if path]
    if paths_overlap(targets, args.inputs):
        cli.error("use different paths for input libraries, report and export")
    try:
        report = read_and_merge(args.inputs)
        write_json(args.output, report)
        if args.export:
            lines = bibliography_lines(report["merged_records"], args.style)
            args.export.write_text("\n\n".join(lines) + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        cli.exit(2, f"{cli.prog}: {exc}\n")
    return 2 if report["status"] == "unable_to_determine" else 0


if __name__ == "__main__":
    sys.exit(main())
