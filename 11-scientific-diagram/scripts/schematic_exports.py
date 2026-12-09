"""Probe renderers, generate previews, and verify physical output and provenance."""

from __future__ import annotations

from hashlib import sha256 as hash_sha256
import importlib.util
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET
import zlib

from svg_schematic_common import confined_file, load_svg, local_name

COMMANDS = ("rsvg-convert", "inkscape", "drawio", "pdftoppm", "pdftotext", "pdfinfo", "pdffonts", "fc-list")
MODULES = ("cairosvg", "pypdf", "reportlab", "svglib", "PIL", "yaml")
RESOURCE_NAMES = ("scientific-python", "pdf-text-tool", "pdf-render-tool", "font-discovery",
                  "ocr-tool", "latex-compiler", "office-renderer", "browser-automation")
UNITS_PER_INCH = {"": 96, "px": 96, "mm": 25.4, "cm": 2.54, "in": 1, "pt": 72, "pc": 6, "Q": 101.6}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def command(args: list[str], timeout: int = 40) -> str:
    result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if result.returncode:
        raise ValueError(result.stderr.strip()[-640:] or f"{args[0]} exited with {result.returncode}")
    return result.stdout


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        digest = hash_sha256()
        while block := stream.read(1024 * 1024):
            digest.update(block)
        return digest.hexdigest()


def probe_environment(input_dir: Path | None = None, resources: Path | None = None) -> dict:
    candidates = [Path("environment/resources.yaml"), Path("../environment/resources.yaml")]
    if input_dir is not None:
        candidates[:0] = [input_dir / "environment/resources.yaml", input_dir.parent / "environment/resources.yaml"]
    manifest = resources if resources is not None else next((item for item in candidates if item.is_file()), None)
    manifest_info = {"path": str(manifest) if manifest else None, "declared_resources": [], "status": "missing"}
    if manifest:
        try:
            raw = manifest.read_text(encoding="utf-8")
            declarations = "\n".join(line.split("#", 1)[0] for line in raw.splitlines())
            manifest_info.update(status="read", declared_resources=[
                name for name in RESOURCE_NAMES if re.search(rf"(?<![\w-]){name}(?![\w-])", declarations)
            ])
        except (OSError, UnicodeError) as exc:
            manifest_info.update(status="unreadable", reason=str(exc))

    commands = {name: bool(shutil.which(name)) for name in COMMANDS}
    modules = {name: importlib.util.find_spec(name) is not None for name in MODULES}
    fonts = []
    font_error = None
    if commands["fc-list"]:
        try:
            fonts = sorted({family.strip() for family in re.split(r"[,\n]", command(["fc-list", ":", "family"], 10)) if family.strip()})
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            font_error = str(exc)
    else:
        font_error = "fc-list unavailable"
    cjk = [family for family in fonts if re.search(r"noto.*(?:cjk|sc|tc|jp|kr)|source han|wenquanyi|simhei|simsun|yahei|pingfang|heiti|songti|fangsong|kaiti", family, re.I)]
    preferred = cjk or [family for family in fonts if family in {"DejaVu Sans", "Liberation Sans", "Arial", "Helvetica"}] or fonts
    backends = [name for name in ("rsvg-convert", "inkscape") if commands[name]]
    if modules["cairosvg"]:
        backends.append("cairosvg")
    if modules["svglib"] and modules["reportlab"]:
        backends.append("svglib_reportlab")
    return {
        "python": sys.version.split()[0], "resources_manifest": manifest_info, "commands": commands, "python_modules": modules,
        "render_backends": backends, "fonts": fonts, "font_count": len(fonts), "font_probe_error": font_error,
        "cjk_fonts": cjk, "recommended_font_family": f"{preferred[0]}, sans-serif" if preferred else "Arial, sans-serif",
    }


def viewbox(root: ET.Element) -> tuple[float, float, float, float]:
    values = tuple(float(item) for item in re.split(r"[\s,]+", root.get("viewBox", "").strip()) if item)
    if len(values) != 4 or not all(map(math.isfinite, values)) or min(values[2:]) <= 0:
        raise ValueError("SVG viewBox must have four finite values and positive dimensions")
    return values


def svg_dimensions(root: ET.Element) -> tuple[tuple[float, float], bool]:
    inches = []
    physical = True
    for attr, fallback in zip(("width", "height"), viewbox(root)[2:]):
        raw = root.get(attr)
        match = re.fullmatch(r"\s*(\d+(?:\.\d*)?|\.\d+)(?:([eE][+-]?\d+))?\s*(mm|cm|in|pt|pc|px|Q)?\s*", raw or "")
        if raw is None or raw.endswith("%"):
            inches.append(fallback / 96)
            physical = False
            continue
        if not match:
            raise ValueError(f"Unsupported SVG {attr}: {raw!r}")
        unit = match[3] or ""
        value = float(match[1] + (match[2] or "")) / UNITS_PER_INCH[unit]
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"Invalid SVG {attr}: {raw!r}")
        inches.append(value)
        physical = physical and unit not in {"", "px"}
    return tuple(inches), physical


def journal_profile(value: dict, dpi: int) -> dict:
    if not isinstance(value, dict):
        raise ValueError("journal must be a JSON object")
    profile = {**value}
    profile.setdefault("dpi", dpi)
    for key in ("width_mm", "height_mm", "dpi", "min_dpi"):
        if key in profile and (type(profile[key]) not in (int, float) or not math.isfinite(profile[key]) or profile[key] <= 0):
            raise ValueError(f"journal.{key} must be a positive finite number")
    if "font_family" in profile and (not isinstance(profile["font_family"], str) or not profile["font_family"].strip()):
        raise ValueError("journal.font_family must be a nonempty string")
    if "embed_fonts" in profile and type(profile["embed_fonts"]) is not bool:
        raise ValueError("journal.embed_fonts must be a boolean")
    return profile


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png_chunks(path: Path):
    with path.open("rb") as stream:
        if stream.read(8) != PNG_SIGNATURE:
            raise ValueError("Bad PNG signature")
        while header := stream.read(8):
            if len(header) != 8:
                break
            size, kind = struct.unpack(">I4s", header)
            if size > path.stat().st_size:
                raise ValueError("Truncated PNG chunk")
            data = stream.read(size)
            crc = stream.read(4)
            if len(data) != size or crc != struct.pack(">I", zlib.crc32(kind + data)):
                raise ValueError("Truncated or corrupt PNG chunk")
            yield kind, data
            if kind == b"IEND":
                if size or stream.read(1):
                    raise ValueError("Invalid PNG end")
                return
        raise ValueError("Missing PNG end")


def png_info(path: Path) -> dict:
    info = {"dpi": None}
    image = zlib.decompressobj()
    decoded_bytes = expected_bytes = 0
    for index, (kind, data) in enumerate(png_chunks(path)):
        if index == 0:
            if kind != b"IHDR" or len(data) != 13:
                raise ValueError("Missing PNG header")
            width, height, depth, color_type, compression, filters, interlace = struct.unpack(">IIBBBBB", data)
            valid_depths = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}
            if not width or not height or depth not in valid_depths.get(color_type, ()) or compression or filters or interlace not in (0, 1):
                raise ValueError("Invalid PNG header")
            info.update(width_px=width, height_px=height, color_type=color_type)
            channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
            passes = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
                      (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)) if interlace else ((0, 0, 1, 1),)
            for x, y, dx, dy in passes:
                w = (width - x + dx - 1) // dx
                h = (height - y + dy - 1) // dy
                if w > 0 and h > 0:
                    expected_bytes += h * (1 + (w * depth * channels + 7) // 8)
        if kind == b"pHYs":
            x, y, unit = struct.unpack(">IIB", data)
            if unit == 1:
                info["dpi"] = [x * 0.0254, y * 0.0254]
        if kind == b"IDAT":
            # Bound memory even when an invalid stream expands far beyond its declared image.
            remaining = data
            while remaining:
                decoded_bytes += len(image.decompress(remaining, 1024 * 1024))
                if decoded_bytes > expected_bytes:
                    raise ValueError("PNG stream is larger than its declared image")
                remaining = image.unconsumed_tail
    if decoded_bytes != expected_bytes or not image.eof or image.unused_data:
        raise ValueError("PNG has no complete image stream")
    return info


def _set_png_dpi(path: Path, dpi: float) -> None:
    chunks = list(png_chunks(path))
    ppm = round(dpi / 0.0254)
    chunks.insert(1, (b"pHYs", struct.pack(">IIB", ppm, ppm, 1)))
    path.write_bytes(PNG_SIGNATURE + b"".join(_chunk(kind, data) for index, (kind, data) in enumerate(chunks) if index == 1 or kind != b"pHYs"))


def pdf_info(path: Path) -> dict:
    with path.open("rb") as stream:
        if not stream.read(8).startswith(b"%PDF-"):
            raise ValueError("Bad PDF signature")
        stream.seek(max(0, path.stat().st_size - 2048))
        if not stream.read().rstrip().endswith(b"%%EOF"):
            raise ValueError("PDF is incomplete")
    if importlib.util.find_spec("pypdf") is not None:
        from pypdf import PdfReader

        pages = PdfReader(str(path), strict=True).pages
        boxes = []
        for page in pages:
            box = page.cropbox
            unit = float(page.user_unit)
            w, h = float(box.width) * unit, float(box.height) * unit
            boxes.append([h, w] if page.rotation % 180 else [w, h])
            contents = page.get_contents()
            if contents is None or not contents.get_data().strip():
                raise ValueError("PDF page has no drawing content")
        return {"pages": len(pages), "page_sizes_pt": boxes, "checked_by": "pypdf"}
    if shutil.which("pdfinfo"):
        raw = command(["pdfinfo", "-f", "1", "-l", "2", "-box", str(path)])
        pages = re.search(r"^Pages:\s+(\d+)", raw, re.M)
        sizes = re.findall(r"^Page\s*(?:\d+\s+)?size:\s+([\d.]+)\s+x\s+([\d.]+)\s+pts", raw, re.M)
        if not pages or not sizes:
            raise ValueError("pdfinfo could not verify PDF page dimensions")
        return {"pages": int(pages[1]), "page_sizes_pt": [[float(w), float(h)] for w, h in sizes], "checked_by": "pdfinfo"}
    return {"pages": None, "page_sizes_pt": [], "checked_by": None}


def _draw_svg(backend: str, source: Path, target: Path, fmt: str, dpi: int, pixels: tuple[int, int]) -> None:
    if backend == "rsvg-convert":
        options = ["-w", str(pixels[0]), "-h", str(pixels[1])] if fmt == "png" else []
        command([backend, "-f", fmt, *options, "-o", str(target), str(source)])
    elif backend == "inkscape":
        options = [f"--export-width={pixels[0]}", f"--export-height={pixels[1]}"] if fmt == "png" else []
        command([backend, str(source), f"--export-type={fmt}", *options, f"--export-filename={target}"])
    elif backend == "cairosvg":
        import cairosvg

        if fmt == "png":
            cairosvg.svg2png(url=str(source), write_to=str(target), output_width=pixels[0], output_height=pixels[1])
        else:
            cairosvg.svg2pdf(url=str(source), write_to=str(target))
    elif backend == "svglib_reportlab":
        root = load_svg(source)
        if any(local_name(el) in {"style", "filter", "mask", "foreignObject"} or
               any(el.get(key) for key in ("marker-start", "marker-mid", "marker-end"))
               for el in root.iter()):
            raise ValueError("svglib/ReportLab cannot guarantee fidelity for this SVG; use a full SVG renderer")
        from reportlab.graphics import renderPDF
        from svglib.svglib import svg2rlg

        if fmt != "pdf":
            raise ValueError("svglib/ReportLab provides PDF only")
        drawing = svg2rlg(str(source))
        if drawing is None:
            raise ValueError("svglib could not read SVG")
        renderPDF.drawToFile(drawing, str(target))


def render_svg(svg_path: Path, png_path: Path | None = None, pdf_path: Path | None = None,
               dpi: int = 300, environment: dict | None = None, native_source: Path | None = None) -> dict:
    env = environment if environment is not None else probe_environment()
    report = {"svg": str(svg_path), "png": None, "pdf": None, "dpi": dpi, "backends_used": [], "errors": [], "receipts": {}}
    inches, _ = svg_dimensions(load_svg(svg_path))
    pixels = tuple(max(1, round(inch * dpi)) for inch in inches)
    source_digest = sha256(svg_path)
    native_digest = sha256(native_source) if native_source else source_digest

    # Work in fresh files so an earlier output cannot satisfy a failed exporter.
    for fmt, target in (("pdf", pdf_path), ("png", png_path)):
        if target is None:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        backends = [name for name in env["render_backends"] if fmt == "pdf" or name != "svglib_reportlab"]
        if fmt == "png" and report["pdf"] and env["commands"]["pdftoppm"]:
            backends.append("pdftoppm")
        for backend in backends:
            with TemporaryDirectory(prefix=".preview-", dir=target.parent) as work:
                tmp = Path(work) / f"preview.{fmt}"
                try:
                    if backend == "pdftoppm":
                        command([backend, "-png", "-singlefile", "-cropbox", "-r", str(dpi), report["pdf"], str(tmp.with_suffix(""))])
                    else:
                        _draw_svg(backend, svg_path, tmp, fmt, dpi, pixels)
                    if fmt == "png":
                        info = png_info(tmp)
                        if any(abs(actual - expected) > 1 for actual, expected in zip((info["width_px"], info["height_px"]), pixels)):
                            raise ValueError("Unexpected raster dimensions")
                        _set_png_dpi(tmp, dpi)
                    else:
                        info = pdf_info(tmp)
                        if info["checked_by"] and (info["pages"] != 1 or any(
                            abs(actual - expected * 72) > 0.75 for actual, expected in zip(info["page_sizes_pt"][0], inches)
                        )):
                            raise ValueError("Unexpected PDF page dimensions")
                    if sha256(svg_path) != source_digest or (native_source and sha256(native_source) != native_digest):
                        raise ValueError("Source changed during rendering")
                    receipt = {"sha256": sha256(tmp), "svg_sha256": source_digest, "source_sha256": native_digest, "backend": backend}
                    os.replace(tmp, target)
                    report["receipts"][fmt] = receipt
                    report[fmt] = str(target)
                    report["backends_used"].append(f"{backend}:{fmt}")
                    break
                except Exception as exc:
                    report["errors"].append(f"{backend}:{fmt}: {exc}")
        if report[fmt] is None:
            report["errors"].append(f"No working SVG renderer produced {fmt.upper()}")
    return report


def verify_exports(svg_path: Path | None, native_source: Path | None, result: dict, result_dir: Path,
                   env: dict, issues: list, degradations: list) -> dict:
    """Check concrete artifacts, layout dimensions and receipts for this source version."""
    exports = result.get("exports", {})
    if not isinstance(exports, dict):
        issues.append({"code": "invalid_exports", "message": "exports must be an object"})
        return {}
    inches = None
    try:
        render_report = result.get("render_report") or {}
        profile = journal_profile(result.get("journal", {}), render_report.get("dpi", 300))
        if svg_path is not None:
            inches, physical = svg_dimensions(load_svg(svg_path))
            if any(key in profile for key in ("width_mm", "height_mm")) and not physical:
                issues.append({"code": "svg_physical_units", "message": "Journal SVG must declare physical width and height"})
            for index, key in enumerate(("width_mm", "height_mm")):
                if key in profile and abs(inches[index] * 25.4 - profile[key]) > 0.1:
                    issues.append({"code": "svg_journal_dimensions", "field": key, "message": f"SVG {key} does not match {profile[key]} mm"})
    except (ValueError, OSError, AttributeError, ET.ParseError) as exc:
        issues.append({"code": "invalid_export_profile", "message": str(exc)})
        return {}
    receipts = render_report.get("receipts", {})
    receipts = receipts if isinstance(receipts, dict) else {}
    svg_digest = sha256(svg_path) if svg_path else None
    native_digest = sha256(native_source) if native_source else svg_digest
    source_files = [file for file in (svg_path, native_source) if file is not None]
    if svg_path and "svg" in exports:
        svg_export = confined_file(result_dir, exports["svg"]) if isinstance(exports["svg"], str) else None
        if svg_export != svg_path.resolve():
            issues.append({"code": "svg_export_mismatch", "message": "Declared SVG export differs from the audited SVG"})
    observations = {"svg_inches": list(inches) if inches else None, "png": None, "pdf": None}
    for fmt, inspect in (("png", png_info), ("pdf", pdf_info)):
        name = exports.get(fmt)
        target = confined_file(result_dir, name) if isinstance(name, str) else None
        if target is None:
            if fmt in exports:
                issues.append({"code": f"missing_export_{fmt}", "message": f"Declared {fmt.upper()} file is missing or outside the output directory"})
            else:
                degradations.append({"code": f"missing_preview_{fmt}", "message": f"No {fmt.upper()} preview was produced"})
            continue
        try:
            info = inspect(target)
            observations[fmt] = info
            receipt = receipts.get(fmt)
            if isinstance(receipt, dict):
                if (not svg_digest or receipt.get("svg_sha256") != svg_digest or
                        receipt.get("source_sha256") != native_digest or receipt.get("sha256") != sha256(target)):
                    issues.append({"code": f"stale_export_{fmt}", "message": f"{fmt.upper()} receipt does not match the current export and source bytes"})
            elif any(target.stat().st_mtime_ns < source.stat().st_mtime_ns for source in source_files):
                issues.append({"code": f"stale_export_{fmt}", "message": f"{fmt.upper()} predates the current source"})
            else:
                degradations.append({"code": f"unverified_export_{fmt}", "message": f"No render receipt binds {fmt.upper()} to the current source"})

            if fmt == "png":
                if env["python_modules"]["PIL"]:
                    from PIL import Image

                    with Image.open(target) as image:
                        image.verify()
                    with Image.open(target) as image:
                        extrema = image.convert("RGBA").getextrema()
                        if extrema[3][1] == 0 or all(lo == hi for lo, hi in extrema):
                            raise ValueError("PNG preview is blank")
                dpi = profile["dpi"]
                reported_dpi = info["dpi"]
                if not reported_dpi or any(abs(value - dpi) > 0.5 for value in reported_dpi):
                    issues.append({"code": "png_dpi", "message": f"PNG metadata must report {dpi} DPI, got {reported_dpi}"})
                minimum = profile.get("min_dpi", dpi)
                if inches:
                    actual = [info[key] / inch for key, inch in zip(("width_px", "height_px"), inches)]
                    info["effective_dpi"] = actual
                    expected_pixels = [round(inch * dpi) for inch in inches]
                    if any(abs(info[key] - px) > 1 for key, px in zip(("width_px", "height_px"), expected_pixels)) or any(
                        actual_dpi + (1 / inch) < minimum for actual_dpi, inch in zip(actual, inches)
                    ):
                        issues.append({"code": "png_dimensions_dpi", "message": f"PNG pixel dimensions do not match physical size at {dpi} DPI (minimum {minimum})"})
            elif not info["checked_by"]:
                degradations.append({"code": "pdf_dimensions_unverified", "message": "pypdf and pdfinfo are unavailable"})
            else:
                if info["pages"] != 1 or (inches and any(
                    abs(actual - expected * 72) > 0.75 for actual, expected in zip(info["page_sizes_pt"][0], inches)
                )):
                    issues.append({"code": "pdf_dimensions", "message": "PDF must have one page matching the SVG physical size"})
                if env["commands"]["pdftoppm"] and info["pages"] == 1:
                    with TemporaryDirectory(prefix="schematic-pdf-check-") as work:
                        raster = Path(work) / "check"
                        command(["pdftoppm", "-png", "-singlefile", "-scale-to", "192", str(target), str(raster)])
                        png_info(raster.with_suffix(".png"))
                        info["rasterized_by"] = "pdftoppm"
                if profile.get("embed_fonts"):
                    if env["commands"]["pdffonts"]:
                        rows = command(["pdffonts", str(target)]).splitlines()[2:]
                        info["font_embedding"] = [match[1] for row in rows if (match := re.search(r"\b(yes|no)\s+(?:yes|no)\s+(?:yes|no)\s+\d+\s+\d+\s*$", row))]
                        if not rows or len(rows) != len(info["font_embedding"]) or "no" in info["font_embedding"]:
                            issues.append({"code": "pdf_font_embedding", "message": "PDF does not contain verifiably embedded fonts"})
                    else:
                        degradations.append({"code": "pdf_font_embedding_unverified", "message": "pdffonts is unavailable"})
        except Exception as exc:
            issues.append({"code": f"invalid_export_{fmt}", "message": str(exc)})
    return observations
