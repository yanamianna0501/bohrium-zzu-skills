"""Index the document's headings, paragraphs, objects and evidence candidates."""

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from notes_common import FIGURE, NUMBER, TERM_ALIASES, figure_id, key, load_json, source_digest, write_json


ATX = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
SECTION_NUMBER = re.compile(r"^((?:\d+\.)*\d+)(?:[.、)]\s*|[ \t]+)(?!\d)(\S.*)$")
PAGE_MARK = re.compile(r"^\s*(?:<!--\s*page\s*:\s*(\d+)\s*-->|\[\[\s*page\s*:\s*(\d+)\s*\]\])\s*$", re.I)
HEADING_CUES = {
    "research_question": r"abstract|summary|introduction|background|objectives?|related work|摘要|引言|绪论|背景|研究问题|目的|résumé|introducción|einleitung",
    "data_sample": r"(?:data|dataset|sample)s?(?: and (?:materials|methods))?|study population|participants|数据(?:来源|集)?|样本|研究对象|样本与数据",
    "methods_conditions": r"(?:(?:materials?|patients?|subjects?) and )?methods?(?: and (?:materials?|experiments?))?|methodology|(?:experimental|study) (?:design|setup|methods?)|方法(?:与材料)?|材料[与和]方法|研究方法|实验(?:设计|设置)|méthodes|metodología|métodos|methoden",
    "main_findings": r"results?(?: and discussion)?|findings?|discussion|(?:summary and )?conclusions?|结果(?:与讨论)?|发现|讨论|结论|resultados|résultats|ergebnisse",
    "limitations": r"(?:study )?limitations?(?: and future work)?|future work|局限(?:性|与展望)?|限制与展望|研究局限|limitaciones|limites",
}
OTHER_HEADINGS = r"keywords|references|bibliography|acknowledg(?:e)?ments?|appendix(?: [a-z0-9]+)?|参考文献|关键词|致谢|附录(?:\s*[a-z0-9一二三四]+)?"
KNOWN_HEADING = re.compile(rf"(?:{'|'.join(HEADING_CUES.values())}|{OTHER_HEADINGS})", re.I)
SLOT_CUES = {
    "research_question": r"\b(?:we (?:ask|investigat\w*|examin\w*|test\w*|evaluat\w*)|research question|aims? to|objective)\b|旨在|研究问题|本研究(?:检验|探讨)",
    "data_sample": r"\b(?:dataset|sample|participants|observations|records|cohort)\b|样本|数据集|数据来源|受试",
    "methods_conditions": r"\b(?:protocol|baseline|trained|control group|measured|condition|assum\w+|calibrat\w+)\b|方法|基线|对照|处理流程|条件|校准",
    "main_findings": r"\b(?:found|increased|decreased|reduced|outperformed|improved|achieved)\b|发现|提高|降低|优于|结果表明",
    "limitations": r"\b(?:limitation|limited to|only tested|cannot|may not|unverified|not evaluated|does not establish)\b|局限|仅适用于|仅在|尚未|未评估|不能外推",
}
SENTENCE_BREAK = re.compile(r"(?<=[。！？!?])\s*|(?<!\b[A-Z])(?<!\bFig)(?<!\bfig)\.(?=\s+[A-Z])")
ABBREVIATION = re.compile(r"([A-Za-z][A-Za-z'-]*(?:\s+[A-Za-z][A-Za-z'-]*){1,9})\s*[(（]([A-Z][A-Z0-9]{1,11})[)）]")
METRIC = re.compile(r"[%‰]|\b(?:n|p|r²|R2)\s*[=<>≤≥]|\b(?:RMSE|MAE|F1|AUC|accuracy|confidence interval|ms|kg|kPa|°C)\b|误差|准确率|显著|置信区间|样本|均值|方差|秒|毫升|米|摄氏", re.I)


class DocumentUnavailable(Exception):
    """A reason code the caller can report without a fabricated skeleton."""


def pdf_blocks(page, text_flags):
    width = page.rect.width
    middle = (page.rect.x0 + page.rect.x1) / 2

    def column(block):
        if block[2] <= middle + width * 0.02 and block[0] < middle - width * 0.15:
            return 0
        if block[0] >= middle - width * 0.02 and block[2] > middle + width * 0.15:
            return 1
        return 2

    def position(block):
        return block[1], block[0]

    def overlaps(first, second):
        return any(min(a[3], b[3]) - max(a[1], b[1]) >= 6 for a in first for b in second)

    def merge(lines):
        return (min(line[0] for line in lines), min(line[1] for line in lines),
                max(line[2] for line in lines), max(line[3] for line in lines),
                "\n".join(line[4] for line in sorted(lines, key=position)).strip())

    blocks = []
    for block in page.get_text("dict", flags=text_flags)["blocks"]:
        if block["type"] != 0:
            continue
        lines = []
        for line in block["lines"]:
            text = "".join(span["text"] for span in line["spans"])
            if text.strip():
                lines.append((*line["bbox"], text))
        if not lines:
            continue
        # PyMuPDF may put both columns in one block when two baselines align.
        left_lines, right_lines, spanning_lines = (
            [line for line in lines if column(line) == part] for part in range(3)
        )
        if overlaps(left_lines, right_lines):
            blocks.extend(merge(group) for group in (left_lines, right_lines, spanning_lines) if group)
        else:
            blocks.append(merge(lines))

    left, right, spanning = ([block for block in blocks if column(block) == part] for part in range(3))
    if not overlaps(left, right):
        return "\n\n".join(block[4].strip() for block in sorted(blocks, key=position)), None

    # A full-width block can separate column regions, but overlapping blocks
    # make the reading order ambiguous and require manual inspection.
    if overlaps(spanning, left + right):
        return "\n\n".join(block[4].strip() for block in sorted(blocks, key=position)), "pdf_layout_ambiguous"
    ordered = []
    for full in sorted(spanning, key=position) + [None]:
        for column in (left, right):
            before = [block for block in column if full is None or block[1] < full[1]]
            ordered.extend(sorted(before, key=position))
            column[:] = [block for block in column if block not in before]
        if full is not None:
            ordered.append(full)
    return "\n\n".join(block[4].strip() for block in ordered), "pdf_columns_reordered"


def pymupdf_pages(path, limit):
    import fitz

    with fitz.open(path) as document:
        if document.needs_pass or document.is_encrypted:
            raise DocumentUnavailable("pdf_encrypted_or_restricted")
        if not document.permissions & fitz.PDF_PERM_COPY:
            raise DocumentUnavailable("pdf_encrypted_or_restricted")
        total = len(document)
        text_flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
        pages = [pdf_blocks(document[index], text_flags) for index in range(min(total, limit or total))]
    return pages, total


def poppler_pages(executable, path, limit):
    command = [executable, "-enc", "UTF-8", "-layout"]
    if limit is not None:
        command.extend(("-l", str(limit)))
    # The absolute path is computed from the caller's input, so a filename
    # beginning with '-' cannot be interpreted as a program option.
    command.extend((str(path.resolve()), "-"))
    result = subprocess.run(command, capture_output=True, timeout=45, check=False)
    if result.returncode:
        stderr = result.stderr.decode("utf-8", errors="replace").casefold()
        if result.returncode == 3 or "password" in stderr or "permission" in stderr:
            raise DocumentUnavailable("pdf_encrypted_or_restricted")
        raise ValueError("pdftotext_failed")
    chunks = result.stdout.decode("utf-8").split("\f")
    if chunks[-1] == "":
        chunks.pop()
    pages = []
    for chunk in chunks:
        ambiguous = any(re.search(r"\S {5,}\S", line) for line in chunk.splitlines())
        pages.append((chunk, "pdf_layout_ambiguous" if ambiguous else None))
    total = len(pages) if limit is None or len(pages) < limit else None
    return pages, total


def pypdf_pages(path, limit):
    from pypdf import PdfReader

    with path.open("rb") as stream:
        document = PdfReader(stream)
        if document.is_encrypted:
            raise DocumentUnavailable("pdf_encrypted_or_restricted")
        total = len(document.pages)
        pages = [(document.pages[index].extract_text() or "", "pdf_reading_order_unverified")
                 for index in range(min(total, limit or total))]
    return pages, total


def read_pdf(path, limit):
    backends = [("pymupdf", pymupdf_pages)]
    poppler = shutil.which("pdftotext")
    if poppler:
        backends.append(("pdftotext", lambda source, cap: poppler_pages(poppler, source, cap)))
    backends.append(("pypdf", pypdf_pages))
    failures = []
    for name, extract in backends:
        try:
            pages, total = extract(path, limit)
        except DocumentUnavailable:
            raise
        except ImportError:
            continue
        except Exception as error:  # Optional backends expose different errors.
            failures.append(f"{name}:{type(error).__name__}")
            continue
        return name, pages, total
    if failures:
        raise DocumentUnavailable("pdf_unreadable:" + ",".join(failures))
    raise DocumentUnavailable("pdf_backend_unavailable")


def split_document(text):
    chunks = text.split("\f")
    page = 1 if len(chunks) > 1 else None
    if page is not None and not chunks[-1]:
        chunks.pop()
    for index, chunk in enumerate(chunks):
        if index and page is not None:
            page += 1
        buffer = []
        for line in chunk.splitlines():
            marker = PAGE_MARK.fullmatch(line)
            if marker:
                if buffer:
                    yield page, "\n".join(buffer)
                    buffer.clear()
                page = int(marker[1] or marker[2])
                if page < 1:
                    raise ValueError("invalid_page_marker")
            else:
                buffer.append(line)
        yield page, "\n".join(buffer)


def heading_for(line, next_line, markdown):
    atx = ATX.fullmatch(line)
    if atx:
        return len(atx[1]), atx[2].strip(), 1
    clean = line.strip()
    if markdown and clean and next_line and not clean.startswith((">", "|", "-", "*")):
        underline = re.fullmatch(r" {0,3}(=+|-+)\s*", next_line)
        if underline:
            return (1 if underline[1][0] == "=" else 2), clean, 2
    bare = clean.strip("*_").rstrip(":：")
    if KNOWN_HEADING.fullmatch(bare):
        return 1, clean, 1
    numbered = SECTION_NUMBER.fullmatch(bare)
    if numbered and len(numbered[2]) <= 100 and not numbered[2].endswith((".", "。", "?", "？", "%")):
        marker, label = numbered.groups()
        native_numbering = "." in marker or KNOWN_HEADING.fullmatch(label)
        if not native_numbering and not markdown:
            native_numbering = label[0].isalpha() and (
                label[0].isupper() or "\u3400" <= label[0] <= "\u9fff"
            )
        if native_numbering:
            return marker.count(".") + 1, clean, 1
    return None


class Skeleton:
    def __init__(self, paper_id):
        self.data = {
            "paper_id": paper_id, "status": "success", "backend": None,
            "sections": [], "figures": [], "metric_sentences": [],
            "knowledge_slots": {field: [] for field in HEADING_CUES},
            "term_hints": [], "issues": [],
        }
        self.sections = self.data["sections"]
        self.stack = []
        self.figures = {}

    def issue(self, code, page=None, blocking=True):
        self.data["issues"].append({"code": code, "page": page, "requires_review": blocking})

    def section(self, level, title, page):
        while self.stack and self.stack[-1]["level"] >= level:
            self.stack.pop()
        parent = self.stack[-1]["sec_id"] if self.stack and level > 0 and self.stack[-1]["level"] > 0 else None
        sec_id = f"s{len(self.sections) + 1}" if title else "s0"
        item = {"sec_id": sec_id, "title": title, "level": level,
                "parent_id": parent, "page": page, "paragraphs": []}
        self.sections.append(item)
        self.stack.append(item)

    def paragraph(self, text, page):
        if not text.strip():
            return
        if not self.stack:
            self.section(0, None, page)
        section = self.stack[-1]
        paragraphs = section["paragraphs"]
        anchor = {"sec_id": section["sec_id"],
                  "para_id": f"{section['sec_id']}.p{len(paragraphs) + 1}", "page": page}
        paragraphs.append({**anchor, "text": text})
        for match in FIGURE.finditer(text):
            label = figure_id(match)
            entry = self.figures.setdefault(label, {"figure_id": label, "occurrences": []})
            starts_line = not text[text.rfind("\n", 0, match.start()) + 1:match.start()].strip(" *_>\t")
            caption = starts_line and bool(re.match(r"\s*\**\s*[.:：、–—]|\s{2,}", text[match.end():]))
            occurrence = {"kind": "caption" if caption else "mention", **anchor}
            if occurrence not in entry["occurrences"]:
                entry["occurrences"].append(occurrence)
        title = section["title"] or ""
        title = SECTION_NUMBER.sub(r"\2", title).strip("*_").rstrip(":：")
        for field, cue in SLOT_CUES.items():
            if re.search(HEADING_CUES[field], title, re.I) or re.search(cue, text, re.I):
                self.data["knowledge_slots"][field].append(anchor)
        flattened = " ".join(text.split())
        for sentence in SENTENCE_BREAK.split(flattened):
            sentence = sentence.strip()
            if NUMBER.search(sentence) and METRIC.search(sentence):
                self.data["metric_sentences"].append({**anchor, "text": sentence})
        self.index_terms(flattened, anchor)

    def index_terms(self, text, anchor):
        hints = self.data["term_hints"]
        for match in ABBREVIATION.finditer(text):
            words = match[1].split()
            short_form = match[2]
            for start in range(len(words) - 1):
                phrase = words[start:]
                initials = "".join(word[0].upper() for word in phrase if word.lower() not in {"of", "the", "and", "for"})
                if initials == short_form:
                    hint = {"alias": short_form, "canonical": " ".join(phrase),
                            "kind": "source_definition", **anchor}
                    hints.append(hint)
                    break
        for canonical, aliases in TERM_ALIASES.items():
            for alias in (canonical, *aliases):
                pattern = rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])"
                if re.search(pattern, text, re.I):
                    hints.append({"alias": alias, "canonical": canonical, "kind": "lexicon_hint", **anchor})

    def consume_text(self, text, page, markdown):
        lines = text.splitlines()
        buffer = []
        fence = None

        def flush():
            if buffer:
                self.paragraph("\n".join(buffer).strip(), page)
                buffer.clear()

        index = 0
        while index < len(lines):
            line = lines[index]
            fence_match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line) if markdown else None
            if fence:
                buffer.append(line)
                if fence_match and not fence_match[2].strip() and fence_match[1].startswith(fence):
                    fence = None
                    flush()
            elif fence_match:
                flush()
                fence = fence_match[1]
                buffer.append(line)
            elif not line.strip():
                flush()
            else:
                following = lines[index + 1] if index + 1 < len(lines) else None
                heading = heading_for(line, following, markdown)
                if heading:
                    flush()
                    level, title, consumed = heading
                    self.section(level, title, page)
                    index += consumed
                    continue
                if re.match(r"^\s*(?:\*\*)?\s*(?:Fig(?:ure)?\.?|Table|图|表)\s*[A-Z]?\d+\s*\**\s*[.:：、–—]", line, re.I):
                    flush()
                buffer.append(line)
            index += 1
        flush()

    def finish(self):
        self.data["figures"] = list(self.figures.values())
        if not any(section["paragraphs"] for section in self.sections):
            if not any(issue["requires_review"] for issue in self.data["issues"]):
                self.issue("no_readable_paragraphs")
            self.data["status"] = "unable_to_determine"
        elif any(issue["requires_review"] for issue in self.data["issues"]):
            self.data["status"] = "partial"
        return self.data


def page_value(value, default=None):
    if value is None:
        return default
    if type(value) is not int or value < 1:
        raise ValueError("invalid_json_page_number")
    return value


def array(value):
    if not isinstance(value, list):
        raise ValueError("expected_json_array")
    return value


def text_value(value, names=("text", "markdown", "content", "body")):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for name in names:
            if isinstance(value.get(name), str):
                return value[name]
    raise ValueError("missing_json_text")


def json_sections(skeleton, sections, level=1, inherited_page=None):
    for item in array(sections):
        if not isinstance(item, dict):
            raise ValueError("invalid_json_section")
        title = item.get("heading", item.get("title"))
        if not isinstance(title, str) or not title.strip():
            raise ValueError("missing_json_section_title")
        page = page_value(item.get("page"), inherited_page)
        skeleton.section(level, title.strip(), page)
        if "paragraphs" in item:
            for paragraph in array(item["paragraphs"]):
                para_page = page_value(paragraph.get("page"), page) if isinstance(paragraph, dict) else page
                skeleton.paragraph(text_value(paragraph), para_page)
        elif any(name in item for name in ("text", "markdown", "content", "body")):
            for paragraph in re.split(r"\n\s*\n", text_value(item)):
                skeleton.paragraph(paragraph, page)
        json_sections(skeleton, item.get("sections", item.get("children", [])), level + 1, page)


def read_json_document(skeleton, path):
    document = load_json(path)
    if isinstance(document, dict) and "sections" in document:
        if "pages" in document:
            raise ValueError("ambiguous_json_document")
        json_sections(skeleton, document["sections"])
    elif isinstance(document, list) or isinstance(document, dict) and "pages" in document:
        pages = document if isinstance(document, list) else array(document["pages"])
        seen = set()
        for index, item in enumerate(pages, 1):
            try:
                page = page_value(item.get("page"), index) if isinstance(item, dict) else index
            except ValueError:
                skeleton.issue("invalid_json_page_number")
                continue
            if page in seen:
                skeleton.issue("duplicate_json_page_number", page)
                continue
            seen.add(page)
            try:
                text = text_value(item)
            except ValueError:
                text = ""
            if text.strip():
                skeleton.consume_text(text, page, markdown=True)
            else:
                skeleton.issue("json_page_without_text", page)
    else:
        for page, text in split_document(text_value(document)):
            skeleton.consume_text(text, page, markdown=True)


def extract(path, paper_id, max_pages=None, original_source=None):
    skeleton = Skeleton(paper_id)
    skeleton.data["source_sha256"] = source_digest(path)
    if original_source is not None:
        skeleton.data["original_sha256"] = source_digest(original_source)
        skeleton.issue("converted_source", blocking=False)
    suffix = path.suffix.lower()
    try:
        if not path.is_file():
            raise DocumentUnavailable("input_missing")
        if not path.stat().st_size:
            raise DocumentUnavailable("empty_input")
        if suffix == ".pdf":
            backend, pages, total = read_pdf(path, max_pages)
            skeleton.data.update(backend=backend, page_count=total, pages_read=len(pages))
            if total is None or len(pages) < total:
                skeleton.issue("pdf_page_limit")
            for page_number, (text, warning) in enumerate(pages, 1):
                if not text.strip():
                    skeleton.issue("pdf_page_without_text", page_number)
                    continue
                if warning:
                    skeleton.issue(warning, page_number, blocking=warning != "pdf_columns_reordered")
                skeleton.consume_text(text, page_number, markdown=False)
        elif suffix == ".json":
            skeleton.data["backend"] = "json"
            read_json_document(skeleton, path)
        elif suffix in {".md", ".markdown", ".txt", ".text"}:
            skeleton.data["backend"] = "text"
            for page_number, text in split_document(path.read_text(encoding="utf-8-sig")):
                if page_number is not None and not text.strip():
                    skeleton.issue("text_page_without_text", page_number)
                skeleton.consume_text(text, page_number, markdown=suffix in {".md", ".markdown"})
        else:
            raise DocumentUnavailable("unsupported_input_format")
    except DocumentUnavailable as error:
        skeleton.issue(str(error))
    except UnicodeError:
        skeleton.issue("input_not_utf8")
    except OSError:
        skeleton.issue("input_unreadable")
    except (ValueError, RecursionError):
        skeleton.issue("invalid_document_structure")
    if skeleton.sections and all(section["title"] is None for section in skeleton.sections):
        skeleton.issue("no_explicit_headings", blocking=False)
    return skeleton.finish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="PDF, Markdown, TXT or a supported JSON document")
    parser.add_argument("--paper-id", help="Unique case-local paper identifier, defaults to the filename stem")
    parser.add_argument("--max-pages", type=int, help="Index only the first N PDF pages and report truncation")
    parser.add_argument("--original-source", type=Path, help="Original attachment when indexing reviewed converted text")
    parser.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON here instead of stdout")
    args = parser.parse_args()
    if args.max_pages is not None and (args.max_pages < 1 or args.source.suffix.lower() != ".pdf"):
        parser.error("--max-pages requires a PDF and a positive integer")
    if args.original_source is not None and not args.original_source.is_file():
        parser.error("--original-source requires the original attachment")
    if args.paper_id is not None and not args.paper_id.strip():
        parser.error("--paper-id must be nonempty")
    write_json(args.output, extract(args.source, args.paper_id or args.source.stem,
                                    args.max_pages, args.original_source))


if __name__ == "__main__":
    main()
