"""Real SVG/PDF/PNG conversion and artifact lineage checks."""

from __future__ import annotations

from collections import Counter
import importlib.util
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zlib

from ga_common import confined_file, local, norm_space, parse_svg, sha256, text_content, write_bytes


COMMANDS = ("soffice", "pdftoppm", "pdftotext", "pdfinfo", "pdffonts", "rsvg-convert", "inkscape", "fc-list")
MODULES = ("cairosvg", "PIL", "pypdf", "fitz", "yaml")


def soffice_candidates():
    home = Path.home()
    runtime_cache = home / ".cache" / "codex-runtimes"
    dependencies = [Path(sys.prefix).parent, Path(sys.base_prefix).parent,
                    *sorted(runtime_cache.glob("*/dependencies"))]
    candidates = [os.environ.get("GA_SOFFICE"), "soffice"]
    for directory in dict.fromkeys(dependencies):
        candidates.extend([
            directory / "bin/override/soffice",
            *sorted(directory.glob("native/libreoffice*/libreoffice/*/Contents/MacOS/soffice")),
        ])
    for applications in (Path("/Applications"), home / "Applications"):
        candidates.append(applications / "LibreOffice.app/Contents/MacOS/soffice")

    seen = set()
    for candidate in candidates:
        if candidate and (tool := shutil.which(os.fspath(candidate))):
            target = os.path.realpath(tool)
            if target not in seen:
                seen.add(target)
                yield tool


def command(name):
    if name == "soffice":
        return next(soffice_candidates(), None)
    return shutil.which(name)


def run(args):
    result = subprocess.run(args, capture_output=True, timeout=30, check=False)
    if result.returncode:
        message = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip()
        raise ValueError(f"{Path(args[0]).name} exited {result.returncode}: {message[-400:]}")
    return result.stdout


def probe_environment(input_dir=None, resources=None):
    candidates = [Path("environment/resources.yaml"), Path("/app/environment/resources.yaml"),
                  Path("/environment/resources.yaml")]
    if input_dir is not None:
        candidates[:0] = [input_dir / "environment/resources.yaml", input_dir.parent / "environment/resources.yaml"]
    manifest = resources or next((p for p in candidates if p.is_file()), None)
    listing = {"path": str(manifest) if manifest else None, "state": "not_found", "mentions": []}
    if manifest:
        try:
            raw = manifest.read_bytes()
            listing.update(state="read", sha256=sha256(raw), mentions=sorted(
                name for name in (*COMMANDS, *MODULES, "poppler", "libreoffice", "pillow")
                if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", raw.decode("utf-8"), re.I)
            ))
        except (OSError, UnicodeError) as exc:
            listing.update(state="unreadable", error=str(exc))
    commands = {name: bool(command(name)) for name in COMMANDS}
    modules = {name: importlib.util.find_spec(name) is not None for name in MODULES}
    fonts = []
    if tool := command("fc-list"):
        try:
            output = run([tool, ":", "family"]).decode("utf-8", errors="replace")
            fonts = sorted({name.strip() for row in output.splitlines() for name in row.split(",")
                            if re.search(r"Noto Sans CJK|Source Han Sans|WenQuanYi|YaHei|PingFang", name, re.I)})[:12]
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    family = "Liberation Sans, Arial, DejaVu Sans" + (f", {fonts[0]}" if fonts else "") + ", sans-serif"
    return {"python": sys.version.split()[0], "resources": listing, "commands": commands, "python_modules": modules,
            "cjk_fonts": fonts, "recommended_font_family": family}


def svg_size(root):
    factors = {"": 1, "px": 1, "pt": 96 / 72, "pc": 16, "in": 96, "cm": 96 / 2.54, "mm": 96 / 25.4}
    box = root.get("viewBox", "").replace(",", " ").split()
    vb = [float(value) for value in box] if len(box) == 4 else None
    size = []
    for i, key in enumerate(("width", "height")):
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?|\.\d+)([a-z]*)\s*", root.get(key, ""))
        if match and match[2] in factors:
            size.append(float(match[1]) * factors[match[2]])
        elif vb and (root.get(key) is None or root.get(key).endswith("%")):
            size.append(vb[2 + i])
        else:
            raise ValueError("SVG width/height or viewBox must specify finite dimensions")
    if any(not math.isfinite(n) or not 1 <= n <= 10000 for n in size):
        raise ValueError("SVG dimensions outside supported bounds")
    return size


def safe_render(root):
    for node in root.iter():
        if local(node.tag) in {"script", "foreignObject", "include"} or node.tag is ET.ProcessingInstruction:
            raise ValueError("Active content or XML processing instructions require a manual export")
        values = list(node.attrib.values()) + ([node.text or ""] if local(node.tag) == "style" else [])
        for name, value in node.attrib.items():
            if local(name).startswith("on"):
                raise ValueError("SVG event handlers require a manual export")
            if local(name) in {"href", "src"} and not value.startswith("#") and not (
                local(node.tag) == "image" and re.match(r"data:image/(?:png|jpeg|gif|webp);base64,", value, re.I)
            ):
                raise ValueError("External SVG references require a self-contained copy for export")
        for value in values:
            if re.search(r"@import|\\", value) and (local(node.tag) == "style" or value.lstrip().startswith("url")):
                raise ValueError("External or escaped stylesheet references require a manual export")
            if any(not match.strip(" \"'").startswith("#") for match in re.findall(r"url\(([^)]*)\)", value, re.I)):
                raise ValueError("External SVG URL references require a self-contained copy for export")


def pdf_renderers():
    for method in ("rsvg-convert", "cairosvg", "inkscape", "soffice", "pymupdf"):
        if method == "soffice":
            for tool in soffice_candidates():
                yield method, tool
        elif method in ("cairosvg", "pymupdf"):
            if importlib.util.find_spec("fitz" if method == "pymupdf" else method):
                yield method, None
        elif tool := command(method):
            yield method, tool


def convert_pdf(svg, pdf, method, tool):
    if method == "cairosvg":
        import cairosvg

        cairosvg.svg2pdf(url=str(svg), write_to=str(pdf))
    elif method == "soffice":
        with tempfile.TemporaryDirectory(prefix="office-profile-", dir=pdf.parent) as profile:
            run([tool, f"-env:UserInstallation={Path(profile).resolve().as_uri()}", "--headless",
                 "--convert-to", "pdf:draw_pdf_Export", "--outdir", str(pdf.parent), str(svg)])
    elif method == "rsvg-convert":
        run([tool, "-f", "pdf", "-o", str(pdf), str(svg)])
    elif method == "inkscape":
        run([tool, str(svg), "--export-type=pdf", f"--export-filename={pdf}"])
    else:
        import fitz

        with fitz.open(svg) as doc:
            pdf.write_bytes(doc.convert_to_pdf())
    if not pdf.is_file() or not pdf.read_bytes().startswith(b"%PDF-"):
        raise ValueError("Renderer did not write a PDF")


def pdf_geometry(pdf):
    if tool := command("pdfinfo"):
        try:
            output = run([tool, str(pdf)]).decode("utf-8", errors="replace")
            pages = re.search(r"^Pages:\s*(\d+)", output, re.M)
            size = re.search(r"^Page size:\s*([\d.]+)\s*x\s*([\d.]+) pts", output, re.M)
            if pages and size:
                return int(pages[1]), float(size[1]), float(size[2])
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    try:
        from pypdf import PdfReader
    except ImportError:
        import fitz

        with fitz.open(pdf) as doc:
            return len(doc), doc[0].rect.width, doc[0].rect.height
    doc = PdfReader(pdf)
    page = doc.pages[0]
    return len(doc.pages), float(page.mediabox.width), float(page.mediabox.height)


def raster_pdf(pdf, png, size, dpi, backend=None):
    tool = command("pdftoppm")
    if backend == "pdftoppm" or backend is None and tool:
        if not tool:
            raise ValueError("pdftoppm is unavailable")
        try:
            run([tool, "-r", str(dpi), "-scale-to-x", str(size[0]), "-scale-to-y", str(size[1]), "-f", "1",
                 "-l", "1", "-singlefile", "-png", str(pdf), str(png.with_suffix(""))])
            if not png.is_file():
                raise ValueError("pdftoppm did not produce a PNG")
            return "pdftoppm"
        except (OSError, ValueError, subprocess.SubprocessError):
            if backend == "pdftoppm" or not all(importlib.util.find_spec(name) for name in ("fitz", "PIL")):
                raise
    import fitz
    from PIL import Image

    with fitz.open(pdf) as doc:
        page = doc[0]
        pix = page.get_pixmap(matrix=fitz.Matrix(size[0] / page.rect.width, size[1] / page.rect.height))
        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        if image.size != tuple(size):
            image = image.resize(tuple(size))
        image.save(png, dpi=(dpi, dpi))
    return "pymupdf+PIL"


def png_info(raw):
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Invalid PNG signature")
    i, size, dpi, ended, has_pixels = 8, None, None, False, False
    while i + 12 <= len(raw):
        length, kind = struct.unpack_from(">I4s", raw, i)
        end = i + 8 + length
        if end + 4 > len(raw) or zlib.crc32(raw[i + 4:end]) != struct.unpack_from(">I", raw, end)[0]:
            raise ValueError("Corrupt PNG chunk")
        if i == 8 and kind != b"IHDR":
            raise ValueError("Missing PNG header")
        if kind == b"IHDR":
            size = list(struct.unpack_from(">II", raw, i + 8))
        if kind == b"pHYs":
            dx, dy, units = struct.unpack_from(">IIB", raw, i + 8)
            if units == 1:
                dpi = [round(dx * .0254, 2), round(dy * .0254, 2)]
        if kind == b"IDAT" and length:
            has_pixels = True
        i = end + 4
        if kind == b"IEND":
            ended = True
            break
    if not size or not has_pixels or not ended or i != len(raw):
        raise ValueError("Incomplete PNG")
    return size, dpi


def pdf_text(pdf):
    if tool := command("pdftotext"):
        try:
            result = run([tool, "-layout", str(pdf), "-"]).decode("utf-8", errors="replace")
            if result.strip():
                return result
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    from ga_sources import source_pages

    return "\n".join(source_pages(pdf))


def check_pdf_text(root, pdf):
    try:
        extracted = norm_space(pdf_text(pdf)).replace(" ", "").replace("−", "-")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"status": "unverified", "reason": "PDF text extraction unavailable"}
    missing = []
    wanted = Counter()
    count = 0
    for node in root.iter():
        if local(node.tag) != "text":
            continue
        visible = norm_space(text_content(node)).replace(" ", "").replace("−", "-")
        if visible:
            count += 1
            wanted[visible] += 1
            if extracted.count(visible) < wanted[visible]:
                missing.append(node.get("id", visible))
    return {"status": "mismatch" if missing else "verified" if count else "unverified",
            "checked": count, "missing_ids": missing}


def inspect_fonts(pdf):
    if tool := command("pdffonts"):
        rows = run([tool, str(pdf)]).decode("utf-8", errors="replace").splitlines()[2:]
        fonts = [{"name": tokens[0], "embedded": tokens[-5] == "yes"}
                 for row in rows if len(tokens := row.split()) >= 8]
        return {"status": "checked", "fonts": fonts}
    return {"status": "unverified", "fonts": []}


def check_font_choices(root, report):
    generics = {"serif", "sans-serif", "monospace", "system-ui", "cursive", "fantasy"}
    declared = {family.strip(" \"'") for node in root.iter() for family in node.get("font-family", "").split(",")
                if family.strip(" \"'") and family.strip(" \"'").lower() not in generics}

    def name_key(name):
        return re.sub(r"[^a-z0-9]", "", name.casefold())

    keys = [name_key(name) for name in declared]
    observed = [font["name"].split("+", 1)[-1] for font in report.get("fonts", [])]
    fallbacks = [name for name in observed if keys and not any(name_key(name).startswith(key) for key in keys)]
    return {"declared": sorted(declared), "observed": observed, "fallbacks": fallbacks}


def check_pdf_colors(root, pdf):
    """Sample solid scientific marks in the PDF at their managed SVG coordinates."""
    candidates = [node for node in root.iter() if local(node.tag) == "rect" and re.fullmatch(
        r"(?:hdr-panel-.+|metric-.+-(?:bar|badge)|legend-(?:stage|relation)-.+)", node.get("id", "")
    ) and re.fullmatch(r"#[0-9a-fA-F]{6}", node.get("fill", ""))]
    if not any(node.get("id") == "ga-spec" for node in root) or not candidates:
        return {"status": "unverified", "reason": "External layout or no managed marks"}
    css_size = svg_size(root)
    vp = list(map(float, root.get("viewBox").split()))
    width, height = [round(n * 1.5) for n in css_size]
    if tool := command("pdftoppm"):
        raw = run([tool, "-f", "1", "-l", "1", "-scale-to-x", str(width), "-scale-to-y", str(height),
                   "-singlefile", str(pdf)])
        header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\n", raw)
        if not header:
            raise ValueError("Raster color probe did not produce a PPM image")
        width, height = int(header[1]), int(header[2])
        pixels = raw[header.end():]
    elif importlib.util.find_spec("fitz"):
        import fitz

        with fitz.open(pdf) as document:
            page = document[0]
            pixmap = page.get_pixmap(matrix=fitz.Matrix(width / page.rect.width, height / page.rect.height))
            width, height, pixels = pixmap.width, pixmap.height, pixmap.samples
    else:
        return {"status": "unverified", "reason": "PDF pixel inspection unavailable"}
    legend = root.find(".//*[@id='legend-stages']")
    offsets = re.fullmatch(r"translate\(0 ([\d.]+)\)", legend.get("transform", "")) if legend is not None else None
    missing, count = [], 0
    for node in candidates:
        x, y, w, h = [float(node.get(key, "0")) for key in ("x", "y", "width", "height")]
        if offsets and node in legend:
            y += float(offsets[1])
        if min(w, h) < 2:
            continue
        color = bytes.fromhex(node.get("fill")[1:])
        count += 1
        matches = 0
        for dx, dy in ((.12, .4), (.26, .72), (.74, .4), (.88, .72), (.5, .55)):
            px = round((x + w * dx - vp[0]) / vp[2] * (width - 1))
            py = round((y + h * dy - vp[1]) / vp[3] * (height - 1))
            offset = (py * width + px) * 3
            sample = pixels[offset:offset + 3] if 0 <= px < width and 0 <= py < height else b""
            matches += len(sample) == 3 and max(abs(a - b) for a, b in zip(sample, color)) <= 22
        if matches == 0:
            missing.append(node.get("id"))
    return {"status": "mismatch" if missing else "verified" if count else "unverified",
            "checked": count, "missing_ids": missing}


def render_svg(svg_path, png_path, pdf_path, dpi=300):
    report = {"requested": True, "dpi": dpi, "artifacts": {}, "errors": [], "warnings": []}
    raw = svg_path.read_bytes()
    report["svg_sha256"] = sha256(raw)
    try:
        root = parse_svg(raw)
        safe_render(root)
        if type(dpi) is not int or not 36 <= dpi <= 600:
            raise ValueError("DPI must be an integer from 36 to 600")
        css_size = svg_size(root)
        size = [round(n * dpi / 96) for n in css_size]
        if not all(size) or math.prod(size) > 30_000_000:
            raise ValueError("PNG exceeds 30 million pixels or has a zero dimension")
        report["svg_css_px"] = css_size
    except ValueError as exc:
        report["errors"].append(str(exc))
        return report

    with tempfile.TemporaryDirectory(prefix="ga-render-") as directory:
        temp = Path(directory)
        svg, pdf, png = (temp / f"figure.{fmt}" for fmt in ("svg", "pdf", "png"))
        svg.write_bytes(raw)
        for method, tool in pdf_renderers():
            pdf.unlink(missing_ok=True)
            try:
                convert_pdf(svg, pdf, method, tool)
                pages, w, h = pdf_geometry(pdf)
                if pages != 1 or any(abs(a - b * .75) > 1.5 for a, b in zip((w, h), css_size)):
                    raise ValueError(f"Wrong PDF page count or size: {pages}, {w}×{h} pt")
                parity = check_pdf_text(root, pdf)
                if parity["status"] == "mismatch":
                    raise ValueError(f"PDF dropped or substituted SVG text: {', '.join(parity['missing_ids'][:8])}")
                colors = check_pdf_colors(root, pdf)
                if colors["status"] == "mismatch":
                    raise ValueError(f"PDF scientific marks differ from SVG: {', '.join(colors['missing_ids'][:8])}")
                report["svg_pdf_colors"] = colors
                report["svg_pdf_text"] = parity
                if parity["status"] != "verified":
                    report["warnings"].append("SVG/PDF text parity requires visual review")
                data = pdf.read_bytes()
                write_bytes(pdf_path, data)
                report["artifacts"]["pdf"] = {"sha256": sha256(data), "backend": method, "pages": pages,
                                                "size_pt": [w, h], "svg_sha256": report["svg_sha256"]}
                break
            except Exception as exc:
                report["warnings"].append(f"{method}: {exc}")
        else:
            report["errors"].append("No usable SVG-to-PDF renderer")
            return report

        try:
            report["pdf_fonts"] = inspect_fonts(pdf)
            report["pdf_fonts"].update(check_font_choices(root, report["pdf_fonts"]))
            if any(not font["embedded"] for font in report["pdf_fonts"]["fonts"]):
                report["warnings"].append("PDF has unembedded fonts")
            if report["pdf_fonts"]["fallbacks"]:
                report["warnings"].append("PDF used alternate fonts: " + ", ".join(report["pdf_fonts"]["fallbacks"]))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            report["warnings"].append(f"PDF font inspection failed: {exc}")
        try:
            backend = raster_pdf(pdf, png, size, dpi)
            data = png.read_bytes()
            actual, embedded_dpi = png_info(data)
            if actual != size:
                raise ValueError(f"PNG dimensions differ: expected {size}, got {actual}")
            if embedded_dpi and any(abs(n - dpi) > max(2, dpi * .015) for n in embedded_dpi):
                raise ValueError(f"PNG density differs: expected {dpi}, got {embedded_dpi}")
            write_bytes(png_path, data)
            report["artifacts"]["png"] = {"sha256": sha256(data), "backend": backend, "size_px": actual,
                                          "density_dpi": embedded_dpi, "pdf_sha256": report["artifacts"]["pdf"]["sha256"],
                                          "svg_sha256": report["svg_sha256"]}
        except (OSError, ValueError, ImportError, subprocess.SubprocessError) as exc:
            report["errors"].append(f"PNG rendering failed: {exc}")
    return report


def audit_exports(root, svg, result, result_dir):
    report = result.get("render_report") or {}
    exports = result.get("exports") or {}
    errors, warnings = [], []
    if not isinstance(report, dict) or not isinstance(exports, dict):
        return [{"code": "invalid_render_manifest"}], warnings
    digest = sha256(svg.read_bytes())
    declared = report.get("artifacts", {})
    svg_declared = confined_file(result_dir, exports.get("svg"))
    editable = result.get("editable_sources")
    if svg_declared != svg.resolve() or not isinstance(editable, list) or exports.get("svg") not in editable:
        errors.append({"code": "svg_export_mismatch"})
    if report.get("svg_sha256") != digest:
        errors.append({"code": "stale_svg"})
    if not report.get("requested") and not {"pdf", "png"} & exports.keys():
        warnings.append({"code": "preview_exports_not_requested"})
    for fmt in ("pdf", "png"):
        if fmt not in exports:
            if report.get("requested"):
                errors.append({"code": "missing_requested_export", "format": fmt})
            continue
        path = confined_file(result_dir, exports[fmt])
        record = declared.get(fmt)
        if path is None or not isinstance(record, dict) or record.get("sha256") != sha256(path.read_bytes()) or record.get("svg_sha256") != digest:
            errors.append({"code": "stale_export", "format": fmt})
    if errors or not ({"png", "pdf"} & exports.keys()):
        return errors, warnings
    try:
        pdf = confined_file(result_dir, exports.get("pdf"))
        png = confined_file(result_dir, exports.get("png"))
        css_size = svg_size(root)
        if pdf is not None:
            pages, w, h = pdf_geometry(pdf)
            if pages != 1 or any(abs(a - b * .75) > 1.5 for a, b in zip((w, h), css_size)):
                raise ValueError("PDF page count or size differs from SVG")
            parity = check_pdf_text(root, pdf)
            if parity["status"] == "mismatch":
                errors.append({"code": "svg_pdf_text_mismatch", **parity})
            elif parity["status"] != "verified":
                warnings.append({"code": "svg_pdf_text_unverified"})
            colors = check_pdf_colors(root, pdf)
            if colors["status"] == "mismatch":
                errors.append({"code": "svg_pdf_color_mismatch", **colors})
            elif colors["status"] != "verified":
                warnings.append({"code": "svg_pdf_marks_require_visual_review", "reason": colors.get("reason")})
            fonts = inspect_fonts(pdf)
            if fallbacks := check_font_choices(root, fonts)["fallbacks"]:
                warnings.append({"code": "pdf_font_substitution", "fonts": fallbacks})
            if any(not font["embedded"] for font in fonts["fonts"]):
                warnings.append({"code": "pdf_font_not_embedded"})
        if png is not None:
            if pdf is None or declared["png"]["pdf_sha256"] != declared["pdf"]["sha256"]:
                raise ValueError("PNG must be traceable to this PDF")
            dpi = report["dpi"]
            if type(dpi) is not int or not 36 <= dpi <= 600:
                raise ValueError("Invalid declared DPI")
            size, density = png_info(png.read_bytes())
            if size != [round(n * dpi / 96) for n in css_size] or math.prod(size) > 30_000_000:
                raise ValueError("PNG size differs from SVG and requested DPI")
            if density and any(abs(n - dpi) > max(2, dpi * .015) for n in density):
                raise ValueError("PNG density differs from requested DPI")
            with tempfile.TemporaryDirectory(prefix="ga-parity-") as directory:
                raster = Path(directory) / "verify.png"
                raster_pdf(pdf, raster, size, dpi, declared["png"]["backend"])
                if sha256(raster.read_bytes()) != declared["png"]["sha256"]:
                    try:
                        from PIL import Image
                        with Image.open(raster) as expected, Image.open(png) as actual:
                            same = expected.convert("RGBA").tobytes() == actual.convert("RGBA").tobytes()
                    except ImportError:
                        same = False
                    if not same:
                        raise ValueError("PNG pixels differ from re-rendered PDF")
    except Exception as exc:
        errors.append({"code": "export_parity_failed", "message": str(exc)})
    return errors, warnings
