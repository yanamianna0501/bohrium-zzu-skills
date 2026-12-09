"""Render PPTX with LibreOffice and independently verify its PDF and PNG previews."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

from ppt_edit_common import find_command, norm_space, optional_module, pdf_text_pages, safe_path


DPI = 150
METRIC_EQUIVALENT_FONTS = {
    "arial": "Liberation Sans",
    "calibri": "Carlito",
    "timesnewroman": "Liberation Serif",
    "cambria": "Caladea",
    "couriernew": "Liberation Mono",
}


def file_sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else _hash_stream(stream)


def _hash_stream(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def run(command, *, timeout=120):
    return subprocess.run(command, capture_output=True, timeout=timeout, check=True)


def rasterize(pdf, prefix, dpi=DPI, png=True):
    cmd = find_command("pdftoppm")
    if not cmd:
        raise ValueError("pdftoppm is unavailable")
    run([cmd, "-png" if png else "-gray", "-r", str(dpi), str(pdf), str(prefix)])
    suffix = ".png" if png else ".pgm"
    images = [p for p in prefix.parent.glob(f"{prefix.name}-*{suffix}")
              if p.stem.rsplit("-", 1)[-1].isdecimal()]
    return sorted(images, key=lambda p: int(p.stem.rsplit("-", 1)[-1]))


def render_pptx(pptx_path: Path, out_dir: Path) -> dict:
    rep = {"pptx": str(pptx_path), "pdf": None, "pngs": [], "renderer_available": False,
           "errors": [], "dpi": DPI}
    soffice = find_command("soffice") or find_command("libreoffice")
    if not soffice:
        rep["errors"].append("LibreOffice (soffice) is unavailable")
        return rep
    rep["renderer_available"] = True
    rep["source_sha256"] = file_sha256(pptx_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix=".preview-", dir=out_dir) as tmp:
            stage = Path(tmp).resolve()
            pdf_filter = 'pdf:impress_pdf_Export:{"ExportHiddenSlides":{"type":"boolean","value":"true"}}'
            cmd = [soffice, f"-env:UserInstallation={(stage / 'profile').as_uri()}",
                   "--headless", "--convert-to", pdf_filter, "--outdir", str(stage), str(pptx_path.resolve())]
            try:
                result = run(cmd)
            except subprocess.CalledProcessError as exc:
                detail = (exc.stderr or exc.stdout or b"").decode(errors="replace").strip()
                rep["errors"].append(f"soffice exited {exc.returncode}: {detail or 'no diagnostics'}")
                return rep
            pdf = stage / f"{pptx_path.stem}.pdf"
            if not pdf.is_file():
                raise ValueError(f"soffice did not produce a PDF: {(result.stdout + result.stderr).decode(errors='replace').strip()}")
            with pdf.open("rb") as f:
                if f.read(5) != b"%PDF-":
                    raise ValueError("soffice did not produce a valid PDF header")
            if find_command("pdftoppm"):
                pngs = rasterize(pdf, stage / f"{pptx_path.stem}_slide")
                if not pngs:
                    rep["errors"].append("pdftoppm produced no PNG pages")
            else:
                pngs = []
                rep["errors"].append("pdftoppm is unavailable")
            if rep["source_sha256"] != file_sha256(pptx_path):
                raise ValueError("PPTX changed during preview rendering")
            for old in out_dir.glob(f"{pptx_path.stem}_slide-*.png"):
                if old.stem.rsplit("-", 1)[-1].isdecimal():
                    old.unlink()
            rep["pdf_sha256"] = file_sha256(pdf)
            rep["png_sha256"] = [file_sha256(p) for p in pngs]
            rep["pdf"] = str(pdf.replace(out_dir / pdf.name))
            rep["pngs"] = [str(p.replace(out_dir / p.name)) for p in pngs]
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        rep["errors"].append(f"Preview rendering failed: {exc}")
    return rep


def pdf_pages(path):
    if cmd := find_command("pdfinfo"):
        report = run([cmd, str(path)]).stdout.decode(errors="replace")
        if match := re.search(r"^Pages:\s+(\d+)\s*$", report, flags=re.M):
            return int(match[1])
    if (pypdf := optional_module("pypdf")) is not None:
        with path.open("rb") as stream:
            return len(pypdf.PdfReader(stream).pages)
    raise ValueError("PDF page counts require pdfinfo or pypdf")


def png_signature(path):
    with path.open("rb") as stream:
        header = stream.read(24)
    if header[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" or len(header) != 24:
        raise ValueError("Invalid PNG header")
    dims = struct.unpack(">II", header[16:])
    if (image := optional_module("PIL.Image")) is not None:
        with image.open(path) as opened:
            rgb = opened.convert("RGB")
            return dims, hashlib.sha256(rgb.tobytes()).hexdigest()
    return dims, file_sha256(path)


def pgm_nonblank(path):
    with path.open("rb") as stream:
        if stream.readline().strip() != b"P5":
            raise ValueError("Invalid raster format")
        w, h = map(int, stream.readline().split())
        if stream.readline().strip() != b"255":
            raise ValueError("Unexpected raster depth")
        pixels = stream.read()
    if len(pixels) != w * h or not pixels:
        raise ValueError("Invalid raster dimensions")
    return max(pixels) - min(pixels) >= 5


def pdf_fonts(path, page):
    cmd = find_command("pdffonts")
    if cmd:
        report = run([cmd, "-f", str(page), "-l", str(page), str(path)]).stdout.decode(errors="replace")
        return [(name, emb == "yes") for name, emb in re.findall(
            r"^(\S+)\s+[^\n]*?\s+(yes|no)\s+(?:yes|no)\s+(?:yes|no)\s+\d+\s+\d+\s*$",
            report, flags=re.M,
        )]
    if (pypdf := optional_module("pypdf")) is not None:
        from pypdf.generic import ContentStream

        with path.open("rb") as stream:
            reader = pypdf.PdfReader(stream)
            pdf_page = reader.pages[page - 1]
            used = set()

            def scan(content, resources, depth=0):
                if content is None or resources is None or depth > 20:
                    return
                fonts = resources.get("/Font")
                objects = resources.get("/XObject")
                for args, op in ContentStream(content, reader).operations:
                    if op == b"Tf" and fonts and args[0] in fonts.get_object():
                        font = fonts.get_object()[args[0]].get_object()
                        descendant = font.get("/DescendantFonts")
                        base = descendant[0].get_object() if descendant else font
                        desc = base.get("/FontDescriptor")
                        embedded = desc and any(f"/FontFile{n}" in desc.get_object() for n in ("", 2, 3))
                        used.add((str(font.get("/BaseFont", "")).lstrip("/"), bool(embedded)))
                    if op == b"Do" and objects and args[0] in objects.get_object():
                        obj = objects.get_object()[args[0]].get_object()
                        if obj.get("/Subtype") == "/Form":
                            res = obj.get("/Resources")
                            scan(obj, res.get_object() if res else resources, depth + 1)

            resources = pdf_page.get("/Resources")
            scan(pdf_page.get_contents(), resources.get_object() if resources else None)
            return sorted(used)
    raise ValueError("PDF font inspection requires pdffonts or pypdf")


def normalized_font_name(name):
    return re.sub(r"[^\w]+", "", re.sub(r"^[A-Z]{6}\+", "", name)).casefold()


def font_family_matches(expected, actual):
    requested, rendered = normalized_font_name(expected), normalized_font_name(actual)
    tail = rendered.removeprefix(requested)
    return rendered.startswith(requested) and bool(re.fullmatch(
        r"(?:ps|mt|std|regular|normal|roman|medium|book|bold|italic|oblique|semibold|light|heavy|black|identityh)*", tail))


def verify_previews(pptx_path, root, exports, slides, render_report=None):
    issues, font_pages = [], []
    if not isinstance(exports, dict) or not exports.get("pdf") or not exports.get("pngs"):
        return [{"code": "missing_previews", "message": "PDF and per-slide PNG previews are required"}], font_pages
    if not isinstance(exports["pngs"], list):
        return [{"code": "invalid_png_exports"}], font_pages
    try:
        pdf = safe_path(root, exports["pdf"])
        pngs = [safe_path(root, name) for name in exports["pngs"]]
        with pdf.open("rb") as f:
            if f.read(5) != b"%PDF-":
                raise ValueError("Invalid PDF header")
        n = len(slides)
        pdf_count = pdf_pages(pdf)
        if pdf_count != n or len(pngs) != n or len(set(pngs)) != n:
            issues.append({"code": "preview_page_count_mismatch", "pptx": n, "pdf": pdf_count, "png": len(pngs)})
        source_mtime = pptx_path.stat().st_mtime_ns
        pdf_mtime = pdf.stat().st_mtime_ns
        for artifact, threshold in [(pdf, source_mtime), *((p, max(source_mtime, pdf_mtime)) for p in pngs)]:
            if artifact.stat().st_mtime_ns < threshold:
                issues.append({"code": "stale_preview", "file": artifact.name})
        if isinstance(render_report, dict):
            if render_report.get("source_sha256") and render_report["source_sha256"] != file_sha256(pptx_path):
                issues.append({"code": "preview_source_hash_mismatch"})
            if render_report.get("pdf_sha256") and render_report["pdf_sha256"] != file_sha256(pdf):
                issues.append({"code": "preview_pdf_hash_mismatch"})
            if render_report.get("png_sha256") and render_report["png_sha256"] != [file_sha256(p) for p in pngs]:
                issues.append({"code": "preview_png_hash_mismatch"})
        with tempfile.TemporaryDirectory(prefix="preview-audit-") as tmp:
            refs = rasterize(pdf, Path(tmp) / "page")
            gray = rasterize(pdf, Path(tmp) / "gray", dpi=36, png=False)
            if len(refs) != pdf_count or len(gray) != pdf_count:
                issues.append({"code": "preview_raster_count_mismatch", "pdf": pdf_count, "raster": len(refs)})
            for i, (actual, expected) in enumerate(zip(pngs, refs), 1):
                try:
                    if png_signature(actual) != png_signature(expected):
                        issues.append({"code": "preview_page_mismatch", "slide_index": i, "file": actual.name})
                except (OSError, ValueError) as exc:
                    issues.append({"code": "invalid_png_export", "file": actual.name, "message": str(exc)})
            for i, page in enumerate(gray, 1):
                if not pgm_nonblank(page):
                    issues.append({"code": "blank_preview_page", "slide_index": i})
        visible_titles = [s["title"] for s in slides]
        if any(visible_titles):
            try:
                text_pages = pdf_text_pages(pdf)
            except ValueError:
                issues.append({"code": "preview_text_unavailable"})
            else:
                def comparable(text):
                    return "".join(c for c in norm_space(text).casefold() if c.isalnum())

                for i, (title, page) in enumerate(zip(visible_titles, text_pages), 1):
                    if comparable(title) and comparable(title) not in comparable(page):
                        issues.append({"code": "preview_title_mismatch", "slide_index": i})
        for slide in slides[:pdf_count]:
            i = slide["slide_index"]
            fonts = pdf_fonts(pdf, i)
            substitutions = []
            font_pages.append({"slide_index": i, "requested": slide["requested_fonts"],
                               "rendered": [{"name": name, "embedded": emb} for name, emb in fonts],
                               "font_substitutions": substitutions})
            for requested in slide["requested_fonts"]:
                if any(font_family_matches(requested, name) for name, _ in fonts):
                    continue
                equivalent = METRIC_EQUIVALENT_FONTS.get(normalized_font_name(requested))
                matches = [name for name, _ in fonts if equivalent and font_family_matches(equivalent, name)]
                if matches:
                    substitutions.append({"font": requested, "rendered_fonts": matches})
                else:
                    issues.append({"code": "preview_font_substituted", "slide_index": i, "font": requested})
            for name, embedded in fonts:
                if not embedded:
                    issues.append({"code": "preview_font_not_embedded", "slide_index": i, "font": name})
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        issues.append({"code": "preview_verification_failed", "message": str(exc)})
    return issues, font_pages
