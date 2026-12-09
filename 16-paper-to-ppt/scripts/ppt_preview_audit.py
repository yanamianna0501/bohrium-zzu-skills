"""Verify PDF/PNG previews against fresh LibreOffice and Poppler output."""

from __future__ import annotations

from pathlib import Path
import re
import tempfile

from paper_ppt_common import input_file, installed_fonts, norm_space, optional, png_size, rasterize, render_pptx, run_tool
from paper_sources import pdf_text


def output_artifact(root, value):
    if isinstance(value, str) and Path(value).is_absolute():
        try:
            value = Path(value).resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return None
    return input_file(root, value)


def compact(text):
    return "".join(norm_space(text).casefold().split())


def same_png(first, second):
    if first.read_bytes() == second.read_bytes():
        return True
    image = optional("PIL.Image")
    if image is None:
        return False
    try:
        with image.open(first) as a, image.open(second) as b:
            return a.size == b.size and a.convert("RGB").tobytes() == b.convert("RGB").tobytes()
    except (OSError, ValueError):
        return False


def nonblank_pages(pdf, directory):
    """Check RGB variation at inspection resolution without Pillow."""
    prefix = directory / "nonblank"
    run_tool("pdftoppm", "-r", "55", str(pdf.resolve()), str(prefix), timeout=120)
    expected = sorted(directory.glob("nonblank-*.ppm"), key=lambda item: int(item.stem.rsplit("-", 1)[1]))
    for page in expected:
        _, _, _, pixels = page.read_bytes().split(b"\n", 3)
        groups = [pixels[channel::3] for channel in range(3)]
        yield any(max(channel) - min(channel) >= 12 for channel in groups if channel)


def font_key(name):
    name = re.sub(r"^[A-Z]{6}\+", "", name).casefold()
    name = re.sub(r"[^\w]", "", name)
    return re.sub(r"(?:(?:ps|mt|regular|roman|bold|italic|oblique|medium|semibold|light|book))+$", "", name)


def inspect_fonts(pdf, physical):
    try:
        installed = {font_key(font) for font in installed_fonts()}
    except OSError as exc:
        installed = set()
        problems = [{"code": "font_inventory_unavailable", "message": str(exc)}]
    else:
        problems = [] if installed else [{"code": "font_inventory_unavailable", "message": "fc-list reported no font families"}]
    observations = []
    try:
        for i, slide in enumerate(physical, 1):
            stdout = run_tool("pdffonts", "-f", str(i), "-l", str(i), str(pdf.resolve()), timeout=15)
            used = [line.split()[0] for line in stdout.splitlines()[2:] if line.strip()]
            expected_fonts = slide["fonts"]
            observations.append({"slide_index": i, "expected": expected_fonts, "pdf_fonts": used})
            actual_keys = {font_key(font) for font in used}
            for name in expected_fonts:
                key = font_key(name)
                if key not in actual_keys and not any(a.startswith(key) for a in actual_keys if key):
                    problems.append({"code": "font_substitution", "slide_index": i, "expected": name,
                                     "installed_family": key in installed if installed else None, "pdf_fonts": used})
    except OSError as exc:
        problems.append({"code": "pdf_fonts_unavailable", "message": str(exc)})
    return observations, problems


def audit_previews(result_dir, pptx_path, exports, physical, manifest):
    issues, details = [], {"pdf_pages": None, "png_count": 0, "fonts": [], "rerendered": False}
    if not isinstance(exports, dict):
        exports = {}
    pdf = output_artifact(result_dir, exports.get("pdf"))
    png_names = exports.get("pngs")
    if pdf is None:
        issues.append({"code": "invalid_pdf_export" if exports.get("pdf") else "missing_pdf_preview"})
    if not isinstance(png_names, list) or not png_names:
        issues.append({"code": "missing_png_previews"})
        png_names = []
    if len(png_names) != len(physical):
        issues.append({"code": "preview_count_mismatch", "slides": len(physical), "pngs": len(png_names)})
    if pdf is None:
        return details, issues
    with pdf.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            return details, [*issues, {"code": "invalid_pdf_export", "path": str(pdf)}]
    if pdf.stat().st_mtime_ns < pptx_path.stat().st_mtime_ns:
        issues.append({"code": "stale_pdf_preview"})
    pages, backend, errors = pdf_text(pdf, prefer_layout=True)
    details["pdf_pages"], details["pdf_text_backend"] = len(pages), backend
    if errors:
        issues.append({"code": "pdf_preview_text_unavailable", "details": errors})
    if len(pages) != len(physical):
        issues.append({"code": "pdf_slide_count_mismatch", "pdf_pages": len(pages), "slides": len(physical)})
    for i, (page, spec) in enumerate(zip(pages, manifest), 1):
        page_text = compact(page)
        if (claim := spec.get("claim")) and compact(claim) not in page_text:
            issues.append({"code": "pdf_claim_missing", "slide_index": i})
        bullets = spec.get("bullets")
        if isinstance(bullets, list):
            missing = [bullet for bullet in bullets if compact(bullet) and compact(bullet) not in page_text]
            if missing:
                issues.append({"code": "pdf_slide_text_missing", "slide_index": i, "bullets": missing})

    with tempfile.TemporaryDirectory(prefix="paper-preview-audit-") as tmp:
        directory = Path(tmp).resolve()
        reference = []
        try:
            reference = rasterize(pdf, directory / "published")
            checks = list(nonblank_pages(pdf, directory))
            if len(reference) != len(physical) or len(checks) != len(reference):
                issues.append({"code": "preview_count_mismatch", "slides": len(physical),
                               "pdf_rasters": len(reference), "nonblank_checks": len(checks)})
            for i, has_content in enumerate(checks, 1):
                if not has_content:
                    issues.append({"code": "blank_preview", "slide_index": i})
        except (OSError, ValueError) as exc:
            issues.append({"code": "preview_raster_check_unavailable", "message": str(exc)})
        seen = set()
        for i, name in enumerate(png_names, 1):
            png = output_artifact(result_dir, name)
            if png is None or not png_size(png):
                issues.append({"code": "invalid_png_preview", "slide_index": i, "path": name})
                continue
            details["png_count"] += 1
            if png.resolve() in seen:
                issues.append({"code": "duplicate_png_preview", "slide_index": i, "path": name})
            seen.add(png.resolve())
            if png.stat().st_mtime_ns < max(pdf.stat().st_mtime_ns, pptx_path.stat().st_mtime_ns):
                issues.append({"code": "stale_png_preview", "slide_index": i, "path": name})
            if i <= len(reference) and not same_png(png, reference[i - 1]):
                issues.append({"code": "png_pdf_preview_mismatch", "slide_index": i, "path": name})
        if reference:
            new_render = render_pptx(pptx_path, directory / "replay")
            details["renderer_version"] = new_render.get("renderer_version")
            if new_render["errors"] or not new_render["pngs"]:
                issues.append({"code": "pptx_render_recheck_failed", "details": new_render["errors"]})
            else:
                details["rerendered"] = True
                if len(new_render["pngs"]) != len(reference):
                    issues.append({"code": "pptx_pdf_render_count_mismatch", "pptx_rasters": len(new_render["pngs"]),
                                   "pdf_rasters": len(reference)})
                for i, (actual, published) in enumerate(zip(new_render["pngs"], reference), 1):
                    if not same_png(Path(actual), published):
                        issues.append({"code": "pptx_pdf_preview_mismatch", "slide_index": i})

    if len(pages) == len(physical):
        details["fonts"], findings = inspect_fonts(pdf, physical)
        issues.extend(findings)
    return details, issues
