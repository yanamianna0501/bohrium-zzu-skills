"""Build a paragraph manifest and protect source spans before translation."""

import argparse
from collections import Counter
from itertools import groupby
import json
from pathlib import Path
import re
import unicodedata


FORMULA = (
    r"(?<!\\)\$\$[\s\S]+?(?<!\\)\$\$"
    r"|(?<![\\$])\$(?!\$)(?:\\.|[^$\\\n])+(?<!\\)\$(?![$\d])"
    r"|\\\([\s\S]+?\\\)|\\\[[\s\S]+?\\\]"
)
AUTHOR = r"(?:[^\W\d_][\w’' .,&-]*?)"
AUTHOR_YEAR = rf"{AUTHOR}(?:,\s*|\s+)(?:18|19|20|21)\d{{2}}[a-z]?(?:,\s*(?:p{{1,2}}\.\s*)?\d+(?:[-–]\d+)?)?"
CITATION = (
    r"\[\s*\d+(?:\s*[-–—,;]\s*\d+)*\s*\]"
    rf"|[（(]\s*{AUTHOR_YEAR}(?:\s*[;；]\s*{AUTHOR_YEAR})*\s*[)）]"
    r"|\\(?:cite|citep|citet)\*?(?:\[[^\]\n]*\]){0,2}\{[^{}\n]+\}"
)
SUPERSCRIPT = r"[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+"
NUMBER = (
    r"[+\-−]?(?:\d{1,3}(?:,\d{3})+(?!\d)(?:[.．]\d+)?|\d+(?:[.．]\d+)?|[.．]\d+)"
    rf"(?:[eE][+\-−]?\d+|\s*[×x]\s*10\s*(?:\^\s*[+\-−]?\s*\d+|[+\-−]\s*\d+|{SUPERSCRIPT}))?"
)
UNIT_ATOM = (
    r"(?:[fpnumcdkMGTµμ]?(?:g|m|s|mol|[lL]|Pa|Hz|W|J|V|A|Bq|Sv|Gy|bar|F|Ω)"
    r"|min|hr|h|d|rpm|[kMG]?bp|bpm|ppm|ppb|K|°\s*[CF]|[kMG]?eV|[kM]?Da|IU|CFU|a\.u\.)"
    rf"(?:\^?[+\-−]?\d+|{SUPERSCRIPT})?"
)
UNIT = rf"(?:[%％‰‱]|{UNIT_ATOM}(?:[ \t\u00a0]*[/·⋅][ \t\u00a0]*{UNIT_ATOM}|[ \t\u00a0]+{UNIT_ATOM})*)(?![A-Za-z0-9])"
UNIT_SUFFIX = re.compile(rf"(?<=[\d⁰¹²³⁴⁵⁶⁷⁸⁹])[ \t\u00a0]*({UNIT})$")
COMPARE = r"(?:<=|>=|!=|[<>=≤≥≠≈＜＞＝])"
QUANTITY = (
    rf"(?:(?:(?<![A-Za-z])[pPqQ]\s*)?{COMPARE}\s*)?{NUMBER}"
    rf"(?:\s*(?:±|[-–—~～]|(?i:to)|至)\s*{NUMBER})?(?:[ \t\u00a0]*{UNIT})?"
)
PLACEHOLDER = re.compile(r"⟦L+T(?:S\d+_P\d{2,}_)?\d{2,}⟧")
PROTECTED = re.compile(
    rf"(?P<literal>{PLACEHOLDER.pattern})|(?P<formula>{FORMULA})"
    rf"|(?P<citation>{CITATION})|(?P<quantity>{QUANTITY})"
)
ACRONYM = re.compile(r"\(([A-Z][A-Z0-9-]{1,11})\)|（([A-Z][A-Z0-9-]{1,11})）")
WORD = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")
CONNECTORS = {"a", "an", "and", "for", "in", "of", "on", "the", "to", "with"}
MARKDOWN_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
SETEXT = re.compile(r"^\s{0,3}(?:=+|-{2,})\s*$")
KNOWN_HEADING = re.compile(
    r"abstract|summary|keywords|introduction|background|related work|literature review|"
    r"(?:materials (?:and|&) )?methods?|methodology|experimental (?:setup|design|methods)|"
    r"results?(?: and discussion)?|discussion|conclusions?|limitations|"
    r"acknowledg(?:e)?ments?|references|bibliography|appendix(?: [A-Z])?|"
    r"supplementary (?:materials?|information)|摘要|关键词|引言|绪论|背景|相关工作|"
    r"(?:材料与)?方法|实验(?:设计|方法)?|结果(?:与讨论)?|讨论|结论|局限性|致谢|参考文献|附录",
    re.I,
)
NUMBERED_HEADING = re.compile(r"^\s*(?:\d+(?:\.\d+)*[.)]?|[IVX]+\.)\s+(.+)$")
REFERENCES = re.compile(r"references|bibliography|参考文献", re.I)
CAPTION = re.compile(
    r"^(?:fig(?:ure)?\.?|table|scheme|algorithm|图|表)\s*[A-Za-z]?\d+(?:[.-]\d+)*"
    r"(?:[.:：、–—]|\s+[-–—:]|\s*\([a-z]\)|\s+(?=(?-i:[A-Z])|[\u3400-\u9fff]))\s*",
    re.I,
)
REFERENCE_ITEM = re.compile(r"^(?:\[\d+\]\s*|\d+[.)]\s+)")
UNREADABLE = re.compile(
    r"!\[[^\]\n]*\]\([^\n]+\)|\[(?:(?:unreadable|illegible|image[- ]only)[^\]\n]*|"
    r"(?:无法辨认|无法解析|图片公式|图像公式|扫描不可读)[^\]\n]*)\]",
    re.I,
)


def normalized_quantity(value):
    def normalize_units(match):
        units = re.sub(r"\s*([/·⋅]|°)\s*", r"\1", match[1])
        return " " + re.sub(r"\s+", "·", units)

    value = UNIT_SUFFIX.sub(normalize_units, value)
    value = re.sub(rf"([×x]\s*10\s*)({SUPERSCRIPT})", r"\1^\2", value)
    value = unicodedata.normalize("NFKC", value)
    value = value.translate(str.maketrans("−–—～⋅μ", "---~·µ"))
    value = value.replace("<=", "≤").replace(">=", "≥").replace("!=", "≠")
    value = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", value)
    value = re.sub(r"\bto\b|至|~", "-", value, flags=re.I)
    value = re.sub(r"(?<=\d)E(?=[+\-]?\d)", "e", value)
    return re.sub(r"\s+", "", value)


def protected_spans(value):
    spans = []
    for match in PROTECTED.finditer(value):
        if match.lastgroup == "literal":
            continue
        spans.append({
            "kind": match.lastgroup, "text": match.group(), "start": match.start(), "end": match.end(),
        })
    return spans


def protect(value, paragraph_id=None):
    prefix = f"LT{paragraph_id}_" if paragraph_id else "LT"
    while f"⟦{prefix}" in value:
        prefix = "L" + prefix
    parts = []
    cursor = 0
    spans = protected_spans(value)
    for index, span in enumerate(spans, 1):
        span["placeholder"] = f"⟦{prefix}{index:02d}⟧"
        parts.extend((value[cursor:span["start"]], span["placeholder"]))
        cursor = span["end"]
    parts.append(value[cursor:])
    return "".join(parts), spans


def heading_at(lines, index, in_references):
    value = lines[index].strip()
    markdown = MARKDOWN_HEADING.fullmatch(value)
    if markdown:
        return markdown.group(1), 1
    if (index + 1 < len(lines) and SETEXT.fullmatch(lines[index + 1])
            and len(value.split()) <= 18):
        return value, 2
    numbered = NUMBERED_HEADING.fullmatch(value)
    heading = numbered.group(1) if numbered else value
    if KNOWN_HEADING.fullmatch(heading.rstrip(":：").strip()):
        return heading.rstrip(":：").strip(), 1
    if numbered and not in_references and len(heading.split()) <= 12:
        if heading[0].isupper() and heading[-1] not in ".?!;。？！；":
            return heading, 1
    return None, 1


def section_text(value):
    match = NUMBERED_HEADING.fullmatch(value)
    return (match.group(1) if match else value).rstrip(":：").casefold()


def continues_on_page(previous, following):
    if previous.rstrip().endswith((".", "!", "?", "。", "！", "？", ":", "：")):
        return False
    return bool(following and (
        following[0].islower()
        or (following[0].isalpha() and not following[0].isascii())
        or previous.rstrip().endswith((",", "，", "-", "−", "(", "（"))
    ))


def segment_pages(pages, source_label, paginated):
    paragraphs = []
    section = 0
    title = ""
    ordinal = 0
    in_references = False
    pending = []
    pending_kind = "paragraph"
    math_end = None

    def emit(kind, entries):
        nonlocal ordinal
        ordinal += 1
        pid = f"S{section}_P{ordinal:02d}"
        value = "\n".join(line for line, _, _ in entries).strip()
        protected, spans = protect(value, pid)
        paragraphs.append({
            "sec_p_idx": pid,
            "section": title,
            "kind": kind,
            "source": value,
            "locator": {
                "source": source_label,
                "page_start": entries[0][1] if paginated else None,
                "page_end": entries[-1][1] if paginated else None,
                "line_start": entries[0][2], "line_end": entries[-1][2],
            },
            "protected_source": protected,
            "protected_spans": spans,
        })

    def flush():
        if pending:
            emit(pending_kind, pending)
            pending.clear()

    for page, content in enumerate(pages, 1):
        if not content.strip():
            flush()
            math_end = None
            continue
        lines = content.splitlines()
        index = 0
        while index < len(lines):
            raw = lines[index].rstrip()
            value = raw.strip()
            if not value:
                if math_end:
                    pending.append((raw, page, index + 1))
                else:
                    flush()
                index += 1
                continue
            if math_end:
                pending.append((raw, page, index + 1))
                if re.search(rf"(?<!\\){re.escape(math_end)}", value):
                    math_end = None
                    flush()
                index += 1
                continue
            heading, consumed = heading_at(lines, index, in_references)
            if heading is not None:
                flush()
                section += 1
                ordinal = 0
                title = heading
                in_references = bool(REFERENCES.fullmatch(section_text(heading)))
                entries = [(lines[offset].rstrip(), page, offset + 1)
                           for offset in range(index, index + consumed)]
                emit("heading", entries)
                index += consumed
                continue
            if pending and pending[-1][1] != page and not continues_on_page(pending[-1][0], value):
                flush()
            if CAPTION.match(value.lstrip("*_")):
                flush()
                pending_kind = "caption"
            elif in_references and REFERENCE_ITEM.match(value):
                flush()
                pending_kind = "reference"
            elif value.startswith(("$$", r"\[")):
                flush()
                pending_kind = "formula"
                end = "$$" if value.startswith("$$") else r"\]"
                if not re.search(rf"(?<!\\){re.escape(end)}", value[2:]):
                    math_end = end
            elif not pending:
                pending_kind = "reference" if in_references else "paragraph"
            pending.append((raw, page, index + 1))
            if pending_kind == "formula" and not math_end:
                flush()
            index += 1
    flush()
    return paragraphs


def extract_candidates(paragraphs):
    candidates = {}
    for paragraph in paragraphs:
        if paragraph["kind"] == "reference":
            continue
        source = paragraph["source"]
        for match in ACRONYM.finditer(source):
            acronym = match.group(1) or match.group(2)
            # Limit the search to the current phrase, then use initials to
            # avoid including unrelated words before the definition.
            phrase = re.split(r"[.!?;:,。！？；：，]", source[:match.start()])[-1]
            words = list(WORD.finditer(phrase))
            bare = acronym.replace("-", "").casefold()
            for start in range(len(words) - 1, max(-1, len(words) - 12), -1):
                suffix = words[start:]
                kept = [word.group() for word in suffix if word.group().casefold() not in CONNECTORS]
                all_words = [word.group() for word in suffix]
                initials = {"".join(word[0] for word in variant).casefold()
                            for variant in (kept, all_words)}
                initials.update("".join(part[0] for word in variant for part in word.split("-")).casefold()
                                for variant in (kept, all_words))
                if not kept or bare not in initials:
                    continue
                term = " ".join(phrase[suffix[0].start():suffix[-1].end()].split())
                key = (term.casefold(), acronym)
                entry = candidates.setdefault(key, {
                    "source": term, "acronym": acronym, "first_id": paragraph["sec_p_idx"],
                    "definition_count": 0,
                })
                entry["definition_count"] += 1
                break
    return list(candidates.values())


def issue(code, **details):
    return {"code": code, **details}


def read_text(path):
    value = path.read_text(encoding="utf-8-sig")
    if any(ord(char) < 32 and char not in "\t\n\r\f" for char in value):
        raise ValueError("unexpected control characters in text")
    return value.split("\f")


def pdf_column(box, page_width):
    middle = page_width / 2
    gutter = page_width * 0.02
    if box[2] <= middle + gutter:
        return "left"
    if box[0] >= middle - gutter:
        return "right"
    return "full"


def pdf_text_blocks(blocks, page_width):
    for block in blocks:
        if block["type"] != 0:
            continue
        lines = []
        for line in block["lines"]:
            value = "".join(span["text"] for span in line["spans"]).rstrip()
            if value.strip():
                lines.append((*line["bbox"], value))
        if not lines:
            continue
        columns = {pdf_column(line, page_width) for line in lines}
        if {"left", "right"} <= columns:
            # A PDF text block can contain two unrelated lines across the gutter.
            groups = [list(group) for _, group in groupby(lines, lambda line: pdf_column(line, page_width))]
        else:
            groups = [lines]
        for group in groups:
            yield (min(line[0] for line in group), min(line[1] for line in group),
                   max(line[2] for line in group), max(line[3] for line in group),
                   "\n".join(line[4] for line in group))


def blocks_in_order(blocks, page_width):
    left = [block for block in blocks if pdf_column(block, page_width) == "left"]
    right = [block for block in blocks if pdf_column(block, page_width) == "right"]
    overlaps = left and right and min(max(b[3] for b in left), max(b[3] for b in right)) > max(
        min(b[1] for b in left), min(b[1] for b in right)
    )
    if not overlaps:
        return sorted(blocks, key=lambda block: (block[1], block[0])), False
    full = sorted((b for b in blocks if b not in left and b not in right), key=lambda b: b[1])
    ordered = []
    lower = float("-inf")
    for separator in full + [None]:
        upper = separator[1] if separator else float("inf")
        for column in (left, right):
            ordered.extend(sorted((b for b in column if lower <= b[1] < upper), key=lambda b: b[1]))
        if separator:
            ordered.append(separator)
        lower = upper
    return ordered, True


def extract_pdf_fitz(path):
    import fitz

    pages, issues, reviews = [], [], []
    with fitz.open(path) as pdf:
        if pdf.needs_pass:
            raise ValueError("encrypted PDF requires an unlocked copy")
        for number, page in enumerate(pdf, 1):
            try:
                flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
                blocks = page.get_text("dict", flags=flags, sort=False)["blocks"]
                width = page.cropbox.width
                ordered, columns = blocks_in_order(list(pdf_text_blocks(blocks, width)), width)
            except Exception as exc:
                pages.append("")
                issues.append(issue("pdf_page_read_failed", page=number, error=type(exc).__name__))
                continue
            pages.append("\n\n".join(block[4].strip() for block in ordered))
            if columns:
                reviews.append(issue("check_column_order", page=number))
            if ordered:
                try:
                    has_images = bool(page.get_image_info())
                except Exception:
                    has_images = True
                if has_images:
                    reviews.append(issue("inspect_figures_tables_and_image_formulas", page=number))
    return pages, issues, reviews


def extract_pdf_pypdf(path):
    from pypdf import PdfReader

    pages, issues, reviews = [], [], []
    with path.open("rb") as handle:
        pdf = PdfReader(handle)
        if pdf.is_encrypted:
            raise ValueError("encrypted PDF requires an unlocked copy")
        for number, page in enumerate(pdf.pages, 1):
            try:
                pages.append(page.extract_text() or "")
                reviews.append(issue("check_pdf_layout_and_nontext", page=number))
            except Exception as exc:
                pages.append("")
                issues.append(issue("pdf_page_read_failed", page=number, error=type(exc).__name__))
    return pages, issues, reviews


def read_pdf(path, fallback):
    attempts = []
    best = ([], [], [], "")
    best_score = (0, 0)
    for name, reader in (("fitz", extract_pdf_fitz), ("pypdf", extract_pdf_pypdf)):
        try:
            pages, issues, reviews = reader(path)
        except Exception as exc:
            attempts.append(issue("pdf_reader_unavailable", reader=name, error=type(exc).__name__))
            continue
        score = (sum(usable_text(page) for page in pages), len(pages))
        if score > best_score:
            best = pages, issues, reviews, name
            best_score = score
        if pages and all(usable_text(page) for page in pages):
            return pages, issues, reviews, name, True
    pages, issues, reviews, name = best
    if fallback is not None:
        issues = issues.copy()
        try:
            transcript = read_text(fallback)
        except (OSError, ValueError) as exc:
            issues.append(issue("transcript_unreadable", error=type(exc).__name__))
        else:
            if not any(usable_text(page) for page in transcript):
                issues.append(issue("transcript_without_readable_text"))
            elif pages and len(transcript) != len(pages):
                issues.append(issue("transcript_page_count_mismatch", expected=len(pages), found=len(transcript)))
                if not any(usable_text(page) for page in pages):
                    issues.extend(issue("page_without_readable_text", page=number)
                                  for number in range(1, len(pages) + 1))
                    return (["\n\n".join(transcript)], issues, [issue("check_transcript_against_pdf")],
                            "text_fallback", False)
            else:
                if pages:
                    transcript = [text if usable_text(text) else page for text, page in zip(transcript, pages)]
                    issues = [item for item in issues if item["code"] != "pdf_page_read_failed"
                              or not usable_text(transcript[item["page"] - 1])]
                return (transcript, issues, [issue("check_transcript_against_pdf")], "text_fallback",
                        bool(pages) or len(transcript) > 1)
    if pages:
        return pages.copy(), issues.copy(), reviews, name, True
    return [], [issue("pdf_unreadable", attempts=attempts), *issues], [], "", False


def usable_text(value):
    return any(char.isalnum() and char != "�" for char in value) or bool(PROTECTED.search(value))


def build_manifest(path, fallback=None, source_label=None):
    path = Path(path)
    source_label = source_label or path.name
    issues = []
    reviews = []
    pages = []
    method = ""
    paginated = False
    try:
        with path.open("rb") as handle:
            signature = handle.read(1024)
        is_pdf = path.suffix.lower() == ".pdf" or b"%PDF-" in signature
        if is_pdf:
            pages, issues, reviews, method, paginated = read_pdf(path, fallback)
        elif path.suffix.lower() in {".md", ".txt", ".markdown", ".text", ""}:
            pages, method = read_text(path), "text"
            paginated = len(pages) > 1
        else:
            issues.append(issue("unsupported_format", extension=path.suffix.lower()))
    except (OSError, ValueError) as exc:
        issues.append(issue("input_unreadable", error=type(exc).__name__))
    for number, page in enumerate(pages, 1):
        if not usable_text(page):
            if paginated:
                issues.append(issue("page_without_readable_text", page=number))
            pages[number - 1] = ""
    paragraphs = segment_pages(pages, source_label, paginated)
    for paragraph in paragraphs:
        value = paragraph["source"]
        if UNREADABLE.search(value) or "�" in value or "(cid:" in value:
            issues.append(issue("unresolved_source_content", sec_p_idx=paragraph["sec_p_idx"],
                                locator=paragraph["locator"]))
        if value.startswith(("$$", r"\[")) and not any(
            span["kind"] == "formula" and span["start"] == 0 for span in paragraph["protected_spans"]
        ):
            issues.append(issue("incomplete_display_formula", sec_p_idx=paragraph["sec_p_idx"],
                                locator=paragraph["locator"]))
    if not paragraphs and not issues:
        issues.append(issue("empty_input"))
    status = ("ready" if not issues else "partial") if paragraphs else "undetermined"
    return {
        "source_file": source_label, "extraction": method or None, "status": status,
        "issues": issues, "review_items": reviews, "paragraphs": paragraphs,
        "glossary_candidates": extract_candidates(paragraphs),
        "counts": dict(Counter(paragraph["kind"] for paragraph in paragraphs)),
    }


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                          encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--text-fallback", type=Path, help="verified UTF-8 transcript if PDF extraction fails")
    parser.add_argument("--source-label", help="original attachment filename for a verified working transcript")
    parser.add_argument("-o", "--output", type=Path, required=True)
    args = parser.parse_args()
    if args.source_label is not None and (not args.source_label.strip()
            or re.search(r"[\\/:\x00-\x1f]", args.source_label) or args.source_label in {".", ".."}):
        parser.error("--source-label must be an attachment filename")
    if args.output.resolve() in {path.resolve() for path in (args.source, args.text_fallback) if path}:
        parser.error("the manifest destination must be distinct from the source and transcript")
    manifest = build_manifest(args.source, args.text_fallback, args.source_label)
    write_json(args.output, manifest)
    return {"ready": 0, "partial": 1, "undetermined": 2}[manifest["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
