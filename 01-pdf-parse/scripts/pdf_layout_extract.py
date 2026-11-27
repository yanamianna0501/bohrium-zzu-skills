#!/usr/bin/env python3
"""Extract a PDF into a page inventory with reading-order evidence."""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import importlib
import json
from math import ceil
from pathlib import Path
import re
from statistics import median
import sys
import tempfile
import time
import unicodedata

sys.dont_write_bytecode = True
from pdf_tables import find_tables


BACKENDS = ("fitz", "pdfplumber", "pypdf")
CAPTION = re.compile(r"^(?:(?:fig(?:ure)?\.?|table)\s*[A-Z]?\d+|[图表]\s*[一二三四五六七八九十\d]+)(?=\b|[：:．.\s\u4e00-\u9fff]|$)", re.I)
TABLE_CAPTION = re.compile(r"^(?:table\b|表\s*[一二三四五六七八九十\d])", re.I)
PRINTED = re.compile(r"^(?:[-–—]\s*)?(?:page\s+)?(\d{1,5}|[ivxlcdm]{1,9})(?:\s*[-–—])?$", re.I)
HEADING = re.compile(r"^((?:\d+\.)*\d+)[.)]?\s+\D")
NAMED_HEADING = re.compile(
    r"^(?:abstract|keywords|introduction|background|related work|methods?|materials and methods|"
    r"experiments?|results(?: and discussion)?|discussion|conclusions?|references|bibliography|"
    r"acknowledg(?:e)?ments?|appendix(?:\s+[A-Z])?|摘要|引言|相关工作|方法|结果|讨论|结论|参考文献|附录)\s*[.:：]?$", re.I
)
FORMULA = re.compile(r"[=≈≡∑∏∫√≤≥]|[\u2070-\u209f]")


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(data, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.write("\n")
            output.close()
            temporary.replace(path)
        finally:
            output.close()
            temporary.unlink(missing_ok=True)


def bbox(values):
    return [round(float(value), 2) for value in values]


def text_issue(text):
    visible = [char for char in text if char not in " \t\n\r"]
    if not visible:
        return None
    bad = sum(char == "\ufffd" or unicodedata.category(char) in {"Cc", "Co", "Cs", "Cn"} for char in visible)
    if bad / len(visible) >= 0.15 or len(re.findall(r"\(cid:\d+\)", text)) >= 2:
        return "suspect_font_encoding"
    return None


def make_line(box, text, spans=None):
    block = {"bbox": bbox(box) if box is not None else None, "text": text.strip(), "kind": "text"}
    if spans:
        block["spans"] = spans
        block["font_size"] = max(span["size"] for span in spans)
    return block


def fitz_lines(page, module):
    flags = module.TEXTFLAGS_DICT & ~module.TEXT_PRESERVE_IMAGES
    flags &= ~getattr(module, "TEXT_USE_CID_FOR_UNKNOWN_UNICODE", 0)
    for block in page.get_text("dict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            spans = []
            text = ""
            for span in line["spans"]:
                box = bbox(span["bbox"])
                # Keep decoded Unicode and typographic flags. Record inserted spaces separately.
                if spans and text and not text[-1].isspace() and span["text"] and not span["text"][0].isspace():
                    previous = spans[-1]["bbox"]
                    if line["dir"][0] > .99 and box[0] - previous[2] > span["size"] * .25:
                        text += " "
                text += span["text"]
                spans.append({
                    "bbox": box, "text": span["text"], "size": round(span["size"], 2),
                    "font": span["font"], "superscript": bool(span["flags"] & 1),
                })
            if text.strip():
                yield make_line(line["bbox"], text, spans)


def plumber_lines(page, origin):
    words = sorted(page.extract_words(), key=lambda word: (word["bottom"], word["x0"]))
    rows = []
    for word in words:
        if not rows or abs(word["bottom"] - rows[-1][0]["bottom"]) > 3:
            rows.append([])
        rows[-1].append(word)
    for row in rows:
        groups = []
        for word in sorted(row, key=lambda word: word["x0"]):
            gap = max(16, 2 * (word["bottom"] - word["top"]))
            if not groups or word["x0"] - groups[-1][-1]["x1"] > gap:
                groups.append([])
            groups[-1].append(word)
        for group in groups:
            yield make_line([
                group[0]["x0"] - origin[0], min(word["top"] for word in group) - origin[1],
                max(word["x1"] for word in group) - origin[0],
                max(word["bottom"] for word in group) - origin[1],
            ], " ".join(word["text"] for word in group))


def probe(path):
    """Inspect bounded raw bytes. Raw hints never establish page coverage."""
    with path.open("rb") as source:
        size = path.stat().st_size
        head = source.read(min(size, 1024 * 1024))
        source.seek(max(len(head), size - 1024 * 1024))
        tail = source.read() if size > len(head) else head[-1024:]
    header = re.search(rb"%PDF-(\d\.\d)(?:\s|$)", head[:1024])
    if not header:
        return {"status": "invalid_pdf_header", "size": size}
    sample = head + (tail if size > len(head) else b"")
    # Exclude matched stream bodies from token hints, which can also occur in stream data.
    objects = re.sub(rb"\bstream[\r\n].*?\bendstream\b", b"", sample, flags=re.S)
    counts = [
        int(match) for match in re.findall(rb"/Type\s*/Pages\b[^<>]{0,4096}?/Count\s+(\d{1,9})\b", objects)
    ]
    leaf_count = len(re.findall(rb"/Type\s*/Page\b", objects))
    return {
        "status": "header_found",
        "pdf_version": header[1].decode("ascii"),
        "size": size,
        "has_eof_marker": b"%%EOF" in tail,
        "encryption_hint": bool(re.search(rb"/Encrypt\s+(?:\d+\s+\d+\s+R\b|<<)", objects)),
        "page_count_hint": max(counts + [leaf_count]) or None,
    }


def open_backend(name, module, path):
    if name == "fitz":
        doc = module.open(path)
        return doc, len(doc), bool(doc.needs_pass)
    if name == "pdfplumber":
        doc = module.open(path)
        try:
            return doc, len(doc.pages), False
        except Exception:
            doc.close()
            raise
    doc = module.PdfReader(path)
    return doc, None if doc.is_encrypted else len(doc.pages), doc.is_encrypted


def open_documents(path, names, manifest):
    documents = {}
    for name in names:
        try:
            if name == "fitz":
                try:
                    module = importlib.import_module("pymupdf")
                except ImportError:
                    module = importlib.import_module("fitz")
            else:
                module = importlib.import_module(name)
            doc, count, encrypted = open_backend(name, module, path)
            if encrypted:
                close = getattr(doc, "close", None)
                if close is not None:
                    close()
                manifest["encrypted"] = True
                manifest["backend_log"][name] = "encrypted"
                break
            documents[name] = (doc, module, count)
            manifest["backend_log"][name] = "available"
            # Open lower-priority backends on demand unless they are needed for table fallback.
            break
        except Exception as error:
            manifest["backend_log"][name] = type(error).__name__
    return documents


def read_page(name, doc, module, number):
    label = None
    images = []
    if name == "fitz":
        page = doc[number - 1]
        rect = page.rect * page.derotation_matrix
        width, height = rect.width, rect.height
        rotation = page.rotation
        lines = list(fitz_lines(page, module))
        label = page.get_label() or None if hasattr(page, "get_label") else None
        if hasattr(page, "get_image_info"):
            images = [bbox(item["bbox"]) for item in page.get_image_info()]
        origin = (0, 0)
    elif name == "pdfplumber":
        page = doc.pages[number - 1]
        width, height, rotation = page.width, page.height, page.rotation
        origin = page.bbox[:2]
        lines = list(plumber_lines(page, origin))
        images = [bbox((item["x0"] - origin[0], item["top"] - origin[1],
                        item["x1"] - origin[0], item["bottom"] - origin[1])) for item in page.images]
    else:
        page = doc.pages[number - 1]
        width, height, rotation = float(page.cropbox.width), float(page.cropbox.height), page.rotation
        origin = (0, 0)
        lines = [make_line(None, line) for line in (page.extract_text() or "").splitlines() if line.strip()]
    for line in lines:
        if issue := text_issue(line["text"]):
            line["issue"] = issue
    return page, {
        "page": number, "width": round(width, 2), "height": round(height, 2), "rotation": rotation,
        "backend": name, "pdf_page_label": label, "printed_page": None, "blocks": lines,
        "images": images, "limits": [],
    }, origin


def overlap_ratio(inner, outer):
    x0, y0, x1, y1 = inner
    intersection = max(0, min(x1, outer[2]) - max(x0, outer[0])) * max(0, min(y1, outer[3]) - max(y0, outer[1]))
    return intersection / max(1, (x1 - x0) * (y1 - y0))


def analyze_page(number, names, documents, manifest, path):
    best = None
    failures = []
    for name in names:
        if name not in documents and name not in manifest["backend_log"]:
            documents.update(open_documents(path, (name,), manifest))
        if name not in documents:
            if manifest["encrypted"]:
                break
            continue
        doc, module, count = documents[name]
        if count != manifest["page_count"]:
            failures.append(f"{name}:page_count_disagreement")
            continue
        try:
            raw_page, page, origin = read_page(name, doc, module, number)
        except Exception as error:
            failures.append(f"{name}:{type(error).__name__}")
            continue
        readable = sum(len(line["text"]) for line in page["blocks"] if "issue" not in line)
        if best is None or (readable > best[0] and (name != "pypdf" or not best[0])):
            best = (readable, page, raw_page, origin)
        if readable and not any("issue" in line for line in page["blocks"]):
            break
        if page["images"] and not page["blocks"]:
            # A raster-only page already has a usable classification and region geometry.
            break
    if best is None:
        return {
            "page": number, "status": "unreadable", "reason": "page_extraction_failed",
            "limits": failures, "blocks": [], "images": [], "printed_page": None,
            "pdf_page_label": None,
        }
    readable, page, raw_page, origin = best
    name = page["backend"]
    tables = []
    if readable and name != "pypdf":
        try:
            tables = list(find_tables(raw_page, origin, text_issue))
        except Exception as error:
            failures.append(f"{name}:tables:{type(error).__name__}")
            if name == "fitz" and "pdfplumber" in names:
                try:
                    if "pdfplumber" not in documents and "pdfplumber" not in manifest["backend_log"]:
                        documents.update(open_documents(path, ("pdfplumber",), manifest))
                    alternate, _, count = documents["pdfplumber"]
                    alternate_page = alternate.pages[number - 1]
                    if (count != manifest["page_count"] or page["rotation"]
                            or any(abs(value) > 1 for value in alternate_page.bbox[:2])
                            or abs(alternate_page.width - page["width"]) > 1
                            or abs(alternate_page.height - page["height"]) > 1):
                        raise ValueError("incompatible page coordinates")
                    tables = list(find_tables(alternate_page, alternate_page.bbox[:2], text_issue))
                except Exception as fallback_error:
                    failures.append(f"pdfplumber:tables:{type(fallback_error).__name__}")
                else:
                    failures.pop()
    page["limits"].extend(failures)
    if page["backend"] == "pypdf":
        page["limits"].extend(["coordinates_unavailable", "tables_unavailable", "reading_order_unverified"])
    for table in tables:
        if table["uncertain_cells"]:
            page["limits"].append("table_boundaries_or_cells_uncertain")
        page["blocks"] = [
            block for block in page["blocks"]
            if ("issue" in block or overlap_ratio(block["bbox"], table["bbox"]) < .9
                or not table_covers_line(table, block["text"]))
        ]
        page["blocks"].append({"kind": "table", "bbox": table["bbox"], "table": table})
    return page


def table_covers_line(table, text):
    normalized = " ".join(text.split())
    for row in table["rows"]:
        cells = [" ".join(value.split()) for value in row if value]
        cell_lines = {" ".join(line.split()) for value in row if value for line in value.splitlines()}
        if normalized in cell_lines or normalized in cells or normalized == " ".join(cells):
            return True
    return False


def edge(block, page):
    if block["bbox"] is None or block["kind"] != "text" or block.get("issue"):
        return None
    if CAPTION.match(block["text"]):
        return None
    height = page["height"]
    _, top, _, bottom = block["bbox"]
    if bottom <= height * .09:
        return "top"
    if top >= height * .91:
        return "bottom"
    return None


def marginal_key(block, page):
    side = edge(block, page)
    if side is None or page["width"] <= 0 or page["height"] <= 0:
        return None
    # Require repeated literal wording, similar baseline, and the same horizontal zone.
    x0, y0, x1, y1 = block["bbox"]
    center = (x0 + x1) / 2 / page["width"]
    return side, " ".join(block["text"].split()).casefold(), round((y0 + y1) / page["height"] * 50), round(center * 4)


def printed_candidates(pages):
    candidates = {}
    for page in pages:
        matches = [(block, match[1]) for block in page["blocks"]
                   if edge(block, page) == "bottom" and (match := PRINTED.fullmatch(block["text"]))]
        if len(matches) == 1:
            candidates[page["page"]] = matches[0]
    return candidates


def printed_value(label):
    if label.isdecimal():
        return "decimal", int(label)
    digits = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    values = [digits[letter] for letter in label.lower()]
    number = sum(-value if value < following else value
                 for value, following in zip(values, values[1:] + [0]))
    return "roman", number


def confirmed_printed_pages(pages):
    candidates = printed_candidates(pages)
    offsets = Counter()
    for number, (_, label) in candidates.items():
        family, value = printed_value(label)
        offsets[family, value - number] += 1
    result = {}
    for page in pages:
        number = page["page"]
        if number not in candidates:
            continue
        block, label = candidates[number]
        family, value = printed_value(label)
        if offsets[family, value - number] >= 2 or page["pdf_page_label"] == label:
            result[number] = (block, label)
        else:
            page["printed_page_candidate"] = {"text": label, "bbox": block["bbox"]}
    return result


def gutters(blocks, width):
    """Find gutters supported by parallel text on both sides, independent of stream order."""
    text = [block["bbox"] for block in blocks if block["kind"] == "text"
            and block["bbox"][2] - block["bbox"][0] >= width * .055
            and not block.get("issue") and not CAPTION.match(block["text"])]
    starts = sorted(box[0] for box in text)
    clusters = []
    for x in starts:
        if not clusters or x - clusters[-1][0] > width * .027:
            clusters.append([])
        clusters[-1].append(x)
    cuts = []
    for cluster in clusters:
        if len(cluster) < 2:
            continue
        right_start = median(cluster)
        if right_start < width * .20 or (cuts and right_start - cuts[-1] < width * .16):
            continue
        right = [box for box in text if abs(box[0] - right_start) <= width * .027]
        left = [box for box in text if box[2] <= right_start - width * .018
                and right_start - width * .48 <= box[0] < right_start - width * .12
                and (not cuts or box[0] >= cuts[-1] - width * .01)]
        if len(left) < 2:
            continue
        y0 = max(min(box[1] for box in left), min(box[1] for box in right))
        y1 = min(max(box[3] for box in left), max(box[3] for box in right))
        if y1 - y0 >= median(box[3] - box[1] for box in left + right) * .85:
            # Reject indented prose that alternates positions without concurrent baselines.
            near_left = sum(box[1] <= y1 and box[3] >= y0 for box in left)
            near_right = sum(box[1] <= y1 and box[3] >= y0 for box in right)
            if min(near_left, near_right) >= 2:
                cuts.append(round(right_start - width * .01, 2))
    return cuts


def reading_order(blocks, width):
    if not blocks or any(block["bbox"] is None for block in blocks):
        return blocks, []
    cuts = gutters(blocks, width)
    ordered = []
    band = []
    spanning = set()
    for block in blocks:
        x0, _, x1, _ = block["bbox"]
        if any(x0 < cut - width * .007 and x1 > cut + width * .007 for cut in cuts):
            spanning.add(block["block_id"])
    for block in blocks:
        if block["kind"] != "text" or not TABLE_CAPTION.match(block["text"]):
            continue
        x0, top, x1, bottom = block["bbox"]
        for table in blocks:
            if table["kind"] == "table" and table["block_id"] in spanning:
                tx0, ttop, tx1, tbottom = table["bbox"]
                gap = max(ttop - bottom, top - tbottom)
                aligned = min(x1, tx1) - max(x0, tx0) >= .65 * (x1 - x0)
                if 0 <= gap <= 48 and aligned:
                    spanning.add(block["block_id"])
                    break

    def flush():
        band.sort(key=lambda block: (block["column"], block["bbox"][1], block["bbox"][0]))
        ordered.extend(band)
        band.clear()

    for block in sorted(blocks, key=lambda block: (block["bbox"][1], block["bbox"][0])):
        x0 = block["bbox"][0]
        if block["block_id"] in spanning:
            block["column"] = "spanning"
            flush()
            ordered.append(block)
        else:
            block["column"] = 1 + sum(x0 >= cut - width * .007 for cut in cuts)
            band.append(block)
    flush()
    return ordered, cuts


def classify(block, page, body_size):
    if block["kind"] != "text":
        return
    text = block["text"]
    if CAPTION.match(text):
        block["kind"] = "caption"
    elif NAMED_HEADING.fullmatch(text):
        block.update(kind="heading", heading_level_hint=1)
    elif (match := HEADING.match(text)) and len(text) <= 105 and (
        block.get("font_size", 0) >= body_size * 1.08
        or any(re.search(r"bold|black", span["font"], re.I) for span in block.get("spans", []))
    ):
        block.update(kind="heading", heading_level_hint=match[1].count(".") + 1)
    elif (block.get("bbox") and block["bbox"][1] > page["height"] * .78
          and block.get("font_size", body_size) < body_size * .85):
        block["kind"] = "footnote_candidate"
    elif FORMULA.search(text) or any(span["superscript"] for span in block.get("spans", [])):
        block["formula_or_script_candidate"] = True


def finish_pages(pages, provisional=False):
    frequencies = Counter(key for page in pages for key in {
        marginal_key(block, page) for block in page["blocks"]
    } if key is not None)
    threshold = max(2, ceil(len(pages) * .5))
    printed = confirmed_printed_pages(pages)
    section = None
    for page in pages:
        source = page["blocks"]
        page["removed_marginalia"] = []
        page["unreadable_regions"] = []
        page["printed_page_differs"] = None
        body = []
        number = page["page"]
        printed_block, label = printed.get(number, (None, None))
        if label is not None:
            page["printed_page"] = label
            page["printed_page_differs"] = label != str(number)
        for index, block in enumerate(source, start=1):
            block["block_id"] = f"p{number}_b{index}"
            if block is printed_block:
                block["marginalia_reason"] = "printed_page_label"
            elif (not provisional and frequencies[marginal_key(block, page)] >= threshold):
                block["marginalia_reason"] = "repeated_margin_text"
            if "marginalia_reason" in block:
                page["removed_marginalia"].append(block)
            elif "issue" in block:
                page["unreadable_regions"].append({
                    "bbox": block["bbox"], "reason": block["issue"],
                    "block_id": block["block_id"], "raw_text": block["text"],
                })
            else:
                body.append(block)
        for offset, image_box in enumerate(page["images"], start=len(source) + 1):
            page["unreadable_regions"].append({
                "bbox": image_box, "reason": "image_pixels_not_transcribed",
                "block_id": f"p{number}_b{offset}",
            })
        page["blocks"], page["column_gutters"] = reading_order(body, page.get("width", 0))
        sizes = [block["font_size"] for block in body if "font_size" in block]
        body_size = median(sizes) if sizes else 1
        for block in page["blocks"]:
            classify(block, page, body_size)
            if block["kind"] == "heading":
                section = "references" if re.fullmatch(
                    r"references|bibliography|参考文献", block["text"].strip(" .:："), re.I
                ) else None
            elif section == "references" and block["kind"] == "text":
                block["kind"] = "reference_text"
        if not body:
            if "reason" not in page:
                if any("issue" in block for block in source):
                    page["reason"] = "suspect_font_encoding"
                elif page["images"]:
                    page["reason"] = "zero_text_layer_image_page"
                else:
                    page["reason"] = "no_readable_text_detected"
            page["status"] = "unreadable"
        else:
            if any(region["reason"] == "suspect_font_encoding" for region in page["unreadable_regions"]):
                page["limits"].append("suspect_font_encoding")
            if page["images"]:
                page["limits"].append("image_pixels_not_transcribed")
            page["status"] = "partial" if page["limits"] else "readable"
        page["column_count"] = len(page["column_gutters"]) + 1 if body and body[0]["bbox"] else None


def extract(path, source_id, requested, seconds, checkpoint):
    end = time.monotonic() + seconds
    manifest = {
        "source_id": source_id, "file_name": path.name, "page_count": None, "encrypted": False,
        "backend_log": {}, "pages": [], "status": "indeterminate", "reason": "extraction_started",
    }
    try:
        details = probe(path)
    except OSError as error:
        manifest["reason"] = type(error).__name__
        return manifest
    manifest["probe"] = details
    if details["status"] != "header_found":
        manifest["reason"] = details["status"]
        return manifest
    documents = open_documents(path, requested, manifest)
    try:
        if not documents:
            manifest["encrypted"] |= details["encryption_hint"]
            manifest["reason"] = "encrypted_pdf" if manifest["encrypted"] else "no_usable_pdf_backend"
            return manifest
        backend, (_, _, manifest["page_count"]) = next(iter(documents.items()))
        manifest["backend"] = backend
        repaired = backend == "fitz" and getattr(documents[backend][0], "is_repaired", False)
        if repaired:
            manifest["limits"] = ["backend_repaired_pdf"]
        if not manifest["page_count"]:
            manifest["reason"] = "empty_page_tree"
            return manifest
        manifest["reason"] = "extraction_in_progress"
        checkpoint(manifest)
        last_checkpoint = time.monotonic()
        for number in range(1, manifest["page_count"] + 1):
            if time.monotonic() >= end:
                break
            page = analyze_page(number, requested, documents, manifest, path)
            manifest["pages"].append(page)
            if time.monotonic() - last_checkpoint > 12:
                # Checkpoints use the same IDs while preserving all unconfirmed margins.
                intermediate = deepcopy(manifest)
                finish_pages(intermediate["pages"], provisional=True)
                intermediate["unprocessed_page_range"] = [number + 1, manifest["page_count"]] if (
                    number < manifest["page_count"]) else None
                intermediate["status"] = "partial" if any(
                    item["blocks"] for item in intermediate["pages"]) else "indeterminate"
                checkpoint(intermediate)
                last_checkpoint = time.monotonic()
        finish_pages(manifest["pages"])
        covered = sum(bool(page["blocks"]) for page in manifest["pages"])
        if manifest["encrypted"]:
            manifest["pages"] = []
            manifest["page_count"] = None
            manifest["reason"] = "encrypted_pdf"
        elif not covered:
            manifest["reason"] = "no_readable_pages"
        elif (repaired or len(manifest["pages"]) != manifest["page_count"]
              or any(page["status"] != "readable" for page in manifest["pages"])):
            manifest.update(status="partial", reason="page_or_region_limits")
        else:
            manifest.update(status="success", reason="all_pages_readable")
        if len(manifest["pages"]) < (manifest["page_count"] or 0):
            manifest["unprocessed_page_range"] = [len(manifest["pages"]) + 1, manifest["page_count"]]
            manifest["reason"] = "time_budget_exhausted"
        return manifest
    finally:
        for doc, _, _ in documents.values():
            close = getattr(doc, "close", None)
            if close is not None:
                close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--source-id", help="Stable alias for this PDF in multi-document results.")
    parser.add_argument("--backend", choices=("auto", *BACKENDS, "stdlib"), default="auto")
    parser.add_argument("--seconds", type=int, default=240, help="Stop starting pages after this budget.")
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("--seconds must be positive")
    names = {"auto": BACKENDS, "stdlib": ()}.get(args.backend, (args.backend,))
    checkpoint = lambda manifest: write_json(args.out, manifest)
    manifest = extract(args.pdf, args.source_id or args.pdf.name, names, args.seconds, checkpoint)
    checkpoint(manifest)
    print(json.dumps({key: manifest[key] for key in ("source_id", "status", "reason", "page_count")}))


if __name__ == "__main__":
    main()
