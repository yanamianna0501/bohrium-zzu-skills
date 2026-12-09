"""Page-indexed PDF and text inventory, with explicitly selected PDF figure extraction."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import tempfile

from paper_ppt_common import executable, input_file, optional, run_tool

LABELS = {
    "figures": re.compile(r"(?<![A-Za-z0-9])(?:Fig\.?|Figure|图)\s*([A-Za-z]?\d+(?:[.\-]\d+)*[A-Za-z]?)(?![A-Za-z0-9])", re.I),
    "tables": re.compile(r"(?<![A-Za-z0-9])(?:Table|Tbl\.?|表)\s*([A-Za-z]?\d+(?:[.\-]\d+)*[A-Za-z]?)(?![A-Za-z0-9])", re.I),
    "equations": re.compile(r"(?<![A-Za-z0-9])(?:Eq\.?|Equation|公式)\s*[（(]?([A-Za-z]?\d+(?:[.\-]\d+)*[A-Za-z]?)(?![A-Za-z0-9])", re.I),
}
PREFIX = {"figures": "Fig.", "tables": "Table", "equations": "Eq."}


def labels(text):
    """Detect numbered references and likely unlabelled equation/table lines."""
    result = {kind: list(dict.fromkeys(f"{PREFIX[kind]} {n}" for n in pattern.findall(text)))
              for kind, pattern in LABELS.items()}
    for line in text.splitlines():
        line = line.strip()
        if re.search(r"(?:[=≈≠≤≥∑∫√]|\\(?:begin\{equation|frac))", line):
            number = re.search(r"\((\d+(?:[.\-]\d+)*)\)\s*$", line)
            if number:
                result["equations"].append(f"Eq. {number[1]}")
            elif (re.search(r"\w\s*[=≈≠≤≥]\s*[\w(]", line) and len(line) < 120
                  or re.search(r"[∑∫√]|\\(?:begin\{equation|frac)", line)):
                result["equations"].append(line)
        if (line.count("|") >= 2 or (len(re.split(r"\s{2,}|\t", line)) >= 3 and re.search(r"\d", line))):
            result["tables"].append(line)
    return {kind: list(dict.fromkeys(values)) for kind, values in result.items()}


def is_label(value, kind):
    pattern = LABELS[kind]
    return bool(pattern.fullmatch(value.strip().strip("()")))


def pdf_text(path, prefer_layout=False):
    """Return physical pages, including blank pages, and the successful backend."""
    readers = []
    if optional("pypdf"):
        def read_pypdf():
            reader = optional("pypdf").PdfReader(path)
            if reader.is_encrypted and not reader.decrypt(""):
                raise ValueError("encrypted PDF requires a password")
            return [page.extract_text() or "" for page in reader.pages]
        readers.append(("pypdf", read_pypdf))
    if executable("pdftotext"):
        def read_poppler():
            text = run_tool("pdftotext", "-layout", str(path.resolve()), "-")
            return text.removesuffix("\f").split("\f") if text else []
        readers.insert(0 if prefer_layout else len(readers), ("pdftotext", read_poppler))
    failures = []
    empty = ([], None)
    for backend, read in readers:
        try:
            pages = read()
            if any(page.strip() for page in pages):
                return pages, backend, []
            if pages:
                empty = (pages, backend)
            failures.append(f"{backend}: no text layer")
        except Exception as exc:
            failures.append(f"{backend}: {exc}")
    return empty[0], empty[1], failures or ["PDF text extraction requires pypdf or pdftotext"]


def pdf_page_images(path, page, directory):
    """Extract the selected physical page's images, in backend image order."""
    directory.mkdir(parents=True, exist_ok=True)
    errors = []
    pypdf = optional("pypdf")
    pillow = optional("PIL.Image")
    if pypdf and pillow:
        try:
            images = pypdf.PdfReader(path).pages[page - 1].images
            paths = []
            for index, image in enumerate(images, 1):
                target = directory / f"image-{index:03d}.png"
                image.image.save(target, format="PNG")
                paths.append(target)
            if paths:
                return paths, "pypdf", []
        except Exception as exc:
            errors.append(f"pypdf: {exc}")
    if executable("pdfimages"):
        try:
            args = ["-f", str(page), "-l", str(page)]
            listing = run_tool("pdfimages", *args, "-list", str(path.resolve()))
            image_rows = [line.split() for line in listing.splitlines() if re.match(r"^\s*\d+", line)]
            run_tool("pdfimages", *args, "-png", str(path.resolve()), str(directory / "poppler"))
            extracted = sorted(directory.glob("poppler-*.png"), key=lambda file: int(file.stem.rsplit("-", 1)[1]))
            if len(image_rows) != len(extracted):
                raise ValueError("pdfimages listing and extraction count differ")
            paths = [item for row, item in zip(image_rows, extracted) if row[2] in {"image", "stencil"}]
            if paths:
                return paths, "pdfimages", []
        except (OSError, ValueError) as exc:
            errors.append(f"pdfimages: {exc}")
    if not (pypdf and pillow) and not executable("pdfimages"):
        errors.append("Embedded image extraction requires pypdf with Pillow or pdfimages")
    return [], None, errors


def crop_pdf_page(path, page, crop, target):
    """Render a verified top-left PDF-point box on the rotated physical page."""
    from paper_ppt_common import number, png_size

    if not (isinstance(crop, list) and len(crop) == 4 and all(number(n) for n in crop)):
        raise ValueError("crop must be [left, top, width, height] in PDF points")
    x, y, width, height = crop
    if min(x, y) < 0 or min(width, height) < 1:
        raise ValueError("crop needs non-negative offsets and positive dimensions")
    if executable("pdfinfo"):
        info = run_tool("pdfinfo", "-f", str(page), "-l", str(page), "-box", str(path.resolve()))
        size = re.search(r"^Page\s+(?:\d+\s+)?size:\s+([\d.]+) x ([\d.]+)", info, re.M)
        rotation = re.search(r"^Page\s+(?:\d+\s+)?rot:\s+(\d+)", info, re.M)
        if not size:
            raise ValueError("pdfinfo could not determine the requested page size")
        page_w, page_h = map(float, size.groups())
        if rotation and int(rotation[1]) % 180:
            page_w, page_h = page_h, page_w
    elif pypdf := optional("pypdf"):
        pdf_page = pypdf.PdfReader(path).pages[page - 1]
        page_w, page_h = float(pdf_page.mediabox.width), float(pdf_page.mediabox.height)
        if pdf_page.rotation % 180:
            page_w, page_h = page_h, page_w
    else:
        raise ValueError("PDF crop bounds require pdfinfo or pypdf")
    if x + width > page_w + 0.01 or y + height > page_h + 0.01:
        raise ValueError("crop extends beyond the selected PDF page")
    target.parent.mkdir(parents=True, exist_ok=True)
    run_tool("pdftoppm", "-f", str(page), "-l", str(page), "-r", "144",
             "-x", str(round(2 * x)), "-y", str(round(2 * y)),
             "-W", str(round(2 * width)), "-H", str(round(2 * height)),
             "-png", "-singlefile", str(path.resolve()), str(target.with_suffix("")))
    actual = png_size(target)
    if not actual or any(abs(v - round(2 * n)) > 1 for v, n in zip(actual, (width, height))):
        raise ValueError("pdftoppm did not produce the requested crop")
    return target


def resolve_pdf_figure(input_dir, spec, directory):
    if not isinstance(spec, dict):
        raise ValueError("pdf_figure must be an object")
    path = input_file(input_dir, spec.get("source_file"))
    page = spec.get("page")
    if path is None or path.suffix.lower() != ".pdf" or type(page) is not int or page < 1:
        raise ValueError("pdf_figure requires an existing PDF source_file and a 1-based page")
    index = spec.get("image_index")
    errors = []
    if index is not None:
        if type(index) is not int or index < 1:
            raise ValueError("image_index must be a positive integer")
        paths, backend, errors = pdf_page_images(path, page, directory)
        if index <= len(paths):
            return paths[index - 1], backend
        errors.append(f"PDF page {page} has no extractable image {index}")
    if "crop" in spec:
        return crop_pdf_page(path, page, spec["crop"], directory / "crop.png"), "pdftoppm_crop"
    raise ValueError(", ".join(errors) or "pdf_figure requires image_index or an explicit crop")


def extract_paper_inventory(input_dir: Path, media_dir: Path | None = None) -> tuple[dict, dict]:
    """Keep source-level and page-level text and candidate scientific identifiers."""
    corpus = {}
    inv = {key: [] for key in (*LABELS, "headings", "images", "templates", "source_issues")}
    inv["sources"] = {}
    for path in sorted(input_dir.rglob("*")):
        rel = path.relative_to(input_dir).as_posix()
        if rel in {"case.json", "task.md", "slide_plan.json", "result.json"} or input_file(input_dir, rel) is None:
            continue
        ext = path.suffix.lower()
        if ext in {".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".bmp"}:
            inv["images"].append(rel)
            continue
        if ext in {".pptx", ".potx"}:
            inv["templates"].append(rel)
            continue
        if ext == ".pdf":
            pages, backend, errors = pdf_text(path, prefer_layout=True)
        elif ext in {".md", ".txt", ".json", ".csv", ".tsv", ".tex"}:
            try:
                pages, backend, errors = [path.read_text(encoding="utf-8-sig")], "text", []
            except (OSError, UnicodeError) as exc:
                pages, backend, errors = [], None, [str(exc)]
        else:
            continue
        if errors:
            inv["source_issues"].append({"code": "source_text_unavailable", "source_file": rel, "details": errors})
        if ext == ".pdf" and pages and not errors:
            blanks = [i for i, content in enumerate(pages, 1) if not content.strip()]
            if blanks:
                inv["source_issues"].append({"code": "pdf_pages_without_text", "source_file": rel, "pages": blanks})
        records = []
        for i, page in enumerate(pages, 1):
            record = {"page": i if ext == ".pdf" else None, "text": page, **labels(page)}
            if media_dir is not None and ext == ".pdf":
                with tempfile.TemporaryDirectory(prefix="paper-pdf-images-") as tmp:
                    paths, engine, image_errors = pdf_page_images(path, i, Path(tmp))
                    record["embedded_images"] = []
                    for j, image in enumerate(paths, 1):
                        destination = media_dir / rel / f"page-{i:03d}-image-{j:03d}.png"
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(image, destination)
                        record["embedded_images"].append({"image_index": j, "backend": engine, "path": str(destination)})
                    if image_errors:
                        record["image_diagnostics"] = image_errors
            records.append(record)
            for kind in LABELS:
                inv[kind].extend(value for value in record[kind] if is_label(value, kind))
            for line in page.splitlines():
                if line.lstrip().startswith("#"):
                    inv["headings"].append({"source": rel, "heading": line.lstrip("# ").strip()})
        corpus[rel] = "\n".join(pages)
        inv["sources"][rel] = {"format": ext.removeprefix("."), "text_backend": backend, "pages": records}
    for kind in LABELS:
        inv[kind] = list(dict.fromkeys(inv[kind]))
    if not corpus:
        inv["source_issues"].append({"code": "no_paper_sources", "message": "No supported paper material was found."})
    return corpus, inv
