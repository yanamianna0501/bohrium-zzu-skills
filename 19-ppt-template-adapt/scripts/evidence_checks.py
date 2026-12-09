"""Verify evidence only within the declared input file and cited source scope."""

import re

from template_common import InputError, file_hash, normalized, text_pages, under

FIGURE_MARKER = re.compile(
    r"(?im)^\s*(?:[>#*_-]+\s*)*(?:figures?\.?|figs?\.?|图)\s*"
    r"([A-Z]?\d+(?:[.\-]\d+)*)(?:\s*\(([a-z])\)|([a-z]))?(?=[\s*.:：,，、()—–-]|$)")
FIGURE_ID = re.compile(
    r"(?:figures?\.?|figs?\.?|图)\s*([A-Z]?\d+(?:[.\-]\d+)*)(?:\s*\(([a-z])\)|([a-z]))?",
    re.IGNORECASE)


def figure_key(match):
    return (match.group(1).casefold(), (match.group(2) or match.group(3) or "").casefold())


def find_figures(text):
    return {figure_key(match) for match in FIGURE_MARKER.finditer(text)}


def section_text(text, name):
    rows = text.splitlines(keepends=True)
    expected = normalized(name)
    for i, row in enumerate(rows):
        plain = re.sub(r"^\s*#{1,6}\s*|\s*$", "", row)
        plain = re.sub(r"^\d+(?:\.\d+)*\.?\s+", "", plain).strip()
        if normalized(plain) != expected:
            continue
        marker = re.match(r"^\s*(#{1,6})\s", row)
        if marker:
            threshold = len(marker[1])
            end = next((j for j in range(i + 1, len(rows))
                        if re.match(rf"^\s*#{{1,{threshold}}}\s", rows[j])), len(rows))
        else:
            end = next((j for j in range(i + 1, len(rows))
                        if re.match(r"^\s*(?:#{1,6}\s|\d+(?:\.\d+)*\.?\s+[A-Z])", rows[j])), len(rows))
        return "".join(rows[i:end])
    raise InputError(f"section {name!r} is not found in cited scope")


def scope(pages, locator):
    if not isinstance(locator, dict):
        raise InputError("locator must be an object")
    number = locator.get("page")
    if number is not None and (type(number) is not int or not 1 <= number <= len(pages)):
        raise InputError(f"page {number} is outside this source")
    text = pages[number - 1] if number is not None else "\n".join(pages)
    if not text.strip():
        raise InputError("no machine-readable source text in the cited scope")
    lines = locator.get("lines")
    if lines is not None:
        if (not isinstance(lines, list) or len(lines) != 2 or any(type(i) is not int for i in lines)
                or not 1 <= lines[0] <= lines[1] <= len(text.splitlines())):
            raise InputError(f"line interval {lines!r} is outside this source scope")
        text = "\n".join(text.splitlines()[lines[0] - 1:lines[1]])
    if section := locator.get("section"):
        text = section_text(text, section)
    return text


class Sources:
    def __init__(self, inputs, declared, issue):
        self.inputs = inputs
        self.inventory = {}
        self.cache = {}
        for record in declared:
            try:
                name = record["file"]
                if name in self.inventory:
                    raise InputError(f"duplicate source declaration: {name}")
                path = under(inputs, name)
                if file_hash(path) != record.get("sha256"):
                    raise InputError(f"source changed: {name}")
                self.inventory[name] = path
            except (OSError, ValueError, KeyError, TypeError) as exc:
                issue("source_integrity", str(exc))

    def excerpt(self, entry):
        name = entry.get("source_file")
        if name not in self.inventory:
            raise InputError(f"undeclared or unavailable source_file {name!r}")
        if name not in self.cache:
            self.cache[name], _ = text_pages(self.inventory[name])
        return scope(self.cache[name], entry.get("locator", {}))

    def check(self, page, issue):
        evidence = page.get("evidence", [])
        if not evidence:
            issue("evidence_missing", "slide has no source evidence")
        for entry in evidence:
            try:
                text = self.excerpt(entry)
                quote = entry.get("quote")
                field = entry.get("figure_id")
                if quote is not None and (not normalized(quote) or normalized(quote) not in normalized(text)):
                    issue("quote_ungrounded", f"quote not found in cited source and locator: {entry.get('source_file')!r}")
                if field:
                    self.verify_figure(field, text)
                if quote is None and not field and not entry.get("locator"):
                    issue("evidence_locator", "provide a quote, figure ID, page, line range, or section")
            except (OSError, ValueError, TypeError) as exc:
                issue("figure_ungrounded" if entry.get("figure_id") else "evidence_locator", str(exc))
        for figure in page.get("figures", []):
            try:
                self.verify_figure(figure.get("id"), self.excerpt(figure))
                if figure.get("file") and file_hash(under(self.inputs, figure["file"])) != figure.get("image_sha256"):
                    issue("figure_asset", "recorded external figure differs from the original input image")
            except (OSError, ValueError, TypeError) as exc:
                issue("figure_ungrounded", str(exc))

    @staticmethod
    def verify_figure(label, text):
        match = FIGURE_ID.fullmatch(label.strip()) if isinstance(label, str) else None
        if not match:
            raise InputError(f"invalid or missing figure ID {label!r}")
        key = figure_key(match)
        captions = find_figures(text)
        if key not in captions:
            raise InputError(f"{label!r} has no caption in the declared source_file and locator")
