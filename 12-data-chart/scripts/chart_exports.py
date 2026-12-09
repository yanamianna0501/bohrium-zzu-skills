"""Render the final SVG to PDF/PNG and verify the resulting pair."""

from __future__ import annotations

from pathlib import Path
import re
import struct
import subprocess
import tempfile
import zlib

from chart_svg import local_name, managed_layer, read_svg

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _run(*command):
    result = subprocess.run(command, capture_output=True, text=True, timeout=40)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"{command[0]} exited with {result.returncode}")
    return result.stdout


def _inches(length):
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]*)?|\.[0-9]+)(in|cm|mm|pt|px)?", length or "")
    if not match:
        raise ValueError(f"SVG dimension needs a physical length: {length!r}")
    value = float(match[1]) / {"in": 1, "cm": 2.54, "mm": 25.4, "pt": 72, "px": 96, None: 96}[match[2]]
    if value <= 0:
        raise ValueError("SVG dimensions must be positive.")
    return value


def svg_dimensions(root):
    width, height = root.get("width"), root.get("height")
    if not width or not height:
        _, _, w, h = map(float, root.get("viewBox", "").replace(",", " ").split())
        width, height = width or str(w), height or str(h)
    return _inches(width), _inches(height)


def png_metadata(path):
    """Check PNG framing/CRCs and return dimensions and declared DPI."""
    blob = path.read_bytes()
    if not blob.startswith(PNG_MAGIC):
        raise ValueError("Invalid PNG signature")
    cursor = len(PNG_MAGIC)
    dimensions, density, data = None, None, False
    while cursor + 12 <= len(blob):
        size, kind = struct.unpack_from(">I4s", blob, cursor)
        end = cursor + 8 + size
        if end + 4 > len(blob):
            break
        payload = blob[cursor + 8:end]
        if struct.unpack_from(">I", blob, end)[0] != zlib.crc32(kind + payload):
            raise ValueError("PNG chunk CRC mismatch")
        if cursor == len(PNG_MAGIC):
            if kind != b"IHDR" or size != 13:
                raise ValueError("Missing PNG IHDR")
            dimensions = struct.unpack_from(">II", payload)
            if not all(dimensions):
                raise ValueError("Invalid PNG dimensions")
        if kind == b"pHYs" and size == 9:
            x, y, unit = struct.unpack(">IIB", payload)
            density = (x * 0.0254, y * 0.0254) if unit == 1 else None
        if kind == b"IDAT" and size:
            data = True
        if kind == b"IEND" and size == 0 and data and end + 4 == len(blob):
            return dimensions, density
        cursor = end + 4
    raise ValueError("Incomplete PNG data")


def _png_chunks(blob):
    offset = len(PNG_MAGIC)
    while offset < len(blob):
        size, kind = struct.unpack_from(">I4s", blob, offset)
        end = offset + size + 12
        yield kind, blob[offset + 8:end - 4], blob[offset:end]
        offset = end


def _set_png_dpi(path, dpi):
    png_metadata(path)
    ppm = round(dpi / 0.0254)
    density = b"pHYs" + struct.pack(">IIB", ppm, ppm, 1)
    chunk = struct.pack(">I", len(density) - 4) + density + struct.pack(">I", zlib.crc32(density))
    data = bytearray(PNG_MAGIC)
    for kind, _, original in _png_chunks(path.read_bytes()):
        if kind != b"pHYs":
            data.extend(original)
        if kind == b"IHDR":
            data.extend(chunk)
    path.write_bytes(data)


def _image_stream(path):
    png_metadata(path)
    return [(kind, payload) for kind, payload, _ in _png_chunks(path.read_bytes())
            if kind in {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"gAMA", b"sRGB", b"iCCP"}]


def _pdf_metadata(path, env):
    blob = path.read_bytes()
    if not blob.startswith(b"%PDF-") or not blob.rstrip().endswith(b"%%EOF"):
        raise ValueError("Incomplete or invalid PDF")
    if env["pymupdf"]:
        import fitz
        with fitz.open(path) as doc:
            return len(doc), (doc[0].rect.width, doc[0].rect.height) if len(doc) else None
    if env["renderers"]["pdfinfo"]["available"]:
        output = _run("pdfinfo", str(path))
        pages = re.search(r"^Pages:\s+(\d+)", output, re.M)
        size = re.search(r"^Page size:\s+([\d.]+) x ([\d.]+) pts", output, re.M)
        if size and pages:
            return int(pages[1]), (float(size[1]), float(size[2]))
    return None, None


def _pdf_raster(pdf, png, dpi, env):
    if env["renderers"]["pdftoppm"]["available"]:
        _run("pdftoppm", "-r", str(dpi), "-f", "1", "-l", "1", "-singlefile", "-png", str(pdf), str(png.with_suffix("")))
        return "pdftoppm"
    if env["pymupdf"]:
        import fitz
        with fitz.open(pdf) as doc:
            doc[0].get_pixmap(dpi=dpi, alpha=False).save(png)
        return "pymupdf"
    return None


def _mpl_render(svg, pdf, png, dpi):
    """Paint the Skill's SVG primitives through one Figure. Reject unsupported source constructs."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.lines import Line2D
    from matplotlib.patches import Ellipse, Rectangle

    root = read_svg(svg)
    layer = managed_layer(root)
    if layer is None or len(root) != 1 or set(root.attrib) - {"width", "height", "viewBox"}:
        raise ValueError("Matplotlib supports the generated SVG subset. Use a full SVG renderer for this source.")
    if set(layer.attrib) - {"data-chart-role", "data-chart-version", "data-source-sha256", "font-family",
                            "data-chart-binding", "data-chart-style"}:
        raise ValueError("The SVG binding layer uses unsupported styling.")
    inches = svg_dimensions(root)
    left, top, width, height = map(float, root.get("viewBox").split())
    scale = min(inches[0] / width, inches[1] / height)
    axis_w, axis_h = width * scale / inches[0], height * scale / inches[1]
    fig = Figure(figsize=inches, facecolor="white")
    FigureCanvasAgg(fig)
    ax = fig.add_axes([(1 - axis_w) / 2, (1 - axis_h) / 2, axis_w, axis_h], frame_on=False)
    ax.set(xlim=(left, left + width), ylim=(top + height, top))
    ax.set_axis_off()
    supported = {
        "rect": {"x", "y", "width", "height"},
        "circle": {"cx", "cy", "r"},
        "line": {"x1", "y1", "x2", "y2"},
        "polyline": {"points"},
        "text": {"x", "y", "font-size", "font-family", "font-weight", "text-anchor", "transform"},
    }
    for order, el in enumerate(layer, start=1):
        tag = local_name(el.tag)
        if not tag:
            continue
        attributes = {a for a in el.attrib if not a.startswith("data-")}
        if tag not in supported or attributes - (supported[tag] | {"id", "fill", "stroke", "stroke-width"}):
            raise ValueError(f"Matplotlib cannot render all SVG features in {tag!r}; use Inkscape, librsvg, or CairoSVG.")
        if any(local_name(child.tag) not in {"title", "desc", ""} for child in el):
            raise ValueError(f"Matplotlib cannot render children in SVG {tag!r}.")
        fill = el.get("fill", "black")
        stroke = el.get("stroke", "none")
        line_width = float(el.get("stroke-width", "1")) * scale * 72
        props = {"zorder": order, "clip_on": False}

        def number(key):
            return float(el.get(key))

        if tag == "rect":
            ax.add_patch(Rectangle((number("x"), number("y")), number("width"), number("height"),
                                   facecolor=fill, edgecolor=stroke, linewidth=line_width, **props))
        elif tag == "circle":
            diameter = number("r") * 2
            ax.add_patch(Ellipse((number("cx"), number("cy")), diameter, diameter,
                                 facecolor=fill, edgecolor=stroke, linewidth=line_width, **props))
        elif tag in {"line", "polyline"}:
            if tag == "polyline":
                xs, ys = zip(*(map(float, p.split(",")) for p in el.get("points").split()))
            else:
                xs, ys = (number("x1"), number("x2")), (number("y1"), number("y2"))
            ax.add_line(Line2D(xs, ys, color=stroke, linewidth=line_width, **props))
        elif el.text:
            angle = 0
            if el.get("transform"):
                match = re.fullmatch(r"rotate\((-?[\d.]+) ([\d.]+) ([\d.]+)\)", el.get("transform"))
                if not match or (float(match[2]), float(match[3])) != (number("x"), number("y")):
                    raise ValueError("Matplotlib only supports text rotation around its SVG anchor.")
                angle = -float(match[1])
            fonts = [value.strip() for value in (el.get("font-family") or layer.get("font-family")).split(",")]
            ax.text(number("x"), number("y"), el.text, color=fill, fontsize=number("font-size") * scale * 72,
                    fontfamily=fonts, fontweight=el.get("font-weight", "normal"), rotation=angle,
                    rotation_mode="anchor", ha={"start": "left", "middle": "center", "end": "right"}[el.get("text-anchor", "start")],
                    va="baseline", parse_math=False, **props)
    import matplotlib
    with matplotlib.rc_context({"pdf.fonttype": 42, "text.usetex": False}):
        fig.savefig(pdf)
        if png is not None:
            fig.savefig(png, dpi=dpi)


def export_previews(svg, preset, env, *, svg_only=False):
    if svg_only:
        return {}, {"status": "skipped", "reason": "SVG-only output requested; PNG/PDF previews were not rendered."}
    dpi = int(preset["dpi"])
    if dpi <= 0:
        raise ValueError("dpi must be positive.")
    pdf, png = svg.with_suffix(".pdf"), svg.with_suffix(".png")
    attempts = []
    raster_available = env["renderers"]["pdftoppm"]["available"] or env["pymupdf"]
    for renderer in ("inkscape", "rsvg-convert", "cairosvg", "matplotlib", "soffice", "libreoffice"):
        available = env["renderers"].get(renderer, {}).get("available", env.get(renderer, False))
        if not available or renderer in {"soffice", "libreoffice"} and not raster_available:
            continue
        try:
            formats = (("pdf", pdf),) if raster_available else (("pdf", pdf), ("png", png))
            if renderer == "inkscape":
                for name, path in formats:
                    _run(renderer, str(svg), f"--export-type={name}", f"--export-filename={path}", f"--export-dpi={dpi}")
            elif renderer == "rsvg-convert":
                for name, path in formats:
                    # librsvg defines CSS px at its configured DPI. Keep PDF physical dimensions at 96 CSS px/in.
                    flag = str(dpi if name == "png" else 96)
                    _run(renderer, "-d", flag, "-p", flag, "-f", name, "-o", str(path), str(svg))
            elif renderer == "cairosvg":
                import cairosvg
                width, height = svg_dimensions(read_svg(svg))
                cairosvg.svg2pdf(url=str(svg), write_to=str(pdf))
                if not raster_available:
                    cairosvg.svg2png(url=str(svg), write_to=str(png), output_width=round(width * dpi), output_height=round(height * dpi))
            elif renderer == "matplotlib":
                _mpl_render(svg, pdf, None if raster_available else png, dpi)
            else:
                with tempfile.TemporaryDirectory(prefix="chart-lo-") as tmp:
                    profile = Path(tmp, "profile").resolve().as_uri()
                    _run(renderer, f"-env:UserInstallation={profile}", "--headless", "--convert-to", "pdf",
                         "--outdir", str(svg.parent), str(svg))
            raster = _pdf_raster(pdf, png, dpi, env)
            _set_png_dpi(png, dpi)
            report = check_previews(read_svg(svg), pdf, png, dpi, env, require_exact=raster is not None)
            if report["errors"]:
                raise ValueError("; ".join(report["errors"]))
            return {"pdf": pdf.name, "png": png.name}, {
                "status": "rendered", "renderer": renderer, "png_from_pdf": raster, "checks": report, "attempts": attempts,
            }
        except Exception as exc:
            attempts.append({"renderer": renderer, "error": f"{type(exc).__name__}: {exc}"})
            pdf.unlink(missing_ok=True)
            png.unlink(missing_ok=True)
    return {}, {
        "status": "unavailable", "attempts": attempts,
        "reason": "PNG/PDF previews could not be rendered by the available SVG backends.",
    }


def check_previews(root, pdf, png, dpi, env, *, require_exact=False):
    """Check sizes and compare the PNG against a fresh rasterization when possible."""
    errors, notes = [], []
    report = {"errors": errors, "unverified": notes, "visual_parity": "unverified"}
    try:
        width, height = svg_dimensions(root)
        pixels, density = png_metadata(png)
        pages, size = _pdf_metadata(pdf, env)
        report.update(png_pixels=list(pixels), png_dpi=density, pdf_pages=pages, pdf_size_pt=size)
        target_inches = tuple(points / 72 for points in size) if size is not None else (width, height)
        if any(abs(actual - expected * dpi) > 1.01 for actual, expected in zip(pixels, target_inches)):
            errors.append("PNG pixel dimensions differ from the PDF page at the requested DPI.")
        if density is None:
            notes.append("PNG does not declare a DPI. Pixel dimensions were checked against the requested DPI.")
        elif any(abs(actual - dpi) > 1 for actual in density):
            errors.append("PNG declared DPI differs from the requested export DPI.")
        if pages is None:
            notes.append("PDF parser unavailable. Page count and dimensions were not verified.")
        else:
            deltas = [round(actual - expected * 72, 4) for actual, expected in zip(size, (width, height))]
            report["pdf_size_delta_from_svg_pt"] = deltas
            if pages != 1 or max(map(abs, deltas)) > 1:
                errors.append("PDF page count or physical dimensions differ from the SVG by more than 1 pt.")
        original = None
        if env["pillow"]:
            from PIL import Image, ImageChops, ImageStat

            def composite(path):
                with Image.open(path) as image:
                    rgba = image.convert("RGBA")
                    background = Image.new("RGBA", rgba.size, "white")
                    return Image.alpha_composite(background, rgba).convert("RGB")

            original = composite(png)
            if all(a == b for a, b in original.getextrema()):
                errors.append("PNG is blank or a single solid color.")
        with tempfile.TemporaryDirectory(prefix="chart-parity-") as tmp:
            rerender = Path(tmp) / "pdf.png"
            raster = _pdf_raster(pdf, rerender, dpi, env)
            if not raster:
                notes.append("No PDF rasterizer is available for visual parity.")
            elif _image_stream(png) == _image_stream(rerender):
                report.update(visual_parity="passed", visual_method=f"{raster}: exact raster image stream")
            elif original is not None:
                reference = composite(rerender)
                if any(abs(a - b) > 1 for a, b in zip(original.size, reference.size)):
                    errors.append("Rasterized PDF and PNG dimensions differ.")
                original.thumbnail((320, 320))
                reference = reference.resize(original.size)
                difference = ImageChops.difference(original, reference)
                means = ImageStat.Stat(difference).mean
                report.update(visual_mean_rgb_difference=means, visual_method=f"{raster}: Pillow RGB comparison")
                report["visual_parity"] = "passed" if max(means) <= 2.5 else "failed"
                if report["visual_parity"] == "failed":
                    errors.append("PNG differs visually from the rasterized PDF.")
            else:
                report.update(visual_parity="failed", visual_method=f"{raster}: exact raster image stream")
                if require_exact:
                    errors.append("PNG image stream differs from the declared PDF raster.")
                else:
                    report["visual_parity"] = "unverified"
                    notes.append("PNG was encoded differently and Pillow is unavailable for pixel comparison.")
    except (OSError, ValueError, subprocess.TimeoutExpired, struct.error) as exc:
        errors.append(f"Preview validation failed: {exc}")
    return report
