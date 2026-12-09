"""Verify provenance against one named input file and align steps with source order."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from pathlib import Path
import re
import shutil
import subprocess

from route_common import confined_path, norm_space, sha256_file
from route_graph import condition_text, evidence_file, params_text

TEXT_SUFFIXES = {".md", ".txt", ".json", ".csv", ".tsv", ".yaml", ".yml", ".svg", ".xml", ".rst", ".tex"}
_STEP = re.compile(r"^\s*(?:#{1,6}\s+)?(?:[-*+]\s+)?(?:\*\*)?(?:(?:step\s*|第\s*)(\d+)\s*(?:步|[.:)：、)-]|\b)|\(?([0-9]+)[.)、]\s+)", re.I)
_NUMBER = r"[+\-−]?(?:\d+(?:[.,]\d+)?|\.\d+)(?:[eE][+\-]?\d+)?"
_UNIT = r"(?:[µμunmk]?L|[µμunmk]?g|[µμunmk]?m(?:ol)?|[kMG]?Pa|[kM]?Hz|°\s*[CF]|[CFK]|hours?|mins?|rpm|[mMk]?W|[mMk]?V|[mµμk]?A|[µμm]?s|h|bar|mbar|psi|atm|%|×\s*g|M|[mµμ]M|pH)(?:\s*/\s*(?:s|min|h|[µμunm]?L|[µμunm]?g|cm[23]?|m[23]?))?"
_PARAMETER = re.compile(rf"(?<![\w.])({_NUMBER})\s*({_UNIT})(?![\w/])")
_NUMERIC = re.compile(rf"(?<![\w.])({_NUMBER})(?![\w.])")
_CONTROLS = {"page", "line", "line_start", "line_end", "start_line", "end_line"}


def _pdf_pages(path):
    failures = []
    pypdf_pages = []
    try:
        from pypdf import PdfReader
        pypdf_pages = [page.extract_text() or "" for page in PdfReader(path).pages]
        if pypdf_pages and all(page.strip() for page in pypdf_pages):
            return pypdf_pages
    except Exception as exc:
        failures.append(f"pypdf: {exc}")
    if shutil.which("pdftotext"):
        try:
            proc = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"], capture_output=True, timeout=25, check=True)
            pages = proc.stdout.decode("utf-8").split("\f")
            if pages and pages[-1] == "":
                pages.pop()
            if pages:
                if len(pypdf_pages) == len(pages):
                    return [pypdf or poppler for pypdf, poppler in zip(pypdf_pages, pages)]
                return pages
        except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
            failures.append(f"pdftotext: {exc}")
    if pypdf_pages:
        return pypdf_pages
    raise ValueError("PDF text unavailable; need readable pypdf or pdftotext text layer" + (f" ({'; '.join(failures)})" if failures else ""))


def read_source(input_dir, source_file):
    path = confined_path(input_dir, source_file)
    if not path.is_file():
        raise ValueError(f"Source file missing: {source_file!r}")
    if path.suffix.lower() == ".pdf":
        return _pdf_pages(path)
    if path.suffix.lower() not in TEXT_SUFFIXES:
        raise ValueError(f"Unsupported evidence file format: {path.suffix}")
    return [path.read_text(encoding="utf-8")]


def _positions(quote, text):
    return [match.start() for match in re.finditer(re.escape(quote), text)]


def _steps(text):
    entries = []
    for line_number, line in enumerate(text.splitlines(), 1):
        match = _STEP.match(norm_space(line))
        if match:
            entries.append((line_number, int(match[1] or match[2])))
    return entries


def _numeric_tokens(text):
    return {Decimal(num.replace("−", "-").replace(",", ".")) for num in _NUMERIC.findall(norm_space(text))}


def measurement_tokens(text):
    return _PARAMETER.findall(norm_space(text))


def _measurement_key(number, unit):
    return Decimal(number.replace("−", "-").replace(",", ".")), re.sub(r"\s+", "", unit).replace("µ", "μ")


class Evidence:
    def __init__(self, input_dir, issues, warnings):
        self.input_dir = input_dir
        self.issues = issues
        self.warnings = warnings
        self.cache = {}
        self.digests = {}

    def _source(self, name):
        if name not in self.cache:
            try:
                self.cache[name] = read_source(self.input_dir, name)
                self.digests[name] = sha256_file(confined_path(self.input_dir, name))
            except (OSError, UnicodeError, ValueError) as exc:
                self.cache[name] = exc
        if isinstance(self.cache[name], Exception):
            raise self.cache[name]
        return self.cache[name]

    def _scope(self, record, name):
        locator = record.get("source_locator")
        if locator is None:
            locator = {}
        if not isinstance(locator, dict) or locator.keys() - _CONTROLS:
            raise ValueError("invalid_source_locator")
        pages = self._source(name)
        page = record.get("source_page", locator.get("page"))
        if Path(name).suffix.lower() == ".pdf" and page is None:
            raise ValueError("pdf_page_required")
        if page is None:
            page = 1
        if type(page) is not int or not 1 <= page <= len(pages) or ("page" in locator and locator["page"] != page):
            raise ValueError("invalid_source_page")
        lines = pages[page-1].splitlines()
        start = locator.get("line_start", locator.get("start_line", locator.get("line", 1)))
        end = locator.get("line_end", locator.get("end_line", locator.get("line", len(lines))))
        if not norm_space(pages[page-1]):
            raise ValueError("source_text_unavailable")
        if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines):
            raise ValueError("invalid_source_locator")
        return page, start, end, lines

    def locate(self, record, id):
        name, quote = evidence_file(record), record.get("quote")
        if not isinstance(name, str) or not isinstance(quote, str) or not norm_space(quote):
            self.issues.append({"code": "unanchored_provenance", "id": id})
            return None
        try:
            page, start, end, all_lines = self._scope(record, name)
        except (OSError, UnicodeError, ValueError) as exc:
            message = str(exc)
            scope_codes = {"invalid_source_locator", "invalid_source_page", "pdf_page_required", "source_text_unavailable"}
            code = message if message in scope_codes else "source_text_unavailable" if "PDF text unavailable" in message else "source_file_unreadable"
            target = self.warnings if code == "source_text_unavailable" else self.issues
            target.append({"code": code, "id": id, "source_file": name, "message": message})
            return None
        quote = norm_space(quote)
        lines = [norm_space(line) for line in all_lines[start-1:end]]
        flat = " ".join(line for line in lines if line)
        hits = _positions(quote, flat)
        if not hits:
            self.issues.append({"code": "quote_not_in_source", "id": id, "source_file": name, "page": page})
            return None
        offsets = []
        cursor = 0
        for number, line in enumerate(lines, start):
            if line:
                offsets.append((number, cursor, cursor+len(line)))
                cursor += len(line)+1
        line, first, _ = next((n, a, b) for n, a, b in offsets if a <= hits[0] < b)
        return {"file": name, "page": page, "line": line, "offset": hits[0]-first, "page_lines": len(all_lines),
                "ambiguous": len(hits) > 1, "quote": quote, "steps": _steps("\n".join(all_lines))}

    def verify_values(self, text, located, id, *, require_literal=False):
        if not text or located is None:
            return
        scope = located["quote"]
        params = measurement_tokens(text)
        source_params = {_measurement_key(num, unit) for num, unit in measurement_tokens(scope)}
        for number, unit in params:
            if _measurement_key(number, unit) not in source_params:
                self.issues.append({"code": "untraced_parameter_unit", "id": id, "token": f"{number} {unit}", "source_file": located["file"]})
        if require_literal and not params and norm_space(text) not in scope:
            self.issues.append({"code": "untraced_parameter_value", "id": id, "value": text, "source_file": located["file"]})
        if require_literal and _numeric_tokens(text) - _numeric_tokens(scope):
            self.issues.append({"code": "untraced_parameter_value", "id": id, "value": text, "source_file": located["file"]})

    def verify_params(self, unit, located):
        params = unit.get("params")
        uid = unit["id"]
        if isinstance(params, list):
            for item in params:
                target = self.locate(item, uid) if evidence_file(item) or item.get("quote") else located
                self.verify_values(item["text"], target, uid, require_literal=True)
        else:
            self.verify_values(params_text(params), located, uid, require_literal=True)
        if unit.get("quantity") is not None and located is not None:
            quantity = unit["quantity"]
            pattern = rf"(?<![\w.])(?:[x×]\s*{re.escape(str(quantity))}(?![\d.])|{re.escape(str(quantity))}(?![\w.]))"
            if not re.search(pattern, located["quote"], re.I):
                self.issues.append({"code": "untraced_quantity", "id": uid, "quantity": quantity, "source_file": located["file"]})

    def verify_condition(self, record, located, key):
        value = record.get(key)
        if not value:
            return
        text = condition_text(record, key)
        if isinstance(value, dict):
            located = self.locate(value, record["id"])
        self.verify_values(text, located, record["id"], require_literal=True)

    def verify_sequence(self, order, units, locations, sections):
        by_source = defaultdict(list)
        covered = defaultdict(set)
        scopes = defaultdict(list)
        if sections is not None:
            if not isinstance(sections, list) or not sections:
                self.issues.append({"code": "invalid_protocol_sections"})
                return
            for section in sections:
                try:
                    if not isinstance(section, dict) or not isinstance(evidence_file(section), str):
                        raise ValueError("A protocol section requires source_file")
                    file = evidence_file(section)
                    page, start, end, _ = self._scope(section, file)
                    scopes[(file, page)].append((start, end))
                except (OSError, ValueError) as exc:
                    self.issues.append({"code": "invalid_protocol_section", "message": str(exc)})
        numbered_branches = [uid for uid, unit in units.items() if unit.get("step_role") == "branch" and unit.get("step_num") is not None]
        numbered = sorted([*order, *numbered_branches], key=lambda uid: units[uid]["step_num"])
        for uid in numbered:
            place = locations.get(uid)
            if place is None:
                continue
            if place["ambiguous"]:
                self.issues.append({"code": "ambiguous_step_quote", "id": uid, "source_file": place["file"], "page": place["page"]})
                continue
            file, page, line = place["file"], place["page"], place["line"]
            by_source[file].append((uid, page, line, place["offset"]))
            if sections is None:
                scopes[(file, page)] = [(1, place["page_lines"])]
            intervals = scopes[(file, page)]
            if not any(left <= line <= right for left, right in intervals):
                self.issues.append({"code": "step_quote_outside_protocol", "id": uid, "source_file": file, "page": page})
                continue
            markers = [entry for entry in place["steps"] if any(left <= entry[0] <= line <= right for left, right in intervals)]
            if markers:
                line, actual = markers[-1]
                if units[uid]["step_num"] != actual:
                    self.issues.append({"code": "source_step_number_mismatch", "id": uid, "expected": actual, "actual": units[uid]["step_num"], "source_file": place["file"]})
                covered[(file, page)].add(line)
            elif any(left <= marker <= right for marker, _ in place["steps"] for left, right in intervals):
                self.issues.append({"code": "step_quote_outside_protocol", "id": uid, "source_file": place["file"]})
        for file, items in by_source.items():
            for prev, curr in zip(items, items[1:]):
                if prev[1:] >= curr[1:]:
                    self.issues.append({"code": "source_sequence_mismatch", "from": prev[0], "to": curr[0], "source_file": file})
        for (file, page), intervals in scopes.items():
            markers = _steps(self._source(file)[page-1])
            for line, number in markers:
                if line not in covered[(file, page)] and any(left <= line <= right for left, right in intervals):
                    self.issues.append({"code": "source_step_omitted", "step": number, "source_file": file, "page": page, "line": line})
        if len(by_source) > 1:
            self.warnings.append({"code": "cross_file_sequence_unverified", "message": "Each file was checked independently; a shared source sequence is required to verify cross-file ordering."})
