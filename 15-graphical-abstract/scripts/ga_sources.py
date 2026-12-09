"""Resolve evidence in one named input file and, when supplied, one locator."""

import csv
from decimal import Decimal, InvalidOperation
import io
import re
import shutil
import subprocess
import unicodedata
from pathlib import Path

from ga_common import confined_file, norm_space, sha256


NUMBER = r"[+\-−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+\-−]?\d+)?|[+\-−]?\.\d+(?:[eE][+\-−]?\d+)?"
QUANTITY = re.compile(rf"(?<![\w.−+\-])(?:{NUMBER})(?![\d.,][\d]|[eE][+\-−]?\d)")
TEXT_TYPES = {".md", ".txt", ".json", ".csv", ".tsv", ".yaml", ".yml", ".svg", ".xml", ".tex", ".html"}


def source_pages(path: Path) -> list[str]:
    if path.suffix.casefold() in TEXT_TYPES:
        return [path.read_text(encoding="utf-8")]
    if path.suffix.casefold() != ".pdf":
        raise ValueError(f"Unsupported evidence source suffix: {path.suffix}")
    pages = []
    try:
        from pypdf import PdfReader

        pages = [page.extract_text() or "" for page in PdfReader(path).pages]
    except Exception:
        # Poppler also handles files with font encodings pypdf cannot decode.
        pass
    if all(page.strip() for page in pages) and pages:
        return pages
    if tool := shutil.which("pdftotext"):
        run = subprocess.run([tool, "-layout", str(path), "-"], capture_output=True, timeout=20)
        if run.returncode == 0:
            extracted = run.stdout.decode("utf-8", errors="replace").split("\f")
            if extracted and not extracted[-1].strip():
                extracted.pop()
            if any(page.strip() for page in extracted):
                return extracted
    if pages:
        return pages
    raise ValueError("PDF text extraction failed or unavailable")


def evidence_scope(rec: dict, input_dir: Path, cache: dict) -> list[str]:
    name = rec.get("source_file")
    ref = rec.get("source_ref")
    # Legacy source_ref is accepted only if it is literally the input path.
    if name is None:
        name = ref
    path = confined_file(input_dir, name)
    if path is None:
        raise ValueError("source_file must name an existing input file by relative path")
    if path not in cache:
        try:
            cache[path] = source_pages(path)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            cache[path] = str(exc)
    pages = cache[path]
    if isinstance(pages, str):
        raise ValueError(pages)
    page = rec.get("page")
    if page is None and isinstance(ref, str) and ref != name:
        match = re.fullmatch(r"(?:.*?#)?(?:page[ =:]|p\.\s*)(\d+)", ref.strip(), re.I)
        if match:
            page = int(match[1])
    if page is not None:
        if type(page) is not int or not 1 <= page <= len(pages):
            raise ValueError("page must be a valid 1-based page number")
        pages = [pages[page - 1]]
    lines = rec.get("lines")
    if lines is not None:
        if len(pages) != 1 or not isinstance(lines, list) or len(lines) != 2:
            raise ValueError("lines must be [start, end] in one text file or PDF page")
        first, last = lines
        rows = pages[0].splitlines()
        if type(first) is not int or type(last) is not int or not 1 <= first <= last <= len(rows):
            raise ValueError("lines is outside the selected source")
        pages = ["\n".join(rows[first - 1:last])]
    texts = [norm_space(page) for page in pages if page.strip()]
    if not texts:
        raise ValueError("Selected source or page has no text layer")
    return texts


def decimal_value(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("Expected finite numeric value")
    text = unicodedata.normalize("NFKC", str(value)).strip().replace("−", "-")
    if not re.fullmatch(NUMBER, text):
        raise ValueError("Expected finite numeric value")
    try:
        number = Decimal(text.replace(",", ""))
    except InvalidOperation as exc:
        raise ValueError("Expected finite numeric value") from exc
    if not number.is_finite():
        raise ValueError("Expected finite numeric value")
    return number


def metric_in_quote(value: object, unit: str, quote: str) -> bool:
    number = decimal_value(value)
    quote = norm_space(quote).replace("−", "-")
    unit = norm_space(unit).replace("−", "-")
    for match in QUANTITY.finditer(quote):
        if decimal_value(match[0]) != number:
            continue
        tail = quote[match.end():].lstrip()
        if unit in {"dimensionless", "unitless", "1"}:
            if not tail or re.match(r"(?:[,;|)\]]|\.$|\(?(?:dimensionless|unitless)\b)", tail, re.I):
                return True
        elif re.match(re.escape(unit) + r"(?![\w/%‰^·*−-])", tail):
            return True
    return False


def anchored_quote(quote: str, text: str) -> bool:
    quote = norm_space(quote)
    if not quote:
        return False
    start = r"(?<![A-Za-z0-9_.+,−-])" if re.match(r"[+−.-]?\d", quote) else (
        r"(?<![A-Za-z0-9_])" if re.match(r"[A-Za-z_]", quote) else ""
    )
    end = r"(?![\w/%‰^·*−-])" if re.search(r"[A-Za-z0-9%‰]$", quote) else ""
    return re.search(start + re.escape(quote) + end, text) is not None


def table_metric_in_quote(rec, texts, quote):
    name = rec.get("source_file", rec.get("source_ref", ""))
    suffix = Path(name).suffix.lower()
    column, unit_column = rec["table_column"], rec.get("unit_column")
    if suffix not in {".csv", ".tsv"} or not isinstance(column, str):
        return False
    sep = "," if suffix == ".csv" else "\t"
    # Preserve row and column boundaries during table lookup. The normalized
    # source range was already used to bind the literal quote.
    table = texts[0]
    rows = csv.reader(io.StringIO(table), delimiter=sep, strict=True)
    headers = next(rows, [])
    if headers.count(column) != 1:
        return False
    col_index = headers.index(column)
    unit = norm_space(rec["unit"])
    if unit_column:
        if headers.count(unit_column) != 1:
            return False
        unit_index = headers.index(unit_column)
    elif not (column == unit or column.endswith(f"({unit})") or column.endswith(f"[{unit}]")):
        return False
    lines = table.splitlines()
    previous = rows.line_num
    for row in rows:
        row_text = "\n".join(lines[previous:rows.line_num])
        previous = rows.line_num
        if len(row) != len(headers) or norm_space(quote) != norm_space(row_text):
            continue
        if unit_column and norm_space(row[unit_index]) != unit:
            continue
        try:
            if decimal_value(row[col_index]) == decimal_value(rec["value"]):
                return True
        except ValueError:
            continue
    return False


def evidence_issues(records: list, input_dir: Path) -> list[dict]:
    issues = []
    cache: dict = {}
    if not records:
        return [{"code": "missing_provenance"}]
    for rec in records:
        if not isinstance(rec, dict):
            issues.append({"code": "invalid_provenance_record"})
            continue
        info = {key: rec[key] for key in ("element_id", "source_file", "source_ref", "page", "label") if key in rec}
        quote = rec.get("quote")
        if not isinstance(quote, str) or not norm_space(quote):
            issues.append({"code": "unanchored_provenance", **info})
            continue
        try:
            texts = evidence_scope(rec, input_dir, cache)
        except ValueError as exc:
            issues.append({"code": "source_unavailable", "message": str(exc), **info})
            continue
        if not any(anchored_quote(quote, text) for text in texts):
            issues.append({"code": "quote_not_in_source", "quote": quote, **info})
            continue
        if "value" in rec:
            unit = rec.get("unit")
            try:
                traced = isinstance(unit, str) and bool(unit.strip()) and metric_in_quote(rec["value"], unit, quote)
                if "table_column" in rec:
                    path = confined_file(input_dir, rec.get("source_file", rec.get("source_ref")))
                    traced = (isinstance(unit, str) and path is not None and isinstance(cache.get(path), list)
                              and table_metric_in_quote(rec, cache[path], quote))
            except (ValueError, csv.Error):
                traced = False
            if not traced:
                issues.append({"code": "untraced_metric_value", "value": rec["value"], "unit": unit, **info})
        if (condition_quote := rec.get("condition_quote")) is not None and (
            not isinstance(condition_quote, str) or not norm_space(condition_quote)
            or not any(anchored_quote(condition_quote, text) for text in texts)
        ):
            issues.append({"code": "condition_quote_not_in_source", **info})
        if rec.get("condition_origin") == "metric":
            separate = rec.get("condition_evidence")
            if isinstance(separate, dict):
                issues.extend(evidence_issues([{**separate, "element_id": rec.get("element_id")}], input_dir))
            elif condition_quote is None and not anchored_quote(rec["condition"], norm_space(quote)):
                issues.append({"code": "unanchored_metric_condition", **info})
    return issues


def source_versions(records, input_dir):
    versions = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        if isinstance(rec.get("condition_evidence"), dict):
            versions.update(source_versions([rec["condition_evidence"]], input_dir))
        name = rec.get("source_file", rec.get("source_ref"))
        if isinstance(name, str) and name not in versions:
            if path := confined_file(input_dir, name):
                try:
                    versions[name] = sha256(path.read_bytes())
                except OSError:
                    continue
    return versions
