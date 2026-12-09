"""Real presentation export and independent PDF/PNG verification."""

from __future__ import annotations

from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile

from talk_common import optional_module, scoped_path


def renderers():
    return shutil.which("soffice") or shutil.which("libreoffice"), shutil.which("pdftoppm")


def rasterize(pdf: Path, prefix: Path) -> list[Path]:
    tool = shutil.which("pdftoppm")
    if not tool:
        raise ValueError("pdftoppm is required for PNG previews")
    subprocess.run([tool, "-png", "-r", "150", str(pdf.resolve()), str(prefix.resolve())],
                   capture_output=True, timeout=100, check=True)
    indexed = {}
    for path in prefix.parent.glob(prefix.name + "-*.png"):
        suffix = path.stem.removeprefix(prefix.name + "-")
        if suffix.isdecimal():
            indexed[int(suffix)] = path
    if not indexed or sorted(indexed) != list(range(1, len(indexed) + 1)):
        raise ValueError("PNG rasterization returned no pages or nonconsecutive pages")
    return [indexed[i] for i in sorted(indexed)]


def render_pptx(deck: Path, output: Path) -> dict:
    report = {"pdf": None, "pngs": [], "errors": [], "renderer": None}
    soffice, _ = renderers()
    if not soffice:
        report["errors"].append("LibreOffice (soffice) is required to export the deck")
        return report
    try:
        output.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".render-", dir=output) as directory:
            work = Path(directory).resolve()
            profile = (work / "profile").as_uri()
            result = subprocess.run([soffice, f"-env:UserInstallation={profile}", "--headless",
                                     "--convert-to", "pdf:impress_pdf_Export", "--outdir", str(work),
                                     str(deck.resolve())], capture_output=True, timeout=120, check=True)
            pdf = work / f"{deck.stem}.pdf"
            if not pdf.is_file():
                raise ValueError(f"soffice did not create a PDF: {result.stderr.decode(errors='replace').strip()}")
            with pdf.open("rb") as stream:
                if stream.read(5) != b"%PDF-":
                    raise ValueError("soffice returned an invalid PDF")
            pdf_output = output / pdf.name
            os.replace(pdf, pdf_output)
            report["pdf"] = str(pdf_output)
            try:
                pngs = rasterize(pdf_output, work / f"{deck.stem}_slide")
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                report["errors"].append(f"pdftoppm export failed: {exc}")
                return report
            for png in pngs:
                destination = output / png.name
                os.replace(png, destination)
                report["pngs"].append(str(destination))
            for path in output.glob(f"{deck.stem}_slide-*.png"):
                if re.fullmatch(r".+-\d+\.png", path.name) and str(path) not in report["pngs"]:
                    path.unlink()
            report["renderer"] = "LibreOffice Impress + Poppler pdftoppm (150 dpi)"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        report["errors"].append(f"Office export failed: {exc}")
    return report


def audit_previews(deck: Path, root: Path, exports: dict, slide_count: int) -> tuple[list, list]:
    issues, unavailable = [], []
    try:
        if scoped_path(root, exports.get("pptx"), absolute=True) != deck.resolve():
            issues.append({"code": "pptx_export_mismatch"})
    except ValueError:
        issues.append({"code": "pptx_export_mismatch"})

    try:
        pdf = scoped_path(root, exports.get("pdf"), absolute=True)
        with pdf.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise ValueError("Missing PDF header")
    except (OSError, ValueError) as exc:
        issues.append({"code": "invalid_pdf_export" if exports.get("pdf") else "missing_pdf_export",
                       "message": str(exc)})
        pdf = None

    pngs = []
    png_names = exports.get("pngs", [])
    if not isinstance(png_names, list) or len(png_names) != slide_count:
        issues.append({"code": "png_count_mismatch", "expected": slide_count})
    if isinstance(png_names, list):
        for i, name in enumerate(png_names, 1):
            try:
                path = scoped_path(root, name, absolute=True)
                with path.open("rb") as stream:
                    if stream.read(8) != b"\x89PNG\r\n\x1a\n":
                        raise ValueError("Missing PNG header")
                pngs.append((i, path))
            except (OSError, ValueError) as exc:
                issues.append({"code": "invalid_png_export", "page": i, "message": str(exc)})
    if len(pngs) != len({path for _, path in pngs}):
        issues.append({"code": "duplicate_png_exports"})

    deck_mtime = deck.stat().st_mtime_ns
    pdf_mtime = pdf.stat().st_mtime_ns if pdf else deck_mtime
    if pdf and pdf_mtime < deck_mtime:
        issues.append({"code": "stale_pdf_export", "file": pdf.name})
    for i, path in pngs:
        if path.stat().st_mtime_ns < max(deck_mtime, pdf_mtime):
            issues.append({"code": "stale_png_export", "page": i})

    image = optional_module("PIL.Image")
    if image:
        for i, path in pngs:
            try:
                with image.open(path) as page:
                    rgb = page.convert("RGB")
                    gray = rgb.convert("L")
                    histogram = gray.histogram()
                    if sum(histogram) - max(histogram) < 16 and all(
                        hi - lo < 8 for lo, hi in rgb.getextrema()
                    ):
                        issues.append({"code": "blank_preview", "page": i})
            except (OSError, ValueError) as exc:
                issues.append({"code": "invalid_png_export", "page": i, "message": str(exc)})
    else:
        unavailable.append({"code": "preview_image_inspection_unavailable", "dependency": "Pillow"})

    soffice, poppler = renderers()
    if not poppler or not pdf:
        if not poppler:
            unavailable.append({"code": "preview_parity_unavailable", "dependency": "pdftoppm"})
        return issues, unavailable

    def same_image(left: Path, right: Path) -> bool:
        if not image:
            return left.read_bytes() == right.read_bytes()
        with image.open(left) as a, image.open(right) as b:
            return a.size == b.size and a.convert("RGB").tobytes() == b.convert("RGB").tobytes()

    with tempfile.TemporaryDirectory(prefix="talk-preview-audit-") as directory:
        work = Path(directory)
        try:
            pdf_pages = rasterize(pdf, work / "submitted")
            if len(pdf_pages) != slide_count:
                issues.append({"code": "pdf_page_count_mismatch", "actual": len(pdf_pages),
                               "expected": slide_count})
            for i, path in pngs:
                if i <= len(pdf_pages) and not same_image(path, pdf_pages[i - 1]):
                    issues.append({"code": "png_pdf_parity_mismatch", "page": i})
            if not soffice:
                unavailable.append({"code": "preview_parity_unavailable", "dependency": "soffice"})
            else:
                fresh = render_pptx(deck, work / "office")
                if fresh["errors"]:
                    issues.append({"code": "independent_render_failed", "messages": fresh["errors"]})
                elif len(fresh["pngs"]) != len(pdf_pages):
                    issues.append({"code": "pdf_pptx_parity_mismatch"})
                else:
                    for i, (submitted, rendered) in enumerate(zip(pdf_pages, fresh["pngs"]), 1):
                        if not same_image(submitted, Path(rendered)):
                            issues.append({"code": "pdf_pptx_parity_mismatch", "page": i})
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            issues.append({"code": "preview_verification_failed", "message": str(exc)})
    return issues, unavailable
